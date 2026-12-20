"""Local English→Chinese translation: Hy-MT2-1.8B via llama.cpp."""
import ctypes
import json
import logging
import re
import socket
import subprocess
import time
from collections import deque

import httpx

from .config import ROOT
from .segmentation import wait_for_translation
from .system import IS_WINDOWS

log = logging.getLogger('nimdaydu')

# A spoken price can denote either a decimal or a larger whole amount.
# Keep the actual earlier prices available to the translator for that case.
PRICE = re.compile(r'[$£€¥]|\b(?:price|prices|costs?|dollars?|euros?|pounds?|cents?|yuan|yen)\b', re.I)
ONES = 'zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen'.split()
TENS = 'twenty thirty forty fifty sixty seventy eighty ninety'.split()
PRICE_PAIR = re.compile(
    rf'\b(?P<whole>\d{{1,2}}|{"|".join(ONES[1:])}),?\s+'
    rf'(?P<fraction>\d{{2}}|{"|".join(ONES[10:])}|(?:{"|".join(TENS)})(?:[ -](?:{"|".join(ONES[1:10])}))?)'
    r'\s+(?:euros?|dollars?|pounds?)\b', re.I)
UNIT_PRICE = re.compile(r'\b(?:prices?|costs?|per unit|each)\b', re.I)
QUOTED_AMOUNT = re.compile(r'[$£€¥]\s*\d|\b(?:\d[\d.,]*|' + '|'.join(ONES + TENS) +
                           r'|hundred|thousand|million|billion)\s+(?:dollars?|euros?|pounds?|cents?|yuan|yen)\b', re.I)
SALE_PRICE = re.compile(r'\b(?:selling|retail|sale|list|unit) price\b', re.I)
COST_CEILING = re.compile(r'\b(?:(?:production|manufacturing|unit) costs?\b|^costs?\b)'
                          r'.*?\b(?:below|under|less than|at most|not exceed)\b', re.I)
CURRENCY = {'euro': '€', 'dollar': '$', 'pound': '£'}
FIGURE = r'(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?'


def price_readings(text):
    matches = list(PRICE_PAIR.finditer(text.lower()))
    if len(matches) != 1:
        return None
    match = matches[0]
    # Longer number constructions can have different readings.
    if re.search(r'\b(?:hundred|thousand|' + '|'.join(TENS) + r')[ -]+(?:and\s+)?$', text[:match.start()], re.I):
        return None
    whole, fraction = match.group('whole', 'fraction')
    units = int(whole) if whole.isdigit() else ONES.index(whole)
    parts = fraction.replace('-', ' ').split()
    if fraction.isdigit():
        cents = int(fraction)
    elif parts[0] in ONES:
        cents = ONES.index(parts[0])
    else:
        cents = (TENS.index(parts[0]) + 2) * 10 + (ONES.index(parts[1]) if len(parts) == 2 else 0)
    return match.group(), f'{units}.{cents:02}', str(units * 100 + cents)


def normalize_unit_cost(source, context):
    readings = price_readings(source)
    if not readings or not COST_CEILING.search(source) or not SALE_PRICE.search(context):
        return source
    if re.search(r'\b(?:thousand|million|billion)\b|\d\s*[kmb]\b', context, re.I):
        return source
    spoken, decimal, whole = readings
    currency = spoken.split()[-1].rstrip('s')
    mark = re.escape(CURRENCY[currency])
    quotes = re.findall(rf'{mark}\s*({FIGURE})(?![\d.,]\d)|(?<![\w.,])({FIGURE})\s+{currency}s?\b', context, re.I)
    prices = {float((a or b).replace(',', '')) for a, b in quotes}
    if len(prices) != 1:
        return source
    # A per-unit cost ceiling near the selling price is useful evidence only
    # when the other reading would cost an order of magnitude more than retail.
    retail, small, large = prices.pop(), float(decimal), float(whole)
    if retail > 0 and retail * .1 <= small <= retail and large >= 10 * retail:
        return re.sub(re.escape(spoken), decimal + ' ' + currency + 's', source, count=1, flags=re.I)
    return source


