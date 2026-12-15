#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
스케줄러 런타임 오케스트레이션.
"""

from __future__ import annotations

import errno
import fcntl
import logging
import os
import sys
import threading
import time
from datetime import datetime, time as datetime_time
from typing import TextIO

_PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

try:
    import schedule
except ImportError:
    schedule = None

from engine.config import app_config
from services.scheduler_jobs import (
    run_daily_closing_analysis,
    run_jongga_v2_analysis,
    run_market_gate_sync,
)
from services.scheduler_loop import compute_scheduler_sleep_seconds
from services.scheduler_runtime_status_service import (
    closing_input_retry_due,
    get_scheduler_runtime_status,
    manual_work_running as _manual_work_running,
    set_scheduler_runtime_status,
    today_result_exists as _today_result_exists,
)
from services.selection_input_quality import KST

logger = logging.getLogger(__name__)

_scheduler_lock_file: TextIO | None = None
_lock_contention_log_emitted = False
_last_lock_error_errno: int | None = None
_scheduler_retry_thread: threading.Thread | None = None
_scheduler_retry_thread_lock = threading.Lock()
_scheduler_loop_started = False
_catchup_checked_date = None


def _is_schedule_available() -> bool:
    return schedule is not None


def _resolve_scheduler_timezone() -> str:
    configured_timezone = os.getenv("SCHEDULER_TIMEZONE", "").strip()
    if configured_timezone:
        return configured_timezone
    current_timezone = os.getenv("TZ", "").strip()
    if current_timezone:
        return current_timezone
    return "Asia/Seoul"


def _apply_scheduler_timezone() -> str:
    """스케줄러 기준 타임존을 프로세스에 적용한다."""
    scheduler_timezone = _resolve_scheduler_timezone()
    if os.getenv("TZ", "").strip() != scheduler_timezone:
        os.environ["TZ"] = scheduler_timezone

    tzset = getattr(time, "tzset", None)
    if callable(tzset):
        try:
            tzset()
        except Exception as e:
            logger.warning("[Scheduler] TZ 적용 실패(%s): %s", scheduler_timezone, e)
        else:
            logger.info("[Scheduler] Timezone applied: %s", scheduler_timezone)
    else:
        logger.info("[Scheduler] time.tzset unavailable; timezone=%s", scheduler_timezone)

    return scheduler_timezone


def update_market_gate_interval(minutes: int) -> None:
    """실시간으로 Market Gate 업데이트 주기를 변경한다."""
    if not _is_schedule_available():
        logger.warning("[Scheduler] python 'schedule' 모듈이 없어 주기 변경을 건너뜁니다.")
        return

    try:
        schedule.clear("market_gate")
        logger.info("[Scheduler] 기존 Market Gate 스케줄 제거됨")

        schedule.every(minutes).minutes.do(run_market_gate_sync).tag("market_gate")
        logger.info(f"[Scheduler] Market Gate 주기 변경 완료: {minutes}분")
    except Exception as e:
        logger.error(f"[Scheduler] 주기 변경 실패: {e}")


def _acquire_scheduler_lock() -> bool:
    """다중 워커 중 단일 스케줄러 인스턴스만 실행되도록 파일 잠금을 획득한다."""
    global _scheduler_lock_file
    global _lock_contention_log_emitted
    global _last_lock_error_errno

    if _scheduler_lock_file is not None and not _scheduler_lock_file.closed:
        _last_lock_error_errno = None
        return True

    lock_file_path = os.path.join(os.path.dirname(__file__), "scheduler.lock")
    lock_handle: TextIO | None = None

    try:
        lock_handle = open(lock_file_path, "w")
        fcntl.lockf(lock_handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        _scheduler_lock_file = lock_handle
        _lock_contention_log_emitted = False
        _last_lock_error_errno = None
        logger.info(
            "Scheduler lock acquired. Starting scheduler service... (pid=%s)",
            os.getpid(),
        )
        return True
    except OSError as error:
        if lock_handle is not None and not lock_handle.closed:
            lock_handle.close()
        _last_lock_error_errno = error.errno

        if error.errno in {errno.EAGAIN, errno.EACCES}:
            if not _lock_contention_log_emitted:
                logger.info(
                    "[Scheduler] 다른 프로세스가 Scheduler lock 보유 중이므로 현재 프로세스는 스케줄러를 시작하지 않습니다. (path=%s, pid=%s, error=%s)",
                    lock_file_path,
                    os.getpid(),
                    error,
                )
                _lock_contention_log_emitted = True
            else:
                logger.debug(
                    "[Scheduler] lock contention 지속: path=%s, pid=%s, error=%s",
                    lock_file_path,
                    os.getpid(),
                    error,
                )
            return False

        logger.warning(
            "[Scheduler] lock 획득 실패(%s): %s",
            lock_file_path,
            error,
        )
        return False


def _is_lock_contention_error() -> bool:
    contention_errnos = {errno.EAGAIN, errno.EACCES}
    ewo_block = getattr(errno, "EWOULDBLOCK", None)
    if ewo_block is not None:
        contention_errnos.add(ewo_block)
    return _last_lock_error_errno in contention_errnos


def _resolve_lock_retry_interval_seconds() -> float:
    raw = os.getenv("SCHEDULER_LOCK_RETRY_SECONDS", "15").strip()
    try:
        return max(1.0, float(raw))
    except (TypeError, ValueError):
        return 15.0


def _resolve_daily_schedule_time(env_name: str, default_time: str) -> str:
    """일간 잡의 실행 시각을 읽는다. schedule 이 거부하는 값이면 기본값으로 되돌린다.

    받아들이는 형식을 이 자리에서 다시 정의하면 라이브러리의 규칙과 어긋나므로,
    등록에 쓸 값을 schedule 에 직접 물어본다. `at()` 은 `do()` 를 부르기 전까지
    잡을 등록하지 않으므로 이 확인은 부작용을 남기지 않는다.
    """
    configured = os.getenv(env_name, "").strip()
    if not configured:
        return default_time

    try:
        schedule.every().day.at(configured)
    except Exception as e:
        logger.warning(
            "[Scheduler] %s 값 %r 을 schedule 이 받지 못했습니다(%s). 기본값 %s 를 사용합니다.",
            env_name,
            configured,
            e,
            default_time,
        )
        return default_time

    return configured


def _ensure_paper_trading_sync() -> None:
    """리더가 기동 실패나 종료된 가격 루프를 분당 한 번 복구한다."""
    try:
        from services.paper_trading import paper_trading

        paper_trading.start_background_sync()
    except Exception:
        logger.exception("[Scheduler] Paper trading price sync start failed; continuing scheduled jobs")


def _catch_up_closing(closing_time: str, *, now: datetime | None = None) -> None:
    current = now or datetime.now(KST)
    today = current.date().isoformat()
    scheduled = datetime_time.fromisoformat(closing_time)
    status = get_scheduler_runtime_status()
    if current.time().replace(tzinfo=None) < scheduled:
        if status.get("catchup_armed_date") != today:
            set_scheduler_runtime_status(catchup_armed_date=today)
        return
    previous = status.get("closing_run", {})
    retry_due = closing_input_retry_due(previous, current)
    if not retry_due and status.get("catchup_armed_date") != today:
        set_scheduler_runtime_status(closing_blocked={"trade_date": today, "reason": "not_armed"})
        return
    if previous.get("trade_date") == today and not retry_due:
        return
    if _manual_work_running():
        reason = "manual_running"
    elif _today_result_exists(today, jongga_only=retry_due and previous.get("failed_steps") == ["jongga"]):
        reason = "existing_result"
    else:
        reason = None
    if reason is not None:
        blocked = {"trade_date": today, "reason": reason}
        if status.get("closing_blocked") != blocked:
            set_scheduler_runtime_status(closing_blocked=blocked)
        return
    logger.info("[Scheduler] 오늘 누락된 장 마감 작업을 보충합니다.")
    run_daily_closing_analysis(catchup=True, expected_trade_date=today)


def _retry_manual_block(now: datetime, next_check: float, monotonic_now: float) -> float:
    """수동 작업 보류와 수집 단계 실패를 분당 한 번 확인한다."""
    if monotonic_now < next_check:
        return next_check
    next_check = monotonic_now + 60
    status = get_scheduler_runtime_status()
    today = now.date().isoformat()
    blocked = status.get("closing_blocked", {})
    if closing_input_retry_due(status.get("closing_run", {}), now) or (
        status.get("catchup_armed_date") == today
        and blocked.get("trade_date") == today
        and blocked.get("reason") == "manual_running"
        and status.get("closing_run", {}).get("trade_date") != today
    ):
        closing_time = _resolve_daily_schedule_time("CLOSING_SCHEDULE_TIME", "17:00")
        _catch_up_closing(closing_time, now=now)
    return next_check


def _bootstrap_scheduler_after_lock_acquired() -> None:
    global _scheduler_loop_started
    scheduler_timezone = _apply_scheduler_timezone()

    _ensure_paper_trading_sync()

    interval = app_config.MARKET_GATE_UPDATE_INTERVAL_MINUTES
    schedule.clear("market_gate")
    schedule.clear("closing_analysis")
    schedule.clear("paper_price_sync")
    market_gate_job = schedule.every(interval).minutes.do(run_market_gate_sync).tag("market_gate")
    logger.info(
        "Scheduled Market Gate sync every %s minutes (next_run=%s)",
        interval,
        market_gate_job.next_run,
    )

    closing_time = _resolve_daily_schedule_time("CLOSING_SCHEDULE_TIME", "17:00")
    closing_job = (
        schedule.every()
        .day.at(closing_time)
        .do(run_daily_closing_analysis)
        .tag("closing_analysis")
    )
    logger.info(
        "Scheduled Daily Closing Analysis at %s (timezone=%s, next_run=%s)",
        closing_time,
        scheduler_timezone,
        closing_job.next_run,
    )

    schedule.every(1).minutes.do(_ensure_paper_trading_sync).tag("paper_price_sync")

    if _scheduler_loop_started:
        logger.info("[Scheduler] scheduler loop already running. skip new thread start.")
        return

    threading.Thread(target=_scheduler_loop, daemon=True).start()
    _scheduler_loop_started = True
    logger.info("Scheduler started successfully")


def _retry_scheduler_start_loop() -> None:
    global _scheduler_retry_thread
    retry_interval = _resolve_lock_retry_interval_seconds()

    try:
        while True:
            if not _is_schedule_available():
                logger.info("[Scheduler] schedule 모듈 미사용 상태로 lock 재시도를 중단합니다.")
                return

            if not app_config.SCHEDULER_ENABLED:
                logger.info("[Scheduler] 비활성화 상태로 lock 재시도를 중단합니다.")
                return

            if _acquire_scheduler_lock():
                logger.info("[Scheduler] lock 재시도 성공. 스케줄러를 시작합니다.")
                try:
                    _bootstrap_scheduler_after_lock_acquired()
                except Exception as error:
                    logger.error("[Scheduler] lock 재시도 후 시작 실패: %s", error)
                return

            time.sleep(retry_interval)
    finally:
        with _scheduler_retry_thread_lock:
            _scheduler_retry_thread = None


def _start_scheduler_retry_thread() -> None:
    global _scheduler_retry_thread
    with _scheduler_retry_thread_lock:
        if _scheduler_retry_thread is not None and _scheduler_retry_thread.is_alive():
            return

        retry_interval = _resolve_lock_retry_interval_seconds()
        _scheduler_retry_thread = threading.Thread(
            target=_retry_scheduler_start_loop,
            daemon=True,
            name="scheduler-lock-retry",
        )
        _scheduler_retry_thread.start()
        logger.info(
            "[Scheduler] lock 경쟁 감지로 재시도 스레드를 시작합니다. (pid=%s, interval=%.1fs)",
            os.getpid(),
            retry_interval,
        )


def _run_scheduler_tick() -> None:
    if not _is_schedule_available():
        time.sleep(compute_scheduler_sleep_seconds(None))
        return

    idle_seconds: float | None = None
    try:
        schedule.run_pending()
        idle_seconds = schedule.idle_seconds()
    except Exception as error:
        logger.exception("[Scheduler] scheduler tick failed: %s", error)

    time.sleep(compute_scheduler_sleep_seconds(idle_seconds))


def _scheduler_loop() -> None:
    global _catchup_checked_date
    if not _is_schedule_available():
        return
    next_manual_check = 0.0
    next_catchup_check = 0.0
    while True:
        now = datetime.now(KST)
        today = now.date()
        monotonic_now = time.monotonic()
        if _catchup_checked_date != today and monotonic_now >= next_catchup_check:
            try:
                _catch_up_closing(_resolve_daily_schedule_time("CLOSING_SCHEDULE_TIME", "17:00"))
            except Exception:
                next_catchup_check = monotonic_now + 60
                logger.exception("[Scheduler] 장 마감 보충 판정 실패")
            else:
                _catchup_checked_date = today
        try:
            next_manual_check = _retry_manual_block(now, next_manual_check, monotonic_now)
        except Exception:
            next_manual_check = time.monotonic() + 60
            logger.exception("[Scheduler] 수동 작업 보류 상태 재확인 실패")
        _run_scheduler_tick()


def start_scheduler() -> None:
    """스케줄러 시작 (백그라운드 스레드) - Singleton 보장."""
    if not _is_schedule_available():
        logger.warning("Scheduler dependency 'schedule' is missing. Skipping scheduler start.")
        return

    if not app_config.SCHEDULER_ENABLED:
        logger.info("Scheduler is disabled in configuration. Skipping start.")
        return

    if not _acquire_scheduler_lock():
        if _is_lock_contention_error():
            _start_scheduler_retry_thread()
        return

    _bootstrap_scheduler_after_lock_acquired()


def test_scheduler() -> None:
    """테스트 실행: 장 마감 전체 체인을 즉시 1회 실행."""
    logger.info("========== [TEST MODE] 스케줄러 잡 테스트 시작 ==========")

    logger.info(">>> 테스트: run_daily_closing_analysis()")
    try:
        run_daily_closing_analysis(test_mode=True)
    except Exception as e:
        logger.error(f"FAILED: {e}")

    logger.info("========== [TEST MODE] 테스트 종료 ==========")


if __name__ == "__main__":
    import sys

    if len(sys.argv) > 1 and sys.argv[1] == "test":
        test_scheduler()
    else:
        start_scheduler()
        while True:
            time.sleep(1)
