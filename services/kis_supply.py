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
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime
from typing import TextIO

import pandas as pd
import requests

from engine.constants import SCREENING
from engine.http_retry import retry_after_seconds
from services.kr_market_data_cache_core import load_csv_file
from services.selection_input_quality import (
    KST, selection_supply_window, supply_candidate_order, valid_price_tickers, valid_unique_supply_rows,
)
from services.update_diagnostics import read_supply_backfill_history, record_update_events

_HOSTS = {
    "real": "https://openapi.koreainvestment.com:9443",
    "demo": "https://openapivts.koreainvestment.com:29443",
}
_PATH = "/uapi/domestic-stock/v1/quotations/investor-trade-by-stock-daily"
# [INFRA-131] KRX 일괄 조회를 쓸 수 없는 날에는 대상 전체(약 2,000종목)를 KIS 로 채워야 한다.
# 2026-12-02 실측에서 0.2초 간격은 7번째 요청에 초당 건수 초과(EGW00201)로 막혔다. 0.4초 간격으로 보내고
# 요청 수와 시간에 상한을 둔다(2,000종목이면 약 14분)
_MIN_INTERVAL = 0.4
_MAX_REQUESTS = 2500
_MAX_SECONDS = 1200
_MIN_AMOUNT = -(2**63)
_MAX_AMOUNT = 2**63 - 1
_UNITS = (1, 1000, 10000, 1000000)
# 이보다 작은 금액은 여러 배율 후보에 동시에 맞을 수 있어 배율 근거로 쓰지 않는다
_UNIT_EVIDENCE_MIN = max(_UNITS)
_TOKEN: tuple[str, str, float] | None = None
# [INFRA-127] 이 실행의 KIS 종료 상태. 수급 실패 상태에 「KIS 비활성」 등을 공급자 거부와 따로 싣는다
_LAST_OUTCOME: ContextVar[dict[str, int | str] | None] = ContextVar("kis_supply_outcome", default=None)


def last_kis_outcome() -> dict[str, int | str]:
    """가장 최근 collect_kis_supply 의 모드·사유·검증 행 수. 호출하지 않았으면 빈 사전이다."""
    return dict(_LAST_OUTCOME.get() or {})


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