class PriceContext:
    def __init__(self):
        self.recent = deque(maxlen=8)
        self.partial_label = None

    def _lookup(self, text, start):
        """Previews can read settled prices, but must never become price references."""
        if not PRICE.search(text) or not price_readings(text):
            return ''
        nearby = [line for end, line in self.recent if 0 <= start - end <= 60 and QUOTED_AMOUNT.search(line)]
        unit_prices = [line for line in nearby if UNIT_PRICE.search(line)]
        prices = ' '.join(unit_prices or nearby)[-600:]
        return prices if normalize_unit_cost(text, prices) != text else ''

    def for_preview(self, text, start, confirmed, previous=''):
        if wait_for_translation(text, previous):
            return None
        context = self._lookup(text, start)
        # A draft can rewrite "twelve fifty" as "1250". Don't guess a decimal
        # point from digits alone. Wait for the acoustic review in that case.
        if not confirmed and not context and COST_CEILING.search(text):
            return None
        return context

    def for_caption(self, caption):
        text = caption['text']
        context = self._lookup(text, caption['start'])
        # An acoustic cut can split "selling …" from "price is €25".
        # Rejoin only the adjacent label for later comparisons, never the captions.
        if self.partial_label and re.match(r'price\b', text, re.I):
            end, label = self.partial_label
            if 0 <= caption['start'] - end <= 1.5:
                text = label + ' ' + text
        self.partial_label = None
        if caption.get('incomplete'):
            label = text.rstrip('…. ').rpartition(' ')[2]
            if SALE_PRICE.fullmatch(label + ' price'):
                self.partial_label = (caption['end'], label)
        if PRICE.search(text):
            if self.recent and QUOTED_AMOUNT.search(text):
                end, previous = self.recent[-1]
                if 0 <= caption['start'] - end <= 1.5 and UNIT_PRICE.search(previous) and not QUOTED_AMOUNT.search(previous):
                    text = previous.rstrip('…. ') + ' ' + text
            self.recent.append((caption['end'], text))
        return context


def load_glossary():
    glossary_file = ROOT / 'glossary.json'
    glossary = json.loads(glossary_file.read_text(encoding='utf-8')) if glossary_file.exists() else {}
    if not isinstance(glossary, dict) or len(glossary) > 100 or any(not isinstance(k, str) or not isinstance(v, str) or not k or len(k) > 64 or len(v) > 64 for k, v in glossary.items()):
        raise ValueError('glossary.json must map up to 100 short English spellings to their canonical forms')
    return [(re.compile(r'(?<!\w)' + re.escape(term) + r'(?!\w)', re.IGNORECASE), spelling) for term, spelling in glossary.items()]


def normalize_terms(terms, text):
    # ASR often loses brand capitalization. Keep raw English captions
    # unchanged; only normalize known spellings before translation.
    for pattern, spelling in terms:
        text = pattern.sub(lambda _match: spelling, text)
    return text


def _kill_with_parent(process):
    """Windows: tie the server to this service so a forced stop cannot orphan it."""
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel32.CreateJobObjectW.restype = ctypes.c_void_p
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong]
    kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]

    class Basic(ctypes.Structure):
        _fields_ = [('PerProcessUserTimeLimit', ctypes.c_int64), ('PerJobUserTimeLimit', ctypes.c_int64),
                    ('LimitFlags', ctypes.c_uint32), ('MinimumWorkingSetSize', ctypes.c_size_t),
                    ('MaximumWorkingSetSize', ctypes.c_size_t), ('ActiveProcessLimit', ctypes.c_uint32),
                    ('Affinity', ctypes.c_size_t), ('PriorityClass', ctypes.c_uint32), ('SchedulingClass', ctypes.c_uint32)]

    class Extended(ctypes.Structure):
        _fields_ = [('BasicLimitInformation', Basic), ('IoInfo', ctypes.c_uint64 * 6),
                    ('ProcessMemoryLimit', ctypes.c_size_t), ('JobMemoryLimit', ctypes.c_size_t),
                    ('PeakProcessMemoryUsed', ctypes.c_size_t), ('PeakJobMemoryUsed', ctypes.c_size_t)]

    job = kernel32.CreateJobObjectW(None, None)
    limits = Extended()
    limits.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    handle = kernel32.OpenProcess(0x0101, False, process.pid)  # PROCESS_SET_QUOTA | PROCESS_TERMINATE
    ok = job and handle and kernel32.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)) \
        and kernel32.AssignProcessToJobObject(job, handle)
    if handle:
        kernel32.CloseHandle(handle)
    if not ok:
        log.warning('Translator process is not tied to the service (error %s)', ctypes.get_last_error())
    # The job handle stays open for the service's lifetime; closing it kills the server.
    return job


