import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from nimdaydu.app import create_app
from nimdaydu.config import ROOT
from test_protocol import frame


class FakeEngine:
    def __init__(self, model):
        self.emit = lambda _: None
        self.active = False
        self.epoch = 0
        self.offset = 0

    def begin(self, emit):
        self.emit = emit
        self.epoch = 0

    def audio(self, packet, rate, behind=False):
        self.offset = packet.offset / rate
        if not self.active:
            self.active = True
            self.epoch += 1
        self.emit({'type': 'caption', 'id': str(self.epoch), 'revision': 1, 'text': 'Hello Discord', 'final': False, 'start': packet.offset / rate, 'end': (packet.offset + len(packet.samples)) / rate})

    def pause(self):
        if self.active:
            self.emit({'type': 'caption', 'id': str(self.epoch), 'revision': 2, 'text': 'Hello Discord.', 'final': True, 'start': self.offset, 'end': self.offset + 0.08})
        self.active = False

    def finish(self):
        self.pause()

    def close(self):
        self.finish()


class FakeTranslator:
    name = 'Fake-MT'

    def __init__(self):
        self.contexts = []

    def translate(self, text, context=()):
        self.contexts.append(list(context))
        return '你好，Discord。'


@pytest.fixture
def service(tmp_path):
    app = create_app(FakeEngine, tmp_path, FakeTranslator)
    token = json.loads((tmp_path / 'config.json').read_text())['token']
    with TestClient(app, base_url='http://127.0.0.1') as client:
        yield client, token


def hello(ws, token):
    ws.send_json({'type': 'hello', 'token': token, 'sampleRate': 16000})


def receive_kind(ws, kind):
    for _ in range(12):
        message = ws.receive_json()
        if message['type'] == kind:
            return message
        assert message['type'] != 'error', message
    raise AssertionError(f'Expected {kind}')


def test_health_and_capabilities_require_correct_local_token(service):
    client, token = service
    assert client.get('/health').json()['ready'] is True
    assert client.get('/capabilities').status_code == 401
    assert client.get('/health').json()['translationEngine'] is None
    assert client.get('/capabilities', headers={'Authorization': 'Bearer wrong'}).status_code == 401
    assert client.get('/capabilities', headers={'Authorization': f'Bearer {token}'}).status_code == 200
    assert client.get('/pairing', headers={'Origin': 'https://evil.example'}).status_code == 403
    assert client.get('/health', headers={'Host': 'evil.example'}).status_code == 400
    assert 'frame-ancestors' in client.get('/pairing').headers['content-security-policy']
    assert client.get('/health').headers.get('access-control-allow-origin') is None
    assert token not in client.get('/pairing').text


def test_bad_token_and_cross_origin_cannot_start_audio(service):
    client, token = service
    with client.websocket_connect('ws://127.0.0.1/audio') as ws:
        hello(ws, 'x' * 32)
        with pytest.raises(WebSocketDisconnect) as denied:
            ws.receive_json()
        assert denied.value.code == 1008
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect('ws://127.0.0.1/audio', headers={'Origin': 'https://evil.example'}):
            pass
    assert client.get('/health').json()['busy'] is False


def test_capture_pause_resume_stop_and_single_session_lock(service):
    client, token = service
    with client.websocket_connect('ws://127.0.0.1/audio', headers={'Origin': 'chrome-extension://local-test'}) as ws:
        hello(ws, token)
        assert ws.receive_json()['type'] == 'ready'
        with client.websocket_connect('ws://127.0.0.1/audio') as second:
            hello(second, token)
            assert second.receive_json()['type'] == 'error'
        ws.send_bytes(frame())
        assert ws.receive_json()['type'] == 'pending'
        assert ws.receive_json()['text'] == 'Hello Discord'
        ws.send_json({'type': 'pause'})
        sentence = receive_kind(ws, 'caption')
        assert sentence['final'] is True and sentence['preview']['text'] == ''
        assert ws.receive_json()['pending'] is False
        assert ws.receive_json()['state'] == 'paused'
        ws.send_json({'type': 'resume'})
        assert ws.receive_json()['state'] == 'capturing'
        ws.send_bytes(frame(1, 160000))
        assert ws.receive_json()['pending'] is True
        assert ws.receive_json()['type'] == 'preview'
        ws.send_json({'type': 'stop'})
        final = receive_kind(ws, 'caption')
        assert final['final'] is True and final['start'] == 10
        assert ws.receive_json()['pending'] is False
        assert ws.receive_json()['state'] == 'stopped'
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
        assert closed.value.code == 1000
    assert client.get('/health').json()['busy'] is False


