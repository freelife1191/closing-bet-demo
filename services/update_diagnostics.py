#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""구조화된 수집·업데이트 진단 이력. 원문 로그와 공급자 응답은 저장하지 않는다."""

from __future__ import annotations

import json
import logging
import math
import os
import sqlite3
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from uuid import uuid4

from services.sqlite_utils import connect_sqlite

logger = logging.getLogger(__name__)
_RUN_ID: ContextVar[str | None] = ContextVar("update_diagnostic_run", default=None)
_SUPPLY_FAILURE: ContextVar[str | None] = ContextVar("supply_failure", default=None)
_SUPPLY_COVERAGE: ContextVar[dict[str, int | str] | None] = ContextVar("supply_coverage", default=None)
# [INFRA-127] 일별 주가 갱신의 공급자별 경과와, 실패 시 기존 기준일 가격 판정
_PRICE_REFRESH: ContextVar[dict[str, int | str] | None] = ContextVar("price_refresh", default=None)
_PRICE_FAILURE: ContextVar[tuple[str, dict[str, int]] | None] = ContextVar("price_failure", default=None)
_FILENAME = "update_diagnostics.db"
_RETENTION_SECONDS = 30 * 86400
Event = tuple[str, str, dict[str, int | float | str]]


@contextmanager
def diagnostic_run(run_id: str | None) -> Iterator[None]:
    token = _RUN_ID.set(run_id)
    failure_token = _SUPPLY_FAILURE.set(None)
    coverage_token = _SUPPLY_COVERAGE.set(None)
    price_tokens = (_PRICE_REFRESH.set(None), _PRICE_FAILURE.set(None))
    try:
        yield
    finally:
        _PRICE_FAILURE.reset(price_tokens[1])
        _PRICE_REFRESH.reset(price_tokens[0])
        _SUPPLY_COVERAGE.reset(coverage_token)
        _SUPPLY_FAILURE.reset(failure_token)
        _RUN_ID.reset(token)


def diagnostic_run_id() -> str:
    return _RUN_ID.get() or uuid4().hex


def set_supply_failure(reason: str | None, coverage: dict[str, int | str] | None = None) -> None:
    _SUPPLY_FAILURE.set(reason)
    _SUPPLY_COVERAGE.set(coverage)


def supply_failure_reason() -> str:
    return _SUPPLY_FAILURE.get() or "supply_collection_failed"


def supply_failure_coverage() -> dict[str, int | str] | None:
    """실패 시점의 당일 수급·유효 종가 5거래일 수급·기준·대상 수와 KIS 보강 상태."""
    return _SUPPLY_COVERAGE.get()


def start_price_refresh(**fields: int | str) -> None:
    _PRICE_REFRESH.set(dict(fields))


def note_price_refresh(**fields: int | str) -> None:
    """수집 중 알게 된 폴백 사유·공급자별 기준일 유효 종목 수를 같은 실행 기록에 더한다."""
    current = _PRICE_REFRESH.get()
    if current is not None:
        current.update(fields)


def price_refresh_details() -> dict[str, int | str]:
    return dict(_PRICE_REFRESH.get() or {})


def set_price_failure(reason: str | None, coverage: dict[str, int] | None = None) -> None:
    _PRICE_FAILURE.set((reason, coverage or {}) if reason else None)


def price_failure_reason() -> str:
    failure = _PRICE_FAILURE.get()
    return failure[0] if failure else "prices_collection_failed"


def price_failure_coverage() -> dict[str, int] | None:
    failure = _PRICE_FAILURE.get()
    return failure[1] or None if failure else None


def record_update_events(directory: str, run_id: str, trade_date: str, events: Sequence[Event]) -> None:
    if not events:
        return
    now = time.time()
    try:
        with connect_sqlite(os.path.join(directory, _FILENAME), timeout_seconds=0.5,
                            pragmas=("PRAGMA journal_mode=WAL",)) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS update_events (
                id INTEGER PRIMARY KEY, recorded_at REAL NOT NULL, run_id TEXT NOT NULL,
                trade_date TEXT NOT NULL, kind TEXT NOT NULL, subject TEXT NOT NULL, details TEXT NOT NULL
            )""")
            db.execute("CREATE INDEX IF NOT EXISTS update_events_date_kind ON update_events(trade_date, kind, subject, id)")
            db.execute("CREATE INDEX IF NOT EXISTS update_events_retention ON update_events(recorded_at)")
            db.execute("CREATE INDEX IF NOT EXISTS update_events_run ON update_events(run_id, id)")
            db.execute("CREATE INDEX IF NOT EXISTS update_events_kind ON update_events(kind)")
            db.executemany(
                "INSERT INTO update_events(recorded_at, run_id, trade_date, kind, subject, details) VALUES (?, ?, ?, ?, ?, ?)",
                ((now, run_id, trade_date, kind, subject, json.dumps(details)) for kind, subject, details in events),
            )
            db.execute("DELETE FROM update_events WHERE recorded_at < ?", (now - _RETENTION_SECONDS,))
    except (OSError, sqlite3.Error):
        logger.warning("업데이트 진단 이력 저장 실패")


def read_supply_backfill_history(directory: str, trade_date: str, *, provider: str = "toss") -> tuple[dict[str, int], float]:
    """대상일에 오래전에 시도했거나 아직 시도하지 않은 후보를 우선한다."""
    path = os.path.join(directory, _FILENAME)
    if not os.path.isfile(path):
        return {}, 0.0
    try:
        with connect_sqlite(path, read_only=True, timeout_seconds=0.5) as db:
            attempts = dict(db.execute(
                """SELECT subject, MAX(id) FROM update_events
                   WHERE trade_date = ? AND kind = ? GROUP BY subject""",
                (trade_date, f"{provider}_attempt"),
            ))
            # 이전 실행이 늦게 기록한 짧은 대기값으로 유효한 긴 쿨다운을 줄이지 않는다.
            rows = db.execute("SELECT details FROM update_events WHERE kind = ?", (f"{provider}_cooldown",))
            retry_at = 0.0
            invalid_cooldown = False
            for details, in rows:
                try:
                    deadline = float(json.loads(details)["retry_at_epoch"])
                except (ValueError, TypeError, KeyError, OverflowError):
                    invalid_cooldown = True
                    continue
                if not math.isfinite(deadline) or deadline < 0:
                    invalid_cooldown = True
                    continue
                retry_at = max(retry_at, deadline)
            if invalid_cooldown:
                logger.warning("일부 수급 쿨다운 레코드의 대기 시각이 유효하지 않습니다.")
            return attempts, retry_at
    except (OSError, sqlite3.Error):
        logger.warning("수급 백필 이력 조회 실패")
        return {}, 0.0
