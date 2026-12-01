#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Claude 프로젝트 Messages API. 자격 증명과 공급자 오류 본문은 노출하지 않는다."""

import asyncio
import json
import logging
import time
from collections.abc import Generator
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from math import ceil
from typing import Any

import httpx

from services.claude_rate_limit import key_fingerprint, update_admission

logger = logging.getLogger(__name__)
MESSAGES_URL = 'https://api.anthropic.com/v1/messages'
API_VERSION = '2026-10-21'
MAX_ADMISSION_WAIT = 3.0


class ClaudeError(RuntimeError):
    def __init__(self, message: str, retry_after: str | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


def messages_request(model: str, effort: str | None, messages: list[dict], max_tokens: int) -> dict:
    payload = {'model': model, 'messages': messages, 'max_tokens': max_tokens}
    if effort:
        payload['output_config'] = {'effort': effort}
    return payload


def _headers(key: str) -> dict[str, str]:
    return {'x-api-key': key, 'anthropic-version': API_VERSION}


def _admission_wait(fingerprint: str, deadline: float) -> float:
    try:
        wait, rate_limited = update_admission(fingerprint)
    except (OSError, ValueError, AttributeError, TypeError) as error:
        logger.error('Claude 호출 제한 상태 확인 실패: %s', type(error).__name__)
        raise ClaudeError('Claude 호출 상태를 확인하지 못했습니다.') from None
    if rate_limited or (wait and time.monotonic() + wait > deadline):
        seconds = ceil(wait)
        logger.info('Claude 프로젝트 요청 보류 · 남은 대기 %.1f초', wait)
        raise ClaudeError(f'Claude 호출 한도에 도달했습니다. {seconds}초 후 다시 시도해 주세요.', str(seconds))
    return wait


def _retry_delay(value: str | None) -> float:
    if value is None:
        return 30.0
    if value.isascii() and value.isdecimal() and len(value) <= 9:
        return max(1, int(value))
    try:
        scheduled = parsedate_to_datetime(value)
        if scheduled.tzinfo is not None:
            return max(1, (scheduled - datetime.now(timezone.utc)).total_seconds())
    except (ValueError, OverflowError):
        logger.info('Claude Retry-After 형식을 확인할 수 없습니다.')
    return 30.0


def _check_status(response: httpx.Response, fingerprint: str) -> None:
    if response.is_success:
        return
    status = response.status_code
    logger.warning('Claude Messages HTTP %s', status)
    if status == 429:
        retry_after = response.headers.get('Retry-After')
        delay = _retry_delay(retry_after)
        update_admission(fingerprint, cooldown=delay)
        raise ClaudeError(f'Claude 호출 한도에 도달했습니다. {ceil(delay)}초 후 다시 시도해 주세요.', retry_after)
    if status in (401, 403):
        raise ClaudeError('Claude 프로젝트의 키 또는 모델 권한을 확인해 주세요.')
    raise ClaudeError('Claude 응답을 생성하지 못했습니다.')


def stream_text(client: httpx.Client, key: str, payload: dict) -> Generator[str, None, dict]:
    fingerprint = key_fingerprint(key)
    deadline = time.monotonic() + MAX_ADMISSION_WAIT
    while wait := _admission_wait(fingerprint, deadline):
        time.sleep(wait)
    usage: dict[str, Any] = {}
    stop_reason = None
    with client.stream('POST', MESSAGES_URL, headers=_headers(key), json={**payload, 'stream': True}) as response:
        _check_status(response, fingerprint)
        for line in response.iter_lines():
            if not line.startswith('data:'):
                continue
            event = json.loads(line[5:])
            kind = event.get('type')
            if kind == 'message_start':
                usage.update(event.get('message', {}).get('usage') or {})
            elif kind == 'content_block_delta':
                delta = event.get('delta') or {}
                if delta.get('type') == 'text_delta' and delta.get('text'):
                    yield delta['text']
            elif kind == 'message_delta':
                usage.update(event.get('usage') or {})
                stop_reason = (event.get('delta') or {}).get('stop_reason') or stop_reason
            elif kind == 'message_stop' and stop_reason in {'end_turn', 'stop_sequence'}:
                input_tokens = sum(usage.get(field) or 0 for field in ('input_tokens', 'cache_creation_input_tokens', 'cache_read_input_tokens'))
                output_tokens = usage.get('output_tokens') or 0
                return {'prompt_token_count': input_tokens, 'candidates_token_count': output_tokens, 'total_token_count': input_tokens + output_tokens}
            elif kind == 'error':
                break
    logger.warning('Claude 스트림에 정상 완료 신호가 없습니다.')
    raise ClaudeError('Claude 응답이 완료되지 않았습니다.')


async def generate_text(client: httpx.AsyncClient, key: str, payload: dict, timeout: float) -> str:
    fingerprint = key_fingerprint(key)
    deadline = time.monotonic() + MAX_ADMISSION_WAIT
    async with asyncio.timeout(timeout):
        while wait := await asyncio.to_thread(_admission_wait, fingerprint, deadline):
            await asyncio.sleep(wait)
        response = await client.post(MESSAGES_URL, headers=_headers(key), json=payload, timeout=timeout)
        if not response.is_success:
            await asyncio.to_thread(_check_status, response, fingerprint)
    result = response.json()
    if result.get('stop_reason') in {'end_turn', 'stop_sequence'}:
        answer = ''.join(part.get('text', '') for part in result.get('content', []) if part.get('type') == 'text')
        if answer.strip():
            return answer
    logger.warning('Claude 분석에서 완성된 텍스트를 받지 못했습니다.')
    raise ClaudeError('Claude 분석이 완료되지 않았습니다.')
