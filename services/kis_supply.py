#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""KIS 읽기 전용 일별 수급. 결과 게시와 선정은 기존 수집 서비스가 담당한다."""

from __future__ import annotations

import fcntl
import hashlib
import math
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import TextIO

import pandas as pd
import requests

from engine.constants import SCREENING
from engine.http_retry import retry_after_seconds
from services.kr_market_data_cache_core import load_csv_file
from services.selection_input_quality import KST, selection_supply_window, valid_price_tickers, valid_unique_supply_rows
from services.update_diagnostics import read_supply_backfill_history, record_update_events

_HOSTS = {
    "real": "https://openapi.koreainvestment.com:9443",
    "demo": "https://openapivts.koreainvestment.com:29443",
}
_PATH = "/uapi/domestic-stock/v1/quotations/investor-trade-by-stock-daily"
_MIN_INTERVAL = 1.0
_MAX_REQUESTS = 30
_MAX_SECONDS = 90
_MIN_AMOUNT = -(2**63)
_MAX_AMOUNT = 2**63 - 1
_TOKEN: tuple[str, str, float] | None = None


@dataclass(frozen=True)
class _KisSettings:
    mode: str
    host: str
    key: str = field(repr=False)
    secret: str = field(repr=False)
    unit: int


def _kst_now() -> datetime:
    return datetime.now(KST)


class _StopCollection(Exception):
    def __init__(self, reason: str, retry_at: float = 0.0) -> None:
        super().__init__(reason)
        self.retry_at = retry_at


def _parse_rows(payload: dict, ticker: str, wanted: frozenset[str], unit: int) -> list[dict]:
    records = payload.get("output2")
    if not isinstance(records, list):
        return []
    rows_by_date: dict[str, dict] = {}
    seen: set[str] = set()
    for row in records:
        if not isinstance(row, dict):
            continue
        raw_date, foreign, institution = (
            row.get(key) for key in ("stck_bsop_date", "frgn_ntby_tr_pbmn", "orgn_ntby_tr_pbmn")
        )
        if not isinstance(raw_date, str) or not re.fullmatch(r"[0-9]{8}", raw_date):
            continue
        day = f"{raw_date[:4]}-{raw_date[4:6]}-{raw_date[6:]}"
        if day not in wanted:
            continue
        if day in seen:
            rows_by_date.pop(day, None)
            continue
        seen.add(day)
        amounts = [str(value).strip() for value in (foreign, institution)]
        if not all(re.fullmatch(r"[+-]?[0-9]{1,16}", amount) for amount in amounts):
            continue
        foreign_amount, institution_amount = (int(amount) * unit for amount in amounts)
        if not all(_MIN_AMOUNT <= amount <= _MAX_AMOUNT for amount in (foreign_amount, institution_amount)):
            continue
        rows_by_date[day] = {"date": day, "ticker": ticker, "foreign_buy": foreign_amount,
                             "inst_buy": institution_amount, "source": "kis_exact"}
    return list(rows_by_date.values())


