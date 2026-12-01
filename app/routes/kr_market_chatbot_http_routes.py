#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
KR Market Chatbot HTTP Routes

챗봇 관련 엔드포인트 등록을 담당한다.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager, nullcontext
from typing import Any, Callable
from uuid import UUID

from flask import Response, current_app, g, jsonify, request, stream_with_context
from werkzeug.exceptions import RequestEntityTooLarge

from app.routes.route_execution import execute_json_route as _execute_json_route
from app.routes.route_guards import require_admin
from engine.codex_subscription import CODEX_CHAT_MODELS
from engine.constants import CHATBOT_JSON_MAX_BYTES, PERSONAL_CHAT_MESSAGE_MAX_BYTES
from engine.openai_profiles import OPENAI_EFFORTS, resolve_codex_vcp_consult_model
from services.admin_helpers import is_admin_email
from services.kr_market_chatbot_quota_helpers import requires_chatbot_model_response
from services.personal_plan_chat import PersonalPlanBackend, PersonalPlanTurn, PersonalPlanUnavailable, personal_plan_store
from services.kr_market_chatbot_service import (
    check_chatbot_quota_guard,
    detect_chatbot_device_type,
    extract_chatbot_client_ip,
    handle_chatbot_history_request,
    handle_chatbot_profile_request,
    handle_chatbot_sessions_request,
    parse_chatbot_request_payload,
    parse_chatbot_watchlist_query,
    resolve_chatbot_owner_id,
    resolve_chatbot_usage_context,
    stream_chatbot_response,
)

def _admin_codex_enabled(settings: Any) -> bool:
    return settings.get('ADMIN_CODEX_CHAT_ENABLED', '').strip().lower() == 'true' and is_admin_email(g.get('user_email'))


def _build_chatbot_activity_logger(logger: Any) -> Callable[..., None]:
    activity_logger_instance: Any | None = None
    try:
        from services.activity_logger import activity_logger as _activity_logger

        activity_logger_instance = _activity_logger
    except Exception as error:
        logger.warning(f"Activity logger unavailable: {error}")

    def _log_chatbot_activity(
        usage_key: str | None,
        session_id: str | None,
        model_name: str | None,
        message: str,
        full_response: str,
        usage_metadata: dict[str, Any],
        has_files: bool,
    ) -> None:
        if activity_logger_instance is None:
            return

        try:
            ua_string = request.user_agent.string or ""
            activity_logger_instance.log_action(
                user_id=usage_key,
                action="CHAT_MESSAGE",
                details={
                    "session_id": session_id,
                    "model": model_name,
                    "user_message": message[:2000] if message else "",
                    "bot_response": full_response[:2000] if full_response else "",
                    "token_usage": usage_metadata,
                    "has_files": has_files,
                    "device": detect_chatbot_device_type(
                        platform=request.user_agent.platform,
                        ua_string=ua_string,
                    ),
                    "user_agent": ua_string[:150],
                },
                ip_address=extract_chatbot_client_ip(
                    forwarded_for=request.headers.get("X-Forwarded-For"),
                    remote_addr=request.remote_addr,
                ),
            )
        except Exception as e:
            logger.error(f"[{usage_key}] Chat log error: {e}")

    return _log_chatbot_activity


@contextmanager
def _personal_write_lock(owner_id: str) -> Iterator[None]:
    store = personal_plan_store(current_app.extensions)
    if store is None:
        raise PersonalPlanUnavailable('PERSONAL_PLAN_UNAVAILABLE', 503, '개인 대화를 변경할 수 없습니다.')
    with store.try_lock_owner(owner_id) as acquired:
        if not acquired:
            raise PersonalPlanUnavailable('PERSONAL_PLAN_BUSY', 409, '진행 중인 개인 플랜 작업이 끝난 뒤 다시 시도해 주세요.')
        yield


def _personal_error(error: PersonalPlanUnavailable) -> tuple[Response, int]:
    response = jsonify({'error': str(error), **error.response_details()})
    response.headers['Cache-Control'] = 'no-store'
    if error.retry_after is not None:
        response.headers['Retry-After'] = str(error.retry_after)
    return response, error.status


