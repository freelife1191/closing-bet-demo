#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
챗봇 요청 payload 조립 유틸
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Dict, List, Optional, Tuple

from engine.constants import PERSONAL_CHAT_CONTEXT_MAX_BYTES
from services.personal_plan_chat import PersonalPlanUnavailable

from .prompts import build_system_prompt
from .storage_history_helpers import iter_model_history_text


def collect_market_context(
    bot: Any,
) -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
    """시장 게이트 데이터를 프롬프트용 컨텍스트로 정규화한다."""
    market_gate_data = bot._fetch_market_gate() or {}
    sector_scores: Dict[str, Any] = {}

    # 값은 당일 등락률(%)이다. 프롬프트가 부호로 색을 정하므로 숫자만 받는다([CHAT-031]).
    for sector in market_gate_data.get("sectors", []) or []:
        name = sector.get("name")
        try:
            change_pct = float(sector.get("change_pct"))
        except (TypeError, ValueError):
            continue
        if name is not None:
            sector_scores[str(name)] = change_pct

    market_data = {
        "kospi": market_gate_data.get("kospi_close"),
        "kosdaq": market_gate_data.get("kosdaq_close"),
        "usd_krw": market_gate_data.get("usd_krw"),
        "market_gate": market_gate_data.get("color", market_gate_data.get("status", "")),
        # 시장 현황 제목에 붙는 기준일([CHAT-031]). dataset_date 가 없으면 갱신 시각의 날짜.
        "as_of": market_gate_data.get("dataset_date") or str(market_gate_data.get("timestamp") or "")[:10] or None,
    }
    return market_gate_data, sector_scores, market_data


def compose_system_prompt(
    bot: Any,
    user_message: str,
    target_model_name: str,
    market_data: Dict[str, Any],
    sector_scores: Dict[str, Any],
    watchlist: Optional[list],
    persona: Optional[str],
    additional_context: str,
    owner_id: Optional[str] = None,
) -> str:
    """기본 프롬프트와 추가 컨텍스트를 합성한다."""
    memory_text = ""
    if hasattr(bot.memory, "format_for_prompt"):
        memory_text = bot.memory.format_for_prompt(owner_id)

    system_prompt = build_system_prompt(
        memory_text=memory_text,
        market_data=market_data,
        sector_scores=sector_scores,
        current_model=target_model_name,
        persona=persona,
        watchlist=watchlist,
    )

    stock_query_context = bot._detect_stock_query(user_message) or ""
    if stock_query_context:
        additional_context = f"{additional_context}\n\n[종목 조회 컨텍스트]\n{stock_query_context}"

    if additional_context:
        system_prompt = f"{system_prompt}\n\n{additional_context}"

    return system_prompt


def build_api_history(messages: List[dict]) -> List[dict]:
    """Gemini SDK 전달용 최소 히스토리(role/parts)로 변환."""
    api_history: list[dict] = []
    for message in messages:
        role = message.get("role")
        parts = message.get("parts")
        if role is None:
            continue
        api_history.append({"role": role, "parts": parts})
    return api_history


def build_content_parts(
    files: Optional[list],
    system_prompt: str,
    intent_instruction: str,
    user_message: str,
) -> List[Any]:
    """멀티모달 요청 body(parts)를 생성한다."""
    content_parts: list[Any] = []
    for file_obj in files or []:
        content_parts.append(file_obj)

    sections = [system_prompt]
    if intent_instruction:
        sections.append(f"[질의 의도 가이드]\n{intent_instruction}")
    sections.append(f"[사용자 메시지]: {user_message}")
    content_parts.append("\n\n".join(sections))
    return content_parts


def _remaining_context_bytes(parts: Iterable[Any], remaining: int) -> int:
    for part in parts:
        if not isinstance(part, str):
            continue
        # 인코딩하기 전 문자 수만으로 초과를 판정할 수 있다.
        if len(part) <= remaining:
            remaining -= len(part.encode("utf-8")) + 1
            if remaining >= 0:
                continue
        raise PersonalPlanUnavailable("PERSONAL_PLAN_CONTEXT_TOO_LARGE", 413,
                                      "대화 문맥이 너무 깁니다. 새 대화에서 다시 시도해 주세요.")
    return remaining


def build_chat_payload(
    bot: Any,
    user_message: str,
    session_id: str,
    target_model_name: str,
    files: Optional[list],
    watchlist: Optional[list],
    persona: Optional[str],
    owner_id: Optional[str] = None,
    *,
    personal: bool = False,
) -> Tuple[List[dict], List[Any], str]:
    """권한이 확인된 한 이력 스냅샷과 모델 요청을 조립한다."""
    snapshot = bot.history.get_owned_history(session_id, owner_id)
    if snapshot is None:
        raise ValueError("대화를 다시 선택해 주세요.")
    api_history = build_api_history(snapshot.messages)
    remaining = PERSONAL_CHAT_CONTEXT_MAX_BYTES
    if personal:
        history_parts = (part for _, parts in iter_model_history_text(api_history) for part in parts)
        remaining = _remaining_context_bytes(history_parts, remaining)
        _remaining_context_bytes((user_message,), remaining)
    market_gate_data, sector_scores, market_data = bot._collect_market_context()
    additional_context, intent_instruction = bot._build_additional_context(
        user_message=user_message,
        watchlist=watchlist,
        market_gate_data=market_gate_data,
    )

    system_prompt = bot._compose_system_prompt(
        user_message=user_message,
        target_model_name=target_model_name,
        market_data=market_data,
        sector_scores=sector_scores,
        watchlist=watchlist,
        persona=persona,
        additional_context=additional_context,
        owner_id=owner_id,
    )
    content_parts = bot._build_content_parts(
        files=files,
        system_prompt=system_prompt,
        intent_instruction=intent_instruction,
        user_message=user_message,
    )
    if personal:
        # 완성된 프롬프트에 질문이 포함되므로 이력만 차감한 예산을 넘긴다.
        _remaining_context_bytes(content_parts, remaining)
    return api_history, content_parts, snapshot.generation


__all__ = [
    "build_api_history",
    "build_chat_payload",
    "build_content_parts",
    "collect_market_context",
    "compose_system_prompt",
]