class KisClient:
    """KIS 읽기 전용 요청 한 묶음. 요청 간격·요청 수·시간 상한과 토큰 발급을 맡고, 멈춰야 하는 실패는
    _StopCollection 으로 올린다. 수급(collect_kis_supply)과 시세(services/kis_market.py)가 함께 쓴다."""

    def __init__(self, session: requests.Session, settings: _KisSettings, lock: TextIO | None,
                 stopped: Callable[[], bool]) -> None:
        self.session, self.settings, self.lock, self.stopped = session, settings, lock, stopped
        self.requests_used = 0
        self._next_request = 0.0
        self._deadline = time.monotonic() + _MAX_SECONDS
        self._cache_key = hashlib.sha256(f"{settings.host}\0{settings.key}\0{settings.secret}".encode()).hexdigest()
        self._token_entry: tuple[str, str, float] | None = None

    def cached_token(self) -> tuple[str, str, float] | None:
        """이 프로세스에 캐시된, 같은 키의 유효한 토큰."""
        entry = _TOKEN
        return entry if entry and entry[0] == self._cache_key and entry[2] > time.monotonic() else None

    def request(self, method: str, path: str, **kwargs) -> tuple[dict, object]:
        if self.requests_used >= _MAX_REQUESTS:
            raise _StopCollection("request_limit")
        if self.stopped():
            raise _StopCollection("user_stop")
        wait = max(0.0, self._next_request - time.monotonic())
        if time.monotonic() + wait >= self._deadline:
            raise _StopCollection("deadline")
        if wait:
            time.sleep(wait)
        if self.stopped():
            raise _StopCollection("user_stop")
        self.requests_used += 1
        self._next_request = time.monotonic() + _MIN_INTERVAL
        try:
            response = self.session.request(
                method, self.settings.host + path,
                timeout=min(8.0, max(0.1, self._deadline - time.monotonic())), allow_redirects=False, **kwargs)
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

    def authorize(self) -> None:
        """프로세스에 캐시된 토큰을 쓰고, 없으면 발급한다. 발급은 잠금 파일에 적힌 시각으로 60초 간격을 지킨다.
        잠금 없이 연 묶음(lock=None)은 발급하지 않는다."""
        global _TOKEN
        settings = self.settings
        entry = self.cached_token()
        if entry is None:
            lock = self.lock
            if lock is None:
                raise _StopCollection("collector_busy")
            lock.seek(0)
            issued_at = lock.read(64).strip()
            if issued_at.isdecimal() and time.time() - int(issued_at) < 60:
                raise _StopCollection("token_issuance_cooldown")
            lock.seek(0)
            lock.truncate()
            lock.write(str(int(time.time())))
            lock.flush()
            payload, _ = self.request("POST", "/oauth2/tokenP", json={
                "grant_type": "client_credentials", "appkey": settings.key, "appsecret": settings.secret,
            })
            token, ttl = payload.get("access_token"), payload.get("expires_in")
            if not isinstance(token, str) or not token or not str(ttl).isdigit() or int(ttl) <= 0:
                raise _StopCollection("authorization_error")
            entry = (self._cache_key, token, time.monotonic() + max(0, min(int(ttl), 86400) - 60))
            _TOKEN = entry
        self._token_entry = entry

    def get(self, path: str, tr_id: str, params: dict, tr_cont: str = "") -> tuple[dict, object]:
        """authorize() 뒤에 부른다."""
        headers = {
            "authorization": f"Bearer {self._token_entry[1]}", "appkey": self.settings.key,
            "appsecret": self.settings.secret, "tr_id": tr_id, "tr_cont": tr_cont,
        }
        return self.request("GET", path, headers=headers, params=params)

    def forget_token(self) -> None:
        """인증이 거부된 토큰을 캐시에서 지운다. 그 사이 다른 실행이 새로 받은 토큰은 건드리지 않는다."""
        global _TOKEN
        if _TOKEN is self._token_entry:
            _TOKEN = None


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
            # [INFRA-125] 외국인은 등록 외국인 금액을 쓴다. pykrx 「외국인」(기타외국인 제외)과 같은 정의로,
            # 2026-12-02 pykrx 대조에서 107/107 일치했고 외국인 합계(frgn_ntby_tr_pbmn)는 기타외국인 거래일에 어긋났다
            row.get(key) for key in ("stck_bsop_date", "frgn_reg_ntby_pbmn", "orgn_ntby_tr_pbmn")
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
        # [INFRA-125] 원 단위가 아니면 공급자가 그 단위로 반올림·절사한 값이므로 정확값으로 표기하지 않는다
        rows_by_date[day] = {"date": day, "ticker": ticker, "foreign_buy": foreign_amount,
                             "inst_buy": institution_amount, "source": "kis_exact" if unit == 1 else "kis_rounded"}
    return list(rows_by_date.values())


