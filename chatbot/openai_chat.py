#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""OpenAI Responses 입력과 기존 챗봇 스트림 이벤트 변환."""

import base64
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any, Generator

from openai import APIStatusError


class OpenAIChatError(RuntimeError):
    """공급자 오류 본문을 노출하지 않는 사용자 안내."""


def _response_error(code: str | None, status: int | None = None) -> OpenAIChatError:
    if code == 'credit_balance_exhausted':
        return OpenAIChatError('OpenAI 프로젝트의 API 크레딧이 소진되었습니다.')
    if code in {'subscription_sharing_usage_limit_exceeded', 'subscription_sharing_usage_unavailable'}:
        return OpenAIChatError('현재 ChatGPT 플랜으로 요청을 처리할 수 없습니다. 플랜 사용량과 연결 상태를 확인해 주세요.')
    if status in {401, 403}:
        return OpenAIChatError('OpenAI 프로젝트 키 또는 모델 권한을 확인해 주세요.')
    if status == 429:
        return OpenAIChatError('OpenAI 호출 한도에 도달했습니다. 잠시 후 다시 시도해 주세요.')
    return OpenAIChatError('OpenAI 응답이 완료되지 않았습니다.')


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
    stream = None
    answer = []
    usage = {}
    completed = False
    try:
        stream = client.responses.create(**request)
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
                failure = getattr(getattr(event, 'response', None), 'error', None)
                raise _response_error(getattr(failure, 'code', None) or getattr(event, 'code', None))
    except APIStatusError as error:
        raise _response_error(error.code, error.status_code) from None
    finally:
        close = getattr(stream, 'close', None)
        if close:
            close()
    text = ''.join(answer)
    if not completed or not text.strip():
        raise _response_error(None)
    return text, usage
