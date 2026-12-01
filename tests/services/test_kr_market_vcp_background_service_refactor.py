#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
[VCP-031] 「Refresh VCP」 백그라운드 파이프라인의 상태 판정 회귀 테스트
"""

from __future__ import annotations

import json
import logging

import pytest

from scripts import init_data
from services.kr_market_vcp_background_service import run_vcp_background_pipeline
from services import kr_market_vcp_background_service as background
from services.selection_input_quality import SelectionInputQuality


def _run(monkeypatch, tmp_path, *, create_result, latest_signals, failed_input=None):
    """init_data 의 네 단계를 가짜로 바꾸고 파이프라인을 돌린 뒤 상태와 가격 동기화 호출 여부를 돌려준다."""
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "vcp_signals_latest.json").write_text(
        json.dumps({"date": "2026-09-21", "signals": latest_signals}), encoding="utf-8"
    )
    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr(init_data, "create_daily_prices", lambda target_date=None: failed_input != "가격")
    monkeypatch.setattr(init_data, "create_institutional_trend", lambda target_date=None: failed_input != "수급")
    monkeypatch.setattr(init_data, "create_signals_log", lambda **_kwargs: create_result)
    if failed_input != "부분 수급":
        monkeypatch.setattr(background, "require_selection_inputs", lambda *_: SelectionInputQuality(
            "2026-09-21", 1, 1, 1, ("pykrx",), frozenset({"005930"}),
        ))
    synced: list[bool] = []
    monkeypatch.setattr(init_data, "update_vcp_signals_recent_price", lambda: synced.append(True))

    status: dict = {}
    run_vcp_background_pipeline(
        target_date=None,
        max_stocks=None,
        status_state=status,
        logger=logging.getLogger("test.vcp_background"),
    )
    return status, synced


@pytest.mark.parametrize("failed_input", ["가격", "수급"])
def test_run_vcp_background_pipeline_blocks_stale_inputs(monkeypatch, tmp_path, failed_input):
    status, synced = _run(
        monkeypatch, tmp_path, create_result=True, latest_signals=[], failed_input=failed_input
    )
    assert status["status"] == "error"
    assert f"{failed_input} 데이터" in status["message"]
    assert synced == []


def test_supply_failure_message_names_price_cause_and_counts(monkeypatch, tmp_path):
    """[INFRA-123] 종가 부족을 수급 공급자 문제처럼 보이지 않게 사유와 수치를 함께 보인다."""
    from services.update_diagnostics import diagnostic_run, set_supply_failure

    def fail(target_date=None):
        set_supply_failure("supply_prices_missing", {
            "target_valid": 1706, "window_complete": 0, "required": 1797, "expected": 1996, "priced": 0,
        })
        return False

    monkeypatch.setattr(init_data, "create_institutional_trend", fail)
    monkeypatch.setattr(init_data, "create_daily_prices", lambda target_date=None: True)
    status: dict = {}
    with diagnostic_run(None):  # 사유를 이 테스트 안에만 둔다
        run_vcp_background_pipeline(target_date=None, max_stocks=None, status_state=status,
                                    logger=logging.getLogger("test.vcp_background"))
    assert status["status"] == "error"
    assert status["message"] == (
        "실패: 수급 데이터 수집 실패 (기준일 유효 종가 부족: 당일 91종목 부족, 5거래일 1,797종목 부족; "
        "당일 1706/1996, 유효 종가 5거래일 0/1996, 기준 1797)"
    )


def test_run_vcp_background_pipeline_does_not_start_without_saved_inputs(monkeypatch, tmp_path):
    status, synced = _run(monkeypatch, tmp_path, create_result=True, latest_signals=[], failed_input="부분 수급")
    assert status["status"] == "error"
    assert "수급" in status["message"]
    assert synced == []


def test_run_vcp_background_pipeline_reports_save_failure_as_error(monkeypatch, tmp_path):
    """create_signals_log 가 False 면 「조건 충족 종목 없음」 성공이 아니라 error 상태와 실패 문구다."""
    status, synced = _run(monkeypatch, tmp_path, create_result=False, latest_signals=[])

    assert status["status"] == "error"
    assert "시그널 저장 실패" in status["message"]
    assert status["running"] is False
    assert synced == []


def test_run_vcp_background_pipeline_counts_signals_from_latest_payload(monkeypatch, tmp_path):
    """True 면 방금 쓴 vcp_signals_latest.json 의 시그널 수를 문구에 싣는다."""
    status, synced = _run(
        monkeypatch,
        tmp_path,
        create_result=True,
        latest_signals=[{"ticker": "000001"}, {"ticker": "000002"}],
    )

    assert status["status"] == "success"
    assert status["message"] == "완료: 2개 시그널 감지"
    assert synced == [True]


def test_run_vcp_background_pipeline_keeps_no_match_message_for_zero_signals(monkeypatch, tmp_path):
    """True 인데 시그널이 0건이면 종전 문구 「완료: 조건 충족 종목 없음」 을 유지한다."""
    status, _synced = _run(monkeypatch, tmp_path, create_result=True, latest_signals=[])

    assert status["status"] == "success"
    assert status["message"] == "완료: 조건 충족 종목 없음"


def test_historical_refresh_counts_requested_date_without_syncing_latest(monkeypatch, tmp_path):
    from unittest.mock import Mock

    directory = tmp_path / "data"
    directory.mkdir()
    latest = directory / "vcp_signals_latest.json"
    latest.write_text(json.dumps({"date": "2026-11-30", "signals": [{}, {}, {}]}), encoding="utf-8")
    (directory / "signals_log.csv").write_text(
        "signal_date,ticker\n2026-11-27,005930\n2026-11-30,000660\n", encoding="utf-8",
    )
    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr(init_data, "create_daily_prices", lambda **_: True)
    monkeypatch.setattr(init_data, "create_institutional_trend", lambda **_: True)
    monkeypatch.setattr(init_data, "create_signals_log", lambda **_: True)
    monkeypatch.setattr(background, "require_selection_inputs", lambda *_: SelectionInputQuality(
        "2026-11-27", 1, 1, 1, ("pykrx",), frozenset({"005930"}),
    ))
    sync = Mock()
    monkeypatch.setattr(init_data, "update_vcp_signals_recent_price", sync)
    status = {}

    run_vcp_background_pipeline("2026-11-27", None, status, logging.getLogger(__name__))

    assert status["message"] == "완료: 1개 시그널 감지"
    sync.assert_not_called()
