#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Scheduler Runtime Status Service 회귀 테스트
"""

from __future__ import annotations

import json
import os
import sys
import threading
import subprocess
import time
from pathlib import Path

import pytest


sys.path.insert(
    0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
)

import services.scheduler_runtime_status_service as runtime_status_service


@pytest.mark.parametrize("content", ['{"closing_run":', '["invalid"]', '{"closing_run":"invalid"}'])
def test_reset_preserves_unreadable_or_invalid_run_ledger(tmp_path, content):
    status_file = tmp_path / "scheduler_runtime_status.json"
    status_file.write_text(content, encoding="utf-8")
    with pytest.raises((ValueError, OSError)):
        runtime_status_service.reset_scheduler_runtime_status(data_dir=str(tmp_path))
    assert status_file.read_text(encoding="utf-8") == content
    with pytest.raises((ValueError, OSError)):
        runtime_status_service.get_scheduler_runtime_status(data_dir=str(tmp_path))


def test_reset_preserves_ledger_when_loading_fails(monkeypatch, tmp_path):
    status_file = tmp_path / "scheduler_runtime_status.json"
    status_file.write_text('{"closing_run":{"status":"running"}}', encoding="utf-8")

    def fail_read(*_args, **_kwargs):
        raise OSError("unreadable ledger")

    monkeypatch.setattr(runtime_status_service, "load_json_payload_from_path", fail_read)
    with pytest.raises(OSError):
        runtime_status_service.reset_scheduler_runtime_status(data_dir=str(tmp_path))
    assert status_file.read_text(encoding="utf-8") == '{"closing_run":{"status":"running"}}'


def test_concurrent_worker_reset_cannot_erase_starting_scheduler(tmp_path):
    writer_script = '''
import pathlib, sys, time
from services import scheduler_runtime_status_service as runtime
folder = pathlib.Path(sys.argv[1])
(folder / 'writer-ready').touch()
runtime.set_scheduler_runtime_status(data_dir=str(folder), data_scheduling_running=True,
    closing_run={'trade_date':'2026-12-01','status':'running'})
(folder / 'writer-done').touch()
while not (folder / 'reset-done').exists():
    time.sleep(.01)
'''
    reset_script = '''
import pathlib, sys, time
from services import scheduler_runtime_status_service as runtime
folder = pathlib.Path(sys.argv[1])
real_write = runtime.atomic_write_text
def delayed_write(path, content):
    (folder / 'reset-ready').touch()
    while not (folder / 'release-reset').exists():
        time.sleep(.01)
    real_write(path, content)
runtime.atomic_write_text = delayed_write
runtime.reset_scheduler_runtime_status(data_dir=str(folder))
(folder / 'reset-done').touch()
'''
    project_dir = str(Path(__file__).resolve().parents[2])
    reset = subprocess.Popen([sys.executable, '-c', reset_script, str(tmp_path)], cwd=project_dir)
    writer = None
    try:
        deadline = time.monotonic() + 5
        while not (tmp_path / 'reset-ready').exists() and time.monotonic() < deadline:
            time.sleep(.01)
        assert (tmp_path / 'reset-ready').exists()
        writer = subprocess.Popen([sys.executable, '-c', writer_script, str(tmp_path)], cwd=project_dir)
        deadline = time.monotonic() + 5
        while not (tmp_path / 'writer-ready').exists() and time.monotonic() < deadline:
            time.sleep(.01)
        assert (tmp_path / 'writer-ready').exists()
        time.sleep(.2)
        (tmp_path / 'release-reset').touch()
        assert reset.wait(timeout=5) == 0
        assert writer.wait(timeout=5) == 0
        status = runtime_status_service.get_scheduler_runtime_status(data_dir=str(tmp_path))
        assert status['is_data_scheduling_running'] is True
        assert status['closing_run']['status'] == 'running'
    finally:
        for process in (writer, reset):
            if process is not None and process.poll() is None:
                process.kill()
                process.wait()


def test_closing_entry_lock_serializes_competing_threads(tmp_path):
    entered = threading.Event()
    finished = threading.Event()

    def compete():
        entered.set()
        with runtime_status_service.closing_entry_lock(str(tmp_path)):
            finished.set()

    with runtime_status_service.closing_entry_lock(str(tmp_path)):
        thread = threading.Thread(target=compete)
        thread.start()
        assert entered.wait(1)
        assert not finished.wait(0.05)
    thread.join(1)
    assert finished.is_set()


def test_closing_run_survives_reset_and_marks_interrupted(tmp_path):
    directory = str(tmp_path)
    runtime_status_service.set_scheduler_runtime_status(
        data_dir=directory,
        data_scheduling_running=True,
        closing_run={"trade_date": "2026-12-01", "status": "running", "stage": "prices"},
    )
    runtime_status_service.reset_scheduler_runtime_status(data_dir=directory)
    status = runtime_status_service.get_scheduler_runtime_status(data_dir=directory)
    assert status["is_data_scheduling_running"] is False
    assert status["closing_run"]["status"] == "interrupted"
    assert status["closing_run"]["stage"] == "prices"


def test_closing_run_keeps_completed_result_on_reset(tmp_path):
    directory = str(tmp_path)
    run = {"trade_date": "2026-12-01", "status": "success", "stage": "complete"}
    runtime_status_service.set_scheduler_runtime_status(data_dir=directory, closing_run=run)
    runtime_status_service.reset_scheduler_runtime_status(data_dir=directory)
    assert runtime_status_service.get_scheduler_runtime_status(data_dir=directory)["closing_run"] == run


def test_get_scheduler_runtime_status_uses_deep_copy_false_loader(monkeypatch, tmp_path):
    captured = {"path": None, "kwargs": None}

    def _loader(path: str, **kwargs):
        captured["path"] = path
        captured["kwargs"] = dict(kwargs)
        return {
            "is_data_scheduling_running": 1,
            "is_jongga_scheduling_running": 0,
            "is_vcp_scheduling_running": True,
        }

    monkeypatch.setattr(runtime_status_service, "load_json_payload_from_path", _loader)

    status = runtime_status_service.get_scheduler_runtime_status(data_dir=str(tmp_path))

    assert captured["path"] == os.path.join(
        str(tmp_path),
        "scheduler_runtime_status.json",
    )
    assert captured["kwargs"]["deep_copy"] is False
    assert status["is_data_scheduling_running"] is True
    assert status["is_jongga_scheduling_running"] is False
    assert status["is_vcp_scheduling_running"] is True


def test_set_scheduler_runtime_status_records_owner_but_get_hides_it(tmp_path):
    # [INFRA-114] 기동 초기화가 소유 워커를 판정하도록 pid 를 남기고, 조회 응답에는 싣지 않는다
    runtime_status_service.set_scheduler_runtime_status(data_dir=str(tmp_path), jongga_scheduling_running=True)

    raw = json.loads((tmp_path / "scheduler_runtime_status.json").read_text(encoding="utf-8"))
    assert (raw["ownerPid"], raw["ownerPpid"]) == (os.getpid(), os.getppid())
    status = runtime_status_service.get_scheduler_runtime_status(data_dir=str(tmp_path))
    assert "ownerPid" not in status and "ownerPpid" not in status
    assert status["is_jongga_scheduling_running"] is True


def test_set_scheduler_runtime_status_overwrites_previous_owner(tmp_path):
    # [INFRA-114] 리더가 바뀌면 새 리더가 다음 기록에서 자기 pid 로 덮는다
    status_file = tmp_path / "scheduler_runtime_status.json"
    status_file.write_text(
        json.dumps({"is_data_scheduling_running": True, "ownerPid": 999_999, "ownerPpid": 1}),
        encoding="utf-8",
    )

    runtime_status_service.set_scheduler_runtime_status(data_dir=str(tmp_path), vcp_scheduling_running=True)

    raw = json.loads(status_file.read_text(encoding="utf-8"))
    assert (raw["ownerPid"], raw["ownerPpid"]) == (os.getpid(), os.getppid())
    assert raw["is_data_scheduling_running"] is True


def test_reset_scheduler_runtime_status_rewrites_idle_status_even_if_owner_alive(tmp_path):
    # [INFRA-114] 실행 중 플래그가 없으면 소유자가 살아 있어도 기본값으로 다시 쓴다
    status_file = tmp_path / "scheduler_runtime_status.json"
    status_file.write_text(
        json.dumps({"is_data_scheduling_running": False, "updated_at": "old", "ownerPid": os.getppid(), "ownerPpid": os.getppid()}),
        encoding="utf-8",
    )

    runtime_status_service.reset_scheduler_runtime_status(data_dir=str(tmp_path))

    raw = json.loads(status_file.read_text(encoding="utf-8"))
    assert raw["updated_at"] != "old"
    assert "ownerPid" not in raw


def test_last_successful_closing_run_survives_the_next_run_and_reset(tmp_path):
    """[INFRA-136] 다음 자동 분석이 시작되면 closing_run 이 덮여 앞 성공 기록이 사라졌다. 그동안 데이터 상태 화면은
    성공 기록이 없어 지난 수동 실패를 다시 보였다(2026-12-03 16:10~16:22). 마지막 성공을 따로 남긴다."""
    directory = str(tmp_path)
    success = {"trade_date": "2026-12-02", "status": "success", "stage": "complete",
               "started_at": "2026-12-02T18:45:09+09:00", "finished_at": "2026-12-02T18:51:23+09:00"}
    runtime_status_service.set_scheduler_runtime_status(data_dir=directory, closing_run=success)
    running = {"trade_date": "2026-12-03", "status": "running", "stage": "prices"}
    runtime_status_service.set_scheduler_runtime_status(data_dir=directory, closing_run=running)

    status = runtime_status_service.get_scheduler_runtime_status(data_dir=directory)
    assert status["closing_run"] == running and status["last_successful_closing_run"] == success

    failed = {**running, "status": "failed", "failed_steps": ["supply"]}
    runtime_status_service.set_scheduler_runtime_status(data_dir=directory, closing_run=failed)
    runtime_status_service.reset_scheduler_runtime_status(data_dir=directory)
    assert runtime_status_service.get_scheduler_runtime_status(
        data_dir=directory)["last_successful_closing_run"] == success   # 실패와 재기동은 마지막 성공을 지우지 않는다

    done = {**running, "status": "success", "stage": "complete"}
    runtime_status_service.set_scheduler_runtime_status(data_dir=directory, closing_run=done)
    assert runtime_status_service.get_scheduler_runtime_status(data_dir=directory)["last_successful_closing_run"] == done
