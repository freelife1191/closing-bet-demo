#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Paper Trading 가격 수집 유틸리티

서비스 본체에서 네트워크별 수집 로직을 분리해 가독성과 테스트 용이성을 높인다.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from datetime import datetime, timedelta
from typing import Any, Dict, Optional

import pandas as pd

from engine.ticker_utils import normalize_ticker


_normalize_ticker = normalize_ticker
_TOSS_OPENAPI_URL = "https://openapi.tossinvest.com"
_TOSS_TOKEN: tuple[str, float] | None = None
_TOSS_TOKEN_LOCK = threading.Lock()


def _is_normalized_unique_ticker_list(tickers: list[str]) -> bool:
    seen: set[str] = set()
    for ticker in tickers:
        if not isinstance(ticker, str) or not ticker or normalize_ticker(ticker) != ticker:
            return False
        if ticker in seen:
            return False
        seen.add(ticker)
    return True


def _normalize_unique_tickers(tickers: list[str]) -> list[str]:
    if not tickers:
        return []
    if _is_normalized_unique_ticker_list(tickers):
        return list(tickers)

    seen: set[str] = set()
    normalized: list[str] = []
    for ticker in tickers:
        ticker_str = _normalize_ticker(ticker)
        if not ticker_str:
            continue
        if ticker_str in seen:
            continue
        seen.add(ticker_str)
        normalized.append(ticker_str)
    return normalized


def _extract_close_series(df: pd.DataFrame) -> pd.Series | pd.DataFrame:
    """yfinance 다운로드 결과에서 종가 시계열을 안정적으로 추출한다."""
    try:
        return df["Close"]
    except KeyError:
        if isinstance(df.columns, pd.MultiIndex) and "Close" in df.columns.get_level_values(0):
            return df.xs("Close", axis=1, level=0, drop_level=True)
        return df


def _extract_krx_close_map(df: pd.DataFrame) -> Dict[str, int]:
    """pykrx 일자별 전종목 DataFrame에서 ticker -> 종가 맵을 추출한다."""
    if df.empty or "종가" not in df.columns:
        return {}

    close_map: Dict[str, int] = {}
    for index_value, close_price in df["종가"].items():
        ticker = _normalize_ticker(index_value)
        if not ticker:
            continue
        try:
            close_int = int(float(close_price))
        except (TypeError, ValueError):
            continue
        if close_int > 0:
            close_map[ticker] = close_int
    return close_map


def _normalize_positive_float(value: Any, *, default: float, minimum: float) -> float:
    """실수 설정값을 안전하게 정규화한다."""
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        parsed = float(default)
    return max(float(minimum), parsed)


def _compute_retry_delay_seconds(
    *,
    attempt_index: int,
    base_delay_sec: float,
    max_delay_sec: float,
) -> float:
    """지수 백오프 지연 시간을 계산한다."""
    base = _normalize_positive_float(base_delay_sec, default=1.0, minimum=0.1)
    max_delay = _normalize_positive_float(max_delay_sec, default=8.0, minimum=base)
    delay = base * (2 ** max(0, int(attempt_index)))
    return min(max_delay, delay)


def _fetch_pykrx_batch_close_map(
    *,
    pykrx_stock: Any,
    date_str: str,
    logger: Any | None,
) -> Dict[str, int]:
    """pykrx 전종목 배치 API를 사용해 종가 맵을 가져온다."""
    if not hasattr(pykrx_stock, "get_market_ohlcv_by_ticker"):
        return {}

    try:
        batch_df = pykrx_stock.get_market_ohlcv_by_ticker(date_str, market="ALL")
    except TypeError:
        batch_df = pykrx_stock.get_market_ohlcv_by_ticker(date_str)
    except Exception as error:
        if logger is not None:
            logger.debug(f"pykrx batch 가격 조회 실패 ({date_str}): {error}")
        return {}

    return _extract_krx_close_map(batch_df if isinstance(batch_df, pd.DataFrame) else pd.DataFrame())


