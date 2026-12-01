#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
KR Market Chatbot Stream Helpers

챗봇 SSE 스트리밍/후처리 로직을 제공한다.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Callable, Generator

from services.kr_market_chatbot_quota_helpers import maybe_increment_chatbot_usage
from chatbot.openai_chat import AISettingsSnapshot
from chatbot.runtime_setup_service import close_request_resource


def stream_chatbot_response(
    *,
    bot: Any,
    payload: dict[str, Any],
    user_api_key: str | None,
    usage_key: str | None,
    use_free_tier: bool,
    logger: logging.Logger,
    increment_user_usage_fn: Callable[[str | None], int],
    log_activity_fn: Callable[[str, dict[str, Any], bool], None],
    ai_settings: AISettingsSnapshot | None = None,
) -> Generator[str, None, None]:
    """챗봇 스트림 응답 생성기 (SSE)."""

    def _finalize_chat_stream(
        full_response: str,
        usage_metadata: dict[str, Any],
        stream_has_error: bool,
    ) -> None:
        log_activity_fn(full_response, usage_metadata, stream_has_error)
        if ai_settings is not None and ai_settings.is_personal:
            return
        maybe_increment_chatbot_usage(
            use_free_tier=use_free_tier,
            usage_key=usage_key,
            stream_has_error=stream_has_error,
            full_response=full_response,
            increment_user_usage_fn=increment_user_usage_fn,
            logger=logger,
        )

    yield from stream_chatbot_response_chunks(
        bot=bot,
        payload=payload,
        user_api_key=user_api_key,
        usage_key=usage_key,
        logger=logger,
        on_finalize=_finalize_chat_stream,
        ai_settings=ai_settings,
    )


def stream_chatbot_response_chunks(
    bot: Any,
    payload: dict[str, Any],
    user_api_key: str | None,
    usage_key: str | None,
    logger: logging.Logger,
    on_finalize: Callable[[str, dict[str, Any], bool], None] | None = None,
    ai_settings: AISettingsSnapshot | None = None,
) -> Generator[str, None, None]:
    """챗봇 SSE chunk를 생성하고 종료 시 콜백을 호출한다."""
    full_response = ""
    usage_metadata: dict[str, Any] = {}
    stream_has_error = False
    stream_completed = False
    chunks = None
    personal = ai_settings is not None and ai_settings.is_personal
    collect_response = on_finalize is not None and not personal

    try:
        extra = {'ai_settings': ai_settings} if ai_settings is not None else {}
        chunks = bot.chat_stream(
            payload["message"],
            session_id=payload["session_id"],
            model=payload["model_name"],
            files=payload["files"] if payload["files"] else None,
            watchlist=payload["watchlist"],
            persona=payload["persona"],
            api_key=user_api_key,
            owner_id=usage_key,
            **extra,
        )
        for chunk in chunks:
            if collect_response and "chunk" in chunk:
                full_response += str(chunk["chunk"])
            if "usage_metadata" in chunk:
                usage_metadata = chunk["usage_metadata"]
            if chunk.get("error"):
                stream_has_error = True
            if chunk.get("done") is True:
                stream_completed = True

            yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"
        if not stream_completed:
            stream_has_error = True
            logger.warning("[%s] Chat stream ended without completion", usage_key)
    except GeneratorExit:
        # 클라이언트가 떠나 쓰기가 실패하면 gunicorn 이 생성기를 닫는다. 받지 못한 답에 무료 횟수를 쓰지 않는다.
        # ponytail: 쓰기 실패로만 감지한다. 마지막 쓰기(done) 뒤에 끊기면 응답 길이와 무관하게 차감된다
        stream_has_error = True
        logger.info(f"[{usage_key}] Chat stream closed by client disconnect")
        raise
    except Exception as e:
        stream_has_error = True
        if personal:
            logger.error('개인 플랜 스트림 처리 실패: %s', type(e).__name__)
            message = '개인 ChatGPT 플랜의 응답을 완료하지 못했습니다.'
        else:
            logger.error(f"[{usage_key}] Chat stream error: {e}")
            message = str(e)
        yield f"data: {json.dumps({'error': message}, ensure_ascii=False)}\n\n"
    finally:
        close_request_resource(chunks, logger)
        if on_finalize is not None:
            on_finalize(full_response, usage_metadata, stream_has_error)