def _run_history_request(operation: Callable[[str | None], tuple[int, dict[str, Any]]]) -> tuple[Response, int]:
    private = request.args.get('ai_source') == 'personal_plan'
    if private:
        owner_id = g.get('personal_plan_owner')
        if not owner_id:
            return _personal_error(PersonalPlanUnavailable('LOGIN_REQUIRED', 401, '개인 대화를 보려면 서비스에 다시 로그인해 주세요.'))
    else:
        owner_id = resolve_chatbot_owner_id(user_email=g.get('user_email'), session_id_header=g.get('session_id'))

    try:
        with _personal_write_lock(owner_id) if private and request.method in {'POST', 'DELETE'} else nullcontext():
            status, payload = operation(owner_id)
    except PersonalPlanUnavailable as error:
        return _personal_error(error)
    response = jsonify(payload)
    if private:
        response.headers['Cache-Control'] = 'no-store'
    return response, int(status)


def _register_chatbot_welcome_session_routes(kr_bp: Any, *, logger: Any) -> None:
    @kr_bp.route("/chatbot/welcome", methods=["GET"])
    def kr_chatbot_welcome():
        def _handler():
            from chatbot import get_chatbot

            bot = get_chatbot()
            msg = bot.get_welcome_message()
            return jsonify({"message": msg})

        return _execute_json_route(handler=_handler, logger=logger, error_label="Chatbot welcome error")

    @kr_bp.route("/chatbot/sessions", methods=["GET", "POST"])
    def kr_chatbot_sessions():
        def _operation(owner_id: str | None) -> tuple[int, dict[str, Any]]:
            from chatbot import get_chatbot

            return handle_chatbot_sessions_request(
                bot=get_chatbot(),
                method=request.method,
                owner_id=owner_id,
                req_data=request.get_json(silent=True) or {},
            )

        return _execute_json_route(handler=lambda: _run_history_request(_operation), logger=logger,
                                   error_label="Chatbot sessions error")


