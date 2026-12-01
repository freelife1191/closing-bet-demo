#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""OpenAI Responses 입력과 기존 챗봇 스트림 이벤트 변환."""

import base64
import logging
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from math import ceil
from time import monotonic
from typing import Any, Generator

import httpx
from openai import APIError, APIStatusError

from engine.constants import PERSONAL_CHAT_STREAM_MAX_SECONDS
from engine.provider_retry_after import retry_after_seconds
from services.personal_plan_chat import PersonalPlanUnavailable, personal_rate_limited

from .runtime_setup_service import close_request_resource
from .storage_history_helpers import iter_model_history_text

logger = logging.getLogger(__name__)
_PLAN_LIMIT_EXCEEDED = 'subscription_sharing_usage_limit_exceeded'


class OpenAIChatError(RuntimeError):
    """공급자 오류 본문을 노출하지 않는 사용자 안내."""


class _PersonalDeadlineStream(httpx.SyncByteStream):
    def __init__(self, stream: httpx.SyncByteStream, deadline: float) -> None:
        self._stream = stream
        self._deadline = deadline

    def _check_deadline(self) -> None:
        if monotonic() >= self._deadline:
            raise PersonalPlanUnavailable('PERSONAL_PLAN_TIMEOUT', 504, '개인 ChatGPT 플랜 응답 시간이 초과되었습니다.')

    def __iter__(self) -> Iterator[bytes]:
        self._check_deadline()
        for chunk in self._stream:
            self._check_deadline()
            yield chunk

    def close(self) -> None:
        close_request_resource(self._stream, logger)


class PersonalOpenAITransport(httpx.HTTPTransport):
    def handle_request(self, request: httpx.Request) -> httpx.Response:
        deadline = monotonic() + PERSONAL_CHAT_STREAM_MAX_SECONDS
        response = super().handle_request(request)
        if response.is_success and isinstance(response.stream, httpx.SyncByteStream):
            # SDK가 건너뛰는 SSE 주석과 하트비트도 전송 단계에서 검사한다.
            response.stream = _PersonalDeadlineStream(response.stream, deadline)
        return response


def _response_error(code: str | None, status: int | None = None) -> OpenAIChatError:
    if code == 'credit_balance_exhausted':
        return OpenAIChatError('OpenAI 프로젝트의 API 크레딧이 소진되었습니다.')
    if code in {_PLAN_LIMIT_EXCEEDED, 'subscription_sharing_usage_unavailable'}:
        return OpenAIChatError('현재 ChatGPT 플랜으로 요청을 처리할 수 없습니다. 플랜 사용량과 연결 상태를 확인해 주세요.')
    if status in {401, 403}:
        return OpenAIChatError('OpenAI 프로젝트 키 또는 모델 권한을 확인해 주세요.')
    if status == 429:
        return OpenAIChatError('OpenAI 호출 한도에 도달했습니다. 잠시 후 다시 시도해 주세요.')
    return OpenAIChatError('OpenAI 응답이 완료되지 않았습니다.')


