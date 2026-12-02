#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
data_sources.fetch_stock_price 회귀 테스트
"""

import pytest

import engine.data_sources as data_sources


def test_fetch_stock_price_returns_toss_payload_first(monkeypatch):
    calls = []

    def fake_toss(ticker):
        calls.append(("toss", ticker))
        return {"price": 70000, "change_pct": 1.1, "prev_close": 69200, "volume": 10, "source": "toss"}

    def fake_naver(ticker):
        calls.append(("naver", ticker))
        return {"source": "naver"}

    def fake_yf(ticker):
        calls.append(("yf", ticker))
        return {"source": "yfinance"}

    monkeypatch.setattr(data_sources, "_fetch_stock_price_from_toss", fake_toss)
    monkeypatch.setattr(data_sources, "_fetch_stock_price_from_naver", fake_naver)
    monkeypatch.setattr(data_sources, "_fetch_stock_price_from_yfinance", fake_yf)

    result = data_sources.fetch_stock_price("5930")

    assert result["source"] == "toss"
    assert calls == [("toss", "005930")]


def test_fetch_stock_price_falls_back_to_naver(monkeypatch):
    calls = []

    def fake_toss(ticker):
        calls.append(("toss", ticker))
        return None

    def fake_naver(ticker):
        calls.append(("naver", ticker))
        return {"price": 70100, "change_pct": 0.2, "prev_close": 69900, "volume": 11, "source": "naver"}

    def fake_yf(ticker):
        calls.append(("yf", ticker))
        return {"source": "yfinance"}

    monkeypatch.setattr(data_sources, "_fetch_stock_price_from_toss", fake_toss)
    monkeypatch.setattr(data_sources, "_fetch_stock_price_from_naver", fake_naver)
    monkeypatch.setattr(data_sources, "_fetch_stock_price_from_yfinance", fake_yf)

    result = data_sources.fetch_stock_price("005930")

    assert result["source"] == "naver"
    assert calls == [("toss", "005930"), ("naver", "005930")]


def test_fetch_stock_price_returns_none_when_all_providers_fail(monkeypatch):
    monkeypatch.setattr(data_sources, "_fetch_stock_price_from_toss", lambda _ticker: None)
    monkeypatch.setattr(data_sources, "_fetch_stock_price_from_naver", lambda _ticker: None)
    monkeypatch.setattr(data_sources, "_fetch_stock_price_from_yfinance", lambda _ticker: None)

    assert data_sources.fetch_stock_price("005930") is None


def _toss_api(monkeypatch, responses):
    """공식 Open API 대역. responses 는 경로 → (status, body) 다."""
    from types import SimpleNamespace

    from engine import toss_openapi

    calls = []

    def request(_session, path, params=None, *, timeout=8.0):
        calls.append((path, dict(params or {}), timeout))
        if path not in responses:
            return None
        status, body = responses[path]
        return SimpleNamespace(status_code=status, json=lambda: body)

    monkeypatch.setattr(toss_openapi, "request", request)
    return calls


def test_toss_stock_price_reads_current_price_and_previous_close_from_official_api(monkeypatch):
    """[INFRA-130] 현재가는 시세 조회, 전일 종가와 거래량은 일봉 두 개에서 읽는다."""
    from engine.data_sources_stock_price import fetch_stock_price_from_toss

    calls = _toss_api(monkeypatch, {
        "/api/v1/prices": (200, {"result": [{"symbol": "005930", "lastPrice": "210"}]}),
        "/api/v1/candles": (200, {"result": {"candles": [
            {"closePrice": "205", "volume": "1000"}, {"closePrice": "200", "volume": "7"}]}}),
    })

    assert fetch_stock_price_from_toss("5930") == {
        "price": 210.0, "change_pct": 5.0, "prev_close": 200.0, "volume": 1000, "source": "toss"}
    assert calls == [("/api/v1/prices", {"symbols": "005930"}, 3),
                     ("/api/v1/candles", {"symbol": "005930", "interval": "1d", "count": 2}, 3)]


@pytest.mark.parametrize("responses", [
    {},                                                                                   # 토큰 없음
    {"/api/v1/prices": (500, {})},
    {"/api/v1/prices": (200, {"result": []})},                                            # 없는 종목
    {"/api/v1/prices": (200, {"result": [{"symbol": "005930", "lastPrice": "210"}]})},    # 일봉 요청 실패
    {"/api/v1/prices": (200, {"result": [{"symbol": "005930", "lastPrice": "210"}]}),
     "/api/v1/candles": (200, {"result": {"candles": [{"closePrice": "205", "volume": "1"}]}})},  # 전일 종가 없음
    {"/api/v1/prices": (200, {"result": [{"symbol": "005930", "lastPrice": None}]}),
     "/api/v1/candles": (200, {"result": {"candles": [{"closePrice": "1", "volume": "1"}] * 2}})},
])
def test_toss_stock_price_is_missing_instead_of_zero_change(monkeypatch, responses):
    """현재가나 전일 종가를 모르면 등락률 0 을 지어내지 않고 None 으로 다음 공급자에 넘긴다."""
    from engine.data_sources_stock_price import fetch_stock_price_from_toss

    _toss_api(monkeypatch, responses)
    assert fetch_stock_price_from_toss("005930") is None


def test_toss_stock_price_before_todays_first_trade_compares_with_latest_bar(monkeypatch):
    """시세 날짜가 최신 일봉보다 뒤면 오늘 일봉이 아직 없다. 어제의 등락률을 오늘 것으로 내지 않는다."""
    from engine.data_sources_stock_price import fetch_stock_price_from_toss

    _toss_api(monkeypatch, {
        "/api/v1/prices": (200, {"result": [{"symbol": "005930", "lastPrice": "210",
                                             "timestamp": "2026-12-02T08:10:00.000+09:00"}]}),
        "/api/v1/candles": (200, {"result": {"candles": [
            {"timestamp": "2026-12-01T00:00:00.000+09:00", "closePrice": "200", "volume": "1000"},
            {"timestamp": "2026-11-30T00:00:00.000+09:00", "closePrice": "100", "volume": "7"}]}}),
    })

    assert fetch_stock_price_from_toss("005930") == {
        "price": 210.0, "change_pct": 5.0, "prev_close": 200.0, "volume": 0, "source": "toss"}


def test_local_krx_volume_and_value_requires_one_valid_row_for_that_day(tmp_path):
    """[INFRA-130] 같은 날의 KRX 거래량·거래대금만 쓴다. 없거나 0·빈 값·중복 행이면 None 이다."""
    from engine.data_sources_stock_price import local_krx_volume_and_value

    (tmp_path / "daily_prices.csv").write_text(
        "date,ticker,close,volume,trading_value\n"
        "2026-12-02,5930,200,7,1234.0\n2026-12-01,005930,100,5,500\n"
        "2026-12-02,000300,4200,0,0\n2026-12-02,000660,10,3,\n"
        "2026-12-02,000001,10,3,30\n2026-12-02,000001,10,3,30\n")
    directory = str(tmp_path)

    assert local_krx_volume_and_value(directory, "005930", "2026-12-02") == (7, 1234.0)
    assert local_krx_volume_and_value(directory, "005930", "2026-12-03") is None
    assert local_krx_volume_and_value(directory, "005930", "") is None
    for ticker in ("000300", "000660", "000001", "999999"):
        assert local_krx_volume_and_value(directory, ticker, "2026-12-02") is None


def test_single_reanalysis_uses_krx_flow_and_rejects_toss_result_without_price(tmp_path):
    """[INFRA-130] 단건 재분석은 가격 없는 Toss 결과를 버리고, 같은 날 KRX 거래량·거래대금이 있으면 그 값을 쓴다."""
    from engine.generator import toss_price_for_scoring

    (tmp_path / "daily_prices.csv").write_text("date,ticker,close,volume,trading_value\n2026-12-02,005930,200,7,1234\n")
    price = {"current": 200, "volume": 9, "trading_value": 999, "trading_value_estimated": True, "session_date": "2026-12-02"}
    directory = str(tmp_path)

    assert toss_price_for_scoring("005930", {"name": "삼성전자", "price": price}, directory) == {
        **price, "volume": 7, "trading_value": 1234.0}
    assert toss_price_for_scoring("000660", {"name": "하이닉스", "price": price}, directory) == price
    assert toss_price_for_scoring("005930", {"name": "삼성전자", "price": {}}, directory) is None
    assert toss_price_for_scoring("005930", {"name": "", "price": price}, directory) is None
    assert toss_price_for_scoring("005930", None, directory) is None