def _register_chatbot_stream_route(
    kr_bp: Any,
    *,
    logger: Any,
    max_free_usage: int,
    get_user_usage_fn: Callable[[str | None], int],
    increment_user_usage_fn: Callable[[str | None], int],
    log_chatbot_activity: Callable[..., None],
    reserve_user_usage_fn: Callable[[str], Any] | None = None,
) -> None:
    @kr_bp.route("/chatbot", methods=["POST"])
    def kr_chatbot():
        usage_key = None
        reservation = None
        source = 'server'
        personal: PersonalPlanTurn | None = None
        personal_cleanup = ExitStack()

        def release_personal() -> None:
            try:
                personal_cleanup.close()
            except Exception as error:
                logger.error('개인 플랜 요청 정리 실패: %s', type(error).__name__)

        try:
            from engine.config import app_config
            from engine.openai_profiles import read_ai_settings
            from chatbot.openai_chat import AISettingsSnapshot

            context = resolve_chatbot_usage_context(
                user_api_key_header=None,  # Vertex 전환 후 사용자별 API 키 미지원
                user_email_header=g.get("user_email"),
                session_id_header=g.get("session_id"),
            )
            user_api_key = context["user_api_key"]
            usage_key = context["usage_key"]
            content_type = request.mimetype
            is_multipart = content_type == "multipart/form-data"
            if is_multipart:
                request_json = None
                command_message = request.form.get("message", "")
                has_files = any(file.filename != "" for file in request.files.getlist("file"))
                source = request.form.get('ai_source', 'server')
            else:
                if request.is_json:
                    app_limit = request.max_content_length
                    request.max_content_length = (
                        CHATBOT_JSON_MAX_BYTES if app_limit is None else min(app_limit, CHATBOT_JSON_MAX_BYTES)
                    )
                request_json = request.get_json(silent=True)
                command_message = request_json.get("message", "") if isinstance(request_json, dict) else ""
                has_files = False
                source = request_json.get('ai_source', 'server') if isinstance(request_json, dict) else 'server'
            if source not in ('server', 'personal_plan'):
                return jsonify({'error': '지원하지 않는 AI 사용 경로입니다.', 'code': 'AI_SOURCE_INVALID'}), 400
            if source == 'personal_plan':
                if not g.get('user_email'):
                    return jsonify({'error': '개인 플랜을 사용하려면 로그인해 주세요.', 'code': 'LOGIN_REQUIRED'}), 401
                backend: PersonalPlanBackend | None = current_app.extensions.get('personal_chatgpt_plan')
                if backend is None:
                    return jsonify({'error': '현재 이 배포에서는 개인 ChatGPT 플랜을 사용할 수 없습니다.',
                                    'code': 'PERSONAL_PLAN_UNAVAILABLE'}), 503
                owner_id = g.get('personal_plan_owner')
                if not owner_id:
                    return jsonify({'error': '서비스에 다시 로그인해 주세요.', 'code': 'LOGIN_REQUIRED'}), 401
                usage_key = owner_id
                if has_files:
                    return jsonify({'error': '개인 ChatGPT 플랜은 텍스트만 지원합니다.'}), 415
                if not isinstance(command_message, str) or not command_message.strip():
                    return jsonify({'error': '개인 플랜에 보낼 메시지를 입력해 주세요.'}), 400
                try:
                    message_bytes = len(command_message.encode('utf-8'))
                except UnicodeEncodeError:
                    logger.warning('개인 플랜 메시지에 잘못된 유니코드가 있습니다.')
                    return jsonify({'error': '메시지에 지원하지 않는 문자가 포함되어 있습니다.'}), 400
                if message_bytes > PERSONAL_CHAT_MESSAGE_MAX_BYTES:
                    return jsonify({'error': '메시지가 너무 깁니다. 내용을 줄여 주세요.',
                                    'code': 'PERSONAL_PLAN_MESSAGE_TOO_LARGE'}), 413
                if command_message.lower().split()[0] == '/model':
                    return jsonify({'error': '개인 플랜의 모델은 연결 설정에서 선택해 주세요.',
                                    'code': 'PERSONAL_PLAN_MODEL_MANAGED'}), 400
                if requires_chatbot_model_response(command_message, False):
                    try:
                        request_id = UUID((request_json or {}).get('request_id', '')).hex
                    except (ValueError, AttributeError, TypeError):
                        return jsonify({'error': '개인 플랜 요청 식별자가 올바르지 않습니다.'}), 400
                    personal = backend.admit(owner_id, request_id, vcp=(request_json or {}).get('persona') == 'vcp')
                    personal_cleanup.callback(personal.release)
                else:
                    personal_cleanup.enter_context(_personal_write_lock(owner_id))
            if source == 'server':
                server_settings = read_ai_settings()
                turn = request.form if is_multipart else (request_json if isinstance(request_json, dict) else {})
                effort = turn.get('codex_effort')
                if _admin_codex_enabled(server_settings):
                    server_settings['CHATBOT_AI_PROVIDER'] = 'codex'
                    model = turn.get('model')
                    if model is not None and model != '' and model not in CODEX_CHAT_MODELS:
                        return jsonify({'error': '지원하지 않는 Codex 모델입니다.'}), 400
                    if effort is not None and (not isinstance(effort, str) or effort not in OPENAI_EFFORTS):
                        return jsonify({'error': '지원하지 않는 Codex 추론 강도입니다.'}), 400
                    server_settings['ADMIN_CODEX_EFFORT'] = effort or server_settings.get('ADMIN_CODEX_EFFORT') or 'medium'
                elif effort is not None:
                    return jsonify({'error': 'Codex 채팅 설정이 변경되었습니다. 모델을 다시 확인한 뒤 보내 주세요.',
                                    'code': 'CODEX_CHAT_SETTINGS_CHANGED'}), 409
                ai_settings = AISettingsSnapshot(server_settings)
            elif personal is None:
                ai_settings = AISettingsSnapshot({}, personal_command=True)
            else:
                ai_settings = AISettingsSnapshot({'CHATBOT_AI_PROVIDER': 'openai'}, personal.access_token,
                                                 personal.model, personal.validate, personal.pause)
            chatbot_provider = ai_settings.get('CHATBOT_AI_PROVIDER', 'gemini').lower()
            if chatbot_provider == 'codex' and not _admin_codex_enabled(ai_settings):
                return jsonify({'error': '운영자 전용 Codex 채팅입니다.'}), 403
            project_key = {'openai': 'OPENAI_API_KEY', 'claude': 'ANTHROPIC_API_KEY'}.get(chatbot_provider)
            if chatbot_provider in {'claude', 'codex'} and has_files:
                return jsonify({'error': '현재 AI 채팅은 텍스트만 지원합니다. 첨부 파일을 제거해 주세요.'}), 415
            use_free_tier, quota_error = (False, None) if source == 'personal_plan' or chatbot_provider == 'codex' else check_chatbot_quota_guard(
                user_api_key=user_api_key,
                usage_key=usage_key,
                max_free_usage=max_free_usage,
                get_user_usage_fn=get_user_usage_fn,
                server_key_available=bool(ai_settings.get(project_key, '').strip()) if project_key else bool(
                    (app_config.GOOGLE_GENAI_USE_VERTEXAI and app_config.GOOGLE_CLOUD_PROJECT)
                    or app_config.ZAI_API_KEY
                ),
                requires_model_response=requires_chatbot_model_response(command_message, has_files),
            )
            if quota_error:
                status_code, payload = quota_error
                return jsonify(payload), int(status_code)

            if use_free_tier and reserve_user_usage_fn:
                reservation = reserve_user_usage_fn(usage_key)
                if reservation is None:
                    return jsonify({
                        "error": "무료 사용량(10회)을 초과했습니다. 잠시 후 다시 시도하시거나 관리자에게 문의해 주세요.",
                        "code": "QUOTA_EXCEEDED",
                    }), 402

            payload = parse_chatbot_request_payload(
                content_type=content_type,
                form_data=request.form if is_multipart else None,
                request_files=request.files if is_multipart else None,
                request_json=request_json,
                default_session_id=context["header_session_id"],
                logger=logger,
            )
            if chatbot_provider == 'codex' and payload['persona'] == 'vcp' and payload['model_name'] in (None, '', 'codex'):
                payload['model_name'] = resolve_codex_vcp_consult_model(ai_settings)
            from chatbot import get_chatbot

            bot = get_chatbot()

            def _log_activity(
                full_response: str,
                usage_metadata: dict[str, Any],
                stream_has_error: bool,
            ) -> None:
                if source == 'personal_plan':
                    logger.info('개인 플랜 채팅 종료 · 성공=%s', not stream_has_error)
                    return
                log_chatbot_activity(
                    usage_key=usage_key,
                    session_id=payload["session_id"],
                    model_name=payload["model_name"],
                    message=payload["message"],
                    full_response=full_response,
                    usage_metadata=usage_metadata,
                    has_files=bool(payload["files"]),
                )

            def _reserved_stream():
                try:
                    if personal is not None:
                        yield f'data: {json.dumps({"ai_source": "personal_plan", "model": personal.model, "request_id": request_id})}\n\n'
                    yield from stream_chatbot_response(
                        bot=bot,
                        payload=payload,
                        user_api_key=user_api_key,
                        usage_key=usage_key,
                        use_free_tier=use_free_tier,
                        logger=logger,
                        increment_user_usage_fn=increment_user_usage_fn,
                        log_activity_fn=_log_activity,
                        ai_settings=ai_settings,
                    )
                finally:
                    if reservation is not None:
                        reservation.close()
                    release_personal()

            response = Response(
                stream_with_context(_reserved_stream()),
                content_type="text/event-stream",
            )
            if reservation is not None:
                response.call_on_close(reservation.close)
            if source == 'personal_plan':
                response.call_on_close(release_personal)
            cache_directive = 'no-store' if source == 'personal_plan' else 'no-cache'
            response.headers["Cache-Control"] = f"{cache_directive}, no-transform"
            response.headers["X-Accel-Buffering"] = "no"
            response.headers["Connection"] = "keep-alive"
            return response
        except PersonalPlanUnavailable as error:
            release_personal()
            return _personal_error(error)
        except RequestEntityTooLarge:
            logger.info('챗봇 요청 본문이 허용 크기를 넘었습니다.')
            return jsonify({'error': '요청 크기가 너무 큽니다. 내용을 줄여 주세요.',
                            'code': 'CHATBOT_BODY_TOO_LARGE'}), 413
        except Exception as e:
            if reservation is not None:
                reservation.close()
            if source == 'personal_plan':
                release_personal()
                logger.error('개인 플랜 채팅 요청 실패: %s', type(e).__name__)
                return jsonify({'error': '개인 플랜 요청을 처리하지 못했습니다.'}), 500
            logger.error(f"[{usage_key or 'anonymous'}] Chatbot API Error: {e}")
            return jsonify({"error": str(e)}), 500


