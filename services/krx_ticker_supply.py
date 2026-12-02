#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""[INFRA-128] KRX 종목별 투자자 거래대금으로 일괄 조회가 주지 않은 수급 결측을 보강한다.

일괄 조회(투자자별 순매수 목록)는 그 투자자가 거래한 종목만 싣는다. 기관이 거래하지 않은 종목은
기관 목록에 없어 결측으로 남는다. 종목별 조회는 같은 KRX 자료를 원 단위로 주므로 반올림·근사 없이
그 결측을 메운다. 2026-12-02 대조에서 종목별 「외국인」과 기관 7개 구분의 합이 일괄 조회 값과 일치했다.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable
from contextvars import ContextVar

import pandas as pd

from engine.constants import SCREENING
from services.kr_market_data_cache_core import load_csv_file
from services.selection_input_quality import (
    selection_supply_window, supply_candidate_order, supply_coverage, supply_coverage_ready,
    valid_price_tickers, valid_unique_supply_rows,
)
from services.update_diagnostics import read_supply_backfill_history, record_update_events

logger = logging.getLogger(__name__)
# 일괄 조회의 「기관합계」와 같은 정의. 기타법인·개인·기타외국인은 넣지 않는다
_INSTITUTION_COLUMNS = ("금융투자", "보험", "투신", "사모", "은행", "기타금융", "연기금")
_FOREIGN_COLUMN = "외국인"
_LAST_OUTCOME: ContextVar[dict[str, int | str] | None] = ContextVar("krx_ticker_supply_outcome", default=None)
Fetch = Callable[[str, str, str], pd.DataFrame]


def last_krx_outcome() -> dict[str, int | str]:
    """가장 최근 collect_krx_ticker_supply 의 종료 사유와 행 수. 호출하지 않았으면 빈 사전이다."""
    return dict(_LAST_OUTCOME.get() or {})


def no_trade_days(prices: pd.DataFrame, tickers: set[str], dates: frozenset[str]) -> set[tuple[str, str]]:
    """KRX 일별 시세가 거래 없음으로 준 (종목, 날짜). 종가만 있고 시가·고가·저가·거래량이 0 인 행이다.

    다른 공급자가 채운 행(시가·고가·저가가 종가와 같고 거래량만 0)은 KRX 가 확인한 무거래가 아니므로 넣지 않는다.
    """
    columns = ["open", "high", "low", "close", "volume"]
    if not {"ticker", "date", *columns}.issubset(prices.columns):
        return set()
    rows = prices.loc[prices["date"].isin(dates), ["ticker", "date", *columns]].copy()
    rows["ticker"] = rows["ticker"].astype("string").str.zfill(6)
    rows = rows.loc[rows["ticker"].isin(tickers)].drop_duplicates(["ticker", "date"], keep=False)
    values = rows[columns].apply(pd.to_numeric, errors="coerce")
    idle = values[["open", "high", "low", "volume"]].eq(0).all(axis=1) & values["close"].gt(0)
    return set(zip(rows.loc[idle, "ticker"], rows.loc[idle, "date"]))


def _parse(frame: object, ticker: str, wanted: set[str]) -> dict[str, dict] | None:
    """응답에서 요청한 날짜의 행만 꺼낸다. 값이 유한한 수가 아닌 날짜는 결측이다.

    빈 프레임은 그 기간에 투자자 거래가 없다는 응답이다(pykrx 는 거래정지 종목에 빈 프레임을 준다).
    프레임이 아니거나 행은 있는데 열이 빠졌으면 읽을 수 없는 응답이므로 None 이다.
    """
    columns = [_FOREIGN_COLUMN, *_INSTITUTION_COLUMNS]
    if not isinstance(frame, pd.DataFrame):
        return None
    if frame.empty:
        return {}
    if not set(columns).issubset(frame.columns):
        return None
    rows: dict[str, dict] = {}
    duplicated = set(frame.index[frame.index.duplicated(keep=False)])
    for index, record in zip(frame.index, frame[columns].itertuples(index=False, name=None)):
        try:
            day = pd.Timestamp(index).strftime("%Y-%m-%d")
            amounts = [float(value) for value in record]
        except (TypeError, ValueError, OverflowError):
            continue
        if day not in wanted or index in duplicated or not all(math.isfinite(amount) for amount in amounts):
            continue
        rows[day] = {"date": day, "ticker": ticker, "foreign_buy": int(amounts[0]),
                     "inst_buy": int(sum(amounts[1:])), "source": "krx_ticker"}
    return rows


