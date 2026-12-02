#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Engine - Toss Securities Collector (토스증권 데이터 수집기)
"""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime
from typing import Any

import requests

from engine import toss_openapi
from engine.http_retry import retry_after_seconds
from engine.toss_collector_numeric_helpers import compute_change, compute_change_pct
from engine.toss_collector_parsers import parse_financials, parse_investor_trend


logger = logging.getLogger(__name__)
# 2026-12-01 운영 진단에서 관측한 400 오류 코드. 지금은 쓰지 않는 비공식 API(wts-info-api)가 주던 값이며,
# 공식 Open API 가 같은 코드를 주면 종목 자료 없음과 구분해 남긴다
CLIENT_STATE_REJECTED_CODE = "invalid-client-state"
_PROVIDER_CODE = re.compile(r"[A-Za-z0-9_.-]{1,32}")


def _provider_error(response: Any) -> tuple[str | None, list[str]]:
    """오류 본문에서 코드 형식인 값과 키 경로만 꺼낸다. 본문 원문·메시지·다른 값은 남기지 않는다.

    키 경로는 실제 400 본문의 구조가 확인되지 않아([INFRA-123]) 코드 위치를 다음 실패에서 확인하려고 남긴다.
    """
    try:
        payload = response.json()
    except Exception:
        return None, []
    if not isinstance(payload, dict):
        return None, []
    error = payload.get("error")
    nested = error if isinstance(error, dict) else {}
    keys = [str(key) for key in payload] + [f"error.{key}" for key in nested]
    keys = sorted(key for key in keys if _PROVIDER_CODE.fullmatch(key))[:12]
    for value in (nested.get("errorCode"), nested.get("code"), payload.get("errorCode"), payload.get("code")):
        if isinstance(value, str) and _PROVIDER_CODE.fullmatch(value):
            return value, keys
    return None, keys


def _number(value: Any) -> float:
    """공식 API 의 decimal 문자열. 비었거나 숫자가 아니면 0 이다."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


