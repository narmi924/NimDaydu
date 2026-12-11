#include "internal.h"
#include <openblas/cblas.h>
#include <oneapi/dnnl/dnnl.h>
#include <immintrin.h>
#include <malloc.h>
#include <math.h>
#include <string.h>
#ifdef _OPENMP
#include <omp.h>
#define PARALLEL_IF(expr) _Pragma(#expr)
#define PARALLEL(condition) PARALLEL_IF(omp parallel for schedule(static) num_threads(d->threads) if(condition))
#else
#define PARALLEL(condition)
#endif

/* OpenBLAS receives the same [output,input] weight layout as the model.
 * The eight attention heads have independent workspaces. */
struct device {
    void *allocations[2304];
    int used, threads, failed, vnni;
    uint8_t *activation;
    size_t act_capacity;
    int32_t *product;
    size_t product_capacity;
    int verifying_rows;
    float scores[8][LIMIT * LIMIT];
};
void verify_attention_rows(device *d, int enabled) {
    d->verifying_rows = enabled;
}
const char *cohere_backend(void) {
    return "oneDNN INT8 / OpenBLAS";
}
device *dev_open(int threads) {
    device *d = calloc(1, sizeof *d);
    if (!d) return NULL;
    d->vnni = __builtin_cpu_supports("avxvnni");
#ifdef _OPENMP
    /* One parallel region at a time. Avoid a second pool of spinning
     * OpenBLAS workers alongside the OpenMP parallel loops. */
    int available = omp_get_num_procs();
    d->threads = threads > 0 ? (threads < available ? threads : available) : 1;
    if (threads > 0) openblas_set_num_threads(1);
#else
    if (threads > 0) openblas_set_num_threads(threads);
#endif
    return d;
}
void dev_weights_done(device *d) {
    (void)d;
}
void dev_close(device *d) {
    if (!d) return;
    while (d->used) _aligned_free(d->allocations[--d->used]);
    free(d->activation);
    free(d->product);
    free(d);
}
int dev_sync(device *d) {
    int ok = !d->failed;
    d->failed = 0;
    return ok;
}
buf dev_alloc(device *d, size_t count, const float *init) {
    if (d->used >= 2304) return NULL;
    float *p = _aligned_malloc(count * sizeof(float), 64);
    if (!p) return NULL;
    d->allocations[d->used++] = p;
    if (init) memcpy(p, init, count * 4);
    return p;
}
/* Signed INT8 weights, with a scale and an activation offset correction per output. */
typedef struct {
    int8_t *weights;
    float *scale;
    int *sum;
} quant_matrix;
static float expand(uint16_t x) {
    uint32_t bits = (uint32_t)x << 16;
    float value;
    memcpy(&value, &bits, 4);
    return value;
}
buf quantize_weights(device *d, size_t count, const uint16_t *src, int k) {
    int n = (int)(count / k);
    quant_matrix *q = dev_alloc(d, (sizeof(*q) + 3) / 4, NULL);
    if (!q) return NULL;
    q->weights = dev_alloc(d, (count + 3) / 4, NULL);
    q->scale = dev_alloc(d, n, NULL);
    q->sum = dev_alloc(d, n, NULL);
    if (!q->weights || !q->scale || !q->sum) return NULL;
    PARALLEL(count > 65536)
    for (int i = 0; i < n; i++) {
        const uint16_t *r = src + (size_t)i * k;
        float maxabs = 0;
        for (int j = 0; j < k; j++)
            if (fabsf(expand(r[j])) > maxabs) maxabs = fabsf(expand(r[j]));
        float scale = maxabs ? maxabs / 127.f : 1.f;
        q->scale[i] = scale;
        int sum = 0;
        for (int j = 0; j < k; j++) {
            int8_t v = (int8_t)lrintf(expand(r[j]) / scale);
            q->weights[(size_t)i * k + j] = v;
            sum += v;
        }
        q->sum[i] = sum;
    }
    return q;
}
void dev_write(device *d, buf y, const float *x, size_t n) {
    (void)d;
    memcpy(y, x, n * 4);
}
void dev_read(device *d, float *y, buf x, size_t n) {
    (void)d;
    memcpy(y, x, n * 4);
}
__attribute__((target("avxvnni"))) static void
small_matmul(device *d, float *y, quant_matrix *q, int m, int n, int k, const float *act_scale) {
    PARALLEL(1)
    for (int i = 0; i < n; i++) {
        __m256i sums[8];
        for (int r = 0; r < m; r++) sums[r] = _mm256_setzero_si256();
        for (int j = 0; j < k; j += 32) {
            __m256i wt = _mm256_loadu_si256((__m256i *)(q->weights + (size_t)i * k + j));
            for (int r = 0; r < m; r++) {
                __m256i act = _mm256_loadu_si256((__m256i *)(d->activation + (size_t)r * k + j));
                sums[r] = _mm256_dpbusd_avx_epi32(sums[r], act, wt);
            }
        }
        for (int r = 0; r < m; r++) {
            __m128i s = _mm_add_epi32(_mm256_castsi256_si128(sums[r]),
                                      _mm256_extracti128_si256(sums[r], 1));
            s = _mm_hadd_epi32(s, s);
            s = _mm_hadd_epi32(s, s);
            ((float *)y)[(size_t)r * n + i] =
                (_mm_cvtsi128_si32(s) - 128 * q->sum[i]) * q->scale[i] * act_scale[r];
        }
    }
}
void linear(device *d, buf y, buf x, buf w, int m, int n, int k) {
    quant_matrix *q = w;
    size_t acts = (size_t)m * k, products = (size_t)m * n;
    if (d->failed) return;
    if (acts > d->act_capacity) {
        uint8_t *next = realloc(d->activation, acts);
        if (!next) {
            d->failed = 1;
            return;
        }
        d->activation = next;
        d->act_capacity = acts;
    }
    if (products > d->product_capacity) {
        int32_t *next = realloc(d->product, products * sizeof(int32_t));
        if (!next) {
            d->failed = 1;
            return;
        }
        d->product = next;
        d->product_capacity = products;
    }
    float act_scale[m];
    PARALLEL(m > 32)
    for (int i = 0; i < m; i++) {
        float *row = (float *)x + (size_t)i * k;
        float maxabs = 0;
        for (int j = 0; j < k; j++)
            if (fabsf(row[j]) > maxabs) maxabs = fabsf(row[j]);
        float scale = maxabs ? maxabs / 127.f : 1.f;
        act_scale[i] = scale;
        float inv = 1.f / scale;
        for (int j = 0; j < k; j++)
            d->activation[(size_t)i * k + j] = (uint8_t)(128 + lrintf(row[j] * inv));
    }
    if (d->vnni && m <= 8 && k % 32 == 0) {
        small_matmul(d, y, q, m, n, k, act_scale);
    } else {
        int32_t zero = 0;
        omp_set_num_threads(d->threads);
        if (dnnl_gemm_u8s8s32('N', 'T', 'F', m, n, k, 1.f, d->activation, k, 0, q->weights, k, 0,
                              0.f, d->product, n, &zero) != dnnl_success) {
            d->failed = 1;
            return;
        }
        PARALLEL(products > 65536)
        for (int r = 0; r < m; r++)
            for (int i = 0; i < n; i++)
                ((float *)y)[(size_t)r * n + i] =
                    (d->product[(size_t)r * n + i] - 128 * q->sum[i]) * q->scale[i] * act_scale[r];
    }
}
void embedding(device *d, buf y, int row, buf table, int token) {
    (void)d;
    quant_matrix *q = table;
    for (int i = 0; i < DEC; i++)
        ((float *)y)[row * DEC + i] = q->weights[(size_t)token * DEC + i] * q->scale[token];
}
int dev_replay(device *d, int token, int pos, int frames) {
    (void)d;
    (void)token;
    (void)pos;
    (void)frames;
    return 0;
}
int dev_commit(device *d) {
    (void)d;
    return 1;
}
/* Parallel decoding and attention_gemm() are CUDA only. */
int dev_parallel(device *d, size_t slot_bytes) {
    (void)d;
    (void)slot_bytes;
    return 0;
}
int rows_upload(device *d, const int *rows) {
    (void)d;
    (void)rows;
    return 0;
}
void rows_launch(device *d, enum row_op op, buf y, buf a, buf b, buf c, int n, int p, int q,
                 int r) {
    (void)d, (void)op, (void)y, (void)a, (void)b, (void)c, (void)n, (void)p, (void)q, (void)r;
}
int rows_select(device *d, buf logits, int n, int *ids) {
    (void)d, (void)logits, (void)n, (void)ids;
    return 0;
}
void dev_copy(device *d, buf y, size_t offset, buf a, size_t count) {
    (void)d, (void)y, (void)offset, (void)a, (void)count;
}
int attention_gemm(device *d, buf y, buf q, buf k, buf v, buf scores, int t, int dim, int heads) {
    (void)d, (void)y, (void)q, (void)k, (void)v, (void)scores, (void)t, (void)dim, (void)heads;
    return 0;
}
int top_token(device *d, buf logits) {
    if (!dev_sync(d)) return -1;
    float *v = logits;
    int best = 0;
    for (int i = 1; i < VOCAB; i++)
        if (v[i] > v[best]) best = i;
    return isfinite(v[best]) ? best : -1;
}

