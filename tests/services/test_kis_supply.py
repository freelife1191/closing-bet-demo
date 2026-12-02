#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import json
from types import SimpleNamespace

import pandas as pd
import pytest

from services.kis_supply import collect_kis_supply


def response(payload, status=200, headers=None):
    return SimpleNamespace(status_code=status, headers=headers or {}, json=lambda: payload)


def test_kis_off_does_not_request_or_write_rows_but_records_disabled(tmp_path, monkeypatch):
    """[INFRA-124] 비활성은 요청·수급 CSV 쓰기 없이 진단에만 남겨 「실행되지 않음」과 구분한다."""
    import sqlite3

    monkeypatch.delenv("KIS_SUPPLY_MODE", raising=False)
    monkeypatch.setattr("requests.Session.request", lambda *a, **k: pytest.fail("비활성에서 요청하면 안 된다"))
    assert collect_kis_supply(str(tmp_path), "run", "2026-12-01", {"005930"},
                              pd.DataFrame(), lambda: False) == []
    assert [path.name for path in tmp_path.iterdir()] == ["update_diagnostics.db"]
    with sqlite3.connect(tmp_path / "update_diagnostics.db") as db:
        rows = db.execute("SELECT kind, subject, details FROM update_events").fetchall()
    assert [(kind, subject, json.loads(details)["reason"]) for kind, subject, details in rows] == [
        ("kis_supply", "off", "disabled")]
    # [INFRA-127] 수급 실패 상태에 실을 KIS 상태
    from services.kis_supply import last_kis_outcome
    assert last_kis_outcome() == {"kis_mode": "off", "kis_reason": "disabled", "kis_valid_rows": 0}


@pytest.mark.parametrize("mode", ["shadow", "backfill"])
def test_kis_normalizes_signed_amounts_and_preserves_shadow_boundary(tmp_path, monkeypatch, mode):
    from services import kis_supply

    monkeypatch.setattr(kis_supply, "_TOKEN", None)
    monkeypatch.setattr(kis_supply, "_MIN_INTERVAL", 0)
    monkeypatch.setenv("KIS_SUPPLY_MODE", mode)
    monkeypatch.setenv("KIS_APP_KEY", "test-key")
    monkeypatch.setenv("KIS_APP_SECRET", "test-secret")
    monkeypatch.setenv("KIS_SUPPLY_KRW_MULTIPLIER", "1000")
    monkeypatch.setenv("KIS_SUPPLY_FINAL_AFTER_KST", "17:00")
    monkeypatch.setattr(kis_supply, "_kst_now", lambda: pd.Timestamp("2026-12-01T17:30:00+09:00"))
    calls = []

    def request(_session, method, url, **kwargs):
        calls.append((method, url, kwargs))
        if method == "POST":
            return response({"access_token": "dummy", "expires_in": 3600})
        return response({"rt_cd": "0", "output2": [
            {"stck_bsop_date": "20261201", "frgn_reg_ntby_pbmn": "-12", "orgn_ntby_tr_pbmn": "+3"},
            {"stck_bsop_date": "20261130", "frgn_reg_ntby_pbmn": "", "orgn_ntby_tr_pbmn": "10"},
            {"stck_bsop_date": "20261202", "frgn_reg_ntby_pbmn": "1", "orgn_ntby_tr_pbmn": "1"},
        ]})

    monkeypatch.setattr(kis_supply.requests.Session, "request", request)
    rows = collect_kis_supply(str(tmp_path), "run", "2026-12-01", {"005930"},
                              pd.DataFrame(), lambda: False)
    assert rows == ([] if mode == "shadow" else [
        # 원 단위가 아닌 배율(1000)은 공급자가 반올림한 값이므로 정확값으로 표기하지 않는다
        {"date": "2026-12-01", "ticker": "005930", "foreign_buy": -12000, "inst_buy": 3000, "source": "kis_rounded"},
    ])
    assert [method for method, _, _ in calls] == ["POST", "GET"]
    assert calls[-1][2]["params"]["FID_COND_MRKT_DIV_CODE"] == "J"
    assert all(not entry[2]["allow_redirects"] for entry in calls)