def test_sequence_gap_closes_and_releases_engine(service):
    client, token = service
    with client.websocket_connect('ws://127.0.0.1/audio') as ws:
        hello(ws, token)
        ws.receive_json()
        ws.send_bytes(frame())
        ws.receive_json()
        ws.receive_json()
        ws.send_bytes(frame(2, 1280))
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
        assert closed.value.code == 1008
    assert client.get('/health').json()['busy'] is False


def test_local_translation_requires_authentication_and_uses_selected_model(service):
    client, token = service
    assert client.post('/translate', json={'text': 'Hello'}).status_code == 401
    result = client.post('/translate', headers={'Authorization': f'Bearer {token}'},
                         json={'text': 'Hello Discord'})
    body = result.json()
    assert (body['text'], body['engine']) == ('你好，Discord。', 'Fake-MT')
    assert body['modelMs'] >= 0 and body['queueMs'] >= 0
    assert client.get('/health').json()['translationEngine'] == 'Fake-MT'
    assert client.post('/translate', headers={'Authorization': f'Bearer {token}'},
                       json={'text': 'Hello', 'provider': 'deepseek'}).status_code == 422


def test_auto_connect_only_exposes_token_to_fixed_extension_origin(service):
    client, token = service
    identity = json.loads((ROOT / 'extension/identity.json').read_text())
    origin = 'chrome-extension://' + identity['extensionId']
    for denied in (None, 'chrome-extension://another-extension', origin + '.evil', 'https://evil.example'):
        headers = {'Origin': denied} if denied else {}
        response = client.post('/connect', headers=headers, json={'extensionId': identity['extensionId']})
        assert response.status_code == 403
        assert token not in response.text
    response = client.post('/connect', headers={'Origin': origin}, json={})
    assert response.json()['token'] == token
    assert response.headers['access-control-allow-origin'] == origin
    preflight = client.options('/connect', headers={'Origin': origin})
    assert preflight.headers['access-control-allow-methods'] == 'POST'


def test_autosave_api_preserves_late_chinese_and_requires_origin_and_token(service):
    client, token = service
    origin = 'chrome-extension://' + json.loads((ROOT / 'extension/identity.json').read_text())['extensionId']
    headers = {'Origin': origin, 'Authorization': f'Bearer {token}'}
    directory = Path(client.post('/connect', headers={'Origin': origin}).json()['outputDirectory'])
    with client.websocket_connect('ws://127.0.0.1/audio') as ws:
        ws.send_json({'type': 'hello', 'token': token, 'sampleRate': 16000,
                      'source': {'title': 'Daily project discussion', 'site': 'Discord', 'host': 'discord.com'}})
        key = ws.receive_json()['sessionId']
        ws.send_bytes(frame()); receive_kind(ws, 'preview')
        ws.send_json({'type': 'stop'}); caption = receive_kind(ws, 'caption'); receive_kind(ws, 'state')
    file = next(directory.rglob('session.json'))
    assert json.loads(file.read_text(encoding='utf-8'))['captions'][0]['text'] == caption['text']
    endpoint = f'/outputs/{key}/translations'
    payload = {'updates': [{'id': caption['id'], 'revision': caption['revision'], 'text': '完整译文。'}]}
    assert client.post(endpoint, json=payload).status_code == 403
    assert client.post(endpoint, headers={'Origin': origin}, json=payload).status_code == 401
    assert client.post(endpoint, headers={**headers, 'Origin': 'chrome-extension://other'}, json=payload).status_code == 403
    assert client.post(endpoint, headers=headers, json=payload).json() == {'ok': True}
    saved = json.loads(file.read_text(encoding='utf-8'))
    assert saved['captions'][0]['translation'] == '完整译文。'
    assert saved['status'] == 'stopped' and saved['source']['site'] == 'Discord'
    assert token not in file.read_text(encoding='utf-8')
    assert client.post('/outputs/not-a-uuid/settings', headers=headers, json={'enabled': True}).status_code == 422


