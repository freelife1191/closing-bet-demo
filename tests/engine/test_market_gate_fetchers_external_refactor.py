#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Market Gate 섹터 ETF 등락률 수집 회귀 테스트
"""

from __future__ import annotations

import logging
import sys
import types

import pandas as pd

from engine.market_gate_fetchers_external import get_sector_data


def test_get_sector_data_keeps_failed_sectors_as_missing(monkeypatch):
    # [INFRA-105] 조회 실패·빈 결과·한 줄 결과는 0.0 이 아니라 결측이다. 0 으로 채우면 급락 감점이 희석된다
    frames = {
        "OK": pd.DataFrame([{"종가": 100.0, "등락률": -3.456}]),
        "EMPTY": pd.DataFrame(),
        "ONE": pd.DataFrame([{"종가": 100.0}]),
    }

    class _FakeStock:
        @staticmethod
        def get_market_ohlcv_by_date(_start, _end, ticker):
            if ticker == "FAIL":
                raise KeyError("KRX response broken")
            return frames[ticker]

    fake_pykrx = types.ModuleType("pykrx")
    fake_pykrx.stock = _FakeStock
    monkeypatch.setitem(sys.modules, "pykrx", fake_pykrx)

    result = get_sector_data(
        sectors={"정상": "OK", "실패": "FAIL", "빈결과": "EMPTY", "한줄": "ONE"},
        target_date=None,
        global_data=None,
        logger=logging.getLogger("test"),
    )

    assert result == {"정상": -3.46, "실패": None, "빈결과": None, "한줄": None}


def test_get_sector_data_reads_kis_quotes_once_instead_of_asking_krx_per_ticker(monkeypatch):
    """[INFRA-132] 섹터 ETF 등락률은 KIS 공식 시세 한 번으로 받는다. 종전에는 동기화마다 종목별로 KRX 를 조회했다.
    KIS 가 주지 않은 섹터는 결측이고, KRX 로 되묻지 않는다."""
    from engine import market_gate_fetchers_external as external

    asked = []
    monkeypatch.setattr(external, "fetch_change_pcts",
                        lambda directory, tickers: asked.append((directory, list(tickers))) or {"091160": 1.494})
    monkeypatch.setitem(sys.modules, "pykrx", types.SimpleNamespace(stock=types.SimpleNamespace(
        get_market_ohlcv_by_date=lambda *_a: (_ for _ in ()).throw(AssertionError("KRX 를 조회하면 안 된다")))))

    result = get_sector_data(
        sectors={"반도체": "091160", "은행": "102960", "KOSPI 200": "069500"},
        target_date=None,
        global_data={"indices": {"kospi": {"change_pct": 0.7}}},
        logger=logging.getLogger("test"),
        data_dir="data-dir",
    )

    assert result == {"반도체": 1.49, "은행": None, "KOSPI 200": 0.7}
    assert asked == [("data-dir", ["091160", "102960", "069500"])]

    # 장 시작 전: KIS 는 답했지만 오늘 거래된 ETF 가 없다. 섹터는 결측이고 KRX 로 되묻지 않는다
    monkeypatch.setattr(external, "fetch_change_pcts", lambda *_a: {})
    result = get_sector_data(sectors={"반도체": "091160"}, target_date=None, global_data=None,
                             logger=logging.getLogger("test"))
    assert result == {"반도체": None}
