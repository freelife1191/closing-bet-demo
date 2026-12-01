#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import pandas as pd
import pytest


@pytest.mark.parametrize("missing_day", [None, "2026-11-30", "2026-11-26"])
def test_selection_counts_complete_tickers_and_accepts_real_zero(tmp_path, missing_day):
    from services.selection_input_quality import inspect_selection_inputs

    tickers = ["005930", "000660", "035420"]
    pd.DataFrame({"ticker": tickers}).to_csv(tmp_path / "korean_stocks_list.csv", index=False)
    pd.DataFrame({"ticker": tickers, "date": "2026-11-30", "close": 1000}).to_csv(
        tmp_path / "daily_prices.csv", index=False,
    )
    dates = ["2026-11-24", "2026-11-25", "2026-11-26", "2026-11-27", "2026-11-30"]
    pd.DataFrame([
        {"ticker": ticker, "date": day, "foreign_buy": 0, "inst_buy": 0, "source": "toss"}
        for ticker in tickers
        for day in dates
        if missing_day != day or ticker == tickers[0]
    ]).to_csv(tmp_path / "all_institutional_trend_data.csv", index=False)

    quality = inspect_selection_inputs(tmp_path, "2026-11-30")

    assert quality.price_count == 3
    assert quality.supply_count == (3 if missing_day is None else 1)
    assert quality.ready is (missing_day is None)
    if quality.ready:
        assert quality.report_metadata() == {
            "trade_date": "2026-11-30", "supply_sources": ["toss"], "approximate": True,
            "expected_count": 3, "price_count": 3, "supply_count": 3,
        }


def test_future_rows_and_duplicate_rows_do_not_count_as_coverage(tmp_path):
    from services.selection_input_quality import inspect_selection_inputs

    pd.DataFrame({"ticker": ["005930"]}).to_csv(tmp_path / "korean_stocks_list.csv", index=False)
    pd.DataFrame({"ticker": ["005930"], "date": ["2026-12-01"], "close": [1000]}).to_csv(
        tmp_path / "daily_prices.csv", index=False,
    )
    pd.DataFrame([
        {"ticker": "005930", "date": "2026-11-30", "foreign_buy": 0, "inst_buy": 0}
    ] * 5).to_csv(tmp_path / "all_institutional_trend_data.csv", index=False)

    quality = inspect_selection_inputs(tmp_path, "2026-11-30")
    assert (quality.price_count, quality.supply_count, quality.ready) == (0, 0, False)


def test_missing_supply_source_is_reported_as_unknown(tmp_path):
    from services.selection_input_quality import inspect_selection_inputs

    pd.DataFrame({"ticker": ["005930"]}).to_csv(tmp_path / "korean_stocks_list.csv", index=False)
    pd.DataFrame({"ticker": ["005930"], "date": ["2026-11-30"], "close": [1000]}).to_csv(
        tmp_path / "daily_prices.csv", index=False,
    )
    pd.DataFrame([
        {"ticker": "005930", "date": day, "foreign_buy": 0, "inst_buy": 0}
        for day in ["2026-11-24", "2026-11-25", "2026-11-26", "2026-11-27", "2026-11-30"]
    ]).to_csv(tmp_path / "all_institutional_trend_data.csv", index=False)

    quality = inspect_selection_inputs(tmp_path, "2026-11-30")
    assert quality.report_metadata()["supply_sources"] == ["unknown"]
    assert quality.report_metadata()["approximate"] is None


def test_late_reanalysis_cannot_replace_a_new_report(tmp_path):
    import json

    from services.kr_market_jongga_reanalyze_service import persist_reanalyze_payload

    latest = tmp_path / "jongga_v2_latest.json"
    old = {"date": "2026-11-30", "updated_at": "18:00", "signals": [{"stock_code": "005930"}]}
    latest.write_text(json.dumps({**old, "updated_at": "18:05", "signals": []}), encoding="utf-8")
    current = latest.read_bytes()

    assert persist_reanalyze_payload(latest, old) is False
    assert latest.read_bytes() == current


def test_selection_universe_normalizes_codes_and_drops_blank_and_market_etf():
    """[INFRA-123] 수집·선정 단계가 같은 종목 집합을 쓴다. 공백뿐인 코드는 000000 이 아니라 결측이다."""
    from services.selection_input_quality import selection_universe

    values = pd.Series(["5930", " 000660 ", "   ", "", None, 35720.0, "069500", "12345X7", "0001A0"], dtype=object)
    assert selection_universe(values) == {"005930", "000660", "035720", "0001A0"}
