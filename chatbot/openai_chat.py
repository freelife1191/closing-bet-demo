#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""OpenAI Responses 입력과 기존 챗봇 스트림 이벤트 변환."""

import base64
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any, Generator


@dataclass(frozen=True)
class AISettingsSnapshot(Mapping[str, str]):
    values: Mapping[str, str] = field(repr=False)

    def __getitem__(self, key: str) -> str:
        return self.values[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self.values)

    def __len__(self) -> int:
        return len(self.values)


def build_openai_input(history: list[dict], content_parts: list[Any]) -> list[dict]:
    messages = []
    for item in history:
        role = item.get('role')
        if role not in ('user', 'model', 'assistant'):
            continue
        text = '\n'.join(part for part in (item.get('parts') or []) if isinstance(part, str))
        if text:
            messages.append({'role': 'assistant' if role == 'model' else role, 'content': text})

    content = []
    for part in content_parts:
        if isinstance(part, str):
            content.append({'type': 'input_text', 'text': part})
            continue
        mime_type = part.get('mime_type', '')
        data = part.get('data', b'')
        if mime_type in ('image/png', 'image/jpeg', 'image/webp', 'image/gif'):
            encoded = base64.b64encode(data).decode('ascii')
            content.append({'type': 'input_image', 'image_url': f'data:{mime_type};base64,{encoded}'})
        elif mime_type in ('application/pdf', 'application/vnd.ms-excel', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'):
            encoded = base64.b64encode(data).decode('ascii')
            extension = {'application/pdf': 'pdf', 'application/vnd.ms-excel': 'xls', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet': 'xlsx'}[mime_type]
            content.append({'type': 'input_file', 'filename': f'attachment.{extension}', 'file_data': f'data:{mime_type};base64,{encoded}'})
        elif mime_type in ('text/plain', 'text/csv', 'application/csv'):
            content.append({'type': 'input_text', 'text': data.decode('utf-8')})
        else:
            raise ValueError(f'지원하지 않는 첨부 파일 형식입니다: {mime_type}')
    messages.append({'role': 'user', 'content': content})
    return messages


def stream_openai_response(client: Any, model: str, effort: str, history: list[dict], content_parts: list[Any], session_id: str) -> Generator[dict, None, tuple[str, dict]]:
    request = {'model': model, 'input': build_openai_input(history, content_parts), 'stream': True, 'store': False}
    if effort:
        request['reasoning'] = {'effort': effort}
    stream = client.responses.create(**request)
    answer = []
    usage = {}
    completed = False
    try:
        for event in stream:
            if event.type == 'response.output_text.delta':
                answer.append(event.delta)
                yield {'chunk': event.delta, 'answer_chunk': event.delta, 'session_id': session_id}
            elif event.type == 'response.completed':
                completed = True
                metadata = getattr(event.response, 'usage', None)
                if metadata:
                    usage = {'prompt_token_count': metadata.input_tokens, 'candidates_token_count': metadata.output_tokens, 'total_token_count': metadata.total_tokens}
            elif event.type in ('response.failed', 'response.incomplete', 'error'):
                raise RuntimeError('OpenAI 응답이 완료되지 않았습니다.')
    finally:
        close = getattr(stream, 'close', None)
        if close:
            close()
    if not completed or not answer:
        raise RuntimeError('OpenAI 응답이 완료되지 않았습니다.')
    return ''.join(answer), usage