class LlamaTranslator:
    """HY-MT in a private llama.cpp server listening only on localhost."""
    PROMPT = '将以下文本翻译为中文，注意只需要输出翻译后的结果，不要额外解释：\n\n{text}'
    START_TIMEOUT = 90

    def __init__(self):
        manifest = json.loads((ROOT / 'models/llm/manifest.json').read_text(encoding='utf-8'))
        self.name = manifest['name']
        self.model = ROOT / manifest['model']
        self.server = ROOT / manifest['server']
        if not self.model.exists() or not self.server.exists():
            raise RuntimeError('Local translation model missing; run setup again.')
        self.terms = load_glossary()
        self.client = httpx.Client(timeout=20)
        self.process = None
        self.job = None
        self.gpu = True
        self._start()

    def _start(self):
        # GPU first (Vulkan on Windows, Metal on macOS); CPU if the driver refuses.
        for gpu in ([self.gpu, False] if self.gpu else [False]):
            try:
                self._launch(gpu)
                self.gpu = gpu
                self.translate('Warm up the translation model.')
                return
            except Exception:
                log.warning('llama.cpp %s start failed', 'GPU' if gpu else 'CPU', exc_info=True)
                self._stop()
        raise RuntimeError('Local translation server could not start; see .nimdaydu/translator.log')

    def _launch(self, gpu):
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            self.port = probe.getsockname()[1]
        arguments = [str(self.server), '-m', str(self.model), '--host', '127.0.0.1', '--port', str(self.port),
                     '-c', '2048', '-np', '1', '--jinja', '--no-webui', '-ngl', '99' if gpu else '0', '-t', '4']
        logs = (ROOT / '.nimdaydu').resolve()
        logs.mkdir(exist_ok=True)
        output = (logs / 'translator.log').open('w', encoding='utf-8')
        if IS_WINDOWS:
            # Below the recognizer: if translation lands on the CPU, captions still keep up.
            flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS
            self.process = subprocess.Popen(arguments, stdout=output, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                            cwd=self.server.parent, creationflags=flags)
            self.job = _kill_with_parent(self.process)
        else:
            # nice execs the server in place, so the PID stays the server's own.
            self.process = subprocess.Popen(['/usr/bin/nice', '-n', '5', *arguments], stdout=output, stderr=subprocess.STDOUT,
                                            stdin=subprocess.DEVNULL, cwd=self.server.parent)
        output.close()
        deadline = time.monotonic() + self.START_TIMEOUT
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise RuntimeError(f'llama-server exited with {self.process.returncode}')
            try:
                if self.client.get(f'http://127.0.0.1:{self.port}/health', timeout=2).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(.25)
        raise RuntimeError('llama-server did not become ready')

    def translate(self, text: str, context: str = '') -> str:
        if self.process is None or self.process.poll() is not None:
            log.warning('Local translation server stopped; restarting')
            self._stop()
            self._start()
        source = normalize_terms(self.terms, text.strip())
        if context:
            source = normalize_unit_cost(source, context)
        response = self.client.post(f'http://127.0.0.1:{self.port}/v1/chat/completions', json={
            'messages': [{'role': 'user', 'content': self.PROMPT.format(text=source)}],
            'max_tokens': min(1024, max(64, len(source) * 2)),
            'temperature': 0, 'top_k': 1, 'repeat_penalty': 1.05})
        response.raise_for_status()
        output = response.json()['choices'][0]['message']['content'].strip()
        if not output:
            raise RuntimeError('Empty translation')
        return output

    def _stop(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(5)
            except subprocess.TimeoutExpired:
                self.process.kill()
        self.process = None
        if self.job:
            ctypes.WinDLL('kernel32').CloseHandle(ctypes.c_void_p(self.job))
            self.job = None

    def close(self):
        self._stop()
        self.client.close()


def create_translator():
    return LlamaTranslator()