def _register_chatbot_core_routes(
    kr_bp: Any,
    *,
    logger: Any,
    max_free_usage: int,
    get_user_usage_fn: Callable[[str | None], int],
    increment_user_usage_fn: Callable[[str | None], int],
    reserve_user_usage_fn: Callable[[str], Any] | None = None,
) -> None:
    log_chatbot_activity = _build_chatbot_activity_logger(logger)
    _register_chatbot_welcome_session_routes(kr_bp, logger=logger)
    _register_chatbot_stream_route(
        kr_bp,
        logger=logger,
        max_free_usage=max_free_usage,
        get_user_usage_fn=get_user_usage_fn,
        increment_user_usage_fn=increment_user_usage_fn,
        reserve_user_usage_fn=reserve_user_usage_fn,
        log_chatbot_activity=log_chatbot_activity,
    )


def _register_chatbot_meta_routes(kr_bp: Any, *, logger: Any) -> None:
    @kr_bp.route("/chatbot/provider-status", methods=["GET"])
    @require_admin
    def kr_chatbot_provider_status():
        from engine.codex_subscription import codex_login_status
        from engine.openai_profiles import read_ai_settings

        settings = read_ai_settings()
        response = jsonify({
            "codex": codex_login_status(),
            "claude": "configured" if settings.get("ANTHROPIC_API_KEY", "").strip() else "unconfigured",
            "antigravity": "unsupported",
        })
        response.headers["Cache-Control"] = "no-store"
        return response

    @kr_bp.route("/chatbot/models", methods=["GET"])
    def kr_chatbot_models():
        def _handler():
            from chatbot import get_chatbot
            from engine.openai_profiles import read_ai_settings, resolve_claude_profile, resolve_openai_profile
            settings = read_ai_settings()
            role = 'vcp_consult' if request.args.get('persona') == 'vcp' else 'chat'
            provider = settings.get('CHATBOT_AI_PROVIDER', 'gemini').lower()
            if _admin_codex_enabled(settings):
                default_effort = settings.get('ADMIN_CODEX_EFFORT') or 'medium'
                current = resolve_codex_vcp_consult_model(settings) if role == 'vcp_consult' else 'codex'
                data = {'models': CODEX_CHAT_MODELS, 'current': current, 'supports_attachments': False,
                        'provider': 'codex', 'effort': default_effort, 'efforts': ['low', 'medium', 'high']}
            elif provider in {'claude', 'openai'}:
                profile = (resolve_claude_profile if provider == 'claude' else resolve_openai_profile)(role, settings)
                data = {'models': [profile.model], 'current': profile.model, 'provider': provider,
                        'effort': profile.effort, 'supports_attachments': provider != 'claude'}
            else:
                bot = get_chatbot()
                data = {'models': bot.get_available_models(), 'current': bot.current_model_name, 'provider': 'gemini'}
            response = jsonify(data)
            response.headers['Cache-Control'] = 'private, no-store'
            return response

        return _execute_json_route(handler=_handler, logger=logger, error_label="Chatbot models error")

    @kr_bp.route("/chatbot/suggestions", methods=["GET"])
    def kr_chatbot_suggestions():
        def _handler():
            from chatbot import get_chatbot

            bot = get_chatbot()
            watchlist = parse_chatbot_watchlist_query(request.args.get("watchlist"))
            persona = request.args.get("persona")
            suggestions = bot.get_daily_suggestions(watchlist=watchlist, persona=persona)
            return jsonify({"suggestions": suggestions})

        return _execute_json_route(handler=_handler, logger=logger, error_label="Suggestions API Error")

    @kr_bp.route("/chatbot/history", methods=["GET", "DELETE"])
    def kr_chatbot_history():
        def _operation(owner_id: str | None) -> tuple[int, dict[str, Any]]:
            from chatbot import get_chatbot

            return handle_chatbot_history_request(
                bot=get_chatbot(),
                method=request.method,
                session_id=request.args.get("session_id"),
                msg_index_str=request.args.get("index"),
                owner_id=owner_id,
            )

        return _execute_json_route(handler=lambda: _run_history_request(_operation), logger=logger,
                                   error_label="Chatbot history error")

    @kr_bp.route("/chatbot/profile", methods=["GET", "POST"])
    def kr_chatbot_profile():
        def _handler():
            from chatbot import get_chatbot

            bot = get_chatbot()
            owner_id = resolve_chatbot_owner_id(
                user_email=g.get("user_email"),
                session_id_header=g.get("session_id"),
            )
            req_data = request.get_json(silent=True) or {}
            status_code, payload = handle_chatbot_profile_request(
                bot=bot,
                method=request.method,
                req_data=req_data,
                owner_id=owner_id,
            )
            return jsonify(payload), int(status_code)

        return _execute_json_route(handler=_handler, logger=logger, error_label="Chatbot profile error")


def register_chatbot_routes(
    kr_bp: Any,
    *,
    logger: Any,
    max_free_usage: int,
    get_user_usage_fn: Callable[[str | None], int],
    increment_user_usage_fn: Callable[[str | None], int],
    reserve_user_usage_fn: Callable[[str], Any] | None = None,
) -> None:
    _register_chatbot_core_routes(
        kr_bp,
        logger=logger,
        max_free_usage=max_free_usage,
        get_user_usage_fn=get_user_usage_fn,
        increment_user_usage_fn=increment_user_usage_fn,
        reserve_user_usage_fn=reserve_user_usage_fn,
    )
    _register_chatbot_meta_routes(kr_bp, logger=logger)
