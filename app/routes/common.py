#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
공통 API 라우트
"""

from __future__ import annotations

import logging
import os
import sys
from threading import Lock

from flask import Blueprint

from app.routes.common_admin_routes import register_common_admin_routes
from app.routes.common_market_mock_routes import register_common_market_mock_routes
from app.routes.common_notification_routes import register_common_notification_routes
from app.routes.common_portfolio_routes import register_common_portfolio_routes
from app.routes.common_route_context import CommonRouteContext
from app.routes.common_update_routes import register_common_update_routes
from services.update_diagnostics import diagnostic_run
from services.common_update_service import run_background_update_pipeline
from services.common_update_status_service import (
    finish_update as finish_update_impl,
    load_update_status as load_update_status_impl,
    record_update_trade_date,
    save_update_status as save_update_status_impl,
    start_update as start_update_impl,
    stop_update as stop_update_impl,
    update_item_status as update_item_status_impl,
)
from services.paper_trading import paper_trading
from services.selection_input_quality import selection_trade_date


logger = logging.getLogger(__name__)
common_bp = Blueprint("common", __name__)

try:
    import engine.shared as shared_state
except ImportError:
    sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    import engine.shared as shared_state


UPDATE_STATUS_FILE = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "data",
    "update_status.json",
)
update_lock = Lock()


def load_update_status(*, deep_copy: bool = True):
    """상태 파일 로드."""
    return load_update_status_impl(
        update_status_file=UPDATE_STATUS_FILE,
        logger=logger,
        deep_copy=deep_copy,
    )


def save_update_status(status):
    """상태 파일 저장 (Atomic Write)."""
    save_update_status_impl(
        status=status,
        update_status_file=UPDATE_STATUS_FILE,
        logger=logger,
    )


def start_update(items_list):
    """업데이트 시작. 이 워커에서 앞 실행이 아직 돌면 False."""
    return start_update_impl(
        items_list=items_list,
        update_lock=update_lock,
        update_status_file=UPDATE_STATUS_FILE,
        shared_state=shared_state,
        logger=logger,
    )


def update_item_status(name, status_code, start_time=None, *, reason=None, coverage=None):
    """아이템 상태 업데이트."""
    update_item_status_impl(
        name=name,
        status_code=status_code,
        update_lock=update_lock,
        update_status_file=UPDATE_STATUS_FILE,
        logger=logger,
        start_time=start_time,
        reason=reason,
        coverage=coverage,
    )


def stop_update():
    """업데이트 중단."""
    stop_update_impl(
        update_lock=update_lock,
        update_status_file=UPDATE_STATUS_FILE,
        logger=logger,
    )


def finish_update(start_time=None):
    """업데이트 완료."""
    finish_update_impl(
        update_lock=update_lock,
        update_status_file=UPDATE_STATUS_FILE,
        logger=logger,
        start_time=start_time,
    )


def run_background_update(target_date, selected_items=None, force=False):
    """백그라운드에서 순차적으로 데이터 업데이트 실행."""
    # [INFRA-101] 직전 start_update 가 이 워커에 정한 이 실행의 시각. 대체된 뒤의 항목 쓰기를 거른다
    run_start_time = getattr(shared_state, "LOCAL_RUN_START_TIME", None)
    # [INFRA-133] 모든 수동 실행(데이터 상태 화면, /api/kr/init-data, /api/kr/refresh)이 이 함수를 지난다.
    # 대상 거래일을 여기서 남겨야 날짜를 지정한 실행의 실패가 그날 자동 분석의 성공으로 덮이지 않는다
    try:
        trade_date = selection_trade_date(target_date)
    except (TypeError, ValueError):
        trade_date = None  # 날짜 형식 오류는 실행 단계가 판정한다
    record_update_trade_date(
        trade_date=trade_date, start_time=run_start_time, update_lock=update_lock,
        update_status_file=UPDATE_STATUS_FILE, logger=logger,
    )
    with diagnostic_run(run_start_time):
        run_background_update_pipeline(
            target_date=target_date,
            selected_items=selected_items,
            force=bool(force),
            update_item_status=lambda name, status_code: update_item_status(name, status_code, start_time=run_start_time),
            update_failed_item=lambda name, reason, coverage=None: update_item_status(
                name, "error", start_time=run_start_time, reason=reason, coverage=coverage,
            ),
            finish_update=lambda: finish_update(start_time=run_start_time),
            shared_state=shared_state,
            logger=logger,
            load_update_status=load_update_status,
        )


route_context = CommonRouteContext(
    logger=logger,
    update_lock=update_lock,
    update_status_file=UPDATE_STATUS_FILE,
    load_update_status=load_update_status,
    start_update=start_update,
    update_item_status=update_item_status,
    stop_update=stop_update,
    finish_update=finish_update,
    run_background_update=run_background_update,
    paper_trading=paper_trading,
)

register_common_admin_routes(common_bp, route_context)
register_common_update_routes(common_bp, route_context)
register_common_portfolio_routes(common_bp, route_context)
register_common_market_mock_routes(common_bp, route_context)
register_common_notification_routes(common_bp, route_context)
