#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
VCP AI provider initialization helpers.
"""

from __future__ import annotations

from typing import Any


def normalize_provider_name(name: str | None) -> str:
    """Provider 이름을 내부 표준 키로 정규화한다."""
    provider = str(name or "").strip().lower()
    if provider in {"z.ai", "z_ai", "zai"}:
        return "zai"
    if provider in {"openai"}:
        return "gpt"
    return provider


def normalize_provider_list(providers: list[str]) -> list[str]:
    """Provider 목록을 정규화하고 순서를 유지한 채 중복 제거한다."""
    normalized: list[str] = []
    seen: set[str] = set()
    for provider in providers:
        key = normalize_provider_name(provider)
        if not key or key in seen:
            continue
        normalized.append(key)
        seen.add(key)
    return normalized


def init_gemini_client(providers: list[str], app_config: Any, logger: Any) -> Any:
    """Vertex AI 기반 Gemini client를 초기화해 반환한다."""
    normalized = normalize_provider_list(providers)
    if "gemini" not in normalized:
        return None

    if not getattr(app_config, "GOOGLE_GENAI_USE_VERTEXAI", False):
        logger.warning("GOOGLE_GENAI_USE_VERTEXAI=true가 아니어서 Gemini 사용 불가")
        return None
    if not getattr(app_config, "GOOGLE_CLOUD_PROJECT", "").strip():
        logger.warning("GOOGLE_CLOUD_PROJECT가 설정되지 않아 Gemini 사용 불가")
        return None

    try:
        from engine.genai_client import build_genai_client

        client = build_genai_client()
        logger.info(
            "✅ Gemini(Vertex AI) 클라이언트 초기화 성공 (project=%s, location=%s)",
            app_config.GOOGLE_CLOUD_PROJECT,
            app_config.GOOGLE_CLOUD_LOCATION,
        )
        return client
    except Exception as error:
        logger.error(f"Gemini 초기화 실패: {error}")
        return None


def init_gpt_client(
    providers: list[str], app_config: Any, logger: Any, *, api_key_override: str | None = None,
) -> Any:
    """GPT(OpenAI) client를 초기화해 반환한다."""
    normalized = normalize_provider_list(providers)
    if "gpt" not in normalized:
        return None

    api_key = app_config.OPENAI_API_KEY if api_key_override is None else api_key_override
    if not api_key:
        logger.warning("OPENAI_API_KEY가 설정되지 않아 GPT 사용 불가")
        return None

    try:
        from openai import OpenAI

        client = OpenAI(api_key=api_key)
        logger.info("✅ GPT (OpenAI) 클라이언트 초기화 성공")
        return client
    except Exception as error:
        logger.error(f"GPT 초기화 실패: {error}")
        return None


def init_zai_client(app_config: Any, logger: Any) -> Any:
    """Z.ai(OpenAI 호환) client를 초기화해 반환한다."""
    if not bool(getattr(app_config, "VCP_ZAI_FALLBACK_ENABLED", True)):
        logger.info("VCP_ZAI_FALLBACK_ENABLED=false 설정으로 Z.ai fallback 비활성화")
        return None

    api_key = app_config.ZAI_API_KEY
    if not api_key:
        logger.warning("ZAI_API_KEY가 설정되지 않아 Z.ai fallback 사용 불가")
        return None

    try:
        from openai import OpenAI

        base_url = app_config.ZAI_BASE_URL
        timeout_seconds = float(getattr(app_config, "VCP_ZAI_API_TIMEOUT", 180))
        client = OpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=timeout_seconds,
        )
        logger.info(f"✅ Z.ai 클라이언트 초기화 성공 (timeout={timeout_seconds:.0f}s)")
        return client
    except Exception as error:
        logger.error(f"Z.ai 초기화 실패: {error}")
        return None


def drop_removed_providers(providers: list[str], logger: Any) -> list[str]:
    """허용 목록에서 제거된 perplexity 를 빼고 그 자리를 gpt 가 잇게 한다 [VCP-046].

    운영 .env 를 고치지 않아도 두 번째 AI 가 계속 돌게 하려는 것이다. gpt 가 이미 있으면
    빼기만 한다. 뺐으면 경고한다.
    """
    kept = [provider for provider in providers if provider != "perplexity"]
    if len(kept) != len(providers):
        logger.warning("VCP_AI_PROVIDERS 의 perplexity 는 [VCP-046] 에서 제거되어 gpt 로 대신합니다")
        if "gpt" not in kept:
            kept.append("gpt")
    return kept


def resolve_effective_second_provider(
    providers: list[str],
    second_provider: str | None,
    gpt_ready: bool,
    logger: Any,
) -> str | None:
    """실제로 실행할 두 번째 provider 를 확정한다. 실행할 수 없으면 None 을 돌려준다.

    두 번째 자리는 GPT 하나다. 제거된 perplexity 설정은 GPT 로 바꾼다 [VCP-046]. 호출부가
    이 값을 캐시 키 판정에도 쓰므로, 실행 결과가 담기는 필드와 판정이 기다리는 필드가 갈리지 않는다.
    gpt_ready 는 GPT 클라이언트가 실제로 만들어졌는지다. 목록에만 있고 클라이언트가 없으면
    결과 칸이 채워질 수 없으므로 자리를 비운다 [VCP-048].
    """
    normalized_providers = normalize_provider_list(providers)
    provider = normalize_provider_name(second_provider)

    if provider == "perplexity":
        logger.warning(
            f"VCP_SECOND_PROVIDER={second_provider} 는 [VCP-046] 에서 제거되어 gpt 로 실행합니다. "
            ".env 를 gpt 로 고치면 이 경고가 사라집니다"
        )
        provider = "gpt"

    if provider == "gpt" and "gpt" in normalized_providers:
        if gpt_ready:
            return "gpt"
        logger.warning(
            "GPT 클라이언트를 만들지 못해(OPENAI_API_KEY·GPT 초기화 로그 확인) VCP 표의 두 번째 AI 열이 비게 됩니다"
        )
        return None

    logger.warning(
        "두 번째 AI Provider를 실행할 수 없어 VCP 표의 두 번째 AI 열이 비게 됩니다 "
        f"(VCP_SECOND_PROVIDER={second_provider}, VCP_AI_PROVIDERS={normalized_providers})"
    )
    return None


__all__ = [
    "drop_removed_providers",
    "init_gemini_client",
    "init_gpt_client",
    "init_zai_client",
    "normalize_provider_name",
    "normalize_provider_list",
    "resolve_effective_second_provider",
]
