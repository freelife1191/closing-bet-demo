#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
챗봇 요청 처리 핸들러 (동기/스트림)
"""

from __future__ import annotations

import logging
from functools import partial
from typing import Any, Callable, Dict, Generator, Optional

from engine.claude_messages import ClaudeError
from engine.openai_profiles import resolve_claude_profile, resolve_openai_profile
from services.personal_plan_chat import PersonalPlanUnavailable

from .claude_chat import stream_claude_response
from .codex_chat import stream_codex_chat
from .chat_execution import run_non_stream_response, run_stream_response
from .response_flow import friendly_error_message
from .openai_chat import AISettingsSnapshot, OpenAIChatError, stream_openai_response
from .runtime_setup_service import close_request_resource


logger = logging.getLogger(__name__)


def _resolve_target_model_name(bot: Any, model: Optional[str], persona: Optional[str] = None, settings: Optional[dict] = None) -> str:
    if isinstance(settings, AISettingsSnapshot) and settings.personal_model:
        return settings.personal_model
    settings = settings or {}
    provider = settings.get('CHATBOT_AI_PROVIDER', 'gemini').lower()
    role = 'vcp_consult' if persona == 'vcp' else 'chat'
    if provider == 'codex':
        return model or 'codex'
    if provider == 'claude':
        return resolve_claude_profile(role, settings).model
    if provider == 'openai':
        return resolve_openai_profile(role, settings).model
    return model or getattr(bot, "current_model_name", "gemini-3.7-flash")


def _project_stream(
    provider, client, settings, persona, model, history, parts, session_id,
    *, before_request: Callable[[], None] | None = None,
):
    role = 'vcp_consult' if persona == 'vcp' else 'chat'
    if settings.personal_token is not None:
        validate_turn = settings.personal_validate
        if validate_turn is None:
            raise OpenAIChatError('개인 ChatGPT 플랜 연결 상태를 확인하지 못했습니다.')

        def validate_dispatch() -> None:
            if before_request is not None:
                before_request()
            validate_turn()

        return stream_openai_response(client, model, None, history, parts, session_id,
                                      before_request=validate_dispatch, on_rate_limit=settings.personal_pause)
    if provider == 'codex':
        return stream_codex_chat(history, parts, session_id, before_request,
                                 model=None if model == 'codex' else model,
                                 effort=settings.get('ADMIN_CODEX_EFFORT'))
    if provider == 'claude':
        profile = resolve_claude_profile(role, settings)
        return stream_claude_response(client, settings['ANTHROPIC_API_KEY'].strip(), model, profile.effort,
                                      history, parts, session_id, before_request=before_request)
    profile = resolve_openai_profile(role, settings)
    return stream_openai_response(client, model, profile.effort, history, parts, session_id, before_request=before_request)


def _prepare_request(
    bot: Any,
    user_message: str,
    session_id: Optional[str],
    target_model_name: str,
    files: Optional[list],
    api_key: Optional[str],
    owner_id: Optional[str],
    ai_settings: Optional[AISettingsSnapshot] = None,
) -> tuple[Optional[Any], str, Optional[str], Optional[str], Optional[str]]:
    extra = {'ai_settings': ai_settings} if ai_settings is not None else {}
    return bot._prepare_chat_request(
        user_message=user_message,
        session_id=session_id,
        target_model_name=target_model_name,
        files=files,
        api_key=api_key,
        owner_id=owner_id,
        **extra,
    )


def handle_chat(
    bot: Any,
    user_message: str,
    session_id: str = None,
    model: str = None,
    files: list = None,
    watchlist: list = None,
    persona: str = None,
    api_key: str = None,
    owner_id: str = None,
    ai_settings: Optional[AISettingsSnapshot] = None,
) -> Dict[str, Any]:
    """비스트림 채팅 처리."""
    from engine.openai_profiles import read_ai_settings
    settings = ai_settings if ai_settings is not None else AISettingsSnapshot(read_ai_settings())
    provider = settings.get('CHATBOT_AI_PROVIDER', 'gemini').lower()
    target_model_name = _resolve_target_model_name(bot, model, persona, settings)
    active_client, resolved_session_id, client_error, command_response, command_error = _prepare_request(
        bot=bot,
        user_message=user_message,
        session_id=session_id,
        target_model_name=target_model_name,
        files=files,
        api_key=api_key,
        owner_id=owner_id,
        ai_settings=settings,
    )

    if client_error:
        return {"response": client_error, "session_id": resolved_session_id}
    if command_response is not None or command_error:
        if settings.owns_request_client:
            close_request_resource(active_client, logger)
        return {"response": command_response if command_response is not None else command_error, "session_id": resolved_session_id}

    try:
        api_history, content_parts, generation = bot._build_chat_payload(
            user_message=user_message,
            session_id=resolved_session_id,
            target_model_name=target_model_name,
            files=files,
            watchlist=watchlist,
            persona=persona,
            owner_id=owner_id,
            personal=settings.personal_token is not None,
        )
        verify_history = partial(bot._verify_chat_history, resolved_session_id, owner_id, generation)
        if provider in {'openai', 'claude', 'codex'}:
            stream = _project_stream(
                provider, active_client, settings, persona, target_model_name, api_history, content_parts,
                resolved_session_id, before_request=verify_history,
            )
            while True:
                try:
                    next(stream)
                except StopIteration as finished:
                    bot_response, usage_metadata = finished.value
                    break
        else:
            bot_response, usage_metadata = run_non_stream_response(
                active_client=active_client,
                target_model_name=target_model_name,
                api_history=api_history,
                content_parts=content_parts,
                normalize_response=bot._normalize_markdown_response,
                before_request=verify_history,
            )
        bot._persist_chat_history(resolved_session_id, user_message, files, bot_response, generation=generation)
        return {
            "response": bot_response,
            "session_id": resolved_session_id,
            "usage_metadata": usage_metadata,
        }
    except Exception as error:
        logger.error("Chat handler error: %s", type(error).__name__ if settings.personal_token is not None else error)
        if provider in {'openai', 'claude', 'codex'}:
            return {'response': f'⚠️ {error}' if isinstance(error, (ValueError, ClaudeError, OpenAIChatError, PersonalPlanUnavailable)) else '⚠️ AI 응답을 생성하지 못했습니다. 잠시 후 다시 시도해 주세요.', 'session_id': resolved_session_id}
        return {
            "response": friendly_error_message(
                str(error),
                "⚠️ 응답 생성 중 오류가 발생했습니다: ",
            ),
            "session_id": resolved_session_id,
        }
    finally:
        if settings.owns_request_client:
            close_request_resource(active_client, logger)


def _command_stream_terminal_event(
    session_id: str,
    command_response: Optional[str],
    command_error: Optional[str],
) -> list[dict[str, Any]]:
    message = command_error or command_response or ""
    events = []
    if message:
        events.append(
            {
                "chunk": message,
                "answer_chunk": message,
                "session_id": session_id,
            }
        )
    events.append({"done": True, "session_id": session_id})
    return events


def handle_chat_stream(
    bot: Any,
    user_message: str,
    session_id: str = None,
    model: str = None,
    files: list = None,
    watchlist: list = None,
    persona: str = None,
    api_key: str = None,
    owner_id: str = None,
    ai_settings: Optional[AISettingsSnapshot] = None,
) -> Generator[Dict[str, Any], None, None]:
    """스트림 채팅 처리."""
    from engine.openai_profiles import read_ai_settings
    settings = ai_settings if ai_settings is not None else AISettingsSnapshot(read_ai_settings())
    provider = settings.get('CHATBOT_AI_PROVIDER', 'gemini').lower()
    target_model_name = _resolve_target_model_name(bot, model, persona, settings)
    active_client, resolved_session_id, client_error, command_response, command_error = _prepare_request(
        bot=bot,
        user_message=user_message,
        session_id=session_id,
        target_model_name=target_model_name,
        files=files,
        api_key=api_key,
        owner_id=owner_id,
        ai_settings=settings,
    )

    if client_error:
        yield {"error": client_error, "session_id": resolved_session_id, "done": True}
        return
    if command_response is not None or command_error:
        if settings.owns_request_client:
            close_request_resource(active_client, logger)
        for event in _command_stream_terminal_event(
            session_id=resolved_session_id,
            command_response=command_response,
            command_error=command_error,
        ):
            yield event
        return

    try:
        api_history, content_parts, generation = bot._build_chat_payload(
            user_message=user_message,
            session_id=resolved_session_id,
            target_model_name=target_model_name,
            files=files,
            watchlist=watchlist,
            persona=persona,
            owner_id=owner_id,
            personal=settings.personal_token is not None,
        )
        verify_history = partial(bot._verify_chat_history, resolved_session_id, owner_id, generation)

        if provider in {'openai', 'claude', 'codex'}:
            bot_response, usage_metadata = yield from _project_stream(
                provider, active_client, settings, persona, target_model_name, api_history, content_parts,
                resolved_session_id, before_request=verify_history,
            )
            stream_error = None
        else:
            bot_response, usage_metadata, stream_error = yield from run_stream_response(
                active_client=active_client,
                target_model_name=target_model_name,
                api_history=api_history,
                content_parts=content_parts,
                session_id=resolved_session_id,
                user_id=bot.user_id,
                logger=logger,
                normalize_response=bot._normalize_markdown_response,
                before_request=verify_history,
            )

        if stream_error:
            yield {"error": stream_error, "session_id": resolved_session_id, "done": True}
            return

        bot._persist_chat_history(resolved_session_id, user_message, files, bot_response or "", generation=generation)
        if usage_metadata:
            yield {"usage_metadata": usage_metadata, "session_id": resolved_session_id}
        yield {"done": True, "session_id": resolved_session_id}
    except Exception as error:
        logger.error("Chat stream handler error: %s", type(error).__name__ if settings.personal_token is not None else error)
        if provider in {'openai', 'claude', 'codex'}:
            message = f'⚠️ {error}' if isinstance(error, (ValueError, ClaudeError, OpenAIChatError, PersonalPlanUnavailable)) else '⚠️ AI 응답을 생성하지 못했습니다. 잠시 후 다시 시도해 주세요.'
            terminal = {'error': message, 'session_id': resolved_session_id, 'done': True}
            if isinstance(error, PersonalPlanUnavailable):
                terminal.update(error.response_details())
            yield terminal
            return
        yield {
            "error": friendly_error_message(
                str(error),
                "⚠️ 스트리밍 응답 생성 중 오류가 발생했습니다: ",
            ),
            "session_id": resolved_session_id,
            "done": True,
        }
    finally:
        if settings.owns_request_client:
            close_request_resource(active_client, logger)


__all__ = [
    "handle_chat",
    "handle_chat_stream",
]