def collect_kis_supply(
    directory: str, run_id: str, trade_date: str, tickers: set[str],
    existing: pd.DataFrame, stopped: Callable[[], bool],
) -> list[dict]:
    """기본은 비활성. 비교 모드는 메타데이터만 기록하며 게시할 행을 반환하지 않는다."""
    mode = os.getenv("KIS_SUPPLY_MODE", "off").strip().lower()
    if mode == "off":
        return []
    key, secret = (os.getenv(name, "").strip() for name in ("KIS_APP_KEY", "KIS_APP_SECRET"))
    host = _HOSTS.get(os.getenv("KIS_SUPPLY_ENV", "real").strip().lower())
    unit = os.getenv("KIS_SUPPLY_KRW_MULTIPLIER", "").strip()
    final_after = os.getenv("KIS_SUPPLY_FINAL_AFTER_KST", "").strip()
    events = []

    def finish(reason: str, requests_used: int = 0, rows: list[dict] | None = None) -> list[dict]:
        record_update_events(directory, run_id, trade_date, [*events, ("kis_supply", mode if mode in {"shadow", "backfill"} else "invalid", {
            "reason": reason, "requests": requests_used, "valid_rows": len(rows or ()),
        })])
        return (rows or []) if mode == "backfill" else []

    if (mode not in {"shadow", "backfill"} or not key or not secret or not host or
        unit not in {"1", "1000", "10000", "1000000"} or
        (mode == "backfill" and not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", final_after))):
        return finish("configuration_required")
    now = _kst_now()
    if trade_date > now.date().isoformat():
        return finish("future_trade_date")
    if mode == "backfill" and trade_date == now.date().isoformat() and now.strftime("%H:%M") < final_after:
        return finish("before_final_time")
    dates = selection_supply_window(trade_date)
    if not dates or stopped():
        return finish("user_stop" if stopped() else "not_trading_day")

    try:
        with open(os.path.join(directory, "kis_supply.lock"), "a+", encoding="utf-8") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            with requests.Session() as session:
                session.trust_env = False
                settings = _KisSettings(mode, host, key, secret, int(unit))
                return _collect_locked(directory, trade_date, tickers, existing, dates, stopped,
                                       settings, events, finish, lock, session)
    except BlockingIOError:
        return finish("collector_busy")
    except OSError:
        return finish("collector_lock_error")


def _collect_locked(
    directory: str, trade_date: str, tickers: set[str], existing: pd.DataFrame,
    dates: frozenset[str], stopped: Callable[[], bool], settings: _KisSettings,
    events: list, finish: Callable[..., list[dict]], lock: TextIO, session: requests.Session,
) -> list[dict]:
    global _TOKEN
    eligible = {ticker for ticker in tickers if re.fullmatch(r"[0-9A-Z]{6}", ticker)}
    valid = valid_unique_supply_rows(existing, eligible, dates)
    coverage = {ticker: set(group["date"]) for ticker, group in valid.groupby("ticker")} if not valid.empty else {}
    priced = valid_price_tickers(load_csv_file(directory, "daily_prices.csv", deep_copy=False), eligible, trade_date)
    required = math.ceil(len(eligible) * SCREENING.SELECTION_INPUT_MIN_COVERAGE)
    target_count = sum(trade_date in days for days in coverage.values())
    selected_count = sum(coverage.get(ticker) == dates for ticker in priced)
    if settings.mode == "backfill" and target_count >= required and selected_count >= required:
        return finish("coverage_met")

    attempts, retry_at = read_supply_backfill_history(directory, trade_date, provider="kis")
    if retry_at > time.time():
        return finish("cooldown")

    exact = {}
    if settings.mode == "shadow" and "source" in valid and not valid.empty:
        exact = {(row.ticker, row.date): (row.foreign_buy, row.inst_buy)
                 for row in valid.loc[valid["source"].eq("pykrx")].itertuples(index=False)}
    sample = sorted({ticker for ticker, _ in exact}, key=lambda ticker: (attempts.get(ticker, 0), ticker))[:3]
    candidates = sorted(
        (ticker for ticker in eligible if ticker not in sample and coverage.get(ticker, set()) != dates),
        key=lambda ticker: (trade_date in coverage.get(ticker, ()), ticker not in priced, attempts.get(ticker, 0),
                            -len(coverage.get(ticker, ())), ticker),
    )
    if not sample and not candidates:
        return finish("no_missing_rows")
    requests_used = 0
    next_request = 0.0
    deadline = time.monotonic() + _MAX_SECONDS
    rows = []
    cache_key = hashlib.sha256(f"{settings.host}\0{settings.key}\0{settings.secret}".encode()).hexdigest()
    token_entry = _TOKEN
    active_attempt: tuple[str, int] | None = None

    def request(method: str, path: str, **kwargs):
        nonlocal requests_used, next_request
        if requests_used >= _MAX_REQUESTS:
            raise _StopCollection("request_limit")
        if stopped():
            raise _StopCollection("user_stop")
        wait = max(0.0, next_request - time.monotonic())
        if time.monotonic() + wait >= deadline:
            raise _StopCollection("deadline")
        if wait:
            time.sleep(wait)
        if stopped():
            raise _StopCollection("user_stop")
        requests_used += 1
        next_request = time.monotonic() + _MIN_INTERVAL
        try:
            response = session.request(method, settings.host + path, timeout=min(8.0, max(0.1, deadline - time.monotonic())),
                                        allow_redirects=False, **kwargs)
            if response.status_code == 429:
                raise _StopCollection("rate_limited", time.time() + retry_after_seconds(response.headers.get("Retry-After"), 60))
            if response.status_code in {401, 403}:
                raise _StopCollection("authorization_error")
            try:
                payload = response.json()
            except ValueError:
                reason = "invalid_response" if response.status_code == 200 else "http_error"
                raise _StopCollection(reason) from None
        except requests.RequestException:
            raise _StopCollection("transport_error") from None
        code = payload.get("msg_cd") if isinstance(payload, dict) else None
        if code == "EGW00201":
            raise _StopCollection("rate_limited", time.time() + retry_after_seconds(response.headers.get("Retry-After"), 60))
        if code == "EGW00123":
            raise _StopCollection("authorization_error")
        if response.status_code != 200:
            raise _StopCollection("http_error")
        if not isinstance(payload, dict):
            raise _StopCollection("invalid_response")
        return payload, response.headers

    try:
        if not token_entry or token_entry[0] != cache_key or token_entry[2] <= time.monotonic():
            lock.seek(0)
            issued_at = lock.read(64).strip()
            if issued_at.isdecimal() and time.time() - int(issued_at) < 60:
                raise _StopCollection("token_issuance_cooldown")
            lock.seek(0)
            lock.truncate()
            lock.write(str(int(time.time())))
            lock.flush()
            payload, _ = request("POST", "/oauth2/tokenP", json={
                "grant_type": "client_credentials", "appkey": settings.key, "appsecret": settings.secret,
            })
            token, ttl = payload.get("access_token"), payload.get("expires_in")
            if not isinstance(token, str) or not token or not str(ttl).isdigit() or int(ttl) <= 0:
                raise _StopCollection("authorization_error")
            token_entry = (cache_key, token, time.monotonic() + max(0, min(int(ttl), 86400) - 60))
            _TOKEN = token_entry
        for ticker in [*sample, *candidates]:
            active_attempt = (ticker, requests_used)
            wanted = dates if ticker in sample else dates.difference(coverage.get(ticker, ()))
            params = {
                "FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": ticker,
                "FID_INPUT_DATE_1": trade_date.replace("-", ""), "FID_ORG_ADJ_PRC": "", "FID_ETC_CLS_CODE": "",
            }
            headers = {
                "authorization": f"Bearer {token_entry[1]}", "appkey": settings.key, "appsecret": settings.secret,
                "tr_id": "FHPTJ04160001", "tr_cont": "",
            }
            records: list = []
            has_more = False
            for _ in range(2):
                payload, response_headers = request("GET", _PATH, headers=dict(headers), params=params)
                if payload.get("rt_cd") != "0":
                    raise _StopCollection("provider_error")
                page = payload.get("output2")
                if not isinstance(page, list):
                    raise _StopCollection("invalid_response")
                records.extend(page)
                parsed = _parse_rows({"output2": records}, ticker, wanted, settings.unit)
                has_more = response_headers.get("tr_cont") in {"M", "F"}
                if not has_more or {row["date"] for row in parsed} >= wanted:
                    break
                headers["tr_cont"] = "N"
            compared = [(item, exact[(ticker, item["date"])]) for item in parsed if (ticker, item["date"]) in exact]
            events.append(("kis_attempt", ticker, {
                "valid_rows": len(parsed), "remaining_pages": int(has_more),
                "requests": requests_used - active_attempt[1],
                "compared": len(compared), "matched": sum((item["foreign_buy"], item["inst_buy"]) == expected
                                                        for item, expected in compared),
            }))
            active_attempt = None
            rows.extend(parsed)
            if settings.mode == "backfill":
                received = {row["date"] for row in parsed}
                target_count += int(trade_date in received)
                if ticker in priced and received == wanted:
                    selected_count += 1
                if target_count >= required and selected_count >= required:
                    return finish("coverage_met", requests_used, rows)
    except _StopCollection as error:
        if active_attempt is not None:
            ticker, started_at_request = active_attempt
            if requests_used > started_at_request:
                # 연속조회 도중 실패한 종목도 기록해야 다음 실행이 같은 후보부터 반복하지 않는다.
                events.append(("kis_attempt", ticker, {
                    "reason": str(error), "requests": requests_used - started_at_request,
                    "valid_rows": 0,
                }))
        if error.retry_at:
            events.append(("kis_cooldown", "supply", {"retry_at_epoch": error.retry_at}))
        if str(error) == "authorization_error" and _TOKEN is token_entry:
            _TOKEN = None
        return finish(str(error), requests_used, rows)
    return finish("candidates_exhausted", requests_used, rows)
