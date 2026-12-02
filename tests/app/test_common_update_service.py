#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Common Update Service 단위 테스트
"""

import sys
import types

import pytest

from services.common_update_service import run_background_update_pipeline


def _noop_logger():
    return types.SimpleNamespace(
        info=lambda *_a, **_k: None,
        warning=lambda *_a, **_k: None,
        error=lambda *_a, **_k: None,
    )


def test_run_background_update_pipeline_daily_prices_and_finish(monkeypatch, tmp_path):
    calls = {"daily_prices": 0, "finish": 0}
    statuses: list[tuple[str, str]] = []
    # [INFRA-106] stale 검증은 기대 날짜가 없어도 출력 파일을 읽는다
    from services import common_update_pipeline_steps as step_module

    (tmp_path / "daily_prices.csv").write_text("date,ticker\n2026-02-20,005930\n", encoding="utf-8")
    monkeypatch.setattr(step_module, "_resolve_data_file_path", lambda filename: str(tmp_path / filename))

    fake_scripts = types.ModuleType("scripts")
    fake_scripts.init_data = types.SimpleNamespace(
        create_daily_prices=lambda *_a, **_k: calls.__setitem__("daily_prices", calls["daily_prices"] + 1),
        create_institutional_trend=lambda *_a, **_k: None,
        create_signals_log=lambda *_a, **_k: None,
    )
    monkeypatch.setitem(sys.modules, "scripts", fake_scripts)

    shared_state = types.SimpleNamespace(STOP_REQUESTED=False)

    run_background_update_pipeline(
        target_date="2026-02-21",
        selected_items=["Daily Prices"],
        force=False,
        update_item_status=lambda name, status: statuses.append((name, status)),
        finish_update=lambda: calls.__setitem__("finish", calls["finish"] + 1),
        shared_state=shared_state,
        logger=_noop_logger(),
    )

    assert calls["daily_prices"] == 1
    assert calls["finish"] == 1
    assert statuses == [("Daily Prices", "running"), ("Daily Prices", "done")]


def test_run_background_update_pipeline_honors_stop_request(monkeypatch):
    calls = {"finish": 0}
    statuses: list[tuple[str, str]] = []

    fake_scripts = types.ModuleType("scripts")
    fake_scripts.init_data = types.SimpleNamespace(
        create_daily_prices=lambda *_a, **_k: None,
        create_institutional_trend=lambda *_a, **_k: None,
        create_signals_log=lambda *_a, **_k: None,
    )
    monkeypatch.setitem(sys.modules, "scripts", fake_scripts)

    shared_state = types.SimpleNamespace(STOP_REQUESTED=True)

    run_background_update_pipeline(
        target_date="2026-02-21",
        selected_items=["Daily Prices"],
        force=False,
        update_item_status=lambda name, status: statuses.append((name, status)),
        finish_update=lambda: calls.__setitem__("finish", calls["finish"] + 1),
        shared_state=shared_state,
        logger=_noop_logger(),
    )

    assert calls["finish"] == 1
    assert statuses == []
    # [INFRA-096] 중단된 작업이 끝나면 중단 요청도 끝난다
    assert shared_state.STOP_REQUESTED is False


def test_run_background_update_pipeline_ai_jongga_does_not_touch_ai_analysis_status(monkeypatch, tmp_path):
    from services import common_update_service
    from services.selection_input_quality import SelectionInputQuality

    monkeypatch.setattr(
        common_update_service, "require_selection_inputs",
        lambda *_: SelectionInputQuality("2026-11-30", 1, 1, 1, ("pykrx",), frozenset({"005930"})),
    )
    statuses: list[tuple[str, str]] = []
    calls = {"finish": 0, "screener": 0}

    fake_scripts = types.ModuleType("scripts")
    fake_scripts.init_data = types.SimpleNamespace(
        BASE_DIR=str(tmp_path),
        create_daily_prices=lambda *_a, **_k: None,
        create_institutional_trend=lambda *_a, **_k: None,
        create_signals_log=lambda *_a, **_k: None,
    )
    monkeypatch.setitem(sys.modules, "scripts", fake_scripts)

    async def _run_screener(*_a, **_k):
        calls["screener"] += 1
        return types.SimpleNamespace(signals=[])

    fake_generator = types.ModuleType("engine.generator")
    fake_generator.run_screener = _run_screener
    monkeypatch.setitem(sys.modules, "engine.generator", fake_generator)

    shared_state = types.SimpleNamespace(STOP_REQUESTED=False)

    run_background_update_pipeline(
        target_date=None,
        selected_items=["AI Jongga V2"],
        force=False,
        update_item_status=lambda name, status: statuses.append((name, status)),
        finish_update=lambda: calls.__setitem__("finish", calls["finish"] + 1),
        shared_state=shared_state,
        logger=_noop_logger(),
    )

    assert calls["screener"] == 1
    assert calls["finish"] == 1
    assert ("AI Jongga V2", "running") in statuses
    assert ("AI Jongga V2", "done") in statuses
    assert ("AI Analysis", "done") not in statuses


def test_run_background_update_pipeline_skips_vcp_when_institutional_trend_failed(monkeypatch):
    statuses: list[tuple[str, str]] = []
    calls = {"vcp": 0, "ai": 0, "finish": 0}

    fake_scripts = types.ModuleType("scripts")
    fake_scripts.init_data = types.SimpleNamespace(
        create_daily_prices=lambda *_a, **_k: None,
        create_institutional_trend=lambda *_a, **_k: None,
        create_signals_log=lambda *_a, **_k: None,
    )
    monkeypatch.setitem(sys.modules, "scripts", fake_scripts)

    from services import common_update_service as update_service

    monkeypatch.setattr(
        update_service,
        "run_institutional_trend_step",
        lambda **_kwargs: False,
    )
    monkeypatch.setattr(
        update_service,
        "run_vcp_signals_step",
        lambda **_kwargs: calls.__setitem__("vcp", calls["vcp"] + 1),
    )
    monkeypatch.setattr(
        update_service,
        "run_ai_analysis_step",
        lambda **_kwargs: calls.__setitem__("ai", calls["ai"] + 1),
    )

    run_background_update_pipeline(
        target_date="2026-03-04",
        selected_items=["Institutional Trend", "VCP Signals", "AI Analysis"],
        force=True,
        update_item_status=lambda name, status: statuses.append((name, status)),
        finish_update=lambda: calls.__setitem__("finish", calls["finish"] + 1),
        shared_state=types.SimpleNamespace(STOP_REQUESTED=False),
        logger=_noop_logger(),
    )

    assert calls["vcp"] == 0
    assert calls["ai"] == 0
    assert calls["finish"] == 1
    assert ("VCP Signals", "error") in statuses
    assert ("AI Analysis", "error") in statuses


def test_run_background_update_pipeline_blocks_vcp_and_jongga_when_prices_fail(
    monkeypatch,
):
    statuses: list[tuple[str, str]] = []
    calls = {"finish": 0, "screener": 0}

    fake_scripts = types.ModuleType("scripts")
    fake_scripts.init_data = types.SimpleNamespace(
        create_daily_prices=lambda *_a, **_k: None,
        create_institutional_trend=lambda *_a, **_k: None,
        create_signals_log=lambda *_a, **_k: None,
    )
    monkeypatch.setitem(sys.modules, "scripts", fake_scripts)

    from services import common_update_service as update_service

    monkeypatch.setattr(
        update_service,
        "run_daily_prices_step",
        lambda **_kwargs: False,
    )
    monkeypatch.setattr(update_service, "run_vcp_signals_step", lambda **_: None)
    monkeypatch.setattr(update_service, "run_ai_analysis_step", lambda **_: None)

    async def _run_screener(*_a, **_k):
        calls["screener"] += 1

    fake_generator = types.ModuleType("engine.generator")
    fake_generator.run_screener = _run_screener
    monkeypatch.setitem(sys.modules, "engine.generator", fake_generator)

    run_background_update_pipeline(
        target_date="2026-03-06",
        selected_items=["Daily Prices", "VCP Signals", "AI Analysis", "AI Jongga V2"],
        force=True,
        update_item_status=lambda name, status: statuses.append((name, status)),
        finish_update=lambda: calls.__setitem__("finish", calls["finish"] + 1),
        shared_state=types.SimpleNamespace(STOP_REQUESTED=False),
        logger=_noop_logger(),
    )

    assert calls["screener"] == 0
    assert calls["finish"] == 1
    assert ("VCP Signals", "error") in statuses
    assert ("AI Jongga V2", "error") in statuses
    assert ("AI Analysis", "error") in statuses
    assert ("AI Analysis", "done") not in statuses


def test_vcp_persistence_failure_does_not_reuse_old_ai_results(monkeypatch, tmp_path):
    from services import common_update_service as service
    from services.selection_input_quality import SelectionInputQuality
    from unittest.mock import Mock

    fake_scripts = types.ModuleType("scripts")
    fake_scripts.init_data = types.SimpleNamespace(
        BASE_DIR=str(tmp_path), create_signals_log=lambda *_a, **_k: False,
    )
    monkeypatch.setitem(sys.modules, "scripts", fake_scripts)
    monkeypatch.setattr(service, "require_selection_inputs", lambda *_: SelectionInputQuality(
        "2026-11-30", 1, 1, 1, ("pykrx",), frozenset({"005930"}),
    ))
    analyze = Mock()
    monkeypatch.setattr(service, "run_ai_analysis_step", analyze)
    statuses = []
    run_background_update_pipeline(
        target_date="2026-11-30", selected_items=["VCP Signals", "AI Analysis"], force=False,
        update_item_status=lambda *status: statuses.append(status), finish_update=lambda: None,
        shared_state=types.SimpleNamespace(STOP_REQUESTED=False), logger=_noop_logger(),
    )

    assert ("VCP Signals", "error") in statuses
    assert ("AI Analysis", "error") in statuses
    analyze.assert_not_called()


def test_stop_update_records_request_in_shared_status_not_local_flag(tmp_path):
    # [INFRA-097] 중단 요청은 모든 워커가 읽는 상태 파일에 남고, 요청을 받은 워커의 플래그는 켜지 않는다
    import threading

    from services.common_update_status_service import finish_update, load_update_status, start_update, stop_update

    status_file = str(tmp_path / "update_status.json")
    lock = threading.Lock()
    shared_state = types.SimpleNamespace(STOP_REQUESTED=False)
    kwargs = dict(update_lock=lock, update_status_file=status_file, logger=_noop_logger())

    start_update(items_list=["Daily Prices"], shared_state=shared_state, **kwargs)
    stop_update(**kwargs)

    assert load_update_status(update_status_file=status_file, logger=_noop_logger())["stopRequested"] is True
    assert shared_state.STOP_REQUESTED is False

    finish_update(start_time=shared_state.LOCAL_RUN_START_TIME, **kwargs)
    shared_state.LOCAL_PIPELINE_ACTIVE = False  # 앞 실행의 파이프라인이 끝났다
    start_update(items_list=["Daily Prices"], shared_state=shared_state, **kwargs)
    restarted = load_update_status(update_status_file=status_file, logger=_noop_logger())
    assert restarted["stopRequested"] is False
    # 이 워커가 시작한 실행을 기록해 감시가 같은 워커의 새 실행을 구분한다
    assert shared_state.LOCAL_RUN_START_TIME == restarted["startTime"]


def test_start_update_records_owner_pid(tmp_path):
    # [INFRA-107] 기동 초기화가 소유 워커 생존을 판정하도록 실행한 워커 pid 를 남긴다
    import os
    import threading

    from services.common_update_status_service import load_update_status, start_update

    status_file = str(tmp_path / "update_status.json")
    kwargs = dict(update_lock=threading.Lock(), update_status_file=status_file, logger=_noop_logger())

    assert start_update(items_list=["Daily Prices"], shared_state=types.SimpleNamespace(), **kwargs) is True
    status = load_update_status(update_status_file=status_file, logger=_noop_logger())
    assert (status["ownerPid"], status["ownerPpid"]) == (os.getpid(), os.getppid())


def test_start_update_refuses_while_local_pipeline_active(tmp_path):
    # [INFRA-099] 이 워커에서 중단된 실행이 아직 돌면 새 시작을 받지 않는다. 상태를 그대로 둬야 옛 실행의 감시가 멈춘다
    import threading

    from services.common_update_status_service import load_update_status, start_update, stop_update

    status_file = str(tmp_path / "update_status.json")
    shared_state = types.SimpleNamespace(STOP_REQUESTED=False)
    kwargs = dict(update_lock=threading.Lock(), update_status_file=status_file, logger=_noop_logger())

    assert start_update(items_list=["Daily Prices"], shared_state=shared_state, **kwargs) is True
    stop_update(**kwargs)
    stopped = load_update_status(update_status_file=status_file, logger=_noop_logger())
    shared_state.LOCAL_PIPELINE_ACTIVE = True
    shared_state.STOP_REQUESTED = True  # 옛 실행의 감시가 이미 켠 값

    assert start_update(items_list=["VCP Signals"], shared_state=shared_state, **kwargs) is False
    assert load_update_status(update_status_file=status_file, logger=_noop_logger()) == stopped
    assert shared_state.LOCAL_RUN_START_TIME == stopped["startTime"]
    assert shared_state.STOP_REQUESTED is True


def test_start_update_refuses_restart_before_thread_enters_pipeline(tmp_path):
    # [INFRA-104] 시작 처리와 스레드의 파이프라인 진입 사이에도 같은 워커의 재시작을 거부한다.
    # 받으면 옛 스레드가 새 실행의 시각을 읽어 감시는 옛 실행을 멈추지 않고 항목 가드도 통과시킨다
    import threading

    from services.common_update_status_service import load_update_status, start_update, stop_update

    status_file = str(tmp_path / "update_status.json")
    shared_state = types.SimpleNamespace(STOP_REQUESTED=False)
    kwargs = dict(update_lock=threading.Lock(), update_status_file=status_file, logger=_noop_logger())

    assert start_update(items_list=["Daily Prices"], shared_state=shared_state, **kwargs) is True
    stop_update(**kwargs)  # 다른 워커의 중단. 이 워커의 스레드는 아직 파이프라인에 들어가지 않았다
    stopped = load_update_status(update_status_file=status_file, logger=_noop_logger())

    assert start_update(items_list=["VCP Signals"], shared_state=shared_state, **kwargs) is False
    assert load_update_status(update_status_file=status_file, logger=_noop_logger()) == stopped
    assert shared_state.LOCAL_RUN_START_TIME == stopped["startTime"]


def test_run_background_update_pipeline_clears_flag_when_watcher_cannot_start(monkeypatch):
    # [INFRA-104] start_update 가 켠 플래그는 감시 스레드를 띄우지 못해도 꺼지고 실행도 끝나야 한다.
    # 남으면 이 워커는 상태가 실행 중이 아닌데도 재기동 전까지 시작을 거부한다
    import services.common_update_service as service

    class _NoThread:
        def __init__(self, *_a, **_k):
            pass

        def start(self):
            raise RuntimeError("can't start new thread")

    monkeypatch.setattr(service.threading, "Thread", _NoThread)
    monkeypatch.setitem(sys.modules, "scripts", types.ModuleType("scripts"))
    shared_state = types.SimpleNamespace(STOP_REQUESTED=False, LOCAL_PIPELINE_ACTIVE=True, LOCAL_RUN_START_TIME="run-A")
    finished: list[bool] = []

    run_background_update_pipeline(
        target_date=None,
        selected_items=["QA Noop"],
        force=False,
        update_item_status=lambda *_a: None,
        finish_update=lambda: finished.append(True),
        shared_state=shared_state,
        logger=_noop_logger(),
        load_update_status=lambda: {"startTime": "run-A"},
    )

    assert finished == [True]
    assert shared_state.LOCAL_PIPELINE_ACTIVE is False


def test_run_background_update_pipeline_marks_local_pipeline_active(monkeypatch):
    # [INFRA-099] 도는 동안 켜고, 수집기가 예외로 끝나도 끈다. 켜진 채 남으면 이 워커는 재기동 전까지 시작을 거부한다
    shared_state = types.SimpleNamespace(STOP_REQUESTED=False)
    seen: list[bool] = []

    def _collect(*_a, **_k):
        seen.append(shared_state.LOCAL_PIPELINE_ACTIVE)
        raise RuntimeError("boom")

    fake_scripts = types.ModuleType("scripts")
    fake_scripts.init_data = types.SimpleNamespace(create_daily_prices=_collect)
    monkeypatch.setitem(sys.modules, "scripts", fake_scripts)

    run_background_update_pipeline(
        target_date="2026-02-21",
        selected_items=["Daily Prices"],
        force=False,
        update_item_status=lambda *_a: None,
        finish_update=lambda: None,
        shared_state=shared_state,
        logger=_noop_logger(),
    )

    assert seen == [True]
    assert shared_state.LOCAL_PIPELINE_ACTIVE is False


def test_run_background_update_pipeline_clears_local_pipeline_after_finish_even_if_it_fails(monkeypatch):
    # [INFRA-099] 표시는 finish_update 뒤에 끈다. 먼저 끄면 같은 워커의 새 시작이 끼어들어 그 상태를 끝낼 수 있다.
    # finish_update 가 예외를 내도 끄지 않으면 이 워커는 재기동 전까지 시작을 거부한다(critic 지적 a)
    import pytest

    shared_state = types.SimpleNamespace(STOP_REQUESTED=False)
    seen_at_finish: list[bool] = []

    def _finish():
        seen_at_finish.append(shared_state.LOCAL_PIPELINE_ACTIVE)
        raise OSError("status write failed")

    fake_scripts = types.ModuleType("scripts")
    fake_scripts.init_data = types.SimpleNamespace(create_daily_prices=lambda *_a, **_k: True)
    monkeypatch.setitem(sys.modules, "scripts", fake_scripts)

    with pytest.raises(OSError):
        run_background_update_pipeline(
            target_date="2026-02-21",
            selected_items=["Daily Prices"],
            force=False,
            update_item_status=lambda *_a: None,
            finish_update=_finish,
            shared_state=shared_state,
            logger=_noop_logger(),
        )

    assert seen_at_finish == [True]
    assert shared_state.LOCAL_PIPELINE_ACTIVE is False


def test_run_background_update_pipeline_sees_stop_request_from_other_worker(monkeypatch):
    # [INFRA-097] 다른 워커가 상태에 남긴 중단 요청을 감시 스레드가 이 워커의 플래그로 옮긴다
    import time

    import services.common_update_service as service

    monkeypatch.setattr(service, "STOP_WATCH_INTERVAL_SECONDS", 0.01)
    status = {"isRunning": True, "startTime": "run-1", "stopRequested": False}
    shared_state = types.SimpleNamespace(STOP_REQUESTED=False)
    seen: list[bool] = []

    def _collect(*_a, **_k):
        status.update(isRunning=False, stopRequested=True)  # 다른 워커의 stop_update
        deadline = time.monotonic() + 2
        while not shared_state.STOP_REQUESTED and time.monotonic() < deadline:
            time.sleep(0.01)
        seen.append(shared_state.STOP_REQUESTED)

    fake_scripts = types.ModuleType("scripts")
    fake_scripts.init_data = types.SimpleNamespace(create_daily_prices=_collect)
    monkeypatch.setitem(sys.modules, "scripts", fake_scripts)
    finished: list[bool] = []

    run_background_update_pipeline(
        target_date="2026-02-21",
        selected_items=["Daily Prices"],
        force=False,
        update_item_status=lambda *_a: None,
        finish_update=lambda: finished.append(True),
        shared_state=shared_state,
        logger=_noop_logger(),
        load_update_status=lambda: dict(status),
    )

    assert seen == [True]
    assert finished == [True]
    assert shared_state.STOP_REQUESTED is False


def test_run_background_update_pipeline_superseded_run_leaves_new_run_alone(monkeypatch):
    # [INFRA-097] 중단된 옛 실행이 늦게 끝나도 그 사이 시작한 새 실행의 중단 요청과 상태를 건드리지 않는다
    status = {"isRunning": True, "startTime": "run-1", "stopRequested": False}
    shared_state = types.SimpleNamespace(STOP_REQUESTED=False)

    def _collect(*_a, **_k):
        status.update(startTime="run-2", stopRequested=True)  # 새 실행이 시작돼 다시 중단됨
        shared_state.STOP_REQUESTED = True

    fake_scripts = types.ModuleType("scripts")
    fake_scripts.init_data = types.SimpleNamespace(create_daily_prices=_collect)
    monkeypatch.setitem(sys.modules, "scripts", fake_scripts)
    finished: list[bool] = []

    run_background_update_pipeline(
        target_date="2026-02-21",
        selected_items=["Daily Prices"],
        force=False,
        update_item_status=lambda *_a: None,
        finish_update=lambda: finished.append(True),
        shared_state=shared_state,
        logger=_noop_logger(),
        load_update_status=lambda: dict(status),
    )

    # [INFRA-098] 파이프라인은 항상 부르고, 대체된 실행인지는 finish_update 가 잠금 안에서 가린다
    # (tests/services/test_common_update_status_service.py::test_finish_from_replaced_run_leaves_new_run)
    assert finished == [True]
    # 옛 실행의 워커에 값을 남기지 않는다. 같은 워커의 새 실행이면 그 실행의 감시가 다시 켠다(리뷰 지적 1)
    assert shared_state.STOP_REQUESTED is False


def test_run_background_update_pipeline_without_start_time_still_finishes(monkeypatch):
    # [INFRA-097] 상태에서 startTime 을 읽지 못하면 종전처럼 항상 끝내 isRunning 이 고착되지 않는다(리뷰 지적 3·4)
    fake_scripts = types.ModuleType("scripts")
    fake_scripts.init_data = types.SimpleNamespace(create_daily_prices=lambda *_a, **_k: None)
    monkeypatch.setitem(sys.modules, "scripts", fake_scripts)
    finished: list[bool] = []
    reads = iter([{}, {"startTime": "run-2"}])

    run_background_update_pipeline(
        target_date="2026-02-21",
        selected_items=["Daily Prices"],
        force=False,
        update_item_status=lambda *_a: None,
        finish_update=lambda: finished.append(True),
        shared_state=types.SimpleNamespace(STOP_REQUESTED=False),
        logger=_noop_logger(),
        load_update_status=lambda: next(reads),
    )

    assert finished == [True]


def _run_superseded_before_first_poll(monkeypatch, superseded_by_local_run):
    import time

    import services.common_update_service as service

    monkeypatch.setattr(service, "STOP_WATCH_INTERVAL_SECONDS", 0.01)
    status = {"isRunning": True, "startTime": "run-1", "stopRequested": False}
    shared_state = types.SimpleNamespace(STOP_REQUESTED=False, LOCAL_RUN_START_TIME="run-1")
    seen: list[bool] = []

    def _collect(*_a, **_k):
        # 감시가 처음 읽기 전에 중단과 새 실행 시작이 모두 끝났다
        status.update(isRunning=True, startTime="run-2", stopRequested=False)
        if superseded_by_local_run:
            shared_state.LOCAL_RUN_START_TIME = "run-2"
        deadline = time.monotonic() + 0.3
        while not shared_state.STOP_REQUESTED and time.monotonic() < deadline:
            time.sleep(0.01)
        seen.append(shared_state.STOP_REQUESTED)

    fake_scripts = types.ModuleType("scripts")
    fake_scripts.init_data = types.SimpleNamespace(create_daily_prices=_collect)
    monkeypatch.setitem(sys.modules, "scripts", fake_scripts)
    run_background_update_pipeline(
        target_date="2026-02-21",
        selected_items=["Daily Prices"],
        force=False,
        update_item_status=lambda *_a: None,
        finish_update=lambda: None,
        shared_state=shared_state,
        logger=_noop_logger(),
        load_update_status=lambda: dict(status),
    )
    return seen


def test_run_background_update_pipeline_stops_when_superseded_by_other_worker(monkeypatch):
    # [INFRA-097] 중단 뒤 1초 안에 다른 워커가 새 실행을 시작해도 옛 실행은 멈춘다(QA S-3)
    assert _run_superseded_before_first_poll(monkeypatch, superseded_by_local_run=False) == [True]


def test_run_background_update_pipeline_superseded_by_local_run_keeps_shared_flag(monkeypatch):
    # [INFRA-097] 새 실행이 같은 워커면 플래그를 함께 쓰므로 옛 실행을 멈추려고 새 실행까지 멈추지 않는다
    assert _run_superseded_before_first_poll(monkeypatch, superseded_by_local_run=True) == [False]


def test_run_background_update_pipeline_ignores_status_without_start_time(monkeypatch):
    # [INFRA-097] 상태 파일이 사라져 기본값(startTime 없음)을 읽어도 정상 실행을 대체된 것으로 보지 않는다(critic 지적 4)
    import time

    import services.common_update_service as service

    monkeypatch.setattr(service, "STOP_WATCH_INTERVAL_SECONDS", 0.01)
    status = {"isRunning": True, "startTime": "run-1", "stopRequested": False}
    shared_state = types.SimpleNamespace(STOP_REQUESTED=False, LOCAL_RUN_START_TIME="run-1")
    seen: list[bool] = []

    def _collect(*_a, **_k):
        status.clear()
        status.update(isRunning=False, currentItem=None, items=[])  # default_update_status 에 startTime 이 없는 경우
        time.sleep(0.1)
        seen.append(shared_state.STOP_REQUESTED)

    fake_scripts = types.ModuleType("scripts")
    fake_scripts.init_data = types.SimpleNamespace(create_daily_prices=_collect)
    monkeypatch.setitem(sys.modules, "scripts", fake_scripts)
    run_background_update_pipeline(
        target_date="2026-02-21",
        selected_items=["Daily Prices"],
        force=False,
        update_item_status=lambda *_a: None,
        finish_update=lambda: None,
        shared_state=shared_state,
        logger=_noop_logger(),
        load_update_status=lambda: dict(status),
    )

    assert seen == [False]


def test_run_background_update_pipeline_uses_local_start_time_over_shared_file(monkeypatch):
    # [INFRA-097] 두 워커가 함께 시작해 파일에 다른 워커의 startTime 만 남아도 이 실행의 신원은 이 워커가 정한 값이다(심층 리뷰 2)
    import services.common_update_service as service

    captured: dict = {}
    monkeypatch.setattr(
        service, "_watch_stop_request", lambda _load, start_time, *_a: captured.setdefault("start_time", start_time)
    )
    fake_scripts = types.ModuleType("scripts")
    fake_scripts.init_data = types.SimpleNamespace(create_daily_prices=lambda *_a, **_k: None)
    monkeypatch.setitem(sys.modules, "scripts", fake_scripts)
    finished: list[bool] = []

    run_background_update_pipeline(
        target_date="2026-02-21",
        selected_items=["Daily Prices"],
        force=False,
        update_item_status=lambda *_a: None,
        finish_update=lambda: finished.append(True),
        shared_state=types.SimpleNamespace(STOP_REQUESTED=False, LOCAL_RUN_START_TIME="run-A"),
        logger=_noop_logger(),
        load_update_status=lambda: {"startTime": "run-B"},
    )

    assert captured == {"start_time": "run-A"}
    assert finished == [True]  # [INFRA-098] 끝낼지는 라우트가 묶은 run-A 로 finish_update 가 가린다


def test_route_background_update_wires_status_reader(monkeypatch):
    # [INFRA-097] 라우트 배선이 상태 읽기를 넘기지 않으면 감시가 조용히 꺼진다(심층 리뷰 1)
    import app.routes.common as common

    captured: dict = {}
    monkeypatch.setattr(common, "run_background_update_pipeline", lambda **kwargs: captured.update(kwargs))

    common.run_background_update("2026-02-21", ["Daily Prices"], False)

    assert captured["load_update_status"] is common.load_update_status


@pytest.mark.parametrize("target_date, expected", [("2026-11-28", "2026-11-28"), ("2026/11/28", None)])
def test_route_background_update_records_the_trade_date_for_every_caller(monkeypatch, target_date, expected):
    """[INFRA-133] /api/kr/init-data·/api/kr/refresh 도 이 함수를 지난다. 대상 거래일이 남지 않으면 과거 날짜를
    지정한 실행의 실패가 그날 장 마감 자동 분석의 성공으로 덮여 보인다."""
    import app.routes.common as common

    recorded: list = []
    monkeypatch.setattr(common, "run_background_update_pipeline", lambda **_kwargs: None)
    monkeypatch.setattr(common, "record_update_trade_date", lambda **kwargs: recorded.append(kwargs))
    monkeypatch.setattr(common.shared_state, "LOCAL_RUN_START_TIME", "run-A", raising=False)

    common.run_background_update(target_date, ["Daily Prices"], False)

    assert [(call["trade_date"], call["start_time"]) for call in recorded] == [(expected, "run-A")]


def test_route_background_update_binds_start_time_to_finish(monkeypatch):
    # [INFRA-098] 대체 판정은 finish_update 가 하므로 라우트가 이 실행의 startTime 을 묶어 넘겨야 한다
    import app.routes.common as common

    captured: dict = {}
    finish_calls: list = []
    monkeypatch.setattr(common, "run_background_update_pipeline", lambda **kwargs: captured.update(kwargs))
    monkeypatch.setattr(common, "finish_update_impl", lambda **kwargs: finish_calls.append(kwargs["start_time"]))
    monkeypatch.setattr(common.shared_state, "LOCAL_RUN_START_TIME", "run-A", raising=False)

    common.run_background_update("2026-02-21", ["Daily Prices"], False)
    captured["finish_update"]()

    assert finish_calls == ["run-A"]


def test_route_start_update_returns_refusal(monkeypatch):
    # [INFRA-099] 래퍼가 거부를 돌려주지 않으면 호출자는 None 을 받아 정상 시작으로 본다(심층 리뷰 1)
    import app.routes.common as common

    monkeypatch.setattr(common, "start_update_impl", lambda **_k: False)

    assert common.start_update(["Daily Prices"]) is False


def test_update_item_status_skips_write_for_replaced_run(tmp_path):
    # [INFRA-101] 다른 워커의 새 실행에 대체된 옛 실행은 새 실행의 같은 이름 항목에 쓰지 않는다
    import threading

    from services.common_update_status_service import load_update_status, save_update_status, update_item_status

    status_file = str(tmp_path / "update_status.json")
    kwargs = dict(update_lock=threading.Lock(), update_status_file=status_file, logger=_noop_logger())
    new_run = {
        "isRunning": True,
        "startTime": "run-B",
        "currentItem": None,
        "items": [{"name": "Daily Prices", "status": "pending"}],
    }
    save_update_status(status=new_run, update_status_file=status_file, logger=_noop_logger())

    def _load():
        return load_update_status(update_status_file=status_file, logger=_noop_logger())

    update_item_status(name="Daily Prices", status_code="done", start_time="run-A", **kwargs)
    assert _load() == new_run
    update_item_status(name="Daily Prices", status_code="running", start_time="run-A", **kwargs)
    assert _load() == new_run  # currentItem 도 그대로

    update_item_status(name="Daily Prices", status_code="running", start_time="run-B", **kwargs)
    assert _load()["items"] == [{"name": "Daily Prices", "status": "running"}]
    assert _load()["currentItem"] == "Daily Prices"

    update_item_status(name="Daily Prices", status_code="done", **kwargs)  # 수동 API 는 종전 동작
    assert _load()["items"] == [{"name": "Daily Prices", "status": "done"}]


def test_route_run_background_update_binds_local_start_time(monkeypatch):
    # [INFRA-101] 래퍼는 진입 때의 이 워커 실행 시각을 항목 상태 콜백에 묶어 넘긴다
    import app.routes.common as common

    item_calls: list[dict] = []
    monkeypatch.setattr(common, "update_item_status_impl", lambda **kwargs: item_calls.append(kwargs))
    monkeypatch.setattr(common.shared_state, "LOCAL_RUN_START_TIME", "run-A", raising=False)

    def _pipeline(**kwargs):
        common.shared_state.LOCAL_RUN_START_TIME = "run-later"
        kwargs["update_item_status"]("Daily Prices", "done")

    monkeypatch.setattr(common, "run_background_update_pipeline", _pipeline)

    common.run_background_update("2026-02-21", ["Daily Prices"], False)

    assert [(c["name"], c["status_code"], c["start_time"]) for c in item_calls] == [("Daily Prices", "done", "run-A")]

    common.shared_state.LOCAL_RUN_START_TIME = None  # start_update 를 거치지 않은 실행은 종전처럼 확인하지 않는다
    common.run_background_update("2026-02-21", ["Daily Prices"], False)
    assert item_calls[-1]["start_time"] is None


@pytest.mark.parametrize("complete", [False, True])
def test_selection_quality_and_blocked_reason_after_successful_supply(monkeypatch, tmp_path, complete):
    import pandas as pd

    from services import common_update_service as service
    from services.selection_input_quality import selection_supply_window

    date = "2026-12-01"
    directory = tmp_path / "data"
    directory.mkdir()
    tickers = [f"{i:06d}" for i in range(1, 11)]
    pd.DataFrame({"ticker": tickers}).to_csv(directory / "korean_stocks_list.csv", index=False)
    pd.DataFrame({"date": date, "ticker": tickers, "close": 100}).to_csv(directory / "daily_prices.csv", index=False)
    pd.DataFrame([
        {"date": day, "ticker": ticker, "foreign_buy": 0, "inst_buy": 0, "source": "pykrx"}
        for day in sorted(selection_supply_window(date))
        for ticker in (tickers if day == date or complete else tickers[:8])
    ]).to_csv(directory / "all_institutional_trend_data.csv", index=False)

    fake_scripts = types.ModuleType("scripts")
    fake_scripts.init_data = types.SimpleNamespace(BASE_DIR=str(tmp_path))
    monkeypatch.setitem(sys.modules, "scripts", fake_scripts)
    monkeypatch.setattr(service, "run_institutional_trend_step", lambda **_: True)
    calls = []
    monkeypatch.setattr(service, "run_vcp_signals_step", lambda **_: calls.append("vcp") or pd.DataFrame())
    monkeypatch.setattr(service, "run_ai_analysis_step", lambda **_: calls.append("ai"))
    monkeypatch.setattr(service, "run_ai_jongga_v2_step", lambda **_: calls.append("jongga"))
    failures = []
    service.run_background_update_pipeline(
        target_date=date, selected_items=["Institutional Trend", "VCP Signals", "AI Analysis", "AI Jongga V2"],
        force=True, update_item_status=lambda *_: None, finish_update=lambda: None,
        update_failed_item=lambda *item: failures.append(item),
        shared_state=types.SimpleNamespace(STOP_REQUESTED=False), logger=_noop_logger(),
    )
    assert calls == (["vcp", "ai", "jongga"] if complete else [])
    assert failures == ([] if complete else [
        ("VCP Signals", "blocked_selection_quality", None),
        ("AI Analysis", "blocked_vcp", None),
        ("AI Jongga V2", "blocked_selection_quality", None),
    ])


def test_manual_failure_reason_is_available_in_status_and_history(tmp_path):
    import json
    import sqlite3
    import threading

    from services.common_update_status_service import load_update_status, start_update, update_item_status

    directory = tmp_path
    path = str(directory / "update_status.json")
    options = dict(update_lock=threading.Lock(), update_status_file=path, logger=_noop_logger())
    shared = types.SimpleNamespace(STOP_REQUESTED=False)
    assert start_update(items_list=["Institutional Trend", "VCP Signals"], shared_state=shared, **options)
    run = shared.LOCAL_RUN_START_TIME
    coverage = {"target_valid": 1706, "window_complete": 1664, "required": 1797, "expected": 1996}
    update_item_status(name="Institutional Trend", status_code="error", reason="supply_coverage_shortfall",
                       coverage=coverage, start_time=run, **options)
    update_item_status(name="VCP Signals", status_code="error", reason="blocked_supply", start_time=run, **options)
    status = load_update_status(update_status_file=path, logger=_noop_logger())
    assert status["items"] == [
        {"name": "Institutional Trend", "status": "error", "reason": "supply_coverage_shortfall", "coverage": coverage},
        {"name": "VCP Signals", "status": "error", "reason": "blocked_supply"},
    ]
    with sqlite3.connect(directory / "update_diagnostics.db") as db:
        rows = db.execute("SELECT subject, details FROM update_events WHERE run_id = ? ORDER BY id", (run,)).fetchall()
    assert [(name, json.loads(details)["reason"]) for name, details in rows] == [
        ("Institutional Trend", "supply_coverage_shortfall"), ("VCP Signals", "blocked_supply"),
    ]


def test_manual_diagnostic_marks_status_file_write_failure(monkeypatch, tmp_path):
    import json
    import sqlite3
    import threading

    from services import common_update_status_service as service

    path = str(tmp_path / "update_status.json")
    options = dict(update_lock=threading.Lock(), update_status_file=path, logger=_noop_logger())
    shared = types.SimpleNamespace(STOP_REQUESTED=False)
    assert service.start_update(items_list=["Daily Prices"], shared_state=shared, **options)
    monkeypatch.setattr(service, "save_update_status", lambda **_: False)
    service.update_item_status(name="Daily Prices", status_code="done", start_time=shared.LOCAL_RUN_START_TIME, **options)

    status = service.load_update_status(update_status_file=path, logger=_noop_logger())
    assert status["items"][0]["status"] == "pending"
    with sqlite3.connect(tmp_path / "update_diagnostics.db") as db:
        event = json.loads(db.execute("SELECT details FROM update_events WHERE kind = 'manual_step'").fetchone()[0])
    assert (event["status"], event["status_saved"]) == ("done", 0)


def test_supply_failure_reason_and_counts_reach_status_and_block_analysis(monkeypatch, tmp_path):
    import sys

    from services import common_update_service as service
    from services.update_diagnostics import diagnostic_run, set_supply_failure

    coverage = {"target_valid": 1706, "window_complete": 1664, "required": 1797, "expected": 1996}

    def failing_supply(*, update_item_status, **_):
        set_supply_failure("supply_provider_errors", coverage)
        update_item_status("Institutional Trend", "error")
        return False

    fake_scripts = types.ModuleType("scripts")
    fake_scripts.init_data = types.SimpleNamespace(BASE_DIR=str(tmp_path))
    monkeypatch.setitem(sys.modules, "scripts", fake_scripts)
    monkeypatch.setattr(service, "run_institutional_trend_step", failing_supply)
    monkeypatch.setattr(service, "run_vcp_signals_step", lambda **_: pytest.fail("analysis must not start"))
    monkeypatch.setattr(service, "run_ai_jongga_v2_step", lambda **_: pytest.fail("analysis must not start"))
    failures = []
    with diagnostic_run("run"):
        service.run_background_update_pipeline(
            target_date="2026-12-01", selected_items=["Institutional Trend", "VCP Signals", "AI Analysis", "AI Jongga V2"],
            force=True, update_item_status=lambda *_: None, finish_update=lambda: None,
            update_failed_item=lambda *item: failures.append(item),
            shared_state=types.SimpleNamespace(STOP_REQUESTED=False), logger=_noop_logger(),
        )
    assert failures == [
        ("Institutional Trend", "supply_provider_errors", coverage),
        ("VCP Signals", "blocked_supply", None),
        ("AI Analysis", "blocked_vcp", None),
        ("AI Jongga V2", "blocked_supply", None),
    ]


@pytest.mark.parametrize("price_reason, supply_ok, expected_vcp", [
    # [INFRA-127] 기존 기준일 가격 사용 가능 + 수급 통과면 선정 품질 검사로 넘어간다(가격 갱신은 실패로 남는다)
    ("prices_refresh_failed_existing_usable", True, "selected"),
    # 수급이 실패하면 기존 가격이 충분해도 진입하지 않는다
    ("prices_refresh_failed_existing_usable", False, "blocked_supply"),
    # 기준일 기존 가격이 부족하거나 저장 실패·중단이면 종전대로 막는다
    ("prices_refresh_failed", True, "blocked_prices"),
    ("prices_save_failed", True, "blocked_prices"),
])
def test_existing_target_day_prices_reach_selection_only_with_supply(monkeypatch, tmp_path, price_reason,
                                                                     supply_ok, expected_vcp):
    from services import common_update_service as service
    from services.selection_input_quality import SelectionInputQuality
    from services.update_diagnostics import diagnostic_run, set_price_failure

    fake_scripts = types.ModuleType("scripts")
    fake_scripts.init_data = types.SimpleNamespace(BASE_DIR=str(tmp_path))
    monkeypatch.setitem(sys.modules, "scripts", fake_scripts)

    def _prices_step(*, update_item_status, **_kwargs):
        update_item_status("Daily Prices", "running")
        set_price_failure(price_reason, {"priced": 1970, "required": 1797, "expected": 1996})
        update_item_status("Daily Prices", "error")
        return False

    selected = []
    monkeypatch.setattr(service, "run_daily_prices_step", _prices_step)
    monkeypatch.setattr(service, "run_institutional_trend_step", lambda **_k: supply_ok)
    monkeypatch.setattr(service, "require_selection_inputs", lambda *_a: SelectionInputQuality(
        "2026-12-01", 1996, 1970, 1797, ("pykrx",), frozenset({"005930"}),
    ))
    monkeypatch.setattr(service, "run_vcp_signals_step", lambda **kwargs: selected.append(kwargs["target_date"]))
    failed = {}
    with diagnostic_run("run-127"):
        run_background_update_pipeline(
            target_date="2026-12-01", selected_items=["Daily Prices", "Institutional Trend", "VCP Signals"],
            force=True, update_item_status=lambda *_a: None, finish_update=lambda: None,
            update_failed_item=lambda name, reason, coverage=None: failed.__setitem__(name, (reason, coverage)),
            shared_state=types.SimpleNamespace(STOP_REQUESTED=False), logger=_noop_logger(),
        )

    assert failed["Daily Prices"] == (price_reason, {"priced": 1970, "required": 1797, "expected": 1996})
    if expected_vcp == "selected":
        assert selected == ["2026-12-01"] and "VCP Signals" not in failed
    else:
        assert selected == [] and failed["VCP Signals"] == (expected_vcp, None)
