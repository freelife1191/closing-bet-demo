#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
payload_service 유틸 회귀 테스트
"""

import os
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(
    0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
)

from chatbot.payload_service import (
    build_api_history,
    build_chat_payload,
    build_content_parts,
    collect_market_context,
)


class _FakeHistory:
    def __init__(self):
        self.messages = []

    def get_owned_history(self, session_id, owner_id):
        return SimpleNamespace(messages=self.messages, generation="fixture-generation")


class _FakeMemory:
    def format_for_prompt(self, owner_id=None):
        _ = owner_id
        return "MEM"


class _FakeBot:
    def __init__(self):
        self.history = _FakeHistory()
        self.memory = _FakeMemory()
        self.stock_query = ""

    def _fetch_market_gate(self):
        return {
            "kospi_close": 2600,
            "kosdaq_close": 850,
            "usd_krw": 1380,
            "color": "GREEN",
            "status": "상승",
            "total_score": 8,
            # [INFRA-105] 조회하지 못한 섹터는 None 으로 온다. 0 으로 채워 프롬프트에 싣지 않는다
            "sectors": [{"name": "반도체", "change_pct": 1.2}, {"name": "은행", "change_pct": None}],
        }

    def _detect_stock_query(self, user_message):
        _ = user_message
        return self.stock_query

    def _collect_market_context(self):
        return collect_market_context(self)

    def _build_additional_context(self, **kwargs):
        _ = kwargs
        return "ADD", "INST"

    def _compose_system_prompt(self, **kwargs):
        return "SYS"

    def _build_content_parts(self, **kwargs):
        return build_content_parts(**kwargs)


def test_collect_market_context_overrides_sector_scores_from_market_gate():
    bot = _FakeBot()
    market_gate_data, sector_scores, market_data = collect_market_context(bot)
    assert market_gate_data["color"] == "GREEN"
    assert sector_scores == {"반도체": 1.2}
    assert market_data["market_gate"] == "GREEN"


def test_build_api_history_keeps_role_and_parts_only():
    bot = _FakeBot()
    bot.history.messages = [
        {"role": "user", "parts": "hi", "extra": 1},
        {"role": "model", "parts": "hello", "extra": 2},
    ]
    result = build_api_history(bot.history.messages)
    assert result == [{"role": "user", "parts": "hi"}, {"role": "model", "parts": "hello"}]


def test_build_content_parts_includes_intent_instruction_for_every_intent():
    files = [{"mime_type": "text/plain", "data": "abc"}]
    with_intent = build_content_parts(files, "SYS", "INST", "Q")
    without_intent = build_content_parts(files, "SYS", "", "Q")

    assert with_intent[0]["mime_type"] == "text/plain"
    assert "INST" in with_intent[-1]
    assert "[질의 의도 가이드]" not in without_intent[-1]


def test_build_chat_payload_orchestrates_substeps():
    bot = _FakeBot()
    bot.history.messages = [{"role": "user", "parts": "prev"}]
    api_history, parts, generation = build_chat_payload(
        bot=bot,
        user_message="질문",
        session_id="s1",
        target_model_name="gemini-2.0-flash-lite",
        files=[],
        watchlist=None,
        persona=None,
    )
    assert api_history == [{"role": "user", "parts": "prev"}]
    assert parts[-1].endswith("[사용자 메시지]: 질문")
    assert generation == "fixture-generation"


def test_chat_payload_requires_an_owned_history_snapshot_before_market_reads(monkeypatch):
    bot = _FakeBot()
    requests = []

    def deny(session_id, owner_id):
        requests.append((session_id, owner_id))
        return None

    def no_market_read():
        pytest.fail('이력을 사용할 수 없는 요청은 시장 컨텍스트를 조회할 필요가 없습니다.')

    monkeypatch.setattr(bot.history, 'get_owned_history', deny, raising=False)
    monkeypatch.setattr(bot, '_collect_market_context', no_market_read)
    with pytest.raises(ValueError, match='대화를 다시 선택'):
        build_chat_payload(bot, '질문', 's1', 'fixture-model', None, None, None, owner_id='owner-fixture')
    assert requests == [('s1', 'owner-fixture')]


def test_oversized_personal_history_skips_market_and_provider_work(monkeypatch):
    from functools import partial

    from chatbot.chat_handlers import handle_chat_stream
    from chatbot.openai_chat import AISettingsSnapshot

    bot = _FakeBot()
    bot.history.messages = [{'role': 'model', 'parts': [{'text': '한' * 50_000}]}]

    def forbid_work(*args, **kwargs):
        pytest.fail('문맥 상한을 넘긴 요청은 시장 조회나 공급자 호출을 시작하면 안 됩니다.')

    monkeypatch.setattr(bot, '_collect_market_context', forbid_work)
    bot._prepare_chat_request = lambda **_: (SimpleNamespace(), 's1', None, None, None)
    bot._build_chat_payload = partial(build_chat_payload, bot)
    settings = AISettingsSnapshot({'CHATBOT_AI_PROVIDER': 'openai'}, 'fixture-token', 'fixture-model', forbid_work)
    events = list(handle_chat_stream(bot, '질문', owner_id='fixture', ai_settings=settings))
    assert events[-1].get('code') == 'PERSONAL_PLAN_CONTEXT_TOO_LARGE'


def test_personal_context_limit_counts_history_and_enriched_prompt_together(monkeypatch):
    from services.personal_plan_chat import PersonalPlanUnavailable

    bot = _FakeBot()
    bot.history.messages = [{'role': 'model', 'parts': [{'text': '한' * 5_000}]}]
    monkeypatch.setattr(bot, '_compose_system_prompt', lambda **_: '한' * 40_000)
    with pytest.raises(PersonalPlanUnavailable) as failed:
        build_chat_payload(bot, '질문', 's1', 'fixture-model', None, None, None,
                           owner_id='fixture', personal=True)
    assert failed.value.code == 'PERSONAL_PLAN_CONTEXT_TOO_LARGE'
