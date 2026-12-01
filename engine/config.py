#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Engine - Configuration for 종가베팅
"""
from dataclasses import dataclass
from typing import List, Literal
from enum import Enum
import os

from dotenv import load_dotenv

from engine.constants_market import JONGGA_STOP_PCT, JONGGA_TARGET_PCT
from engine.openai_profiles import read_ai_settings, resolve_claude_profile, resolve_openai_profile

load_dotenv()


def report_settings_snapshot() -> dict:
    """읽기 한 번으로 리포트 공급자, 모델, 키를 고정한다."""
    values = read_ai_settings()
    provider = values.get("AI_PROVIDER", "").strip().lower()
    if provider not in {"gemini", "openai", "claude"}:
        provider = values.get("LLM_PROVIDER", "gemini").strip().lower()
    if values.get("ADMIN_CODEX_REPORT_ENABLED", "").strip().lower() == "true":
        provider = "codex"
    elif provider == "codex":
        provider = "gemini"
    profile = resolve_openai_profile("report", values)
    claude_profile = resolve_claude_profile("report", values) if provider == "claude" else None
    return {
        "provider": provider,
        "models": {
            "codex": "codex",
            "openai": profile.model,
            "claude": claude_profile.model if claude_profile else "",
            "gemini": values.get("ANALYSIS_GEMINI_MODEL", "gemini-3.7-flash"),
            "zai": values.get("ZAI_MODEL", "glm-5.3-flash"),
        },
        "keys": {"openai": values.get("OPENAI_API_KEY", ""), "zai": values.get("ZAI_API_KEY", ""), "claude": values.get("ANTHROPIC_API_KEY", "").strip()},
        "claude_effort": claude_profile.effort if claude_profile else None,
        "codex_effort": (values.get("ADMIN_CODEX_EFFORT") or "medium") if provider == "codex" else None,
        "openai_effort": profile.effort,
        "legacy_gemini_model": values.get("GEMINI_MODEL", "gemini-3.7-flash"),
    }


class Grade(Enum):
    """종목 등급"""
    S = "S"  # 최고 - 풀배팅
    A = "A"  # 우수 - 기본배팅
    B = "B"  # 보통 - 절반배팅
    C = "C"  # 미달 - 매매안함

@dataclass
class SignalConfig:
    """시그널 생성 설정"""
    # 런타임 I/O
    DATA_DIR: str = "data"
    USE_TOSS_DATA: bool = True

    # 18점 점수 시스템 (종가베팅)
    max_score: int = 18

    # 등급 기준
    min_s_grade: int = 10
    min_a_grade: int = 8
    min_b_grade: int = 6
    min_change_pct: float = 0.0  # 등락률 하한 (0 이상이면 포함)

    # 거래대금 기준 (원) - 2026-02-08 업데이트 (Dos 조건 반영)
    trading_value_s: int = 1_000_000_000_000  # 1조
    trading_value_a: int = 500_000_000_000    # 5000억
    trading_value_b: int = 100_000_000_000    # 1000억
    trading_value_c: int = 50_000_000_000     # 500억
    trading_value_min: int = 50_000_000_000   # 500억 (문서 기준)

    # 자금 관리
    capital: float = 50_000_000  # 5천만원
    risk_per_trade: float = 0.005  # 0.5% (R값)
    max_positions: int = 10

    # 손절/익절 (User Request: +5%, -3%)
    stop_loss_pct: float = JONGGA_STOP_PCT  # -3%
    take_profit_pct: float = JONGGA_TARGET_PCT  # +5%
    r_multiplier: int = 3  # R:Reward = 3:5 approx (Not strictly 1:3 anymore, but keeping field)

    def __post_init__(self) -> None:
        """환경변수 기반 런타임 설정을 반영한다."""
        data_dir_env = os.getenv("DATA_DIR", "").strip()
        if data_dir_env:
            self.DATA_DIR = data_dir_env

        use_toss_env = os.getenv("USE_TOSS_DATA")
        if use_toss_env is not None:
            normalized = str(use_toss_env).strip().lower()
            self.USE_TOSS_DATA = normalized in {"1", "true", "yes", "on"}

        def _apply_int_override(env_key: str, attr_name: str) -> None:
            raw = os.getenv(env_key)
            if raw is None:
                return
            try:
                setattr(self, attr_name, int(float(raw)))
            except (TypeError, ValueError):
                return

        def _apply_float_override(env_key: str, attr_name: str) -> None:
            raw = os.getenv(env_key)
            if raw is None:
                return
            try:
                setattr(self, attr_name, float(raw))
            except (TypeError, ValueError):
                return

        _apply_float_override("MIN_CHANGE_PCT", "min_change_pct")

        _apply_int_override("MIN_S_GRADE", "min_s_grade")
        _apply_int_override("MIN_A_GRADE", "min_a_grade")
        _apply_int_override("MIN_B_GRADE", "min_b_grade")

        _apply_int_override("TRADING_VALUE_S", "trading_value_s")
        _apply_int_override("TRADING_VALUE_A", "trading_value_a")
        _apply_int_override("TRADING_VALUE_B", "trading_value_b")
        _apply_int_override("TRADING_VALUE_C", "trading_value_c")
        _apply_int_override("TRADING_VALUE_MIN", "trading_value_min")


@dataclass 
class MarketGateConfig:
    """Market Gate 설정 - 시장 진입 조건"""
    # 환율 기준 (USD/KRW)
    # 환율 기준 (New Normal Regime applied 2026-02-08)
    usd_krw_safe: float = 1420.0            # 안전 (초록) - 1420 이하
    usd_krw_warning: float = 1450.0         # 주의 (노랑) - 1450 이하
    usd_krw_danger: float = 1480.0          # 위험 (빨강) - 1480 이상 (Penalty)
    
    # KOSPI 기준
    kospi_ma_short: int = 20                # 단기 이평
    kospi_ma_long: int = 60                 # 장기 이평



class AppConfig:
    """애플리케이션 설정 (Dynamic)"""
    
    @property
    def GOOGLE_GENAI_USE_VERTEXAI(self):
        """Vertex AI 모드 사용 여부 (이 프로젝트는 항상 True 권장)"""
        return os.getenv("GOOGLE_GENAI_USE_VERTEXAI", "true").lower() in ("1", "true", "yes", "on")

    @property
    def GOOGLE_CLOUD_PROJECT(self):
        return os.getenv("GOOGLE_CLOUD_PROJECT", "")

    @property
    def GOOGLE_CLOUD_LOCATION(self):
        return os.getenv("GOOGLE_CLOUD_LOCATION", "global")

    @property
    def OPENAI_API_KEY(self):
        return os.getenv("OPENAI_API_KEY", "")

    @property
    def GEMINI_MODEL(self):
        """챗봇용 / 사전 분석 배치용"""
        return os.getenv("GEMINI_MODEL", "gemini-3.7-flash")

    @property
    def ANALYSIS_GEMINI_MODEL(self):
        """종가베팅 분석 엔진용 - Phase 3 의미 합성에 사용"""
        return os.getenv("ANALYSIS_GEMINI_MODEL", "gemini-3.7-flash")

    @property
    def OPENAI_MODEL(self):
        return resolve_openai_profile("report").model

    # Z.ai 설정
    @property
    def LLM_PROVIDER(self) -> str:
        """관리자 리포트 공급자 설정을 우선한다."""
        provider = os.getenv("AI_PROVIDER", "").strip().lower()
        if provider in {"gemini", "openai", "claude"}:
            return provider
        return os.getenv("LLM_PROVIDER", "gemini").strip().lower()

    @property
    def ZAI_API_KEY(self):
        return os.getenv("ZAI_API_KEY", "")

    @property
    def ZAI_BASE_URL(self):
        return os.getenv("ZAI_BASE_URL", "https://api.z.ai/v1")

    @property
    def ZAI_MODEL(self):
        return os.getenv("ZAI_MODEL", "glm-5.3-flash")
        
    @property
    def LLM_CONCURRENCY(self):
        return int(os.getenv("LLM_CONCURRENCY", 2))

    @property
    def LLM_CHUNK_SIZE(self):
        return int(os.getenv("LLM_CHUNK_SIZE", 2))

    @property
    def LLM_API_TIMEOUT(self):
        return int(os.getenv("LLM_API_TIMEOUT", 120))

    # Analysis LLM 설정
    @property
    def ANALYSIS_LLM_CONCURRENCY(self):
        return int(os.getenv("ANALYSIS_LLM_CONCURRENCY", 1))

    @property
    def ANALYSIS_LLM_CHUNK_SIZE(self):
        return int(os.getenv("ANALYSIS_LLM_CHUNK_SIZE", 2))

    @property
    def ANALYSIS_LLM_API_TIMEOUT(self):
        return int(os.getenv("ANALYSIS_LLM_API_TIMEOUT", 120))
    
    @property
    def ANALYSIS_LLM_REQUEST_DELAY(self):
        """API 호출 간 강제 대기 시간 (초)"""
        return float(os.getenv("ANALYSIS_LLM_REQUEST_DELAY", 5.0))

    # VCP Signals AI Analysis Settings
    @property
    def VCP_SECOND_PROVIDER(self):
        return os.getenv("VCP_SECOND_PROVIDER", "gpt").lower()
    
    @property
    def VCP_AI_PROVIDERS(self):
        _vcp_providers = os.getenv("VCP_AI_PROVIDERS", "gemini,gpt")
        return [p.strip().lower() for p in _vcp_providers.split(",") if p.strip()]

    @property
    def VCP_GEMINI_MODEL(self):
        return os.getenv("VCP_GEMINI_MODEL", "gemini-3.7-flash")

    @property
    def VCP_GPT_MODEL(self):
        return os.getenv("VCP_GPT_MODEL", "gpt-5.6-luna")

    @property
    def VCP_GPT_FALLBACK_MODEL(self):
        return os.getenv("VCP_GPT_FALLBACK_MODEL", "gpt-5.4-nano")

    @property
    def VCP_GPT_MAX_ATTEMPTS(self):
        raw = os.getenv("VCP_GPT_MAX_ATTEMPTS", "3").strip()
        try:
            parsed = int(float(raw))
        except (TypeError, ValueError):
            parsed = 3
        return max(1, min(5, parsed))

    @property
    def VCP_GPT_API_TIMEOUT(self):
        raw = os.getenv("VCP_GPT_API_TIMEOUT", "").strip()
        if not raw:
            raw = os.getenv("ANALYSIS_LLM_API_TIMEOUT", "").strip()
        try:
            return max(30, int(float(raw)))
        except (TypeError, ValueError):
            return 120

    @property
    def VCP_ZAI_API_TIMEOUT(self):
        raw = os.getenv("VCP_ZAI_API_TIMEOUT", "").strip()
        if not raw:
            raw = os.getenv("ANALYSIS_LLM_API_TIMEOUT", "").strip()
        try:
            return max(30, int(float(raw)))
        except (TypeError, ValueError):
            return 180

    @property
    def VCP_ZAI_FALLBACK_ENABLED(self):
        raw = os.getenv("VCP_ZAI_FALLBACK_ENABLED", "true").strip().lower()
        return raw in {"1", "true", "yes", "on"}

    @property
    def DATA_SOURCE(self):
        return os.getenv("DATA_SOURCE", "krx")

    @property
    def PRICE_CACHE_TTL(self):
        return int(os.getenv("PRICE_CACHE_TTL", 300))

    @property
    def MARKET_GATE_UPDATE_INTERVAL_MINUTES(self):
        val = os.getenv("MARKET_GATE_UPDATE_INTERVAL_MINUTES", "30")
        try:
            return int(val)
        except (TypeError, ValueError):
            return 30
    
    @MARKET_GATE_UPDATE_INTERVAL_MINUTES.setter
    def MARKET_GATE_UPDATE_INTERVAL_MINUTES(self, value):
        # Setter support for runtime update (optional, but requested in previous code)
        os.environ["MARKET_GATE_UPDATE_INTERVAL_MINUTES"] = str(value)

    @property
    def SCHEDULER_ENABLED(self):
        """스케줄러 활성화 여부"""
        return os.getenv("SCHEDULER_ENABLED", "true").lower() == "true"


config = SignalConfig()
app_config = AppConfig()
