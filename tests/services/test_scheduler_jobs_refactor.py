#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Scheduler job 리팩토링 회귀 테스트
"""

from __future__ import annotations

import itertools
import json
import logging
import sys
import threading
import types
from pathlib import Path

import pytest

import services.scheduler_jobs as scheduler_jobs
from services.selection_input_quality import SelectionInputQuality


@pytest.fixture(autouse=True)
def _isolated_v2_status(monkeypatch, tmp_path):
    # 원본 data/ 에 쓰지 않는다
    monkeypatch.setattr(scheduler_jobs, "V2_STATUS_FILE", str(tmp_path / "v2_screener_status.json"))
    monkeypatch.setattr(
        scheduler_jobs, "require_selection_inputs",
        lambda _directory, day: SelectionInputQuality(day, 1, 1, 1, ("pykrx",), frozenset({"005930"})),
    )


def _open_market_scheduler(monkeypatch, create):
    monkeypatch.setattr(scheduler_jobs, "set_scheduler_runtime_status", lambda **_kwargs: None)
    monkeypatch.setattr(scheduler_jobs.MarketSchedule, "is_market_open", lambda _date: True)
    monkeypatch.setattr(
        scheduler_jobs,
        "_load_init_data_functions",
        lambda: {"create_jongga_v2_latest": create, "send_jongga_notification": lambda: None},
    )


def _v2_running() -> bool:
    return json.loads(Path(scheduler_jobs.V2_STATUS_FILE).read_text(encoding="utf-8"))["isRunning"]


@pytest.mark.parametrize("failure", [None, "prices", "vcp", "notification"])
def test_daily_analysis_records_outcome_and_stage(monkeypatch, failure):
    updates = []
    monkeypatch.setattr(scheduler_jobs, "set_scheduler_runtime_status", lambda **kw: updates.append(kw))
    def notification():
        if failure == "notification":
            raise RuntimeError("notification error")

    monkeypatch.setattr(scheduler_jobs, "_load_init_data_functions", lambda: {
        "create_daily_prices": lambda: failure != "prices",
        "create_institutional_trend": lambda: True,
        "create_signals_log": lambda **_: failure != "vcp",
        "send_jongga_notification": notification,
    })
    monkeypatch.setattr(scheduler_jobs, "run_jongga_v2_analysis", lambda **_: True)
    scheduler_jobs.run_daily_closing_analysis(test_mode=True)
    records = [update["closing_run"] for update in updates if "closing_run" in update]
    assert records[-1]["status"] == ("success" if failure is None else "failed")
    assert records[-1]["finished_at"]
    if failure:
        assert failure in records[-1]["failed_steps"]


def test_daily_failure_is_persisted_in_isolated_runtime_status(monkeypatch, tmp_path):
    from services.scheduler_runtime_status_service import get_scheduler_runtime_status, set_scheduler_runtime_status

    monkeypatch.setattr(
        scheduler_jobs, "set_scheduler_runtime_status",
        lambda **kwargs: set_scheduler_runtime_status(data_dir=str(tmp_path), **kwargs),
    )
    monkeypatch.setattr(scheduler_jobs, "_load_init_data_functions", lambda: {
        "create_daily_prices": lambda: True,
        "create_institutional_trend": lambda: False,
    })
    scheduler_jobs.run_daily_closing_analysis(test_mode=True)
    status = get_scheduler_runtime_status(data_dir=str(tmp_path))
    assert status["closing_run"]["status"] == "failed"
    assert status["closing_run"]["failed_steps"] == ["supply"]
    assert status["is_data_scheduling_running"] is False


def test_catchup_rechecks_manual_claim_under_entry_lock(monkeypatch, tmp_path):
    from services.scheduler_runtime_status_service import closing_entry_lock, get_scheduler_runtime_status
    from services.selection_input_quality import KST
    from datetime import datetime

    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(scheduler_jobs.MarketSchedule, "is_market_open", lambda _: True)
    calls = []
    monkeypatch.setattr(scheduler_jobs, "_load_init_data_functions", lambda: calls.append("started"))
    with closing_entry_lock("data"):
        thread = threading.Thread(
            target=scheduler_jobs.run_daily_closing_analysis,
            kwargs={"catchup": True, "expected_trade_date": datetime.now(KST).date().isoformat()},
        )
        thread.start()
        (tmp_path / "data" / "vcp_status.json").write_text('{"running": true}', encoding="utf-8")
    thread.join(2)
    assert not thread.is_alive()
    assert calls == []
    assert get_scheduler_runtime_status()["closing_blocked"]["reason"] == "manual_running"


def test_scheduled_closing_stops_when_manual_job_is_already_running(monkeypatch, tmp_path):
    from services.scheduler_runtime_status_service import get_scheduler_runtime_status

    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "update_status.json").write_text('{"isRunning": true}', encoding="utf-8")
    monkeypatch.setattr(scheduler_jobs.MarketSchedule, "is_market_open", lambda _: True)
    calls = []
    monkeypatch.setattr(scheduler_jobs, "_load_init_data_functions", lambda: calls.append("started"))
    scheduler_jobs.run_daily_closing_analysis()
    assert calls == []
    assert get_scheduler_runtime_status()["closing_blocked"]["reason"] == "manual_running"


def test_daily_analysis_does_not_run_or_notify_when_saved_inputs_are_incomplete(monkeypatch):
    from services.selection_input_quality import require_selection_inputs

    calls = []
    monkeypatch.setattr(scheduler_jobs, "require_selection_inputs", require_selection_inputs)
    monkeypatch.setattr(scheduler_jobs, "set_scheduler_runtime_status", lambda **_: None)
    monkeypatch.setattr(scheduler_jobs, "_load_init_data_functions", lambda: {
        "create_daily_prices": lambda: True,
        "create_institutional_trend": lambda: True,
        "create_signals_log": lambda **_: calls.append("vcp"),
        "send_jongga_notification": lambda: calls.append("notify"),
    })
    monkeypatch.setattr(scheduler_jobs, "run_jongga_v2_analysis", lambda **_: calls.append("jongga"))

    scheduler_jobs.run_daily_closing_analysis(test_mode=True)

    assert calls == []


def test_run_jongga_v2_analysis_skips_when_market_closed(monkeypatch):
    monkeypatch.setattr(
        scheduler_jobs,
        "set_scheduler_runtime_status",
        lambda **_kwargs: None,
    )
    monkeypatch.setattr(
        scheduler_jobs.MarketSchedule,
        "is_market_open",
        lambda _date: False,
    )
    calls = {"analyze": 0, "notify": 0}
    monkeypatch.setattr(
        scheduler_jobs,
        "_load_init_data_functions",
        lambda: {
            "create_jongga_v2_latest": lambda: calls.__setitem__("analyze", calls["analyze"] + 1),
            "send_jongga_notification": lambda: calls.__setitem__("notify", calls["notify"] + 1),
        },
    )

    scheduler_jobs.run_jongga_v2_analysis(test_mode=False)

    assert calls == {"analyze": 0, "notify": 0}
    # [INFRA-116] 휴장일 분기는 실행권을 잡지 않는다
    assert not Path(scheduler_jobs.V2_STATUS_FILE).exists()


def test_run_jongga_v2_analysis_runs_analysis_and_notification(monkeypatch):
    monkeypatch.setattr(
        scheduler_jobs,
        "set_scheduler_runtime_status",
        lambda **_kwargs: None,
    )
    monkeypatch.setattr(
        scheduler_jobs.MarketSchedule,
        "is_market_open",
        lambda _date: True,
    )
    calls = {"analyze": 0, "notify": 0}
    monkeypatch.setattr(
        scheduler_jobs,
        "_load_init_data_functions",
        lambda: {
            "create_jongga_v2_latest": lambda: calls.__setitem__("analyze", calls["analyze"] + 1) or True,
            "send_jongga_notification": lambda: calls.__setitem__("notify", calls["notify"] + 1),
        },
    )

    scheduler_jobs.run_jongga_v2_analysis(test_mode=False)

    assert calls == {"analyze": 1, "notify": 1}


def test_run_daily_closing_analysis_chains_jongga(monkeypatch):
    monkeypatch.setattr(
        scheduler_jobs,
        "set_scheduler_runtime_status",
        lambda **_kwargs: None,
    )
    monkeypatch.setattr(
        scheduler_jobs.MarketSchedule,
        "is_market_open",
        lambda _date: True,
    )
    events: list[tuple[str, object]] = []
    monkeypatch.setattr(
        scheduler_jobs,
        "_load_init_data_functions",
        lambda: {
            "create_daily_prices": lambda: events.append(("daily_prices", None)) or True,
            "create_institutional_trend": lambda: events.append(("institutional_trend", None)) or True,
            "create_signals_log": lambda run_ai, **_: events.append(("create_signals_log", run_ai)) or True,
            "send_jongga_notification": lambda: events.append(("send_jongga_notification", None)),
        },
    )
    monkeypatch.setattr(
        scheduler_jobs,
        "run_jongga_v2_analysis",
        lambda test_mode=False, send_notification=True, **_: events.append(
            ("run_jongga_v2_analysis", (test_mode, send_notification))
        )
        or True,
    )

    scheduler_jobs.run_daily_closing_analysis(test_mode=True)

    assert events == [
        ("daily_prices", None),
        ("institutional_trend", None),
        ("create_signals_log", True),
        ("run_jongga_v2_analysis", (True, False)),
        ("send_jongga_notification", None),
    ]


def test_run_daily_closing_analysis_updates_scheduler_runtime_status(monkeypatch):
    monkeypatch.setattr(
        scheduler_jobs.MarketSchedule,
        "is_market_open",
        lambda _date: True,
    )
    monkeypatch.setattr(
        scheduler_jobs,
        "_load_init_data_functions",
        lambda: {
            "create_daily_prices": lambda: True,
            "create_institutional_trend": lambda: True,
            "create_signals_log": lambda run_ai, **_: True,
            "send_jongga_notification": lambda: True,
        },
    )
    monkeypatch.setattr(
        scheduler_jobs,
        "run_jongga_v2_analysis",
        lambda test_mode=False, send_notification=True, **_: True,
    )

    scheduler_updates: list[dict[str, object]] = []
    monkeypatch.setattr(
        scheduler_jobs,
        "set_scheduler_runtime_status",
        lambda **kwargs: scheduler_updates.append(kwargs),
    )

    scheduler_jobs.run_daily_closing_analysis(test_mode=True)

    assert scheduler_updates[0]["data_scheduling_running"] is True
    assert scheduler_updates[0]["vcp_scheduling_running"] is False
    assert any(update.get("vcp_scheduling_running") is True for update in scheduler_updates)
    assert scheduler_updates[-1]["data_scheduling_running"] is False
    assert scheduler_updates[-1]["vcp_scheduling_running"] is False
    assert scheduler_updates[-1]["jongga_scheduling_running"] is False


@pytest.mark.parametrize(
    ("failed_step", "daily_result", "institutional_result", "vcp_result", "jongga_result"),
    [
        ("일별 주가", False, True, True, True),
        ("기관/외인 수급", True, False, True, True),
        ("VCP", True, True, False, True),
        ("종가베팅", True, True, True, False),
        ("종가베팅", True, True, True, None),
    ],
)
def test_run_daily_closing_analysis_logs_each_failed_step_without_false_completion(
    monkeypatch,
    caplog,
    failed_step,
    daily_result,
    institutional_result,
    vcp_result,
    jongga_result,
):
    """단계별 실패를 전체 완료로 기록하는 회귀를 막는다."""
    caplog.set_level("INFO", logger=scheduler_jobs.__name__)
    monkeypatch.setattr(scheduler_jobs, "set_scheduler_runtime_status", lambda **_kwargs: None)
    events: list[str] = []
    monkeypatch.setattr(
        scheduler_jobs,
        "_load_init_data_functions",
        lambda: {
            "create_daily_prices": lambda: events.append("daily") or daily_result,
            "create_institutional_trend": lambda: events.append("institutional") or institutional_result,
            "create_signals_log": lambda run_ai, **_: events.append("vcp") or vcp_result,
            "send_jongga_notification": lambda: events.append("notify"),
        },
    )
    monkeypatch.setattr(
        scheduler_jobs,
        "run_jongga_v2_analysis",
        lambda **_kwargs: events.append("jongga") or jongga_result,
    )

    scheduler_jobs.run_daily_closing_analysis(test_mode=True)

    if daily_result is False or institutional_result is False:
        assert events == ["daily", "institutional"]
    else:
        assert events == (["daily", "institutional", "vcp", "jongga", "notify"] if jongga_result else ["daily", "institutional", "vcp", "jongga"])
    assert f"부분 실패: {failed_step}" in caplog.text
    assert "장 마감 정기 분석 및 종가베팅 완료" not in caplog.text


def test_run_daily_closing_analysis_skips_analysis_and_alerts_when_both_inputs_fail(
    monkeypatch,
    caplog,
):
    """두 입력이 실패하면 분석과 알림을 모두 보류한다."""
    caplog.set_level("INFO", logger=scheduler_jobs.__name__)
    monkeypatch.setattr(scheduler_jobs, "set_scheduler_runtime_status", lambda **_kwargs: None)
    events: list[str] = []
    monkeypatch.setattr(
        scheduler_jobs,
        "_load_init_data_functions",
        lambda: {
            "create_daily_prices": lambda: events.append("daily") or False,
            "create_institutional_trend": lambda: events.append("institutional") or False,
            "create_signals_log": lambda run_ai: events.append("vcp") or False,
            "send_jongga_notification": lambda: events.append("notify"),
        },
    )
    monkeypatch.setattr(
        scheduler_jobs,
        "run_jongga_v2_analysis",
        lambda **_kwargs: events.append("jongga") or True,
    )

    scheduler_jobs.run_daily_closing_analysis(test_mode=True)

    assert events == ["daily", "institutional"]
    assert "부분 실패: 일별 주가, 기관/외인 수급" in caplog.text
    assert "장 마감 정기 분석 및 종가베팅 완료" not in caplog.text


def test_run_daily_closing_analysis_treats_none_from_first_three_steps_as_success(
    monkeypatch,
    caplog,
):
    """앞 세 단계의 None 호환을 False 판정으로 좁히는 회귀를 막는다."""
    caplog.set_level("INFO", logger=scheduler_jobs.__name__)
    monkeypatch.setattr(scheduler_jobs, "set_scheduler_runtime_status", lambda **_kwargs: None)
    monkeypatch.setattr(
        scheduler_jobs,
        "_load_init_data_functions",
        lambda: {
            "create_daily_prices": lambda: None,
            "create_institutional_trend": lambda: None,
            "create_signals_log": lambda run_ai, **_: None,
            "send_jongga_notification": lambda: None,
        },
    )
    monkeypatch.setattr(scheduler_jobs, "run_jongga_v2_analysis", lambda **_kwargs: True)

    scheduler_jobs.run_daily_closing_analysis(test_mode=True)

    messages = [record.getMessage() for record in caplog.records]
    notification_index = messages.index("<<< [Scheduler] 종가베팅 알림 처리 종료")
    completion_index = messages.index("<<< [Scheduler] 장 마감 정기 분석 및 종가베팅 완료")
    assert notification_index < completion_index
    assert "장 마감 정기 분석 및 종가베팅 완료" in caplog.text
    assert "부분 실패" not in caplog.text


@pytest.mark.parametrize("failure", ["daily", "notification"])
def test_run_daily_closing_analysis_does_not_log_completion_after_exception_and_resets_status(
    monkeypatch,
    caplog,
    failure,
):
    """수집 또는 알림 예외 뒤에 완료를 기록하거나 실행 상태를 남기는 회귀를 막는다."""
    caplog.set_level("INFO", logger=scheduler_jobs.__name__)
    scheduler_updates: list[dict[str, object]] = []
    monkeypatch.setattr(
        scheduler_jobs,
        "set_scheduler_runtime_status",
        lambda **kwargs: scheduler_updates.append(kwargs),
    )

    def raise_failure() -> None:
        raise RuntimeError(f"{failure} failure")

    monkeypatch.setattr(
        scheduler_jobs,
        "_load_init_data_functions",
        lambda: {
            "create_daily_prices": raise_failure if failure == "daily" else lambda: True,
            "create_institutional_trend": lambda: True,
            "create_signals_log": lambda run_ai, **_: True,
            "send_jongga_notification": raise_failure if failure == "notification" else lambda: None,
        },
    )
    monkeypatch.setattr(scheduler_jobs, "run_jongga_v2_analysis", lambda **_kwargs: True)

    scheduler_jobs.run_daily_closing_analysis(test_mode=True)

    assert "장 마감 정기 분석 및 종가베팅 완료" not in caplog.text
    assert f"장 마감 정기 분석 실패: {failure} failure" in caplog.text
    final_update = scheduler_updates[-1]
    assert final_update["closing_run"]["status"] == "failed"
    assert not any(final_update[key] for key in (
        "data_scheduling_running", "vcp_scheduling_running", "jongga_scheduling_running",
    ))


def test_run_market_gate_sync_skips_when_market_closed(monkeypatch):
    monkeypatch.setattr(
        scheduler_jobs.MarketSchedule,
        "is_market_open",
        lambda _date: False,
    )
    called = {"market_gate": 0}
    monkeypatch.setattr(
        scheduler_jobs,
        "_run_market_gate_analysis",
        lambda: called.__setitem__("market_gate", called["market_gate"] + 1),
    )

    scheduler_jobs.run_market_gate_sync()

    assert called["market_gate"] == 0


def test_run_market_gate_sync_runs_when_market_open(monkeypatch):
    monkeypatch.setattr(
        scheduler_jobs.MarketSchedule,
        "is_market_open",
        lambda _date: True,
    )
    called = {"market_gate": 0}
    monkeypatch.setattr(
        scheduler_jobs,
        "_run_market_gate_analysis",
        lambda: called.__setitem__("market_gate", called["market_gate"] + 1),
    )

    scheduler_jobs.run_market_gate_sync()

    assert called["market_gate"] == 1


def test_scheduler_path_resolves_init_data_through_scripts_package(monkeypatch):
    """scripts 패키지에 심은 대역이 스케줄러 잡에도 그대로 적용된다.

    임포트 경로를 통일하기 전에는 이 경로만 최상위 init_data 를 따로 열었다. 그래서
    다른 검사들이 쓰는 fake_scripts 대역이 스케줄러 잡에는 닿지 않았고, 그 경로만
    검증에서 빠져 있었다. 이 검사는 `_load_init_data_functions` 를 바꿔치기하지 않고
    실제 임포트를 그대로 태워서 그 구멍이 메워졌음을 고정한다.
    """
    monkeypatch.setattr(
        scheduler_jobs,
        "set_scheduler_runtime_status",
        lambda **_kwargs: None,
    )
    # 회귀가 나면 대역을 우회해 진짜 init_data 가 열리고 실제 수집과 알림 발송까지
    # 돌아 버린다. 최상위 이름을 미리 막아 그 전에 ImportError 로 끝나게 한다.
    monkeypatch.setitem(sys.modules, "init_data", None)

    calls = {"analyze": 0, "notify": 0}
    fake_scripts = types.ModuleType("scripts")
    fake_scripts.init_data = types.SimpleNamespace(
        create_signals_log=lambda **_k: None,
        create_jongga_v2_latest=lambda: calls.__setitem__("analyze", calls["analyze"] + 1) or True,
        create_daily_prices=lambda **_k: None,
        create_institutional_trend=lambda **_k: None,
        send_jongga_notification=lambda: calls.__setitem__("notify", calls["notify"] + 1),
    )
    monkeypatch.setitem(sys.modules, "scripts", fake_scripts)
    monkeypatch.setattr(
        scheduler_jobs.MarketSchedule,
        "is_market_open",
        lambda _date: True,
    )

    assert scheduler_jobs.run_jongga_v2_analysis(test_mode=False) is True
    assert calls == {"analyze": 1, "notify": 1}


def test_run_daily_closing_analysis_clears_stale_stop_request(monkeypatch):
    # [INFRA-096] 앞선 수동 업데이트 중단이 남긴 플래그가 17:00 수집을 막지 않는다
    import engine.shared as shared_state

    monkeypatch.setattr(scheduler_jobs, "set_scheduler_runtime_status", lambda **_kwargs: None)
    monkeypatch.setattr(shared_state, "STOP_REQUESTED", True)
    seen: list[bool] = []
    monkeypatch.setattr(
        scheduler_jobs,
        "_load_init_data_functions",
        lambda: {
            "create_daily_prices": lambda: seen.append(shared_state.STOP_REQUESTED) or True,
            "create_institutional_trend": lambda: True,
            "create_signals_log": lambda run_ai, **_: True,
            "send_jongga_notification": lambda: None,
        },
    )
    monkeypatch.setattr(
        scheduler_jobs, "run_jongga_v2_analysis", lambda test_mode=False, send_notification=True, **_: True
    )

    scheduler_jobs.run_daily_closing_analysis(test_mode=True)

    assert seen == [False]


def test_run_jongga_v2_analysis_holds_v2_run_claim_during_analysis(monkeypatch):
    seen = []

    def _create():
        seen.append(_v2_running())
        raise RuntimeError("boom")

    _open_market_scheduler(monkeypatch, _create)

    assert scheduler_jobs.run_jongga_v2_analysis(send_notification=False) is False
    assert seen == [True]
    assert _v2_running() is False


def test_run_jongga_v2_analysis_waits_for_manual_run_then_runs(monkeypatch):
    Path(scheduler_jobs.V2_STATUS_FILE).write_text('{"isRunning": true}', encoding="utf-8")
    sleeps = []

    def _manual_finishes(seconds):
        sleeps.append(seconds)
        Path(scheduler_jobs.V2_STATUS_FILE).write_text('{"isRunning": false}', encoding="utf-8")

    seen = []
    monkeypatch.setattr(scheduler_jobs.time, "sleep", _manual_finishes)
    _open_market_scheduler(monkeypatch, lambda: seen.append(_v2_running()) or True)

    assert scheduler_jobs.run_jongga_v2_analysis(send_notification=False) is True
    assert sleeps == [scheduler_jobs.V2_POLL_SECONDS]
    assert seen == [True]
    assert _v2_running() is False


def test_run_jongga_v2_analysis_skips_after_wait_limit_and_keeps_manual_claim(monkeypatch):
    Path(scheduler_jobs.V2_STATUS_FILE).write_text('{"isRunning": true}', encoding="utf-8")
    clock = itertools.count(0, 600)  # 한 번 확인할 때마다 10분 흐른다
    sleeps = []
    monkeypatch.setattr(scheduler_jobs.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(scheduler_jobs.time, "sleep", sleeps.append)
    calls = {"analyze": 0}
    _open_market_scheduler(monkeypatch, lambda: calls.__setitem__("analyze", 1) or True)

    assert scheduler_jobs.run_jongga_v2_analysis(send_notification=False) is False
    assert calls["analyze"] == 0
    assert len(sleeps) == 2  # 10분·20분 뒤 확인, 30분에 멈춘다
    assert _v2_running() is True  # 남의 실행권을 지우지 않는다


def test_manual_run_request_gets_409_while_scheduler_holds_v2_claim(monkeypatch):
    from services.common_update_status_service import _status_file_lock
    from services.kr_market_jongga_runtime_service import launch_jongga_v2_screener, read_v2_status_uncached

    path = scheduler_jobs.V2_STATUS_FILE
    logger = logging.getLogger(__name__)
    started = []

    def _create():
        code, _payload = launch_jongga_v2_screener(
            req_data={},
            load_v2_status=lambda: read_v2_status_uncached(path),
            save_v2_status=lambda running: started.append(running),
            run_jongga_background=lambda **_kwargs: started.append("bg"),
            logger=logger,
            status_lock=lambda: _status_file_lock(path, logger),
        )
        started.append(code)
        return True

    _open_market_scheduler(monkeypatch, _create)

    assert scheduler_jobs.run_jongga_v2_analysis(send_notification=False) is True
    assert started == [409]


def test_run_jongga_v2_analysis_does_not_run_when_claim_write_fails(monkeypatch):
    # 실행권을 파일에 남기지 못하면 수동 요청이 409 를 받지 못하므로 분석하지 않는다
    import services.kr_market_jongga_runtime_service as runtime_module

    def _fail(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(runtime_module, "atomic_write_text", _fail)
    clock = itertools.count(0, scheduler_jobs.V2_WAIT_SECONDS)  # 첫 확인 뒤 곧바로 한도
    monkeypatch.setattr(scheduler_jobs.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(scheduler_jobs.time, "sleep", lambda _seconds: None)
    calls = {"analyze": 0}
    _open_market_scheduler(monkeypatch, lambda: calls.__setitem__("analyze", 1) or True)

    assert scheduler_jobs.run_jongga_v2_analysis(send_notification=False) is False
    assert calls["analyze"] == 0


def test_closing_supply_failure_then_retry_publishes_after_recovery(monkeypatch, tmp_path):
    from datetime import datetime, timedelta

    from services import scheduler
    from services.result_publication import commit_result_files
    from services.scheduler_runtime_status_service import get_scheduler_runtime_status
    from services.selection_input_quality import KST

    monkeypatch.chdir(tmp_path)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    day = "2026-12-01"
    first = datetime(2026, 12, 1, 17, tzinfo=KST)
    clock = [first]

    class FakeClock:
        @staticmethod
        def now(_zone):
            return clock[0]

    events = []

    def prices():
        (data_dir / "daily_prices.csv").write_text("date,ticker,close\n2026-12-01,005930,100\n")
        events.append("prices")
        return True

    def supply():
        events.append("supply")
        if clock[0] == first:
            return False
        (data_dir / "all_institutional_trend_data.csv").write_text("date,ticker\n2026-12-01,005930\n")
        return True

    def vcp(**kwargs):
        assert kwargs["target_date"] == day
        events.append("vcp")
        commit_result_files(data_dir, {"vcp_signals_latest.json": '{"trade_date":"2026-12-01","signals":[]}'})
        return True

    def jongga(**kwargs):
        assert kwargs["selection"].trade_date == day
        events.append("jongga")
        empty = '{"date":"2026-12-01","signals":[]}'
        commit_result_files(data_dir, {"jongga_v2_latest.json": empty, "jongga_v2_results_20261201.json": empty})
        return True

    monkeypatch.setattr(scheduler_jobs, "datetime", FakeClock)
    monkeypatch.setattr(scheduler_jobs.MarketSchedule, "is_market_open", lambda _: True)
    monkeypatch.setattr(scheduler_jobs, "_load_init_data_functions", lambda: {
        "create_daily_prices": prices, "create_institutional_trend": supply,
        "create_signals_log": vcp, "send_jongga_notification": lambda: events.append("notify"),
    })
    monkeypatch.setattr(scheduler_jobs, "run_jongga_v2_analysis", jongga)

    scheduler_jobs.run_daily_closing_analysis()
    assert get_scheduler_runtime_status()["closing_run"]["failed_steps"] == ["supply"]
    assert not (data_dir / "jongga_v2_latest.json").exists()
    clock[0] += timedelta(minutes=10)
    scheduler._catch_up_closing("17:00", now=clock[0])
    scheduler._catch_up_closing("17:00", now=clock[0])
    assert events == ["prices", "supply", "supply", "vcp", "jongga", "notify"]
    assert (data_dir / "jongga_v2_results_20261201.json").is_file()
    assert (data_dir / "vcp_signals_latest.json").is_file()
    status = get_scheduler_runtime_status()
    assert (status["closing_run"]["status"], status["closing_run"]["attempt"]) == ("success", 2)
    assert not status["is_data_scheduling_running"]


def test_pending_supply_is_retried_every_interval_until_krx_confirms(monkeypatch, tmp_path):
    """[INFRA-128] KRX 당일 수급 미확정 실패는 한 시간 창과 1회 제한을 넘어 30분 간격으로 다시 시도한다."""
    from datetime import datetime, timedelta

    from services import scheduler
    from services.result_publication import commit_result_files
    from services.scheduler_runtime_status_service import get_scheduler_runtime_status
    from services.selection_input_quality import KST
    from services.update_diagnostics import set_supply_failure

    monkeypatch.chdir(tmp_path)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    clock = [datetime(2026, 12, 1, 17, tzinfo=KST)]

    class FakeClock:
        @staticmethod
        def now(_zone):
            return clock[0]

    events = []
    confirmed_at = datetime(2026, 12, 1, 20, 30, tzinfo=KST)

    def prices():
        (data_dir / "daily_prices.csv").write_text("date,ticker,close\n2026-12-01,005930,100\n")
        events.append("prices")
        return True

    def supply():
        events.append("supply")
        if clock[0] < confirmed_at:
            set_supply_failure("supply_source_pending")
            return False
        (data_dir / "all_institutional_trend_data.csv").write_text("date,ticker\n2026-12-01,005930\n")
        return True

    def publish(name):
        def run(**_kwargs):
            events.append(name)
            empty = '{"date":"2026-12-01","trade_date":"2026-12-01","signals":[]}'
            files = ({"vcp_signals_latest.json": empty} if name == "vcp"
                     else {"jongga_v2_latest.json": empty, "jongga_v2_results_20261201.json": empty})
            commit_result_files(data_dir, files)
            return True
        return run

    monkeypatch.setattr(scheduler_jobs, "datetime", FakeClock)
    monkeypatch.setattr(scheduler_jobs.MarketSchedule, "is_market_open", lambda _: True)
    monkeypatch.setattr(scheduler_jobs, "_load_init_data_functions", lambda: {
        "create_daily_prices": prices, "create_institutional_trend": supply,
        "create_signals_log": publish("vcp"), "send_jongga_notification": lambda: events.append("notify"),
    })
    monkeypatch.setattr(scheduler_jobs, "run_jongga_v2_analysis", publish("jongga"))

    scheduler_jobs.run_daily_closing_analysis()
    run = get_scheduler_runtime_status()["closing_run"]
    assert (run["failed_steps"], run["supply_reason"], run["attempt"]) == (["supply"], "supply_source_pending", 1)

    # 29분 뒤에는 아직 아니고, 30분마다 한 번씩 다시 시도한다. 20:30 이후 첫 시도에서 확정 자료로 끝난다
    scheduler._catch_up_closing("17:00", now=clock[0] + timedelta(minutes=29))
    assert events == ["prices", "supply"]
    while get_scheduler_runtime_status()["closing_run"]["status"] == "failed":
        clock[0] += timedelta(minutes=31)
        scheduler._catch_up_closing("17:00", now=clock[0])
    status = get_scheduler_runtime_status()["closing_run"]
    assert events == ["prices", "supply"] + ["supply"] * 6 + ["supply", "vcp", "jongga", "notify"]
    assert (status["status"], status["attempt"]) == ("success", 8)
    assert "supply_reason" not in status


def test_failed_jongga_step_is_retried_once_without_recollecting(monkeypatch, tmp_path):
    """[JONGGA-048] 종가 AI 단계만 실패하면 30분 뒤 종가베팅만 한 번 다시 돈다. 수집·VCP(AI) 는 다시 돌지 않는다."""
    from datetime import datetime, timedelta

    from services import scheduler
    from services.result_publication import commit_result_files
    from services.scheduler_runtime_status_service import get_scheduler_runtime_status
    from services.selection_input_quality import KST

    monkeypatch.chdir(tmp_path)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    day = "2026-12-01"
    clock = [datetime(2026, 12, 1, 17, tzinfo=KST)]

    class FakeClock:
        @staticmethod
        def now(_zone):
            return clock[0]

    events = []

    def prices():
        (data_dir / "daily_prices.csv").write_text("date,ticker,close\n2026-12-01,005930,100\n")
        events.append("prices")
        return True

    def supply():
        (data_dir / "all_institutional_trend_data.csv").write_text("date,ticker\n2026-12-01,005930\n")
        events.append("supply")
        return True

    def vcp(**kwargs):
        events.append("vcp")
        commit_result_files(data_dir, {"vcp_signals_latest.json": '{"trade_date":"2026-12-01","signals":[]}'})
        return True

    outcomes = iter([False, False, True])

    def jongga(**kwargs):
        assert kwargs["selection"].trade_date == day
        events.append("jongga")
        if not next(outcomes):
            return False
        empty = '{"date":"2026-12-01","signals":[]}'
        commit_result_files(data_dir, {"jongga_v2_latest.json": empty, "jongga_v2_results_20261201.json": empty})
        return True

    monkeypatch.setattr(scheduler_jobs, "datetime", FakeClock)
    monkeypatch.setattr(scheduler_jobs.MarketSchedule, "is_market_open", lambda _: True)
    monkeypatch.setattr(scheduler_jobs, "_load_init_data_functions", lambda: {
        "create_daily_prices": prices, "create_institutional_trend": supply,
        "create_signals_log": vcp, "send_jongga_notification": lambda: events.append("notify"),
    })
    monkeypatch.setattr(scheduler_jobs, "run_jongga_v2_analysis", jongga)

    scheduler_jobs.run_daily_closing_analysis()
    assert get_scheduler_runtime_status()["closing_run"]["failed_steps"] == ["jongga"]
    clock[0] += timedelta(minutes=29)
    scheduler._catch_up_closing("17:00", now=clock[0])
    assert events == ["prices", "supply", "vcp", "jongga"]
    clock[0] += timedelta(minutes=1)
    scheduler._catch_up_closing("17:00", now=clock[0])
    assert events == ["prices", "supply", "vcp", "jongga", "jongga"]
    status = get_scheduler_runtime_status()
    assert (status["closing_run"]["failed_steps"], status["closing_run"]["attempt"]) == (["jongga"], 2)
    # 두 번째 실패 뒤에는 더 시도하지 않는다
    clock[0] += timedelta(minutes=30)
    scheduler._catch_up_closing("17:00", now=clock[0])
    assert events == ["prices", "supply", "vcp", "jongga", "jongga"]
    assert not (data_dir / "jongga_v2_latest.json").exists()


def test_failed_jongga_retry_publishes_and_notifies(monkeypatch, tmp_path):
    """[JONGGA-048] 다시 돈 종가베팅이 성공하면 결과를 저장하고 알림을 보낸다."""
    from datetime import datetime, timedelta

    from services import scheduler
    from services.result_publication import commit_result_files
    from services.scheduler_runtime_status_service import get_scheduler_runtime_status
    from services.selection_input_quality import KST

    monkeypatch.chdir(tmp_path)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    clock = [datetime(2026, 12, 1, 17, tzinfo=KST)]

    class FakeClock:
        @staticmethod
        def now(_zone):
            return clock[0]

    events = []
    (data_dir / "daily_prices.csv").write_text("date,ticker,close\n2026-12-01,005930,100\n")
    (data_dir / "all_institutional_trend_data.csv").write_text("date,ticker\n2026-12-01,005930\n")
    outcomes = iter([False, True])

    def jongga(**kwargs):
        events.append("jongga")
        if not next(outcomes):
            return False
        empty = '{"date":"2026-12-01","signals":[]}'
        commit_result_files(data_dir, {"jongga_v2_latest.json": empty, "jongga_v2_results_20261201.json": empty})
        return True

    def vcp(**kwargs):
        events.append("vcp")
        commit_result_files(data_dir, {"vcp_signals_latest.json": '{"trade_date":"2026-12-01","signals":[]}'})
        return True

    monkeypatch.setattr(scheduler_jobs, "datetime", FakeClock)
    monkeypatch.setattr(scheduler_jobs.MarketSchedule, "is_market_open", lambda _: True)
    monkeypatch.setattr(scheduler_jobs, "_load_init_data_functions", lambda: {
        "create_daily_prices": lambda: events.append("prices") or True,
        "create_institutional_trend": lambda: events.append("supply") or True,
        "create_signals_log": vcp, "send_jongga_notification": lambda: events.append("notify"),
    })
    monkeypatch.setattr(scheduler_jobs, "run_jongga_v2_analysis", jongga)

    scheduler_jobs.run_daily_closing_analysis()
    clock[0] += timedelta(minutes=30)
    scheduler._catch_up_closing("17:00", now=clock[0])
    assert events == ["prices", "supply", "vcp", "jongga", "jongga", "notify"]
    status = get_scheduler_runtime_status()
    assert (status["closing_run"]["status"], status["closing_run"]["attempt"]) == ("success", 2)
    assert (data_dir / "jongga_v2_results_20261201.json").is_file()
