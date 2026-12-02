#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""[INFRA-132] KIS 읽기 전용 시세. KRX 일괄 조회를 쓸 수 없을 때의 일별 시세와 Market Gate 의 ETF 시세를 맡는다.

KIS 일봉(시장 구분 J, 원주가)은 KRX 일별 시세와 같은 값이다. 2026-12-02 대조에서 확정된 거래일의 시가·고가·저가·
종가·거래량·거래대금이 모두 일치했다. 다른 점은 거래가 없던 날의 모양 하나로, KRX 는 시가·고가·저가를 0 으로 주고
KIS 는 종가로 채운다. 저장할 때 KRX 모양으로 맞춘다.
"""

from __future__ import annotations

import fcntl
import logging
import os
import re
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager

import pandas as pd
import requests

from services.kis_supply import _HOSTS, KisClient, _KisSettings, _StopCollection

logger = logging.getLogger(__name__)

_DAILY_PATH = "/uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice"
_QUOTES_PATH = "/uapi/domestic-stock/v1/quotations/intstock-multprice"
_QUOTES_PER_REQUEST = 30
# 종목 하나의 거부는 건너뛰지만, 공급자가 계속 거부하면 남은 종목을 묻지 않는다
_MAX_PROVIDER_ERRORS = 20
_PRICE_COLUMNS = ["date", "ticker", "open", "high", "low", "close", "volume", "trading_value"]
_BAR_FIELDS = ("stck_oprc", "stck_hgpr", "stck_lwpr", "stck_clpr", "acml_vol", "acml_tr_pbmn")


@contextmanager
def _client(directory: str, stopped: Callable[[], bool], *, exclusive: bool) -> Iterator[KisClient | None]:
    """KIS 게시가 켜져 있으면(KIS_SUPPLY_MODE=backfill, 키 설정) 요청 묶음을 연다. 아니면 None 이다.

    대량 수집(exclusive)은 수급 수집과 같은 잠금을 잡는다. 둘은 같은 초당 한도를 쓰므로 함께 돌지 않는다.
    잠금을 못 잡으면 BlockingIOError 다. exclusive 가 아닌 한두 건짜리 조회는 대량 수집과 함께 돈다. 캐시된 토큰이
    있으면 잠금을 건드리지 않고, 토큰을 발급해야 할 때만 잠금을 잡는다(못 잡으면 발급하지 않는다).
    """
    key, secret = (os.getenv(name, "").strip() for name in ("KIS_APP_KEY", "KIS_APP_SECRET"))
    host = _HOSTS.get(os.getenv("KIS_SUPPLY_ENV", "real").strip().lower())
    if os.getenv("KIS_SUPPLY_MODE", "off").strip().lower() != "backfill" or not (key and secret and host):
        yield None
        return
    with open(os.path.join(directory, "kis_supply.lock"), "a+", encoding="utf-8") as lock, \
            requests.Session() as session:
        session.trust_env = False
        client = KisClient(session, _KisSettings("backfill", host, key, secret, 1), None, stopped)
        if exclusive or client.cached_token() is None:
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                client.lock = lock
            except BlockingIOError:
                if exclusive:
                    raise
        yield client


def _daily_rows(records: object, ticker: str, start: str, end: str) -> list[list]:
    rows = []
    for record in records if isinstance(records, list) else ():
        raw = record.get("stck_bsop_date") if isinstance(record, dict) else None
        if not isinstance(raw, str) or not re.fullmatch(r"[0-9]{8}", raw):
            continue
        day = f"{raw[:4]}-{raw[4:6]}-{raw[6:]}"
        values = [str(record.get(field, "")).strip() for field in _BAR_FIELDS]
        if not start <= day <= end or not all(re.fullmatch(r"[0-9]{1,18}", value) for value in values):
            continue
        open_, high, low, close, volume, value = map(int, values)
        if close <= 0:
            continue
        if volume == 0:
            open_ = high = low = 0
        rows.append([day, ticker, open_, high, low, close, volume, value])
    return rows


def fetch_daily_prices(
    directory: str, tickers: Iterable[str], start: str, end: str, stopped: Callable[[], bool],
    *, exclusive: bool = True,
) -> tuple[pd.DataFrame, str]:
    """start~end(YYYY-MM-DD)의 종목별 일봉을 daily_prices.csv 열로 돌려준다. 둘째 값은 종료 사유다(정상은 ok).

    중간에 멈춰도 그때까지 받은 행을 함께 돌려준다. 쓸지는 호출자가 수집 범위를 보고 정한다.
    """
    # shortcut: 종목당 요청 한 번(응답 최대 100거래일)이다. 구간이 그보다 길면 앞쪽 날짜가 빠진다.
    # 지금 호출자의 최장 구간은 90일(약 62거래일)이다. 더 긴 구간이 필요해지면 구간을 나눠 묻는다.
    rows: list[list] = []
    reason = "ok"
    try:
        with _client(directory, stopped, exclusive=exclusive) as client:
            if client is None:
                return pd.DataFrame(columns=_PRICE_COLUMNS), "not_configured"
            try:
                client.authorize()
                errors = 0
                for ticker in sorted(set(tickers)):
                    payload, _ = client.get(_DAILY_PATH, "FHKST03010100", {
                        "FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": ticker,
                        "FID_INPUT_DATE_1": start.replace("-", ""), "FID_INPUT_DATE_2": end.replace("-", ""),
                        "FID_PERIOD_DIV_CODE": "D", "FID_ORG_ADJ_PRC": "1",
                    })
                    if payload.get("rt_cd") != "0":
                        errors += 1
                        if errors > _MAX_PROVIDER_ERRORS:
                            raise _StopCollection("provider_error")
                        continue
                    rows.extend(_daily_rows(payload.get("output2"), ticker, start, end))
            except _StopCollection as error:
                reason = str(error)
                if reason == "authorization_error":
                    client.forget_token()
    except BlockingIOError:
        reason = "collector_busy"
    except OSError:
        reason = "collector_lock_error"
    return pd.DataFrame(rows, columns=_PRICE_COLUMNS), reason


def fetch_change_pcts(directory: str, tickers: Iterable[str]) -> dict[str, float] | None:
    """오늘 거래된 종목의 전일 대비 등락률(%). 한 요청에 30종목이다. KIS 를 쓸 수 없거나 한 종목도 받기 전에
    실패했으면 None 이고, KIS 가 답했으면 사전이다(받지 못한 종목은 사전에 없다).

    오늘 거래량이 0 인 종목은 넣지 않는다. 장 시작 전에는 등락률이 오늘 값이 아니고(0 이거나 전일 값),
    0 을 그대로 쓰면 「변동 없음」으로 읽힌다. 호출자는 빠진 종목을 결측으로 다룬다. 장 시작 전에는 빈 사전이 된다.
    """
    wanted = list(dict.fromkeys(tickers))
    result: dict[str, float] = {}
    answered = False
    try:
        with _client(directory, lambda: False, exclusive=False) as client:
            if client is None:
                return None
            try:
                client.authorize()
                for offset in range(0, len(wanted), _QUOTES_PER_REQUEST):
                    chunk = wanted[offset:offset + _QUOTES_PER_REQUEST]
                    params = {}
                    for index, ticker in enumerate(chunk, start=1):
                        params[f"FID_COND_MRKT_DIV_CODE_{index}"] = "J"
                        params[f"FID_INPUT_ISCD_{index}"] = ticker
                    payload, _ = client.get(_QUOTES_PATH, "FHKST11300006", params)
                    if payload.get("rt_cd") != "0" or not isinstance(payload.get("output"), list):
                        raise _StopCollection("provider_error")
                    answered = True
                    for row in payload["output"]:
                        ticker, price, volume, change = (
                            str(row.get(key, "")).strip() if isinstance(row, dict) else ""
                            for key in ("inter_shrn_iscd", "inter2_prpr", "acml_vol", "prdy_ctrt"))
                        if ticker in chunk and all(re.fullmatch(r"[0-9]{1,18}", value) and int(value) > 0
                                                   for value in (price, volume)) \
                                and re.fullmatch(r"[+-]?[0-9]{1,4}(\.[0-9]{1,4})?", change):
                            result[ticker] = float(change)
            except _StopCollection as error:
                logger.warning("KIS 시세 조회 중단: %s (받은 종목 %d/%d)", error, len(result), len(wanted))
                if str(error) == "authorization_error":
                    client.forget_token()
    except OSError as error:
        logger.warning("KIS 시세 조회 준비 실패: %s", type(error).__name__)
    return result if answered else None
