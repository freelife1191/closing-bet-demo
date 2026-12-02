#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""[INFRA-132] KIS 읽기 전용 일별 시세. KRX 일괄 조회를 쓸 수 없을 때 쓴다.

지난 거래일의 KIS 일봉(시장 구분 J, 원주가)은 KRX 일별 시세와 같은 값이다. 2026-12-02 대조에서 11-27·11-30·12-01 의
1,970종목이 시가·고가·저가·종가·거래량·거래대금 모두 일치했다. 다른 점은 거래가 없던 날의 모양 하나로, KRX 는
시가·고가·저가를 0 으로 주고 KIS 는 종가로 채운다. 저장할 때 KRX 모양으로 맞춘다.
당일 봉은 저녁까지 계속 바뀐다(12-02 삼성전자 종가: 19:28 에 192,500, 20:05 에 192,000). 당일에 받은 행은
잠정값이고, 다음 실행이 그 날짜를 다시 받아 확정값으로 바꾼다.
"""

from __future__ import annotations

import fcntl
import os
import re
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager

import pandas as pd
import requests

from services.kis_supply import _HOSTS, KisClient, _KisSettings, _StopCollection

_DAILY_PATH = "/uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice"
# 종목 하나의 거부는 건너뛰지만, 공급자가 계속 거부하면 남은 종목을 묻지 않는다
_MAX_PROVIDER_ERRORS = 20
_PRICE_COLUMNS = ["date", "ticker", "open", "high", "low", "close", "volume", "trading_value"]
_BAR_FIELDS = ("stck_oprc", "stck_hgpr", "stck_lwpr", "stck_clpr", "acml_vol", "acml_tr_pbmn")


@contextmanager
def _client(directory: str, stopped: Callable[[], bool]) -> Iterator[KisClient | None]:
    """KIS 게시가 켜져 있으면(KIS_SUPPLY_MODE=backfill, 키 설정) 요청 묶음을 연다. 아니면 None 이다.

    수급 수집과 같은 잠금을 잡는다. 둘은 같은 초당 한도를 쓰므로 함께 돌지 않는다. 잠금을 못 잡으면 BlockingIOError 다.
    """
    key, secret = (os.getenv(name, "").strip() for name in ("KIS_APP_KEY", "KIS_APP_SECRET"))
    host = _HOSTS.get(os.getenv("KIS_SUPPLY_ENV", "real").strip().lower())
    if os.getenv("KIS_SUPPLY_MODE", "off").strip().lower() != "backfill" or not (key and secret and host):
        yield None
        return
    with open(os.path.join(directory, "kis_supply.lock"), "a+", encoding="utf-8") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        with requests.Session() as session:
            session.trust_env = False
            yield KisClient(session, _KisSettings("backfill", host, key, secret, 1), lock, stopped)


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
) -> tuple[pd.DataFrame, str]:
    """start~end(YYYY-MM-DD)의 종목별 일봉을 daily_prices.csv 열로 돌려준다. 둘째 값은 종료 사유다(정상은 ok).

    중간에 멈춰도 그때까지 받은 행을 함께 돌려준다. 쓸지는 호출자가 수집 범위를 보고 정한다.
    """
    # shortcut: 종목당 요청 한 번(응답 최대 100거래일)이다. 구간이 그보다 길면 앞쪽 날짜가 빠진다.
    # 지금 호출자의 최장 구간은 90일(약 62거래일)이다. 더 긴 구간이 필요해지면 구간을 나눠 묻는다.
    rows: list[list] = []
    reason = "ok"
    try:
        with _client(directory, stopped) as client:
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

