#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
LLM Analyzer 재시도 전략 모듈.
"""

from __future__ import annotations

import asyncio
import logging
import random
from abc import ABC, abstractmethod
from typing import Any, Callable, Iterable


logger = logging.getLogger(__name__)


class RetryConfig:
    """재시도 설정."""

    MAX_RETRIES = 5
    BASE_WAIT = 2.0
    MAX_WAIT = 32.0
    RETRY_CONDITIONS = (
        "429",
        "resource_exhausted",
        "503",
        "overloaded",
        "502",
        "500",
        "unavailable",
    )

    @classmethod
    def is_retryable_error(cls, error_msg: str) -> bool:
        """재시도 가능한 오류 문자열인지 판정한다."""
        lowered = (error_msg or "").lower()
        return any(condition in lowered for condition in cls.RETRY_CONDITIONS)

    @classmethod
    def compute_wait_time(cls, attempt: int) -> float:
        """지수 백오프 + jitter 대기 시간 계산."""
        return min(
            (cls.BASE_WAIT * (2 ** attempt)) + random.uniform(0.5, 1.5),
            cls.MAX_WAIT,
        )


# 설정 모델(GEMINI_MODEL / VCP_GEMINI_MODEL)이 build_gemini_retry_model_chain 에서
# 맨 앞으로 올라가므로, 아래 순서는 설정 모델을 제외한 나머지의 소진 순서다.
GEMINI_RETRY_MODEL_CHAIN = [
    # Main (Gemini 3.x)
    "gemini-3.5-flash-lite",
    "gemini-3.7-flash",
    "gemini-3.1-pro-preview",
    # Fallback (Gemini 2.5 stable) - 3.x 가 전부 실패한 뒤 동일 tier 순서로 재시도
    "gemini-2.5-flash-lite",   # ↔ 3.5-flash-lite
    "gemini-2.5-flash",        # ↔ 3.7-flash
    "gemini-2.5-pro",          # ↔ 3.1-pro-preview
]


def build_model_chain(
    primary_model: str | None,
    fallback_chain: Iterable[str],
    blocked_models: Iterable[str] | None = None,
) -> list[str]:
    """설정 모델을 맨 앞에 두고 폴백 체인을 이어 붙인다.

    공백 항목과 차단된 모델은 제외하고, 대소문자를 구분하지 않고 중복을 제거한다.
    """
    blocked = set(blocked_models or [])
    model_chain: list[str] = []
    seen_models: set[str] = set()

    for candidate in [primary_model, *fallback_chain]:
        model_name = str(candidate or "").strip()
        if not model_name or model_name in blocked:
            continue
        key = model_name.lower()
        if key in seen_models:
            continue
        seen_models.add(key)
        model_chain.append(model_name)

    return model_chain


def build_gemini_retry_model_chain(
    primary_model: str | None,
    blocked_models: Iterable[str] | None = None,
) -> list[str]:
    """설정 모델을 우선하고 기본 Gemini 재시도 체인을 이어 붙인다."""
    return build_model_chain(primary_model, GEMINI_RETRY_MODEL_CHAIN, blocked_models)


class LLMRetryStrategy(ABC):
    """LLM 재시도 전략 인터페이스."""

    @abstractmethod
    async def execute(
        self,
        prompt: str,
        timeout: float,
        model: str,
    ) -> str:
        """LLM 호출 실행."""

    @abstractmethod
    def get_model_name(self) -> str:
        """모델명 반환."""


class GeminiRetryStrategy(LLMRetryStrategy):
    """Gemini 재시도 전략."""

    # Batch 분석 응답이 잘리지 않도록 충분한 출력 토큰을 요청한다.
    # (10종목 × reason 450자 ≈ 4500자 ≈ 7K 토큰. 2배 여유.)
    MAX_OUTPUT_TOKENS = 16384

    def __init__(self, client, model: str = "gemini-3.7-flash"):
        self.client = client
        self.model = model
        self._model_chain = build_gemini_retry_model_chain(model)
        self._current_model = self._model_chain[0]

    async def execute(self, prompt: str, timeout: float, model: str) -> str:
        """Gemini 호출 실행."""
        self._current_model = self._model_chain[0]

        config = self._build_generation_config()

        def _call_gemini():
            kwargs = {
                "model": self._current_model,
                "contents": prompt,
            }
            if config is not None:
                kwargs["config"] = config
            return self.client.models.generate_content(**kwargs)

        return await self._call_with_retry(_call_gemini, timeout)

    @classmethod
    def _build_generation_config(cls):
        """generate_content용 config 빌더. 실패 시 None으로 폴백."""
        try:
            from google.genai import types as genai_types  # type: ignore
        except ImportError:
            return None
        try:
            return genai_types.GenerateContentConfig(max_output_tokens=cls.MAX_OUTPUT_TOKENS)
        except Exception:
            return None

    async def _call_with_retry(self, call_fn: Callable, timeout: float) -> str:
        """Gemini 재시도 로직."""
        total_models = len(self._model_chain)

        for attempt, current_model in enumerate(self._model_chain):
            self._current_model = current_model
            try:
                response = await asyncio.wait_for(
                    asyncio.to_thread(call_fn),
                    timeout=timeout,
                )

                model_version = getattr(response, "model_version", None)
                if model_version and model_version != self._current_model:
                    logger.debug(
                        f"[GEMINI] 요청 모델: {self._current_model} -> "
                        f"실제 응답 모델: {model_version}"
                    )

                return response.text

            except asyncio.TimeoutError:
                logger.warning(
                    f"[GEMINI] Timeout (Attempt {attempt + 1}/{total_models}, Model: {self._current_model})"
                )
                if attempt >= total_models - 1:
                    raise

                next_model = self._model_chain[attempt + 1]
                wait_time = RetryConfig.compute_wait_time(attempt)
                logger.warning(
                    f"[GEMINI] Timeout으로 모델 전환: {self._current_model} -> {next_model} "
                    f"(대기 {wait_time:.1f}s)"
                )
                await asyncio.sleep(wait_time)
                continue

            except Exception as error:
                is_retryable = RetryConfig.is_retryable_error(str(error))

                if attempt < total_models - 1:
                    next_model = self._model_chain[attempt + 1]
                    wait_time = RetryConfig.compute_wait_time(attempt)
                    error_type = "재시도 가능 오류" if is_retryable else "분석 실패"
                    logger.warning(
                        f"[GEMINI] {error_type} 발생으로 모델 전환: {self._current_model} -> {next_model} "
                        f"(대기 {wait_time:.1f}s, {attempt + 1}/{total_models})"
                    )
                    await asyncio.sleep(wait_time)
                    continue

                raise error

    def get_model_name(self) -> str:
        return self._current_model


class OpenAIReportStrategy(LLMRetryStrategy):
    """OpenAI Responses API를 통한 리포트 생성."""

    def __init__(self, client: Any, model: str, reasoning_effort: str | None = None) -> None:
        self.client = client
        self.model = model
        self.reasoning_effort = reasoning_effort

    async def execute(self, prompt: str, timeout: float, model: str) -> str:
        """기존 분석기의 호출 제한 안에서 응답 텍스트를 반환한다."""
        response = await asyncio.wait_for(
            asyncio.to_thread(
                self.client.responses.create,
                model=model,
                instructions="당신은 주식 투자 전문가입니다.",
                input=prompt,
                store=False,
                timeout=timeout,
                **({"reasoning": {"effort": self.reasoning_effort}} if self.reasoning_effort else {}),
            ),
            timeout=timeout,
        )
        if response.status != "completed":
            logger.warning("OpenAI 리포트 응답이 완료되지 않았습니다: %s", response.status)
            return ""
        return response.output_text or ""

    def get_model_name(self) -> str:
        """설정된 OpenAI 모델 ID를 반환한다."""
        return self.model


class ZAIRetryStrategy(LLMRetryStrategy):
    """Z.ai (OpenAI 호환) 재시도 전략."""

    def __init__(self, client, model: str = "gpt-4o-mini"):
        self.client = client
        self.model = model

    async def execute(self, prompt: str, timeout: float, model: str) -> str:
        """Z.ai 호출 실행."""
        messages = [
            {"role": "system", "content": "당신은 주식 투자 전문가입니다."},
            {"role": "user", "content": prompt},
        ]

        def _call_zai():
            return self.client.chat.completions.create(
                model=self.model,
                messages=messages,
                temperature=0.1,
            )

        response = await asyncio.wait_for(
            asyncio.to_thread(_call_zai),
            timeout=timeout,
        )

        if response and response.choices:
            return response.choices[0].message.content
        return ""

    def get_model_name(self) -> str:
        return self.model


__all__ = [
    "RetryConfig",
    "LLMRetryStrategy",
    "GeminiRetryStrategy",
    "OpenAIReportStrategy",
    "ZAIRetryStrategy",
]


class ClaudeReportStrategy(LLMRetryStrategy):
    """정기 리포트에는 프로젝트 자격만 쓰고 실패 시 자동 재호출하지 않는다."""

    def __init__(self, client: Any, key: str, model: str, effort: str | None) -> None:
        self.client = client
        self._key = key
        self.model = model
        self.effort = effort

    def get_model_name(self) -> str:
        return self.model

    async def execute(self, prompt: str, timeout: float, model: str) -> str:
        from engine.claude_messages import generate_text, messages_request

        payload = messages_request(model, self.effort, [{"role": "user", "content": prompt}], 16384)
        return await generate_text(self.client, self._key, payload, timeout)


class CodexReportStrategy(LLMRetryStrategy):
    """서버 운영자가 선택한 Codex 리포트 전송 경로."""

    def __init__(self, effort: str | None) -> None:
        self.effort = effort or "medium"

    def get_model_name(self) -> str:
        return "codex"

    async def execute(self, prompt: str, timeout: float, model: str) -> str:
        from engine.codex_subscription import run_codex

        return await asyncio.to_thread(run_codex, prompt, timeout=timeout, effort=self.effort)
