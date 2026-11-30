#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
KR Market Data Routes - AI/Cumulative
"""

from __future__ import annotations

from datetime import datetime
import os
from contextlib import nullcontext
from typing import Any

from flask import jsonify, request

from app.routes.route_execution import execute_json_route as _execute_json_route
from services.kr_market_cumulative_cache import (
    build_cumulative_cache_signature,
    get_cached_cumulative_payload,
    save_cached_cumulative_payload,
)
from services.kr_market_csv_utils import load_csv_readonly
from services.kr_market_ai_payload_service import normalize_ai_analysis_date
from services.kr_market_data_cache_core import load_json_payload_from_path
from services.result_publication import result_publication_lock
from services.vcp_publication import is_vcp_ai_result_filename, validate_vcp_ai_publication


def _vcp_ai_publication_conflicts(data_dir: str, target_date: str | None, logger: Any) -> bool:
    latest = load_json_payload_from_path(os.path.join(data_dir, "vcp_signals_latest.json"), deep_copy=False)
    if not isinstance(latest, dict) or "publication_ai_fingerprints" not in latest:
        return False
    if target_date is not None and latest.get("date") != target_date:
        return False
    try:
        validate_vcp_ai_publication(data_dir, latest["publication_ai_fingerprints"])
    except ValueError as error:
        logger.warning("VCP AI 분석 게시 불일치: %s", error)
        return True
    return False

# 누적성과 필터가 받는 값. 화면의 결과·등급 버튼과 같은 목록이다.
_CUMULATIVE_OUTCOMES = ("WIN", "LOSS", "OPEN")
_CUMULATIVE_GRADES = ("S", "A", "B", "D")


def _parse_positive_int_query_arg(
    raw_value: Any,
    *,
    default: int,
    minimum: int = 1,
    maximum: int | None = None,
) -> int:
    """query string 정수 파라미터를 안전하게 파싱한다."""
    try:
        parsed = int(float(str(raw_value).strip()))
    except (TypeError, ValueError):
        return int(default)

    if parsed < int(minimum):
        return int(default)
    if maximum is not None and parsed > int(maximum):
        return int(maximum)
    return parsed


def _load_cumulative_price_source(
    *,
    deps: dict[str, Any],
    logger: Any,
) -> Any:
    snapshot_loader = deps.get("load_backtest_price_snapshot")
    if callable(snapshot_loader):
        try:
            raw_price_df, _ = snapshot_loader()
            return raw_price_df
        except Exception as error:
            logger.warning(f"Backtest snapshot loader failed, fallback to CSV: {error}")

    return load_csv_readonly(
        deps["load_csv_file"],
        "daily_prices.csv",
        usecols=["date", "ticker", "open", "high", "low", "close"],
    )


def register_market_data_ai_routes(
    kr_bp: Any,
    *,
    logger: Any,
    deps: dict[str, Any],
) -> None:
    """AI 분석/누적 성과 라우트를 등록한다."""
    _register_ai_analysis_route(kr_bp, logger=logger, deps=deps)
    _register_cumulative_performance_route(kr_bp, logger=logger, deps=deps)


def _register_ai_analysis_route(
    kr_bp: Any,
    *,
    logger: Any,
    deps: dict[str, Any],
) -> None:
    @kr_bp.route('/ai-analysis')
    def get_kr_ai_analysis():
        """KR AI 분석 전체 - kr_ai_analysis.json 직접 읽기 (V2 호환 최적화)"""
        def _handler():
            target_date = request.args.get("date")
            try:
                if target_date is not None:
                    target_date = normalize_ai_analysis_date(target_date)
            except ValueError:
                logger.warning("[AI Analysis] Invalid date rejected before file access")
                return jsonify({"error": "날짜는 유효한 YYYY-MM-DD 또는 YYYYMMDD 형식이어야 합니다."}), 400
            data_dir_getter = deps.get("data_dir_getter")
            data_dir = data_dir_getter() if data_dir_getter else None
            with result_publication_lock(data_dir) if data_dir else nullcontext():
                conflict = bool(data_dir and _vcp_ai_publication_conflicts(data_dir, target_date, logger))

                def load_verified_json(filename: str, **kwargs: Any) -> dict[str, Any]:
                    if conflict and is_vcp_ai_result_filename(filename):
                        return {}
                    return deps["load_json_file"](filename, **kwargs)

                payload = deps["build_ai_analysis_payload_for_target_date"](
                    target_date=target_date,
                    load_json_file=load_verified_json,
                    build_ai_signals_from_jongga_results=deps["build_ai_signals_from_jongga_results"],
                    normalize_ai_payload_tickers=deps["normalize_ai_payload_tickers"],
                    logger=logger,
                )
                if payload is None:
                    payload = deps["build_latest_ai_analysis_payload"](
                        load_json_file=load_verified_json,
                        should_use_jongga_ai_payload=deps["should_use_jongga_ai_payload"],
                        build_ai_signals_from_jongga_results=deps["build_ai_signals_from_jongga_results"],
                        normalize_ai_payload_tickers=deps["normalize_ai_payload_tickers"],
                        format_signal_date=deps["format_signal_date"],
                    )
                if conflict and not payload.get("signals"):
                    payload = {**payload, "publication_conflict": True}
                return jsonify(payload)

        return _execute_json_route(
            handler=_handler,
            logger=logger,
            error_label="Error getting AI analysis",
        )


def _register_cumulative_performance_route(
    kr_bp: Any,
    *,
    logger: Any,
    deps: dict[str, Any],
) -> None:
    @kr_bp.route('/closing-bet/cumulative')
    def get_cumulative_performance():
        """종가베팅 누적 성과 조회 (실제 데이터 연동)"""
        def _handler():
            # 잘못된 필터 값이 캐시 미스의 전체 계산을 일으키지 않도록 먼저 거른다.
            outcome = request.args.get("outcome")
            grade = request.args.get("grade")
            if outcome is not None and outcome not in _CUMULATIVE_OUTCOMES:
                return jsonify({"error": "outcome 은 WIN, LOSS, OPEN 가운데 하나여야 합니다."}), 400
            if grade is not None and grade not in _CUMULATIVE_GRADES:
                return jsonify({"error": "grade 는 S, A, B, D 가운데 하나여야 합니다."}), 400

            cache_signature = build_cumulative_cache_signature(
                get_data_path=deps.get("get_data_path"),
                data_dir_getter=deps.get("data_dir_getter"),
            )
            cached_payload = get_cached_cumulative_payload(
                signature=cache_signature,
                logger=logger,
            )
            if cached_payload is None:
                result_payloads = deps["load_jongga_result_payloads"]()
                raw_price_df = _load_cumulative_price_source(
                    deps=deps,
                    logger=logger,
                )
                price_df = deps["prepare_cumulative_price_dataframe"](raw_price_df)
                price_index = deps["build_ticker_price_index"](price_df)

                if not raw_price_df.empty and price_df.empty:
                    logger.warning("daily_prices.csv missing required columns (date, ticker)")

                trades = []
                for filepath, data in result_payloads:
                    signals = data.get("signals", [])
                    if not isinstance(signals, list):
                        continue

                    stats_date = deps["extract_stats_date_from_results_filename"](
                        filepath,
                        fallback_date=data.get("date", ""),
                    )
                    for signal in signals:
                        trade = deps["build_cumulative_trade_record"](
                            signal,
                            stats_date,
                            price_df,
                            price_index=price_index,
                        )
                        if trade:
                            trades.append(trade)

                kpi = deps["aggregate_cumulative_kpis"](trades, price_df, datetime.now())
                save_cached_cumulative_payload(
                    signature=cache_signature,
                    payload={"kpi": kpi, "trades": trades},
                    logger=logger,
                )
            else:
                kpi = cached_payload.get("kpi", {})
                trades = cached_payload.get("trades", [])
                if not isinstance(trades, list):
                    trades = []

            page = _parse_positive_int_query_arg(
                request.args.get("page", 1),
                default=1,
                minimum=1,
            )
            limit = _parse_positive_int_query_arg(
                request.args.get("limit", 50),
                default=50,
                minimum=1,
                maximum=500,
            )
            # 순번은 필터 전 전체 목록 기준으로 매겨 필터가 켜져도 거래마다 같은 번호를 남긴다.
            # 캐시가 쥔 dict 를 건드리지 않도록 사본에 붙인다.
            total = len(trades)
            numbered = [{**trade, "no": total - idx} for idx, trade in enumerate(trades)]
            filtered = [
                trade for trade in numbered
                if (outcome is None or trade.get("outcome") == outcome)
                and (grade is None or trade.get("grade") == grade)
            ]
            counts = {
                "total": total,
                "outcome": {key: sum(t.get("outcome") == key for t in trades) for key in _CUMULATIVE_OUTCOMES},
                "grade": {key: sum(t.get("grade") == key for t in trades) for key in _CUMULATIVE_GRADES},
            }
            # 등급 집합 밖의 거래(C·결측 등)는 누적 추천수에만 잡히므로 따로 세어 화면이 알린다.
            counts["other"] = total - sum(counts["grade"].values())
            paginated_trades, pagination = deps["paginate_items"](filtered, page, limit)

            return jsonify({"kpi": kpi, "trades": paginated_trades, "pagination": pagination, "counts": counts})

        return _execute_json_route(
            handler=_handler,
            logger=logger,
            error_label="Error calculating cumulative performance",
        )
