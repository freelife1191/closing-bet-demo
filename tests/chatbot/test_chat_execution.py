#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
chat_execution 유틸 회귀 테스트
"""

import logging
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(
    0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
)

from chatbot.chat_execution import run_non_stream_response, run_stream_response


def _drain_generator(gen):
    events = []
    try:
        while True:
            events.append(next(gen))
    except StopIteration as stop:
        return events, stop.value


class _FakeNonStreamSession:
    def __init__(self, response):
        self.response = response

    def send_message(self, _content_parts):
        return self.response


class _FakeStreamSession:
    def __init__(self, behavior):
        self.behavior = behavior

    def send_message_stream(self, _content_parts):
        if isinstance(self.behavior, Exception):
            raise self.behavior
        return self.behavior


class _FakeChats:
    def __init__(
        self,
        non_stream_response=None,
        non_stream_behaviors=None,
        stream_behaviors=None,
        default_stream_behavior=None,
    ):
        self.non_stream_response = non_stream_response
        self.non_stream_behaviors = non_stream_behaviors
        self.stream_behaviors = stream_behaviors or {}
        self.default_stream_behavior = default_stream_behavior

    def create(self, model, history):
        _ = history
        if self.non_stream_behaviors is not None:
            behavior = self.non_stream_behaviors.get(model)
            if behavior is None:
                raise RuntimeError(f"unexpected model: {model}")
            if isinstance(behavior, Exception):
                raise behavior
            return _FakeNonStreamSession(behavior)
        if self.non_stream_response is not None:
            return _FakeNonStreamSession(self.non_stream_response)
        behavior = self.stream_behaviors.get(model, self.default_stream_behavior)
        if behavior is None:
            raise RuntimeError(f"unexpected model: {model}")
        return _FakeStreamSession(behavior)


class _FakeClient:
    def __init__(self, chats):
        self.chats = chats


def test_run_non_stream_response_returns_normalized_text_and_usage():
    usage = SimpleNamespace(
        prompt_token_count=3,
        candidates_token_count=5,
        total_token_count=8,
    )
    response = SimpleNamespace(text="hello", usage_metadata=usage)
    client = _FakeClient(_FakeChats(non_stream_response=response))

    bot_response, usage_metadata = run_non_stream_response(
        active_client=client,
        target_model_name="gemini-3.7-flash",
        api_history=[],
        content_parts=["msg"],
        normalize_response=lambda text: f"[N]{text}",
    )

    assert bot_response == "[N]hello"
    assert usage_metadata["total_token_count"] == 8


def test_run_non_stream_response_retries_with_fallback_on_retryable_error():
    recovered = SimpleNamespace(text="복구 응답", usage_metadata=SimpleNamespace(total_token_count=2))
    client = _FakeClient(
        _FakeChats(
            non_stream_behaviors={
                "gemini-3.7-flash": RuntimeError("503 UNAVAILABLE"),
                "gemini-3.5-flash-lite": recovered,
            }
        )
    )

    bot_response, usage_metadata = run_non_stream_response(
        active_client=client,
        target_model_name="gemini-3.7-flash",
        api_history=[],
        content_parts=["msg"],
        normalize_response=lambda text: text,
    )

    assert bot_response == "복구 응답"
    assert usage_metadata["total_token_count"] == 2


def test_run_non_stream_response_retries_with_fallback_on_500_internal():
    # [CHAT-036] 비스트림 경로도 스트림 폴백과 같은 판정을 쓴다.
    recovered = SimpleNamespace(text="복구 응답", usage_metadata=None)
    client = _FakeClient(
        _FakeChats(
            non_stream_behaviors={
                "gemini-3.7-flash": RuntimeError(
                    "500 INTERNAL. {'error': {'code': 500, 'status': 'INTERNAL'}}"
                ),
                "gemini-3.5-flash-lite": recovered,
            }
        )
    )

    bot_response, usage_metadata = run_non_stream_response(
        active_client=client,
        target_model_name="gemini-3.7-flash",
        api_history=[],
        content_parts=["msg"],
        normalize_response=lambda text: text,
    )

    assert bot_response == "복구 응답"
    assert usage_metadata == {}


@pytest.mark.parametrize('streaming', [False, True])
def test_gemini_does_not_call_fallback_if_history_changes_after_first_attempt(streaming):
    dispatched = []
    checks = []

    def create(model, history):
        dispatched.append(model)
        raise RuntimeError('503 UNAVAILABLE')

    def validate():
        checks.append(True)
        if len(checks) == 2:
            raise ValueError('테스트 이력 변경')

    args = dict(active_client=SimpleNamespace(chats=SimpleNamespace(create=create)),
                target_model_name='gemini-3.7-flash', api_history=[], content_parts=['질문'],
                normalize_response=lambda text: text, before_request=validate)
    if streaming:
        _, result = _drain_generator(run_stream_response(
            **args, session_id='fixture', user_id='fixture', logger=logging.getLogger(__name__),
        ))
        assert '테스트 이력 변경' in result[-1]
    else:
        with pytest.raises(ValueError, match='테스트 이력 변경'):
            run_non_stream_response(**args)
    assert len(checks) == 2
    assert dispatched == ['gemini-3.7-flash']


def test_run_stream_response_retries_and_returns_success():
    client = _FakeClient(
        _FakeChats(
            stream_behaviors={
                "gemini-3.7-flash": RuntimeError("503 UNAVAILABLE"),
                "gemini-3.5-flash-lite": [SimpleNamespace(text="[답변]\n복구 완료")],
            }
        )
    )

    gen = run_stream_response(
        active_client=client,
        target_model_name="gemini-3.7-flash",
        api_history=[],
        content_parts=["msg"],
        session_id="s1",
        user_id="u1",
        logger=logging.getLogger("test.chat_execution"),
        normalize_response=lambda text: text,
    )
    events, result = _drain_generator(gen)
    bot_response, usage_metadata, stream_error = result

    assert events[0] == {"clear": True, "session_id": "s1"}
    assert any(e.get("answer_chunk") for e in events)
    assert "복구 완료" in bot_response
    assert usage_metadata == {}
    assert stream_error is None


def test_run_stream_response_collects_usage_metadata_from_last_chunk():
    usage = SimpleNamespace(
        prompt_token_count=7,
        candidates_token_count=5,
        total_token_count=12,
    )
    client = _FakeClient(
        _FakeChats(
            stream_behaviors={
                "gemini-3.7-flash": [
                    SimpleNamespace(text="[답변]\n부분", usage_metadata=None),
                    SimpleNamespace(text=" 응답", usage_metadata=usage),
                ]
            }
        )
    )

    gen = run_stream_response(
        active_client=client,
        target_model_name="gemini-3.7-flash",
        api_history=[],
        content_parts=["msg"],
        session_id="s1",
        user_id="u1",
        logger=logging.getLogger("test.chat_execution"),
        normalize_response=lambda text: text,
    )
    _events, result = _drain_generator(gen)
    bot_response, usage_metadata, stream_error = result

    assert "부분 응답" in bot_response
    assert stream_error is None
    assert usage_metadata == {
        "prompt_token_count": 7,
        "candidates_token_count": 5,
        "total_token_count": 12,
    }


def test_run_stream_response_returns_user_friendly_error_when_all_fallbacks_fail():
    client = _FakeClient(
        _FakeChats(default_stream_behavior=RuntimeError("503 UNAVAILABLE"))
    )

    gen = run_stream_response(
        active_client=client,
        target_model_name="gemini-3.7-flash",
        api_history=[],
        content_parts=["msg"],
        session_id="s1",
        user_id="u1",
        logger=logging.getLogger("test.chat_execution"),
        normalize_response=lambda text: text,
    )
    events, result = _drain_generator(gen)
    bot_response, usage_metadata, stream_error = result

    assert len(events) >= 1
    assert bot_response is None
    assert usage_metadata == {}
    # [CHAT-036] 모두 소진되면 마지막 오류의 상태 코드로 문구를 고른다. 원문 JSON 을 붙이지 않는다.
    assert "AI 서버 일시 장애" in stream_error
    assert "HTTP 503" in stream_error


def test_run_stream_response_keeps_detail_when_exhausted_error_has_no_status_code():
    client = _FakeClient(
        _FakeChats(default_stream_behavior=RuntimeError("model overloaded"))
    )

    gen = run_stream_response(
        active_client=client,
        target_model_name="gemini-3.7-flash",
        api_history=[],
        content_parts=["msg"],
        session_id="s1",
        user_id="u1",
        logger=logging.getLogger("test.chat_execution"),
        normalize_response=lambda text: text,
    )
    _events, result = _drain_generator(gen)
    _bot_response, _usage_metadata, stream_error = result

    assert stream_error == (
        "⚠️ 서버 통신 지연이 발생했습니다. 잠시 후 다시 시도해주세요. 상세: model overloaded"
    )