def test_kis_http_budget_and_cooldown_are_shared_with_next_execution(tmp_path, monkeypatch):
    from services import kis_supply

    for name, value in {
        "KIS_SUPPLY_MODE": "backfill", "KIS_APP_KEY": "test-key", "KIS_APP_SECRET": "test-secret",
        "KIS_SUPPLY_KRW_MULTIPLIER": "1", "KIS_SUPPLY_FINAL_AFTER_KST": "17:00",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(kis_supply, "_TOKEN", None)
    monkeypatch.setattr(kis_supply, "_MIN_INTERVAL", 0)
    monkeypatch.setattr(kis_supply, "_MAX_REQUESTS", 3)
    monkeypatch.setattr(kis_supply, "_kst_now", lambda: pd.Timestamp("2026-12-01T18:00:00+09:00"))
    calls = []
    requested_tickers = []
    (tmp_path / "daily_prices.csv").write_text("date,ticker,close\n2026-12-01,005930,100\n")

    def request(_session, method, url, **kwargs):
        calls.append(method)
        if method == "POST":
            return response({"access_token": "dummy", "expires_in": 3600})
        requested_tickers.append(kwargs["params"]["FID_INPUT_ISCD"])
        return response({"rt_cd": "0", "output2": []}, headers={"tr_cont": "M"})

    args = (str(tmp_path), "run", "2026-12-01", {"005930", "000660"}, pd.DataFrame(), lambda: False)
    monkeypatch.setattr(kis_supply.requests.Session, "request", request)
    assert collect_kis_supply(*args) == []
    assert calls == ["POST", "GET", "GET"]
    assert requested_tickers == ["005930", "005930"]

    def rate_limited(_session, method, url, **kwargs):
        calls.append(method)
        return response({}, 429, {"Retry-After": "120"})

    monkeypatch.setattr(kis_supply.requests.Session, "request", rate_limited)
    assert collect_kis_supply(*args) == []
    assert collect_kis_supply(*args) == []
    assert calls == ["POST", "GET", "GET", "GET"]


def test_kis_does_not_publish_unconfirmed_source_before_configured_cutoff(tmp_path, monkeypatch):
    from services import kis_supply

    for name, value in {
        "KIS_SUPPLY_MODE": "backfill", "KIS_APP_KEY": "test-key", "KIS_APP_SECRET": "test-secret",
        "KIS_SUPPLY_KRW_MULTIPLIER": "1", "KIS_SUPPLY_FINAL_AFTER_KST": "17:00",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(kis_supply, "_kst_now", lambda: pd.Timestamp("2026-12-01T16:59:00+09:00"))
    monkeypatch.setattr(kis_supply.requests.Session, "request", lambda *_a, **_kw: pytest.fail("KIS must not be called"))
    assert collect_kis_supply(str(tmp_path), "run", "2026-12-01", {"005930"},
                              pd.DataFrame(), lambda: False) == []


def test_kis_rejects_duplicate_and_unverifiable_dates():
    from services.kis_supply import _parse_rows

    template = {"frgn_reg_ntby_pbmn": "-10", "orgn_ntby_tr_pbmn": "0"}
    payload = {"output2": [
        {**template, "stck_bsop_date": "20261201"},
        {**template, "stck_bsop_date": "20261201"},
        {**template, "stck_bsop_date": "20261130", "orgn_ntby_tr_pbmn": "NaN"},
        {**template, "stck_bsop_date": "20261127"},
    ]}
    assert _parse_rows(payload, "005930", frozenset({"2026-12-01", "2026-11-30"}), 1) == []


def test_kis_process_lock_prevents_concurrent_provider_calls(tmp_path, monkeypatch):
    import fcntl
    from services import kis_supply

    for name, value in {
        "KIS_SUPPLY_MODE": "shadow", "KIS_APP_KEY": "test-key", "KIS_APP_SECRET": "test-secret",
        "KIS_SUPPLY_KRW_MULTIPLIER": "1",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(kis_supply, "_kst_now", lambda: pd.Timestamp("2026-12-01T18:00:00+09:00"))
    monkeypatch.setattr(kis_supply.requests.Session, "request", lambda *_a, **_kw: pytest.fail("KIS must not be called"))
    with (tmp_path / "kis_supply.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert collect_kis_supply(str(tmp_path), "run", "2026-12-01", {"005930"},
                                  pd.DataFrame(), lambda: False) == []


def _configure_backfill(monkeypatch):
    from services import kis_supply

    for name, value in {
        "KIS_SUPPLY_MODE": "backfill", "KIS_APP_KEY": "test-key", "KIS_APP_SECRET": "test-secret",
        "KIS_SUPPLY_KRW_MULTIPLIER": "1", "KIS_SUPPLY_FINAL_AFTER_KST": "17:00",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(kis_supply, "_TOKEN", None)
    monkeypatch.setattr(kis_supply, "_MIN_INTERVAL", 0)
    monkeypatch.setattr(kis_supply, "_kst_now", lambda: pd.Timestamp("2026-12-01T18:00:00+09:00"))
    return kis_supply


def test_backfill_skips_provider_when_both_coverage_thresholds_are_already_met(tmp_path, monkeypatch):
    from services.selection_input_quality import selection_supply_window

    kis_supply = _configure_backfill(monkeypatch)
    tickers = {f"{i:06d}" for i in range(1, 11)}
    complete = sorted(tickers)[:9]
    pd.DataFrame({"ticker": complete, "date": "2026-12-01", "close": 100}).to_csv(
        tmp_path / "daily_prices.csv", index=False,
    )
    existing = pd.DataFrame([
        {"ticker": ticker, "date": day, "foreign_buy": 0, "inst_buy": 0}
        for day in selection_supply_window("2026-12-01")
        for ticker in complete
    ])
    monkeypatch.setattr(kis_supply.requests.Session, "request",
                        lambda *_a, **_kw: pytest.fail("sufficient selection inputs must not call KIS"))
    assert collect_kis_supply(str(tmp_path), "run", "2026-12-01", tickers, existing, lambda: False) == []


def test_kis_http_error_with_provider_rate_code_still_enforces_retry_after(tmp_path, monkeypatch):
    kis_supply = _configure_backfill(monkeypatch)
    calls = []

    def request(_session, method, url, **kwargs):
        calls.append(method)
        if method == "POST":
            return response({"access_token": "dummy", "expires_in": 3600})
        return response({"msg_cd": "EGW00201"}, 500, headers={"Retry-After": "120"})

    monkeypatch.setattr(kis_supply.requests.Session, "request", request)
    args = (str(tmp_path), "run", "2026-12-01", {"005930"}, pd.DataFrame(), lambda: False)
    assert collect_kis_supply(*args) == []
    assert collect_kis_supply(*args) == []
    assert calls == ["POST", "GET"]


def test_kis_expired_token_is_invalidated_without_immediate_reissue(tmp_path, monkeypatch):
    kis_supply = _configure_backfill(monkeypatch)
    calls = []

    def request(_session, method, _url, **kwargs):
        calls.append(method)
        if method == "POST":
            return response({"access_token": "dummy", "expires_in": 3600})
        return response({"rt_cd": "1", "msg_cd": "EGW00123"})

    monkeypatch.setattr(kis_supply.requests.Session, "request", request)
    args = (str(tmp_path), "run", "2026-12-01", {"005930"}, pd.DataFrame(), lambda: False)
    assert collect_kis_supply(*args) == []
    assert collect_kis_supply(*args) == []
    assert calls == ["POST", "GET"]


def test_backfill_stops_after_recovering_the_minimum_selection_inputs(tmp_path, monkeypatch):
    from services.selection_input_quality import selection_supply_window

    kis_supply = _configure_backfill(monkeypatch)
    day = "2026-12-01"
    tickers = [f"{i:06d}" for i in range(1, 11)]
    pd.DataFrame({"ticker": tickers, "date": day, "close": 100}).to_csv(tmp_path / "daily_prices.csv", index=False)
    dates = selection_supply_window(day)
    existing = pd.DataFrame([
        {"ticker": ticker, "date": session, "foreign_buy": 0, "inst_buy": 0}
        for session in dates for ticker in tickers[:8]
    ])
    queries = []

    def request(_session, method, _url, **kwargs):
        if method == "POST":
            return response({"access_token": "dummy", "expires_in": 3600})
        queries.append(kwargs["params"]["FID_INPUT_ISCD"])
        return response({"rt_cd": "0", "output2": [
            {"stck_bsop_date": session.replace("-", ""), "frgn_reg_ntby_pbmn": "0", "orgn_ntby_tr_pbmn": "1"}
            for session in dates
        ]})

    monkeypatch.setattr(kis_supply.requests.Session, "request", request)
    rows = collect_kis_supply(str(tmp_path), "run", day, set(tickers), existing, lambda: False)
    assert {row["ticker"] for row in rows} == {tickers[8]}
    assert queries == [tickers[8]]


@pytest.mark.parametrize("amount,accepted", [
    ("9223372036854", True),
    ("9223372036855", False),
    ("-9223372036854", True),
    ("-9223372036855", False),
])
def test_kis_rejects_values_outside_signed_storage_range_after_scaling(amount, accepted):
    from services.kis_supply import _parse_rows

    payload = {"output2": [
        {"stck_bsop_date": "20261201", "frgn_reg_ntby_pbmn": amount, "orgn_ntby_tr_pbmn": "0"},
    ]}
    rows = _parse_rows(payload, "005930", frozenset({"2026-12-01"}), 1_000_000)
    assert bool(rows) is accepted
    if rows:
        assert rows[0]["foreign_buy"] == int(amount) * 1_000_000


def test_unrepresentable_retry_after_keeps_next_run_in_cooldown(tmp_path, monkeypatch):
    kis_supply = _configure_backfill(monkeypatch)
    calls = []

    def request(_session, method, _url, **kwargs):
        calls.append(method)
        if method == "POST":
            return response({"access_token": "dummy", "expires_in": 3600})
        return response({}, 429, {"Retry-After": "9" * 400})

    monkeypatch.setattr(kis_supply.requests.Session, "request", request)
    args = (str(tmp_path), "run", "2026-12-01", {"005930"}, pd.DataFrame(), lambda: False)
    assert collect_kis_supply(*args) == []
    assert collect_kis_supply(*args) == []
    assert calls == ["POST", "GET"]


@pytest.mark.parametrize("second_page_status", [200, 503])
def test_interrupted_kis_candidate_is_recorded_and_next_run_rotates(tmp_path, monkeypatch, second_page_status):
    import json
    import sqlite3

    kis_supply = _configure_backfill(monkeypatch)
    monkeypatch.setattr(kis_supply, "_MAX_REQUESTS", 2 if second_page_status == 200 else 3)
    queries = []

    def request(_session, method, _url, **kwargs):
        if method == "POST":
            return response({"access_token": "dummy", "expires_in": 3600})
        ticker = kwargs["params"]["FID_INPUT_ISCD"]
        queries.append(ticker)
        if kwargs["headers"]["tr_cont"] == "N":
            return response({}, second_page_status)
        return response({"rt_cd": "0", "output2": []}, headers={"tr_cont": "M"})

    monkeypatch.setattr(kis_supply.requests.Session, "request", request)
    args = (str(tmp_path), "first", "2026-12-01", {"005930", "000660"}, pd.DataFrame(), lambda: False)
    assert collect_kis_supply(*args) == []
    with sqlite3.connect(tmp_path / "update_diagnostics.db") as db:
        row = db.execute("SELECT subject, details FROM update_events WHERE kind = 'kis_attempt'").fetchone()
    assert row is not None and row[0] == "000660"
    details = json.loads(row[1])
    assert details["requests"] == (1 if second_page_status == 200 else 2)
    assert details["reason"] == ("request_limit" if second_page_status == 200 else "http_error")
    queries.clear()
    args = (args[0], "second", *args[2:])
    assert collect_kis_supply(*args) == []
    assert queries[0] == "005930"


def test_kis_backfill_keeps_rows_from_normal_responses_and_next_run_takes_new_candidates(tmp_path, monkeypatch):
    from services.selection_input_quality import selection_supply_window

    kis_supply = _configure_backfill(monkeypatch)
    monkeypatch.setattr(kis_supply, "_MAX_REQUESTS", 3)
    day = "2026-12-01"
    tickers = [f"{i:06d}" for i in range(1, 6)]
    pd.DataFrame({"ticker": tickers, "date": day, "close": 100}).to_csv(tmp_path / "daily_prices.csv", index=False)
    sessions = sorted(selection_supply_window(day))
    queries = []

    def request(_session, method, _url, **kwargs):
        if method == "POST":
            return response({"access_token": "dummy", "expires_in": 3600})
        queries.append(kwargs["params"]["FID_INPUT_ISCD"])
        return response({"rt_cd": "0", "output2": [
            {"stck_bsop_date": session.replace("-", ""), "frgn_reg_ntby_pbmn": "0", "orgn_ntby_tr_pbmn": "-3"}
            for session in sessions
        ]})

    monkeypatch.setattr(kis_supply.requests.Session, "request", request)
    # 요청 한도(토큰 1 + 조회 2)로 끝나도 그때까지 정상 응답에서 얻은 행은 돌려준다
    first = collect_kis_supply(str(tmp_path), "first", day, set(tickers), pd.DataFrame(), lambda: False)
    assert {row["ticker"] for row in first} == set(queries) and len(queries) == 2
    assert all(row["inst_buy"] == -3 and row["foreign_buy"] == 0 for row in first)

    stored = pd.DataFrame(first)
    seen = set(queries)
    queries.clear()
    second = collect_kis_supply(str(tmp_path), "second", day, set(tickers), stored, lambda: False)
    assert queries and seen.isdisjoint(queries)
    assert {row["ticker"] for row in second} == set(queries)


def test_kis_shadow_reports_missing_ticker_availability_without_publishing(tmp_path, monkeypatch):
    import json
    import sqlite3

    kis_supply = _configure_backfill(monkeypatch)
    monkeypatch.setenv("KIS_SUPPLY_MODE", "shadow")

    def request(_session, method, _url, **kwargs):
        if method == "POST":
            return response({"access_token": "dummy", "expires_in": 3600})
        ticker = kwargs["params"]["FID_INPUT_ISCD"]
        rows = [] if ticker == "000002" else [
            {"stck_bsop_date": "20261201", "frgn_reg_ntby_pbmn": "5", "orgn_ntby_tr_pbmn": "0"},
        ]
        return response({"rt_cd": "0", "output2": rows})

    monkeypatch.setattr(kis_supply.requests.Session, "request", request)
    assert collect_kis_supply(str(tmp_path), "shadow", "2026-12-01", {"000001", "000002"},
                              pd.DataFrame(), lambda: False) == []
    with sqlite3.connect(tmp_path / "update_diagnostics.db") as db:
        attempts = {subject: json.loads(details)["valid_rows"] for subject, details in db.execute(
            "SELECT subject, details FROM update_events WHERE kind = 'kis_attempt'")}
        summary = json.loads(db.execute("SELECT details FROM update_events WHERE kind = 'kis_supply'").fetchone()[0])
    assert attempts == {"000001": 1, "000002": 0}
    assert summary["reason"] == "candidates_exhausted"


def _kis_case(tmp_path, monkeypatch, mode, handler, *, existing=None, key="test-key", multiplier="1"):
    """[INFRA-124] 대역 응답으로 한 번 실행하고 반환 행과 kis 진단 이벤트를 돌려준다."""
    import sqlite3

    from services import kis_supply

    for name, value in {"KIS_SUPPLY_MODE": mode, "KIS_APP_KEY": key, "KIS_APP_SECRET": "test-secret",
                        "KIS_SUPPLY_KRW_MULTIPLIER": multiplier, "KIS_SUPPLY_FINAL_AFTER_KST": "17:00"}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(kis_supply, "_TOKEN", None)
    monkeypatch.setattr(kis_supply, "_MIN_INTERVAL", 0)
    monkeypatch.setattr(kis_supply, "_kst_now", lambda: pd.Timestamp("2026-12-01T18:00:00+09:00"))
    monkeypatch.setattr(kis_supply.requests.Session, "request", lambda _s, method, url, **kw: handler(method, kw))
    rows = collect_kis_supply(str(tmp_path), "run", "2026-12-01", {"005930", "000660"},
                              existing if existing is not None else pd.DataFrame(), lambda: False)
    with sqlite3.connect(tmp_path / "update_diagnostics.db") as db:
        events = [(kind, subject, json.loads(details)) for kind, subject, details in db.execute(
            "SELECT kind, subject, details FROM update_events WHERE kind LIKE 'kis%' ORDER BY id")]
    return rows, events


def _token_then(get_response):
    return lambda method, _kw: response({"access_token": "dummy", "expires_in": 3600}) if method == "POST" else get_response


_SESSIONS = ["20261125", "20261126", "20261127", "20261130", "20261201"]


@pytest.mark.parametrize("key,handler,reason,valid_rows", [
    ("", _token_then(None), "configuration_required", 0),
    ("test-key", lambda method, _kw: response({"msg": "denied"}, status=401), "authorization_error", 0),
    ("test-key", lambda method, _kw: response({}, status=429, headers={"Retry-After": "60"}), "rate_limited", 0),
    ("test-key", _token_then(response({"rt_cd": "0", "output2": []})), "no_valid_rows", 0),
    ("test-key", _token_then(response({"rt_cd": "0", "output2": [
        {"stck_bsop_date": day, "frgn_reg_ntby_pbmn": "0", "orgn_ntby_tr_pbmn": "5"} for day in _SESSIONS]})),
     "candidates_exhausted", 10),  # 종가 파일이 없어 기준 충족 전 후보가 끝난다. 성공은 valid_rows 로 구분한다
])
def test_kis_outcomes_are_distinguishable_in_diagnostics(tmp_path, monkeypatch, key, handler, reason, valid_rows):
    """[INFRA-124] 설정 부족·인증 실패·쿼터·유효 자료 없음·보완 성공을 kis_supply 사유로 구분한다."""
    rows, events = _kis_case(tmp_path, monkeypatch, "backfill", handler, key=key)
    summary = [details for kind, _, details in events if kind == "kis_supply"][-1]
    assert (summary["reason"], summary["valid_rows"], len(rows)) == (reason, valid_rows, valid_rows)
    assert summary["kst_time"] == "18:00"
    assert ("kis_cooldown" in {kind for kind, _, _ in events}) is (reason == "rate_limited")
    raw = (tmp_path / "update_diagnostics.db").read_bytes()
    assert b"test-secret" not in raw and b"dummy" not in raw and b"denied" not in raw


def test_kis_shadow_compares_unit_sign_and_real_zero_without_writing_rows(tmp_path, monkeypatch):
    """[INFRA-124] 같은 종목·거래일의 pykrx 값과 대조해 일치·실제 0·부호·배율 차이를 값 없이 센다."""
    days = [f"{d[:4]}-{d[4:6]}-{d[6:]}" for d in _SESSIONS]
    exact = {days[0]: (0, 0), days[1]: (1200, -300), days[2]: (1200, -300), days[3]: (1200, -300), days[4]: (1200, -300)}
    existing = pd.DataFrame([{"date": day, "ticker": "005930", "foreign_buy": f, "inst_buy": i, "source": "pykrx"}
                             for day, (f, i) in exact.items()])
    kis_values = {_SESSIONS[0]: ("0", "0"), _SESSIONS[1]: ("1200", "-300"), _SESSIONS[2]: ("-1200", "-300"),
                  _SESSIONS[3]: ("1200000", "-300000"), _SESSIONS[4]: ("1200", "-300")}
    handler = _token_then(response({"rt_cd": "0", "output2": [
        {"stck_bsop_date": day, "frgn_reg_ntby_pbmn": f, "orgn_ntby_tr_pbmn": i} for day, (f, i) in kis_values.items()]}))
    rows, events = _kis_case(tmp_path, monkeypatch, "shadow", handler, existing=existing)
    assert rows == []
    sample = next(details for kind, subject, details in events if kind == "kis_attempt" and subject == "005930")
    assert sample["role"] == "sample"
    assert {key: sample[key] for key in ("compared", "matched", "zero_compared", "zero_matched",
                                         "sign_mismatch", "scale_mismatch")} == {
        "compared": 5, "matched": 3, "zero_compared": 1, "zero_matched": 1, "sign_mismatch": 1, "scale_mismatch": 1}
    candidate = next(details for kind, subject, details in events if kind == "kis_attempt" and subject == "000660")
    assert candidate["role"] == "candidate" and candidate["valid_rows"] == 5
    assert not (tmp_path / "all_institutional_trend_data.csv").exists()


def test_kis_window_only_shortfall_prefers_priced_one_day_gaps_and_second_run_completes(tmp_path, monkeypatch):
    """[INFRA-125] 당일은 통과하고 5거래일만 부족하면 유효 종가·과거 하루 결측 종목부터 부르고,
    요청 한도로 일부만 복구되어도 다음 실행이 새 후보로 완전 종목 수를 늘린다."""
    from services.selection_input_quality import selection_supply_window, supply_coverage, supply_coverage_ready

    kis_supply = _configure_backfill(monkeypatch)
    # 실행당 요청 2건. 첫 실행은 토큰 1 + 조회 1, 이후는 워커 메모리의 토큰으로 조회 2건이다
    monkeypatch.setattr(kis_supply, "_MAX_REQUESTS", 2)
    day = "2026-12-01"
    sessions = sorted(selection_supply_window(day))
    tickers = {f"{i:06d}" for i in range(1, 11)}  # 기준 9
    priced = sorted(tickers - {"000010"})
    pd.DataFrame({"ticker": priced, "date": day, "close": 100}).to_csv(tmp_path / "daily_prices.csv", index=False)
    gaps = {"000006": {sessions[0]}, "000007": {sessions[2]}, "000008": set(sessions[:3]),
            "000009": set(sessions[:2]), "000010": {sessions[1]}}  # 000010 은 유효 종가 없음
    stored = pd.DataFrame([
        {"date": session, "ticker": ticker, "foreign_buy": 1, "inst_buy": 0, "source": "pykrx"}
        for ticker in sorted(tickers) for session in sessions if session not in gaps.get(ticker, ())
    ])
    before = supply_coverage(stored, tickers, day, set(priced))
    assert (before["target_valid"], before["window_complete"], before["required"]) == (10, 5, 9)
    queries, outputs = [], {}

    def request(_session, method, _url, **kwargs):
        if method == "POST":
            return response({"access_token": "dummy", "expires_in": 3600})
        queries.append(kwargs["params"]["FID_INPUT_ISCD"])
        assert kwargs["params"]["FID_INPUT_DATE_1"] == "20261201"
        return response({"rt_cd": "0", "output2": outputs.get(queries[-1], [
            {"stck_bsop_date": s.replace("-", ""), "frgn_reg_ntby_pbmn": "7", "orgn_ntby_tr_pbmn": "0"}
            for s in sessions])})

    monkeypatch.setattr(kis_supply.requests.Session, "request", request)
    # 0회차: 000006 이 자료를 주지 않으면 다음 실행은 시도하지 않은 종목을 모두 본 뒤에야 000006 을 다시 부른다
    outputs["000006"] = []
    assert collect_kis_supply(str(tmp_path), "r0", day, tickers, stored, lambda: False) == []
    assert queries == ["000006"]
    outputs.clear()
    queries.clear()

    first = collect_kis_supply(str(tmp_path), "r1", day, tickers, stored, lambda: False)
    assert queries == ["000007", "000009"]  # 시도하지 않은 종목을 빠진 날이 적은 순으로
    assert {(row["ticker"], row["date"]) for row in first} == {
        ("000007", sessions[2]), ("000009", sessions[0]), ("000009", sessions[1])}
    stored = pd.concat([stored, pd.DataFrame(first)], ignore_index=True)
    middle = supply_coverage(stored, tickers, day, set(priced))
    assert middle["window_complete"] == 7 and not supply_coverage_ready(middle)

    queries.clear()
    second = collect_kis_supply(str(tmp_path), "r2", day, tickers, stored, lambda: False)
    assert queries == ["000008", "000006"]  # 복구된 종목은 다시 부르지 않고, 실패했던 000006 은 마지막
    stored = pd.concat([stored, pd.DataFrame(second)], ignore_index=True)
    after = supply_coverage(stored, tickers, day, set(priced))
    assert after["window_complete"] == 9 and supply_coverage_ready(after)
    # 기존 정상 행은 그대로이고 과거 결측은 0 이나 당일 값으로 채우지 않았다
    assert stored.duplicated(["ticker", "date"]).sum() == 0
    assert set(stored.loc[stored["source"].eq("kis_exact"), "foreign_buy"]) == {7}
    assert len(stored.loc[stored["source"].eq("pykrx")]) == 50 - 8


def test_kis_configuration_required_names_missing_settings_without_values(tmp_path, monkeypatch):
    """[INFRA-125] 설정 부족은 빠진 변수 이름만 남긴다."""
    rows, events = _kis_case(tmp_path, monkeypatch, "backfill", _token_then(None), key="")
    summary = [details for kind, _, details in events if kind == "kis_supply"][-1]
    assert (summary["reason"], summary["missing"]) == ("configuration_required", ["KIS_APP_KEY"])
    assert rows == [] and b"test-secret" not in (tmp_path / "update_diagnostics.db").read_bytes()


def test_kis_shadow_records_whether_response_reaches_missing_past_date(tmp_path, monkeypatch):
    """[INFRA-125] 후보마다 필요한 거래일 수와 응답의 가장 이른 거래일을 남겨, 과거 결측일 확보 여부를 본다."""
    (tmp_path / "daily_prices.csv").write_text("date,ticker,close\n2026-12-01,000660,100\n")
    existing = pd.DataFrame([{"date": f"{d[:4]}-{d[4:6]}-{d[6:]}", "ticker": "000660", "foreign_buy": 1,
                              "inst_buy": 1, "source": "toss"} for d in _SESSIONS[1:]])
    handler = _token_then(response({"rt_cd": "0", "output2": [
        {"stck_bsop_date": day, "frgn_reg_ntby_pbmn": "1", "orgn_ntby_tr_pbmn": "1"} for day in _SESSIONS[2:]]}))
    rows, events = _kis_case(tmp_path, monkeypatch, "shadow", handler, existing=existing)
    candidate = next(details for kind, subject, details in events if kind == "kis_attempt" and subject == "000660")
    # 11/25 하나가 필요한데 응답은 11/27 까지만 닿는다
    assert (candidate["wanted"], candidate["valid_rows"], candidate["earliest_date"]) == (1, 0, "2026-11-27")
    assert (candidate["outcome"], candidate["missing_dates"], candidate["returned_wanted"]) == (
        "not_returned", ["2026-11-25"], 0)
    assert rows == [] and not (tmp_path / "all_institutional_trend_data.csv").exists()


@pytest.mark.parametrize("kis,exact,scaled", [
    ((-1000, 10), (-1, 10), True),
    ((10**15, 1), (10**12, 1), True),
    ((999_999_999_999_999, 1), (1, 1), False),  # log10 로 판정하면 15.0 이 되어 배율로 잘못 센다
    ((3, 9), (1, 3), False),
    ((0, 10), (1, 10), False),
])
def test_kis_scale_mismatch_counts_only_exact_powers_of_ten(kis, exact, scaled):
    from services.kis_supply import _compare_amounts

    stats = _compare_amounts([({"foreign_buy": kis[0], "inst_buy": kis[1]}, exact)])
    assert stats["scale_mismatch"] == int(scaled) and stats["matched"] == 0


@pytest.mark.parametrize("multiplier", ["1", "1000000"])
def test_kis_shadow_identifies_rounded_million_won_unit_regardless_of_configured_multiplier(
        tmp_path, monkeypatch, multiplier):
    """[INFRA-125] KIS 가 백만 원 단위로 반올림해 주면 정확 일치는 0 이어도 unit_fit 이 배율을 가리키고,
    단위 미만 금액이 0 으로 보이는 경우를 실제 0 과 따로 센다."""
    days = [f"{d[:4]}-{d[4:6]}-{d[6:]}" for d in _SESSIONS]
    exact = {days[0]: (0, 0), days[1]: (1_499_999, -2_500_000), days[2]: (-300_000, 7_000_000),
             days[3]: (12_345_678, -9_876_543), days[4]: (999_999, 0)}
    raw = {_SESSIONS[0]: ("0", "0"), _SESSIONS[1]: ("1", "-3"), _SESSIONS[2]: ("0", "7"),
           _SESSIONS[3]: ("12", "-10"), _SESSIONS[4]: ("1", "0")}
    existing = pd.DataFrame([{"date": day, "ticker": "005930", "foreign_buy": f, "inst_buy": i, "source": "pykrx"}
                             for day, (f, i) in exact.items()])
    handler = _token_then(response({"rt_cd": "0", "output2": [
        {"stck_bsop_date": day, "frgn_reg_ntby_pbmn": f, "orgn_ntby_tr_pbmn": i} for day, (f, i) in raw.items()]}))
    rows, events = _kis_case(tmp_path, monkeypatch, "shadow", handler, existing=existing, multiplier=multiplier)
    sample = next(details for kind, subject, details in events if kind == "kis_attempt" and subject == "005930")
    # 0·100만 원 미만 행은 어느 배율에도 맞으므로 배율 근거(unit_evidence)에서 뺀다
    assert sample["unit_evidence"] == 3
    assert sample["unit_fit"] == {"1": 0, "1000": 0, "10000": 0, "1000000": 3}
    assert sample["foreign_fit"] == (5 if multiplier == "1000000" else 1)
    assert sample["matched"] == 1  # 어느 배율이든 실제 0 인 날만 원 단위로 정확히 일치한다
    assert (sample["zero_compared"], sample["zero_matched"], sample["rounded_zero"]) == (2, 1, 1)
    assert sample["sign_mismatch"] == 0
    assert rows == [] and not (tmp_path / "all_institutional_trend_data.csv").exists()


def test_kis_shadow_summary_counts_only_candidate_rows(tmp_path, monkeypatch):
    """[INFRA-124] sample 이 응답해도 결측 후보가 모두 빈 응답이면 보완 성공이 아니라 no_valid_rows 다."""
    days = [f"{d[:4]}-{d[4:6]}-{d[6:]}" for d in _SESSIONS]
    existing = pd.DataFrame([{"date": day, "ticker": "005930", "foreign_buy": 1200, "inst_buy": -300, "source": "pykrx"}
                             for day in days])
    full = response({"rt_cd": "0", "output2": [
        {"stck_bsop_date": day, "frgn_reg_ntby_pbmn": "1200", "orgn_ntby_tr_pbmn": "-300"} for day in _SESSIONS]})
    empty = response({"rt_cd": "0", "output2": []})

    def handler(method, kwargs):
        if method == "POST":
            return response({"access_token": "dummy", "expires_in": 3600})
        return full if kwargs["params"]["FID_INPUT_ISCD"] == "005930" else empty

    rows, events = _kis_case(tmp_path, monkeypatch, "shadow", handler, existing=existing)
    summary = [details for kind, _, details in events if kind == "kis_supply"][-1]
    assert (rows, summary["reason"], summary["valid_rows"]) == ([], "no_valid_rows", 0)
    sample = next(details for kind, subject, details in events if kind == "kis_attempt" and subject == "005930")
    assert sample["role"] == "sample" and sample["valid_rows"] == 5


_DAYS = [f"{d[:4]}-{d[4:6]}-{d[6:]}" for d in _SESSIONS]


def _rounded_case(tmp_path, monkeypatch, mode):
    """[INFRA-125] 005930 은 pykrx 정확값이 있는 대조 표본, 000660 은 11/25·11/26 이 빠진 유효 종가 후보다.
    KIS 는 백만 원 단위로 반올림한 값을 주고, 후보의 11/25 외국인 금액은 0 이다."""
    (tmp_path / "daily_prices.csv").write_text("date,ticker,close\n2026-12-01,005930,100\n2026-12-01,000660,100\n")
    exact = [(2_400_000, -300_000), (-5_100_000, 0), (0, 0), (800_000, 3_000_000), (-1_200_000, -7_600_000)]
    existing = pd.DataFrame(
        [{"date": day, "ticker": "005930", "foreign_buy": f, "inst_buy": i, "source": "pykrx"}
         for day, (f, i) in zip(_DAYS, exact)]
        # 000660 의 실제 0 은 pykrx 가 아닌 출처라 대조 표본이 되지 않고 결측 후보로 남는다
        + [{"date": day, "ticker": "000660", "foreign_buy": 0, "inst_buy": 0, "source": "toss"} for day in _DAYS[2:]])
    kis = {
        "005930": [("2", "0"), ("-5", "0"), ("0", "0"), ("1", "3"), ("-1", "-8")],
        "000660": [("0", "4"), ("6", "-2"), ("9", "9"), ("9", "9"), ("9", "9")],
    }

    def handler(method, kw):
        if method == "POST":
            return response({"access_token": "dummy", "expires_in": 3600})
        ticker = kw["params"]["FID_INPUT_ISCD"]
        return response({"rt_cd": "0", "output2": [
            {"stck_bsop_date": day, "frgn_reg_ntby_pbmn": f, "orgn_ntby_tr_pbmn": i}
            for day, (f, i) in zip(_SESSIONS, kis[ticker])]})

    return _kis_case(tmp_path, monkeypatch, mode, handler, existing=existing, multiplier="1000000"), existing


def test_kis_rounded_zero_with_pykrx_and_unverified_zero_without_it_are_separated(tmp_path, monkeypatch):
    (rows, events), _ = _rounded_case(tmp_path, monkeypatch, "shadow")
    attempts = {subject: details for kind, subject, details in events if kind == "kis_attempt"}
    sample, candidate = attempts["005930"], attempts["000660"]
    # 대조 표본: 11/25 기관 -30만·11/26 기관 0·11/30 외국인 80만 중 KIS 0 이면서 pykrx 0 이 아닌 행은 11/25 하나다
    assert (sample["rounded_zero"], sample["zero_compared"], sample["zero_matched"]) == (1, 2, 1)
    assert (sample["unit_evidence"], sample["unit_fit"]["1000000"], sample["unit_fit"]["1"]) == (4, 4, 0)
    assert (sample["foreign_pos"], sample["foreign_neg"], sample["inst_neg"], sample["inst_small"]) == (1, 2, 1, 3)
    assert sample["sign_mismatch"] == sample["foreign_sign_mismatch"] == sample["inst_sign_mismatch"] == 0
    # 결측 후보: 비교할 pykrx 가 없으므로 rounded_zero 가 아니라 unverified_zero 로 세고 복구로 치지 않는다
    assert (candidate["compared"], candidate["rounded_zero"], candidate["unverified_zero"]) == (0, 0, 1)
    assert (candidate["outcome"], candidate["wanted_dates"], candidate["missing_dates"], candidate["valid_rows"]) == (
        "unusable_amounts", _DAYS[:2], [_DAYS[0]], 1)
    assert rows == [] and not (tmp_path / "all_institutional_trend_data.csv").exists()


def test_kis_backfill_does_not_store_or_count_unverified_rounded_zero(tmp_path, monkeypatch):
    from services.selection_input_quality import supply_coverage

    (rows, events), existing = _rounded_case(tmp_path, monkeypatch, "backfill")
    # 11/26 만 저장되고 11/25 의 미확인 0 은 저장하지 않아 000660 은 5거래일 미완성으로 남는다
    assert rows == [{"date": _DAYS[1], "ticker": "000660", "foreign_buy": 6_000_000, "inst_buy": -2_000_000,
                     "source": "kis_rounded"}]
    merged = pd.concat([existing, pd.DataFrame(rows)], ignore_index=True)
    assert supply_coverage(merged, {"005930", "000660"}, _DAYS[-1], {"005930", "000660"})["window_complete"] == 1
    # 기존에 검증된 실제 0(pykrx)은 요청 대상이 아니어서 그대로 남는다
    assert existing.loc[existing["ticker"].eq("000660"), "foreign_buy"].eq(0).all()
    summary = [details for kind, _, details in events if kind == "kis_supply"][-1]
    assert (summary["reason"], summary["valid_rows"]) == ("candidates_exhausted", 1)


@pytest.mark.parametrize("pages,limit,outcome", [
    ([("M", _SESSIONS[2:]), ("", _SESSIONS[:2])], 30, "recovered"),       # 연속조회 2쪽째에서 과거 결측일 확보
    ([("M", _SESSIONS[3:]), ("M", _SESSIONS[2:3])], 30, "page_limit"),   # 종목당 2쪽 안에 못 닿았고 더 남음: 미확인
    ([("", _SESSIONS[2:])], 30, "not_returned"),                          # 공급자가 필요한 날짜를 주지 않음
    ([("M", _SESSIONS[3:]), ("", _SESSIONS[:2])], 2, "unconfirmed"),     # 요청 한도로 연속조회 중단: 미확인
])
def test_kis_candidate_outcome_separates_recovery_provider_gap_and_unconfirmed(
        tmp_path, monkeypatch, pages, limit, outcome):
    from services import kis_supply

    monkeypatch.setattr(kis_supply, "_MAX_REQUESTS", limit)
    (tmp_path / "daily_prices.csv").write_text("date,ticker,close\n2026-12-01,005930,100\n2026-12-01,000660,100\n")
    existing = pd.DataFrame([{"date": day, "ticker": ticker, "foreign_buy": 1, "inst_buy": 1, "source": "toss"}
                             for ticker in ("005930", "000660") for day in _DAYS
                             if not (ticker == "000660" and day in _DAYS[:2])])
    served = iter(pages)

    def handler(method, kw):
        if method == "POST":
            return response({"access_token": "dummy", "expires_in": 3600})
        cont, days = next(served)
        return response({"rt_cd": "0", "output2": [
            {"stck_bsop_date": day, "frgn_reg_ntby_pbmn": "-4", "orgn_ntby_tr_pbmn": "5"} for day in days]},
            headers={"tr_cont": cont})

    rows, events = _kis_case(tmp_path, monkeypatch, "shadow", handler, existing=existing)
    attempt = next(details for kind, subject, details in events if kind == "kis_attempt" and subject == "000660")
    assert attempt["outcome"] == outcome
    if outcome != "unconfirmed":
        assert attempt["missing_dates"] == ([] if outcome == "recovered" else _DAYS[:2])
        assert attempt["requests"] == len(pages)
    assert rows == []


def test_kis_shadow_sample_covers_positive_negative_and_small_amounts_for_both_investors():
    from services.kis_supply import _diverse_sample

    exact = {
        ("000001", "d1"): (5_000_000, 6_000_000), ("000001", "d2"): (7_000_000, 8_000_000),
        ("000002", "d1"): (9_000_000, 9_000_000),  # 이미 덮인 유형만 있어 건너뛴다
        ("000003", "d1"): (-5_000_000, 0),
        ("000004", "d1"): (300_000, -2_000_000),
    }
    assert _diverse_sample(exact, {}) == ["000001", "000003", "000004"]
    # 같은 유형을 덮는 종목끼리는 최근에 대조하지 않은 종목을 고른다
    assert _diverse_sample(exact, {"000001": 9}) == ["000002", "000003", "000004"]


def test_kis_shadow_sample_fills_remaining_slots_with_unit_evidence():
    """[INFRA-125] 운영 shadow 에서 두 종목으로 유형을 다 덮어 배율 근거가 8행에 그쳤다. 남은 자리를 채운다."""
    from services.kis_supply import _diverse_sample

    exact = {
        ("000001", "d1"): (5_000_000, -6_000_000), ("000001", "d2"): (-7_000_000, 8_000_000),
        ("000002", "d1"): (0, 300_000),
        ("000003", "d1"): (100, 100),
        ("000004", "d1"): (9_000_000, 9_000_000), ("000004", "d2"): (2_000_000, 2_000_000),
    }
    assert _diverse_sample(exact, {}) == ["000001", "000002", "000004"]


def test_kis_compare_separates_one_unit_rounding_gap_from_definition_gap_and_counts_real_zero():
    """[INFRA-125] 매수·매도 각각 반올림한 것 같은 1단위 오차는 unit_near_fit 에서만 맞고, 큰 차이는 어디에도 맞지 않는다."""
    from services.kis_supply import _compare_amounts

    unit = 1_000_000
    rows = [
        ((3 * unit, -2 * unit), (3_200_000, -2_400_000)),   # 정확한 반올림
        ((5 * unit, 1 * unit), (3_900_000, 1_100_000)),     # 외국인 1단위 차이
        ((9 * unit, 0), (2_000_000, 0)),                    # 큰 차이, 기관 실제 0 일치
        ((0, 4 * unit), (0, 0)),                            # 외국인 실제 0 일치, 기관 실제 0 불일치
    ]
    stats = _compare_amounts([({"foreign_buy": f, "inst_buy": i}, exact) for (f, i), exact in rows], unit)
    assert stats["unit_evidence"] == 3
    assert stats["unit_fit"]["1000000"] == 1 and stats["unit_near_fit"]["1000000"] == 2
    assert (stats["zero_pairs"], stats["zero_pairs_kis_zero"]) == (3, 2)


def test_kis_zero_amount_is_confirmed_only_when_both_trade_volumes_are_zero(tmp_path, monkeypatch):
    """[INFRA-125] 백만 원 단위의 0 은 그 투자자의 매수·매도 거래량이 모두 0 일 때만 실제 0 으로 저장한다.
    [INFRA-132] 거래가 있었으면 단위 미만 금액이므로 순매수 수량×종가로 추정한다. KRX 없이 KIS 만으로 채우는 날에
    이런 종목이 434개(2026-12-02)라, 버리면 당일 기준을 채우지 못한다. 수량·종가를 읽지 못하거나 추정값이 단위
    이상이면 저장하지 않고 커버리지에도 세지 않는다."""
    tickers = {"000001", "000002", "000003", "000004", "000005", "000006", "000007"}
    (tmp_path / "daily_prices.csv").write_text(
        "date,ticker,close\n" + "".join(f"2026-12-01,{t},100\n" for t in sorted(tickers)))
    existing = pd.DataFrame([{"date": day, "ticker": t, "foreign_buy": 1, "inst_buy": 1, "source": "toss"}
                             for t in tickers for day in _DAYS if day != _DAYS[2]])
    volumes = {
        "000001": {"frgn_shnu_vol": "0", "frgn_seln_vol": "0"},          # 외국인 거래 없음: 실제 0
        "000002": {"frgn_shnu_vol": "0", "frgn_seln_vol": "120"},        # 매도 거래 있음: 단위 미만 금액
        "000003": {"frgn_shnu_vol": "0"},                                 # 매도 거래량 없음: 확인 불가
        "000004": {"frgn_shnu_vol": "0", "frgn_seln_vol": "0.0"},        # 형식 다름: 확인 불가
        # 매도 120주, 종가 4,000원: 순매수 -480,000원으로 추정한다
        "000005": {"frgn_shnu_vol": "0", "frgn_seln_vol": "120", "frgn_reg_ntby_qty": "-120", "stck_clpr": "4000"},
        # 추정값이 -2,000,000원: 0 으로 반올림될 수 없는 값이라 응답을 믿지 않는다
        "000006": {"frgn_shnu_vol": "0", "frgn_seln_vol": "500", "frgn_reg_ntby_qty": "-500", "stck_clpr": "4000"},
        # 기관이 7주 사고 7주 팔았다: 순매수 수량 0 이라 추정값도 0 이다(외국인은 거래 없음)
        "000007": {"frgn_shnu_vol": "0", "frgn_seln_vol": "0", "orgn_ntby_tr_pbmn": "0", "orgn_shnu_vol": "7",
                   "orgn_seln_vol": "7", "orgn_ntby_qty": "0", "stck_clpr": "4000"},
    }

    def handler(method, kw):
        if method == "POST":
            return response({"access_token": "dummy", "expires_in": 3600})
        ticker = kw["params"]["FID_INPUT_ISCD"]
        return response({"rt_cd": "0", "output2": [{
            "stck_bsop_date": _SESSIONS[2], "frgn_reg_ntby_pbmn": "0", "orgn_ntby_tr_pbmn": "-3", **volumes[ticker]}]})

    from services import kis_supply

    for name, value in {"KIS_SUPPLY_MODE": "backfill", "KIS_APP_KEY": "k", "KIS_APP_SECRET": "s",
                        "KIS_SUPPLY_KRW_MULTIPLIER": "1000000", "KIS_SUPPLY_FINAL_AFTER_KST": "17:00"}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(kis_supply, "_TOKEN", None)
    monkeypatch.setattr(kis_supply, "_MIN_INTERVAL", 0)
    monkeypatch.setattr(kis_supply, "_kst_now", lambda: pd.Timestamp("2026-12-01T18:00:00+09:00"))
    monkeypatch.setattr(kis_supply.requests.Session, "request", lambda _s, method, url, **kw: handler(method, kw))
    rows = collect_kis_supply(str(tmp_path), "run", "2026-12-01", tickers, existing, lambda: False)
    assert sorted(rows, key=lambda row: row["ticker"]) == [
        {"date": _DAYS[2], "ticker": "000001", "foreign_buy": 0, "inst_buy": -3_000_000, "source": "kis_rounded"},
        {"date": _DAYS[2], "ticker": "000005", "foreign_buy": -480_000, "inst_buy": -3_000_000,
         "source": "kis_rounded"},
        {"date": _DAYS[2], "ticker": "000007", "foreign_buy": 0, "inst_buy": 0, "source": "kis_rounded"},
    ]
    import sqlite3
    with sqlite3.connect(tmp_path / "update_diagnostics.db") as db:
        estimated = {subject: json.loads(details).get("estimated_small") for subject, details in db.execute(
            "SELECT subject, details FROM update_events WHERE kind = 'kis_attempt'")}
    assert estimated == {"000001": 0, "000002": 0, "000003": 0, "000004": 0, "000005": 1, "000006": 0, "000007": 1}


def test_kis_shadow_checks_zero_volume_rule_against_pykrx_real_zero():
    """[INFRA-125] 거래량 0 인데 pykrx 가 0 이 아니면 충돌로, pykrx 실제 0 에서 거래량도 0 이면 규칙 근거로 센다."""
    from services.kis_supply import _zero_volume_stats

    compared = [({"date": "d1"}, (0, 5_000_000)), ({"date": "d2"}, (2_000_000, 0)), ({"date": "d3"}, (0, 0))]
    records = {
        "d1": {"frgn_shnu_vol": "0", "frgn_seln_vol": "0", "orgn_shnu_vol": "10", "orgn_seln_vol": "0"},
        "d2": {"frgn_shnu_vol": "0", "frgn_seln_vol": "0", "orgn_shnu_vol": "0", "orgn_seln_vol": "0"},
        "d3": {"frgn_shnu_vol": "0", "frgn_seln_vol": "0", "orgn_shnu_vol": "3", "orgn_seln_vol": "3"},
    }
    assert _zero_volume_stats(compared, records) == {
        "zero_volume_pairs": 4, "zero_volume_conflict": 1, "real_zero_volume_zero": 3}



def test_kis_foreign_amount_uses_registered_field_matching_pykrx_foreign():
    """[INFRA-125] pykrx 「외국인」은 기타외국인을 뺀 값이라 KIS 외국인 합계가 아니라 등록 외국인 금액을 쓴다."""
    from services.kis_supply import _parse_rows

    rows = _parse_rows({"output2": [{"stck_bsop_date": "20261201", "frgn_ntby_tr_pbmn": "9",
                                     "frgn_reg_ntby_pbmn": "7", "orgn_ntby_tr_pbmn": "-2"}]},
                       "005930", frozenset({"2026-12-01"}), 1_000_000)
    assert [(row["foreign_buy"], row["inst_buy"]) for row in rows] == [(7_000_000, -2_000_000)]


def test_kis_returned_date_with_unconfirmed_zero_is_unusable_not_page_limit(tmp_path, monkeypatch):
    """[INFRA-125] 리뷰 재현: 첫 쪽에 필요한 날짜가 있지만 0 을 거래량으로 확정하지 못하면, 다음 쪽이 남아 있어도
    page_limit(미확인)이 아니라 unusable_amounts 이고 두 번째 쪽을 요청하지 않는다."""
    (tmp_path / "daily_prices.csv").write_text("date,ticker,close\n2026-12-01,005930,100\n2026-12-01,000660,100\n")
    existing = pd.DataFrame([{"date": day, "ticker": t, "foreign_buy": 1, "inst_buy": 1, "source": "toss"}
                             for t in ("005930", "000660") for day in _DAYS if not (t == "000660" and day == _DAYS[1])])
    handler = _token_then(response({"rt_cd": "0", "output2": [{
        "stck_bsop_date": _SESSIONS[1], "frgn_reg_ntby_pbmn": "0", "orgn_ntby_tr_pbmn": "4",
        "frgn_shnu_vol": "10", "frgn_seln_vol": "0"}]}, headers={"tr_cont": "M"}))
    rows, events = _kis_case(tmp_path, monkeypatch, "shadow", handler, existing=existing, multiplier="1000000")
    attempt = next(d for kind, subject, d in events if kind == "kis_attempt" and subject == "000660")
    assert (attempt["outcome"], attempt["requests"], attempt["returned_wanted"]) == ("unusable_amounts", 1, 1)

