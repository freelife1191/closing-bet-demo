#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from os import PathLike, fspath
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from engine.constants import SCREENING, SUPPLY
from engine.constants_market_system import TickerSymbols
from engine.market_schedule import MarketSchedule
from services.kr_market_data_cache_service import load_csv_file

logger = logging.getLogger(__name__)
KST = ZoneInfo("Asia/Seoul")


@dataclass(frozen=True)
class SelectionInputQuality:
    trade_date: str
    expected_count: int
    price_count: int
    supply_count: int
    supply_sources: tuple[str, ...] = ()
    eligible_tickers: frozenset[str] = frozenset()

    @property
    def ready(self) -> bool:
        return self.expected_count > 0 and min(self.price_count, self.supply_count) >= (
            self.expected_count * SCREENING.SELECTION_INPUT_MIN_COVERAGE
        )

    def report_metadata(self) -> dict[str, object]:
        return {
            "trade_date": self.trade_date,
            "expected_count": self.expected_count,
            "price_count": self.price_count,
            "supply_count": self.supply_count,
            "supply_sources": list(self.supply_sources),
            "approximate": (
                True if any(source not in _EXACT_SUPPLY_SOURCES for source in self.supply_sources)
                else None if "unknown" in self.supply_sources
                else False
            ),
        }


class SelectionInputShortfall(ValueError):
    def __init__(self, message: str, quality: SelectionInputQuality) -> None:
        super().__init__(message)
        self.quality = quality


# 원 단위 확정값인 출처. 잠정(_live)·반올림(kis_rounded)·근사(toss) 행은 들어가지 않는다
_EXACT_SUPPLY_SOURCES = frozenset({"pykrx", "kis_exact", "unknown"})
# [INFRA-131] 잠정 행의 source 접미사. 당일 정규장 기준의 KRX 값이며 저녁의 확정 반영 전이다.
# 값은 쓰되 다음 실행이 그 날짜를 다시 받아 확정값으로 바꾼다
LIVE_SUFFIX = "_live"


def live_supply_rows(frame: pd.DataFrame) -> pd.Series:
    """잠정 행 표시. source 열이 없으면 모두 False 다."""
    if "source" not in frame.columns:
        return pd.Series(False, index=frame.index)
    return frame["source"].astype("string").str.endswith(LIVE_SUFFIX).fillna(False).astype(bool)


def _session_offset() -> pd.offsets.CustomBusinessDay:
    return pd.offsets.CustomBusinessDay(holidays=MarketSchedule.known_holidays())


def selection_trade_date(target_date: str | None, *, now: datetime | None = None) -> str:
    if target_date:
        return date.fromisoformat(target_date).isoformat()
    local_now = (now or datetime.now(KST)).astimezone(KST)
    day = local_now.date() - timedelta(days=local_now.hour < 16)
    return _session_offset().rollback(pd.Timestamp(day)).date().isoformat()


def selection_supply_window(trade_date: str, *, roll_back_closed: bool = False) -> frozenset[str]:
    day = pd.Timestamp(trade_date)
    offset = _session_offset()
    if not offset.is_on_offset(day):
        if not roll_back_closed:
            return frozenset()
        day = offset.rollback(day)
    return frozenset(pd.date_range(end=day, periods=SUPPLY.LOOKBACK_DAYS, freq=offset).strftime("%Y-%m-%d"))


def _normalize_tickers(values: pd.Series) -> pd.Series:
    # 빈 칸이 섞여 float 로 읽힌 코드(5930.0)도 같은 종목으로 본다
    # 공백뿐인 코드는 결측이다(zfill 이 000000 으로 만들지 않게 한다)
    tickers = values.astype("string").str.strip().replace("", pd.NA)
    return tickers.str.replace(r"\.0$", "", regex=True).str.zfill(6)


def selection_universe(values) -> set[str]:
    """수집 단계와 선정 단계가 함께 쓰는 대상 종목. 시장 기준 ETF(KODEX 200)는 수급 판정 대상이 아니다."""
    tickers = _normalize_tickers(pd.Series(list(values), dtype="string"))
    return set(tickers[tickers.str.fullmatch(r"[0-9A-Z]{6}", na=False)]) - {TickerSymbols.KODEX_200}


def valid_supply_amounts(frame: pd.DataFrame) -> pd.Series:
    if not {"foreign_buy", "inst_buy"}.issubset(frame.columns):
        return pd.Series(False, index=frame.index)
    return np.isfinite(pd.to_numeric(frame["foreign_buy"], errors="coerce")) & np.isfinite(
        pd.to_numeric(frame["inst_buy"], errors="coerce")
    )


def valid_unique_supply_rows(frame: pd.DataFrame, tickers: set[str], dates: frozenset[str]) -> pd.DataFrame:
    if not dates or not {"date", "ticker", "foreign_buy", "inst_buy"}.issubset(frame.columns):
        return pd.DataFrame()
    rows = frame.loc[frame["date"].isin(dates)].copy()
    rows["ticker"] = _normalize_tickers(rows["ticker"])
    rows = rows.loc[rows["ticker"].isin(tickers)].drop_duplicates(["ticker", "date"], keep=False)
    return rows.loc[valid_supply_amounts(rows)]


def complete_supply_rows(frame: pd.DataFrame, tickers: set[str], dates: frozenset[str]) -> pd.DataFrame:
    rows = valid_unique_supply_rows(frame, tickers, dates)
    if rows.empty:
        return rows
    complete = rows.groupby("ticker")["date"].transform("size").eq(len(dates))
    return rows.loc[complete]


