"""Windows x64 Cohere Transcribe 2 Nano with CPU INT8 acoustic verification."""
import ctypes as C
import os
import platform
import threading

import numpy as np

from .config import ROOT

MODEL_DIR = ROOT / 'models' / 'cohere-transcribe-2.0-nano'
WordCallback = C.CFUNCTYPE(None, C.c_char_p, C.c_double, C.c_double, C.c_void_p)


class Options(C.Structure):
    _fields_ = [('language', C.c_char_p), ('clean', C.c_int), ('segment', C.c_double),
                ('search', C.c_double), ('emit', C.c_void_p), ('userdata', C.c_void_p),
                ('word', WordCallback), ('parallel', C.c_int)]


def supports_nano():
    return (os.name == 'nt' and C.sizeof(C.c_void_p) == 8 and
            platform.machine().lower() in ('amd64', 'x86_64') and
            bool(C.windll.kernel32.IsProcessorFeaturePresent(40)))  # PF_AVX2_INSTRUCTIONS_AVAILABLE


def require_nano_cpu():
    if not supports_nano():
        raise RuntimeError('Nano INT8 requires Windows x64 with AVX2.')


class NanoRefiner:
    name = 'nano-int8'

    def __init__(self):
        require_nano_cpu()
        from tokenizers import Tokenizer
        self.tokenizer = Tokenizer.from_file(str(MODEL_DIR / 'tokenizer.json'))
        self.lock = threading.Lock()
        with os.add_dll_directory(str(MODEL_DIR / 'runtime')):
            self.lib = C.CDLL(str(ROOT / 'local-service/native/nano/nimdaydu_nano.dll'))
        lib = self.lib
        lib.cohere_load_timed.argtypes = [C.c_char_p, C.c_int]
        lib.cohere_load_timed.restype = C.c_void_p
        lib.cohere_set_hint.argtypes = [C.c_void_p, C.POINTER(C.c_int), C.c_int, C.c_int]
        lib.cohere_set_hint.restype = None
        lib.cohere_transcribe.argtypes = [C.c_void_p, C.c_void_p, C.c_size_t, C.POINTER(Options), C.c_void_p]
        lib.cohere_transcribe.restype = C.c_void_p
        for release in (lib.cohere_free, lib.cohere_free_text):
            release.argtypes = [C.c_void_p]
            release.restype = None
        threads = min(4, max(2, (os.cpu_count() or 8) // 4))
        self.ctx = lib.cohere_load_timed(str(MODEL_DIR).encode('utf-8'), threads)
        if not self.ctx:
            raise RuntimeError('Cannot load Nano INT8. Run setup.ps1 -Refiner nano-int8.')

    def transcribe(self, samples, rate, hint=''):
        if rate != 16000:
            raise ValueError('Nano requires 16 kHz mono audio.')
        pcm = np.ascontiguousarray(samples, dtype=np.float32)
        ids = self.tokenizer.encode(hint, add_special_tokens=False).ids if hint else []
        tokens = (C.c_int * len(ids))(*ids)
        words = []
        callback = WordCallback(lambda w, a, b, _: words.append((w.decode(), a, b)))
        options = Options(b'en', 0, 0, 0, None, None, callback, 1)
        with self.lock:
            if not self.ctx:
                raise RuntimeError('Nano refiner is closed.')
            self.lib.cohere_set_hint(self.ctx, tokens, len(ids), 3)
            text = self.lib.cohere_transcribe(self.ctx, pcm.ctypes.data, len(pcm), C.byref(options), None)
            if not text:
                raise ValueError('Nano could not decode this audio region.')
            try:
                return C.string_at(text).decode().strip(), words
            finally:
                self.lib.cohere_free_text(text)

    def close(self):
        with self.lock:
            if self.ctx:
                self.lib.cohere_free(self.ctx)
                self.ctx = None
