#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Claude VCP 요청과 캐시가 같은 입력을 사용하도록 맞춘다."""

import asyncio
import hashlib
import json
import logging
from typing import Any

import httpx

from engine import claude_messages
from engine.openai_profiles import OpenAIProfile
from engine.pandas_utils_safe import safe_optional_float
from engine.signal_tracker_ai_helpers import AI_PROMPT_NUMERIC_FIELDS, resolve_ai_prompt_price
from engine.vcp_ai_analyzer_helpers import build_vcp_prompt

logger = logging.getLogger(__name__)

_SCHEMA = {
    'type': 'object', 'additionalProperties': False,
    'properties': {
        'action': {'type': 'string', 'enum': ['BUY', 'SELL', 'HOLD']},
        'confidence': {'type': 'integer'},
        'reason': {'type': 'string'},
    },
    'required': ['action', 'confidence', 'reason'],
}


def claude_vcp_prompt(stock: dict[str, Any]) -> str:
    normalized = {'signal_date': stock.get('signal_date')}
    for field in AI_PROMPT_NUMERIC_FIELDS:
        if (value := safe_optional_float(stock.get(field))) is not None:
            normalized[field] = value
    price = (resolve_ai_prompt_price(stock.get('signal_date'), stock.get('current_price'), stock['entry_price'])
             if 'entry_price' in stock else safe_optional_float(stock.get('current_price')))
    if price is not None:
        normalized['current_price'] = price
    return build_vcp_prompt(str(stock.get('name') or stock.get('ticker') or ''), normalized)


def claude_vcp_input_key(prompt: str) -> str:
    return hashlib.sha256(prompt.encode()).hexdigest()


def _is_valid_result(result: Any) -> bool:
    return (isinstance(result, dict) and result.get('action') in ('BUY', 'SELL', 'HOLD')
            and type(result.get('confidence')) is int and 0 <= result['confidence'] <= 100
            and isinstance(result.get('reason'), str) and bool(result['reason'].strip()))


def matches_claude_vcp_input(result: dict, input_key: str | None, *, provider: str = 'claude') -> bool:
    return (bool(input_key) and result.get('provider') == provider
            and result.get('input_key') == input_key and _is_valid_result(result))


async def analyze_with_claude(
    stock: dict[str, Any], key: str, profile: OpenAIProfile, client: httpx.AsyncClient | None = None,
) -> dict | None:
    if client is None:
        async with httpx.AsyncClient(trust_env=False) as owned_client:
            return await analyze_with_claude(stock, key, profile, owned_client)
    prompt = claude_vcp_prompt(stock)
    payload = claude_messages.messages_request(profile.model, profile.effort, [{'role': 'user', 'content': prompt}], 4096)
    payload['output_config']['format'] = {'type': 'json_schema', 'schema': _SCHEMA}
    response = await claude_messages.generate_text(client, key, payload, 60.0)
    result = json.loads(response)
    if not _is_valid_result(result):
        logger.warning('Claude VCP 분석 스키마 검증 실패')
        return None
    return {**result, 'provider': 'claude', 'model': profile.model, 'reasoning_effort': profile.effort,
            'input_key': claude_vcp_input_key(prompt)}

async def analyze_with_codex(stock: dict[str, Any], model: str, effort: str | None) -> dict | None:
    from engine.codex_subscription import run_codex

    prompt = claude_vcp_prompt(stock)
    instructions = "제공된 데이터만 사용하세요. 도구 사용 없이 action, confidence, reason을 갖는 JSON 객체만 반환하세요."
    response = await asyncio.to_thread(run_codex, f"{instructions}\n{prompt}", model=model, effort=effort)
    result = json.loads(response)
    if not _is_valid_result(result):
        logger.warning('Codex VCP 분석 스키마 검증 실패')
        return None
    return {**result, 'provider': 'codex', 'model': model, 'reasoning_effort': effort,
            'input_key': claude_vcp_input_key(prompt)}