def _toss_access_token(session: Any, timeout_sec: float, logger: Any, *, renew: bool = False) -> str | None:
    """[INFRA-129] Toss 증권 공식 Open API 토큰. 자격 증명이 없거나 발급이 거부되면 None 이다.

    클라이언트당 유효한 토큰은 하나뿐이라 다시 발급하면 앞의 토큰이 폐기된다(공식 문서).
    shortcut: 프로세스 안 캐시, 가격 동기화를 스케줄러 리더 밖의 워커도 돌리게 되면 공유 저장소로 옮긴다
    """
    global _TOSS_TOKEN
    with _TOSS_TOKEN_LOCK:
        if not renew and _TOSS_TOKEN and time.monotonic() < _TOSS_TOKEN[1]:
            return _TOSS_TOKEN[0]
        _TOSS_TOKEN = None
        client_id, client_secret = (os.getenv(name, "").strip() for name in ("TOSS_CLIENT_ID", "TOSS_CLIENT_SECRET"))
        if not client_id or not client_secret:
            logger.debug("Toss Open API 자격 증명이 없어 Toss 시세를 건너뜁니다.")
            return None
        try:
            response = session.post(f"{_TOSS_OPENAPI_URL}/oauth2/token", timeout=timeout_sec, data={
                "grant_type": "client_credentials", "client_id": client_id, "client_secret": client_secret,
            })
            payload = response.json() if response.status_code == 200 else {}
            token, ttl = payload.get("access_token"), float(payload.get("expires_in", 0))
        except Exception as error:
            # 요청 예외에는 본문·자격 증명이 실릴 수 있어 종류만 남긴다
            logger.warning(f"Toss Open API 토큰 발급 실패: {type(error).__name__}")
            return None
        if not isinstance(token, str) or not token or ttl <= 0:
            # 403 은 허용 IP 미등록일 때 온다. 응답 본문은 기록하지 않는다
            logger.warning(f"Toss Open API 토큰 발급 거부: HTTP {response.status_code}")
            return None
        _TOSS_TOKEN = (token, time.monotonic() + max(0.0, ttl - 60))
        return token


def fetch_prices_toss(
    *,
    session: Any,
    tickers: list[str],
    chunk_size: int,
    retry_count: int,
    request_timeout_sec: float,
    retry_base_delay_sec: float,
    retry_max_delay_sec: float,
    logger: Any,
) -> Dict[str, int]:
    """Toss 증권 공식 Open API 에서 여러 종목의 현재가를 한 번에 조회한다(호출당 최대 200종목).

    [INFRA-129] 비공식 wts-info-api 는 2026-11-04 부터 모든 요청을 invalid-client-state 로 거부한다.
    """
    if not tickers:
        return {}

    normalized_tickers = _normalize_unique_tickers(tickers)
    if not normalized_tickers:
        return {}

    normalized_timeout_sec = _normalize_positive_float(
        request_timeout_sec,
        default=8.0,
        minimum=1.0,
    )
    normalized_retry_count = max(1, int(retry_count))
    token = _toss_access_token(session, normalized_timeout_sec, logger)
    if not token:
        return {}
    wanted = set(normalized_tickers)
    reissued = False

    prices: Dict[str, int] = {}
    for i in range(0, len(normalized_tickers), chunk_size):
        url = f"{_TOSS_OPENAPI_URL}/api/v1/prices?symbols={','.join(normalized_tickers[i : i + chunk_size])}"

        for attempt in range(normalized_retry_count):
            try:
                response = session.get(url, headers={"Authorization": f"Bearer {token}"}, timeout=normalized_timeout_sec)
                if response.status_code == 200:
                    for item in response.json().get("result", []):
                        try:
                            symbol, price = item.get("symbol"), int(float(item.get("lastPrice")))
                        except (AttributeError, TypeError, ValueError, OverflowError):
                            continue
                        if symbol in wanted and price > 0:
                            prices[symbol] = price
                    break

                if response.status_code == 401 and not reissued:
                    # 다른 프로세스가 토큰을 다시 발급해 이 토큰이 폐기됐을 수 있다. 실행당 한 번만 다시 받는다
                    reissued = True
                    token = _toss_access_token(session, normalized_timeout_sec, logger, renew=True)
                    if not token:
                        return prices
                    continue

                if response.status_code == 429:
                    wait_seconds = _compute_retry_delay_seconds(
                        attempt_index=attempt,
                        base_delay_sec=retry_base_delay_sec,
                        max_delay_sec=retry_max_delay_sec,
                    )
                    logger.warning(f"Toss API Rate Limit. Waiting {wait_seconds}s...")
                    time.sleep(wait_seconds)
                    continue

                if 500 <= response.status_code < 600:
                    if attempt < normalized_retry_count - 1:
                        wait_seconds = _compute_retry_delay_seconds(
                            attempt_index=attempt,
                            base_delay_sec=retry_base_delay_sec,
                            max_delay_sec=retry_max_delay_sec,
                        )
                        logger.warning(
                            f"Toss API returned {response.status_code}. "
                            f"Retrying in {wait_seconds}s..."
                        )
                        time.sleep(wait_seconds)
                        continue
                    logger.warning(f"Toss API returned {response.status_code} after retries")
                    break

                logger.warning(f"Toss API returned {response.status_code}")
                if 400 <= response.status_code < 500:
                    # 인증·권한 거부는 다음 묶음도 같은 결과다
                    if response.status_code in (401, 403):
                        return prices
                    break
            except Exception as error:
                if attempt < normalized_retry_count - 1:
                    wait_seconds = _compute_retry_delay_seconds(
                        attempt_index=attempt,
                        base_delay_sec=retry_base_delay_sec,
                        max_delay_sec=retry_max_delay_sec,
                    )
                    time.sleep(wait_seconds)
                    logger.warning(
                        f"Toss API Retry {attempt + 1}/{normalized_retry_count} failed "
                        f"(timeout={normalized_timeout_sec}s, next_wait={wait_seconds}s): {type(error).__name__}"
                    )
                else:
                    logger.error(f"Toss API Error after retries: {type(error).__name__}")

    return prices


