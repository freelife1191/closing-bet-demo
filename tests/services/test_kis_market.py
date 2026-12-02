#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""[INFRA-132] KIS 공식 시세. KRX 일괄 조회를 쓸 수 없을 때의 일별 시세와 Market Gate 의 ETF 등락률."""

import fcntl
from types import SimpleNamespace

import pytest

from services import kis_market, kis_supply


def response(payload, status=200, headers=None):
    return SimpleNamespace(status_code=status, headers=headers or {}, json=lambda: payload)


def bar(day, o, h, lo, c, volume, value):
    return {"stck_bsop_date": day, "stck_oprc": str(o), "stck_hgpr": str(h), "stck_lwpr": str(lo),
            "stck_clpr": str(c), "acml_vol": str(volume), "acml_tr_pbmn": str(value)}


@pytest.fixture
def kis(monkeypatch):
    """KIS 가 켜진 환경과 가짜 전송. handler(method, url, kwargs) 가 응답을 정한다."""
    monkeypatch.setattr(kis_supply, "_TOKEN", None)
    monkeypatch.setattr(kis_supply, "_MIN_INTERVAL", 0)
    for name, value in {"KIS_SUPPLY_MODE": "backfill", "KIS_APP_KEY": "test-key",
                        "KIS_APP_SECRET": "test-secret", "KIS_SUPPLY_ENV": "real"}.items():
        monkeypatch.setenv(name, value)
    state = SimpleNamespace(calls=[], handler=lambda method, url, kwargs: response({"rt_cd": "0", "output2": []}))

    def request(_session, method, url, **kwargs):
        state.calls.append((method, url, kwargs))
        if method == "POST":
            return response({"access_token": "dummy", "expires_in": 3600})
        return state.handler(method, url, kwargs)

    monkeypatch.setattr(kis_supply.requests.Session, "request", request)
    return state


@pytest.mark.parametrize("env", [{"KIS_SUPPLY_MODE": "off"}, {"KIS_SUPPLY_MODE": "shadow"}, {"KIS_APP_KEY": ""}])
def test_daily_prices_are_not_requested_unless_kis_publishing_is_enabled(tmp_path, monkeypatch, kis, env):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    frame, reason = kis_market.fetch_daily_prices(str(tmp_path), {"005930"}, "2026-12-01", "2026-12-02", lambda: False)
    assert frame.empty and reason == "not_configured"
    assert kis.calls == []
    assert kis_market.fetch_change_pcts(str(tmp_path), ["069500"]) is None


def test_daily_prices_keep_krx_row_shape_and_requested_range(tmp_path, kis):
    """원주가 일봉을 daily_prices.csv 열로 바꾼다. 거래 없는 날은 KRX 일별 시세처럼 시가·고가·저가가 0 이다."""
    pages = {
        "005930": [bar("20261202", 197300, 202500, 192100, 192500, 16248320, 3200856589750),
                   bar("20261201", 194100, 198700, 189200, 193200, 17916945, 3480221055828),
                   bar("20261130", 1, 1, 1, 1, 1, 1)],                 # 요청 구간 밖
        "000300": [bar("20261202", 4200, 4200, 4200, 4200, 0, 0),      # 거래정지
                   {}, bar("20261201", "", 1, 1, 1, 1, 1),              # 빈 행·형식이 다른 행
                   bar("2026-12-01", 1, 1, 1, 1, 1, 1), bar("20261201", 5, 5, 5, 0, 5, 5)],  # 날짜 형식·종가 0
        "005030": [],                                                   # 상장폐지: 행 없음
    }
    kis.handler = lambda _m, _u, kw: response({"rt_cd": "0", "output2": pages[kw["params"]["FID_INPUT_ISCD"]]})

    frame, reason = kis_market.fetch_daily_prices(str(tmp_path), set(pages), "2026-12-01", "2026-12-02", lambda: False)

    assert reason == "ok"
    assert list(frame.columns) == ["date", "ticker", "open", "high", "low", "close", "volume", "trading_value"]
    assert frame.sort_values(["ticker", "date"]).values.tolist() == [
        ["2026-12-02", "000300", 0, 0, 0, 4200, 0, 0],
        ["2026-12-01", "005930", 194100, 198700, 189200, 193200, 17916945, 3480221055828],
        ["2026-12-02", "005930", 197300, 202500, 192100, 192500, 16248320, 3200856589750],
    ]
    assert [method for method, _, _ in kis.calls] == ["POST", "GET", "GET", "GET"]
    params = kis.calls[1][2]["params"]
    assert (params["FID_COND_MRKT_DIV_CODE"], params["FID_ORG_ADJ_PRC"], params["FID_PERIOD_DIV_CODE"]) == ("J", "1", "D")
    assert (params["FID_INPUT_DATE_1"], params["FID_INPUT_DATE_2"]) == ("20261201", "20261202")
    assert kis.calls[1][2]["headers"]["tr_id"] == "FHKST03010100"


