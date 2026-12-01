#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""기능별 OpenAI 모델과 추론 강도."""

import os
from collections.abc import Mapping
from dataclasses import dataclass

from dotenv import dotenv_values

from engine.codex_subscription import CODEX_CHAT_MODELS


@dataclass(frozen=True)
class OpenAIProfile:
    model: str
    effort: str | None


PROFILE_SETTINGS = {
    "report": ("OPENAI_MODEL", "OPENAI_REASONING_EFFORT", "gpt-6.2-sol", "medium"),
    "vcp": ("VCP_GPT_MODEL", "VCP_GPT_REASONING_EFFORT", "gpt-6.2-sol", "low"),
    "vcp_fallback": ("VCP_GPT_FALLBACK_MODEL", "VCP_GPT_FALLBACK_REASONING_EFFORT", "gpt-6-luna", "low"),
    "chat": ("CHATBOT_OPENAI_MODEL", "CHATBOT_OPENAI_REASONING_EFFORT", "gpt-6-luna", "low"),
    "vcp_consult": ("VCP_CONSULT_OPENAI_MODEL", "VCP_CONSULT_OPENAI_REASONING_EFFORT", "gpt-6.2-sol", "medium"),
}
CLAUDE_PROFILE_SETTINGS = {
    role: (f"{prefix}_CLAUDE_MODEL", f"{prefix}_CLAUDE_EFFORT", "claude-sonnet-5-5", effort)
    for role, prefix, effort in (
        ("chat", "CHATBOT", "low"), ("vcp_consult", "VCP_CONSULT", "medium"),
        ("report", "REPORT", "medium"), ("vcp", "VCP", "low"),
    )
}
CLAUDE_MODELS = frozenset({"claude-sonnet-5-5", "claude-opus-5-5"})

OPENAI_MODELS = frozenset({
    "gpt-6.2-astra", "gpt-6.2-sol", "gpt-6.1-sol", "gpt-6.1-terra", "gpt-6-luna",
    "gpt-5.6-sol", "gpt-5.6-terra", "gpt-5.6-luna", "gpt-5.4-nano",
})
OPENAI_EFFORTS = frozenset({"low", "medium", "high"})
AI_SETTING_CHOICES = {
    **{f"ADMIN_CODEX_{role}_ENABLED": frozenset({"true", "false"}) for role in ("CHAT", "REPORT", "VCP")},
    "ADMIN_CODEX_EFFORT": OPENAI_EFFORTS,
    "ADMIN_CODEX_VCP_CONSULT_MODEL": frozenset(CODEX_CHAT_MODELS[1:]),
    "AI_PROVIDER": frozenset({"gemini", "openai", "claude"}),
    "CHATBOT_AI_PROVIDER": frozenset({"gemini", "openai", "claude"}),
    "VCP_AI_PROVIDERS": frozenset({"gpt", "gemini", "gemini,gpt", "gemini,gpt,zai", "gpt,zai", "claude", "gemini,claude"}),
    **{profile[0]: CLAUDE_MODELS for profile in CLAUDE_PROFILE_SETTINGS.values()},
    **{profile[1]: OPENAI_EFFORTS for profile in CLAUDE_PROFILE_SETTINGS.values()},
    **{profile[0]: OPENAI_MODELS for profile in PROFILE_SETTINGS.values()},
    **{profile[1]: OPENAI_EFFORTS for profile in PROFILE_SETTINGS.values()},
}
_ADMIN_CODEX_KEYS = {"ADMIN_CODEX_VCP_CONSULT_MODEL", "ADMIN_CODEX_CHAT_ENABLED", "ADMIN_CODEX_REPORT_ENABLED", "ADMIN_CODEX_VCP_ENABLED", "ADMIN_CODEX_VCP_MODEL"}
_AI_RUNTIME_KEYS = {
    *AI_SETTING_CHOICES, "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "ZAI_API_KEY", "ZAI_MODEL", "LLM_PROVIDER",
    "ANALYSIS_GEMINI_MODEL", "GEMINI_MODEL", "VCP_SECOND_PROVIDER", *_ADMIN_CODEX_KEYS,
}


class AISettings(dict[str, str]):
    """오류 보고에 설정값을 표시하지 않는 스냅샷."""

    def __repr__(self) -> str:
        return "AISettings(<redacted>)"


def read_ai_settings() -> AISettings:
    """같은 파일 버전의 관리자 설정·모델·키를 읽는다."""
    from services.common_env_service import resolve_env_path

    values = AISettings({key: os.environ[key] for key in _AI_RUNTIME_KEYS if key in os.environ})
    try:
        fd = os.open(resolve_env_path(), os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return values
    for key in (*AI_SETTING_CHOICES, *_ADMIN_CODEX_KEYS, "OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
        values.pop(key, None)
    with os.fdopen(fd, "r", encoding="utf-8") as file:
        loaded = dotenv_values(stream=file, interpolate=False)
        values.update({key: value for key in _AI_RUNTIME_KEYS if (value := loaded.get(key)) is not None})
    return values


def resolve_openai_profile(role: str, values: Mapping[str, str] | None = None) -> OpenAIProfile:
    """관리자 설정 및 구형 직접 설정을 해석한다."""
    if values is None:
        values = read_ai_settings()
    model_key, effort_key, default_model, default_effort = PROFILE_SETTINGS[role]
    model = values.get(model_key, default_model).strip()
    if role not in {"vcp", "vcp_fallback"}:
        model = model or default_model
    requested_effort = values.get(effort_key, "").strip().lower()
    if requested_effort and requested_effort not in OPENAI_EFFORTS:
        raise ValueError(f"{effort_key}에는 low, medium 또는 high를 설정하세요.")
    effort = requested_effort or (default_effort if model.startswith(("gpt-5", "gpt-6")) else None)
    return OpenAIProfile(model, effort)


def resolve_claude_profile(role: str, values: Mapping[str, str]) -> OpenAIProfile:
    model_key, effort_key, default_model, default_effort = CLAUDE_PROFILE_SETTINGS[role]
    model = values.get(model_key, "").strip() or default_model
    effort = values.get(effort_key, "").strip().lower() or default_effort
    if model not in CLAUDE_MODELS or effort not in OPENAI_EFFORTS:
        raise ValueError("Claude 모델 또는 추론 강도가 지원되지 않습니다.")
    return OpenAIProfile(model, effort)


def resolve_codex_vcp_consult_model(settings: Mapping[str, str]) -> str:
    model = settings.get("ADMIN_CODEX_VCP_CONSULT_MODEL", "").strip()
    return model if model in AI_SETTING_CHOICES["ADMIN_CODEX_VCP_CONSULT_MODEL"] else "gpt-6.2-sol"
