#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from types import SimpleNamespace

import pytest

from chatbot.openai_chat import AISettingsSnapshot, build_openai_input, stream_openai_response
from chatbot.chat_handlers import handle_chat_stream


def test_openai_completed_event_does_not_wait_for_transport_eof():
    def events():
        yield SimpleNamespace(type='response.output_text.delta', delta='답변')
        yield SimpleNamespace(type='response.completed', response=SimpleNamespace(usage=None))
        pytest.fail('완료 이벤트 뒤에 추가 네트워크 읽기가 발생했습니다.')

    client = SimpleNamespace(responses=SimpleNamespace(create=lambda **_: events()))
    response = stream_openai_response(client, 'model', None, [], ['질문'], 'session')
    assert next(response)['chunk'] == '답변'
    with pytest.raises(StopIteration) as completed:
        next(response)
    assert completed.value.value[0] == '답변'


def test_gemini_stream_preparation_uses_supplied_snapshot(monkeypatch):
    import chatbot.chat_handlers as handlers

    snapshot = AISettingsSnapshot({'CHATBOT_AI_PROVIDER': 'gemini'})
    seen = []
    client = object()
    bot = SimpleNamespace(
        current_model_name='gemini-model', user_id='test',
        _prepare_chat_request=lambda **kwargs: (seen.append(kwargs.get('ai_settings')) or client, 'session', None, None, None),
        _build_chat_payload=lambda **kwargs: ([], ['질문'], 'fixture-generation'),
        _verify_chat_history=lambda *_: None,
        _persist_chat_history=lambda *args, **kwargs: None,
        _normalize_markdown_response=lambda text: text,
    )
    def fake_stream(**kwargs):
        yield {'chunk': '답변'}
        return '답변', {}, None
    monkeypatch.setattr(handlers, 'run_stream_response', fake_stream)
    assert list(handle_chat_stream(bot, '질문', ai_settings=snapshot))[-1]['done'] is True
    assert seen == [snapshot]


def test_openai_input_preserves_history_and_image():
    messages = build_openai_input(
        [{'role': 'user', 'parts': ['질문']}, {'role': 'model', 'parts': ['답변']}],
        [{'mime_type': 'image/png', 'data': b'abc'}, '새 질문'],
    )
    assert [item['role'] for item in messages] == ['user', 'assistant', 'user']
    assert messages[-1]['content'][0]['image_url'] == 'data:image/png;base64,YWJj'


def test_openai_and_claude_use_text_from_reloaded_sqlite_history(monkeypatch, tmp_path):
    from chatbot.claude_chat import stream_claude_response
    from chatbot.storage import HistoryManager

    writer = HistoryManager('writer', data_dir=tmp_path)
    session_id = writer.create_session(owner_id='fixture')
    assert writer.add_messages(session_id, [('user', '이전 질문'), ('model', '이전 답변')])
    history = HistoryManager('reader', data_dir=tmp_path).get_messages(session_id)
    expected = [{'role': 'user', 'content': '이전 질문'}, {'role': 'assistant', 'content': '이전 답변'}]
    sent = []

    def claude_provider(client, key, payload, *, before_request=None):
        sent.append(payload['messages'])
        yield '후속 답변'
        return {}

    monkeypatch.setattr('chatbot.claude_chat.stream_text', claude_provider)
    list(stream_claude_response(None, 'fixture', 'model', None, history, ['후속 질문'], session_id))
    assert build_openai_input(history, ['후속 질문'])[:-1] == expected
    assert sent == [[*expected, {'role': 'user', 'content': '후속 질문'}]]


def test_openai_rejects_unsupported_attachment():
    with pytest.raises(ValueError, match='지원하지 않는'):
        build_openai_input([], [{'mime_type': 'application/zip', 'data': b'abc'}])


@pytest.mark.parametrize('mime_type, extension', [
    ('application/vnd.ms-excel', 'xls'),
    ('application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', 'xlsx'),
])
def test_openai_input_includes_spreadsheet(mime_type, extension):
    messages = build_openai_input([], [{'mime_type': mime_type, 'data': b'abc'}])
    assert messages[-1]['content'][0] == {
        'type': 'input_file', 'filename': f'attachment.{extension}',
        'file_data': f'data:{mime_type};base64,YWJj',
    }


