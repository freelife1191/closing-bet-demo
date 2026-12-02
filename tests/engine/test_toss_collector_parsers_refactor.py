#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Toss collector parser refactor 회귀 테스트
"""

import os
import sys

import pytest


sys.path.insert(
    0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
)

from engine.toss_collector import TossCollector
from engine.toss_collector_parsers import parse_financials, parse_investor_trend


@pytest.fixture(autouse=True)
def _toss_token(monkeypatch):
    """수집기 테스트는 토큰 발급을 건너뛴다. 발급과 공유는 test_toss_openapi.py 가 본다."""
    monkeypatch.setattr("engine.toss_openapi.access_token", lambda *_a, **_k: "token")


def _official_api(collector, monkeypatch, routes):
    """공식 Open API 대역. routes 는 경로 끝부분 → result 값(또는 params 를 받는 함수)이다."""
    from types import SimpleNamespace

    calls = []

    def get(url, params=None, headers=None, timeout=0):
        calls.append((url.split("/api/v1", 1)[1], dict(params or {})))
        assert headers == {"Authorization": "Bearer token"}
        for suffix, result in routes.items():
            if url.endswith(suffix):
                value = result(dict(params or {})) if callable(result) else result
                return SimpleNamespace(status_code=200, headers={}, json=lambda: {"result": value})
        return SimpleNamespace(status_code=404, headers={}, json=lambda: {})

    monkeypatch.setattr(collector.session, "get", get)
    return calls


def _bar(day, close, *, high=None, low=None, open_=None, volume=0):
    return {"timestamp": f"{day}T00:00:00.000+09:00", "openPrice": str(open_ or close), "highPrice": str(high or close),
            "lowPrice": str(low or close), "closePrice": str(close), "volume": str(volume), "currency": "KRW"}


def test_parse_investor_trend_accumulates_value():
    payload = {
        "result": {
            "body": [
                {
                    "netForeignerBuyVolume": 10,
                    "netInstitutionBuyVolume": 5,
                    "netIndividualsBuyVolume": -15,
                    "close": 1000,
                },
                {
                    "netForeignerBuyVolume": -2,
                    "netInstitutionBuyVolume": 3,
                    "netIndividualsBuyVolume": -1,
                    "close": 900,
                },
            ]
        }
    }

    parsed = parse_investor_trend(payload, days=2)

    assert parsed is not None
    assert parsed["foreign"] == 8_200
    assert parsed["institution"] == 7_700
    assert parsed["individual"] == -15_900
    assert parsed["days"] == 2


def test_parse_investor_trend_ignores_non_dict_or_zero_close_items():
    payload = {
        "result": {
            "body": [
                {"netForeignerBuyVolume": 2, "netInstitutionBuyVolume": 1, "netIndividualsBuyVolume": -3, "close": 0},
                "INVALID",
                {"netForeignerBuyVolume": 5, "netInstitutionBuyVolume": -2, "netIndividualsBuyVolume": -3, "close": 100},
            ]
        }
    }

    parsed = parse_investor_trend(payload, days=3)

    assert parsed is not None
    assert parsed["foreign"] == 500
    assert parsed["institution"] == -200
    assert parsed["individual"] == -300
    # [INFRA-109] details 는 합계에 넣은 행만 담는다. 종가 없는 행이 1일 순매수 자리를 차지하지 않는다
    assert parsed["details"] == [payload["result"]["body"][2]]


def test_parse_investor_trend_treats_no_valid_row_as_missing():
    """[VCP-055] 200 빈 응답을 순매수 0 으로 만들면 호출자가 폴백하지 않고 0 을 저장한다."""
    assert parse_investor_trend({"result": {"body": []}}, days=5) is None
    assert parse_investor_trend({"error": {"code": "X"}}, days=5) is None
    zero_close = {"result": {"body": [{"netForeignerBuyVolume": 7, "close": 0}, "INVALID"]}}
    assert parse_investor_trend(zero_close, days=5) is None


def test_parse_financials_builds_latest_and_quarterly():
    revenue_payload = {
        "result": {
            "table": [
                {"period": "2025Q1", "revenueKrw": 100, "netProfitKrw": 10},
                {"period": "2025Q2", "revenueKrw": 200, "netProfitKrw": 20},
                {"period": "2025Q3", "revenueKrw": 300, "netProfitKrw": 30},
                {"period": "2025Q4", "revenueKrw": 400, "netProfitKrw": 40},
                {"period": "2026Q1", "revenueKrw": 500, "netProfitKrw": 50},
            ]
        }
    }
    operating_payload = {
        "result": {
            "table": [
                {"period": "2025Q4", "operatingIncomeKrw": 40},
                {"period": "2026Q1", "operatingIncomeKrw": 60},
            ]
        }
    }

    parsed = parse_financials(revenue_payload, operating_payload)

    assert parsed["revenue"] == 500
    assert parsed["net_income"] == 50
    assert parsed["operating_profit"] == 60
    assert len(parsed["revenue_quarterly"]) == 4
    assert parsed["revenue_quarterly"][-1]["period"] == "2026Q1"


def test_get_prices_batch_reads_only_current_price_in_chunks_of_200(monkeypatch):
    """[INFRA-130] 공식 묶음 조회는 현재가만 준다. 거래대금·등락률을 0 으로 채워 넣지 않는다."""
    collector = TossCollector()
    codes = [f"{number:06d}" for number in range(1, 202)]
    calls = _official_api(collector, monkeypatch, {"/prices": lambda params: [
        {"symbol": symbol, "lastPrice": "100.0"} for symbol in params["symbols"].split(",")
    ] + [{"symbol": "999999", "lastPrice": "5"}, {"symbol": "000001", "lastPrice": None}]})

    parsed = collector.get_prices_batch(codes)

    assert [len(params["symbols"].split(",")) for _, params in calls] == [200, 1]
    assert parsed["000001"] == {"current": 100} and len(parsed) == 201 and "999999" not in parsed


def test_get_investor_trend_multiplies_official_net_volumes_by_daily_close(monkeypatch):
    """[INFRA-130] 공식 API 는 순매수 수량만 준다. 금액은 그날 일봉 종가를 곱해 만들고, 빈 값은 그날만 결측이다."""
    collector = TossCollector()
    days = ["2026-12-01", "2026-11-30", "2026-11-27", "2026-11-26", "2026-11-25"]
    side = lambda value: {"buyVolume": "0", "sellVolume": "0", "netBuyVolume": value}
    records = [{"date": day, "foreigner": side(str(10 * (i + 1))), "institution": side("-2"), "individual": side("1")}
               for i, day in enumerate(days)]
    records[0]["individual"] = None                      # 당일 잠정 기록에는 개인이 없다
    records[1]["institution"] = None
    calls = _official_api(collector, monkeypatch, {
        "/stocks/005930/investor-trading": {"records": records, "nextUntil": None},
        "/candles": {"candles": [_bar(day, 100) for day in days[:4]], "nextBefore": None},   # 11-25 일봉이 없다
    })

    parsed = collector.get_investor_trend("005930")

    assert calls == [("/stocks/005930/investor-trading", {"count": 5}),
                     ("/candles", {"symbol": "005930", "interval": "1d", "count": 5, "adjusted": "false"})]
    assert parsed["foreign"] == (10 + 20 + 30 + 40) * 100 and parsed["foreign_days"] == 4
    assert parsed["institution"] == -2 * 3 * 100 and parsed["institution_days"] == 3
    assert [row["baseDate"] for row in parsed["details"]] == days[:4]
    assert parsed["individual_details"] == []            # 다섯 날이 다 있어야 개인 합계를 낸다
    assert collector.last_request_outcome == "ok"


def test_get_price_details_reads_price_and_daily_bars_and_marks_estimated_trading_value(monkeypatch):
    collector = TossCollector()
    bars = [_bar("2026-12-02", 200, high=220, low=180, open_=190, volume=1000), _bar("2026-12-01", 160, high=300, low=90)]
    calls = _official_api(collector, monkeypatch, {
        "/prices": [{"symbol": "005930", "lastPrice": "210"}],
        "/candles": {"candles": bars, "nextBefore": None},
    })

    price = collector.get_price_details("005930", shares_outstanding=50)

    assert price == {
        "current": 210, "prev_close": 160, "open": 190, "high": 220, "low": 180, "volume": 1000,
        "trading_value": 1000 * (220 + 180 + 200) // 3, "trading_value_estimated": True,
        "high_52w": 300, "low_52w": 90, "market_cap": 50 * 210, "change": 50, "change_pct": 31.25,
        "session_date": "2026-12-02",
    }
    assert calls[1] == ("/candles", {"symbol": "005930", "interval": "1d", "count": 200})


def test_get_price_details_before_todays_first_trade_uses_latest_bar_as_previous_close(monkeypatch):
    """시세 날짜가 최신 일봉보다 뒤면 오늘 일봉이 아직 없다. 그 일봉이 전일 종가이고 당일 시고저·거래량은 결측이다."""
    collector = TossCollector()
    bars = [_bar("2026-12-01", 160, high=300, low=90, volume=5), _bar("2026-11-30", 100)]
    bars[1]["lowPrice"] = ""                              # 빈 값은 52주 최저가 0 이 되지 않는다
    _official_api(collector, monkeypatch, {
        "/prices": [{"symbol": "005930", "lastPrice": "200", "timestamp": "2026-12-02T08:10:00.000+09:00"}],
        "/candles": {"candles": bars, "nextBefore": None},
    })

    price = collector.get_price_details("005930")

    assert (price["prev_close"], price["change"], price["change_pct"]) == (160, 40, 25.0)
    assert (price["high_52w"], price["low_52w"]) == (300, 90)
    assert not {"open", "volume", "trading_value", "session_date"} & set(price)


def test_get_price_details_is_missing_without_previous_close(monkeypatch):
    """전일 종가를 모르면 등락을 0 으로 내보내지 않고 가격 상세 전체를 결측으로 둔다."""
    collector = TossCollector()
    _official_api(collector, monkeypatch, {
        "/prices": [{"symbol": "005930", "lastPrice": "210"}],
        "/candles": {"candles": [_bar("2026-12-02", 200)], "nextBefore": None},
    })
    assert collector.get_price_details("005930") is None


def test_daily_bars_follow_next_before_for_the_52_week_range(monkeypatch):
    collector = TossCollector()

    def candles(params):
        count = params["count"]
        return {"candles": [_bar("2026-01-01", 100)] * count, "nextBefore": "2025-01-01T00:00:00.000+09:00"}

    calls = _official_api(collector, monkeypatch, {"/candles": candles})

    assert len(collector._daily_bars("005930", 250)) == 250
    assert [params.get("count") for _, params in calls] == [200, 50]
    assert calls[1][1]["before"] == "2025-01-01T00:00:00.000+09:00"


def test_full_stock_detail_requests_nothing_for_data_the_official_api_lacks(monkeypatch):
    """투자지표·재무·안정성은 공식 API 에 없다. 요청하지 않고 비워 두며, 업종도 지어내지 않는다."""
    collector = TossCollector()
    bars = [_bar("2026-12-02", 200, volume=10), _bar("2026-12-01", 100)]
    calls = _official_api(collector, monkeypatch, {
        "/stocks": [{"symbol": "005930", "name": "삼성전자", "market": "KOSPI", "sharesOutstanding": "3"}],
        "/prices": [{"symbol": "005930", "lastPrice": "200"}],
        "/candles": {"candles": bars, "nextBefore": None},
        "/stocks/005930/investor-trading": {"records": []},
    })

    detail = collector.get_full_stock_detail("005930")

    assert (detail["name"], detail["market"], detail["price"]["market_cap"]) == ("삼성전자", "KOSPI", 600)
    assert "sector" not in detail
    assert detail["indicators"] == {} and detail["stability"] == {} and detail["investor_trend"] == {}
    assert detail["financials"]["revenue"] == 0 and detail["financials"]["revenue_quarterly"] == []
    assert sorted({path for path, _ in calls}) == ["/candles", "/prices", "/stocks", "/stocks/005930/investor-trading"]


def test_toss_collector_makes_no_request_without_a_token(monkeypatch):
    monkeypatch.setattr("engine.toss_openapi.access_token", lambda *_a, **_k: None)
    collector = TossCollector()
    monkeypatch.setattr(collector.session, "get", lambda *_a, **_k: pytest.fail("토큰 없이 요청하면 안 된다"))

    assert collector.get_investor_trend("005930") is None and collector.get_prices_batch(["005930"]) == {}
    # 공급자 장애가 아니라 미설정이다. 수급 백필은 이 분류를 보고 바로 멈춘다
    assert collector.last_request_outcome == "not_configured"


def test_toss_retry_after_longer_than_budget_stops_following_calls(monkeypatch):
    from types import SimpleNamespace

    collector = TossCollector()
    urls = []

    def rate_limited(url, **kwargs):
        urls.append(url)
        return SimpleNamespace(status_code=429, headers={"Retry-After": "60"})

    monkeypatch.setattr(collector.session, "get", rate_limited)
    monkeypatch.setattr("engine.toss_collector.time.sleep", lambda *_: None)

    assert collector.get_investor_trend("005930") is None
    assert collector.get_investor_trend("000660") is None
    assert len(urls) == 1


def test_financial_periods_follow_the_exact_value_row():
    parsed = parse_financials(
        {"result": {"table": [{"period": "2025Q4", "netProfitKrw": -12}, {"period": "2026Q1", "netProfitKrw": 26, "revenueKrw": 100}]}},
        {"result": {"table": [{"period": "2025", "operatingIncomeKrw": 80}]}},
    )
    from services.kr_market_stock_detail_service import build_toss_detail_payload
    detail = build_toss_detail_payload("005930", {"financials": parsed, "indicators": {"eps": -266}})
    assert detail["financials"]["netIncomePeriod"] == "2026Q1"
    assert detail["financials"]["revenuePeriod"] == "2026Q1"
    assert detail["financials"]["operatingProfitPeriod"] == "2025"
    assert detail["financials"]["netIncome"] == 26
    assert detail["indicators"]["eps"] == -266


def test_financial_period_missing_or_invalid_does_not_reuse_previous_row():
    from services.kr_market_stock_detail_service import build_toss_detail_payload
    for latest in [None, {}, {"period": None}, {"period": {}}, {"period": " "}, {"period": "x" * 1000}]:
        parsed = parse_financials({"result": {"table": [{"period": "2025Q4"}, latest]}}, None)
        detail = build_toss_detail_payload("005930", {"financials": parsed})
        assert detail["financials"]["netIncomePeriod"] is None
        assert detail["financials"]["operatingProfitPeriod"] is None


def test_financial_period_requires_the_corresponding_metric():
    parsed = parse_financials({"result": {"table": [{"period": "2026Q1", "revenueKrw": 100, "netProfitKrw": None}]}}, None)
    assert parsed["revenue_period"] == "2026Q1"
    assert parsed["net_income_period"] is None
    missing = parse_financials({"result": {"table": [{"period": "2026Q1", "revenueKrw": 100}]}}, None)
    assert missing["net_income_period"] is None


def _trend_rows(foreign, institution):
    return {
        "result": {
            "body": [
                {"netForeignerBuyVolume": f, "netInstitutionBuyVolume": i, "netIndividualsBuyVolume": 0, "close": 100}
                for f, i in zip(foreign, institution)
            ]
        }
    }


def test_parse_investor_trend_skips_blank_day_in_sum_without_zero_fill():
    """[INFRA-109] 빈 수량은 그날만 결측이다. 합계는 값 있는 날의 합이고 details 원본은 그대로다."""
    parsed = parse_investor_trend(_trend_rows(["", 2, "1,000", 4, 5], [None, 1, 1, 1, 1]), days=5)

    assert parsed["foreign"] == (2 + 1_000 + 4 + 5) * 100
    assert parsed["institution"] == 4 * 100
    assert parsed["details"][0]["netForeignerBuyVolume"] == ""


def test_parse_investor_trend_all_blank_field_sum_is_missing_and_real_zero_is_kept():
    parsed = parse_investor_trend(_trend_rows([None, "", "-", "nan", None], [0, "0", 0.0, 0, 0]), days=5)

    assert parsed["foreign"] is None
    assert parsed["institution"] == 0


def test_parse_investor_trend_all_real_zero_is_zero_and_closeless_latest_row_is_dropped():
    payload = _trend_rows([0, 0, 0, 0, 0], [0, 0, 0, 0, 0])
    payload["result"]["body"].insert(0, {"netForeignerBuyVolume": None, "netInstitutionBuyVolume": None, "close": None})

    parsed = parse_investor_trend(payload, days=5)

    assert parsed["foreign"] == 0 and parsed["institution"] == 0
    assert parsed["details"][0]["netForeignerBuyVolume"] == 0


def test_parse_investor_trend_counts_days_with_value_per_side():
    """[FE-048] 합계에 들어간 날 수를 따로 센다. 빈 날은 빠지고 실제 0 은 센다."""
    parsed = parse_investor_trend(_trend_rows(["", 2, 0, 4, 5], [None, "", "-", 1, 0]), days=5)

    assert parsed["foreign_days"] == 4
    assert parsed["institution_days"] == 2
    assert parsed["foreign"] == (2 + 0 + 4 + 5) * 100


def test_toss_detail_payload_exposes_summed_days():
    from services.kr_market_stock_detail_service import build_toss_detail_payload

    parsed = parse_investor_trend(_trend_rows(["", 2, 3, 4, 5], [None, None, None, None, None]), days=5)
    trend = build_toss_detail_payload("005930", {"investor_trend": parsed})["investorTrend"]

    assert trend["foreign"] == 1_400 and trend["foreignDays"] == 4
    assert trend["institution"] is None and trend["institutionDays"] == 0


def test_toss_detail_payload_keeps_missing_trend_as_none():
    """[FE-048] 추세 요청이 실패하거나 빈 응답이면 파서가 None 을 주고 수집기는 {} 를 넘긴다. 0 이 아니라 결측이다."""
    from services.kr_market_stock_detail_service import build_toss_detail_payload

    trend = build_toss_detail_payload("005930", {"investor_trend": {}})["investorTrend"]

    assert trend["foreign"] is None and trend["institution"] is None

@pytest.mark.parametrize("status,payload,outcome", [
    (200, {"result": {"records": []}}, "no_data"),
    (200, {"result": {"records": "unexpected"}}, "parse_error"),
    (200, None, "parse_error"),
    (400, None, "http_400"),
    (404, None, "no_data"),
    (503, None, "provider_error"),
    (429, None, "cooldown"),
])
def test_toss_investor_trend_reports_sanitized_failure_category(monkeypatch, status, payload, outcome):
    from types import SimpleNamespace

    collector = TossCollector()

    def decode():
        if payload is None:
            raise ValueError("fixture response body must not be logged")
        return payload

    monkeypatch.setattr(collector.session, "get", lambda *args, **kwargs: SimpleNamespace(
        status_code=status, headers={"Retry-After": "60"}, json=decode,
    ))
    assert collector.get_investor_trend("005930") is None
    assert collector.last_request_outcome == outcome
    assert collector.last_http_status == status


@pytest.mark.parametrize("payload,code,keys", [
    ({"error": {"code": "INVALID_PRODUCT", "message": "secret-ish text"}}, "INVALID_PRODUCT",
     ["error", "error.code", "error.message"]),
    ({"errorCode": "E-400"}, "E-400", ["errorCode"]),
    # 코드 위치를 모르는 본문도 키 경로만 남기고 값·원문은 버린다
    ({"resultCode": "R1", "has space": "x", "msg": "secret-ish text"}, None, ["msg", "resultCode"]),
    ({"code": "has spaces not a code"}, None, ["code"]),
    (["not", "a", "dict"], None, []),
    (None, None, []),
])
def test_toss_http_400_keeps_only_code_shaped_provider_error(monkeypatch, payload, code, keys):
    from types import SimpleNamespace

    collector = TossCollector()

    def decode():
        if payload is None:
            raise ValueError("not json")
        return payload

    monkeypatch.setattr(collector.session, "get", lambda *a, **k: SimpleNamespace(status_code=400, headers={}, json=decode))
    assert collector.get_investor_trend("005930") is None
    assert (collector.last_request_outcome, collector.last_provider_code) == ("http_400", code)
    assert collector.last_provider_keys == keys
    monkeypatch.setattr(collector.session, "get", lambda *a, **k: SimpleNamespace(
        status_code=200, headers={}, json=lambda: {"result": {"records": []}}))
    collector.get_investor_trend("005930")
    assert (collector.last_provider_code, collector.last_provider_keys) == (None, [])


@pytest.mark.parametrize("code,outcome", [("invalid-client-state", "client_state_rejected"), ("OTHER", "http_400")])
def test_toss_invalid_client_state_is_not_no_data(monkeypatch, code, outcome):
    """[INFRA-124] invalid-client-state 는 종목 자료 없음(404·빈 응답)과 다른 결과로 둔다."""
    from types import SimpleNamespace

    collector = TossCollector()
    body = {"error": {"code": code, "message": "x", "statusCode": 400}}
    monkeypatch.setattr(collector.session, "get", lambda *a, **k: SimpleNamespace(
        status_code=400, headers={}, json=lambda: body))
    assert collector.get_investor_trend("005930") is None
    assert (collector.last_request_outcome, collector.last_provider_code) == (outcome, code)
