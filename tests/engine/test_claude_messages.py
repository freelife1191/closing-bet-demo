#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import json
import os
import subprocess
import sys
from importlib import import_module
from pathlib import Path

import httpx
import pytest

from engine.claude_messages import ClaudeError, generate_text, messages_request, stream_text


@pytest.fixture(autouse=True)
def isolated_rate_state(monkeypatch, tmp_path):
    monkeypatch.setenv('DATA_DIR', str(tmp_path))


def test_worker_429_blocks_same_key_before_transport_in_another_process(tmp_path):
    repo = Path(__file__).resolve().parents[2]
    script = """
import os
import httpx
from engine.claude_messages import ClaudeError, stream_text

def transport(request):
    if os.environ['QA_FIRST_WORKER'] == '0':
        raise AssertionError('Second worker must not call the provider during cooldown')
    return httpx.Response(429, headers={'Retry-After': '60'})

with httpx.Client(transport=httpx.MockTransport(transport)) as client:
    try:
        list(stream_text(client, 'shared-project-key', {}))
    except ClaudeError:
        pass
    else:
        raise AssertionError('Expected rate limit')
"""
    for worker in ('1', '0'):
        subprocess.run(
            [sys.executable, '-c', script], cwd=repo,
            env={**os.environ, 'DATA_DIR': str(tmp_path), 'QA_FIRST_WORKER': worker},
            check=True, capture_output=True, timeout=20,
        )


def test_project_spacing_and_cooldown_expiry(monkeypatch):
    from services import claude_rate_limit as limiter

    now = 1000.0
    monkeypatch.setattr(limiter.time, 'time', lambda: now)
    first = limiter.key_fingerprint('first-project')
    second = limiter.key_fingerprint('second-project')
    assert limiter.update_admission(first) == (0, False)
    assert limiter.update_admission(first) == (limiter.MIN_REQUEST_INTERVAL, False)
    limiter.update_admission(first, cooldown=10)
    assert limiter.update_admission(second) == (0, False)
    now += 9
    assert limiter.update_admission(first) == (1, True)
    now += 1
    assert limiter.update_admission(first) == (0, False)


@pytest.mark.parametrize('terminal', [True, False])
def test_claude_stream_requires_stop_and_reuses_project_model(terminal):
    events = [
        ('message_start', {'message': {'usage': {'input_tokens': 11}}}),
        ('content_block_delta', {'delta': {'type': 'text_delta', 'text': '답변'}}),
        ('message_delta', {'delta': {'stop_reason': 'end_turn'}, 'usage': {'output_tokens': 3}}),
    ]
    if terminal:
        events.append(('message_stop', {}))

    def respond(request):
        assert request.url == httpx.URL('https://api.anthropic.com/v1/messages')
        assert request.headers['x-api-key'] == 'dummy-key'
        payload = json.loads(request.content)
        assert payload['model'] == 'claude-sonnet-5-5'
        assert payload['output_config'] == {'effort': 'medium'}
        assert 'tools' not in payload
        data = ''.join(f'data: {json.dumps(dict(event, type=kind))}\n\n' for kind, event in events)
        return httpx.Response(200, text=data)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        payload = messages_request('claude-sonnet-5-5', 'medium', [{'role': 'user', 'content': '질문'}], 1024)
        stream = stream_text(client, 'dummy-key', payload)
        assert next(stream) == '답변'
        if terminal:
            with pytest.raises(StopIteration) as ended:
                next(stream)
            assert ended.value.value == {'prompt_token_count': 11, 'candidates_token_count': 3, 'total_token_count': 14}
        else:
            with pytest.raises(ClaudeError):
                next(stream)


def test_rate_limit_never_retries_or_exposes_provider_body():
    calls = []

    def respond(request):
        calls.append(request.url)
        return httpx.Response(429, headers={'Retry-After': '12'}, text='private provider detail')

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(ClaudeError) as caught:
            list(stream_text(client, 'rate-limited-project', {}))
        with pytest.raises(ClaudeError):
            list(stream_text(client, 'rate-limited-project', {}))
    assert len(calls) == 1
    assert caught.value.retry_after == '12'
    assert 'private provider detail' not in str(caught.value)


