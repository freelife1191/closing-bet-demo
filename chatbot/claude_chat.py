#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Claude 텍스트 채팅을 기존 SSE 이벤트로 변환한다."""

from collections.abc import Generator
from typing import Any

import httpx

from engine.claude_messages import ClaudeError, messages_request, stream_text


def stream_claude_response(
    client: httpx.Client, key: str, model: str, effort: str | None,
    history: list[dict], parts: list[Any], session_id: str,
) -> Generator[dict, None, tuple[str, dict]]:
    messages = []
    for item in history:
        role = item.get('role')
        if role in ('user', 'model', 'assistant'):
            text = '\n'.join(part for part in item.get('parts', []) if isinstance(part, str))
            if text.strip():
                messages.append({'role': 'user' if role == 'user' else 'assistant', 'content': text})
    if any(not isinstance(part, str) for part in parts):
        raise ClaudeError('Claude 프로젝트 채팅은 텍스트만 지원합니다. 첨부 파일을 제거해 주세요.')
    messages.append({'role': 'user', 'content': '\n\n'.join(parts)})
    payload = messages_request(model, effort, messages, 4096)
    answer = []
    stream = stream_text(client, key, payload)
    try:
        while True:
            try:
                delta = next(stream)
            except StopIteration as finished:
                response = ''.join(answer)
                if not response.strip():
                    raise ClaudeError('Claude 응답이 비어 있습니다.') from None
                return response, finished.value
            answer.append(delta)
            yield {'chunk': delta, 'answer_chunk': delta, 'session_id': session_id}
    finally:
        stream.close()
