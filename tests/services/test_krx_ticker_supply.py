#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""[INFRA-128] KRX 종목별 수급 보강. 네트워크 대신 주입한 fetch 로 응답을 흉내 낸다."""

import json
import sqlite3

import pandas as pd
import pytest

from services import krx_ticker_supply
from services.krx_ticker_supply import collect_krx_ticker_supply, last_krx_outcome, no_trade_days

WINDOW = ["2026-11-25", "2026-11-26", "2026-11-27", "2026-11-30", "2026-12-01"]
DETAIL_COLUMNS = ["금융투자", "보험", "투신", "사모", "은행", "기타금융", "연기금", "기타법인", "개인", "외국인", "기타외국인", "전체"]


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    monkeypatch.setattr(krx_ticker_supply.time, "sleep", lambda _seconds: None)


def _prices(tmp_path, rows):
    """(ticker, date, traded) 목록으로 daily_prices.csv 를 만든다. traded=False 는 KRX 무거래 행이다."""
    pd.DataFrame([
        {"date": day, "ticker": ticker, "open": 100 if traded else 0, "high": 110 if traded else 0,
         "low": 90 if traded else 0, "close": 100, "volume": 10 if traded else 0}
        for ticker, day, traded in rows
    ]).to_csv(tmp_path / "daily_prices.csv", index=False)


def _supply(rows):
    return pd.DataFrame([{"date": day, "ticker": ticker, "foreign_buy": 1, "inst_buy": 2, "source": "pykrx"}
                         for ticker, day in rows], columns=["date", "ticker", "foreign_buy", "inst_buy", "source"])


def _detail(days, **amounts):
    frame = pd.DataFrame(0, index=pd.to_datetime(days), columns=DETAIL_COLUMNS)
    for column, value in amounts.items():
        frame[column] = value
    return frame


def _events(tmp_path, kind):
    with sqlite3.connect(tmp_path / "update_diagnostics.db") as db:
        return [(subject, json.loads(details)) for subject, details in db.execute(
            "SELECT subject, details FROM update_events WHERE kind = ? ORDER BY id", (kind,))]


def test_fills_only_missing_day_with_exact_foreign_and_institution_sum(tmp_path):
    """일괄 조회에 없던 날을 종목별 응답의 「외국인」과 기관 7개 구분의 합으로 채운다. 기타외국인·기타법인은 넣지 않는다."""
    _prices(tmp_path, [(ticker, day, True) for ticker in ("000001", "000002") for day in WINDOW])
    existing = _supply([("000001", day) for day in WINDOW] + [("000002", day) for day in WINDOW[:-1]])
    calls = []

    def fetch(ticker, start, end):
        calls.append((ticker, start, end))
        return _detail(WINDOW, 금융투자=5, 연기금=-2, 기타법인=900, 외국인=-7, 기타외국인=400)

    rows = collect_krx_ticker_supply(str(tmp_path), "run", "2026-12-01", {"000001", "000002"}, existing, lambda: False, fetch)

    assert calls == [("000002", "20261125", "20261201")]
    assert rows == [{"date": "2026-12-01", "ticker": "000002", "foreign_buy": -7, "inst_buy": 3, "source": "krx_ticker"}]
    assert last_krx_outcome() == {"krx_reason": "coverage_met", "krx_valid_rows": 1}
    assert _events(tmp_path, "krx_attempt") == [("000002", {"outcome": "ok", "returned_rows": 1, "stored_rows": 1})]


def test_confirms_zero_only_for_days_krx_prices_show_no_trade(tmp_path):
    """응답이 비었고 결측일이 모두 KRX 무거래 행이면 0 으로 확정한다(거래정지 종목)."""
    _prices(tmp_path, [("000001", day, True) for day in WINDOW] + [("000002", day, False) for day in WINDOW])
    existing = _supply([("000001", day) for day in WINDOW])

    rows = collect_krx_ticker_supply(str(tmp_path), "run", "2026-12-01", {"000001", "000002"}, existing,
                                     lambda: False, lambda *_a: pd.DataFrame())

    assert [(row["date"], row["foreign_buy"], row["inst_buy"], row["source"]) for row in rows] == [
        (day, 0, 0, "krx_no_trade") for day in WINDOW]
    assert _events(tmp_path, "krx_backfill")[-1][1] == {
        "reason": "coverage_met", "attempted": 1, "valid_rows": 5, "zero_rows": 5}


def test_empty_response_for_traded_day_is_provider_error_not_zero(tmp_path):
    """거래가 있던 날인데 응답이 비면 0 을 만들지 않고, 연속되면 공급자 오류로 멈춘다."""
    tickers = {"000001", "000002", "000003", "000004"}
    # 000002~4 는 11-25 무거래, 나머지 날은 거래. 전부 결측이다
    _prices(tmp_path, [("000001", day, True) for day in WINDOW]
            + [(ticker, day, day != "2026-11-25") for ticker in ("000002", "000003", "000004") for day in WINDOW])
    existing = _supply([("000001", day) for day in WINDOW])
    calls = []

    def empty_or_raise(ticker, *_range):
        calls.append(ticker)
        if ticker == "000003":
            raise ValueError("Length mismatch")
        return pd.DataFrame()

    rows = collect_krx_ticker_supply(str(tmp_path), "run", "2026-12-01", tickers, existing, lambda: False, empty_or_raise)

    assert rows == []
    assert len(calls) == 3
    assert last_krx_outcome() == {"krx_reason": "provider_errors", "krx_valid_rows": 0}
    outcomes = [details["outcome"] for _, details in _events(tmp_path, "krx_attempt")]
    assert outcomes == ["provider_error"] * 3
    assert any(details.get("error_type") == "ValueError" for _, details in _events(tmp_path, "krx_attempt"))


