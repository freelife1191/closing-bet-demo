#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from types import SimpleNamespace

import pytest

from chatbot.openai_chat import AISettingsSnapshot, build_openai_input, stream_openai_response
from chatbot.chat_handlers import handle_chat_stream


def test_gemini_stream_preparation_uses_supplied_snapshot(monkeypatch):
    import chatbot.chat_handlers as handlers

    snapshot = AISettingsSnapshot({'CHATBOT_AI_PROVIDER': 'gemini'})
    seen = []
    client = object()
    bot = SimpleNamespace(
        current_model_name='gemini-model', user_id='test',
        _prepare_chat_request=lambda **kwargs: (seen.append(kwargs.get('ai_settings')) or client, 'session', None, None, None),
        _build_chat_payload=lambda **kwargs: ([], ['질문']),
        _persist_chat_history=lambda *args: None,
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
        _build_chat_payload=lambda **kwargs: ([], ['질문']),
        _persist_chat_history=lambda *args: saved.append(args),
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
        _build_chat_payload=lambda **kwargs: ([], ['질문']),
        _persist_chat_history=lambda *args: saved.append(args),
    )
    events = list(handle_chat_stream(bot, '질문', ai_settings=AISettingsSnapshot(settings)))
    assert events[-1]['error']
    assert not saved
