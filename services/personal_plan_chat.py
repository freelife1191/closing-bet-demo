#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""승인된 앱 연동에서 발급한 개인 채팅 자격의 경계."""

from __future__ import annotations

import logging
import sqlite3
import time
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Iterator, Mapping, Protocol

from cryptography.fernet import InvalidToken

if TYPE_CHECKING:
    from services.personal_plan_store import AdmissionDecision, PersonalPlanStore

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PersonalPlanTurn:
    access_token: str = field(repr=False)
    model: str
    release: Callable[[], None] = field(repr=False)
    validate: Callable[[], None] = field(repr=False)
    pause: Callable[[float], None] = field(repr=False)


class PersonalPlanUnavailable(RuntimeError):
    def __init__(self, code: str, status: int, message: str, *, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.status = status
        self.retry_after = retry_after

    def response_details(self) -> dict[str, str | int]:
        details: dict[str, str | int] = {'code': self.code}
        if self.retry_after is not None:
            details['retry_after'] = self.retry_after
        return details


def personal_rate_limited(retry_after: int | None) -> PersonalPlanUnavailable:
    return PersonalPlanUnavailable('PERSONAL_PLAN_RATE_LIMITED', 429, 'ChatGPT 플랜 호출 한도에 도달했습니다. 잠시 후 다시 시도해 주세요.',
                                   retry_after=retry_after)


class PersonalPlanBackend(Protocol):
    """앱 승인을 갖춘 백엔드가 연결 확인·갱신·호출 승인을 담당한다."""

    def admit(self, owner_id: str, request_id: str, *, vcp: bool) -> PersonalPlanTurn: ...


def _require_admission(decision: AdmissionDecision) -> None:
    state = decision.state
    if state == 'accepted':
        return
    if state == 'not_selected':
        raise PersonalPlanUnavailable('PERSONAL_PLAN_NOT_SELECTED', 409, '내 ChatGPT 플랜을 선택해 주세요.')
    if state == 'changed':
        raise PersonalPlanUnavailable('PERSONAL_PLAN_RECONNECT', 409, 'ChatGPT 플랜 연결 상태를 확인해 주세요.')
    if state == 'duplicate':
        raise PersonalPlanUnavailable('PERSONAL_PLAN_DUPLICATE', 409, '이미 처리 중이거나 처리된 요청입니다.')
    if state == 'rate_limited':
        raise personal_rate_limited(decision.retry_after)
    raise PersonalPlanUnavailable('PERSONAL_PLAN_BUSY', 429, '이전 요청이 끝난 뒤 다시 시도해 주세요.')


@contextmanager
def _store_operation() -> Iterator[None]:
    try:
        yield
    except (sqlite3.Error, OSError, InvalidToken) as error:
        logger.error('개인 플랜 저장소 작업 실패: %s', type(error).__name__)
        raise PersonalPlanUnavailable('PERSONAL_PLAN_STORAGE_UNAVAILABLE', 503,
                                      '개인 ChatGPT 플랜 연결 상태를 읽거나 저장하지 못했습니다.') from None


@dataclass(frozen=True)
class StoredPersonalPlanBackend:
    store: PersonalPlanStore
    model_for_role: Callable[[bool], str]

    def admit(self, owner_id: str, request_id: str, *, vcp: bool) -> PersonalPlanTurn:
        with ExitStack() as stack:
            with _store_operation():
                decision, connection = stack.enter_context(self.store.hold_turn(owner_id, request_id, clock=time.time))
            _require_admission(decision)
            assert connection is not None
            model = self.model_for_role(vcp)
            release = stack.pop_all().close

        def validate() -> None:
            with _store_operation():
                _require_admission(self.store.begin_dispatch(connection, request_id, clock=time.time))

        def pause(seconds: float) -> None:
            with _store_operation():
                self.store.pause_dispatch(connection, until=time.time() + seconds)

        return PersonalPlanTurn(connection.access_token, model, release, validate, pause)


def personal_plan_store(extensions: Mapping[str, Any]) -> PersonalPlanStore | None:
    backend = extensions.get('personal_chatgpt_plan')
    if isinstance(backend, StoredPersonalPlanBackend):
        return backend.store
    return extensions.get('personal_chatgpt_plan_store')