@pytest.mark.parametrize("response", ["raise", "not_a_frame", "missing_column"])
def test_unreadable_response_never_confirms_zero_even_for_no_trade_days(tmp_path, response):
    """응답을 받지 못했거나 읽을 수 없으면 「그 날짜 행이 없음」을 확인한 것이 아니다. 거래정지 종목이라도 0 을 만들지 않는다."""
    _prices(tmp_path, [("000001", day, True) for day in WINDOW] + [("000002", day, False) for day in WINDOW])
    existing = _supply([("000001", day) for day in WINDOW])

    def fetch(*_args):
        if response == "raise":
            raise ConnectionError("KRX 연결 실패")
        return None if response == "not_a_frame" else _detail(WINDOW).drop(columns=["외국인"])

    rows = collect_krx_ticker_supply(str(tmp_path), "run", "2026-12-01", {"000001", "000002"}, existing, lambda: False, fetch)

    assert rows == []
    assert _events(tmp_path, "krx_attempt")[-1][1]["outcome"] == "provider_error"


def test_partial_response_keeps_traded_days_missing_and_zeroes_idle_days(tmp_path):
    """응답에 일부 날만 있으면 무거래 날은 0, 거래가 있었는데 행이 없는 날은 결측으로 둔다."""
    _prices(tmp_path, [("000001", day, True) for day in WINDOW]
            + [("000002", day, day != "2026-11-26") for day in WINDOW])
    existing = _supply([("000001", day) for day in WINDOW])

    rows = collect_krx_ticker_supply(
        str(tmp_path), "run", "2026-12-01", {"000001", "000002"}, existing, lambda: False,
        lambda *_a: _detail(["2026-11-25", "2026-11-27", "2026-12-01"], 외국인=9),
    )

    assert {row["date"]: row["source"] for row in rows} == {
        "2026-11-25": "krx_ticker", "2026-11-26": "krx_no_trade", "2026-11-27": "krx_ticker", "2026-12-01": "krx_ticker"}
    assert last_krx_outcome()["krx_reason"] == "candidate_exhausted"


def test_met_coverage_and_stop_request_do_not_call_krx(tmp_path):
    _prices(tmp_path, [("000001", day, True) for day in WINDOW])
    complete = _supply([("000001", day) for day in WINDOW])
    fail = lambda *_a: pytest.fail("요청하면 안 된다")

    assert collect_krx_ticker_supply(str(tmp_path), "run", "2026-12-01", {"000001"}, complete, lambda: False, fail) == []
    assert last_krx_outcome()["krx_reason"] == "coverage_met"
    assert collect_krx_ticker_supply(str(tmp_path), "run", "2026-12-01", {"000001"}, _supply([]), lambda: True, fail) == []
    assert last_krx_outcome()["krx_reason"] == "user_stop"


def test_invalid_rows_in_response_stay_missing(tmp_path):
    """비유한 값, 창 밖 날짜, 중복 날짜는 저장하지 않는다."""
    _prices(tmp_path, [("000001", day, True) for day in WINDOW])
    frame = _detail(["2026-11-24", "2026-11-25", "2026-11-26", "2026-11-27", "2026-11-27"], 외국인=1.0)
    frame.loc[pd.Timestamp("2026-11-26"), "은행"] = float("nan")

    rows = collect_krx_ticker_supply(str(tmp_path), "run", "2026-12-01", {"000001"}, _supply([]), lambda: False,
                                     lambda *_a: frame)
    assert [row["date"] for row in rows] == ["2026-11-25"]



def test_no_trade_days_ignores_rows_filled_by_other_providers(tmp_path):
    """시가·고가·저가가 종가와 같고 거래량만 0 인 행은 KRX 무거래 행이 아니다(2026-11-25 운영 자료에 있던 형태)."""
    prices = pd.DataFrame([
        {"date": "2026-11-25", "ticker": "000300", "open": 21086206, "high": 21086206, "low": 21086206, "close": 21086206, "volume": 0},
        {"date": "2026-11-27", "ticker": "000300", "open": 0, "high": 0, "low": 0, "close": 4200, "volume": 0},
        {"date": "2026-11-27", "ticker": "005930", "open": 1, "high": 2, "low": 1, "close": 2, "volume": 5},
        {"date": "2026-11-27", "ticker": "000001", "open": 0, "high": 0, "low": 0, "close": 0, "volume": 0},
    ])
    assert no_trade_days(prices, {"000300", "005930", "000001"}, frozenset(WINDOW)) == {("000300", "2026-11-27")}
    assert no_trade_days(prices.drop(columns=["open"]), {"000300"}, frozenset(WINDOW)) == set()
