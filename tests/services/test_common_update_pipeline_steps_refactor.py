#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Common Update Pipeline Steps 리팩토링 테스트
"""

from __future__ import annotations

import datetime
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