static float sigmoid(float x) {
    return 1 / (1 + expf(-x));
}
static void attend(device *d, float *out, const float *q, const float *k, const float *v, int rows,
                   int keys, int dim, int kvheads) {
    int width = dim * 8, stride = kvheads * dim;
    PARALLEL(rows > 1 || keys > 32)
    for (int h = 0; h < 8; h++) {
        float *s = d->scores[h];
        int kv = h * kvheads / 8 * dim;
        cblas_sgemm(CblasRowMajor, CblasNoTrans, CblasTrans, rows, keys, dim, 1 / sqrtf(dim),
                    q + h * dim, width, k + kv, stride, 0, s, keys);
        for (int i = 0; i < rows; i++) {
            float *p = s + i * keys, mx = p[0], sum = 0;
            if (kvheads == 4 && rows > 1)
                for (int j = keys - rows + i + 1; j < keys; j++) p[j] = -INFINITY;
            for (int j = 1; j < keys; j++)
                if (p[j] > mx) mx = p[j];
            for (int j = 0; j < keys; j++) sum += (p[j] = expf(p[j] - mx));
            for (int j = 0; j < keys; j++) p[j] /= sum;
        }
        cblas_sgemm(CblasRowMajor, CblasNoTrans, CblasNoTrans, rows, dim, keys, 1, s, keys, v + kv,
                    stride, 0, out + h * dim, width);
    }
}
void launch(device *d, enum operation op, buf dst, buf src, buf weight, buf extra, int n, int p,
            int q, int r) {
    float *y = dst, *a = src, *b = weight, *c = extra;
    switch (op) {
    case BIAS:
    case BIAS_SILU:
        PARALLEL(n >= 32768)
        for (int i = 0; i < n; i++) {
            float x = a[i] + b[i % p];
            y[i] = op == BIAS ? x : x * sigmoid(x);
        }
        break;
    case RESIDUAL:
        PARALLEL(n >= 32768)
        for (int i = 0; i < n; i++) y[i] += (a[i] + (r ? b[i % p] : 0)) * (q ? .5f : 1);
        break;
    case SILU_GATE:
        PARALLEL(n >= 32768)
        for (int i = 0; i < n; i++) y[i] = a[i] * sigmoid(a[i]) * b[i];
        break;
    case GLU:
        PARALLEL(n >= 32768)
        for (int i = 0; i < n; i++) {
            int j = i / p * (2 * p) + i % p;
            y[i] = (a[j] + b[i % p]) * sigmoid(a[j + p] + b[i % p + p]);
        }
        break;
    case DEPTH:
        PARALLEL(n >= 32768)
        for (int i = 0; i < n; i++) {
            float s = c[i % p];
            for (int j = 0; j < 9; j++) {
                int k = i + (j - 4) * p;
                if (k >= 0 && k < n) s += a[k] * b[(i % p) * 9 + j];
            }
            y[i] = s * sigmoid(s);
        }
        break;
    case SUBSAMPLE:
        /* HWC storage. The first layer has a single input channel. */
        PARALLEL(n >= 32768)
        for (int i = 0; i < n; i++) {
            int ch = i % 256, t = i / 256 / (q / 2), f = i / 256 % (q / 2);
            float s = c[ch];
            for (int u = 0; u < 3; u++)
                for (int v = 0; v < 3; v++) {
                    int h = t * 2 + u - 1, w = f * 2 + v - 1;
                    if (h >= 0 && h < p && w >= 0 && w < q)
                        s += a[(h * q + w) * r + (r == 1 ? 0 : ch)] * b[ch * 9 + u * 3 + v];
                }
            y[i] = r == 1 ? s * sigmoid(s) : s;
        }
        break;
    case TRANSPOSE:
        PARALLEL(n >= 32768)
        for (int i = 0; i < n; i++) y[i] = a[(i / 4096) * 4096 + (i % 16) * 256 + (i / 16) % 256];
        break;
    case NORM:
        a += q;
        PARALLEL(n * p >= 32768)
        for (int i = 0; i < n; i++) {
            float s = 0;
            for (int j = 0; j < p; j++) {
                float z = a[i * p + j];
                s += z * z;
            }
            float scale = 1 / sqrtf(s / p + 2.44140625e-10f);
            for (int j = 0; j < p; j++) y[i * p + j] = a[i * p + j] * scale * b[j];
        }
        break;
    case HEAD_NORM:
        if (q == 4) y += r * KV;
        launch(d, NORM, y, a, b, NULL, n, p, 0, 0);
        if (!q) break;
        a = y;
        PARALLEL(n * p >= 32768)
        for (int t = 0; t < n / q; t++)
            for (int j = 0; j < p / 2; j++) {
                float theta = (t + r) * powf(1e4f, -2.f * j / p);
                float co = cosf(theta), si = sinf(theta);
                for (int h = 0; h < q; h++) {
                    int i = (t * q + h) * p + j;
                    float x = a[i], z = a[i + p / 2];
                    y[i] = x * co - z * si;
                    y[i + p / 2] = z * co + x * si;
                }
            }
        break;
    case ATTENTION:
        if (d->verifying_rows && n > 1) {
            for (int row = 0; row < n; row++) {
                int keys = r == 4 ? p - n + row + 1 : p;
                attend(d, y + row * 8 * q, a + row * 8 * q, b, c, 1, keys, q, r);
            }
        } else {
            attend(d, y, a, b, c, n, p, q, r);
        }
        break;
    case CACHE:
        memcpy(y + p, a, n * 4);
        break;
    case WINDOW:
        PARALLEL(n >= 32768)
        for (int i = 0; i < n; i++) {
            int t = i / (p * 5) + (i % 5 - 2) * r;
            y[i] = t < 0 || t >= q ? 0 : a[t * p + (i / 5) % p];
        }
        break;
    case ADD_SUB:
        PARALLEL(n >= 32768)
        for (int i = 0; i < n; i++) y[i] += a[(i / 2048) * 256 + i % 256] + b[i % 2048];
        break;
    case GELU:
        PARALLEL(n >= 32768)
        for (int i = 0; i < n; i++) {
            float x = a[i] + b[i % 256];
            y[i] = .5f * x * (1 + erff(x * .7071067811865475f));
        }
        break;
    case GROUP_NORM: {
        double sum = 0, sq = 0;
        for (int i = 0; i < n; i++) sum += a[i];
        float mean = sum / n;
        for (int i = 0; i < n; i++) {
            float z = a[i] - mean;
            sq += z * z;
        }
        float scale = 1 / sqrtf(sq / n + 1e-5f);
        for (int i = 0; i < n; i++) y[i] = (a[i] - mean) * scale * b[i % 256] + c[i % 256];
        break;
    }
    default:
        d->failed = 1;
    }
}