def fetch_prices_naver(
    *,
    session: Any,
    tickers: list[str],
    throttle_sec: float,
    logger: Any,
) -> Dict[str, int]:
    """Naver API에서 개별 종목 가격을 조회한다."""
    if not tickers:
        return {}

    normalized_tickers = _normalize_unique_tickers(tickers)
    if not normalized_tickers:
        return {}

    from requests.exceptions import ConnectionError as RequestsConnectionError

    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
        "Referer": "https://m.stock.naver.com/",
    }

    prices: Dict[str, int] = {}
    for idx, ticker in enumerate(normalized_tickers):
        if idx > 0 and throttle_sec > 0:
            time.sleep(throttle_sec)
        try:
            url = f"https://m.stock.naver.com/api/stock/{ticker}/basic"
            response = session.get(url, headers=headers, timeout=5)
            if response.status_code != 200:
                continue

            data = response.json()
            close_price = data.get("closePrice")
            if close_price:
                prices[ticker] = int(str(close_price).replace(",", ""))
        except RequestsConnectionError as error:
            remaining = len(normalized_tickers) - idx
            logger.warning(
                "Naver API 네트워크 오류 (DNS/연결 실패). "
                f"나머지 {remaining}개 종목 건너뜀: {error}"
            )
            break
        except Exception as error:
            logger.error(f"Naver API Error for {ticker}: {error}")

    return prices


def fetch_prices_yfinance(
    *,
    yf_module: Any,
    tickers: list[str],
    logger: Any,
) -> Dict[str, int]:
    """yfinance에서 종가를 조회한다."""
    if not tickers or yf_module is None or not hasattr(yf_module, "download"):
        return {}

    normalized_tickers = _normalize_unique_tickers(tickers)
    if not normalized_tickers:
        return {}

    yf_tickers = [f"{ticker}.KS" for ticker in normalized_tickers]
    yf_logger = logging.getLogger("yfinance")
    original_level = yf_logger.level
    yf_logger.setLevel(logging.CRITICAL)
    try:
        df = yf_module.download(yf_tickers, period="1d", progress=False, threads=False)
    except Exception as error:
        logger.error(f"PaperTrading YF Error: {error}")
        return {}
    finally:
        yf_logger.setLevel(original_level)

    if df.empty:
        return {}

    closes = _extract_close_series(df)

    prices: Dict[str, int] = {}
    for ticker in normalized_tickers:
        symbol = f"{ticker}.KS"
        value: Optional[float] = None
        try:
            if isinstance(closes, pd.Series):
                value = closes.iloc[-1]
            elif symbol in closes.columns:
                value = closes[symbol].dropna().iloc[-1]
            if value is not None:
                prices[ticker] = int(float(value))
        except Exception:
            continue

    return prices


def fetch_prices_pykrx(
    *,
    pykrx_stock: Any,
    tickers: list[str],
    logger: Any | None = None,
) -> Dict[str, int]:
    """pykrx에서 종가를 조회한다."""
    if not pykrx_stock or not tickers:
        return {}

    normalized_tickers = _normalize_unique_tickers(tickers)
    if not normalized_tickers:
        return {}

    now = datetime.now()
    today_str = now.strftime("%Y%m%d")
    yesterday_str = (now - timedelta(days=1)).strftime("%Y%m%d")

    today_close_map = _fetch_pykrx_batch_close_map(
        pykrx_stock=pykrx_stock,
        date_str=today_str,
        logger=logger,
    )
    prices: Dict[str, int] = {
        ticker: today_close_map[ticker]
        for ticker in normalized_tickers
        if ticker in today_close_map
    }

    missing_tickers = [ticker for ticker in normalized_tickers if ticker not in prices]
    if missing_tickers:
        yesterday_close_map = _fetch_pykrx_batch_close_map(
            pykrx_stock=pykrx_stock,
            date_str=yesterday_str,
            logger=logger,
        )
        for ticker in missing_tickers:
            close_price = yesterday_close_map.get(ticker)
            if close_price is not None and close_price > 0:
                prices[ticker] = close_price

    if prices:
        return prices

    prices: Dict[str, int] = {}
    for ticker in normalized_tickers:
        try:
            df = pykrx_stock.get_market_ohlcv(today_str, today_str, ticker)
            if df.empty or "종가" not in df.columns:
                df = pykrx_stock.get_market_ohlcv(yesterday_str, yesterday_str, ticker)
            if not df.empty and "종가" in df.columns:
                close_price = df["종가"].iloc[-1]
                if close_price > 0:
                    prices[ticker] = int(close_price)
        except Exception as error:
            if logger is not None:
                logger.debug(f"pykrx 가격 조회 실패 ({ticker}): {error}")
            continue

    return prices