def _personal_provider_error(
    code: str | None,
    status: int | None,
    retry_after: str | None,
    pause: Callable[[float], None],
) -> PersonalPlanUnavailable:
    if code == 'subscription_sharing_usage_unavailable':
        return PersonalPlanUnavailable('PERSONAL_PLAN_USAGE_UNAVAILABLE', 503, 'ChatGPT 플랜 사용량을 확인하지 못했습니다. 잠시 후 다시 시도해 주세요.')
    if code == _PLAN_LIMIT_EXCEEDED or status == 429:
        delay = ceil(retry_after_seconds(retry_after))
        pause(delay)
        return personal_rate_limited(delay)
    if code == 'subscription_sharing_invalid_user' or status == 401:
        return PersonalPlanUnavailable('PERSONAL_PLAN_RECONNECT', 401, '연결된 ChatGPT 계정과 사용 동의를 확인해 주세요.')
    if code == 'subscription_sharing_user_not_eligible':
        return PersonalPlanUnavailable('PERSONAL_PLAN_NOT_ELIGIBLE', 403, '이 ChatGPT 계정이나 워크스페이스에서 플랜 사용을 지원하지 않습니다.')
    if status == 403:
        return PersonalPlanUnavailable('PERSONAL_PLAN_ACCESS_DENIED', 403, '개인 ChatGPT 플랜의 권한을 확인해 주세요.')
    if code == 'subscription_sharing_user_unavailable' or status == 503:
        return PersonalPlanUnavailable('PERSONAL_PLAN_PROVIDER_UNAVAILABLE', 503, 'ChatGPT 플랜 서비스에 일시적으로 연결할 수 없습니다.')
    if code == 'subscription_sharing_unsupported_capability':
        return PersonalPlanUnavailable('PERSONAL_PLAN_UNSUPPORTED', 400, '개인 플랜에서 현재 모델 또는 요청 기능을 지원하지 않습니다.')
    return PersonalPlanUnavailable('PERSONAL_PLAN_PROVIDER_ERROR', status or 502, '개인 ChatGPT 플랜의 응답을 완료하지 못했습니다.')


@dataclass(frozen=True)
class AISettingsSnapshot(Mapping[str, str]):
    values: Mapping[str, str] = field(repr=False)
    personal_token: str | None = field(default=None, repr=False)
    personal_model: str | None = None
    personal_validate: Callable[[], None] | None = field(default=None, repr=False)
    personal_pause: Callable[[float], None] | None = field(default=None, repr=False)
    personal_command: bool = False

    @property
    def is_personal(self) -> bool:
        return self.personal_token is not None or self.personal_command

    @property
    def owns_request_client(self) -> bool:
        return self.personal_token is not None or self.get('CHATBOT_AI_PROVIDER', 'gemini').lower() in {'openai', 'claude'}

    def __getitem__(self, key: str) -> str:
        return self.values[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self.values)

    def __len__(self) -> int:
        return len(self.values)


def build_openai_input(history: list[dict], content_parts: list[Any]) -> list[dict]:
    messages = []
    for role, parts in iter_model_history_text(history):
        text = '\n'.join(parts)
        if text:
            messages.append({'role': role, 'content': text})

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


def stream_openai_response(
    client: Any, model: str, effort: str | None, history: list[dict], content_parts: list[Any], session_id: str,
    *, before_request: Callable[[], None] | None = None, on_rate_limit: Callable[[float], None] | None = None,
) -> Generator[dict, None, tuple[str, dict]]:
    request = {'model': model, 'input': build_openai_input(history, content_parts), 'stream': True, 'store': False}
    if effort:
        request['reasoning'] = {'effort': effort}
    stream = None
    answer = []
    usage = {}
    completed = False
    try:
        if before_request is not None:
            before_request()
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
                break
            elif event.type in ('response.failed', 'response.incomplete', 'error'):
                failure = getattr(getattr(event, 'response', None), 'error', None)
                code = getattr(failure, 'code', None) or getattr(event, 'code', None)
                if on_rate_limit is not None:
                    raise _personal_provider_error(code, None, None, on_rate_limit)
                raise _response_error(code)
    except APIStatusError as error:
        if on_rate_limit is not None:
            raise _personal_provider_error(
                error.code, error.status_code, error.response.headers.get('Retry-After'), on_rate_limit,
            ) from None
        raise _response_error(error.code, error.status_code) from None
    except APIError as error:
        # The SDK raises before yielding an event when the SSE payload contains an error object.
        if on_rate_limit is not None and error.code:
            raise _personal_provider_error(error.code, None, None, on_rate_limit) from None
        raise
    finally:
        close_request_resource(stream, logger)
    text = ''.join(answer)
    if not completed or not text.strip():
        raise _response_error(None)
    return text, usage
