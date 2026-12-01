#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Claude 텍스트 채팅을 기존 SSE 이벤트로 변환한다."""

from collections.abc import Callable, Generator
from typing import Any

import httpx

from engine.claude_messages import ClaudeError, messages_request, stream_text

from .storage_history_helpers import iter_model_history_text


def stream_claude_response(
    client: httpx.Client, key: str, model: str, effort: str | None,
    history: list[dict], parts: list[Any], session_id: str,
    *, before_request: Callable[[], None] | None = None,
) -> Generator[dict, None, tuple[str, dict]]:
    messages = []
    for role, text_parts in iter_model_history_text(history):
        text = '\n'.join(text_parts)
        if text.strip():
            messages.append({'role': role, 'content': text})
    if any(not isinstance(part, str) for part in parts):
        raise ClaudeError('Claude 프로젝트 채팅은 텍스트만 지원합니다. 첨부 파일을 제거해 주세요.')
    messages.append({'role': 'user', 'content': '\n\n'.join(parts)})
    payload = messages_request(model, effort, messages, 4096)
    answer = []
    stream = stream_text(client, key, payload, before_request=before_request)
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