def test_daily_prices_skip_a_rejected_ticker_but_stop_when_the_provider_keeps_failing(tmp_path, monkeypatch, kis):
    monkeypatch.setattr(kis_market, "_MAX_PROVIDER_ERRORS", 2)
    good = [bar("20261202", 10, 11, 9, 10, 5, 50)]
    kis.handler = lambda _m, _u, kw: response(
        {"rt_cd": "0", "output2": good} if kw["params"]["FID_INPUT_ISCD"] == "000001" else {"rt_cd": "1"})

    frame, reason = kis_market.fetch_daily_prices(
        str(tmp_path), {"000001", "000002"}, "2026-12-02", "2026-12-02", lambda: False)
    assert reason == "ok" and frame["ticker"].tolist() == ["000001"]

    frame, reason = kis_market.fetch_daily_prices(
        str(tmp_path), {"000001", "000002", "000003", "000004", "000005"}, "2026-12-02", "2026-12-02", lambda: False)
    assert reason == "provider_error" and frame["ticker"].tolist() == ["000001"]
    assert kis.calls[-1][2]["params"]["FID_INPUT_ISCD"] == "000004"  # 세 번째 거부에서 멈춘다


def test_daily_prices_return_partial_rows_with_the_stop_reason(tmp_path, kis):
    def handler(_m, _u, kw):
        if kw["params"]["FID_INPUT_ISCD"] == "000002":
            return response({"msg_cd": "EGW00201"})
        return response({"rt_cd": "0", "output2": [bar("20261202", 10, 11, 9, 10, 5, 50)]})

    kis.handler = handler
    frame, reason = kis_market.fetch_daily_prices(
        str(tmp_path), {"000001", "000002", "000003"}, "2026-12-02", "2026-12-02", lambda: False)
    assert reason == "rate_limited" and frame["ticker"].tolist() == ["000001"]


def test_daily_prices_do_not_run_beside_another_collection(tmp_path, kis):
    with open(tmp_path / "kis_supply.lock", "a+", encoding="utf-8") as other:
        fcntl.flock(other.fileno(), fcntl.LOCK_EX)
        frame, reason = kis_market.fetch_daily_prices(str(tmp_path), {"005930"}, "2026-12-02", "2026-12-02", lambda: False)
    assert frame.empty and reason == "collector_busy" and kis.calls == []


def test_change_pcts_read_thirty_tickers_per_request_and_skip_blank_rows(tmp_path, kis):
    tickers = [f"{number:06d}" for number in range(1, 33)]

    def handler(_m, url, kw):
        asked = [value for key, value in sorted(kw["params"].items()) if key.startswith("FID_INPUT_ISCD_")]
        rows = [{"inter_shrn_iscd": ticker, "inter2_prpr": "1000", "acml_vol": "5", "prdy_ctrt": "-1.25"} for ticker in asked]
        rows[0] = {"inter_shrn_iscd": "", "inter2_prpr": "", "prdy_ctrt": ""}  # 조회되지 않은 종목은 빈 행으로 온다
        for row in rows:
            if row["inter_shrn_iscd"] == "000002":  # 오늘 거래가 없는 종목(장 시작 전·거래정지): 등락률이 오늘 값이 아니다
                row.update(acml_vol="0", prdy_ctrt="0.00")
        return response({"rt_cd": "0", "output": rows})

    kis.handler = handler
    result = kis_market.fetch_change_pcts(str(tmp_path), tickers)

    gets = [kw for method, _, kw in kis.calls if method == "GET"]
    assert [len([k for k in kw["params"] if k.startswith("FID_INPUT_ISCD_")]) for kw in gets] == [30, 2]
    assert gets[0]["headers"]["tr_id"] == "FHKST11300006"
    assert gets[0]["params"]["FID_COND_MRKT_DIV_CODE_1"] == "J"
    assert len(result) == 29 and set(result.values()) == {-1.25}
    assert not {"000001", "000002", "000031"} & set(result)


