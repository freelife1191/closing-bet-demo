#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Common Update Pipeline Step Services
"""

from __future__ import annotations

import asyncio
import os
from datetime import datetime
from typing import Any, Callable, TypeVar

import pandas as pd

from services.selection_input_quality import price_coverage, selection_trade_date
from services.update_diagnostics import (
    diagnostic_run_id, note_price_refresh, price_refresh_details, record_update_events, set_price_failure,
)

T = TypeVar("T")
PRICES_EXISTING_USABLE = "prices_refresh_failed_existing_usable"
# 기존 파일을 건드리지 않은 공급자 측 실패만 기존 기준일 가격 판정으로 넘긴다
_PROVIDER_FAILURES = frozenset({"provider_shortfall", "provider_timeout", "provider_empty", "provider_error"})
_BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def is_stop_requested(shared_state: Any) -> bool:
    return bool(getattr(shared_state, "STOP_REQUESTED", False))


def raise_if_stopped(shared_state: Any) -> None:
    if is_stop_requested(shared_state):
        raise RuntimeError("Stopped by user")


def _resolve_data_file_path(filename: str) -> str:
    return os.path.join(_BASE_DIR, "data", filename)


def _resolve_reference_datetime(target_date: str | None) -> datetime:
    if not target_date:
        return datetime.now()

    try:
        return datetime.strptime(str(target_date), "%Y-%m-%d")
    except (TypeError, ValueError):
        return datetime.now()


def _resolve_expected_trading_date_str(init_data: Any, target_date: str | None) -> str | None:
    get_last_trading_date = getattr(init_data, "get_last_trading_date", None)
    if not callable(get_last_trading_date):
        return None

    try:
        last_trading_date_str, _ = get_last_trading_date(
            reference_date=_resolve_reference_datetime(target_date),
            strict=True,  # [INFRA-106] 미확인 날짜(휴장일일 수 있음)로 stale 판정하지 않는다
        )
    except Exception:
        return None

    normalized = str(last_trading_date_str).strip().replace("-", "")
    if len(normalized) == 8 and normalized.isdigit():
        return f"{normalized[0:4]}-{normalized[4:6]}-{normalized[6:8]}"
    return None


def _validate_latest_date_not_stale(
    *,
    file_path: str,
    expected_date_str: str | None,
    step_name: str,
    logger: Any,
) -> bool:
    if not os.path.exists(file_path):
        logger.error(f"{step_name} Failed: output file missing ({file_path})")
        return False

    try:
        latest_df = pd.read_csv(file_path, usecols=["date"], dtype={"date": str})
    except Exception as error:
        logger.error(f"{step_name} Failed: failed to read {file_path}: {error}")
        return False

    if latest_df.empty or "date" not in latest_df.columns:
        logger.error(f"{step_name} Failed: date column missing or empty in {file_path}")
        return False

    if not expected_date_str:
        # [INFRA-106] 개장일 미확인이면 날짜 비교만 보류한다. 파일·날짜 열 검사는 위에서 끝났다
        logger.warning(f"{step_name}: trading date unconfirmed, stale check skipped")
        return True

    # [INFRA-113] 결측·형식 오류는 비교에서 뺀다. 문자열 비교면 "nan" 이 최댓값이 되어 통과했다
    valid_dates = pd.to_datetime(
        latest_df["date"].str.slice(0, 10), format="%Y-%m-%d", errors="coerce"
    ).dropna()
    if valid_dates.empty:
        logger.error(f"{step_name} Failed: no valid date in {file_path}")
        return False

    if not valid_dates.eq(pd.Timestamp(expected_date_str)).any():
        logger.error(
            "%s Failed: stale or missing data for %s (latest=%s)",
            step_name, expected_date_str, valid_dates.max().strftime("%Y-%m-%d"),
        )
        return False

    return True


def _run_update_step(
    *,
    step_name: str,
    execute_fn: Callable[[], T],
    update_item_status: Callable[[str, str], None],
    shared_state: Any,
    logger: Any,
) -> T | None:
    """업데이트 step 실행/상태 전환/예외 처리를 공통화한다."""
    raise_if_stopped(shared_state)
    update_item_status(step_name, "running")
    try:
        result = execute_fn()
        if result is False:
            logger.error(f"{step_name} Failed: step returned False")
            update_item_status(step_name, "error")
            return None
        update_item_status(step_name, "done")
        return result
    except Exception as error:
        logger.error(f"{step_name} Failed: {error}", exc_info=True)
        update_item_status(step_name, "error")
        if is_stop_requested(shared_state):
            raise
        return None


def _judge_price_refresh_failure(
    *, data_dir: str, expected_date_str: str | None, target_date: str | None, shared_state: Any, logger: Any,
) -> None:
    """[INFRA-127] 갱신 실패 뒤 현재 요청의 기준일 기존 가격이 선정 기준을 채우는지 판정해 사유로 남긴다.

    갱신 자체는 실패로 둔다. 공급자 측 실패이고 같은 기준일 기존 가격이 기준을 넘을 때만 「기존 가격 사용
    가능」이며, 그때도 후속 선정은 수급 단계와 선정 품질 검사를 통과해야 진행된다. 중단·저장 실패·기준일 미확인·
    다른 거래일·유효 종가 부족은 이 경로로 넘어가지 않는다.
    """
    details = price_refresh_details()
    failure = details.get("failure")
    try:
        selection_date = selection_trade_date(target_date)
    except ValueError:
        selection_date = None
    trade_date = expected_date_str if expected_date_str and expected_date_str == selection_date else None
    coverage = price_coverage(data_dir, trade_date) if trade_date else {}
    if is_stop_requested(shared_state) or failure == "stopped":
        reason = "prices_stopped"
    elif failure == "save_failed":
        reason = "prices_save_failed"
    elif (failure in _PROVIDER_FAILURES and coverage
          and coverage["expected"] > 0 and coverage["priced"] >= coverage["required"]):
        reason = PRICES_EXISTING_USABLE
    else:
        reason = "prices_refresh_failed"
    set_price_failure(reason, coverage)
    record_update_events(data_dir, diagnostic_run_id(), trade_date or expected_date_str or "", [
        ("daily_prices", "refresh", {
            **details, "reason": reason, "expected_trade_date": expected_date_str or "",
            "selection_trade_date": selection_date or "",
            **{f"existing_{key}": value for key, value in coverage.items()},
        }),
    ])
    logger.warning(
        "Daily Prices refresh failed: reason=%s, provider_failure=%s, existing=%s/%s (required %s)",
        reason, failure, coverage.get("priced"), coverage.get("expected"), coverage.get("required"),
    )


def run_daily_prices_step(
    *,
    init_data: Any,
    target_date: str | None,
    force: bool,
    update_item_status: Callable[[str, str], None],
    shared_state: Any,
    logger: Any,
) -> bool:
    expected_date_str = _resolve_expected_trading_date_str(init_data, target_date)
    daily_prices_path = _resolve_data_file_path("daily_prices.csv")

    def _execute() -> bool:
        set_price_failure(None)
        result = init_data.create_daily_prices(target_date, force=force)
        if result is not False and _validate_latest_date_not_stale(
            file_path=daily_prices_path,
            expected_date_str=expected_date_str,
            step_name="Daily Prices",
            logger=logger,
        ):
            return True
        if result is not False:
            # 수집은 성공을 알렸지만 기준일 가격이 파일에 없다(지수상 거래일에 전 종목 종가 0 등)
            note_price_refresh(failure="target_date_missing")
        _judge_price_refresh_failure(
            data_dir=os.path.dirname(daily_prices_path), expected_date_str=expected_date_str,
            target_date=target_date, shared_state=shared_state, logger=logger,
        )
        return False

    result = _run_update_step(
        step_name="Daily Prices",
        execute_fn=_execute,
        update_item_status=update_item_status,
        shared_state=shared_state,
        logger=logger,
    )
    return bool(result)


def run_institutional_trend_step(
    *,
    init_data: Any,
    target_date: str | None,
    force: bool,
    update_item_status: Callable[[str, str], None],
    shared_state: Any,
    logger: Any,
) -> bool:
    expected_date_str = _resolve_expected_trading_date_str(init_data, target_date)
    trend_file_path = _resolve_data_file_path("all_institutional_trend_data.csv")

    def _execute() -> bool:
        result = init_data.create_institutional_trend(target_date, force=force)
        if result is False:
            return False
        return _validate_latest_date_not_stale(
            file_path=trend_file_path,
            expected_date_str=expected_date_str,
            step_name="Institutional Trend",
            logger=logger,
        )

    result = _run_update_step(
        step_name="Institutional Trend",
        execute_fn=_execute,
        update_item_status=update_item_status,
        shared_state=shared_state,
        logger=logger,
    )
    return bool(result)


def run_market_gate_step(
    *,
    target_date: str | None,
    update_item_status: Callable[[str, str], None],
    shared_state: Any,
    logger: Any,
) -> None:
    def _execute() -> None:
        from engine.market_gate import MarketGate

        market_gate = MarketGate()
        result = market_gate.analyze(target_date)
        market_gate.save_analysis(result, target_date)

    _run_update_step(
        step_name="Market Gate",
        execute_fn=_execute,
        update_item_status=update_item_status,
        shared_state=shared_state,
        logger=logger,
    )


def run_vcp_signals_step(
    *,
    init_data: Any,
    target_date: str | None,
    update_item_status: Callable[[str, str], None],
    shared_state: Any,
    logger: Any,
    eligible_tickers: frozenset[str] | None = None,
    input_quality: dict[str, object] | None = None,
) -> pd.DataFrame | None:
    def _execute() -> pd.DataFrame | bool | None:
        options: dict[str, Any] = {}
        if eligible_tickers is not None:
            options["eligible_tickers"] = eligible_tickers
        if input_quality is not None:
            options["input_quality"] = input_quality
        vcp_df = init_data.create_signals_log(target_date, **options)
        if vcp_df is False:
            return False

        try:
            from engine.signal_tracker import SignalTracker

            tracker = SignalTracker()
            tracker.update_open_signals()
            logger.info("SignalTracker: Open signals updated")
        except Exception as tracker_error:
            logger.warning(f"SignalTracker update failed (non-critical): {tracker_error}")

        return vcp_df

    return _run_update_step(
        step_name="VCP Signals",
        execute_fn=_execute,
        update_item_status=update_item_status,
        shared_state=shared_state,
        logger=logger,
    )


def run_ai_jongga_v2_step(
    *,
    target_date: str | None,
    update_item_status: Callable[[str, str], None],
    shared_state: Any,
    logger: Any,
    input_quality: dict[str, object] | None = None,
    eligible_tickers: frozenset[str] | None = None,
) -> None:
    def _execute() -> bool:
        from engine.generator import run_screener

        options = {"input_quality": input_quality} if input_quality is not None else {}
        if eligible_tickers is not None:
            options["eligible_tickers"] = eligible_tickers
        result = asyncio.run(run_screener(capital=50_000_000, target_date=target_date, **options))
        if result is None:
            logger.error("종가베팅 스크리너 결과가 없습니다: target_date=%s", target_date)
            return False
        return True

    _run_update_step(
        step_name="AI Jongga V2",
        execute_fn=_execute,
        update_item_status=update_item_status,
        shared_state=shared_state,
        logger=logger,
    )


__all__ = [
    "PRICES_EXISTING_USABLE",
    "is_stop_requested",
    "raise_if_stopped",
    "run_ai_jongga_v2_step",
    "run_daily_prices_step",
    "run_institutional_trend_step",
    "run_market_gate_step",
    "run_vcp_signals_step",
]
