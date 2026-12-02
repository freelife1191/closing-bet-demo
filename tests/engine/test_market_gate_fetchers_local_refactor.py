#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Market Gate local fetchers 리팩토링 회귀 테스트
"""

from __future__ import annotations

import logging
import os
import time

import pandas as pd

from engine.market_gate_logic_fetchers import load_price_data


def test_load_price_data_uses_cached_csv(monkeypatch, tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    csv_path = data_dir / "daily_prices.csv"
    pd.DataFrame(
        [
            {"date": "2026-02-20", "ticker": "069500", "close": 100, "volume": 1000, "change_pct": 1.0},
            {"date": "2026-02-21", "ticker": "069500", "close": 101, "volume": 1100, "change_pct": 1.0},
            {"date": "2026-02-21", "ticker": "005930", "close": 50000, "volume": 2000, "change_pct": 0.5},
        ]
    ).to_csv(csv_path, index=False)

    calls = {"count": 0}
    original_read_csv = pd.read_csv

    def _counting_read_csv(*args, **kwargs):
        calls["count"] += 1
        return original_read_csv(*args, **kwargs)

    monkeypatch.setattr(pd, "read_csv", _counting_read_csv)

    first = load_price_data(
        data_dir=str(data_dir),
        kodex_ticker="069500",
        target_date="2026-02-21",
        logger=logging.getLogger(__name__),
    )
    second = load_price_data(
        data_dir=str(data_dir),
        kodex_ticker="069500",
        target_date="2026-02-21",
        logger=logging.getLogger(__name__),
    )

    assert calls["count"] == 1
    assert len(first) == 2
    assert len(second) == 2

    pd.DataFrame(
        [
            {"date": "2026-02-20", "ticker": "069500", "close": 100, "volume": 1000, "change_pct": 1.0},
            {"date": "2026-02-21", "ticker": "069500", "close": 101, "volume": 1100, "change_pct": 1.0},
            {"date": "2026-02-22", "ticker": "069500", "close": 102, "volume": 1200, "change_pct": 1.0},
        ]
    ).to_csv(csv_path, index=False)
    now = time.time()
    os.utime(csv_path, (now + 2, now + 2))

    third = load_price_data(
        data_dir=str(data_dir),
        kodex_ticker="069500",
        target_date="2026-02-22",
        logger=logging.getLogger(__name__),
    )

    assert calls["count"] == 2
    assert len(third) == 3



def test_load_price_data_reads_kis_bars_before_asking_krx(monkeypatch, tmp_path):
    """[INFRA-132] daily_prices.csv 에는 ETF 가 없어 동기화마다 KODEX 200 을 KRX 에 종목별로 물었다. KIS 일봉을 먼저 쓴다."""
    import sys
    import types

    import pandas as pd

    from engine import market_gate_fetchers_local as local

    asked = []

    def fake_kis(directory, tickers, start, end, stopped, *, exclusive):
        asked.append((directory, list(tickers), exclusive))
        return pd.DataFrame(
            [["2026-12-02", "069500", 84840, 86120, 83575, 84135, 20259185, 1717079517627],
             ["2026-12-01", "069500", 83075, 85175, 82000, 83095, 27830823, 2330951294337]],
            columns=["date", "ticker", "open", "high", "low", "close", "volume", "trading_value"]), "ok"

    monkeypatch.setattr(local, "fetch_kis_daily_prices", fake_kis)
    monkeypatch.setitem(sys.modules, "pykrx", types.SimpleNamespace(stock=types.SimpleNamespace(
        get_market_ohlcv_by_date=lambda *_a: (_ for _ in ()).throw(AssertionError("KRX 를 조회하면 안 된다")))))

    frame = local.load_price_data(
        data_dir=str(tmp_path), kodex_ticker="069500", target_date="2026-12-01", logger=logging.getLogger("test"))

    assert asked == [(str(tmp_path), ["069500"], False)]
    assert frame[["date", "close"]].values.tolist() == [["2026-12-01", 83095]]
