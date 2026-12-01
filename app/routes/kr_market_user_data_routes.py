#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""로그인한 사용자가 서버에 남긴 자기 기록을 한 번에 지우는 경로([FE-045]).

신원은 before_request 가 검증한 이메일과 개인 플랜 주체로 한정한다. 저장 파일이 달라
한 트랜잭션으로 묶을 수 없으므로 앞이 실패해도 뒤를 계속 지우고, 하나라도 실패하면
500 으로 알려 화면이 로그아웃하지 않게 한다.
"""

from __future__ import annotations

import logging
from contextlib import nullcontext
from typing import TYPE_CHECKING, Any, Callable

from flask import current_app, g, jsonify

from app.routes.route_execution import execute_json_route
from services.personal_plan_chat import personal_plan_store

if TYPE_CHECKING:
    from services.personal_plan_store import PersonalPlanStore


def delete_user_data(
    *,
    owner_id: str,
    get_chatbot_fn: Callable[[], Any],
    get_paper_trading_fn: Callable[[], Any],
    delete_user_usage_fn: Callable[[str], bool],
    logger: logging.Logger,
    personal_owner_id: str | None = None,
    plan_store: PersonalPlanStore | None = None,
) -> tuple[int, dict[str, Any]]:
    def clear_chat_sessions() -> int:
        history = get_chatbot_fn().history
        if personal_owner_id:
            return history.clear_for_owners(owner_id, personal_owner_id)
        return history.clear_for_owner(owner_id)

    # 스토어 초기화가 실패해도 남은 단계를 계속 실행한다. 지운 세션 0건도 성공이다.
    steps: list[tuple[str, Callable[[], Any]]] = [
        ("chat_sessions", clear_chat_sessions),
        ("chat_memories", lambda: get_chatbot_fn().memory.delete_owner(owner_id)),
        ("paper_trading", lambda: get_paper_trading_fn().delete_account(owner_id=owner_id)),
        ("usage", lambda: delete_user_usage_fn(owner_id)),
    ]
    if personal_owner_id:
        if plan_store is not None:
            steps.insert(0, ('personal_plan', lambda: plan_store.delete_owner(personal_owner_id)))
        steps.append(('personal_chat_memories', lambda: get_chatbot_fn().memory.delete_owner(personal_owner_id)))
    deleted: dict[str, Any] = {}
    failed: list[str] = []
    for name, step in steps:
        try:
            result = step()
        except Exception as error:
            logger.error("User data delete failed at %s: %s", name, error)
            failed.append(name)
            continue
        if result is False:
            failed.append(name)
            continue
        deleted[name] = result
    if failed:
        return 500, {
            "error": "일부 기록을 지우지 못했습니다. 잠시 후 다시 시도해 주세요.",
            "deleted": deleted,
            "failed": failed,
        }
    return 200, {"status": "deleted", "deleted": deleted}


def register_user_data_routes(
    kr_bp: Any,
    *,
    logger: logging.Logger,
    get_chatbot_fn: Callable[[], Any],
    get_paper_trading_fn: Callable[[], Any],
    delete_user_usage_fn: Callable[[str], bool],
) -> None:
    @kr_bp.route("/user/data", methods=["DELETE"])
    def delete_my_data():
        def _handler():
            owner_id = g.get("user_email")
            if not owner_id:
                return jsonify({"error": "로그인이 필요합니다."}), 401
            personal_owner_id = g.get('personal_plan_owner')
            backend = current_app.extensions.get('personal_chatgpt_plan')
            plan_store = personal_plan_store(current_app.extensions)
            if backend is not None and plan_store is None:
                logger.error('개인 플랜이 활성화됐지만 계정 삭제용 저장소가 등록되지 않았습니다.')
                return jsonify({'error': '개인 플랜 기록을 지울 수 없습니다. 관리자에게 문의해 주세요.'}), 503
            owner_lock = nullcontext(True)
            if plan_store is not None:
                if not personal_owner_id:
                    return jsonify({'error': '계정 기록을 지우려면 Google 계정으로 다시 로그인해 주세요.'}), 401
                owner_lock = plan_store.try_lock_owner(personal_owner_id)
            with owner_lock as acquired:
                if not acquired:
                    return jsonify({'error': '개인 플랜 응답이 끝난 뒤 계정 삭제를 다시 시도해 주세요.'}), 409
                status_code, payload = delete_user_data(
                    owner_id=owner_id,
                    get_chatbot_fn=get_chatbot_fn,
                    get_paper_trading_fn=get_paper_trading_fn,
                    delete_user_usage_fn=delete_user_usage_fn,
                    logger=logger,
                    personal_owner_id=personal_owner_id,
                    plan_store=plan_store,
                )
            return jsonify(payload), status_code

        return execute_json_route(handler=_handler, logger=logger, error_label="Delete user data error")