def test_settings_snapshot_repr_hides_secret():
    assert 'secret-value' not in repr(AISettingsSnapshot({'OPENAI_API_KEY': 'secret-value'}))


def test_personal_plan_client_uses_only_the_connections_token(monkeypatch):
    import httpx
    from openai import OpenAI

    from chatbot.core_command_mixin import CoreCommandMixin

    calls = []
    monkeypatch.setenv('OPENAI_ORG_ID', 'server-organization-fixture')
    monkeypatch.setenv('OPENAI_PROJECT_ID', 'server-project-fixture')

    def respond(request):
        calls.append(request)
        return httpx.Response(429, json={'error': {'message': 'fixture'}})

    def create_client(**kwargs):
        # Pin all transport to the mock even if the code under test provides its own client.
        transport_client = kwargs.pop('http_client', None)
        if transport_client is not None:
            transport_client.close()
        return OpenAI(**kwargs, http_client=httpx.Client(transport=httpx.MockTransport(respond)))

    monkeypatch.setattr('openai.OpenAI', create_client)
    settings = AISettingsSnapshot({'CHATBOT_AI_PROVIDER': 'openai', 'OPENAI_API_KEY': 'project-fixture'},
                                  personal_token='user-fixture', personal_model='connected-model')
    client, error = CoreCommandMixin()._resolve_active_client(None, settings)
    assert error is None
    with client, pytest.raises(RuntimeError, match='호출 한도'):
        list(stream_openai_response(client, 'model', None, [], ['질문'], 'session'))
    assert len(calls) == 1
    assert str(calls[0].url) == 'https://api.openai.com/v1/responses'
    assert calls[0].headers['Authorization'] == 'Bearer user-fixture'
    assert 'OpenAI-Organization' not in calls[0].headers
    assert 'OpenAI-Project' not in calls[0].headers
    assert 'user-fixture' not in repr(settings)


def test_stale_personal_history_stops_before_recording_or_sending_turn():
    from chatbot.chat_handlers import _project_stream

    def forbidden(*args, **kwargs):
        pytest.fail('이력이 바뀐 턴은 기록하거나 공급자에게 전송하면 안 됩니다.')

    def stale_history():
        raise ValueError('테스트 이력 변경')

    client = SimpleNamespace(responses=SimpleNamespace(create=forbidden))
    settings = AISettingsSnapshot({'CHATBOT_AI_PROVIDER': 'openai'}, 'token', 'model', forbidden)
    with pytest.raises(ValueError, match='테스트 이력 변경'):
        list(_project_stream('openai', client, settings, None, 'model', [], ['질문'], 'session',
                             before_request=stale_history))


def test_revoked_personal_plan_blocks_the_actual_provider_dispatch():
    from chatbot.chat_handlers import _project_stream
    from services.personal_plan_chat import PersonalPlanUnavailable

    def validate():
        raise PersonalPlanUnavailable('PERSONAL_PLAN_RECONNECT', 409, '다시 연결해 주세요.')

    def provider_call(**_kwargs):
        pytest.fail('해제된 연결이 공급자에게 호출되면 안 됩니다.')

    settings = AISettingsSnapshot({'CHATBOT_AI_PROVIDER': 'openai'}, 'fixture-token', 'fixture-model', validate)
    client = SimpleNamespace(responses=SimpleNamespace(create=provider_call))
    with pytest.raises(PersonalPlanUnavailable, match='다시 연결'):
        list(_project_stream('openai', client, settings, None, 'fixture-model', [], ['질문'], 'session'))


