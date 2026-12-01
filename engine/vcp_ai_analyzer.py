#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
VCP AI Analyzer - 멀티 AI 분석 (Gemini + GPT 지원)
"""
import os
import logging
import time
import asyncio
import random
import re
import threading
from functools import partial
from typing import List, Dict, Optional

import httpx

from engine.config import app_config
from engine.openai_profiles import read_ai_settings, resolve_claude_profile, resolve_openai_profile
from engine.constants import LLM as LLM_THRESHOLD
from engine.llm_analyzer_retry import build_gemini_retry_model_chain, build_model_chain
from engine.vcp_ai_analyzer_helpers import (
    build_vcp_rule_based_recommendation,
    build_vcp_prompt,
    extract_openai_message_text,
    is_prompt_echo_response,
    is_low_quality_recommendation,
    parse_json_response,
)
from engine.vcp_claude_analysis import analyze_with_claude, analyze_with_codex
from engine.vcp_ai_provider_init_helpers import (
    drop_removed_providers,
    init_gemini_client,
    init_gpt_client,
    init_zai_client,
    normalize_provider_list,
    normalize_provider_name,
    resolve_effective_second_provider,
)
from engine.vcp_ai_orchestration_helpers import (
    analyze_batch_with_limit as analyze_batch_with_limit_impl,
    orchestrate_stock_analysis as orchestrate_stock_analysis_impl,
)

logger = logging.getLogger(__name__)

ZAI_FALLBACK_MODEL_CHAIN = [
    "glm-4.6V-Flash",
]
GPT_FALLBACK_TRIGGER_STATUS_CODES = {429, 503}
GPT_RETRYABLE_STATUS_CODES = {408, 409, 429, 500, 502, 503, 504}
GPT_RETRYABLE_KEYWORDS = (
    "timeout",
    "timed out",
    "temporarily unavailable",
    "server error",
    "connection reset",
    "connection aborted",
    "rate limit",
    "too many requests",
    "overloaded",
    "resource exhausted",
    "quota exceeded",
)
GPT_CREDIT_EXHAUSTED_KEYWORDS = (
    "insufficient_quota",
    "credit exhausted",
    "quota exceeded",
    "quota exhausted",
    "out of credits",
    "billing",
    "insufficient balance",
    "exceeded your current quota",
)

_ZAI_ASSISTANT_PREFILL = '{"action":"'


def _restore_zai_prefill(response_text: str) -> str:
    """assistant prefill로 시작 토큰을 강제했을 때 응답이 prefix를 생략하면 복원한다."""
    if not response_text:
        return response_text
    stripped = response_text.lstrip()
    if stripped.startswith("{"):
        return response_text
    return _ZAI_ASSISTANT_PREFILL + response_text


_VCP_SETTING_KEYS = (
    "VCP_AI_PROVIDERS", "VCP_SECOND_PROVIDER", "VCP_GPT_MODEL",
    "VCP_GPT_REASONING_EFFORT", "VCP_GPT_FALLBACK_MODEL",
    "VCP_GPT_FALLBACK_REASONING_EFFORT", "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY", "VCP_CLAUDE_MODEL", "VCP_CLAUDE_EFFORT", "ADMIN_CODEX_VCP_ENABLED", "ADMIN_CODEX_VCP_MODEL", "ADMIN_CODEX_EFFORT",
)


class _VCPSettings(dict):
    def __init__(self, values):
        super().__init__((key, values[key]) for key in _VCP_SETTING_KEYS if key in values)

    def __repr__(self) -> str:
        return "<VCP settings>"


class VCPMultiAIAnalyzer:
    """VCP 시그널 멀티 AI 분석기 (Gemini + GPT 동시 분석)"""

    def __init__(self, settings: dict[str, str] | None = None):
        settings = _VCPSettings(read_ai_settings() if settings is None else settings)
        providers = settings.get("VCP_AI_PROVIDERS", "gemini,gpt").split(",")
        self.providers = drop_removed_providers(normalize_provider_list(providers), logger)
        use_codex = settings.get("ADMIN_CODEX_VCP_ENABLED", "").strip().lower() == "true"
        if use_codex:
            self.providers = ["codex"]
        configured_second_provider = normalize_provider_name(settings.get("VCP_SECOND_PROVIDER", "gpt"))

        logger.info(f"VCP MultiAI 분석기 초기화: {self.providers}")

        if use_codex:
            from engine.openai_profiles import OpenAIProfile

            codex_model = settings.get("ADMIN_CODEX_VCP_MODEL", "").strip()
            if not codex_model:
                raise ValueError("VCP Codex 분석에는 ADMIN_CODEX_VCP_MODEL 설정이 필요합니다.")
            self.gpt_profile = OpenAIProfile(codex_model, settings.get("ADMIN_CODEX_EFFORT") or "medium")
        else:
            self.gpt_profile = resolve_openai_profile("vcp", settings)
        self.gpt_fallback_profile = resolve_openai_profile("vcp_fallback", settings)
        self.gemini_client = init_gemini_client(self.providers, app_config, logger)
        self.gpt_client = init_gpt_client(
            self.providers, app_config, logger, api_key_override=settings.get("OPENAI_API_KEY", "")
        )
        self.zai_client = None if use_codex else init_zai_client(app_config, logger)

        self._claude_key = settings.get("ANTHROPIC_API_KEY", "").strip()
        self.claude_profile = resolve_claude_profile("vcp", settings) if "claude" in self.providers else None
        # 재분석도 이 공급자와 프로파일을 기준으로 캐시를 판정한다.
        if use_codex:
            self.second_provider = "codex"
        elif "claude" in self.providers and "gpt" not in self.providers:
            self.second_provider = "claude" if self._claude_key else None
            if not self.second_provider:
                logger.warning("ANTHROPIC_API_KEY가 설정되지 않아 Claude VCP 분석을 건너뜁니다.")
        else:
            self.second_provider = resolve_effective_second_provider(
                providers=self.providers,
                second_provider=configured_second_provider,
                gpt_ready=self.gpt_client is not None,
                logger=logger,
            )
        self.gemini_blocked_models: set[str] = set()
        self.gpt_quota_exhausted = False
        self.gpt_blocked_reason: str | None = None
        self._session_blocks_since: float | None = None
    
    def _build_vcp_prompt(self, stock_name: str, stock_data: Dict) -> str:
        """VCP 분석용 프롬프트 생성"""
        return build_vcp_prompt(stock_name, stock_data)

    def _build_gpt_system_prompt(self) -> str:
        """GPT용 VCP 시스템 프롬프트."""
        return (
            "당신은 한국 주식 VCP(Volatility Contraction Pattern) 전문 기술적 분석가입니다. "
            "제공된 종목 데이터만 근거로 수급과 패턴을 평가하고, 연구/교육 목적의 객관적 의견만 제시하십시오. "
            "반드시 JSON 객체 1개만 출력하고 코드블록, 머리말, 설명문, 마크다운을 금지합니다. "
            "JSON 외 텍스트를 단 한 글자도 출력하지 말고 반드시 '{'로 시작해 '}'로 끝내십시오. "
            "필수 키는 action, confidence, reason 입니다. "
            "action은 BUY, SELL, HOLD 중 하나여야 합니다. "
            "action must be BUY, SELL, or HOLD. "
            "action에는 설명 문장을 넣지 말고 정확히 BUY, SELL, HOLD 중 하나만 넣으십시오. "
            "confidence는 0-100 사이 정수여야 합니다. "
            "confidence must be an integer between 0 and 100. "
            "reason은 반드시 한국어 2문장 이상, 최소 90자 이상으로 작성하고 "
            "[핵심 투자 포인트], [리스크 요인], [종합 의견] 구조를 우선 사용하십시오. "
            "수급 방향이 최근 5일과 기준일 사이에서 엇갈리면 기준일 변화를 더 중요하게 해석하십시오. "
            "Return exactly one compact JSON object and nothing else."
        )

    def _build_gpt_repair_system_prompt(self) -> str:
        """GPT 응답 복구용 시스템 프롬프트."""
        return (
            "당신은 한국 주식 분석 텍스트를 strict JSON으로 정규화하는 변환기입니다. "
            "반드시 JSON 객체 1개만 출력하고 JSON 외 텍스트는 절대 출력하지 마십시오. "
            "반드시 '{'로 시작해 '}'로 끝내십시오. "
            "필수 키는 action, confidence, reason 입니다. "
            "action은 BUY, SELL, HOLD 중 하나여야 합니다. "
            "action에는 설명 문장을 넣지 말고 정확히 BUY, SELL, HOLD 중 하나만 넣으십시오. "
            "confidence는 0-100 사이 정수여야 합니다. "
            "reason은 반드시 한국어 2문장 이상, 최소 90자 이상으로 작성하고 "
            "[핵심 투자 포인트], [리스크 요인], [종합 의견] 구조를 우선 사용하십시오. "
            "Return exactly one JSON object with keys action, confidence, reason."
        )

    def _extract_status_code(self, error: Exception, *, include_code: bool = True) -> int | None:
        """예외 객체에서 HTTP status code를 추출한다."""
        attrs = ("status_code", "http_status", "code") if include_code else ("status_code", "http_status")
        for attr in attrs:
            value = getattr(error, attr, None)
            if isinstance(value, int) and 100 <= value <= 599:
                return value
        response_obj = getattr(error, "response", None)
        status_code = getattr(response_obj, "status_code", None)
        if isinstance(status_code, int) and 100 <= status_code <= 599:
            return status_code
        match = re.search(r"\b([45][0-9]{2})\b", str(error))
        if match:
            try:
                return int(match.group(1))
            except (TypeError, ValueError):
                return None
        return None

    def _is_retryable_gpt_error(self, error_msg: str, status_code: int | None) -> bool:
        """GPT 호출 실패가 재시도 가능한 오류인지 판별한다."""
        if status_code in GPT_RETRYABLE_STATUS_CODES:
            return True
        lowered = str(error_msg or "").lower()
        return any(keyword in lowered for keyword in GPT_RETRYABLE_KEYWORDS)

    def _is_gpt_credit_exhausted_error(self, error_msg: str, status_code: int | None) -> bool:
        """GPT 오류가 크레딧/쿼터 소진에 해당하는지 판별한다."""
        lowered = str(error_msg or "").lower()
        if status_code == 402:
            return True
        return any(keyword in lowered for keyword in GPT_CREDIT_EXHAUSTED_KEYWORDS)

    async def _call_openai_chat_json(
        self,
        *,
        client,
        model: str,
        messages: list[dict[str, str]],
        timeout_value: float,
        max_tokens: int,
        reasoning_effort: str | None = None,
    ) -> str:
        """OpenAI 호환 chat.completions 호출 후 텍스트를 추출한다."""

        def _call():
            normalized_model = str(model or "").strip().lower()
            if normalized_model.startswith(("gpt-5", "gpt-6")):
                instructions = "\n\n".join(
                    message.get("content", "")
                    for message in messages
                    if message.get("role") == "system" and message.get("content")
                ).strip()
                input_text = "\n\n".join(
                    message.get("content", "")
                    for message in messages
                    if message.get("role") != "system" and message.get("content")
                ).strip()
                request_args = {
                    "model": model,
                    "instructions": instructions,
                    "input": input_text,
                    "max_output_tokens": max_tokens,
                    "store": False,
                    "text": {"verbosity": "low"},
                    "timeout": timeout_value,
                }
                if reasoning_effort is not None:
                    request_args["reasoning"] = {"effort": reasoning_effort}
            else:
                request_args = {
                    "model": model,
                    "messages": messages,
                    "timeout": timeout_value,
                    "response_format": {"type": "json_object"},
                }
                request_args["temperature"] = 0.1
                request_args["max_tokens"] = max_tokens

            last_error = None
            response = None
            for _ in range(3):
                try:
                    if normalized_model.startswith(("gpt-5", "gpt-6")):
                        response = client.responses.create(**request_args)
                    else:
                        response = client.chat.completions.create(**request_args)
                    break
                except Exception as error:
                    last_error = error
                    lowered = str(error).lower()
                    if "text" in lowered and "verbosity" in lowered and "text" in request_args:
                        request_args.pop("text", None)
                        continue
                    if "response_format" in lowered and "response_format" in request_args:
                        request_args.pop("response_format", None)
                        continue
                    if "temperature" in lowered and "temperature" in request_args:
                        request_args.pop("temperature", None)
                        continue
                    if (
                        "max_tokens" in lowered
                        and "max_completion_tokens" in lowered
                        and "max_tokens" in request_args
                    ):
                        request_args.pop("max_tokens", None)
                        request_args["max_completion_tokens"] = max_tokens
                        continue
                    if (
                        "max_completion_tokens" in lowered
                        and "max_tokens" in lowered
                        and "max_completion_tokens" in request_args
                    ):
                        request_args.pop("max_completion_tokens", None)
                        request_args["max_tokens"] = max_tokens
                        continue
                    raise

            if response is None:
                raise last_error or RuntimeError("OpenAI chat.completions 응답이 비어 있습니다.")

            if normalized_model.startswith(("gpt-5", "gpt-6")):
                if getattr(response, "status", "completed") != "completed":
                    raise RuntimeError("OpenAI VCP 응답이 완료되지 않았습니다.")
                output_text = getattr(response, "output_text", None)
                if isinstance(output_text, str) and output_text.strip():
                    return output_text

                output_items = getattr(response, "output", None)
                if isinstance(output_items, list):
                    for item in output_items:
                        content = getattr(item, "content", None)
                        extracted = extract_openai_message_text(content)
                        if extracted and extracted.strip():
                            return extracted
                        if isinstance(item, dict):
                            extracted = extract_openai_message_text(item.get("content"))
                            if extracted and extracted.strip():
                                return extracted
                return ""

            choices = getattr(response, "choices", None)
            if not choices and isinstance(response, dict):
                choices = response.get("choices")
            if not choices:
                return ""

            first_choice = choices[0]
            message_obj = getattr(first_choice, "message", None)
            if message_obj is None and isinstance(first_choice, dict):
                message_obj = first_choice.get("message")
            if message_obj is None:
                return ""

            content = getattr(message_obj, "content", None)
            if content is None and isinstance(message_obj, dict):
                content = message_obj.get("content")
            response_text = extract_openai_message_text(content)
            if response_text and response_text.strip():
                return response_text

            reasoning_content = getattr(message_obj, "reasoning_content", None)
            if reasoning_content is None and isinstance(message_obj, dict):
                reasoning_content = message_obj.get("reasoning_content")
            return extract_openai_message_text(reasoning_content)

        return await asyncio.to_thread(_call)

    async def _repair_gpt_response(
        self,
        *,
        model: str,
        response_text: str,
        timeout_value: float,
        reasoning_effort: str | None = None,
    ) -> Optional[Dict]:
        """비정형 GPT 응답을 JSON으로 보정 시도한다."""
        repair_input = str(response_text or "").strip()
        if not repair_input:
            return None
        if len(repair_input) > 4000:
            repair_input = repair_input[:4000]

        repair_messages = [
            {"role": "system", "content": self._build_gpt_repair_system_prompt()},
            {
                "role": "user",
                "content": (
                    "Previous model output:\n"
                    f"{repair_input}\n\n"
                    "Return only valid JSON."
                ),
            },
        ]
        repaired_text = await self._call_openai_chat_json(
            client=self.gpt_client,
            model=model,
            messages=repair_messages,
            timeout_value=timeout_value,
            max_tokens=800,
            reasoning_effort=reasoning_effort,
        )
        repaired_result = self._parse_json_response(str(repaired_text or ""))
        if not repaired_result:
            return None
        if is_low_quality_recommendation(repaired_result):
            return None
        repaired_result["model"] = model
        repaired_result["reasoning_effort"] = reasoning_effort
        return repaired_result
    
    async def _analyze_with_gemini(
        self,
        stock_name: str,
        stock_data: Dict,
        prompt: str | None = None,
    ) -> Optional[Dict]:
        """Gemini로 분석 (Retry Logic 적용)"""
        if not self.gemini_client:
            return None

        blocked_models = getattr(self, "gemini_blocked_models", None)
        if not isinstance(blocked_models, set):
            blocked_models = set()
            self.gemini_blocked_models = blocked_models

        resolved_prompt = prompt or self._build_vcp_prompt(stock_name, stock_data)
        base_delay = 2
        model_chain = build_gemini_retry_model_chain(app_config.VCP_GEMINI_MODEL, blocked_models)
        if not model_chain:
            logger.warning("[Gemini] 사용 가능한 모델이 없습니다. 모든 모델이 세션에서 제외되었습니다.")
            return None
        max_retries = len(model_chain) - 1


        for attempt, current_model in enumerate(model_chain):
            try:
                start = time.time()
                
                # Gemini API 호출 (동기 호출을 executor로 실행)
                def _call():
                    response = self.gemini_client.models.generate_content(
                        model=current_model,
                        contents=resolved_prompt
                    )
                    return response.text

                response_text = await asyncio.to_thread(_call)
                
                elapsed = time.time() - start
                logger.debug(f"[Gemini] {stock_name} 분석 완료 ({current_model}, {elapsed:.2f}s)")
                
                # JSON 파싱
                result = self._parse_json_response(response_text)
                if result:
                    return result

                if attempt < max_retries:
                    delay = base_delay * (2 ** attempt) + (random.randint(0, 1000) / 1000)
                    next_model = model_chain[attempt + 1]
                    logger.warning(
                        f"[Gemini] {stock_name} JSON 파싱 실패 -> {delay:.2f}초 후 재시도 "
                        f"(모델 전환: {current_model} -> {next_model}, {attempt+1}/{max_retries})"
                    )
                    await asyncio.sleep(delay)
                    continue

                logger.error(f"[Gemini] {stock_name} 분석 실패 (Final): 유효한 JSON 응답을 받지 못함")
                return result
                
            except Exception as e:
                error_msg = str(e).lower()
                status_code = self._extract_status_code(e)
                # 429: Rate Limit, 503/500: Server Error/Overloaded
                retry_conditions = ['429', 'resource exhausted', 'quota exceeded', '503', '502', '500', 'overloaded']
                is_model_unavailable = (
                    status_code in {429, 503}
                    or "resource exhausted" in error_msg
                )
                if is_model_unavailable:
                    if current_model not in blocked_models:
                        blocked_models.add(current_model)
                    logger.warning(
                        f"[Gemini] {stock_name} {current_model} 모델을 429/503 계열 오류로 세션에서 제외합니다."
                    )

                if attempt < max_retries:
                    delay = base_delay * (2 ** attempt) + (random.randint(0, 1000) / 1000)
                    next_model = model_chain[attempt + 1]
                    is_retryable = any(c in error_msg for c in retry_conditions)
                    reason = "429/503 계열 오류" if is_retryable else "분석 실패"

                    log_msg = (
                        f"[Gemini] {stock_name} {reason} ({error_msg[:50]}) -> {delay:.2f}초 후 재시도 "
                        f"(모델 전환: {current_model} -> {next_model})"
                    )
                    logger.warning(f"{log_msg} ({attempt+1}/{max_retries})")
                    await asyncio.sleep(delay)
                else:
                    logger.error(f"[Gemini] {stock_name} 분석 실패 (Final): {e}")
                    return None
        return None
    
    async def _analyze_with_gpt(
        self,
        stock_name: str,
        stock_data: Dict,
        prompt: str | None = None,
    ) -> Optional[Dict]:
        """GPT로 분석"""
        if not self.gpt_client:
            return None

        resolved_prompt = prompt or self._build_vcp_prompt(stock_name, stock_data)
        blocked_reason = str(getattr(self, "gpt_blocked_reason", "") or "").strip()
        if blocked_reason == "credit_balance_exhausted":
            logger.info("OpenAI 프로젝트 크레딧 소진으로 VCP 요청 보류")
            return None
        if blocked_reason:
            return await self._fallback_from_gpt(
                stock_name=stock_name,
                stock_data=stock_data,
                prompt=resolved_prompt,
                reason=f"GPT blocked (session cache: {blocked_reason})",
            )
        if getattr(self, "gpt_quota_exhausted", False):
            return await self._fallback_from_gpt(
                stock_name=stock_name,
                stock_data=stock_data,
                prompt=resolved_prompt,
                reason="GPT quota exhausted (session cache)",
            )
        primary_model = str(self.gpt_profile.model or "").strip()
        fallback_model = str(self.gpt_fallback_profile.model or "").strip()
        current_effort = self.gpt_profile.effort
        if not primary_model:
            logger.warning("[GPT] VCP_GPT_MODEL 이 비어 있어 GPT 분석을 건너뜁니다.")
            return await self._fallback_from_gpt(
                stock_name=stock_name,
                stock_data=stock_data,
                prompt=resolved_prompt,
                reason="VCP_GPT_MODEL not configured",
            )
        current_model = primary_model
        max_attempts = max(1, int(getattr(app_config, "VCP_GPT_MAX_ATTEMPTS", 3)))
        request_timeout = float(getattr(app_config, "VCP_GPT_API_TIMEOUT", 120))
        base_delay = 2
        last_error: Exception | None = None
        last_response_text = ""

        messages = [
            {"role": "system", "content": self._build_gpt_system_prompt()},
            {"role": "user", "content": resolved_prompt},
        ]

        for attempt in range(max_attempts):
            attempt_timeout = request_timeout + (attempt * 10.0)
            try:
                start = time.time()
                response_text = await self._call_openai_chat_json(
                    client=self.gpt_client,
                    model=current_model,
                    messages=messages,
                    timeout_value=attempt_timeout,
                    max_tokens=900,
                    reasoning_effort=current_effort,
                )
                last_response_text = str(response_text or "")
                elapsed = time.time() - start
                logger.debug(
                    f"[GPT] {stock_name} 분석 완료 "
                    f"(model={current_model}, {elapsed:.2f}s, attempt={attempt+1}/{max_attempts})"
                )

                if is_prompt_echo_response(last_response_text):
                    logger.warning(
                        f"[GPT] {stock_name} 프롬프트 에코/메타 응답 감지 "
                        f"(model={current_model}, attempt={attempt+1})"
                    )
                else:
                    result = self._parse_json_response(last_response_text)
                    if result and not is_low_quality_recommendation(result):
                        result["model"] = current_model
                        result["reasoning_effort"] = current_effort
                        return result

                    repaired_result = await self._repair_gpt_response(
                        model=current_model,
                        response_text=last_response_text,
                        timeout_value=attempt_timeout,
                        reasoning_effort=current_effort,
                    )
                    if repaired_result:
                        logger.info(
                            f"[GPT] {stock_name} JSON 보정 성공 "
                            f"(model={current_model}, attempt={attempt+1})"
                        )
                        return repaired_result

                    if result and is_low_quality_recommendation(result):
                        logger.warning(
                            f"[GPT] {stock_name} 응답 품질 미달 "
                            f"(model={current_model}, attempt={attempt+1})"
                        )
                    else:
                        logger.warning(
                            f"[GPT] {stock_name} JSON 파싱 실패 "
                            f"(model={current_model}, attempt={attempt+1})"
                        )
            except Exception as error:
                if getattr(error, "code", None) == "credit_balance_exhausted":
                    self.gpt_blocked_reason = "credit_balance_exhausted"
                    logger.warning("OpenAI 프로젝트 크레딧 소진으로 VCP 분석을 중단합니다.")
                    return None
                last_error = error
                status_code = self._extract_status_code(error)
                error_msg = str(error or "")
                retryable = self._is_retryable_gpt_error(error_msg, status_code)
                credit_exhausted = self._is_gpt_credit_exhausted_error(error_msg, status_code)

                if credit_exhausted:
                    self.gpt_quota_exhausted = True
                    self.gpt_blocked_reason = (
                        f"quota-like-{status_code}" if status_code is not None else "quota-like"
                    )
                    logger.warning(
                        f"[GPT] {stock_name} 크레딧/쿼터 소진 감지. "
                        "z.ai fallback으로 전환합니다."
                    )
                    return await self._fallback_from_gpt(
                        stock_name=stock_name,
                        stock_data=stock_data,
                        prompt=resolved_prompt,
                        reason=f"GPT credit exhausted ({status_code or 'unknown'})",
                    )

                if (
                    status_code in GPT_FALLBACK_TRIGGER_STATUS_CODES
                    and fallback_model
                    and fallback_model != current_model
                ):
                    logger.warning(
                        f"[GPT] {stock_name} {status_code} 응답으로 모델 전환 "
                        f"({current_model} -> {fallback_model})"
                    )
                    current_model = fallback_model
                    current_effort = self.gpt_fallback_profile.effort

                if not retryable:
                    logger.error(
                        f"[GPT] {stock_name} 재시도 불가 오류: {error} "
                        f"(model={current_model}, attempt={attempt+1}/{max_attempts})"
                    )
                    return None

                logger.warning(
                    f"[GPT] {stock_name} 재시도 가능 오류: {error} "
                    f"(model={current_model}, attempt={attempt+1}/{max_attempts})"
                )

            if attempt >= max_attempts - 1:
                break

            delay = base_delay * (2 ** attempt) + (random.randint(0, 1000) / 1000)
            logger.warning(
                f"[GPT] {stock_name} {delay:.2f}초 후 재시도 "
                f"(model={current_model}, next_attempt={attempt+2}/{max_attempts})"
            )
            await asyncio.sleep(delay)

        if last_response_text:
            logger.error(f"[GPT] {stock_name} 최종 JSON 파싱 실패: {last_response_text[:300]}...")
        elif last_error is not None:
            logger.error(f"[GPT] {stock_name} 분석 실패(최종): {last_error}")
        else:
            logger.error(f"[GPT] {stock_name} 분석 실패: 빈 응답")
        return None
    
    def _expire_session_blocks(self) -> None:
        """세션 차단 플래그를 처음 관측한 시각에서 TTL 이 지나면 모두 비운다 [VCP-041].

        싱글톤 분석기가 워커 수명 동안 살아 있어 차단이 재기동 전까지 남던 것을 막는다.
        """
        # ponytail: 만료는 종목 경계에서만 판정하므로 실제 차단은 TTL + 종목 하나의 분석 시간까지 늘 수 있고,
        # 플래그 전체가 시계 하나를 써서 창 끝 무렵에 새로 켠 차단도 함께 풀린다(재호출 한 번 뒤 다시 막힌다)
        blocked = bool(getattr(self, "gemini_blocked_models", None)) or any(
            getattr(self, name, None)
            for name in (
                "gpt_quota_exhausted",
                "gpt_blocked_reason",
                "zai_disabled_reason",
            )
        )
        if not blocked:
            self._session_blocks_since = None
            return
        now = time.monotonic()
        since = getattr(self, "_session_blocks_since", None)
        if since is None:
            self._session_blocks_since = now
            return
        if now - since < LLM_THRESHOLD.SESSION_BLOCK_TTL_SECONDS:
            return
        logger.info(
            "VCP 분석기 세션 차단 해제: gemini=%s, gpt=%s, zai=%s",
            sorted(getattr(self, "gemini_blocked_models", None) or []),
            getattr(self, "gpt_blocked_reason", None),
            getattr(self, "zai_disabled_reason", None),
        )
        # 진행 중인 호출이 같은 집합을 쥐고 있으므로 새로 만들지 않고 비운다
        if isinstance(getattr(self, "gemini_blocked_models", None), set):
            self.gemini_blocked_models.clear()
        else:
            self.gemini_blocked_models = set()
        self.gpt_quota_exhausted = False
        self.gpt_blocked_reason = None
        self.zai_disabled_reason = None
        self._session_blocks_since = None

    def _parse_json_response(self, text: str) -> Optional[Dict]:
        """LLM 응답에서 JSON 추출"""
        return parse_json_response(text)
    
    async def _analyze_with_claude(
        self, stock_name: str, stock_data: Dict, _prompt: str | None = None,
        *, client: httpx.AsyncClient | None = None,
    ) -> Optional[Dict]:
        if self.claude_profile is None:
            return None
        return await analyze_with_claude({**stock_data, "name": stock_name}, self._claude_key, self.claude_profile, client)

    async def _analyze_with_codex(
        self, stock_name: str, stock_data: Dict, prompt: str | None = None,
    ) -> Dict | None:
        return await analyze_with_codex({**stock_data, "name": stock_name}, self.gpt_profile.model, self.gpt_profile.effort)

    async def analyze_stock(self, stock_name: str, stock_data: Dict, *, claude_client: httpx.AsyncClient | None = None) -> Dict:
        """단일 종목 멀티 AI 분석 (Gemini + GPT 동시 실행 - 병렬 처리)"""
        self._expire_session_blocks()
        try:
            second = self._analyze_with_gpt
            if self.second_provider == "claude":
                second = partial(self._analyze_with_claude, client=claude_client)
            elif self.second_provider == "codex":
                second = self._analyze_with_codex
            return await orchestrate_stock_analysis_impl(
                stock_name=stock_name,
                stock_data=stock_data,
                providers=self.providers,
                second_provider=self.second_provider,
                build_prompt_fn=self._build_vcp_prompt,
                analyze_with_gemini_fn=self._analyze_with_gemini,
                analyze_with_gpt_fn=second,
                logger=logger,
            )
        finally:
            # 배치의 마지막 종목에서 켠 차단도 여기서 시각을 남겨야 다음 배치 전에 풀린다
            self._expire_session_blocks()
    
    async def _analyze_with_zai(
        self,
        stock_name: str,
        stock_data: Dict,
        prompt: str | None = None,
    ) -> Optional[Dict]:
        """Z.ai(OpenAI 호환)로 분석."""
        zai_client = getattr(self, "zai_client", None)
        if not zai_client:
            return None

        disabled_reason = str(getattr(self, "zai_disabled_reason", "") or "").strip()
        if disabled_reason:
            logger.warning(f"[Z.ai] {stock_name} 세션 비활성화 상태로 건너뜀: {disabled_reason}")
            fallback_result = build_vcp_rule_based_recommendation(
                stock_name=stock_name,
                stock_data=stock_data,
            )
            logger.warning(
                f"[Z.ai] {stock_name} 세션 비활성화로 규칙 기반 fallback 사용: "
                f"{fallback_result.get('action')} ({fallback_result.get('confidence')}%)"
            )
            return fallback_result

        try:
            resolved_prompt = prompt or self._build_vcp_prompt(stock_name, stock_data)
            model_chain = build_model_chain(app_config.ZAI_MODEL, ZAI_FALLBACK_MODEL_CHAIN)
            if not model_chain:
                logger.warning("[Z.ai] 사용 가능한 모델이 없습니다.")
                fallback_result = build_vcp_rule_based_recommendation(
                    stock_name=stock_name,
                    stock_data=stock_data,
                )
                logger.warning(
                    f"[Z.ai] {stock_name} 모델 체인 소진으로 규칙 기반 fallback 사용: "
                    f"{fallback_result.get('action')} ({fallback_result.get('confidence')}%)"
                )
                return fallback_result

            # 요청사항: 재시도는 동일 모델 반복이 아닌 모델 전환 기반으로 수행
            request_timeout = float(getattr(app_config, "VCP_ZAI_API_TIMEOUT", 180))
            last_response_text = ""
            last_error: Exception | None = None


            for model_idx, model in enumerate(model_chain):
                same_model_echo_retries_used = 0
                same_model_echo_retries_max = 2

                start = time.time()
                attempt_timeout = request_timeout

                def _call(
                    messages: list[dict[str, str]],
                    use_json_mode: bool,
                    max_tokens: int = 2500,
                    timeout_value: float = request_timeout,
                    temperature: float = 0.0,
                ):
                    request_args = {
                        "model": model,
                        "messages": messages,
                        "temperature": temperature,
                        "max_tokens": max_tokens,
                        "timeout": timeout_value,
                    }
                    if use_json_mode:
                        request_args["response_format"] = {"type": "json_object"}

                    try:
                        response = zai_client.chat.completions.create(**request_args)
                    except Exception as error:
                        message = str(error).lower()
                        if use_json_mode and "response_format" in message:
                            request_args.pop("response_format", None)
                            response = zai_client.chat.completions.create(**request_args)
                        else:
                            raise

                    choices = getattr(response, "choices", None)
                    if not choices and isinstance(response, dict):
                        choices = response.get("choices")
                    if not choices:
                        return ""

                    first_choice = choices[0]
                    message_obj = getattr(first_choice, "message", None)
                    if message_obj is None and isinstance(first_choice, dict):
                        message_obj = first_choice.get("message")
                    if message_obj is None:
                        return ""

                    content = getattr(message_obj, "content", None)
                    if content is None and isinstance(message_obj, dict):
                        content = message_obj.get("content")
                    response_text = extract_openai_message_text(content)
                    if response_text and response_text.strip():
                        return _restore_zai_prefill(response_text)

                    reasoning_content = getattr(message_obj, "reasoning_content", None)
                    if reasoning_content is None and isinstance(message_obj, dict):
                        reasoning_content = message_obj.get("reasoning_content")
                    response_text = extract_openai_message_text(reasoning_content)
                    if response_text and response_text.strip():
                        return _restore_zai_prefill(response_text)

                    return ""

                primary_messages = [
                    {
                        "role": "system",
                        "content": (
                            "당신은 한국 주식 기술적 분석가입니다. "
                            "반드시 JSON 객체 1개만 출력하고 코드블록/설명문/마크다운을 금지합니다. "
                            "JSON 외 텍스트를 단 한 글자도 출력하지 말고, 반드시 '{'로 시작해 '}'로 끝내십시오. "
                            "reason은 반드시 한국어로 상세하게 작성하십시오. "
                            "reason은 최소 2문장, 최소 90자 이상이어야 합니다. "
                            "가능하면 아래 섹션 구조를 포함하십시오: "
                            "[핵심 투자 포인트], [리스크 요인], [종합 의견]. "
                            "You are a technical analyst. "
                            "Return exactly one compact JSON object and nothing else. "
                            "Required keys: action, confidence, reason. "
                            "action must be BUY, SELL, or HOLD. "
                            "confidence must be an integer 0-100. "
                            "reason must be detailed Korean analysis with at least two sentences."
                        ),
                    },
                    {"role": "user", "content": resolved_prompt},
                    {"role": "assistant", "content": '{"action":"'},
                ]
                try:
                    response_text = await asyncio.to_thread(
                        _call,
                        primary_messages,
                        True,
                        2500,
                        attempt_timeout,
                    )
                    last_response_text = str(response_text or "")

                    elapsed = time.time() - start
                    logger.debug(
                        f"[Z.ai] {stock_name} 분석 완료 "
                        f"(model={model}, {elapsed:.2f}s, attempt=1, "
                        f"timeout={attempt_timeout:.0f}s)"
                    )

                    if is_prompt_echo_response(last_response_text):
                        logger.warning(
                            f"[Z.ai] {stock_name} 프롬프트 에코/메타 응답 감지 "
                            f"(model={model}, attempt=1)"
                        )
                        recovered_text: str | None = None
                        while same_model_echo_retries_used < same_model_echo_retries_max:
                            same_model_echo_retries_used += 1
                            # 결정론적 echo를 깨기 위해 retry마다 temperature를 점진적으로 올린다.
                            retry_temperature = 0.3 + 0.2 * (same_model_echo_retries_used - 1)
                            logger.info(
                                f"[Z.ai] {stock_name} 같은 모델로 재시도 "
                                f"(model={model}, retry={same_model_echo_retries_used}/{same_model_echo_retries_max}, temp={retry_temperature:.1f})"
                            )
                            try:
                                retry_text = await asyncio.to_thread(
                                    _call,
                                    primary_messages,
                                    True,
                                    2500,
                                    attempt_timeout,
                                    retry_temperature,
                                )
                            except Exception as retry_error:
                                logger.warning(
                                    f"[Z.ai] {stock_name} 재시도 호출 실패: {retry_error}"
                                )
                                retry_text = ""
                            retry_text = str(retry_text or "")
                            if retry_text and not is_prompt_echo_response(retry_text):
                                recovered_text = retry_text
                                break
                        if recovered_text is not None:
                            last_response_text = recovered_text
                            # 재시도 응답으로 정상 흐름 재진입을 위해 아래 파싱 단계로 이어진다.
                        else:
                            if model_idx < len(model_chain) - 1:
                                next_model = model_chain[model_idx + 1]
                                logger.warning(
                                    f"[Z.ai] {stock_name} 재시도도 메타 응답이라 모델 전환 "
                                    f"({model} -> {next_model})"
                                )
                            else:
                                self.zai_disabled_reason = "prompt-echo responses"
                                logger.warning(
                                    f"[Z.ai] {stock_name} 마지막 모델 {model} 재시도까지 메타 응답이 반복되어 "
                                    "이번 세션에서 Z.ai를 비활성화합니다."
                                )
                            if model_idx < len(model_chain) - 1:
                                continue
                            break

                    result = self._parse_json_response(last_response_text)
                    quality_low = False
                    if result:
                        if not is_low_quality_recommendation(result):
                            return result
                        quality_low = True
                        logger.warning(
                            f"[Z.ai] {stock_name} 응답 품질 미달 감지. "
                            f"모델 전환 후보로 표시합니다 (model={model}, attempt=1)"
                        )

                    # 1차 응답이 JSON이 아니거나 품질 미달일 경우, 동일 모델에 JSON 보정 요청을 추가로 수행한다.
                    if (not quality_low) and last_response_text.strip():
                        repair_input = last_response_text.strip()
                        if len(repair_input) > 4000:
                            repair_input = repair_input[:4000]

                        repair_messages = [
                            {
                                "role": "system",
                                "content": (
                                    "당신은 주식 분석 텍스트를 JSON으로 정규화하는 변환기입니다. "
                                    "출력은 JSON 객체 1개만 허용됩니다. "
                                    "JSON 외 텍스트를 단 한 글자도 출력하지 말고, 반드시 '{'로 시작해 '}'로 끝내십시오. "
                                    "reason은 반드시 한국어로 상세하게 작성하십시오. "
                                    "reason은 최소 2문장, 최소 90자 이상이어야 합니다. "
                                    "가능하면 [핵심 투자 포인트], [리스크 요인], [종합 의견] 섹션을 포함하십시오. "
                                    "You convert stock analysis text into strict JSON only. "
                                    "Return exactly one JSON object with keys: action, confidence, reason. "
                                    "action must be BUY, SELL, or HOLD. confidence must be integer 0-100. "
                                    "reason must be detailed Korean analysis with at least two sentences."
                                ),
                            },
                            {
                                "role": "user",
                                "content": (
                                    "Previous model output:\n"
                                    f"{repair_input}\n\n"
                                    "Return only valid JSON."
                                ),
                            },
                            {"role": "assistant", "content": '{"action":"'},
                        ]
                        repaired_text = await asyncio.to_thread(
                            _call,
                            repair_messages,
                            True,
                            2000,
                            attempt_timeout,
                        )
                        repaired_result = self._parse_json_response(str(repaired_text or ""))
                        if repaired_result:
                            if not is_low_quality_recommendation(repaired_result):
                                logger.info(
                                    f"[Z.ai] {stock_name} JSON 변환 보정 성공 "
                                    f"(model={model}, attempt=1)"
                                )
                                return repaired_result
                            quality_low = True
                            logger.warning(
                                f"[Z.ai] {stock_name} JSON 보정 응답도 품질 미달입니다 "
                                f"(model={model}, attempt=1)"
                            )

                    if quality_low:
                        if model_idx < len(model_chain) - 1:
                            next_model = model_chain[model_idx + 1]
                            logger.warning(
                                f"[Z.ai] {stock_name} 응답 품질 미달로 모델 전환 "
                                f"({model} -> {next_model})"
                            )
                        else:
                            logger.warning(
                                f"[Z.ai] {stock_name} 마지막 모델 {model}도 응답 품질 미달로 "
                                "추가 모델 전환 없이 fallback으로 종료합니다."
                            )
                        if model_idx < len(model_chain) - 1:
                            continue
                        break

                    if model_idx < len(model_chain) - 1:
                        next_model = model_chain[model_idx + 1]
                        logger.warning(
                            f"[Z.ai] {stock_name} JSON 파싱 실패로 모델 전환 "
                            f"({model} -> {next_model})"
                        )
                    if model_idx < len(model_chain) - 1:
                        continue
                    break
                except Exception as error:
                    last_error = error
                    elapsed = time.time() - start
                    status_code = self._extract_status_code(error, include_code=False)
                    if model_idx < len(model_chain) - 1:
                        next_model = model_chain[model_idx + 1]
                        reason = f"status={status_code}" if status_code is not None else str(error)
                        logger.warning(
                            f"[Z.ai] {stock_name} 호출 실패로 모델 전환 "
                            f"({model} -> {next_model}, reason={reason}, "
                            f"elapsed={elapsed:.2f}s, timeout={attempt_timeout:.0f}s)"
                        )
                        continue

                    logger.error(
                        f"[Z.ai] {stock_name} 호출 실패(최종): {error} "
                        f"(model={model}, elapsed={elapsed:.2f}s, timeout={attempt_timeout:.0f}s)"
                    )
                    break

            logger.warning(
                f"[Z.ai] JSON 파싱 실패 for {stock_name}. Raw Output: {last_response_text[:300]}..."
            )
            if last_error is not None:
                logger.warning(
                    f"[Z.ai] {stock_name} API 오류 이후 규칙 기반 fallback 사용: {last_error}"
                )
            fallback_result = build_vcp_rule_based_recommendation(
                stock_name=stock_name,
                stock_data=stock_data,
            )
            logger.warning(
                f"[Z.ai] {stock_name} 규칙 기반 fallback 사용: "
                f"{fallback_result.get('action')} ({fallback_result.get('confidence')}%)"
            )
            return fallback_result
        except Exception as e:
            logger.error(f"[Z.ai] {stock_name} 분석 실패(예외): {e}")
            fallback_result = build_vcp_rule_based_recommendation(
                stock_name=stock_name,
                stock_data=stock_data,
            )
            logger.warning(
                f"[Z.ai] {stock_name} 예외 발생으로 규칙 기반 fallback 사용: "
                f"{fallback_result.get('action')} ({fallback_result.get('confidence')}%)"
            )
            return fallback_result

    async def _fallback_from_gpt(
        self,
        *,
        stock_name: str,
        stock_data: Dict,
        prompt: str,
        reason: str,
    ) -> Optional[Dict]:
        """GPT 크레딧/쿼터 소진 시 z.ai로 폴백 분석."""
        normalized_providers = [normalize_provider_name(provider) for provider in getattr(self, "providers", [])]
        if "zai" not in normalized_providers:
            logger.error(
                f"[GPT fallback] {stock_name} 폴백 불가: "
                f"VCP_AI_PROVIDERS에 z.ai가 없습니다. ({reason})"
            )
            return None
        if not getattr(self, "zai_client", None):
            logger.error(
                f"[GPT fallback] {stock_name} 폴백 불가: "
                f"z.ai 클라이언트 미초기화 ({reason})"
            )
            return None

        logger.warning(f"[GPT->Z.ai fallback] {stock_name} 사유: {reason}")
        return await self._analyze_with_zai(stock_name, stock_data, prompt)

    
    async def analyze_batch(self, stocks: List[Dict]) -> Dict[str, Dict]:
        """여러 종목 일괄 분석 (완전 병렬 처리 + 진행률 로그)"""
        total = len(stocks)
        concurrency = getattr(app_config, 'ANALYSIS_LLM_CONCURRENCY', 2)
        if getattr(self, "second_provider", None) == "codex":
            concurrency = 1
        logger.info(f"VCP AI 일괄 분석 시작: 총 {total}개 종목 (Concurrency: {concurrency})")

        run_batch = partial(analyze_batch_with_limit_impl, stocks=stocks, concurrency=concurrency, logger=logger)
        if stocks and getattr(self, 'second_provider', None) == 'claude':
            async with httpx.AsyncClient(trust_env=False) as client:
                results, success_count = await run_batch(analyze_stock_fn=partial(self.analyze_stock, claude_client=client))
        else:
            results, success_count = await run_batch(analyze_stock_fn=self.analyze_stock)
        logger.info(f"VCP AI 일괄 분석 종료: 성공 {success_count}/{total}건")
        return results
    
    def get_available_providers(self) -> List[str]:
        """현재 사용 가능한 AI 제공자 목록"""
        available = []
        if self.gemini_client:
            available.append('gemini')
        if self.gpt_client:
            available.append('gpt')
        if getattr(self, "second_provider", None) == "claude":
            available.append("claude")
        if getattr(self, "second_provider", None) == "codex":
            available.append("codex")
        if getattr(self, "zai_client", None):
            available.append('zai')
        return available


# 설정이 바뀌면 새 분석기부터 새 스냅샷을 사용한다.
_vcp_analyzer = None
_vcp_settings_key = None
_vcp_analyzer_lock = threading.Lock()


def get_vcp_analyzer() -> VCPMultiAIAnalyzer:
    """작업별로 일관된 설정 스냅샷을 가진 분석기를 반환한다."""
    global _vcp_analyzer, _vcp_settings_key
    with _vcp_analyzer_lock:
        settings = _VCPSettings(read_ai_settings())
        if _vcp_analyzer is None or _vcp_settings_key != settings:
            _vcp_analyzer = VCPMultiAIAnalyzer(settings)
            _vcp_settings_key = settings
        return _vcp_analyzer
