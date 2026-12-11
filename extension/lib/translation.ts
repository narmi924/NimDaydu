import { SERVICE, type Caption } from './types';
import { errorName, recordDiagnostic } from './diagnostics';
import { SETUP_SCRIPT } from './platform';

/** Also bounds APIs that fail to honour AbortSignal; late results are ignored. */
function bounded<T>(work: (signal: AbortSignal) => Promise<T>, timeoutMs: number, external?: AbortSignal): Promise<T> {
  const controller = new AbortController();
  const cancel = () => controller.abort(external?.reason ?? new DOMException('操作已取消', 'AbortError'));
  if (external?.aborted) cancel();
  external?.addEventListener('abort', cancel, { once: true });
  const timer = setTimeout(() => controller.abort(new DOMException('翻译请求超时', 'TimeoutError')), timeoutMs);
  return new Promise<T>((resolve, reject) => {
    if (controller.signal.aborted) { reject(controller.signal.reason); return; }
    controller.signal.addEventListener('abort', () => reject(controller.signal.reason), { once: true });
    try { Promise.resolve(work(controller.signal)).then(resolve, reject); } catch (error) { reject(error); }
  }).finally(() => { clearTimeout(timer); external?.removeEventListener('abort', cancel); });
}
export function finalTranslation(text: string, incomplete = false, continued = false): string {
  const cleaned = text.trim().replace(/,\s*(?=\p{Script=Han})|(?<=\p{Script=Han}),\s*/gu, '，');
  if (!cleaned) throw new Error('翻译返回了空结果，英文字幕已保留。');
  if (incomplete) return cleaned.replace(/[。.!?！？…]+$/, '') + '…';
  // A clause of a longer sentence reads on into the next caption.
  if (continued && !/[?？]["”’」]*$/.test(cleaned)) return cleaned.replace(/[。.,，!！;；…]+$/, '') + '，';
  if (cleaned.endsWith('.')) return cleaned.slice(0, -1) + '。';
  // Closing quotes may come out as opening ones (“…。“); either way the sentence has ended.
  return /[。！？!?…][”’“‘"」]*$/.test(cleaned) ? cleaned : cleaned + '。';
}
export async function serviceTranslate(text: string, token: string, signal?: AbortSignal, draft = false,
  onTiming?: (modelMs: number, queueMs: number) => void, context?: string): Promise<string> {
  const response = await fetch(`${SERVICE}/translate`, {
    method: 'POST', headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
    body: JSON.stringify({ text, draft: draft || undefined, context }), signal: signal ? AbortSignal.any([signal, AbortSignal.timeout(22000)]) : AbortSignal.timeout(22000),
  });
  if (!response.ok) throw new Error(response.status === 503 ? `本机翻译模型未就绪，请运行 ${SETUP_SCRIPT} 并重启服务。` : '本机翻译暂时失败，稍后自动重试。');
  const result = await response.json();
  if (Number.isFinite(result.modelMs) && Number.isFinite(result.queueMs)) onTiming?.(result.modelMs, result.queueMs);
  return result.text;
}

export type TranslationStatus = { pending: number; failed: number; retrying: number; running: boolean };
type Job = { caption: Caption; attempts: number; nextAt: number; failed: boolean; result?: string };
type QueueOptions = { timeoutMs?: number; retryDelays?: number[]; onChange?: (status: TranslationStatus) => void };
/** Settled sentences publish once. Failed jobs remain available for repair. */
export class TranslationQueue {
  private pending = new Map<string, Job>();
  private active?: { controller: AbortController; key: string };
  private timer?: ReturnType<typeof setTimeout>;
  private submitted = new Map<string, number>();
  constructor(private translate: (caption: Caption, signal: AbortSignal) => Promise<string>,
    private deliver: (caption: Caption, text: string) => void | Promise<void>,
    private failure: (error: unknown) => void, private options: QueueOptions = {}) {}

  get status(): TranslationStatus {
    const jobs = [...this.pending.values()];
    return { pending: jobs.length, failed: jobs.filter(job => job.failed).length,
      retrying: jobs.filter(job => job.attempts > 0 && !job.failed).length, running: Boolean(this.active) };
  }
  private changed() { this.options.onChange?.(this.status); }

  enqueue(caption: Caption) {
    if (!caption.final || !caption.text.trim() || caption.translation) return;
    const key = `${caption.sessionId}/${caption.id}`;
    const current = this.pending.get(key);
    if ((current?.caption.revision ?? this.submitted.get(key) ?? -1) >= caption.revision) return;
    if (!current && this.pending.size >= 5000) {
      this.failure(new Error('翻译队列已满，请先恢复翻译。英文转录仍继续。')); return;
    }
    if (this.active?.key === key) this.active.controller.abort();
    this.pending.set(key, { caption, attempts: 0, nextAt: 0, failed: false });
    this.changed(); this.schedule();
  }

  retryFailed() {
    for (const job of this.pending.values()) if (job.failed) { job.failed = false; job.attempts = 0; job.nextAt = 0; }
    clearTimeout(this.timer); this.timer = undefined; this.changed(); this.schedule();
  }

  reset() {
    this.active?.controller.abort(); this.active = undefined;
    this.pending.clear(); this.submitted.clear(); clearTimeout(this.timer); this.timer = undefined; this.changed();
  }

  private schedule() {
    if (this.active) return;
    clearTimeout(this.timer); this.timer = undefined;
    const times = [...this.pending.values()].filter(job => !job.failed).map(job => job.nextAt);
    if (!times.length) return;
    this.timer = setTimeout(() => { this.timer = undefined; void this.drain(); }, Math.max(0, Math.min(...times) - Date.now()));
  }

  private async drain() {
    if (this.active) return;
    const entry = [...this.pending].find(([, job]) => !job.failed && job.nextAt <= Date.now());
    if (!entry) { this.schedule(); return; }
    const [key, job] = entry;
    const { caption } = job;
    const active = { controller: new AbortController(), key };
    this.active = active;
    const started = Date.now(); this.changed();
    try {
      if (job.result === undefined) {
        const text = await bounded(signal => this.translate(caption, signal), this.options.timeoutMs ?? 25000, active.controller.signal);
        job.result = finalTranslation(text, caption.incomplete, caption.continued);
      }
      if (this.pending.get(key) === job) {
        await bounded(() => Promise.resolve(this.deliver(caption, job.result!)), 3000, active.controller.signal);
        if (this.pending.get(key) !== job) return;
        this.pending.delete(key); this.submitted.set(key, caption.revision);
        if (this.submitted.size > 10000) this.submitted.delete(this.submitted.keys().next().value!);
        recordDiagnostic('translation', 'sentence_done', { durationMs: Date.now() - started, pending: this.pending.size });
      }
    } catch (error) {
      if (this.pending.get(key) === job) {
        const delays = this.options.retryDelays ?? [1000, 3000];
        const delay = delays[job.attempts++];
        job.failed = delay === undefined;
        job.nextAt = Date.now() + (delay ?? 0);
        recordDiagnostic('translation', job.failed ? 'sentence_failed' : 'sentence_retry', {
          errorName: errorName(error), durationMs: Date.now() - started, pending: this.pending.size, attempt: job.attempts });
        this.failure(error);
      }
    } finally {
      if (this.active === active) { this.active = undefined; this.changed(); this.schedule(); }
    }
  }
}