@pytest.mark.parametrize(('status', 'provider_code', 'expected', 'pause'), [
    (429, 'subscription_sharing_usage_limit_exceeded', 'PERSONAL_PLAN_RATE_LIMITED', 12),
    (503, 'subscription_sharing_usage_unavailable', 'PERSONAL_PLAN_USAGE_UNAVAILABLE', None),
    (401, 'subscription_sharing_invalid_user', 'PERSONAL_PLAN_RECONNECT', None),
    (403, 'subscription_sharing_user_not_eligible', 'PERSONAL_PLAN_NOT_ELIGIBLE', None),
])
def test_personal_provider_failure_keeps_safe_recovery_code_in_sse(status, provider_code, expected, pause):
    import httpx
    from openai import OpenAI

    waits, sent, stored = [], [], []

    def provider(request):
        sent.append(request.url.path)
        return httpx.Response(status, headers={'Retry-After': '12'},
                              json={'error': {'code': provider_code, 'message': 'private upstream detail'}})

    settings = AISettingsSnapshot({'CHATBOT_AI_PROVIDER': 'openai'}, 'fixture-token', 'fixture-model',
                                  lambda: None, waits.append)
    with OpenAI(api_key='fixture-token', max_retries=0, http_client=httpx.Client(transport=httpx.MockTransport(provider))) as client:
        bot = SimpleNamespace(
            _prepare_chat_request=lambda **kwargs: (client, 'fixture', None, None, None),
            _build_chat_payload=lambda **kwargs: ([], ['질문'], 'fixture-generation'),
            _verify_chat_history=lambda *_: None,
            _persist_chat_history=lambda *args, **kwargs: stored.append(args),
        )
        terminal = list(handle_chat_stream(bot, '질문', ai_settings=settings))[-1]
    assert terminal['done'] is True
    assert terminal['code'] == expected
    assert terminal.get('retry_after') == pause
    assert 'private upstream detail' not in terminal['error']
    assert sent == ['/v1/responses']
    assert not stored
    assert waits == ([pause] if pause is not None else [])


def test_personal_limit_inside_provider_stream_uses_local_cooldown():
    from services.personal_plan_chat import PersonalPlanUnavailable

    waits = []
    events = iter([SimpleNamespace(type='error', code='subscription_sharing_usage_limit_exceeded')])
    client = SimpleNamespace(responses=SimpleNamespace(create=lambda **_: events))
    with pytest.raises(PersonalPlanUnavailable) as failed:
        list(stream_openai_response(client, 'model', None, [], ['질문'], 'session', on_rate_limit=waits.append))
    assert failed.value.code == 'PERSONAL_PLAN_RATE_LIMITED'
    assert failed.value.retry_after == 30
    assert waits == [30]


def test_personal_stream_deadline_counts_heartbeats_that_the_sdk_does_not_expose(monkeypatch):
    import httpx

    from chatbot import openai_chat
    from chatbot.core_command_mixin import CoreCommandMixin
    from services.personal_plan_chat import PersonalPlanUnavailable

    clock = 10.0
    closed = []

    class Heartbeats(httpx.SyncByteStream):
        def __iter__(self):
            nonlocal clock
            for elapsed in (10, 40, 70, 100, 120, 130):
                clock = 10.0 + elapsed
                yield b': heartbeat\n\n'
            pytest.fail('종료 시각 이후 공급자 스트림을 계속 읽으면 안 됩니다.')

        def close(self):
            closed.append(True)

    def fake_transport(self, request):
        return httpx.Response(200, headers={'Content-Type': 'text/event-stream'}, stream=Heartbeats())

    monkeypatch.setattr(openai_chat, 'monotonic', lambda: clock, raising=False)
    monkeypatch.setattr(httpx.HTTPTransport, 'handle_request', fake_transport)
    settings = AISettingsSnapshot({'CHATBOT_AI_PROVIDER': 'openai'}, 'fixture-token', 'fixture-model')
    client, error = CoreCommandMixin()._resolve_active_client(None, settings)
    assert error is None
    with client, pytest.raises(PersonalPlanUnavailable) as failure:
        list(stream_openai_response(client, 'fixture-model', None, [], ['질문'], 'session'))
    assert failure.value.code == 'PERSONAL_PLAN_TIMEOUT'
    assert clock == 130.0
    assert closed == [True]


def test_sdk_raised_sse_rate_limit_persists_cooldown():
    import json

    import httpx
    from openai import OpenAI

    from services.personal_plan_chat import PersonalPlanUnavailable

    waits = []
    failure = {'error': {'code': 'subscription_sharing_usage_limit_exceeded', 'message': 'private fixture detail'}}

    def provider(_request):
        return httpx.Response(200, headers={'Content-Type': 'text/event-stream'},
                              content=f'event: error\ndata: {json.dumps(failure)}\n\n'.encode())

    with OpenAI(api_key='fixture', max_retries=0, http_client=httpx.Client(transport=httpx.MockTransport(provider))) as client:
        with pytest.raises(PersonalPlanUnavailable) as caught:
            list(stream_openai_response(client, 'model', None, [], ['질문'], 'session', on_rate_limit=waits.append))
    assert caught.value.code == 'PERSONAL_PLAN_RATE_LIMITED'
    assert caught.value.retry_after == 30
    assert 'private fixture detail' not in str(caught.value)
    assert waits == [30]