def _power_of_ten_ratio(left: int, right: int) -> bool:
    """두 0 아닌 정수가 10, 100, ... 배 차이인지 정수로만 판정한다(log10 부동소수점 오차를 피한다)."""
    small, large = sorted((abs(left), abs(right)))
    if small == 0 or large % small:
        return False
    digits = str(large // small)
    return len(digits) > 1 and digits == "1" + "0" * (len(digits) - 1)


def _unit_values(exact: int, unit: int) -> set[int]:
    """원 단위 exact 를 unit 단위로 반올림하거나 0 방향으로 절사한 값."""
    sign = -1 if exact < 0 else 1
    return {sign * (abs(exact) // unit), sign * ((abs(exact) + unit // 2) // unit)}


def _fits_unit(raw: int, exact: int, unit: int) -> bool:
    """공급자 원값 raw 가 원 단위 exact 를 unit 단위로 반올림하거나 0 방향으로 절사한 값인지 본다."""
    return raw in _unit_values(exact, unit)


def _near_unit(raw: int, exact: int, unit: int) -> bool:
    """반올림·절사 값과 1단위 이내인지 본다(매수·매도를 따로 반올림한 뒤 뺀 값의 오차 범위)."""
    return any(abs(raw - value) <= 1 for value in _unit_values(exact, unit))


def _amount_cases(amounts: tuple) -> set[str]:
    """대조 표본의 금액 유형. 배율 근거가 되는 큰 양수·음수와 단위 미만(0 포함)을 투자자별로 나눈다.
    실제 0 은 거래량 규칙을 검증할 근거라 따로 표시한다."""
    cases = set()
    for investor, value in zip(("foreign", "inst"), amounts):
        value = int(value)
        cases.add(f"{investor}_{'small' if abs(value) < _UNIT_EVIDENCE_MIN else 'pos' if value > 0 else 'neg'}")
        if value == 0:
            cases.add(f"{investor}_zero")
    return cases


def _record_days(records: list) -> set[str]:
    """응답(연속조회 포함)에 들어 있는 거래일."""
    return {f"{d[:4]}-{d[4:6]}-{d[6:]}" for d in (row.get("stck_bsop_date") for row in records
            if isinstance(row, dict)) if isinstance(d, str) and re.fullmatch(r"[0-9]{8}", d)}


def _no_trades(record: dict, prefix: str) -> bool:
    """[INFRA-125] 그 투자자의 매수·매도 거래량(주 단위 정수)이 모두 0 인지. 형식이 다르거나 없으면 거짓이다.

    금액 필드는 백만 원 단위 반올림이라 0 이 단위 미만 금액일 수 있지만, 거래량은 반올림되지 않으므로
    둘 다 0 이면 순매수 금액도 실제 0 이다(공식 필드: frgn/orgn_shnu_vol, frgn/orgn_seln_vol).
    shortcut: 외국인 금액은 등록 외국인이지만 거래량은 외국인 전체로 본다. 기타외국인만 거래한 날의 등록 외국인 0 은
    실제 0 으로 확정하지 못하고, _resolve_rounded_zeros 가 등록 외국인 순매수 수량으로 추정한다(근사 표시).
    등록 외국인 수량(frgn_reg_bidp/askp_qty)을 pykrx 외국인 0 과 대조해 근거가 생기면 확정 규칙을 그쪽으로 바꾼다.
    """
    values = [str(record.get(f"{prefix}_{side}_vol", "")).strip() for side in ("shnu", "seln")]
    return all(re.fullmatch(r"[+-]?[0-9]{1,16}", value) and int(value) == 0 for value in values)


def _zero_confirmed(row: dict, record: dict) -> bool:
    """금액이 0 인 투자자는 거래량이 모두 0 이어야 실제 0 으로 확정한다."""
    return all(row[column] != 0 or _no_trades(record, prefix)
               for column, prefix in (("foreign_buy", "frgn"), ("inst_buy", "orgn")))


def _resolve_rounded_zeros(row: dict, record: dict, unit: int) -> dict | None:
    """[INFRA-132] 배율 단위로 0 이 된 금액을 확정하거나 추정한 행. 쓸 수 없으면 None 이다.

    거래량이 모두 0 이면 실제 0 이다. 거래가 있었으면 단위 미만 금액이므로 순매수 수량×종가로 추정한다(Toss 근사와
    같은 방식). 2026-12-02 KRX 확정값 대조에서 수량이 같은 374건의 오차 중앙값은 1천 원 미만이었다. 추정값이 단위
    이상이면 0 으로 반올림될 수 없는 값이라 그 응답을 쓰지 않는다. 행은 kis_rounded(근사)로 남고 KRX 가 열리면 교체된다.
    """
    resolved = dict(row)
    for column, prefix, quantity in (("foreign_buy", "frgn", "frgn_reg_ntby_qty"), ("inst_buy", "orgn", "orgn_ntby_qty")):
        if row[column] != 0 or _no_trades(record, prefix):
            continue
        values = [str(record.get(key, "")).strip() for key in (quantity, "stck_clpr")]
        if not all(re.fullmatch(r"[+-]?[0-9]{1,16}", value) for value in values):
            return None
        estimate = int(values[0]) * int(values[1])
        if abs(estimate) >= unit:
            return None
        resolved[column] = estimate
    return resolved


def _zero_volume_stats(compared: list[tuple[dict, tuple]], records_by_day: dict[str, dict]) -> dict[str, int]:
    """대조 표본에서 거래량 0 규칙을 검증한다. zero_volume_conflict 는 거래량이 0 인데 pykrx 금액이 0 이 아닌
    경우로, 0 이어야 규칙을 쓸 수 있다. real_zero_volume_zero 는 pykrx 실제 0 중 KIS 거래량도 0 인 수다."""
    stats = {"zero_volume_pairs": 0, "zero_volume_conflict": 0, "real_zero_volume_zero": 0}
    for item, expected in compared:
        record = records_by_day.get(item["date"], {})
        for prefix, exact in zip(("frgn", "orgn"), expected):
            if _no_trades(record, prefix):
                stats["zero_volume_pairs"] += 1
                stats["zero_volume_conflict"] += int(exact) != 0
                stats["real_zero_volume_zero"] += int(exact) == 0
    return stats


def _diverse_sample(exact: dict[tuple[str, str], tuple], attempts: dict[str, int], limit: int = 3) -> list[str]:
    """[INFRA-125] 외국인·기관 각각 양수·음수·작은 금액이 표본에 들어가도록 대조 종목을 고른다.
    유형을 다 덮은 뒤 남은 자리는 배율 근거(100만 원 이상) 행이 많은 종목으로 채운다.
    같은 조건이면 최근에 대조하지 않은 종목을 고른다."""
    cases: dict[str, set[str]] = {}
    evidence: dict[str, int] = {}
    for (ticker, _), amounts in exact.items():
        cases.setdefault(ticker, set()).update(_amount_cases(amounts))
        evidence[ticker] = evidence.get(ticker, 0) + any(abs(int(v)) >= _UNIT_EVIDENCE_MIN for v in amounts)
    order = sorted(cases, key=lambda t: (attempts.get(t, 0), t))
    covered: set[str] = set()
    sample: list[str] = []
    for ticker in order:
        if len(sample) < limit and cases[ticker] - covered:
            sample.append(ticker)
            covered |= cases[ticker]
    # 운영 shadow(2026-12-01)에서 두 종목으로 유형을 다 덮어 배율 근거가 8행에 그쳤다
    rest = sorted((t for t in order if t not in sample), key=lambda t: (-evidence[t], attempts.get(t, 0), t))
    return sample + rest[:limit - len(sample)]


def _compare_amounts(compared: list[tuple[dict, tuple]], unit: int = 1) -> dict[str, object]:
    """shadow 대조 집계. 값은 남기지 않고 건수만 센다.

    - matched: 설정 배율에서 원 단위로 정확히 일치한 행. {investor}_fit 은 설정 배율의 반올림·절사로 설명되는 건수다.
    - unit_fit: 설정과 무관하게 배율 후보마다 반올림·절사로 설명되는 행 수. 0·작은 금액은 여러 배율에 동시에 맞으므로
      |pykrx| 가 가장 큰 배율 이상인 금액이 있는 행(unit_evidence)만 센다.
    - unit_near_fit: 같은 근거 행에서 오차가 배율 1단위 이내인 행 수. 매수·매도를 따로 반올림한 뒤 뺀 값처럼
      1단위 어긋난 행은 여기서만 맞고, 투자자 분류 차이처럼 크게 다른 행은 어느 쪽에도 맞지 않는다.
    - rounded_zero: KIS 0 인데 같은 날 pykrx 가 0 이 아닌 행. 단위 미만 금액이 감춰진 것이지 실제 0 이 아니다.
    - zero_pairs / zero_pairs_kis_zero: pykrx 가 실제 0 인 투자자 금액 수와 그중 KIS 도 0 인 수(배율과 무관).
    """
    stats: dict[str, object] = {"matched": 0, "zero_compared": 0, "zero_matched": 0, "sign_mismatch": 0,
                                "scale_mismatch": 0, "rounded_zero": 0, "unit_evidence": 0,
                                "zero_pairs": 0, "zero_pairs_kis_zero": 0}
    for investor in ("foreign", "inst"):
        stats.update({f"{investor}_{case}": 0 for case in ("pos", "neg", "small", "zero", "fit", "sign_mismatch")})
    unit_fit = dict.fromkeys(map(str, _UNITS), 0)
    unit_near_fit = dict.fromkeys(map(str, _UNITS), 0)
    for item, expected in compared:
        pairs = list(zip((item["foreign_buy"], item["inst_buy"]), (int(value) for value in expected)))
        for case in _amount_cases(tuple(exact for _, exact in pairs)):
            stats[case] += 1
        for investor, (kis, exact) in zip(("foreign", "inst"), pairs):
            stats[f"{investor}_fit"] += _fits_unit(kis // unit, exact, unit)
            stats[f"{investor}_sign_mismatch"] += kis * exact < 0
            stats["zero_pairs"] += exact == 0
            stats["zero_pairs_kis_zero"] += exact == 0 and kis == 0
        if any(abs(exact) >= _UNIT_EVIDENCE_MIN for _, exact in pairs):
            stats["unit_evidence"] += 1
            for candidate in _UNITS:
                unit_fit[str(candidate)] += all(_fits_unit(kis // unit, exact, candidate) for kis, exact in pairs)
                unit_near_fit[str(candidate)] += all(_near_unit(kis // unit, exact, candidate) for kis, exact in pairs)
        stats["rounded_zero"] += any(kis == 0 and exact != 0 for kis, exact in pairs)
        matched = all(kis == exact for kis, exact in pairs)
        stats["matched"] += matched
        if any(exact == 0 for _, exact in pairs):
            stats["zero_compared"] += 1
            stats["zero_matched"] += matched
        if any(kis * exact < 0 for kis, exact in pairs):
            stats["sign_mismatch"] += 1
        elif not matched and all(_power_of_ten_ratio(kis, exact) for kis, exact in pairs if kis != exact):
            stats["scale_mismatch"] += 1
    stats["unit_fit"] = unit_fit
    stats["unit_near_fit"] = unit_near_fit
    return stats


def collect_kis_supply(
    directory: str, run_id: str, trade_date: str, tickers: set[str],
    existing: pd.DataFrame, stopped: Callable[[], bool],
) -> list[dict]:
    """기본은 비활성. 비교 모드는 메타데이터만 기록하며 게시할 행을 반환하지 않는다."""
    mode = os.getenv("KIS_SUPPLY_MODE", "off").strip().lower()
    key, secret = (os.getenv(name, "").strip() for name in ("KIS_APP_KEY", "KIS_APP_SECRET"))
    host = _HOSTS.get(os.getenv("KIS_SUPPLY_ENV", "real").strip().lower())
    unit = os.getenv("KIS_SUPPLY_KRW_MULTIPLIER", "").strip()
    final_after = os.getenv("KIS_SUPPLY_FINAL_AFTER_KST", "").strip()
    events = []
    _LAST_OUTCOME.set(None)

    def finish(reason: str, requests_used: int = 0, rows: list[dict] | None = None, **extra) -> list[dict]:
        subject = mode if mode in {"off", "shadow", "backfill"} else "invalid"
        _LAST_OUTCOME.set({"kis_mode": subject, "kis_reason": reason,
                           "kis_valid_rows": len(rows or ()) if mode == "backfill" else 0})
        # [INFRA-124] 비활성도 기록해 「연동 꺼짐」과 「실행되지 않음」을 진단에서 구분한다. kst_time 은 게시 시각 대조용이다
        record_update_events(directory, run_id, trade_date, [*events, ("kis_supply", subject, {
            "reason": reason, "requests": requests_used, "valid_rows": len(rows or ()),
            "kst_time": _kst_now().strftime("%H:%M"), **extra,
        })])
        return (rows or []) if mode == "backfill" else []

    if mode == "off":
        return finish("disabled")
    # [INFRA-125] 어느 설정이 빠졌는지 이름만 남긴다. 값은 기록하지 않는다
    missing = [name for name, ok in (
        ("KIS_SUPPLY_MODE", mode in {"shadow", "backfill"}), ("KIS_APP_KEY", key), ("KIS_APP_SECRET", secret),
        ("KIS_SUPPLY_ENV", host), ("KIS_SUPPLY_KRW_MULTIPLIER", unit in set(map(str, _UNITS))),
        ("KIS_SUPPLY_FINAL_AFTER_KST",
         mode != "backfill" or re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", final_after)),
    ) if not ok]
    if missing:
        return finish("configuration_required", missing=missing)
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
    sample = _diverse_sample(exact, attempts)
    # [INFRA-125] 당일 기준을 이미 넘었으면 유효 종가 종목만, 시도하지 않은 종목·빠진 거래일이 적은 종목 순으로 요청한다
    candidates = supply_candidate_order(
        eligible - set(sample), coverage, dates, trade_date, priced, attempts,
        target_short=target_count < required, window_short=selected_count < required,
    )
    if not sample and not candidates:
        return finish("no_missing_rows")
    client = KisClient(session, settings, lock, stopped)
    rows = []
    active_attempt: tuple[str, int] | None = None

    try:
        client.authorize()
        for ticker in [*sample, *candidates]:
            active_attempt = (ticker, client.requests_used)
            wanted = dates if ticker in sample else dates.difference(coverage.get(ticker, ()))
            params = {
                "FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": ticker,
                "FID_INPUT_DATE_1": trade_date.replace("-", ""), "FID_ORG_ADJ_PRC": "", "FID_ETC_CLS_CODE": "",
            }
            tr_cont = ""
            records: list = []
            has_more = False
            for _ in range(2):
                payload, response_headers = client.get(_PATH, "FHPTJ04160001", params, tr_cont)
                if payload.get("rt_cd") != "0":
                    raise _StopCollection("provider_error")
                page = payload.get("output2")
                if not isinstance(page, list):
                    raise _StopCollection("invalid_response")
                records.extend(page)
                parsed = _parse_rows({"output2": records}, ticker, wanted, settings.unit)
                has_more = response_headers.get("tr_cont") in {"M", "F"}
                # 필요한 날짜가 응답에 모두 있으면 금액을 못 쓰더라도 다음 쪽은 도움이 되지 않는다
                if not has_more or _record_days(records) >= wanted:
                    break
                tr_cont = "N"
            compared = [(item, exact[(ticker, item["date"])]) for item in parsed if (ticker, item["date"]) in exact]
            returned = _record_days(records)
            records_by_day = {f"{d[:4]}-{d[4:6]}-{d[6:]}": row for row in records if isinstance(row, dict)
                              and isinstance(d := row.get("stck_bsop_date"), str) and re.fullmatch(r"[0-9]{8}", d)}
            # [INFRA-125] 배율이 1이 아니면 KIS 0 은 단위 미만 금액일 수 있다. 그 투자자의 매수·매도 거래량이 모두 0 일
            # 때만 실제 0 으로 확정한다. [INFRA-132] 거래가 있었으면 순매수 수량×종가로 추정하고, 그것도 못 하는 행은
            # 저장하지 않고 5거래일 커버리지에도 세지 않는다
            resolved_rows = [(row, row if settings.unit == 1 else _resolve_rounded_zeros(
                row, records_by_day.get(row["date"], {}), settings.unit)) for row in parsed]
            usable = [resolved for _, resolved in resolved_rows if resolved]
            recovered = {row["date"] for row in usable}
            # 다른 날짜만 돌아온 경우는 복구가 아니다. 필요한 날짜가 다 왔으면 금액 문제이고, 연속조회가 남았는데
            # 멈췄으면 미확인, 끝까지 없으면 공급자 미반환이다
            outcome = ("recovered" if recovered >= wanted else "unusable_amounts" if returned >= wanted
                       else "page_limit" if has_more else "not_returned")
            events.append(("kis_attempt", ticker, {
                "role": "sample" if ticker in sample else "candidate", "outcome": outcome,
                "base_date": trade_date, "wanted_dates": sorted(wanted), "missing_dates": sorted(wanted - recovered),
                # 응답(연속조회 포함)이 닿은 거래일 범위. 과거 결측일까지 닿는지 shadow 로 확인한다
                "returned_dates": len(returned), "earliest_date": min(returned, default=None),
                "latest_date": max(returned, default=None), "wanted": len(wanted),
                "returned_wanted": len(wanted & returned), "unverified_zero": len(parsed) - len(usable),
                "estimated_small": sum(bool(resolved) and settings.unit != 1
                                       and not _zero_confirmed(row, records_by_day.get(row["date"], {}))
                                       for row, resolved in resolved_rows),
                # 설정 배율과 무관하게 금액 하나라도 0 인 행 수. 배율 1 로 돌린 shadow 에서도 1 이 아닐 때의 손실을 본다
                "zero_amount_rows": sum(not (row["foreign_buy"] and row["inst_buy"]) for row in parsed),
                "zero_volume_confirmed": sum(not (row["foreign_buy"] and row["inst_buy"])
                                             and _zero_confirmed(row, records_by_day.get(row["date"], {}))
                                             for row in parsed),
                "valid_rows": len(usable), "remaining_pages": int(has_more),
                "requests": client.requests_used - active_attempt[1],
                "compared": len(compared), **_compare_amounts(compared, settings.unit),
                **_zero_volume_stats(compared, records_by_day),
            }))
            active_attempt = None
            if ticker not in sample:
                # [INFRA-124] 대조용 sample 은 이미 정확값이 있으므로 보완 행·요약 valid_rows 에 넣지 않는다
                rows.extend(usable)
            if settings.mode == "backfill":
                target_count += int(trade_date in recovered)
                if ticker in priced and recovered >= wanted:
                    selected_count += 1
                if target_count >= required and selected_count >= required:
                    return finish("coverage_met", client.requests_used, rows)
    except _StopCollection as error:
        if active_attempt is not None:
            ticker, started_at_request = active_attempt
            if client.requests_used > started_at_request:
                # 연속조회 도중 실패한 종목도 기록해야 다음 실행이 같은 후보부터 반복하지 않는다.
                events.append(("kis_attempt", ticker, {
                    "reason": str(error), "requests": client.requests_used - started_at_request,
                    "valid_rows": 0, "outcome": "unconfirmed",
                }))
        if error.retry_at:
            events.append(("kis_cooldown", "supply", {"retry_at_epoch": error.retry_at}))
        if str(error) == "authorization_error":
            client.forget_token()
        return finish(str(error), client.requests_used, rows)
    return finish("candidates_exhausted" if rows else "no_valid_rows", client.requests_used, rows)
