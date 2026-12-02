#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Paper Trading 가격 수집 유틸 리팩토링 테스트
"""

from __future__ import annotations

import logging

import pandas as pd
import pytest

from services import paper_trading_price_fetchers

from services.paper_trading_price_fetchers import (
    fetch_prices_naver,
    fetch_prices_pykrx,
    fetch_prices_toss,
    fetch_prices_yfinance,
)


class _FakeResponse:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload or {}
        self.text = text

    def json(self):
        return dict(self._payload)


class _FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, headers=None, timeout=0):
        self.calls.append((url, headers, timeout))
        if self.responses:
            return self.responses.pop(0)
        return _FakeResponse(404, {})


@pytest.fixture
def toss_token(monkeypatch):
    """시세 파싱·재시도 테스트는 토큰 발급을 건너뛴다. 발급 자체는 아래 토큰 테스트가 본다."""
    monkeypatch.setattr(paper_trading_price_fetchers, "_toss_access_token", lambda *_a, **_k: "token")


def _toss_prices(session, tickers=("005930",), retry_count=3):
    return fetch_prices_toss(
        session=session, tickers=list(tickers), chunk_size=50, retry_count=retry_count, request_timeout_sec=8.0,
        retry_base_delay_sec=1.0, retry_max_delay_sec=8.0, logger=logging.getLogger(__name__),
    )


class _TossSession:
    """공식 Open API 대역. post 는 토큰 발급, get 은 시세 조회다."""

    def __init__(self, gets, token_status=200):
        self.gets = list(gets)
        self.token_status = token_status
        self.posts = []
        self.calls = []

    def post(self, url, data=None, timeout=0):
        self.posts.append((url, dict(data or {})))
        return _FakeResponse(self.token_status, {"access_token": f"token-{len(self.posts)}", "expires_in": 86399})

    def get(self, url, headers=None, timeout=0):
        self.calls.append((url, dict(headers or {})))
        return self.gets.pop(0)


@pytest.fixture
def toss_credentials(monkeypatch):
    monkeypatch.setenv("TOSS_CLIENT_ID", "client-id")
    monkeypatch.setenv("TOSS_CLIENT_SECRET", "client-secret")
    monkeypatch.setattr(paper_trading_price_fetchers, "_TOSS_TOKEN", None)


def test_fetch_prices_toss_uses_official_api_with_bearer_token(toss_credentials):
    """[INFRA-129] 공식 Open API 로 토큰을 받아 여러 종목의 현재가를 한 번에 조회한다."""
    session = _TossSession([_FakeResponse(200, {"result": [
        {"symbol": "005930", "lastPrice": "70200"}, {"symbol": "000660", "lastPrice": "121000.0"},
        {"symbol": "000001", "lastPrice": None}, {"symbol": "000002", "lastPrice": "abc"},
        {"symbol": "000003", "lastPrice": "0"}, {"symbol": "999999", "lastPrice": "5"},
    ]})])

    prices = _toss_prices(session, ("005930", "000660", "000001", "000002", "000003"))

    assert prices == {"005930": 70200, "000660": 121000}
    assert session.posts == [("https://openapi.tossinvest.com/oauth2/token", {
        "grant_type": "client_credentials", "client_id": "client-id", "client_secret": "client-secret"})]
    assert session.calls == [(
        "https://openapi.tossinvest.com/api/v1/prices?symbols=005930,000660,000001,000002,000003",
        {"Authorization": "Bearer token-1"},
    )]


def test_fetch_prices_toss_reuses_token_until_it_expires(toss_credentials, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(paper_trading_price_fetchers.time, "monotonic", lambda: clock[0])
    ok = lambda: _FakeResponse(200, {"result": [{"symbol": "005930", "lastPrice": "1"}]})
    session = _TossSession([ok(), ok(), ok()])

    _toss_prices(session)
    _toss_prices(session)
    assert len(session.posts) == 1
    clock[0] += 86399
    _toss_prices(session)
    assert [headers["Authorization"] for _, headers in session.calls] == ["Bearer token-1", "Bearer token-1", "Bearer token-2"]


def test_fetch_prices_toss_reissues_token_once_when_it_was_revoked(toss_credentials, monkeypatch):
    """클라이언트당 유효 토큰은 하나라 다른 프로세스가 발급하면 401 이 온다. 한 번만 다시 발급한다."""
    session = _TossSession([_FakeResponse(401, {}), _FakeResponse(200, {"result": [{"symbol": "005930", "lastPrice": "7"}]})])
    assert _toss_prices(session) == {"005930": 7}
    assert len(session.posts) == 2

    # 다시 받은 토큰도 거부되면 더 발급하지 않고 끝낸다
    monkeypatch.setattr(paper_trading_price_fetchers, "_TOSS_TOKEN", None)
    session = _TossSession([_FakeResponse(401, {}), _FakeResponse(401, {})])
    assert _toss_prices(session) == {}
    assert len(session.posts) == 2 and len(session.calls) == 2


@pytest.mark.parametrize("client_id, token_status", [("", 200), ("client-id", 403)])
def test_fetch_prices_toss_returns_nothing_without_a_token(toss_credentials, monkeypatch, client_id, token_status):
    """자격 증명이 없거나 발급이 거부되면(허용 IP 미등록 등) 시세를 요청하지 않고 다음 공급자로 넘긴다."""
    monkeypatch.setenv("TOSS_CLIENT_ID", client_id)
    session = _TossSession([], token_status=token_status)

    assert _toss_prices(session) == {}
    assert session.calls == [] and len(session.posts) == (1 if client_id else 0)


def test_fetch_prices_toss_retries_with_timeout_and_backoff(monkeypatch, toss_token):
    sleep_calls: list[float] = []

    def _fake_sleep(seconds: float):
        sleep_calls.append(seconds)

    monkeypatch.setattr("services.paper_trading_price_fetchers.time.sleep", _fake_sleep)

    class _FlakySession:
        def __init__(self):
            self.calls: list[float] = []
            self._count = 0

        def get(self, _url, headers=None, timeout=0):
            del headers
            self.calls.append(float(timeout))
            self._count += 1
            if self._count == 1:
                raise TimeoutError("read timeout")
            return _FakeResponse(200, {"result": [{"symbol": "005930", "lastPrice": "70100"}]})

    session = _FlakySession()
    prices = fetch_prices_toss(
        session=session,
        tickers=["005930"],
        chunk_size=50,
        retry_count=3,
        request_timeout_sec=9.0,
        retry_base_delay_sec=0.5,
        retry_max_delay_sec=4.0,
        logger=logging.getLogger(__name__),
    )

    assert prices == {"005930": 70100}
    assert session.calls == [9.0, 9.0]
    assert sleep_calls == [0.5]


def test_fetch_prices_toss_retries_for_5xx_status(monkeypatch, toss_token):
    sleep_calls: list[float] = []

    def _fake_sleep(seconds: float):
        sleep_calls.append(seconds)

    monkeypatch.setattr("services.paper_trading_price_fetchers.time.sleep", _fake_sleep)

    session = _FakeSession(
        [
            _FakeResponse(503, {}),
            _FakeResponse(200, {"result": [{"symbol": "005930", "lastPrice": "70200"}]}),
        ]
    )
    prices = fetch_prices_toss(
        session=session,
        tickers=["005930"],
        chunk_size=50,
        retry_count=3,
        request_timeout_sec=8.0,
        retry_base_delay_sec=1.0,
        retry_max_delay_sec=8.0,
        logger=logging.getLogger(__name__),
    )

    assert prices == {"005930": 70200}
    assert len(session.calls) == 2
    assert sleep_calls == [1.0]


def test_fetch_prices_naver_throttles_between_requests_only(monkeypatch):
    sleep_calls: list[float] = []

    def _fake_sleep(seconds: float):
        sleep_calls.append(seconds)

    monkeypatch.setattr("services.paper_trading_price_fetchers.time.sleep", _fake_sleep)

    session = _FakeSession(
        [
            _FakeResponse(200, {"closePrice": "70,100"}),
            _FakeResponse(200, {"closePrice": "121,300"}),
        ]
    )

    prices = fetch_prices_naver(
        session=session,
        tickers=["005930", "000660"],
        throttle_sec=0.2,
        logger=logging.getLogger(__name__),
    )

    assert prices == {"005930": 70100, "000660": 121300}
    assert len(session.calls) == 2
    assert sleep_calls == [0.2]


def test_fetch_prices_yfinance_returns_empty_when_module_invalid():
    prices = fetch_prices_yfinance(
        yf_module=object(),
        tickers=["005930"],
        logger=logging.getLogger(__name__),
    )

    assert prices == {}


def test_fetch_prices_yfinance_parses_multiindex_close_frame():
    class _FakeYF:
        @staticmethod
        def download(_tickers, period="1d", progress=False, threads=False):
            del period, progress, threads
            columns = pd.MultiIndex.from_tuples([("Close", "005930.KS"), ("Close", "000660.KS")])
            return pd.DataFrame([[70123.0, 121456.0]], columns=columns)

    prices = fetch_prices_yfinance(
        yf_module=_FakeYF(),
        tickers=["005930", "000660"],
        logger=logging.getLogger(__name__),
    )

    assert prices == {"005930": 70123, "000660": 121456}


def test_fetch_prices_yfinance_restores_logger_level_on_failure():
    class _FailingYF:
        @staticmethod
        def download(*_args, **_kwargs):
            raise RuntimeError("network down")

    yf_logger = logging.getLogger("yfinance")
    previous = yf_logger.level
    yf_logger.setLevel(logging.WARNING)
    try:
        prices = fetch_prices_yfinance(
            yf_module=_FailingYF(),
            tickers=["005930"],
            logger=logging.getLogger(__name__),
        )
        assert prices == {}
        assert yf_logger.level == logging.WARNING
    finally:
        yf_logger.setLevel(previous)


def test_fetch_prices_pykrx_prefers_batch_api_for_requested_tickers():
    class _FakePykrxStock:
        def __init__(self):
            self.batch_calls: list[tuple[str, str | None]] = []
            self.single_calls: list[tuple[str, str, str]] = []

        def get_market_ohlcv_by_ticker(self, date, market="ALL"):
            self.batch_calls.append((str(date), str(market)))
            return pd.DataFrame(
                {"종가": [70100, 121300]},
                index=["005930", "000660"],
            )

        def get_market_ohlcv(self, _start, _end, ticker):
            self.single_calls.append((_start, _end, ticker))
            raise AssertionError("single ticker API should not be called when batch data is available")

    fake_stock = _FakePykrxStock()
    prices = fetch_prices_pykrx(
        pykrx_stock=fake_stock,
        tickers=["5930", "005930", "000660"],
        logger=logging.getLogger(__name__),
    )

    assert prices == {"005930": 70100, "000660": 121300}
    assert len(fake_stock.batch_calls) == 1
    assert fake_stock.single_calls == []


def test_fetch_prices_pykrx_uses_yesterday_batch_for_unresolved_tickers():
    class _FakePykrxStock:
        def __init__(self):
            self.batch_calls: list[str] = []

        def get_market_ohlcv_by_ticker(self, date, market="ALL"):
            del market
            date_str = str(date)
            self.batch_calls.append(date_str)
            if len(self.batch_calls) == 1:
                return pd.DataFrame({"종가": [0]}, index=["005930"])
            return pd.DataFrame({"종가": [69900]}, index=["005930"])

    fake_stock = _FakePykrxStock()
    prices = fetch_prices_pykrx(
        pykrx_stock=fake_stock,
        tickers=["005930"],
        logger=logging.getLogger(__name__),
    )

    assert prices == {"005930": 69900}
    assert len(fake_stock.batch_calls) == 2


def test_fetch_prices_pykrx_falls_back_to_single_ticker_api_when_batch_unavailable():
    class _FakePykrxStock:
        def __init__(self):
            self.single_calls: list[str] = []

        def get_market_ohlcv(self, _start, _end, ticker):
            self.single_calls.append(str(ticker))
            return pd.DataFrame({"종가": [12345]})

    fake_stock = _FakePykrxStock()
    prices = fetch_prices_pykrx(
        pykrx_stock=fake_stock,
        tickers=["5930", "005930", "000660"],
        logger=logging.getLogger(__name__),
    )

    assert prices == {"005930": 12345, "000660": 12345}
    assert fake_stock.single_calls == ["005930", "000660"]