def test_capture_with_saving_disabled_still_transcribes_without_creating_output(service):
    client, token = service
    origin = 'chrome-extension://' + json.loads((ROOT / 'extension/identity.json').read_text())['extensionId']
    directory = Path(client.post('/connect', headers={'Origin': origin}).json()['outputDirectory'])
    with client.websocket_connect('ws://127.0.0.1/audio') as ws:
        ws.send_json({'type': 'hello', 'token': token, 'sampleRate': 16000, 'autoSave': False})
        ws.receive_json(); ws.send_bytes(frame()); receive_kind(ws, 'preview')
        ws.send_json({'type': 'stop'}); assert receive_kind(ws, 'caption')['text'] == 'Hello Discord…'
        receive_kind(ws, 'state')
    assert not directory.exists()


def test_asr_selection_is_authenticated_persisted_and_rejected_during_capture(service):
    client, token = service
    origin = 'chrome-extension://' + json.loads((ROOT / 'extension/identity.json').read_text())['extensionId']
    headers = {'Origin': origin, 'Authorization': f'Bearer {token}'}
    assert client.post('/models/asr', json={'model': 'medium'}).status_code == 403
    assert client.post('/models/asr', headers={'Origin': origin}, json={'model': 'medium'}).status_code == 401
    assert client.post('/models/asr', headers=headers, json={'model': '../../other'}).status_code == 422
    assert client.post('/models/asr', headers=headers, json={'model': 'medium'}).json() == {'model': 'medium', 'ready': True}
    assert client.get('/health').json()['model'] == 'medium'
    with client.websocket_connect('ws://127.0.0.1/audio') as ws:
        hello(ws, token); assert ws.receive_json()['type'] == 'ready'
        assert client.post('/models/asr', headers=headers, json={'model': 'hybrid'}).status_code == 409
        ws.send_json({'type': 'stop'}); receive_kind(ws, 'state')
    assert client.get('/health').json()['model'] == 'medium'


def test_missing_asr_replacement_keeps_the_working_model(tmp_path):
    def factory(model):
        if model == 'hybrid':
            raise RuntimeError('Synthetic missing weights')
        return FakeEngine(model)
    app = create_app(factory, tmp_path, FakeTranslator)
    token = json.loads((tmp_path / 'config.json').read_text())['token']
    origin = 'chrome-extension://' + json.loads((ROOT / 'extension/identity.json').read_text())['extensionId']
    with TestClient(app, base_url='http://127.0.0.1') as client:
        previous = client.get('/health').json()['model']
        response = client.post('/models/asr', headers={'Origin': origin, 'Authorization': f'Bearer {token}'}, json={'model': 'hybrid'})
        assert response.status_code == 503
        assert client.get('/health').json()['ready'] is True
        assert client.get('/health').json()['model'] == previous
        assert not (tmp_path / 'asr-model.json').exists()


def test_model_selection_survives_restart_and_accepts_windows_setup_utf8_bom(tmp_path, monkeypatch):
    from nimdaydu.config import load_settings
    monkeypatch.setenv('NIMDAYDU_MODEL', 'small')
    load_settings(tmp_path)
    (tmp_path / 'asr-model.json').write_text(json.dumps({'model': 'hybrid'}), encoding='utf-8-sig')
    assert load_settings(tmp_path).model == 'hybrid'


def test_removed_provider_settings_are_unavailable(service):
    client, token = service
    assert client.post('/providers/deepseek', headers={'Authorization': f'Bearer {token}'},
                       json={'key': 'test-only-key'}).status_code == 404


def test_settled_captions_wait_for_the_model_while_live_drafts_give_way(tmp_path):
    import threading, time
    gate = threading.Event()
    calls = []

    class SlowTranslator(FakeTranslator):
        def translate(self, text, context=()):
            calls.append(text)
            if text == 'First.':
                gate.wait(2)
            return text

    app = create_app(FakeEngine, tmp_path, SlowTranslator)
    token = json.loads((tmp_path / 'config.json').read_text())['token']
    headers = {'Authorization': f'Bearer {token}'}
    with TestClient(app, base_url='http://127.0.0.1') as client:
        results = {}
        def settled(text):
            results[text] = client.post('/translate', headers=headers, json={'text': text}).status_code
        first = threading.Thread(target=settled, args=('First.',)); first.start()
        time.sleep(.2)
        second = threading.Thread(target=settled, args=('Second.',)); second.start()
        time.sleep(.2)
        draft = client.post('/translate', headers=headers, json={'text': 'Draft.', 'draft': True})
        assert draft.status_code == 429
        gate.set(); first.join(); second.join()
        assert results == {'First.': 200, 'Second.': 200}
        assert calls == ['First.', 'Second.']


