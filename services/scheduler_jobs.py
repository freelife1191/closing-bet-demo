#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Scheduler job 실행 로직.

기존 services.scheduler에서 실행 책임을 분리한다.
"""

from __future__ import annotations

import logging
import os
import time
from contextlib import nullcontext
from datetime import datetime
from typing import Any, Callable

from engine.market_schedule import MarketSchedule
from services.common_update_status_service import _status_file_lock
from services.kr_market_jongga_runtime_service import read_v2_status_uncached, write_v2_status
from services.scheduler_runtime_status_service import (
    closing_entry_lock,
    closing_input_retry_due,
    get_scheduler_runtime_status,
    manual_work_running,
    set_scheduler_runtime_status,
    today_result_exists,
)
from services.selection_input_quality import KST, SelectionInputQuality, SelectionInputShortfall, require_selection_inputs
from services.update_diagnostics import diagnostic_run, record_update_events, supply_failure_reason

logger = logging.getLogger(__name__)

# [INFRA-116] 수동 실행 라우트·기동 초기화와 같은 cwd 기준 경로
V2_STATUS_FILE = os.path.join("data", "v2_screener_status.json")
V2_WAIT_SECONDS = 30 * 60
V2_POLL_SECONDS = 10


def _load_init_data_functions() -> dict[str, Callable[..., Any]]:
    """scripts/init_data.py의 진입 함수를 지연 로드한다."""
    from scripts import init_data

    return {
        "create_signals_log": init_data.create_signals_log,
        "create_jongga_v2_latest": init_data.create_jongga_v2_latest,
        "create_daily_prices": init_data.create_daily_prices,
        "create_institutional_trend": init_data.create_institutional_trend,
        "send_jongga_notification": init_data.send_jongga_notification,
    }


def _run_market_gate_analysis() -> None:
    """Market Gate 단일 분석을 실행/저장한다."""
    from engine.market_gate import MarketGate

    market_gate = MarketGate()
    result = market_gate.analyze()
    market_gate.save_analysis(result)


def _claim_v2_run() -> bool:
    """[INFRA-116] 수동 V2 실행과 같은 잠금·파일로 실행권을 잡는다."""
    with _status_file_lock(V2_STATUS_FILE, logger):
        if read_v2_status_uncached(V2_STATUS_FILE).get("isRunning", False):
            return False
        # 기록하지 못한 실행권은 수동 요청을 409 로 막지 못한다
        return write_v2_status(V2_STATUS_FILE, True, logger)


def _wait_and_claim_v2_run() -> bool:
    if _claim_v2_run():
        return True
    logger.warning("[Scheduler] 수동 종가베팅 실행이 진행 중이라 끝나기를 기다립니다 (최대 30분).")
    deadline = time.monotonic() + V2_WAIT_SECONDS
    while time.monotonic() < deadline:
        time.sleep(V2_POLL_SECONDS)
        if _claim_v2_run():
            return True
    logger.error("[Scheduler] 수동 종가베팅 실행이 30분 안에 끝나지 않아 정기 종가베팅 분석을 건너뜁니다.")
    return False


def run_jongga_v2_analysis(
    test_mode: bool = False, send_notification: bool = True, *,
    selection: SelectionInputQuality | None = None,
) -> bool:
    """장 마감 후 AI 종가베팅 분석."""
    now = datetime.now(KST)

    if not test_mode and not MarketSchedule.is_market_open(now.date()):
        set_scheduler_runtime_status(jongga_scheduling_running=False)
        logger.info(
            f"[Scheduler] 오늘은 휴장일({now.strftime('%Y-%m-%d')})이므로 종가베팅 분석을 건너뜁니다."
        )
        return False

    set_scheduler_runtime_status(jongga_scheduling_running=True)
    logger.info(">>> [Scheduler] AI 종가베팅 분석 시작 (After Closing Analysis)")
    claimed = False
    try:
        claimed = _wait_and_claim_v2_run()
        if not claimed:
            return False
        init_data_functions = _load_init_data_functions()
        options = {"selection": selection} if selection is not None else {}
        analysis_ok = init_data_functions["create_jongga_v2_latest"](**options)
        if analysis_ok is False:
            logger.error("[Scheduler] 종가베팅 결과 생성 실패 감지")
            return False
        else:
            logger.info("<<< [Scheduler] AI 종가베팅 분석 완료")

        if send_notification:
            init_data_functions["send_jongga_notification"]()
            logger.info("<<< [Scheduler] AI 종가베팅 알림 발송 완료")

        return True
    except Exception as e:
        logger.error(f"[Scheduler] AI 종가베팅 분석 실패: {e}")
        return False
    finally:
        if claimed:
            write_v2_status(V2_STATUS_FILE, False, logger)
        set_scheduler_runtime_status(jongga_scheduling_running=False)


def run_daily_closing_analysis(
    test_mode: bool = False, *, catchup: bool = False, expected_trade_date: str | None = None,
) -> None:
    """장 마감 후 전체 데이터 수집 및 분석."""
    now = datetime.now(KST)
    if catchup and expected_trade_date != now.date().isoformat():
        logger.warning("[Scheduler] 보충 대상일이 지나 실행을 건너뜁니다.")
        return

    if not test_mode and not MarketSchedule.is_market_open(now.date()):
        set_scheduler_runtime_status(
            data_scheduling_running=False,
            vcp_scheduling_running=False,
            jongga_scheduling_running=False,
        )
        logger.info(
            f"[Scheduler] 오늘은 휴장일({now.strftime('%Y-%m-%d')})이므로 정기 분석을 건너뜁니다."
        )
        return

    # [INFRA-096] 이 리더 워커에 남은 중단 요청이 무인 수집을 막지 않게 한다
    # ponytail: 이 워커에서 중단된 수동 업데이트가 아직 돌면 그 감시 스레드가 1초 안에 값을 다시 켜 체인도 멈춘다. 수동 작업이 끝나면 풀린다 [INFRA-097]
    import engine.shared as shared_state

    closing_run = {
        "trade_date": now.date().isoformat(),
        "status": "running",
        "attempt": 1,
        "stage": "prices",
        "started_at": now.isoformat(),
        "failed_steps": [],
    }

    def record_stage(stage: str) -> None:
        closing_run["stage"] = stage
        set_scheduler_runtime_status(closing_run={**closing_run, "failed_steps": list(closing_run["failed_steps"])})

    retry_steps: list[str] = []
    with nullcontext() if test_mode else closing_entry_lock():
        if not test_mode:
            if catchup and datetime.now(KST).date().isoformat() != expected_trade_date:
                logger.warning("[Scheduler] 잠금 대기 중 보충 대상일이 지나 실행을 건너뜁니다.")
                return
            previous = get_scheduler_runtime_status().get("closing_run", {})
            if previous.get("trade_date") == now.date().isoformat():
                if not catchup or not closing_input_retry_due(previous, datetime.now(KST)):
                    logger.warning("[Scheduler] 오늘 장 마감 분석의 실행 기록이 있어 중복 실행을 건너뜁니다.")
                    return
                retry_steps = previous["failed_steps"]
                closing_run["attempt"] = int(previous.get("attempt", 1)) + 1
            if manual_work_running():
                set_scheduler_runtime_status(closing_blocked={"trade_date": now.date().isoformat(), "reason": "manual_running"})
                logger.warning("[Scheduler] 수동 작업이 진행 중이어서 장 마감 실행을 보류합니다.")
                return
            if catchup and today_result_exists(now.date().isoformat(), jongga_only=retry_steps == ["jongga"]):
                set_scheduler_runtime_status(closing_blocked={"trade_date": now.date().isoformat(), "reason": "existing_result"})
                logger.warning("[Scheduler] 당일 결과가 있어 보충 실행을 보류합니다.")
                return
        set_scheduler_runtime_status(
            data_scheduling_running=True,
            vcp_scheduling_running=False,
            jongga_scheduling_running=False,
            closing_run=closing_run,
            closing_blocked={},
        )
    if shared_state.STOP_REQUESTED:
        logger.warning("[Scheduler] 남아 있던 사용자 중단 요청을 해제하고 정기 분석을 시작합니다.")
        shared_state.STOP_REQUESTED = False
    logger.info(">>> [Scheduler] 장 마감 정기 분석 시작")
    try:
        init_data_functions = _load_init_data_functions()
        vcp_ok = None
        if retry_steps == ["jongga"]:
            # [JONGGA-048] 수집과 VCP(AI) 는 첫 실행에서 끝났다. 같은 입력으로 종가베팅만 다시 돌린다
            logger.info("[Scheduler] 종가베팅 단계만 다시 시도합니다.")
            record_stage("quality")
            input_quality = require_selection_inputs("data", now.date().isoformat())
            closing_run["input_quality"] = input_quality.report_metadata()
        else:
            record_stage("prices")

            prices_ok = True
            if retry_steps != ["supply"]:
                logger.info("[Scheduler] 일별 주가 데이터 수집...")
                prices_ok = init_data_functions["create_daily_prices"]()
            if prices_ok is False:
                closing_run["failed_steps"].append("prices")
                logger.error("[Scheduler] 일별 주가 데이터 수집 실패 감지")

            record_stage("supply")
            logger.info("[Scheduler] 기관/외인 수급 데이터 수집...")
            with diagnostic_run(closing_run["started_at"]):
                inst_ok = init_data_functions["create_institutional_trend"]()
                supply_reason = supply_failure_reason()
            if inst_ok is False:
                closing_run["failed_steps"].append("supply")
                # 미확정 대기인지 다른 실패인지에 따라 재시도 규칙이 달라진다(closing_input_retry_due)
                closing_run["supply_reason"] = supply_reason
                logger.error("[Scheduler] 기관/외인 수급 데이터 수집 실패 감지")

            failed_inputs = [
                name for name, result in (("일별 주가", prices_ok), ("기관/외인 수급", inst_ok))
                if result is False
            ]
            if failed_inputs:
                logger.error(
                    "[Scheduler] 장 마감 정기 분석 부분 실패: %s. 분석과 알림을 보류합니다.",
                    ", ".join(failed_inputs),
                )
                return

            record_stage("quality")
            input_quality = require_selection_inputs("data", now.date().isoformat())
            closing_run["input_quality"] = input_quality.report_metadata()
            record_stage("vcp")
            set_scheduler_runtime_status(vcp_scheduling_running=True)
            logger.info("[Scheduler] VCP 시그널 분석...")
            vcp_ok = init_data_functions["create_signals_log"](
                target_date=input_quality.trade_date, run_ai=True, eligible_tickers=input_quality.eligible_tickers,
                input_quality=closing_run["input_quality"],
            )
            if vcp_ok is False:
                closing_run["failed_steps"].append("vcp")
                logger.error("[Scheduler] VCP 시그널 분석 실패 감지")
            set_scheduler_runtime_status(vcp_scheduling_running=False)

        logger.info(">>> [Scheduler] Chaining: 데이터 수집·VCP 단계 처리 후 AI 종가베팅 분석 즉시 시작")
        record_stage("jongga")
        jongga_ok = run_jongga_v2_analysis(test_mode=test_mode, send_notification=False, selection=input_quality)

        if jongga_ok:
            record_stage("notification")
            init_data_functions["send_jongga_notification"]()
            logger.info("<<< [Scheduler] 종가베팅 알림 처리 종료")
        else:
            closing_run["failed_steps"].append("jongga")
            logger.error("[Scheduler] 종가베팅 결과 생성 실패로 최종 알림 발송을 건너뜁니다.")

        failed_steps = [
            name
            for name, failed in (
                ("VCP", vcp_ok is False),
                ("종가베팅", not jongga_ok),
            )
            if failed
        ]
        if failed_steps:
            logger.error(
                "[Scheduler] 장 마감 정기 분석 부분 실패: %s",
                ", ".join(failed_steps),
            )
        else:
            logger.info("<<< [Scheduler] 장 마감 정기 분석 및 종가베팅 완료")
    except Exception as e:
        if isinstance(e, SelectionInputShortfall):
            closing_run["input_quality"] = e.quality.report_metadata()
        if closing_run["stage"] not in closing_run["failed_steps"]:
            closing_run["failed_steps"].append(closing_run["stage"])
        logger.error(f"[Scheduler] 장 마감 정기 분석 실패: {e}")
    finally:
        closing_run["status"] = "failed" if closing_run["failed_steps"] else "success"
        closing_run["finished_at"] = datetime.now(KST).isoformat()
        if closing_run["status"] == "success":
            closing_run["stage"] = "complete"
        set_scheduler_runtime_status(
            closing_run=closing_run,
            data_scheduling_running=False,
            vcp_scheduling_running=False,
            jongga_scheduling_running=False,
        )

        if not test_mode:
            details = {
                "status": closing_run["status"], "attempt": closing_run["attempt"],
                "failed_steps": ",".join(closing_run["failed_steps"]),
            }
            quality = closing_run.get("input_quality")
            if quality:
                details.update({key: quality[key] for key in ("expected_count", "price_count", "supply_count")})
            record_update_events("data", closing_run["started_at"], closing_run["trade_date"], [
                ("scheduled_run", closing_run["stage"], details),
            ])


def run_market_gate_sync() -> None:
    """주기적 매크로 지표 및 스마트머니 데이터 업데이트 (30분)."""
    now = datetime.now()
    if not MarketSchedule.is_market_open(now.date()):
        return

    logger.debug(">>> [Scheduler] Market Gate 및 전체 데이터 동기화 시작")
    try:
        logger.debug("[Scheduler] 실시간 주가/수급 데이터 갱신 중...")
        _run_market_gate_analysis()
        logger.debug("<<< [Scheduler] Market Gate 및 전체 데이터 동기화 완료")
    except Exception as e:
        logger.error(f"[Scheduler] Market Gate 동기화 실패: {e}")