class TossCollector:
    """Toss 증권 공식 Open API 를 통한 주식 상세 정보 수집기([INFRA-130]).

    공식 API 에는 투자지표(PER·PBR 등)·재무·안정성·업종·종목별 거래대금이 없다. 그 값은 요청하지 않고
    비워 두며 0 으로 지어내지 않는다.

    거래량과 투자자별 수량은 KRX 와 넥스트레이드(NXT)를 합친 값이다. NXT 에서도 거래되는 종목은 KRX 단독
    집계(pykrx)보다 크다. 2026-12-02 대조에서 NXT 미지원 종목은 거래량이 KRX 와 같았고 지원 종목은 1.1~1.5배였다.
    """

    MAX_RETRY_WAIT_SECONDS = 3
    PRICE_CHUNK_SIZE = 200
    # 52주 고저를 보려고 읽는 일봉 수. 한 번에 200개까지라 두 번 요청한다
    YEAR_BARS = 250

    def __init__(self, config=None):
        self.config = config
        self.session = requests.Session()
        self._retry_deadline = 0.0
        self.last_request_outcome = "no_data"
        self.last_http_status: int | None = None
        self.last_provider_code: str | None = None
        self.last_provider_keys: list[str] = []

    @property
    def cooling_down(self) -> bool:
        return time.monotonic() < self._retry_deadline

    @property
    def cooldown_remaining(self) -> float:
        return max(0.0, self._retry_deadline - time.monotonic())

    def _request(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """공식 API GET (재시도 포함). 실패 종류는 last_request_outcome 에 남긴다."""
        max_retries = 3
        retry_delay = 1

        self.last_request_outcome = "provider_error"
        self.last_http_status = None
        self.last_provider_code = None
        self.last_provider_keys = []
        if self.cooling_down:
            self.last_request_outcome = "cooldown"
            return None

        for attempt in range(max_retries):
            self.last_http_status = None
            try:
                response = toss_openapi.request(self.session, path, params, timeout=10)
                if response is None:
                    # 자격 증명이 없거나 토큰 발급이 거부됐다. 다시 시도해도 같고, 공급자 장애와는 다르다
                    self.last_request_outcome = "not_configured"
                    logger.debug("토스증권 Open API 토큰이 없어 요청하지 않았습니다.")
                    return None

                self.last_http_status = response.status_code
                if response.status_code == 200:
                    try:
                        payload = response.json()
                    except ValueError:
                        self.last_request_outcome = "parse_error"
                        logger.warning("토스증권 JSON 파싱 실패")
                        return None
                    self.last_request_outcome = "ok"
                    return payload

                if response.status_code == 429:
                    wait = retry_after_seconds(response.headers.get("Retry-After"), attempt + 1)
                    if wait > self.MAX_RETRY_WAIT_SECONDS or attempt == max_retries - 1:
                        self.last_request_outcome = "cooldown"
                        self._retry_deadline = time.monotonic() + max(wait, self.MAX_RETRY_WAIT_SECONDS)
                        logger.warning("토스증권 요청 제한: %.1f초 후 재개", wait)
                        return None
                    time.sleep(wait)
                    continue

                if response.status_code in (400, 404):
                    self.last_request_outcome = "no_data" if response.status_code == 404 else "http_400"
                if response.status_code == 400:
                    self.last_provider_code, self.last_provider_keys = _provider_error(response)
                    if self.last_provider_code == CLIENT_STATE_REJECTED_CODE:
                        # [INFRA-124] 종목 자료 없음이 아니라 공급자가 요청 클라이언트를 거부한 것이다
                        self.last_request_outcome = "client_state_rejected"
                if response.status_code not in [404, 400]:
                    logger.warning("토스증권 API 상태 오류: HTTP %s", response.status_code)
                else:
                    logger.debug("토스증권 API 요청 결과: HTTP %s", response.status_code)
                return None
            except Exception as e:
                if attempt < max_retries - 1:
                    time.sleep(retry_delay * (attempt + 1))
                    continue
                logger.error("토스증권 API 최종 실패: %s", type(e).__name__)
                return None

        return None

    def _result(self, path: str, params: dict[str, Any] | None = None) -> Any:
        return self._fetch(path, params)[0]

    def _fetch(self, path: str, params: dict[str, Any] | None = None) -> tuple[Any, str]:
        """(result, 결과 분류). 인스턴스를 여러 스레드가 함께 쓰므로(investor_trend_5day_service) 호출자는
        last_request_outcome 을 다시 읽지 않고 여기서 받은 분류로 판정한다."""
        payload = self._request(path, params)
        outcome = "ok" if payload is not None else self.last_request_outcome
        return (payload.get("result") if isinstance(payload, dict) else None), outcome

    def _daily_bars(self, code: str, count: int, *, adjusted: bool = True) -> list[dict[str, Any]]:
        """최신순 일봉. 한 번에 200개까지라 모자라면 nextBefore 로 한 번 더 읽는다. 요청이 실패하면 빈 목록이다."""
        bars: list[dict[str, Any]] = []
        params: dict[str, Any] = {"symbol": code, "interval": "1d", "count": min(count, 200)}
        if not adjusted:
            params["adjusted"] = "false"
        while len(bars) < count:
            result, outcome = self._fetch("/api/v1/candles", params)
            if outcome != "ok":
                return []
            page = result.get("candles") if isinstance(result, dict) else None
            if not isinstance(page, list) or not page:
                break
            bars.extend(bar for bar in page if isinstance(bar, dict))
            if not result.get("nextBefore"):
                break
            params = {**params, "count": min(count - len(bars), 200), "before": result["nextBefore"]}
        return bars[:count]

    def get_stock_info(self, code: str) -> dict[str, Any] | None:
        """기본 종목 정보 (종목명, 시장, 발행주식수). 공식 API 는 업종과 로고를 주지 않는다."""
        result = self._result("/api/v1/stocks", {"symbols": code})
        item = next((entry for entry in result if isinstance(entry, dict) and entry.get("symbol") == code), None) \
            if isinstance(result, list) else None
        if not item:
            return None
        market = str(item.get("market") or "UNKNOWN")
        return {
            "code": code,
            "name": item.get("name", ""),
            "market": market,
            "market_code": market,
            "sector": "",
            "logo_url": "",
            "shares_outstanding": _number(item.get("sharesOutstanding")),
        }

    def get_price_details(self, code: str, shares_outstanding: float = 0.0) -> dict[str, Any] | None:
        """가격 상세 (현재가, 전일 종가, 당일 시고저·거래량, 52주 범위).

        거래대금은 공식 API 에 없어 당일 일봉의 거래량 × (고가+저가+종가)/3 으로 추정하고
        trading_value_estimated 로 표시한다. 거래량이 KRX+NXT 합계라 추정 거래대금도 KRX 단독 값보다 크다.
        시가총액은 발행주식수 × 현재가다.
        """
        result = self._result("/api/v1/prices", {"symbols": code})
        item = next((entry for entry in result if isinstance(entry, dict) and entry.get("symbol") == code), None) \
            if isinstance(result, list) else None
        current = _number(item.get("lastPrice")) if item else 0.0
        if current <= 0:
            return None
        bars = self._daily_bars(code, self.YEAR_BARS)
        latest_day = str(bars[0].get("timestamp"))[:10] if bars else ""
        # 시세가 최신 일봉보다 뒤 날짜면 오늘 일봉이 아직 없다(첫 체결 전). 그 일봉이 전일이고 당일 시고저는 모른다
        today = bars[0] if bars and latest_day >= str(item.get("timestamp") or "")[:10] else None
        previous = bars[1 if today else 0] if len(bars) > (1 if today else 0) else None
        prev_close = _number(previous.get("closePrice")) if previous else 0.0
        if prev_close <= 0:
            # 전일 종가를 모르면 등락을 0 으로 내보내게 된다. 가격 상세 전체를 결측으로 둔다
            return None
        highs = [value for value in (_number(bar.get("highPrice")) for bar in bars) if value > 0]
        lows = [value for value in (_number(bar.get("lowPrice")) for bar in bars) if value > 0]
        details = {
            "current": int(current),
            "prev_close": int(prev_close),
            "high_52w": int(max(highs, default=0)),
            "low_52w": int(min(lows, default=0)),
            "market_cap": int(shares_outstanding * current),
            "change": compute_change(current, prev_close),
            "change_pct": compute_change_pct(current, prev_close),
        }
        if today:
            high, low, close = (_number(today.get(key)) for key in ("highPrice", "lowPrice", "closePrice"))
            volume = _number(today.get("volume"))
            details.update(
                session_date=latest_day, open=int(_number(today.get("openPrice"))), high=int(high), low=int(low),
                volume=int(volume), trading_value=int(volume * (high + low + close) / 3), trading_value_estimated=True,
            )
        return details

    def get_prices_batch(self, codes: list[str]) -> dict[str, dict[str, Any]]:
        """여러 종목의 현재가 (호출당 200종목).

        공식 API 의 묶음 조회는 현재가만 준다. 거래량·거래대금·등락률은 넣지 않는다(0 으로 채우면
        실제 0 과 구분되지 않는다). 그 값이 필요한 호출자는 KRX 값을 그대로 쓴다.
        Returns:
            Dict[code, {"current": 현재가}]
        """
        results: dict[str, dict[str, Any]] = {}
        wanted = set(codes)
        for i in range(0, len(codes), self.PRICE_CHUNK_SIZE):
            result = self._result("/api/v1/prices", {"symbols": ",".join(codes[i : i + self.PRICE_CHUNK_SIZE])})
            for item in result if isinstance(result, list) else []:
                price = _number(item.get("lastPrice")) if isinstance(item, dict) else 0.0
                if price > 0 and item.get("symbol") in wanted:
                    results[item["symbol"]] = {"current": int(price)}
        return results

    def get_investment_indicators(self, code: str) -> dict[str, Any] | None:
        """투자 지표 (PER, PBR, ROE 등). 공식 API 에 없어 요청하지 않는다."""
        return None

    def get_investor_trend(self, code: str, days: int = 5) -> dict[str, Any] | None:
        """투자자 동향 (개인, 외국인, 기관). 순매수 수량에 그날 종가를 곱한 금액이다.

        공식 API 는 수량만 주므로 그날 실제 종가(수정주가 미적용)를 일봉에서 읽는다. 수량은 KRX+NXT 합계이고
        당일 기록은 저녁에 확정되기 전까지 잠정치다.
        """
        result, outcome = self._fetch(f"/api/v1/stocks/{code}/investor-trading", {"count": days})
        if outcome != "ok":
            return None
        records = result.get("records") if isinstance(result, dict) else None
        if not isinstance(records, list) or not records:
            self.last_request_outcome = "no_data" if records == [] else "parse_error"
            return None
        closes = {str(bar.get("timestamp"))[:10]: bar.get("closePrice")
                  for bar in self._daily_bars(code, days, adjusted=False)}
        if not closes:
            # 일봉 요청이 실패했거나 비었다. 종가 없이 금액을 만들 수 없다(분류는 그 요청이 남긴 값이다)
            return None

        def net(record: dict[str, Any], investor: str) -> Any:
            side = record.get(investor)
            return side.get("netBuyVolume") if isinstance(side, dict) else None

        rows = [{
            "baseDate": record.get("date"),
            "close": closes.get(str(record.get("date"))[:10], 0),
            "netForeignerBuyVolume": net(record, "foreigner"),
            "netInstitutionBuyVolume": net(record, "institution"),
            "netIndividualsBuyVolume": net(record, "individual"),
        } for record in records if isinstance(record, dict)]
        try:
            parsed = parse_investor_trend({"result": {"body": rows}}, days)
        except (TypeError, ValueError, OverflowError):
            parsed = None
            logger.warning("토스증권 투자자 동향 파싱 실패")
        self.last_request_outcome = "ok" if parsed is not None else "parse_error"
        return parsed

    def get_financials(self, code: str) -> dict[str, Any]:
        """재무 정보 (매출, 영업이익, 순이익). 공식 API 에 없어 요청하지 않고 빈 구조를 준다."""
        return parse_financials(None, None)

    def get_stability(self, code: str) -> dict[str, Any] | None:
        """안정성 지표 (부채비율 등). 공식 API 에 없어 요청하지 않는다."""
        return None

    def get_full_stock_detail(self, code: str) -> dict[str, Any]:
        """
        종목의 상세 정보를 한번에 수집. 지표·재무·안정성은 공식 API 에 없어 비어 있다
        """
        result = {
            "code": code,
            "name": "",
            "market": "UNKNOWN",
            "fetched_at": datetime.now().isoformat(),
        }

        info = self.get_stock_info(code)
        if info:
            result["name"] = info.get("name", "")
            result["market"] = info.get("market", "UNKNOWN")
            if info.get("sector"):
                result["sector"] = info["sector"]

        result["price"] = self.get_price_details(code, (info or {}).get("shares_outstanding", 0.0)) or {}
        result["indicators"] = self.get_investment_indicators(code) or {}
        result["investor_trend"] = self.get_investor_trend(code) or {}
        result["financials"] = self.get_financials(code) or {}
        result["stability"] = self.get_stability(code) or {}

        return result


__all__ = ["TossCollector"]
