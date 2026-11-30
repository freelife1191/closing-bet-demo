#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
KR Market VCP Background Service
"""

from __future__ import annotations

import csv
import json
import logging
import os
from datetime import datetime
from typing import Any

from engine.constants import SCREENING
from services.selection_input_quality import KST, require_selection_inputs


def _set_vcp_status(status_state: dict[str, Any], **kwargs: Any) -> None:
    status_state.update(kwargs)


def _count_signals_for_date(base_dir: str, target_date: str) -> int:
    """요청 날짜의 시그널 수. 최신 결과가 다른 날짜면 누적 CSV에서 센다."""
    path = os.path.join(base_dir, "data", "vcp_signals_latest.json")
    try:
        with open(path, encoding="utf-8") as handle:
            payload = json.load(handle)
        if isinstance(payload, dict) and payload.get("date") == target_date and isinstance(payload.get("signals"), list):
            return len(payload["signals"])
    except (OSError, ValueError):
        pass
    with open(os.path.join(base_dir, "data", "signals_log.csv"), encoding="utf-8-sig", newline="") as handle:
        return sum(row.get("signal_date") == target_date for row in csv.DictReader(handle))


def run_vcp_background_pipeline(
    target_date: str | None,
    max_stocks: int | None,
    status_state: dict[str, Any],
    logger: logging.Logger,
) -> None:
    """백그라운드 VCP 스크리너 실행 파이프라인."""
    default_max_stocks = int(SCREENING.VCP_SCREENING_DEFAULT_MAX_STOCKS)
    effective_max_stocks = default_max_stocks
    if max_stocks is not None:
        try:
            parsed = int(max_stocks)
            if parsed > 0:
                effective_max_stocks = parsed
        except (TypeError, ValueError):
            effective_max_stocks = default_max_stocks

    start_msg = f"[VCP] 지정 날짜 분석 시작: {target_date}" if target_date else "[VCP] 실시간 분석 시작..."
    _set_vcp_status(
        status_state,
        running=True,
        status="running",
        task_type="screener",
        cancel_requested=False,
        progress=0,
        message=start_msg,
    )
    logger.info(start_msg)

    try:
        from scripts import init_data

        _set_vcp_status(status_state, message="가격 데이터 업데이트 중...")
        logger.info("[VCP Screener] 최신 가격 데이터 수집 시작")
        if init_data.create_daily_prices(target_date=target_date) is False:
            raise RuntimeError("가격 데이터 수집 실패")
        _set_vcp_status(status_state, progress=30)

        _set_vcp_status(status_state, message="수급 데이터 분석 중...")
        logger.info("[VCP Screener] 기관/외인 수급 데이터 업데이트")
        if init_data.create_institutional_trend(target_date=target_date) is False:
            raise RuntimeError("수급 데이터 수집 실패")
        _set_vcp_status(status_state, progress=50)

        quality = require_selection_inputs(os.path.join(init_data.BASE_DIR, "data"), target_date)
        _set_vcp_status(status_state, message="VCP 패턴 분석 및 AI 진단 중...")
        logger.info("[VCP Screener] VCP 시그널 분석 및 AI 수행")
        saved = init_data.create_signals_log(
            target_date=quality.trade_date,
            run_ai=True,
            max_stocks=effective_max_stocks,
            eligible_tickers=quality.eligible_tickers,
            input_quality=quality.report_metadata(),
        )
        if not saved:
            # 스크리너 예외·병합 실패·정리 실패는 전부 False 다([VCP-028]·[VCP-029]). 시그널이 있었는데
            # 저장만 실패한 경우를 「조건 충족 종목 없음」 성공으로 보이지 않게 한다([VCP-031]).
            raise RuntimeError("시그널 저장 실패. logs/backend.log 의 WARNING 을 확인하십시오")
        _set_vcp_status(status_state, progress=80)

        if not target_date or quality.trade_date == datetime.now(KST).date().isoformat():
            _set_vcp_status(status_state, message="최신 가격 동기화 중...")
            logger.info("[VCP Screener] 최신 가격 동기화 수행")
            init_data.update_vcp_signals_recent_price()
        _set_vcp_status(status_state, progress=100)

        signal_count = _count_signals_for_date(init_data.BASE_DIR, quality.trade_date)
        success_msg = f"완료: {signal_count}개 시그널 감지" if signal_count else "완료: 조건 충족 종목 없음"

        _set_vcp_status(status_state, message=success_msg, status="success")
        logger.info(f"[VCP Screener] {success_msg}")
    except Exception as e:
        logger.exception(f"[VCP Screener] 실패: {e}")
        _set_vcp_status(status_state, message=f"실패: {str(e)}", status="error")
    finally:
        _set_vcp_status(
            status_state,
            running=False,
            last_run=datetime.now().isoformat(),
            task_type=None,
            cancel_requested=False,
        )


__all__ = ["run_vcp_background_pipeline"]
