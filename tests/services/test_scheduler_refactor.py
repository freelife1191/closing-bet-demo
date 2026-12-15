#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Scheduler 모듈 회귀 테스트
"""

from __future__ import annotations

import builtins
import errno
import logging
from types import SimpleNamespace

import schedule

import services.scheduler as scheduler_module
import pytest


def test_catchup_check_retries_after_transient_error_same_day(monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    class FakeDateTime:
        @staticmethod
        def now(_zone):
            return datetime(2026, 12, 1, 16, tzinfo=ZoneInfo("Asia/Seoul"))

    times = iter([0.0, 30.0, 61.0])
    attempts = []
    monkeypatch.setattr(scheduler_module, "datetime", FakeDateTime)
    monkeypatch.setattr(scheduler_module, "_catchup_checked_date", None)
    monkeypatch.setattr(scheduler_module, "_is_schedule_available", lambda: True)
    monkeypatch.setattr(scheduler_module, "_resolve_daily_schedule_time", lambda *_: "17:00")
    monkeypatch.setattr(scheduler_module.time, "monotonic", lambda: next(times))
    monkeypatch.setattr(scheduler_module, "_retry_manual_block", lambda now, deadline, clock: deadline)

    def check(_):
        attempts.append(1)
        if len(attempts) == 1:
            raise OSError("temporary failure")

    monkeypatch.setattr(scheduler_module, "_catch_up_closing", check)
    ticks = iter([None, None, SystemExit()])

    def tick():
        result = next(ticks)
        if isinstance(result, BaseException):
            raise result

    monkeypatch.setattr(scheduler_module, "_run_scheduler_tick", tick)
    with pytest.raises(SystemExit):
        scheduler_module._scheduler_loop()
    assert len(attempts) == 2


@pytest.mark.parametrize("prior_status", ["running", "success", "failed", "interrupted"])
def test_missed_closing_requires_a_prior_arm_and_no_attempt(monkeypatch, tmp_path, prior_status):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from services.scheduler_runtime_status_service import set_scheduler_runtime_status

    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(scheduler_module, "_manual_work_running", lambda: False)
    calls = []
    monkeypatch.setattr(scheduler_module, "run_daily_closing_analysis", lambda **_: calls.append("run"))
    now = datetime(2026, 12, 1, 18, tzinfo=ZoneInfo("Asia/Seoul"))
    scheduler_module._catch_up_closing("17:00", now=now)
    assert calls == []
    set_scheduler_runtime_status(data_dir="data", catchup_armed_date="2026-12-01")
    scheduler_module._catch_up_closing("17:00", now=now)
    assert calls == ["run"]
    set_scheduler_runtime_status(data_dir="data", closing_run={"trade_date": "2026-12-01", "status": prior_status})
    scheduler_module._catch_up_closing("17:00", now=now)
    assert calls == ["run"]


def test_missed_closing_does_not_run_during_manual_work(monkeypatch, tmp_path):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from services.scheduler_runtime_status_service import set_scheduler_runtime_status

    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    set_scheduler_runtime_status(data_dir="data", catchup_armed_date="2026-12-01")
    monkeypatch.setattr(scheduler_module, "_manual_work_running", lambda: True)
    calls = []
    monkeypatch.setattr(scheduler_module, "run_daily_closing_analysis", lambda **_: calls.append("run"))
    scheduler_module._catch_up_closing("17:00", now=datetime(2026, 12, 1, 18, tzinfo=ZoneInfo("Asia/Seoul")))
    assert not calls


def test_manual_block_is_rechecked_after_interval_and_runs_once(monkeypatch, tmp_path):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from services.scheduler_runtime_status_service import set_scheduler_runtime_status

    monkeypatch.chdir(tmp_path)
    (tmp_path / 'data').mkdir()
    day = '2026-12-01'
    set_scheduler_runtime_status(catchup_armed_date=day, closing_blocked={'trade_date': day, 'reason': 'manual_running'})
    busy = [True]
    calls = []
    monkeypatch.setattr(scheduler_module, '_manual_work_running', lambda: busy[0])
    def run(**kwargs):
        calls.append(kwargs)
        set_scheduler_runtime_status(closing_run={'trade_date': day, 'status': 'running'})
    monkeypatch.setattr(scheduler_module, 'run_daily_closing_analysis', run)
    now = datetime(2026, 12, 1, 18, tzinfo=ZoneInfo('Asia/Seoul'))
    next_check = scheduler_module._retry_manual_block(now, 0, 100)
    assert calls == []
    busy[0] = False
    assert scheduler_module._retry_manual_block(now, next_check, 159) == next_check
    assert calls == []
    next_check = scheduler_module._retry_manual_block(now, next_check, 160)
    assert calls == [{'catchup': True, 'expected_trade_date': day}]
    scheduler_module._retry_manual_block(now, next_check, 220)
    assert len(calls) == 1


@pytest.mark.parametrize('armed, blocked_day, has_result', [
    (False, '2026-12-01', False),
    (True, '2026-11-30', False),
    (True, '2026-12-01', True),
])
def test_manual_retry_respects_arm_date_and_existing_result(monkeypatch, tmp_path, armed, blocked_day, has_result):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from services.scheduler_runtime_status_service import set_scheduler_runtime_status

    monkeypatch.chdir(tmp_path)
    (tmp_path / 'data').mkdir()
    set_scheduler_runtime_status(catchup_armed_date='2026-12-01' if armed else '2026-11-30',
                                 closing_blocked={'trade_date': blocked_day, 'reason': 'manual_running'})
    monkeypatch.setattr(scheduler_module, '_manual_work_running', lambda: False)
    monkeypatch.setattr(scheduler_module, '_today_result_exists', lambda *_a, **_k: has_result)
    calls = []
    monkeypatch.setattr(scheduler_module, 'run_daily_closing_analysis', lambda **kwargs: calls.append(kwargs))
    scheduler_module._retry_manual_block(datetime(2026, 12, 1, 18, tzinfo=ZoneInfo('Asia/Seoul')), 0, 100)
    assert calls == []


@pytest.mark.parametrize("name,flag", [
    ("update_status.json", "isRunning"),
    ("vcp_status.json", "running"),
    ("v2_screener_status.json", "isRunning"),
])
def test_manual_running_files_block_catchup(monkeypatch, tmp_path, name, flag):
    import json

    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / name).write_text(json.dumps({flag: True}), encoding="utf-8")
    assert scheduler_module._manual_work_running()


def test_existing_today_result_blocks_catchup(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "vcp_signals_latest.json").write_text('{"date":"2026-12-01"}', encoding="utf-8")
    assert scheduler_module._today_result_exists("2026-12-01")


@pytest.mark.parametrize("name,content", [
    ("jongga_v2_results_20261201.json", "{}"),
    ("signals_log.csv", "signal_date,ticker\n2026-12-01,005930\n"),
])
def test_historical_daily_or_vcp_csv_result_blocks_catchup(monkeypatch, tmp_path, name, content):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / name).write_text(content, encoding="utf-8")
    assert scheduler_module._today_result_exists("2026-12-01")


def test_acquire_scheduler_lock_is_idempotent_without_reopening():
    scheduler_module._scheduler_lock_file = None
    scheduler_module._lock_contention_log_emitted = False
    opened_handles: list[object] = []
    lock_calls = {"count": 0}

    class _DummyFile:
        def __init__(self):
            self.closed = False

        def close(self):
            self.closed = True

    def _fake_open(*_args, **_kwargs):
        handle = _DummyFile()
        opened_handles.append(handle)
        return handle

    def _fake_lockf(*_args, **_kwargs):
        lock_calls["count"] += 1

    original_open = builtins.open
    original_lockf = scheduler_module.fcntl.lockf
    builtins.open = _fake_open
    scheduler_module.fcntl.lockf = _fake_lockf

    try:
        acquired = scheduler_module._acquire_scheduler_lock()
        assert acquired is True

        first_handle = scheduler_module._scheduler_lock_file
        assert first_handle is not None
        assert first_handle.closed is False

        acquired_again = scheduler_module._acquire_scheduler_lock()
        assert acquired_again is True
        assert scheduler_module._scheduler_lock_file is first_handle
        assert len(opened_handles) == 1
        assert lock_calls["count"] == 1

        first_handle.close()
        scheduler_module._scheduler_lock_file = None
    finally:
        builtins.open = original_open
        scheduler_module.fcntl.lockf = original_lockf


def test_acquire_scheduler_lock_closes_handle_on_lock_failure(monkeypatch):
    scheduler_module._scheduler_lock_file = None
    scheduler_module._lock_contention_log_emitted = False
    opened_handles: list[object] = []

    class _DummyFile:
        def __init__(self):
            self.closed = False

        def close(self):
            self.closed = True

    def _fake_open(*_args, **_kwargs):
        handle = _DummyFile()
        opened_handles.append(handle)
        return handle

    monkeypatch.setattr(builtins, "open", _fake_open)
    monkeypatch.setattr(scheduler_module.fcntl, "lockf", lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError()))

    acquired = scheduler_module._acquire_scheduler_lock()

    assert acquired is False
    assert scheduler_module._scheduler_lock_file is None
    assert len(opened_handles) == 1
    assert opened_handles[0].closed is True


def test_acquire_scheduler_lock_logs_warning_on_unexpected_lock_failure(monkeypatch, caplog):
    scheduler_module._scheduler_lock_file = None
    scheduler_module._lock_contention_log_emitted = False

    class _DummyFile:
        closed = False

        def close(self):
            self.closed = True

    monkeypatch.setattr(builtins, "open", lambda *_args, **_kwargs: _DummyFile())
    monkeypatch.setattr(
        scheduler_module.fcntl,
        "lockf",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError(errno.EBADF, "lock denied")),
    )

    with caplog.at_level(logging.WARNING):
        acquired = scheduler_module._acquire_scheduler_lock()

    assert acquired is False
    assert "lock denied" in caplog.text


def test_acquire_scheduler_lock_logs_info_when_lock_is_held(monkeypatch, caplog):
    scheduler_module._scheduler_lock_file = None
    scheduler_module._lock_contention_log_emitted = False

    class _DummyFile:
        closed = False

        def close(self):
            self.closed = True

    monkeypatch.setattr(builtins, "open", lambda *_args, **_kwargs: _DummyFile())
    monkeypatch.setattr(
        scheduler_module.fcntl,
        "lockf",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            OSError(errno.EAGAIN, "Resource temporarily unavailable")
        ),
    )

    with caplog.at_level(logging.INFO):
        acquired = scheduler_module._acquire_scheduler_lock()

    assert acquired is False
    assert "다른 프로세스가 Scheduler lock 보유 중" in caplog.text
    assert all(record.levelno < logging.WARNING for record in caplog.records)


def test_apply_scheduler_timezone_uses_asia_seoul_by_default(monkeypatch):
    monkeypatch.delenv("SCHEDULER_TIMEZONE", raising=False)
    monkeypatch.delenv("TZ", raising=False)
    tzset_calls: list[bool] = []
    monkeypatch.setattr(
        scheduler_module.time,
        "tzset",
        lambda: tzset_calls.append(True),
        raising=False,
    )

    scheduler_module._apply_scheduler_timezone()

    assert scheduler_module.os.environ.get("TZ") == "Asia/Seoul"
    assert tzset_calls == [True]


def test_run_scheduler_tick_survives_run_pending_error(monkeypatch):
    sleep_calls: list[float] = []

    monkeypatch.setattr(
        scheduler_module,
        "schedule",
        SimpleNamespace(
            run_pending=lambda: (_ for _ in ()).throw(RuntimeError("boom")),
            idle_seconds=lambda: None,
        ),
    )
    monkeypatch.setattr(scheduler_module.time, "sleep", lambda seconds: sleep_calls.append(seconds))

    scheduler_module._run_scheduler_tick()

    assert sleep_calls == [1.0]


def test_test_scheduler_runs_closing_chain_once(monkeypatch):
    calls: list[tuple[str, bool]] = []
    monkeypatch.setattr(
        scheduler_module,
        "run_jongga_v2_analysis",
        lambda test_mode=False: calls.append(("jongga", test_mode)),
    )
    monkeypatch.setattr(
        scheduler_module,
        "run_daily_closing_analysis",
        lambda test_mode=False: calls.append(("closing", test_mode)),
    )

    scheduler_module.test_scheduler()

    assert calls == [("closing", True)]


def test_start_scheduler_skips_lock_when_disabled(monkeypatch):
    monkeypatch.setenv("SCHEDULER_ENABLED", "false")
    monkeypatch.setattr(scheduler_module, "schedule", object())
    lock_calls = {"count": 0}
    monkeypatch.setattr(
        scheduler_module,
        "_acquire_scheduler_lock",
        lambda: lock_calls.__setitem__("count", lock_calls["count"] + 1) or True,
    )

    scheduler_module.start_scheduler()

    assert lock_calls["count"] == 0


def test_start_scheduler_starts_retry_thread_on_lock_contention(monkeypatch):
    monkeypatch.setenv("SCHEDULER_ENABLED", "true")
    monkeypatch.setattr(scheduler_module, "schedule", object())
    monkeypatch.setattr(scheduler_module, "_acquire_scheduler_lock", lambda: False)
    monkeypatch.setattr(scheduler_module, "_last_lock_error_errno", errno.EAGAIN, raising=False)
    retry_calls = {"count": 0}
    monkeypatch.setattr(
        scheduler_module,
        "_start_scheduler_retry_thread",
        lambda: retry_calls.__setitem__("count", retry_calls["count"] + 1),
        raising=False,
    )

    scheduler_module.start_scheduler()

    assert retry_calls["count"] == 1


def _make_fake_schedule(registered: list, cleared: list):
    """schedule 대역. 시각 형식은 진짜 라이브러리에 물어봐 같은 값만 통과시킨다."""

    class _FakeJob:
        def __init__(self, sink: dict):
            self._sink = sink
            self.next_run = "next"

        def do(self, job_func):
            self._sink["job"] = job_func
            return self

        def tag(self, name):
            self._sink["tag"] = name
            registered.append(self._sink)
            return self

    class _FakeDay:
        def __init__(self, sink: dict):
            self._sink = sink

        def at(self, time_str):
            schedule.every().day.at(time_str)
            schedule.clear()
            self._sink["at"] = time_str
            return _FakeJob(self._sink)

    class _FakeEvery:
        def __init__(self, sink: dict):
            self.day = _FakeDay(sink)
            self.minutes = _FakeJob(sink)

    def _every(interval=None):
        return _FakeEvery({"interval": interval})

    return SimpleNamespace(every=_every, clear=cleared.append)


def _bootstrap_with_fake_schedule(monkeypatch):
    monkeypatch.setattr("services.paper_trading.paper_trading", SimpleNamespace(start_background_sync=lambda: None))
    registered: list[dict] = []
    cleared: list[str] = []
    monkeypatch.setattr(scheduler_module, "schedule", _make_fake_schedule(registered, cleared))
    monkeypatch.setattr(scheduler_module, "_apply_scheduler_timezone", lambda: "Asia/Seoul")
    monkeypatch.setattr(scheduler_module, "_scheduler_loop_started", True, raising=False)

    scheduler_module._bootstrap_scheduler_after_lock_acquired()

    return registered, cleared


def test_bootstrap_registers_each_job_once_with_the_configured_time(monkeypatch):
    monkeypatch.setenv("CLOSING_SCHEDULE_TIME", "16:05")

    registered, cleared = _bootstrap_with_fake_schedule(monkeypatch)

    assert [entry["tag"] for entry in registered] == ["market_gate", "closing_analysis", "paper_price_sync"]
    assert cleared == ["market_gate", "closing_analysis", "paper_price_sync"]
    closing = registered[1]
    assert closing["at"] == "16:05"
    assert closing["job"] is scheduler_module.run_daily_closing_analysis


def test_bootstrap_survives_a_schedule_time_the_library_rejects(monkeypatch):
    """시각 하나가 어긋나도 잡 등록과 루프 시작이 통째로 무산되면 안 된다."""
    monkeypatch.setenv("CLOSING_SCHEDULE_TIME", "9:05")

    registered, _ = _bootstrap_with_fake_schedule(monkeypatch)

    assert [entry["tag"] for entry in registered] == ["market_gate", "closing_analysis", "paper_price_sync"]
    assert registered[1]["at"] == "17:00"


def test_resolve_daily_schedule_time_accepts_exactly_what_schedule_accepts(monkeypatch):
    """받아들이는 형식을 손으로 다시 정의하면 라이브러리와 어긋나므로 실제 규칙과 대조한다."""
    candidates = ["16:05", "17:00:30", "23:59", "9:05", "0:00", "25:00", "1:2", "bogus", "17:00  # 주석"]

    for configured in candidates:
        try:
            schedule.every().day.at(configured)
            accepted = True
        except Exception:
            accepted = False
        finally:
            schedule.clear()

        monkeypatch.setenv("CLOSING_SCHEDULE_TIME", configured)
        resolved = scheduler_module._resolve_daily_schedule_time("CLOSING_SCHEDULE_TIME", "17:00")
        assert resolved == (configured if accepted else "17:00"), configured
        assert not schedule.jobs, f"확인 과정에서 잡이 등록되면 안 된다: {configured!r}"

    for blank in ("", "   "):
        monkeypatch.setenv("CLOSING_SCHEDULE_TIME", blank)
        assert (
            scheduler_module._resolve_daily_schedule_time("CLOSING_SCHEDULE_TIME", "17:00")
            == "17:00"
        )

    monkeypatch.delenv("CLOSING_SCHEDULE_TIME", raising=False)
    assert (
        scheduler_module._resolve_daily_schedule_time("CLOSING_SCHEDULE_TIME", "17:00") == "17:00"
    )


def test_resolve_daily_schedule_time_warns_which_variable_was_ignored(monkeypatch, caplog):
    monkeypatch.setenv("CLOSING_SCHEDULE_TIME", "25:00")

    with caplog.at_level(logging.WARNING, logger=scheduler_module.logger.name):
        assert (
            scheduler_module._resolve_daily_schedule_time("CLOSING_SCHEDULE_TIME", "17:00")
            == "17:00"
        )

    assert "CLOSING_SCHEDULE_TIME" in caplog.text
    assert "25:00" in caplog.text


def test_scheduler_leader_bootstrap_owns_price_sync_and_is_repeatable(monkeypatch):
    from services import paper_trading as paper_module
    service = object.__new__(paper_module.PaperTradingService)
    service.is_running = False
    service.bg_thread = None
    service._acquire_sync_loop_lock = lambda: True
    service._release_sync_loop_lock = lambda: None
    service._update_prices_loop = lambda: None
    monkeypatch.setattr(paper_module, "paper_trading", service)
    registered, cleared, targets = [], [], []
    monkeypatch.setattr(scheduler_module, "schedule", _make_fake_schedule(registered, cleared))
    monkeypatch.setattr(scheduler_module, "_apply_scheduler_timezone", lambda: "Asia/Seoul")
    monkeypatch.setattr(scheduler_module, "_scheduler_loop_started", False)
    monkeypatch.setattr(scheduler_module.threading, "Thread", lambda target, daemon: SimpleNamespace(start=lambda: targets.append(target)))
    scheduler_module._bootstrap_scheduler_after_lock_acquired()
    scheduler_module._bootstrap_scheduler_after_lock_acquired()
    assert service.is_running
    assert targets.count(service._update_prices_loop) == 1
    assert targets.count(scheduler_module._scheduler_loop) == 1
    assert [x["tag"] for x in registered] == ["market_gate", "closing_analysis", "paper_price_sync"] * 2


def test_price_sync_start_failure_does_not_stop_other_scheduled_jobs(monkeypatch, caplog):
    from services import paper_trading as paper_module
    calls, registered, cleared, loops = [], [], [], []

    def fail():
        calls.append(True)
        raise RuntimeError("synthetic sync failure")

    monkeypatch.setattr(paper_module, "paper_trading", SimpleNamespace(start_background_sync=fail))
    monkeypatch.setattr(scheduler_module, "schedule", _make_fake_schedule(registered, cleared))
    monkeypatch.setattr(scheduler_module, "_apply_scheduler_timezone", lambda: "Asia/Seoul")
    monkeypatch.setattr(scheduler_module, "_scheduler_loop_started", False)
    monkeypatch.setattr(scheduler_module.threading, "Thread", lambda target, daemon: SimpleNamespace(start=lambda: loops.append(target)))
    scheduler_module._bootstrap_scheduler_after_lock_acquired()
    assert calls == [True]
    assert [x["tag"] for x in registered] == ["market_gate", "closing_analysis", "paper_price_sync"]
    assert loops == [scheduler_module._scheduler_loop]
    assert "synthetic sync failure" in caplog.text


def test_price_sync_starts_only_after_direct_or_retry_scheduler_lock(monkeypatch):
    from services import paper_trading as paper_module
    calls, registered, cleared = [], [], []
    monkeypatch.setattr(paper_module, "paper_trading", SimpleNamespace(start_background_sync=lambda: calls.append("sync")))
    monkeypatch.setattr(scheduler_module, "schedule", _make_fake_schedule(registered, cleared))
    monkeypatch.setattr(scheduler_module, "_scheduler_loop_started", True)
    monkeypatch.setattr(scheduler_module, "_apply_scheduler_timezone", lambda: "Asia/Seoul")
    monkeypatch.setattr(scheduler_module, "_acquire_scheduler_lock", lambda: False)
    monkeypatch.setattr(scheduler_module, "_is_lock_contention_error", lambda: False)
    monkeypatch.setenv("SCHEDULER_ENABLED", "false")
    scheduler_module.start_scheduler()
    assert calls == []
    monkeypatch.setenv("SCHEDULER_ENABLED", "true")
    scheduler_module.start_scheduler()
    assert calls == []
    monkeypatch.setattr(scheduler_module, "_acquire_scheduler_lock", lambda: True)
    scheduler_module.start_scheduler()
    assert calls == ["sync"]
    scheduler_module._retry_scheduler_start_loop()
    assert calls == ["sync", "sync"]


def test_price_sync_failure_is_retried_by_one_minute_leader_job(monkeypatch):
    from services import paper_trading as paper_module
    calls, registered, cleared = [], [], []

    def transient_failure():
        calls.append(True)
        if len(calls) == 1:
            raise RuntimeError("temporary sync start failure")

    monkeypatch.setattr(paper_module, "paper_trading", SimpleNamespace(start_background_sync=transient_failure))
    monkeypatch.setattr(scheduler_module, "schedule", _make_fake_schedule(registered, cleared))
    monkeypatch.setattr(scheduler_module, "_apply_scheduler_timezone", lambda: "Asia/Seoul")
    monkeypatch.setattr(scheduler_module, "_scheduler_loop_started", True)
    scheduler_module._bootstrap_scheduler_after_lock_acquired()
    retry_job = next(job for job in registered if job["tag"] == "paper_price_sync")
    assert retry_job["interval"] == 1
    assert calls == [True]
    retry_job["job"]()
    assert calls == [True, True]


@pytest.mark.parametrize("elapsed,attempt,steps,blocked,expected", [
    (9, 1, ["supply"], None, False),
    (10, 1, ["supply"], None, True),
    (10, 1, ["supply"], "manual", False),
    (10, 1, ["supply"], "result", False),
    (10, 2, ["supply"], None, False),
    (10, 1, ["jongga"], None, False),
    (61, 1, ["supply"], None, False),
])
def test_pre_selection_failure_retry_is_bounded(monkeypatch, tmp_path, elapsed, attempt, steps, blocked, expected):
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    from services.scheduler_runtime_status_service import set_scheduler_runtime_status

    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    finished = datetime(2026, 12, 1, 17, 1, tzinfo=ZoneInfo("Asia/Seoul"))
    set_scheduler_runtime_status(closing_run={
        "trade_date": "2026-12-01", "status": "failed", "stage": steps[-1],
        "failed_steps": steps, "attempt": attempt, "finished_at": finished.isoformat(),
    })
    monkeypatch.setattr(scheduler_module, "_resolve_daily_schedule_time", lambda *_: "17:00")
    if blocked == "manual":
        (tmp_path / "data" / "update_status.json").write_text('{"isRunning":true}', encoding="utf-8")
    if blocked == "result":
        (tmp_path / "data" / "jongga_v2_results_20261201.json").write_text('{"signals":[]}', encoding="utf-8")
    calls = []
    monkeypatch.setattr(scheduler_module, "run_daily_closing_analysis", lambda **kwargs: calls.append(kwargs))
    scheduler_module._retry_manual_block(finished + timedelta(minutes=elapsed), 0, 100)
    assert bool(calls) is expected


@pytest.mark.parametrize("elapsed,attempt,steps,reason,expected", [
    (29, 1, ["supply"], "supply_source_pending", False),
    (30, 1, ["supply"], "supply_source_pending", True),
    (30, 7, ["supply"], "supply_source_pending", True),       # 횟수 제한 없이 그날 안에서 반복한다
    (240, 3, ["supply"], "supply_source_pending", True),      # 한 시간 창을 넘어도 다시 시도한다
    (30, 2, ["supply"], "supply_coverage_shortfall", False),  # 다른 사유는 기존 1회 규칙 그대로다
    (30, 2, ["prices", "supply"], "supply_source_pending", False),
])
def test_pending_supply_retry_rule(elapsed, attempt, steps, reason, expected):
    """[INFRA-128] KRX 당일 수급 미확정 실패만 간격 재시도 대상이다."""
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    from services.scheduler_runtime_status_service import closing_input_retry_due

    finished = datetime(2026, 12, 1, 17, 1, tzinfo=ZoneInfo("Asia/Seoul"))
    run = {"trade_date": "2026-12-01", "status": "failed", "failed_steps": steps, "attempt": attempt,
           "supply_reason": reason, "finished_at": finished.isoformat()}
    assert closing_input_retry_due(run, finished + timedelta(minutes=elapsed)) is expected
    # 날짜가 바뀌면 미확정 대기도 끝난다
    assert closing_input_retry_due(run, finished + timedelta(days=1)) is False


def test_unchanged_catchup_block_does_not_rewrite_runtime_status(monkeypatch, tmp_path):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    day = "2026-12-01"
    scheduler_module.set_scheduler_runtime_status(catchup_armed_date=day)
    monkeypatch.setattr(scheduler_module, "_manual_work_running", lambda: True)
    writes = []
    set_status = scheduler_module.set_scheduler_runtime_status

    def record_write(**kwargs):
        writes.append(kwargs)
        return set_status(**kwargs)

    monkeypatch.setattr(scheduler_module, "set_scheduler_runtime_status", record_write)
    now = datetime(2026, 12, 1, 17, 15, tzinfo=ZoneInfo("Asia/Seoul"))
    scheduler_module._catch_up_closing("17:00", now=now)
    scheduler_module._catch_up_closing("17:00", now=now)
    assert writes == [{"closing_blocked": {"trade_date": day, "reason": "manual_running"}}]


@pytest.mark.parametrize("elapsed,attempt,expected", [
    (29, 1, False), (30, 1, True), (120, 1, True), (121, 1, False), (30, 2, False),
])
def test_jongga_only_failure_retry_window(elapsed, attempt, expected):
    """[JONGGA-048] 종가 단계만 실패하면 30분~2시간 안에서 한 번만 다시 시도한다."""
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    from services.scheduler_runtime_status_service import closing_input_retry_due

    finished = datetime(2026, 12, 1, 16, 14, tzinfo=ZoneInfo("Asia/Seoul"))
    run = {"trade_date": "2026-12-01", "status": "failed", "failed_steps": ["jongga"], "attempt": attempt,
           "finished_at": finished.isoformat()}
    assert closing_input_retry_due(run, finished + timedelta(minutes=elapsed)) is expected
    assert closing_input_retry_due({**run, "failed_steps": ["vcp", "jongga"]}, finished + timedelta(minutes=30)) is False