@pytest.mark.parametrize('completed', [True, False])
def test_openai_stream_close_failure_preserves_completion_or_ratelimit(completed):
    from services.personal_plan_chat import PersonalPlanUnavailable

    class Events:
        def __iter__(self):
            if completed:
                yield SimpleNamespace(type='response.output_text.delta', delta='답변')
                yield SimpleNamespace(type='response.completed', response=SimpleNamespace(usage=None))
            else:
                yield SimpleNamespace(type='error', code='subscription_sharing_usage_limit_exceeded')

        def close(self):
            raise OSError('fixture close failed')

    waits = []
    client = SimpleNamespace(responses=SimpleNamespace(create=lambda **_: Events()))
    response = stream_openai_response(client, 'model', None, [], ['질문'], 'session', on_rate_limit=waits.append)
    if completed:
        assert next(response)['chunk'] == '답변'
        with pytest.raises(StopIteration) as ended:
            next(response)
        assert ended.value.value[0] == '답변'
    else:
        with pytest.raises(PersonalPlanUnavailable) as failed:
            next(response)
        assert failed.value.code == 'PERSONAL_PLAN_RATE_LIMITED'
        assert waits == [30]


def test_provider_429_persists_retry_after_before_releasing_turn(tmp_path, monkeypatch):
    import httpx
    from cryptography.fernet import Fernet
    from openai import OpenAI

    from chatbot.chat_handlers import _project_stream
    from services import personal_plan_chat
    from services.personal_plan_store import PersonalPlanStore

    clock = 100.0
    monkeypatch.setattr(personal_plan_chat, 'time', SimpleNamespace(time=lambda: clock))
    store = PersonalPlanStore(tmp_path / 'plan.sqlite3', Fernet.generate_key())
    link = store.connect('owner', 'registration', 'access', 'refresh', 2_000)
    store.select(link, 'owner', True)
    backend = personal_plan_chat.StoredPersonalPlanBackend(store, lambda _: 'model')
    turn = backend.admit('owner', 'first', vcp=False)
    calls = []

    def respond(request):
        calls.append(request.url.path)
        return httpx.Response(429, headers={'Retry-After': '45'}, json={'error': {'message': 'fixture'}})

    try:
        settings = AISettingsSnapshot({'CHATBOT_AI_PROVIDER': 'openai'}, turn.access_token, turn.model, turn.validate, turn.pause)
        with OpenAI(api_key='fixture', max_retries=0, http_client=httpx.Client(transport=httpx.MockTransport(respond))) as client:
            with pytest.raises(RuntimeError, match='호출 한도'):
                list(_project_stream('openai', client, settings, None, 'model', [], ['질문'], 'fixture'))
    finally:
        turn.release()
    assert calls == ['/v1/responses']
    clock = 144.0
    with pytest.raises(personal_plan_chat.PersonalPlanUnavailable) as failed:
        backend.admit('owner', 'second', vcp=True)
    assert failed.value.code == 'PERSONAL_PLAN_RATE_LIMITED'
    clock = 145.0
    backend.admit('owner', 'second', vcp=True).release()


def test_openai_stream_requires_completion():
    client = SimpleNamespace(responses=SimpleNamespace(create=lambda **kwargs: iter([
        SimpleNamespace(type='response.output_text.delta', delta='답변'),
    ])))
    stream = stream_openai_response(client, 'test-model', 'low', [], ['질문'], 'session')
    assert next(stream)['chunk'] == '답변'
    with pytest.raises(RuntimeError, match='완료'):
        next(stream)


@pytest.mark.parametrize('event_type', ['error', 'response.failed'])
def test_openai_credit_limit_after_partial_answer_is_explicit(event_type):
    event = SimpleNamespace(type=event_type, code='credit_balance_exhausted')
    if event_type == 'response.failed':
        event.response = SimpleNamespace(error=SimpleNamespace(code='credit_balance_exhausted'))
    client = SimpleNamespace(responses=SimpleNamespace(create=lambda **kwargs: iter([
        SimpleNamespace(type='response.output_text.delta', delta='부분 답변'), event,
    ])))
    stream = stream_openai_response(client, 'test-model', 'low', [], ['질문'], 'session')
    assert next(stream)['chunk'] == '부분 답변'
    with pytest.raises(RuntimeError, match='크레딧'):
        next(stream)