def test_change_pcts_use_the_cached_token_while_a_collection_holds_the_lock(tmp_path, kis):
    """Market Gate 는 대량 수집 중에도 한 번 조회한다. 토큰이 없으면 발급하지 않고 빈 결과를 준다."""
    kis.handler = lambda _m, _u, _kw: response(
        {"rt_cd": "0", "output": [{"inter_shrn_iscd": "069500", "inter2_prpr": "84135", "acml_vol": "5", "prdy_ctrt": "1.25"}]})
    with open(tmp_path / "kis_supply.lock", "a+", encoding="utf-8") as other:
        fcntl.flock(other.fileno(), fcntl.LOCK_EX)
        assert kis_market.fetch_change_pcts(str(tmp_path), ["069500"]) is None
        assert kis.calls == []
    assert kis_market.fetch_change_pcts(str(tmp_path), ["069500"]) == {"069500": 1.25}  # 잠금이 풀리면 발급한다
    with open(tmp_path / "kis_supply.lock", "a+", encoding="utf-8") as other:
        fcntl.flock(other.fileno(), fcntl.LOCK_EX)
        assert kis_market.fetch_change_pcts(str(tmp_path), ["069500"]) == {"069500": 1.25}
    assert [method for method, _, _ in kis.calls] == ["POST", "GET", "GET"]


def test_change_pcts_with_a_cached_token_leave_the_collection_lock_free(tmp_path, kis):
    """리뷰 지적: 한 건짜리 조회가 잠금을 쥐면 그 순간 시작한 대량 수집이 collector_busy 로 실패한다."""
    held = []

    def handler(_m, _u, _kw):
        with open(tmp_path / "kis_supply.lock", "a+", encoding="utf-8") as other:
            try:
                fcntl.flock(other.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                held.append(False)
            except BlockingIOError:
                held.append(True)
        return response({"rt_cd": "0", "output": [{"inter_shrn_iscd": "069500", "inter2_prpr": "1", "acml_vol": "5", "prdy_ctrt": "0.5"}]})

    kis.handler = handler
    kis_market.fetch_change_pcts(str(tmp_path), ["069500"])   # 토큰이 없어 발급하는 동안은 잠금을 잡는다
    kis_market.fetch_change_pcts(str(tmp_path), ["069500"])
    assert held == [True, False]


def test_change_pcts_tell_a_failed_request_from_an_answer_without_trades(tmp_path, kis):
    """리뷰 지적: 장 시작 전의 「답했지만 거래 없음」을 실패와 같게 보면 Market Gate 가 KRX 에 종목별로 되묻는다."""
    kis.handler = lambda _m, _u, _kw: response({"rt_cd": "1"})
    assert kis_market.fetch_change_pcts(str(tmp_path), ["069500"]) is None
    kis.handler = lambda _m, _u, _kw: response({}, status=500)
    assert kis_market.fetch_change_pcts(str(tmp_path), ["069500"]) is None
    kis.handler = lambda _m, _u, _kw: response({"rt_cd": "0", "output": [
        {"inter_shrn_iscd": "069500", "inter2_prpr": "84135", "acml_vol": "0", "prdy_ctrt": "0.00"}]})
    assert kis_market.fetch_change_pcts(str(tmp_path), ["069500"]) == {}
