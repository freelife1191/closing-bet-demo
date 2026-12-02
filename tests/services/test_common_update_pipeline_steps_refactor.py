#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Common Update Pipeline Steps 리팩토링 테스트
"""

from __future__ import annotations

import datetime
import json
import sys
import types

import pandas as pd
import pytest

from services.common_update_pipeline_steps import (
    run_institutional_trend_step,
    run_ai_jongga_v2_step,
    run_daily_prices_step,
    run_vcp_signals_step,
)


def _logger():
    return types.SimpleNamespace(
        info=lambda *_a, **_k: None,
        warning=lambda *_a, **_k: None,
        error=lambda *_a, **_k: None,
    )


def test_run_daily_prices_step_sets_error_on_failure():
    statuses: list[tuple[str, str]] = []

    class _InitData:
        @staticmethod
        def create_daily_prices(*_a, **_k):
            raise RuntimeError("fail")

    run_daily_prices_step(
        init_data=_InitData(),
        target_date="2026-02-21",
        force=False,
        update_item_status=lambda name, status: statuses.append((name, status)),
        shared_state=types.SimpleNamespace(STOP_REQUESTED=False),
        logger=_logger(),
    )

    assert statuses == [("Daily Prices", "running"), ("Daily Prices", "error")]


def test_run_daily_prices_step_sets_error_when_step_returns_false():
    statuses: list[tuple[str, str]] = []

    class _InitData:
        @staticmethod
        def create_daily_prices(*_a, **_k):
            return False

    run_daily_prices_step(
        init_data=_InitData(),
        target_date="2026-02-21",
        force=False,
        update_item_status=lambda name, status: statuses.append((name, status)),
        shared_state=types.SimpleNamespace(STOP_REQUESTED=False),
        logger=_logger(),
    )

    assert statuses == [("Daily Prices", "running"), ("Daily Prices", "error")]


def test_run_daily_prices_step_sets_error_when_latest_date_is_stale(tmp_path, monkeypatch):
    statuses: list[tuple[str, str]] = []
    daily_prices_path = tmp_path / "daily_prices.csv"
    pd.DataFrame(
        [{"date": "2026-03-03", "ticker": "005930", "open": 1, "high": 1, "low": 1, "close": 1, "volume": 1}]
    ).to_csv(daily_prices_path, index=False, encoding="utf-8-sig")

    class _InitData:
        @staticmethod
        def create_daily_prices(*_a, **_k):
            return True

        @staticmethod
        def get_last_trading_date(reference_date=None, **_kwargs):
            _ = reference_date
            return "20260304", datetime.datetime(2026, 3, 4)

    from services import common_update_pipeline_steps as step_module

    monkeypatch.setattr(
        step_module,
        "_resolve_data_file_path",
        lambda filename: str(daily_prices_path) if filename == "daily_prices.csv" else filename,
    )

    run_daily_prices_step(
        init_data=_InitData(),
        target_date="2026-03-04",
        force=False,
        update_item_status=lambda name, status: statuses.append((name, status)),
        shared_state=types.SimpleNamespace(STOP_REQUESTED=False),
        logger=_logger(),
    )

    assert statuses == [("Daily Prices", "running"), ("Daily Prices", "error")]


def test_run_institutional_trend_step_sets_error_when_latest_date_is_stale(tmp_path, monkeypatch):
    statuses: list[tuple[str, str]] = []
    trend_path = tmp_path / "all_institutional_trend_data.csv"
    pd.DataFrame(
        [{"date": "2026-03-03", "ticker": "005930", "foreign_buy": 0, "inst_buy": 0}]
    ).to_csv(trend_path, index=False, encoding="utf-8-sig")

    class _InitData:
        @staticmethod
        def create_institutional_trend(*_a, **_k):
            return True

        @staticmethod
        def get_last_trading_date(reference_date=None, **_kwargs):
            _ = reference_date
            return "20260304", datetime.datetime(2026, 3, 4)

    from services import common_update_pipeline_steps as step_module

    monkeypatch.setattr(
        step_module,
        "_resolve_data_file_path",
        lambda filename: str(trend_path) if filename == "all_institutional_trend_data.csv" else filename,
    )

    run_institutional_trend_step(
        init_data=_InitData(),
        target_date="2026-03-04",
        force=False,
        update_item_status=lambda name, status: statuses.append((name, status)),
        shared_state=types.SimpleNamespace(STOP_REQUESTED=False),
        logger=_logger(),
    )

    assert statuses == [("Institutional Trend", "running"), ("Institutional Trend", "error")]


def test_run_daily_prices_step_skips_stale_check_when_trading_date_unconfirmed(tmp_path, monkeypatch):
    # [INFRA-106] 개장일을 확인하지 못하면(strict 예외) 휴장일일 수 있는 날짜로 stale 판정하지 않는다
    statuses: list[tuple[str, str]] = []
    warnings: list[str] = []
    daily_prices_path = tmp_path / "daily_prices.csv"
    pd.DataFrame(
        [{"date": "2026-03-03", "ticker": "005930", "open": 1, "high": 1, "low": 1, "close": 1, "volume": 1}]
    ).to_csv(daily_prices_path, index=False, encoding="utf-8-sig")

    class _InitData:
        @staticmethod
        def create_daily_prices(*_a, **_k):
            return True

        @staticmethod
        def get_last_trading_date(reference_date=None, strict=False):
            if strict:
                raise RuntimeError("unconfirmed")
            return "20260304", datetime.datetime(2026, 3, 4)

    from services import common_update_pipeline_steps as step_module

    monkeypatch.setattr(
        step_module,
        "_resolve_data_file_path",
        lambda filename: str(daily_prices_path) if filename == "daily_prices.csv" else filename,
    )

    run_daily_prices_step(
        init_data=_InitData(),
        target_date="2026-03-04",
        force=False,
        update_item_status=lambda name, status: statuses.append((name, status)),
        shared_state=types.SimpleNamespace(STOP_REQUESTED=False),
        logger=types.SimpleNamespace(
            info=lambda *_a, **_k: None,
            warning=lambda message, *_a, **_k: warnings.append(message),
            error=lambda *_a, **_k: None,
        ),
    )

    assert statuses == [("Daily Prices", "running"), ("Daily Prices", "done")]
    assert warnings == ["Daily Prices: trading date unconfirmed, stale check skipped"]


def test_run_institutional_trend_step_still_errors_on_missing_file_when_trading_date_unconfirmed(
    tmp_path, monkeypatch
):
    # [INFRA-106] 판정 보류는 날짜 비교만 건너뛴다. 출력 파일이 없으면 여전히 error 라 VCP 게이트가 막힌다
    statuses: list[tuple[str, str]] = []

    class _InitData:
        @staticmethod
        def create_institutional_trend(*_a, **_k):
            return True

        @staticmethod
        def get_last_trading_date(reference_date=None, strict=False):
            raise RuntimeError("unconfirmed")

    from services import common_update_pipeline_steps as step_module

    monkeypatch.setattr(step_module, "_resolve_data_file_path", lambda filename: str(tmp_path / filename))

    assert (
        run_institutional_trend_step(
            init_data=_InitData(),
            target_date="2026-03-04",
            force=False,
            update_item_status=lambda name, status: statuses.append((name, status)),
            shared_state=types.SimpleNamespace(STOP_REQUESTED=False),
            logger=_logger(),
        )
        is False
    )
    assert statuses == [("Institutional Trend", "running"), ("Institutional Trend", "error")]


def _run_daily_prices_with_dates(tmp_path, monkeypatch, dates):
    statuses: list[tuple[str, str]] = []
    daily_prices_path = tmp_path / "daily_prices.csv"
    pd.DataFrame({"date": dates, "ticker": ["005930"] * len(dates)}).to_csv(
        daily_prices_path, index=False, encoding="utf-8-sig"
    )

    class _InitData:
        @staticmethod
        def create_daily_prices(*_a, **_k):
            return True

        @staticmethod
        def get_last_trading_date(reference_date=None, **_kwargs):
            return "20260304", datetime.datetime(2026, 3, 4)

    from services import common_update_pipeline_steps as step_module

    monkeypatch.setattr(step_module, "_resolve_data_file_path", lambda _filename: str(daily_prices_path))
    run_daily_prices_step(
        init_data=_InitData(),
        target_date="2026-03-04",
        force=False,
        update_item_status=lambda name, status: statuses.append((name, status)),
        shared_state=types.SimpleNamespace(STOP_REQUESTED=False),
        logger=_logger(),
    )
    return statuses


def test_run_daily_prices_step_errors_when_all_dates_missing(tmp_path, monkeypatch):
    # [INFRA-113] 결측이 "nan" 문자열로 최댓값이 되어 최신으로 통과하던 경로
    assert _run_daily_prices_with_dates(tmp_path, monkeypatch, [None, None])[-1] == ("Daily Prices", "error")


def test_run_daily_prices_step_does_not_substitute_a_later_date(tmp_path, monkeypatch):
    statuses = _run_daily_prices_with_dates(tmp_path, monkeypatch, ["2026-03-05"])
    assert statuses[-1] == ("Daily Prices", "error")


def test_run_daily_prices_step_ignores_invalid_dates_in_stale_check(tmp_path, monkeypatch):
    # [INFRA-113] 결측·형식 오류는 비교에서 빠지고 유효 날짜 03-03 < 03-04 로 stale 이다
    statuses = _run_daily_prices_with_dates(tmp_path, monkeypatch, ["2026-03-03", None, "abc"])
    assert statuses[-1] == ("Daily Prices", "error")
    assert _run_daily_prices_with_dates(tmp_path, monkeypatch, ["2026-03-04", None])[-1] == ("Daily Prices", "done")


def test_run_vcp_signals_step_returns_dataframe_and_marks_done(monkeypatch):
    statuses: list[tuple[str, str]] = []
    expected = pd.DataFrame([{"ticker": "005930"}])

    class _InitData:
        @staticmethod
        def create_signals_log(_target_date, *, input_quality):
            assert input_quality == {"trade_date": "2026-02-21"}
            return expected

    class _DummyTracker:
        def update_open_signals(self):
            return None

    fake_signal_tracker = types.ModuleType("engine.signal_tracker")
    fake_signal_tracker.SignalTracker = _DummyTracker
    monkeypatch.setitem(sys.modules, "engine.signal_tracker", fake_signal_tracker)

    result = run_vcp_signals_step(
        init_data=_InitData(),
        target_date="2026-02-21",
        input_quality={"trade_date": "2026-02-21"},
        update_item_status=lambda name, status: statuses.append((name, status)),
        shared_state=types.SimpleNamespace(STOP_REQUESTED=False),
        logger=_logger(),
    )

    assert result is expected
    assert statuses == [("VCP Signals", "running"), ("VCP Signals", "done")]


@pytest.mark.parametrize(
    ("result", "expected_status"),
    [(types.SimpleNamespace(signals=[]), "done"), (None, "error")],
)
def test_run_ai_jongga_v2_step_distinguishes_empty_selection_from_missing_result(
    monkeypatch, result, expected_status
):
    statuses: list[tuple[str, str]] = []

    async def _run_screener(*_a, **_k):
        return result

    fake_generator = types.ModuleType("engine.generator")
    fake_generator.run_screener = _run_screener
    monkeypatch.setitem(sys.modules, "engine.generator", fake_generator)

    run_ai_jongga_v2_step(
        target_date=None,
        update_item_status=lambda name, status: statuses.append((name, status)),
        shared_state=types.SimpleNamespace(STOP_REQUESTED=False),
        logger=_logger(),
    )

    assert statuses == [("AI Jongga V2", "running"), ("AI Jongga V2", expected_status)]


def _price_failure_case(tmp_path, monkeypatch, *, failure, valid_closes, target="2026-12-01",
                        trading_day="2026-12-01", stopped=False, recorded_date=None, collected=False):
    """[INFRA-127] 10종목, 기준 9. 갱신이 실패한 뒤 기존 가격으로 판정한 사유·커버리지·진단을 돌려준다."""
    import sqlite3

    from services import common_update_pipeline_steps as step_module
    from services.update_diagnostics import (
        diagnostic_run, note_price_refresh, price_failure_coverage, price_failure_reason, start_price_refresh,
    )

    tickers = [f"{i:06d}" for i in range(1, 11)]
    pd.DataFrame({"ticker": tickers}).to_csv(tmp_path / "korean_stocks_list.csv", index=False)
    prices = tmp_path / "daily_prices.csv"
    pd.DataFrame([{"date": recorded_date or target, "ticker": t, "close": 100 if i < valid_closes else 0}
                  for i, t in enumerate(tickers)]).to_csv(prices, index=False)
    before = prices.read_bytes()
    monkeypatch.setattr(step_module, "_resolve_data_file_path", lambda name: str(tmp_path / name))

    class _InitData:
        @staticmethod
        def get_last_trading_date(reference_date=None, **_k):
            day = datetime.datetime.strptime(trading_day, "%Y-%m-%d")
            return day.strftime("%Y%m%d"), day

        @staticmethod
        def create_daily_prices(*_a, **_k):
            shared.STOP_REQUESTED = stopped  # 수집 도중 들어온 중단 요청
            start_price_refresh(force=1)
            note_price_refresh(pykrx_fallback="pykrx_no_rows", yfinance_target_valid=3, failure=failure)
            return collected

    statuses = []
    shared = types.SimpleNamespace(STOP_REQUESTED=False)
    with diagnostic_run("run-127"):
        ok = run_daily_prices_step(
            init_data=_InitData(), target_date=target, force=True,
            update_item_status=lambda name, status: statuses.append(status),
            shared_state=shared, logger=_logger(),
        )
        reason, coverage = price_failure_reason(), price_failure_coverage()
    with sqlite3.connect(tmp_path / "update_diagnostics.db") as db:
        events = [(run_id, kind, json.loads(details)) for run_id, kind, details in
                  db.execute("SELECT run_id, kind, details FROM update_events")]
    assert ok is False and statuses == ["running", "error"]
    assert prices.read_bytes() == before
    return reason, coverage, events


def test_provider_failure_with_valid_existing_target_day_is_marked_usable(tmp_path, monkeypatch):
    reason, coverage, events = _price_failure_case(tmp_path, monkeypatch, failure="provider_shortfall", valid_closes=9)
    assert reason == "prices_refresh_failed_existing_usable"
    assert coverage == {"priced": 9, "required": 9, "expected": 10}
    # 같은 run_id 에 실제 기준일, 강제 여부, 폴백 사유, 공급자 기준일 수, 기존 CSV 유효 종목 수가 함께 남는다
    assert events == [("run-127", "daily_prices", {
        "force": 1, "pykrx_fallback": "pykrx_no_rows", "yfinance_target_valid": 3,
        "failure": "provider_shortfall", "reason": "prices_refresh_failed_existing_usable",
        "expected_trade_date": "2026-12-01", "selection_trade_date": "2026-12-01",
        "existing_priced": 9, "existing_required": 9, "existing_expected": 10,
    })]


@pytest.mark.parametrize("case, expected", [
    ({"failure": "provider_shortfall", "valid_closes": 8}, "prices_refresh_failed"),
    ({"failure": "provider_shortfall", "valid_closes": 10, "recorded_date": "2026-11-30"}, "prices_refresh_failed"),
    ({"failure": "provider_shortfall", "valid_closes": 10, "trading_day": "2026-11-30"}, "prices_refresh_failed"),
    ({"failure": "save_failed", "valid_closes": 10}, "prices_save_failed"),
    ({"failure": "stopped", "valid_closes": 10}, "prices_stopped"),
    ({"failure": "provider_shortfall", "valid_closes": 10, "stopped": True}, "prices_stopped"),
    ({"failure": "universe_missing", "valid_closes": 10}, "prices_refresh_failed"),
])
def test_other_price_failures_do_not_use_existing_prices(tmp_path, monkeypatch, case, expected):
    reason, _coverage, events = _price_failure_case(tmp_path, monkeypatch, **case)
    assert reason == expected
    assert events[0][2]["reason"] == expected


class _FixedKstClock(datetime.datetime):
    @classmethod
    def now(cls, tz=None):
        return datetime.datetime(2026, 12, 2, 3, 23, tzinfo=tz)


@pytest.mark.parametrize("target, expected", [
    # 실시간 모드 03:23: 거래소 기준일과 선정 기준일이 모두 직전 거래일 12-01 이다
    (None, "prices_refresh_failed_existing_usable"),
    # 오늘을 직접 지정하고 16시 전: 선정 기준일(12-02)이 거래소 기준일(12-01)과 달라 기존 가격으로 넘기지 않는다
    ("2026-12-02", "prices_refresh_failed"),
])
def test_realtime_and_explicit_today_trade_dates_at_0323(tmp_path, monkeypatch, target, expected):
    from services import selection_input_quality

    monkeypatch.setattr(selection_input_quality, "datetime", _FixedKstClock)
    reason, _coverage, events = _price_failure_case(
        tmp_path, monkeypatch, failure="provider_shortfall", valid_closes=10, target=target,
        recorded_date="2026-12-01",
    )
    assert reason == expected
    assert events[0][2]["selection_trade_date"] == ("2026-12-01" if target is None else "2026-12-02")


def test_reported_success_without_target_day_prices_is_judged_and_recorded(tmp_path, monkeypatch):
    """[INFRA-127] 수집이 성공을 알렸는데 기준일 가격이 없으면 같은 판정을 거쳐 사유와 진단을 남긴다."""
    reason, coverage, events = _price_failure_case(
        tmp_path, monkeypatch, failure=None, valid_closes=10, recorded_date="2026-11-30", collected=True,
    )
    assert reason == "prices_refresh_failed"
    assert coverage == {"priced": 0, "required": 9, "expected": 10}
    assert events[0][2]["failure"] == "target_date_missing"

