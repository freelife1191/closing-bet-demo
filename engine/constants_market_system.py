#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Engine - Market Constants (System/Labels/File Paths)
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class FXThresholds:
    """환율 관련 임계값 (원/달러)"""

    SAFE: float = 1420.0
    WARNING: float = 1450.0
    DANGER: float = 1480.0
    DEFAULT_FALLBACK: float = 1350.0


@dataclass(frozen=True)
class MarketGateThresholds:
    """Market Gate 점수 관련 임계값"""

    MIN_OPEN: int = 40
    BULLISH_MIN: int = 70

    BULLISH_STATUS: str = "Bullish"
    NEUTRAL_STATUS: str = "Neutral"
    BEARISH_STATUS: str = "Bearish"

    TREND_SCORE: int = 25
    RSI_SCORE: int = 25
    MACD_SCORE: int = 20
    VOLUME_SCORE: int = 15
    RS_SCORE: int = 15

    RSI_OVERBOUGHT: float = 70.0
    RSI_OVERSOLD: float = 30.0
    RSI_NEUTRAL_MIN: float = 50.0

    MA_SHORT: int = 20
    MA_LONG: int = 60

    RS_STRONG: float = 2.0
    RS_WEAK: float = -2.0


@dataclass(frozen=True)
class LLMThresholds:
    """LLM 분석 관련 임계값"""

    CHUNK_SIZE_ANALYSIS: int = 5
    CHUNK_SIZE_GENERAL: int = 10
    CONCURRENCY_ANALYSIS: int = 2
    CONCURRENCY_GENERAL: int = 3
    REQUEST_DELAY: float = 2.0
    TIMEOUT_ANALYSIS: int = 120
    TIMEOUT_GENERAL: int = 60
    MAX_RETRIES: int = 5
    BASE_RETRY_DELAY: float = 2.0
    # 429·503·쿼터 오류로 켠 VCP 분석기 세션 차단을 푸는 시간(초) [VCP-041]
    SESSION_BLOCK_TTL_SECONDS: int = 600


@dataclass(frozen=True)
class ScreeningConfig:
    """스크리닝 실행 관련 설정"""

    DEFAULT_TOP_N: int = 300
    MAX_CANDIDATES: int = 50
    MIN_PRE_SCORE: int = 2
    SIGNALS_TO_SHOW: int = 20
    VCP_SIGNALS_TO_SHOW: int = 20
    VCP_MIN_SCORE: int = 60
    VCP_SCREENING_DEFAULT_MAX_STOCKS: int = 600
    SELECTION_INPUT_MIN_COVERAGE: float = 0.90
    SUPPLY_FALLBACK_MAX_TICKERS: int = 120
    SUPPLY_FALLBACK_MIN_INTERVAL_SECONDS: float = 0.25
    SUPPLY_FALLBACK_PROVIDER_ERROR_LIMIT: int = 3
    # [INFRA-131] 당일 일괄 수급에서 기관 행 수가 외국인 행 수의 이 비율보다 적으면 정규장 기준의 잠정치로 본다.
    # 저녁의 확정 반영 전이며 값은 쓰되 source 에 _live 를 붙여 다음 실행이 확정값으로 바꾸게 한다.
    # 2026-11-25~12-01 확정 자료는 0.914~0.943, 12-01 19:28·12-02 16:04~18:14 잠정 자료는 0.804·0.765 였다
    SUPPLY_PROVISIONAL_INSTITUTION_RATIO: float = 0.87
    # 당일 수급이 아직 게시되지 않았거나 조회에 실패해 멈춘 장 마감 실행을 다시 시도하는 간격(분). 그날 자정까지만 반복한다
    SUPPLY_PENDING_RETRY_MINUTES: int = 30
    # [JONGGA-048] 종가 AI 단계만 실패한 장 마감 실행을 종가베팅만 한 번 다시 돌리기까지의 대기(분)
    JONGGA_RETRY_MINUTES: int = 30
    MARKETS: tuple = ("KOSPI", "KOSDAQ")


@dataclass(frozen=True)
class FilePaths:
    """데이터 파일 경로 상수"""

    DATA_DIR: str = "data"
    STOCKS_LIST: str = "korean_stocks_list.csv"
    DAILY_PRICES: str = "daily_prices.csv"
    INSTITUTIONAL_TREND: str = "all_institutional_trend_data.csv"
    MARKET_GATE: str = "market_gate.json"
    SIGNALS_LOG: str = "signals_log.csv"

    JONGGA_RESULTS_TEMPLATE: str = "jongga_v2_results_{date}.json"
    JONGGA_LATEST: str = "jongga_v2_latest.json"
    AI_ANALYSIS_TEMPLATE: str = "ai_analysis_results_{date}.json"
    AI_ANALYSIS_LATEST: str = "kr_ai_analysis.json"


@dataclass(frozen=True)
class TickerSymbols:
    """주요 티커 심볼"""

    KODEX_200: str = "069500"
    KOSPI_INDEX: str = "^KS11"
    KOSDAQ_INDEX: str = "^KQ11"
    KOSPI_CODE: str = "1001"
    KOSDAQ_CODE: str = "2001"
    USD_KRW: str = "USDKRW=X"


class GradeLabels:
    """등급 라벨 상수"""

    S: str = "S"
    A: str = "A"
    B: str = "B"
    C: str = "C"
    D: str = "D"

    GRADE_ORDER: dict = frozenset({
        "S": 5,
        "A": 4,
        "B": 3,
        "C": 2,
        "D": 1,
    })


class StatusLabels:
    """상태 라벨 상수"""

    OPEN: str = "OPEN"
    CLOSED: str = "CLOSED"
    PENDING: str = "PENDING"
    FILLED: str = "FILLED"
    CANCELLED: str = "CANCELLED"


class ResponseStatus:
    """API 응답 상태"""

    SUCCESS: str = "success"
    ERROR: str = "error"
    WARNING: str = "warning"
    INFO: str = "info"


__all__ = [
    "FXThresholds",
    "FilePaths",
    "GradeLabels",
    "LLMThresholds",
    "MarketGateThresholds",
    "ResponseStatus",
    "ScreeningConfig",
    "StatusLabels",
    "TickerSymbols",
]
