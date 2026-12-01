#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
KRStockChatbot payload/system prompt 래퍼 믹스인.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .data_service import fetch_jongga_data as _fetch_jongga_data_impl
from .payload_service import (
    build_chat_payload as _build_chat_payload_impl,
    build_content_parts as _build_content_parts_impl,
    compose_system_prompt as _compose_system_prompt_impl,
)

BASE_DIR = Path(__file__).parent.parent
DATA_DIR = BASE_DIR / "data"


class CorePayloadMixin:
    """`KRStockChatbot`의 payload/system prompt 래퍼."""

    def _compose_system_prompt(
        self,
        user_message: str,
        target_model_name: str,
        market_data: Dict[str, Any],
        sector_scores: Dict[str, Any],
        watchlist: Optional[list],
        persona: Optional[str],
        additional_context: str,
        owner_id: Optional[str] = None,
    ) -> str:
        """기본 시스템 프롬프트 + 질의별 컨텍스트 병합."""
        return _compose_system_prompt_impl(
            bot=self,
            user_message=user_message,
            target_model_name=target_model_name,
            market_data=market_data,
            sector_scores=sector_scores,
            watchlist=watchlist,
            persona=persona,
            additional_context=additional_context,
            owner_id=owner_id,
        )

    def _build_content_parts(
        self,
        files: Optional[list],
        system_prompt: str,
        intent_instruction: str,
        user_message: str,
    ) -> List[Any]:
        """멀티모달 요청 payload(parts) 생성."""
        return _build_content_parts_impl(
            files=files,
            system_prompt=system_prompt,
            intent_instruction=intent_instruction,
            user_message=user_message,
        )

    def _build_chat_payload(
        self,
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
        """챗/스트림 공통 모델 입력과 이력 세대를 구성한다."""
        return _build_chat_payload_impl(
            bot=self,
            user_message=user_message,
            session_id=session_id,
            target_model_name=target_model_name,
            files=files,
            watchlist=watchlist,
            persona=persona,
            owner_id=owner_id,
            personal=personal,
        )

    def _verify_chat_history(self, session_id: str, owner_id: str | None, generation: str) -> None:
        if not self.history.matches_owned_generation(session_id, owner_id, generation):
            raise ValueError("대화 이력이 변경되었습니다. 다시 시도해 주세요.")

    def _fetch_jongga_data(self) -> str:
        """jongga_v2_latest.json에서 최신 S/A급 종목 조회"""
        return _fetch_jongga_data_impl(DATA_DIR)
