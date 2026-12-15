#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Scheduler Runtime Status Service

스케줄러 체인 실행 상태(전체/VCP/종가베팅)를 파일 기반으로 관리한다.
"""

from __future__ import annotations

import csv
import fcntl
import json
import logging
import os
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from engine.constants import SCREENING
from services.common_update_status_service import owned_by_live_sibling
from services.kr_market_data_cache_service import (
    atomic_write_text,
    load_json_payload_from_path,
)
from services.result_publication import result_publication_lock

_SCHEDULER_RUNTIME_STATUS_FILENAME = "scheduler_runtime_status.json"
_SCHEDULER_RUNTIME_STATUS_LOCK = threading.Lock()
_RUNNING_KEYS = ("is_data_scheduling_running", "is_jongga_scheduling_running", "is_vcp_scheduling_running")
logger = logging.getLogger(__name__)


@contextmanager
def closing_entry_lock(data_dir: str = "data"):
    """정기·수동 작업의 실행권 확인과 기록을 직렬화한다."""
    with open(os.path.join(data_dir, "closing_entry.lock"), "a", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


@contextmanager
def _runtime_status_lock(data_dir: str):
    """여러 워커의 상태 읽기·갱신과 기동 초기화를 직렬화한다."""
    directory = str(data_dir or "data")
    os.makedirs(directory, exist_ok=True)
    with _SCHEDULER_RUNTIME_STATUS_LOCK:
        with open(os.path.join(directory, "scheduler_runtime_status.lock"), "a", encoding="utf-8") as lock_file:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def closing_input_retry_due(run: dict[str, Any], now: datetime) -> bool:
    """재시도는 결과 생성 전 실패에만, 첫 실행 뒤 같은 거래일에 한 번 허용한다.

    [INFRA-128] KRX 당일 수급이 게시되지 않았거나 조회에 실패해(supply_source_pending) 멈췄으면 그날 안에서
    SUPPLY_PENDING_RETRY_MINUTES 간격으로 다시 시도한다. 그 재시도 뒤에 다른 사유로 실패하면 attempt 가 이미
    1 을 넘었으므로 더 시도하지 않는다. 자료를 받고도 실패한 실행을 저녁 내내 반복하지 않으려는 것이다.
    [JONGGA-048] 종가 AI 단계만 실패했으면 JONGGA_RETRY_MINUTES 뒤 한 번만 종가베팅을 다시 돌린다. 실패 뒤 두 시간이
    지났으면 돌리지 않는다. 늦은 재기동이 저녁 늦게 AI 분석과 알림을 시작하지 않게 한다.
    """
    steps = run.get("failed_steps")
    if (
        run.get("trade_date") != now.date().isoformat()
        or run.get("status") != "failed"
        or not isinstance(steps, list)
        or not steps
        or (steps != ["jongga"] and any(step not in ("prices", "supply", "quality") for step in steps))
    ):
        return False
    try:
        finished = datetime.fromisoformat(run.get("finished_at", ""))
        elapsed = now - finished
    except (ValueError, TypeError):
        return False
    if steps == ["jongga"]:
        return (run.get("attempt", 1) == 1
                and timedelta(minutes=SCREENING.JONGGA_RETRY_MINUTES) <= elapsed <= timedelta(hours=2))
    if steps == ["supply"] and run.get("supply_reason") == "supply_source_pending":
        return elapsed >= timedelta(minutes=SCREENING.SUPPLY_PENDING_RETRY_MINUTES)
    return run.get("attempt", 1) == 1 and timedelta(minutes=10) <= elapsed <= timedelta(hours=1)


def manual_work_running(data_dir: str = "data") -> bool:
    for name, flag in (("update_status.json", "isRunning"), ("vcp_status.json", "running"),
                       ("v2_screener_status.json", "isRunning")):
        try:
            with open(os.path.join(data_dir, name), encoding="utf-8") as handle:
                status = json.load(handle)
            if not isinstance(status, dict) or status.get(flag) or (
                name == "update_status.json" and status.get("stopRequested")
            ):
                return True
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            return True
    return False


def today_result_exists(today: str, data_dir: str = "data", *, jongga_only: bool = False) -> bool:
    """jongga_only 는 종가베팅만 다시 돌리는 재시도용이다. 이미 저장된 VCP 결과는 막는 이유가 아니다."""
    try:
        with result_publication_lock(data_dir):
            return _today_result_exists(today, data_dir, jongga_only)
    except (OSError, ValueError):
        # 이미 커밋됐는지 확인할 수 없으면 보충 분석과 알림을 다시 시작하지 않는다.
        logger.exception("저장된 결과를 확인할 수 없어 보충 실행을 보류합니다.")
        return True


def _today_result_exists(today: str, data_dir: str, jongga_only: bool = False) -> bool:
    daily_name = f"jongga_v2_results_{today.replace('-', '')}.json"
    if os.path.exists(os.path.join(data_dir, daily_name)):
        return True
    for name in (("jongga_v2_latest.json",) if jongga_only else ("vcp_signals_latest.json", "jongga_v2_latest.json")):
        try:
            with open(os.path.join(data_dir, name), encoding="utf-8") as handle:
                result = json.load(handle)
            if not isinstance(result, dict):
                return True
            if any(str(result.get(key, ""))[:10] == today for key in ("date", "dataset_date", "trade_date")):
                return True
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            return True
    if jongga_only:
        return False
    try:
        with open(os.path.join(data_dir, "signals_log.csv"), encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            if not reader.fieldnames or "signal_date" not in reader.fieldnames:
                return True
            if any(str(row.get("signal_date", ""))[:10] == today for row in reader):
                return True
    except FileNotFoundError:
        pass
    except (OSError, csv.Error, UnicodeError):
        return True
    return False


def _build_default_status() -> dict[str, Any]:
    return {
        "is_data_scheduling_running": False,
        "is_jongga_scheduling_running": False,
        "is_vcp_scheduling_running": False,
        "updated_at": None,
    }


def _resolve_status_file_path(data_dir: str) -> str:
    normalized_data_dir = str(data_dir or "data")
    return os.path.join(normalized_data_dir, _SCHEDULER_RUNTIME_STATUS_FILENAME)


def _normalize_scheduler_runtime_status(raw_status: Any) -> dict[str, Any]:
    if not isinstance(raw_status, dict):
        logger.error("스케줄러 실행 상태 파일 형식이 올바르지 않습니다.")
        raise ValueError("스케줄러 실행 상태 파일 형식 오류")
    for key, expected_type in (("closing_run", dict), ("last_successful_closing_run", dict),
                               ("closing_blocked", dict), ("catchup_armed_date", str)):
        if key in raw_status and not isinstance(raw_status[key], expected_type):
            logger.error("스케줄러 실행 상태의 %s 형식이 올바르지 않습니다.", key)
            raise ValueError("스케줄러 실행 상태 파일 형식 오류")
    base = _build_default_status()
    if isinstance(raw_status, dict):
        base["is_data_scheduling_running"] = bool(raw_status.get("is_data_scheduling_running", False))
        base["is_jongga_scheduling_running"] = bool(raw_status.get("is_jongga_scheduling_running", False))
        base["is_vcp_scheduling_running"] = bool(raw_status.get("is_vcp_scheduling_running", False))
        base["updated_at"] = raw_status.get("updated_at")
        if isinstance(raw_status.get("closing_run"), dict):
            base["closing_run"] = dict(raw_status["closing_run"])
        if isinstance(raw_status.get("last_successful_closing_run"), dict):
            base["last_successful_closing_run"] = dict(raw_status["last_successful_closing_run"])
        if isinstance(raw_status.get("catchup_armed_date"), str):
            base["catchup_armed_date"] = raw_status["catchup_armed_date"]
        if isinstance(raw_status.get("closing_blocked"), dict):
            base["closing_blocked"] = dict(raw_status["closing_blocked"])
    return base


def get_scheduler_runtime_status(*, data_dir: str = "data") -> dict[str, Any]:
    """현재 스케줄러 런타임 상태를 조회한다."""
    status_file = _resolve_status_file_path(data_dir)
    loaded = load_json_payload_from_path(status_file, deep_copy=False)
    return _normalize_scheduler_runtime_status(loaded)


def set_scheduler_runtime_status(
    *,
    data_dir: str = "data",
    data_scheduling_running: bool | None = None,
    jongga_scheduling_running: bool | None = None,
    vcp_scheduling_running: bool | None = None,
    closing_run: dict[str, Any] | None = None,
    catchup_armed_date: str | None = None,
    closing_blocked: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """스케줄러 런타임 상태를 부분 업데이트한다."""
    with _runtime_status_lock(data_dir):
        current = get_scheduler_runtime_status(data_dir=data_dir)

        if data_scheduling_running is not None:
            current["is_data_scheduling_running"] = bool(data_scheduling_running)
        if jongga_scheduling_running is not None:
            current["is_jongga_scheduling_running"] = bool(jongga_scheduling_running)
        if vcp_scheduling_running is not None:
            current["is_vcp_scheduling_running"] = bool(vcp_scheduling_running)
        if closing_run is not None:
            # [INFRA-136] 다음 실행이 closing_run 을 덮어도 마지막 성공은 남긴다. 덮이기 전의 성공(이 변경 전에 끝난
            # 실행 포함)과 지금 끝난 성공 모두 여기로 온다
            for run in (current.get("closing_run"), closing_run):
                if isinstance(run, dict) and run.get("status") == "success":
                    current["last_successful_closing_run"] = dict(run)
            current["closing_run"] = dict(closing_run)
        if catchup_armed_date is not None:
            current["catchup_armed_date"] = catchup_armed_date
        if closing_blocked is not None:
            current["closing_blocked"] = dict(closing_blocked)

        current["updated_at"] = datetime.now().isoformat()
        # [INFRA-114] 기동 초기화가 소유 워커 생존을 판정하도록 남긴다. 조회는 정규화로 이 키를 버린다
        current["ownerPid"], current["ownerPpid"] = os.getpid(), os.getppid()
        status_file = _resolve_status_file_path(data_dir)
        atomic_write_text(
            status_file,
            json.dumps(current, ensure_ascii=False, indent=2),
        )
        return dict(current)


def reset_scheduler_runtime_status(*, data_dir: str = "data") -> dict[str, Any]:
    """기동 때 스케줄러 런타임 상태를 초기화한다. 살아 있는 다른 워커(리더)가 실행 중이면 그대로 둔다."""
    with _runtime_status_lock(data_dir):
        status_file = _resolve_status_file_path(data_dir)
        try:
            raw = load_json_payload_from_path(status_file, deep_copy=False)
        except Exception:
            logger.exception("스케줄러 실행 상태를 읽지 못해 초기화를 중단합니다.")
            raise
        if not isinstance(raw, dict):
            logger.error("스케줄러 실행 상태 파일 형식이 잘못되어 초기화를 중단합니다.")
            raise ValueError("스케줄러 실행 상태 파일 형식 오류")
        _normalize_scheduler_runtime_status(raw)
        # [INFRA-114] 리더가 아닌 워커가 다시 떠도 리더의 체인 실행 표시를 끄지 않는다
        if owned_by_live_sibling(raw) and any(raw.get(k) for k in _RUNNING_KEYS):
            return _normalize_scheduler_runtime_status(raw)
        status = _build_default_status()
        if isinstance(raw, dict) and isinstance(raw.get("catchup_armed_date"), str):
            status["catchup_armed_date"] = raw["catchup_armed_date"]
        if isinstance(raw, dict) and isinstance(raw.get("closing_blocked"), dict):
            status["closing_blocked"] = dict(raw["closing_blocked"])
        if isinstance(raw, dict) and isinstance(raw.get("last_successful_closing_run"), dict):
            status["last_successful_closing_run"] = dict(raw["last_successful_closing_run"])
        if isinstance(raw, dict) and isinstance(raw.get("closing_run"), dict):
            status["closing_run"] = dict(raw["closing_run"])
            if status["closing_run"].get("status") == "running":
                status["closing_run"]["status"] = "interrupted"
                status["closing_run"]["finished_at"] = datetime.now(ZoneInfo("Asia/Seoul")).isoformat()
        status["updated_at"] = datetime.now().isoformat()
        atomic_write_text(
            status_file,
            json.dumps(status, ensure_ascii=False, indent=2),
        )
        return dict(status)


__all__ = [
    "get_scheduler_runtime_status",
    "set_scheduler_runtime_status",
    "reset_scheduler_runtime_status",
]
