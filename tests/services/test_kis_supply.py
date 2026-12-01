#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from types import SimpleNamespace

import pandas as pd
import pytest

from services.kis_supply import collect_kis_supply


def response(payload, status=200, headers=None):
    return SimpleNamespace(status_code=status, headers=headers or {}, json=lambda: payload)


def test_kis_off_does_not_request_or_write(tmp_path, monkeypatch):
    monkeypatch.delenv("KIS_SUPPLY_MODE", raising=False)
    assert collect_kis_supply(str(tmp_path), "run", "2026-12-01", {"005930"},
                              pd.DataFrame(), lambda: False) == []
    assert not list(tmp_path.iterdir())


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
            {"stck_bsop_date": "20261201", "frgn_ntby_tr_pbmn": "-12", "orgn_ntby_tr_pbmn": "0"},
            {"stck_bsop_date": "20261130", "frgn_ntby_tr_pbmn": "", "orgn_ntby_tr_pbmn": "10"},
            {"stck_bsop_date": "20261202", "frgn_ntby_tr_pbmn": "1", "orgn_ntby_tr_pbmn": "1"},
        ]})

    monkeypatch.setattr(kis_supply.requests.Session, "request", request)
    rows = collect_kis_supply(str(tmp_path), "run", "2026-12-01", {"005930"},
                              pd.DataFrame(), lambda: False)
    assert rows == ([] if mode == "shadow" else [
        {"date": "2026-12-01", "ticker": "005930", "foreign_buy": -12000, "inst_buy": 0, "source": "kis_exact"},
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

    template = {"frgn_ntby_tr_pbmn": "-10", "orgn_ntby_tr_pbmn": "0"}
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
            {"stck_bsop_date": session.replace("-", ""), "frgn_ntby_tr_pbmn": "0", "orgn_ntby_tr_pbmn": "1"}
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
        {"stck_bsop_date": "20261201", "frgn_ntby_tr_pbmn": amount, "orgn_ntby_tr_pbmn": "0"},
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
            {"stck_bsop_date": session.replace("-", ""), "frgn_ntby_tr_pbmn": "0", "orgn_ntby_tr_pbmn": "-3"}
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
            {"stck_bsop_date": "20261201", "frgn_ntby_tr_pbmn": "5", "orgn_ntby_tr_pbmn": "0"},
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