def collect_krx_ticker_supply(
    directory: str, run_id: str, trade_date: str, tickers: set[str], existing: pd.DataFrame,
    stopped: Callable[[], bool], fetch: Fetch,
) -> list[dict]:
    """기준을 채울 때까지 결측 종목을 종목당 한 번 조회해 저장할 행을 돌려준다.

    응답에 그 날짜 행이 없고 KRX 시세도 무거래이면 0 으로 확정한다(krx_no_trade). 응답이 통째로 비었는데
    거래가 있던 날이 결측이면 공급자 오류로 보고 0 을 만들지 않는다.
    ponytail: 정규장 무거래 뒤 시간외에서만 거래된 종목의 0 은 다음 실행의 일괄 조회가 그 종목을 줄 때만 바뀐다.
    """
    dates = selection_supply_window(trade_date)
    events: list = []
    rows: list[dict] = []
    attempted = 0
    _LAST_OUTCOME.set(None)

    def finish(reason: str) -> list[dict]:
        zero_rows = sum(row["source"] == "krx_no_trade" for row in rows)
        _LAST_OUTCOME.set({"krx_reason": reason, "krx_valid_rows": len(rows)})
        record_update_events(directory, run_id, trade_date, [*events, ("krx_backfill", "supply", {
            "reason": reason, "attempted": attempted, "valid_rows": len(rows), "zero_rows": zero_rows,
        })])
        if attempted:
            logger.info("KRX 종목별 수급 보강 종료: %s 요청 %d종목, 저장 %d행(무거래 0 확정 %d행), 사유 %s",
                        trade_date, attempted, len(rows), zero_rows, reason)
        return rows

    if not dates:
        return finish("not_trading_day")
    prices = load_csv_file(directory, "daily_prices.csv", deep_copy=False)
    priced = valid_price_tickers(prices, tickers, trade_date)
    counts = supply_coverage(existing, tickers, trade_date, priced)
    if supply_coverage_ready(counts):
        return finish("coverage_met")
    required, target_count, complete_count = counts["required"], counts["target_valid"], counts["window_complete"]
    valid = valid_unique_supply_rows(existing, tickers, dates)
    coverage = {ticker: set(group["date"]) for ticker, group in valid.groupby("ticker")} if not valid.empty else {}
    attempts, _ = read_supply_backfill_history(directory, trade_date, provider="krx")
    candidates = supply_candidate_order(
        tickers, coverage, dates, trade_date, priced, attempts,
        target_short=target_count < required,
        window_short=complete_count < required and counts["priced"] >= required,
    )
    idle = no_trade_days(prices, set(candidates), dates)
    start, end = min(dates).replace("-", ""), trade_date.replace("-", "")
    consecutive_errors = 0
    reason = "candidate_exhausted"
    for ticker in candidates:
        if stopped():
            reason = "user_stop"
            break
        target_short, window_short = target_count < required, complete_count < required
        if not target_short and not window_short:
            reason = "coverage_met"
            break
        days = coverage.setdefault(ticker, set())
        if not ((target_short and trade_date not in days) or (window_short and ticker in priced)):
            continue
        if attempted >= SCREENING.SUPPLY_FALLBACK_MAX_TICKERS:
            reason = "request_limit"
            break
        if attempted:
            time.sleep(SCREENING.SUPPLY_FALLBACK_MIN_INTERVAL_SECONDS)
        attempted += 1
        missing = set(dates - days)
        details: dict[str, int | str] = {}
        try:
            found = _parse(fetch(ticker, start, end), ticker, missing)
        except Exception as error:
            # 종목 하나의 실패로 실행을 끝내지 않는다. 응답을 받지 못했으므로 아래에서 0 도 만들지 않는다
            found = None
            details["error_type"] = type(error).__name__
        traded_missing = {day for day in missing if (ticker, day) not in idle}
        if found is None or (not found and traded_missing):
            # 응답이 없거나 읽을 수 없거나, 거래가 있던 날인데 행이 하나도 없다. 「그 날짜 행이 없음」을
            # 확인한 것이 아니므로 무거래 날도 0 으로 확정하지 않는다
            found, new_rows = {}, []
            outcome = "provider_error"
        else:
            new_rows = [found[day] if day in found else
                        {"date": day, "ticker": ticker, "foreign_buy": 0, "inst_buy": 0, "source": "krx_no_trade"}
                        for day in sorted(missing) if day in found or day not in traded_missing]
            outcome = "ok" if new_rows else "no_rows"
        if new_rows:
            rows.extend(new_rows)
            added = {row["date"] for row in new_rows}
            target_count += int(trade_date in added)
            days.update(added)
            complete_count += int(ticker in priced and days == dates)
        events.append(("krx_attempt", ticker, {"outcome": outcome, "returned_rows": len(found),
                                               "stored_rows": len(new_rows), **details}))
        consecutive_errors = consecutive_errors + 1 if outcome == "provider_error" else 0
        if consecutive_errors >= SCREENING.SUPPLY_FALLBACK_PROVIDER_ERROR_LIMIT:
            reason = "provider_errors"
            break
    else:
        if target_count >= required and complete_count >= required:
            reason = "coverage_met"
    return finish(reason)