def test_corrections_update_agent_file_reject_stale_translation_and_undo(service):
    client, token = service
    origin = 'chrome-extension://' + json.loads((ROOT / 'extension/identity.json').read_text())['extensionId']
    headers = {'Origin': origin, 'Authorization': 'Bearer ' + token}
    with client.websocket_connect('ws://127.0.0.1/audio') as ws:
        hello(ws, token)
        key = receive_kind(ws, 'ready')['sessionId']
        ws.send_bytes(frame()); receive_kind(ws, 'preview')
        ws.send_json({'type': 'stop'})
        caption = receive_kind(ws, 'caption'); receive_kind(ws, 'state')
    path = '/terms/' + key
    alias = caption['text'].split()[0]
    edit = {'id': caption['id'], 'alias': alias, 'replacement': 'NimDaydu', 'scope': 'remember'}
    assert client.post(path, headers=headers, json=edit).json()['captions'][0]['revision'] == 2
    late = {'id': caption['id'], 'revision': 1, 'text': '过期译文'}
    client.post('/outputs/' + key + '/translations', headers=headers, json={'updates': [late]})
    # Chrome can omit Origin on a read-only extension GET. The token remains required.
    assert client.get('/records/' + key).status_code == 401
    row = client.get('/records/' + key, headers={'Authorization': 'Bearer ' + token}).json()['captions'][0]
    assert 'NimDaydu' in row['text'] and 'translation' not in row
    assert row['recognizedText'] == caption['text']
    assert client.get('/records', params={'q': 'NimDaydu'}, headers=headers).json()[0]['sessionId'] == key
    restored = client.post(path, headers=headers, json={**edit, 'scope': 'undo'}).json()['captions'][0]
    assert restored['text'] == caption['text'] and restored['revision'] == 3


def test_file_keeps_recognizing_and_saves_english_if_translation_is_unavailable(tmp_path, monkeypatch):
    from importlib import import_module
    module = import_module('nimdaydu.app')
    def captions(_path, _model):
        for i, text in enumerate(('First sentence.', 'Second sentence.')):
            yield {'id': str(i), 'revision': 1, 'start': i, 'end': i + 1, 'text': text, 'final': True}
    def unavailable():
        raise RuntimeError('Model missing')
    monkeypatch.setattr(module, 'create_refiner', object)
    monkeypatch.setattr(module, 'file_captions', captions)
    with TestClient(create_app(FakeEngine, tmp_path, unavailable), base_url='http://127.0.0.1') as client:
        headers = {'Origin': 'chrome-extension://' + json.loads((ROOT / 'extension/identity.json').read_text())['extensionId']}
        headers['Authorization'] = 'Bearer ' + client.post('/connect', headers=headers).json()['token']
        events = [json.loads(line) for line in client.post('/import?title=meeting.wav', content=b'audio', headers=headers).text.splitlines()]
        assert [event['type'] for event in events] == ['caption', 'warning', 'caption', 'done']
        assert events[-1]['missingTranslations'] == 2
        saved = client.get('/records/' + events[-1]['sessionId'], headers=headers).json()
        assert [c['text'] for c in saved['captions']] == ['First sentence.', 'Second sentence.']


def test_file_sentences_cross_decoder_windows_but_not_silence():
    from nimdaydu.media import _file_units
    windows = [
        ([('Hello.', 1, 2), ('Due', 10, 11), ('October', 11, 12)], 0, 12),
        ([('9.', 12, 12.2), ('More', 23.5, 24)], 12, 24),
        ([('Next.', 30, 31)], 24, 36),
    ]
    assert list(_file_units(windows)) == [
        ('Hello.', 1, 2), ('Due October 9.', 10, 12.2), ('More', 23.5, 24), ('Next.', 30, 31),
    ]