def supply_coverage(supply: pd.DataFrame, tickers: set[str], trade_date: str, priced: set[str]) -> dict[str, int]:
    """수집 단계의 성공 판정. 당일 수급과 유효 종가 종목의 5거래일 완전 수급을 따로 센다(선정 단계와 같은 기준)."""
    target = valid_unique_supply_rows(supply, tickers, frozenset({trade_date}))
    complete = complete_supply_rows(supply, priced & tickers, selection_supply_window(trade_date))
    return {
        "target_valid": len(target),
        "window_complete": int(complete["ticker"].nunique()) if not complete.empty else 0,
        "required": math.ceil(len(tickers) * SCREENING.SELECTION_INPUT_MIN_COVERAGE),
        "expected": len(tickers),
        "priced": len(priced & tickers),
    }


def supply_coverage_ready(coverage: dict[str, int]) -> bool:
    return coverage["expected"] > 0 and min(coverage["target_valid"], coverage["window_complete"]) >= coverage["required"]


def supply_shortfall_text(coverage: dict[str, int]) -> str:
    """실제로 막힌 조건. 예: 「당일 기준 충족, 5거래일 38종목 부족」."""
    return ", ".join(
        f"{label} 기준 충족" if coverage[key] >= coverage["required"]
        else f"{label} {coverage['required'] - coverage[key]:,}종목 부족"
        for label, key in (("당일", "target_valid"), ("5거래일", "window_complete"))
    )


def supply_candidate_order(
    tickers, days_by_ticker: dict[str, set[str]], dates: frozenset[str], trade_date: str,
    priced: set[str], attempts: dict[str, int], *, target_short: bool, window_short: bool,
) -> list[str]:
    """보강 요청 순서. 줄일 수 있는 부족분이 많은 종목 → 아직 시도하지 않은 종목 → 빠진 거래일이 적은 종목
    → 오래전에 시도한 종목.

    당일 기준만 통과했다면 유효 종가 종목만 남고, 과거 하루만 빠진 종목이 먼저 온다.
    어느 부족분도 줄이지 못하는 종목(당일 충족 뒤 유효 종가 없는 종목 등)은 요청하지 않는다.
    """
    def gains(ticker: str) -> int:
        return (int(target_short and trade_date not in days_by_ticker.get(ticker, ()))
                + int(window_short and ticker in priced))

    useful = [t for t in tickers if days_by_ticker.get(t, set()) != dates and gains(t)]
    # 이미 시도했는데 아직 남은 종목(공급자가 확정 가능한 값을 주지 않은 종목)은 시도하지 않은 종목 뒤로 보낸다.
    # 그러지 않으면 복구할 수 없는 하루 결측 종목이 매 실행의 요청 한도를 차지한다
    return sorted(useful, key=lambda t: (
        -gains(t), attempts.get(t, 0) > 0, len(dates - days_by_ticker.get(t, set())), attempts.get(t, 0), t,
    ))


def valid_price_tickers(prices: pd.DataFrame, expected: set[str], trade_date: str) -> set[str]:
    priced: set[str] = set()
    if {"ticker", "date", "close"}.issubset(prices.columns):
        rows = prices.loc[prices["date"].eq(trade_date), ["ticker", "close"]].copy()
        rows["ticker"] = _normalize_tickers(rows["ticker"])
        rows = rows.drop_duplicates("ticker", keep=False)
        closes = pd.to_numeric(rows["close"], errors="coerce")
        priced = expected.intersection(rows.loc[closes.gt(0) & np.isfinite(closes), "ticker"])
    return priced


def price_coverage(data_dir: str | PathLike[str], trade_date: str) -> dict[str, int]:
    """[INFRA-127] 저장된 가격 파일의 그 기준일 유효 종가 종목 수. 선정 단계와 같은 대상·검증·기준을 쓴다."""
    directory = fspath(data_dir)
    expected = selection_universe(load_csv_file(directory, "korean_stocks_list.csv", deep_copy=False).get("ticker", ()))
    priced = valid_price_tickers(load_csv_file(directory, "daily_prices.csv", deep_copy=False), expected, trade_date)
    return {
        "priced": len(priced),
        "required": math.ceil(len(expected) * SCREENING.SELECTION_INPUT_MIN_COVERAGE),
        "expected": len(expected),
    }


def inspect_selection_inputs(data_dir: str | PathLike[str], trade_date: str) -> SelectionInputQuality:
    directory = fspath(data_dir)
    stocks = load_csv_file(directory, "korean_stocks_list.csv", deep_copy=False)
    expected = selection_universe(stocks.get("ticker", ()))
    prices = load_csv_file(directory, "daily_prices.csv", deep_copy=False)
    priced = valid_price_tickers(prices, expected, trade_date)
    supply = load_csv_file(directory, "all_institutional_trend_data.csv", deep_copy=False)
    complete = complete_supply_rows(supply, priced, selection_supply_window(trade_date))
    sources = complete["source"].fillna("unknown").replace("", "unknown").unique() if "source" in complete else ["unknown"]
    eligible = frozenset(complete["ticker"]) if not complete.empty else frozenset()
    return SelectionInputQuality(
        trade_date, len(expected), len(priced), len(eligible),
        tuple(sorted(sources)) if eligible else (), eligible,
    )


def require_selection_inputs(data_dir: str | PathLike[str], target_date: str | None) -> SelectionInputQuality:
    result = inspect_selection_inputs(data_dir, selection_trade_date(target_date))
    if not result.ready:
        message = (
            f"{result.trade_date} 선정 자료 부족 "
            f"(종가 {result.price_count}/{result.expected_count}, "
            f"5거래일 수급 {result.supply_count}/{result.expected_count})"
        )
        logger.warning(message)
        raise SelectionInputShortfall(message, result)
    return result