def test_openai_http_credit_error_is_sanitized_and_not_retried():
    import httpx
    from openai import OpenAI

    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(429, json={'error': {'code': 'credit_balance_exhausted', 'message': 'private upstream detail'}})

    with OpenAI(api_key='test-only-key', max_retries=0,
                http_client=httpx.Client(transport=httpx.MockTransport(respond))) as client:
        with pytest.raises(RuntimeError, match='크레딧') as caught:
            list(stream_openai_response(client, 'test-model', 'low', [], ['질문'], 'session'))
    assert 'private upstream detail' not in str(caught.value)
    assert len(calls) == 1


def test_openai_stream_emits_answer_and_usage():
    calls = []
    usage = SimpleNamespace(input_tokens=4, output_tokens=2, total_tokens=6)
    events = [
        SimpleNamespace(type='response.output_text.delta', delta='답변'),
        SimpleNamespace(type='response.completed', response=SimpleNamespace(usage=usage)),
    ]
    def create(**kwargs):
        calls.append(kwargs)
        return iter(events)

    stream = stream_openai_response(SimpleNamespace(responses=SimpleNamespace(create=create)), 'test-model', 'low', [], ['질문'], 'session')
    assert next(stream)['answer_chunk'] == '답변'
    with pytest.raises(StopIteration) as result:
        next(stream)
    assert result.value.value == ('답변', {'prompt_token_count': 4, 'candidates_token_count': 2, 'total_token_count': 6})
    assert calls[0]['reasoning'] == {'effort': 'low'}
    assert calls[0]['store'] is False


def test_vcp_consult_uses_its_profile_and_saves_success():
    requests = []
    settings = {
        'CHATBOT_AI_PROVIDER': 'openai',
        'OPENAI_API_KEY': 'fake',
        'CHATBOT_OPENAI_MODEL': 'chat-model',
        'VCP_CONSULT_OPENAI_MODEL': 'vcp-model',
        'VCP_CONSULT_OPENAI_REASONING_EFFORT': 'high',
    }
    def create(**kwargs):
        requests.append(kwargs)
        return iter([
            SimpleNamespace(type='response.output_text.delta', delta='상담 답변'),
            SimpleNamespace(type='response.completed', response=SimpleNamespace(usage=None)),
        ])

    saved = []
    client = SimpleNamespace(responses=SimpleNamespace(create=create))
    bot = SimpleNamespace(
        current_model_name='gemini', user_id='test',
        _prepare_chat_request=lambda **kwargs: (client, 'session', None, None, None),
        _build_chat_payload=lambda **kwargs: ([], ['질문'], 'fixture-generation'),
        _verify_chat_history=lambda *_: None,
        _persist_chat_history=lambda *args, **kwargs: saved.append(args),
    )
    events = list(handle_chat_stream(bot, '질문', persona='vcp', ai_settings=AISettingsSnapshot(settings)))
    assert requests[0]['model'] == 'vcp-model'
    assert requests[0]['reasoning'] == {'effort': 'high'}
    assert events[-1]['done'] is True
    assert saved[0][-1] == '상담 답변'


def test_openai_stream_failure_does_not_save_history():
    settings = {'CHATBOT_AI_PROVIDER': 'openai', 'OPENAI_API_KEY': 'fake'}
    client = SimpleNamespace(responses=SimpleNamespace(create=lambda **kwargs: iter([
        SimpleNamespace(type='response.output_text.delta', delta='일부 답변'),
        SimpleNamespace(type='response.failed'),
    ])))
    saved = []
    bot = SimpleNamespace(
        current_model_name='gemini', user_id='test',
        _prepare_chat_request=lambda **kwargs: (client, 'session', None, None, None),
        _build_chat_payload=lambda **kwargs: ([], ['질문'], 'fixture-generation'),
        _verify_chat_history=lambda *_: None,
        _persist_chat_history=lambda *args, **kwargs: saved.append(args),
    )
    events = list(handle_chat_stream(bot, '질문', ai_settings=AISettingsSnapshot(settings)))
    assert events[-1]['error']
    assert not saved