def test_claude_rechecks_after_spacing_wait_and_before_transport(monkeypatch):
    import engine.claude_messages as messages

    events = []
    waits = iter([0.25, 0])
    monkeypatch.setattr(messages, '_admission_wait', lambda *_: next(waits))
    monkeypatch.setattr(messages.time, 'sleep', lambda delay: events.append(("wait", delay)))

    def reject():
        events.append(("validate", None))
        raise ValueError('테스트 이력 변경')

    def transport(_):
        pytest.fail('대기 중 이력이 바뀌면 Claude를 호출하면 안 됩니다.')

    with httpx.Client(transport=httpx.MockTransport(transport)) as client:
        with pytest.raises(ValueError, match='테스트 이력 변경'):
            list(stream_text(client, 'fixture', {}, before_request=reject))
    assert events == [('wait', 0.25), ('validate', None)]


@pytest.mark.parametrize('reason', ['end_turn', 'max_tokens'])
async def test_batch_requires_complete_response(reason):
    def respond(request):
        assert request.headers['anthropic-version'] == '2026-10-21'
        assert 'stream' not in json.loads(request.content)
        return httpx.Response(200, json={'stop_reason': reason, 'content': [{'type': 'text', 'text': '결과'}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        if reason == 'end_turn':
            assert await generate_text(client, 'batch-project', {}, 1) == '결과'
        else:
            with pytest.raises(ClaudeError):
                await generate_text(client, 'batch-project', {}, 1)


def test_unsupported_chat_attachment_is_rejected_before_network():
    from chatbot.claude_chat import stream_claude_response

    def respond(_request):
        pytest.fail('첨부 파일은 공급자 호출 전에 거절해야 합니다.')

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(ClaudeError, match='첨부 파일'):
            list(stream_claude_response(client, 'dummy-key', 'claude-sonnet-5-5', 'low', [], [{'mime_type': 'image/png'}], 'test'))


@pytest.mark.parametrize('confidence', [78, 101])
async def test_claude_vcp_publishes_only_valid_structured_recommendations(monkeypatch, confidence):
    from engine.vcp_ai_analyzer import VCPMultiAIAnalyzer

    async def reply(_client, key, payload, _timeout):
        assert key == 'dummy-vcp-key'
        assert payload['output_config']['format']['type'] == 'json_schema'
        assert payload['output_config']['effort'] == 'low'
        return json.dumps({'action': 'BUY', 'confidence': confidence, 'reason': '수급과 변동성 수축을 확인했습니다.'})

    monkeypatch.setattr('engine.claude_messages.generate_text', reply)
    analyzer = VCPMultiAIAnalyzer({'VCP_AI_PROVIDERS': 'claude', 'ANTHROPIC_API_KEY': 'dummy-vcp-key'})
    result = await analyzer.analyze_stock('테스트 종목', {'ticker': '005930'})
    if confidence == 78:
        assert result['gpt_recommendation']['provider'] == 'claude'
        assert result['gpt_recommendation']['model'] == 'claude-sonnet-5-5'
    else:
        assert result['gpt_recommendation'] is None


async def test_vcp_batch_reuses_and_closes_one_claude_client(monkeypatch):
    from engine.vcp_ai_analyzer import VCPMultiAIAnalyzer

    clients = []

    async def reply(client, _key, _payload, _timeout):
        clients.append(client)
        return json.dumps({'action': 'HOLD', 'confidence': 70, 'reason': '수급 변화를 확인했습니다.'})

    monkeypatch.setattr('engine.claude_messages.generate_text', reply)
    analyzer = VCPMultiAIAnalyzer({'VCP_AI_PROVIDERS': 'claude', 'ANTHROPIC_API_KEY': 'dummy-vcp-key'})
    results = await analyzer.analyze_batch([{'ticker': '000001'}, {'ticker': '000002'}])
    assert set(results) == {'000001', '000002'}
    assert len(clients) == 2 and clients[0] is clients[1] and clients[0].is_closed


async def test_report_strategy_uses_its_project_profile(monkeypatch):
    from engine.llm_analyzer import LLMAnalyzer

    monkeypatch.setattr(import_module('engine.config'), 'read_ai_settings', lambda: {
        'AI_PROVIDER': 'claude', 'ANTHROPIC_API_KEY': 'dummy-report-key',
        'REPORT_CLAUDE_MODEL': 'claude-opus-5-5', 'REPORT_CLAUDE_EFFORT': 'high',
    })

    async def reply(_client, key, payload, timeout):
        assert key == 'dummy-report-key'
        assert payload['model'] == 'claude-opus-5-5'
        assert payload['output_config']['effort'] == 'high'
        assert timeout == 3.0
        return '검증된 리포트 응답'

    monkeypatch.setattr('engine.claude_messages.generate_text', reply)
    analyzer = LLMAnalyzer()
    try:
        assert await analyzer._execute_llm_call('리포트', 3.0) == '검증된 리포트 응답'
    finally:
        await analyzer.close()
