#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
KR Market VCP Reanalysis Service
"""

from __future__ import annotations

import asyncio
import logging
import json
import os
from datetime import datetime
from typing import Any, Callable, Iterable

import pandas as pd

from engine.config import app_config
from engine.ticker_utils import normalize_ticker
from engine.pandas_utils_safe import sanitize_for_json
from numpy_json_encoder import NumpyEncoder
from services.result_publication import commit_result_files, result_publication_lock
from services.vcp_publication import (
    validate_vcp_ai_publication, vcp_ai_publication_fingerprints, vcp_publication_fingerprint,
)
from engine.vcp_claude_analysis import claude_vcp_input_key, claude_vcp_prompt, matches_claude_vcp_input
from engine.vcp_ai_orchestration_helpers import (
    VCP_AI_RECOMMENDATION_FIELDS,
    VCP_AI_WRITTEN_FIELDS,
)
# signals_log.csv 의 읽기·병합·교체를 워커·프로세스 사이에서 직렬화한다([VCP-035]). `.env` 와 같은
# `<경로>.lock` flock 이며 재진입이 불가능하므로 감싸는 쪽 한 자리에서만 잡는다.
from services.common_env_service import _env_file_lock as signals_log_lock
from services.kr_market_data_cache_service import (
    atomic_write_text,
    load_json_payload_from_path,
)


_GEMINI_RECOMMENDATION_FIELD, _GPT_RECOMMENDATION_FIELD = VCP_AI_WRITTEN_FIELDS

_VCP_FORCE_PROVIDER_LABELS = {
    "gemini": "Gemini",
    "second": "Second AI",
}
_VCP_REANALYSIS_UPDATED_COLUMNS = ("ai_action", "ai_confidence", "ai_reason")


def prepare_vcp_signals_scope(
    signals_df: pd.DataFrame,
    target_date: str | None,
    today: str | None = None,
) -> tuple[str, pd.DataFrame]:
    """재분석 대상 범위(날짜)를 계산한다.

    날짜가 없으면 화면의 「최신」 탭과 같은 함수로 날짜를 고른다([VCP-027]). 고른 날짜의
    행은 판정 탈락분(CLOSED 등)까지 모두 대상에 둔다. 날짜를 지정한 갈래와 같은 범위다.
    """
    normalized_df = signals_df.copy()
    normalized_df["ticker"] = normalized_df["ticker"].astype(str).str.zfill(6)
    normalized_df["signal_date"] = normalized_df["signal_date"].astype(str)

    if target_date:
        target_date_alt = target_date.replace("-", "")
        scoped_df = normalized_df[
            (normalized_df["signal_date"] == target_date)
            | (normalized_df["signal_date"] == target_date_alt)
        ].copy()
        return target_date, scoped_df

    from app.routes.kr_market_helpers import _filter_signals_dataframe_by_date, _format_signal_date

    scoped_df, normalized_today = _filter_signals_dataframe_by_date(
        normalized_df, None, today or datetime.now().strftime("%Y-%m-%d")
    )
    if scoped_df.empty:
        return normalized_today, scoped_df.copy()
    return _format_signal_date(scoped_df["signal_date"].iloc[0]), scoped_df.copy()


def collect_failed_vcp_rows(
    scoped_df: pd.DataFrame,
    is_failed: Callable[[dict[str, Any]], bool],
) -> tuple[list[tuple[int, dict[str, Any]]], int]:
    """스코프 내 실패 행을 수집한다."""
    failed_rows: list[tuple[int, dict[str, Any]]] = []
    columns = list(scoped_df.columns)
    for idx, row_values in zip(scoped_df.index, scoped_df.itertuples(index=False, name=None)):
        row_dict = dict(zip(columns, row_values))
        if is_failed(row_dict):
            failed_rows.append((idx, row_dict))
    return failed_rows, len(scoped_df)


def collect_scoped_vcp_rows(
    scoped_df: pd.DataFrame,
) -> list[tuple[int, dict[str, Any]]]:
    """스코프 내 전체 행을 index/row_dict 목록으로 수집한다."""
    rows: list[tuple[int, dict[str, Any]]] = []
    columns = list(scoped_df.columns)
    for idx, row_values in zip(scoped_df.index, scoped_df.itertuples(index=False, name=None)):
        rows.append((idx, dict(zip(columns, row_values))))
    return rows


def resolve_vcp_second_recommendation_key(second_provider: str) -> str:
    """second_provider 문자열을 recommendation 필드명으로 변환한다.

    두 번째 자리의 결과(GPT, Z.ai 폴백 또는 Claude)는 모두 gpt_recommendation 에 담긴다 [VCP-046].
    """
    del second_provider
    return _GPT_RECOMMENDATION_FIELD


def normalize_vcp_force_provider(force_provider: str | None) -> str | None:
    """강제 재분석 provider 파라미터를 정규화한다."""
    provider = str(force_provider or "").strip().lower()
    if provider in {"", "auto", "default", "failed", "none"}:
        return None
    if provider in {"gemini"}:
        return "gemini"
    if provider in {"second", "secondary", "2nd"}:
        return "second"
    return None


def _resolve_reanalysis_mode_label(force_provider: str | None) -> str | None:
    return _VCP_FORCE_PROVIDER_LABELS.get(str(force_provider or "").strip().lower())


def load_vcp_ai_cache_map(
    *,
    target_date: str | None,
    signals_path: str,
    logger: logging.Logger,
    load_json_payload_from_path_fn: Callable[[str], Any] | None = None,
    ticker_filter: set[str] | None = None,
    required_recommendation_keys: set[str] | None = None,
    gpt_profile: tuple[str, str | None] | None = None,
    claude_input_keys: dict[str, str] | None = None,
    input_provider: str = "claude",
) -> tuple[bool, dict[str, dict[str, Any]]]:
    """
    VCP AI 캐시 파일들을 읽어 ticker 기준 추천 맵을 구성한다.

    반환값:
      - bool: AI 캐시 파일 존재 여부
      - dict: {ticker: {"gemini_recommendation": ..., "gpt_recommendation": ...}}
        과거 캐시(2026-02 등)에는 "perplexity_recommendation" 도 있을 수 있다(읽기 전용, [VCP-046]).
    """
    date_str = str(target_date or "").replace("-", "")
    data_dir = os.path.dirname(str(signals_path))
    candidate_files = [
        f"ai_analysis_results_{date_str}.json" if date_str else "",
        "ai_analysis_results.json",
        f"kr_ai_analysis_{date_str}.json" if date_str else "",
        "kr_ai_analysis.json",
    ]

    ai_data_map: dict[str, dict[str, Any]] = {}
    cache_file_exists = False
    json_loader = load_json_payload_from_path_fn or load_json_payload_from_path
    normalized_ticker_filter: set[str] | None = None
    if ticker_filter:
        normalized_ticker_filter = {
            str(ticker).strip().zfill(6)
            for ticker in ticker_filter
            if str(ticker).strip()
        }
    recommendation_keys = VCP_AI_RECOMMENDATION_FIELDS
    normalized_required_keys: set[str] | None = None
    if required_recommendation_keys:
        allowed_keys = set(recommendation_keys)
        filtered_required_keys = {
            str(key).strip()
            for key in required_recommendation_keys
            if str(key).strip() in allowed_keys
        }
        if filtered_required_keys:
            normalized_required_keys = filtered_required_keys
    unresolved_tickers: set[str] | None = None
    if normalized_ticker_filter and normalized_required_keys:
        unresolved_tickers = set(normalized_ticker_filter)

    for filename in candidate_files:
        if not filename:
            continue

        file_path = os.path.join(data_dir, filename)
        if not os.path.exists(file_path):
            continue

        try:
            try:
                payload = json_loader(file_path, deep_copy=False)
            except TypeError:
                payload = json_loader(file_path)
        except Exception as error:
            cache_file_exists = True
            logger.warning(f"VCP AI 캐시 로드 실패 ({filename}): {error}")
            continue
        # 날짜가 내장된 자료는 파일 이름과 별도로 일치해야 한다. 오래된 날짜별 파일은 이름으로 확인한다.
        if not isinstance(payload, dict):
            continue
        embedded_date = str(payload.get("signal_date") or "").replace("-", "")
        if date_str and (embedded_date != date_str if embedded_date else date_str not in filename):
            continue
        cache_file_exists = True

        signals = payload.get("signals", []) if isinstance(payload, dict) else []
        if not isinstance(signals, list):
            continue

        for item in signals:
            if not isinstance(item, dict):
                continue
            ticker = str(item.get("ticker") or item.get("stock_code") or "").zfill(6)
            if ticker == "000000":
                continue
            if (
                normalized_ticker_filter is not None
                and ticker not in normalized_ticker_filter
            ):
                continue

            ticker_entry = ai_data_map.setdefault(ticker, {})
            for key in recommendation_keys:
                value = item.get(key)
                if key == _GPT_RECOMMENDATION_FIELD and gpt_profile is not None and isinstance(value, dict):
                    if (value.get("model"), value.get("reasoning_effort")) != gpt_profile:
                        continue
                    if claude_input_keys is not None and not matches_claude_vcp_input(value, claude_input_keys.get(ticker), provider=input_provider):
                        continue
                if isinstance(value, dict) and value and not isinstance(ticker_entry.get(key), dict):
                    ticker_entry[key] = value
            if (
                unresolved_tickers is not None
                and ticker in unresolved_tickers
                and all(
                    isinstance(ticker_entry.get(required_key), dict)
                    for required_key in normalized_required_keys or ()
                )
            ):
                unresolved_tickers.discard(ticker)
                if not unresolved_tickers:
                    break
        if unresolved_tickers is not None and not unresolved_tickers:
            break

    return cache_file_exists, ai_data_map


def collect_missing_vcp_ai_rows(
    *,
    scoped_df: pd.DataFrame,
    ai_data_map: dict[str, dict[str, Any]],
    second_recommendation_key: str | None,
    require_gemini: bool = True,
) -> list[tuple[int, dict[str, Any]]]:
    """
    Gemini/Second AI 추천이 누락된 행을 수집한다.

    second_recommendation_key 가 None 이면 두 번째 provider 를 실행할 수 없는 구성이므로
    두 번째 열은 보지 않는다. 그러지 않으면 채울 수 없는 열을 기다리며 재분석을 부를
    때마다 스코프 전체가 대상이 된다.
    """
    missing_rows: list[tuple[int, dict[str, Any]]] = []
    columns = list(scoped_df.columns)

    for idx, row_values in zip(scoped_df.index, scoped_df.itertuples(index=False, name=None)):
        row_dict = dict(zip(columns, row_values))
        ticker = str(row_dict.get("ticker", "")).zfill(6)
        ai_item = ai_data_map.get(ticker, {})

        gemini_missing = require_gemini and not isinstance(ai_item.get("gemini_recommendation"), dict)
        second_missing = bool(second_recommendation_key) and not isinstance(
            ai_item.get(second_recommendation_key), dict
        )
        if gemini_missing or second_missing:
            missing_rows.append((idx, row_dict))

    return missing_rows


def _merge_reanalysis_updates_into_full_signals_frame(
    *,
    updated_signals_df: pd.DataFrame,
    signals_path: str,
    load_csv_file: Callable[[str], Any],
    target_indexes: Iterable[Any] | None = None,
) -> pd.DataFrame:
    """부분 컬럼 DataFrame의 AI 업데이트를 원본 전체 CSV 프레임에 병합한다.

    target_indexes 는 재분석이 실제로 갱신한 행이다. 주면 그 행만 병합한다. updated_signals_df 는
    AI 호출 전에 읽은 스냅샷이라, 나머지 행을 쓰면 그 사이 다른 실행이 저장한 값을 옛 값으로
    되돌린다([VCP-035]).
    """
    if target_indexes is not None:
        updated_signals_df = updated_signals_df.loc[list(target_indexes)]
    filename = os.path.basename(str(signals_path))
    try:
        # cache-backed loader가 지원하면 deep_copy=False 경로를 우선 사용해
        # 전체 CSV 재로드 시 불필요한 복사 비용을 줄인다.
        full_frame = load_csv_file(filename, deep_copy=False)
    except TypeError:
        # 하위 호환: kwargs를 받지 않는 테스트/legacy loader
        full_frame = load_csv_file(filename)
    if not isinstance(full_frame, pd.DataFrame):
        raise TypeError("load_csv_file_for_persist must return pandas.DataFrame")
    if full_frame.empty and not updated_signals_df.empty:
        raise ValueError("Full signals frame is empty while updated rows exist.")

    merged = full_frame.copy()
    target_index = merged.index.intersection(updated_signals_df.index)
    if len(target_index) != len(updated_signals_df.index):
        raise ValueError("Updated row index does not match full signals frame index.")

    # 재분석은 AI 호출 동안 잠금을 쥐지 않는다. 그 사이 다른 쓰기가 파일을 다시 정렬했으면
    # 같은 index 가 다른 종목을 가리키므로, 덮지 않고 실패로 끝낸다([VCP-035]).
    for key in ("ticker", "signal_date"):
        if key not in merged.columns or key not in updated_signals_df.columns:
            continue
        current = merged.loc[target_index, key].astype(str).str.strip()
        expected = updated_signals_df.loc[target_index, key].astype(str).str.strip()
        if key == "ticker":
            current, expected = current.str.zfill(6), expected.str.zfill(6)
        if not current.equals(expected):
            raise ValueError(
                f"signals_log.csv rows moved during reanalysis ({key} mismatch). "
                "Another run rewrote the log; run the reanalysis again."
            )

    for column in _VCP_REANALYSIS_UPDATED_COLUMNS:
        if column not in updated_signals_df.columns:
            continue
        if column in {"ai_action", "ai_reason"}:
            merged[column] = merged[column].astype(object)
        merged.loc[target_index, column] = updated_signals_df.loc[target_index, column].to_numpy()
    return merged


def write_vcp_signals_csv_atomic(
    signals_df: pd.DataFrame,
    signals_path: str,
    *,
    load_csv_file: Callable[[str], Any] | None = None,
    logger: logging.Logger | None = None,
    target_indexes: Iterable[Any] | None = None,
) -> None:
    """signals_log.csv를 원자적으로 저장하고 캐시를 무효화한다."""
    persist_frame = signals_df
    if callable(load_csv_file):
        try:
            persist_frame = _merge_reanalysis_updates_into_full_signals_frame(
                updated_signals_df=signals_df,
                signals_path=signals_path,
                load_csv_file=load_csv_file,
                target_indexes=target_indexes,
            )
        except Exception as error:
            if logger is not None:
                logger.error("Failed to merge VCP reanalysis updates into full signals frame: %s", error)
            raise

    # 공유 로더는 dtype 없이 읽어 티커를 정수(33530)로 돌려준다. 쓰기 경로가 모두 이 함수를
    # 지나므로 여기서 앞자리 0 을 되살린다([VCP-042]). 결측은 "000nan" 이 되지 않게 빈 칸으로 둔다
    if "ticker" in persist_frame.columns:
        tickers = persist_frame["ticker"]
        persist_frame = persist_frame.assign(ticker=tickers.astype(str).str.zfill(6).where(tickers.notna()))
    csv_content = persist_frame.to_csv(index=False)
    # 기존 utf-8-sig 저장 형식을 유지한다.
    atomic_write_text(signals_path, f"\ufeff{csv_content}")


def merge_vcp_reanalysis_target_rows(
    primary_rows: list[tuple[int, dict[str, Any]]],
    additional_rows: list[tuple[int, dict[str, Any]]],
) -> list[tuple[int, dict[str, Any]]]:
    """기본 대상(primary)과 추가 대상(additional)을 index 기준으로 병합한다."""
    merged_rows = list(primary_rows)
    seen_indexes = {idx for idx, _ in primary_rows}

    for idx, row in additional_rows:
        if idx in seen_indexes:
            continue
        merged_rows.append((idx, row))
        seen_indexes.add(idx)

    return merged_rows


def run_async_analyzer_batch(analyzer: Any, stocks_to_analyze: list[dict[str, Any]]) -> dict[str, Any]:
    """비동기 analyzer 배치를 동기 컨텍스트에서 실행한다."""
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(analyzer.analyze_batch(stocks_to_analyze))
    finally:
        loop.close()
        asyncio.set_event_loop(None)


def run_async_analyzer_batch_with_control(
    *,
    analyzer: Any,
    stocks_to_analyze: list[dict[str, Any]],
    should_stop: Callable[[], bool] | None,
    on_progress: Callable[[int, int, str], None] | None,
    logger: logging.Logger,
) -> tuple[dict[str, Any], bool]:
    """중지/진행률 콜백을 지원하는 비동기 analyzer 배치 실행."""
    if not stocks_to_analyze:
        return {}, False

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    results: dict[str, Any] = {}
    cancelled = False
    total = len(stocks_to_analyze)

    try:
        for idx, stock in enumerate(stocks_to_analyze, start=1):
            ticker = str(stock.get("ticker", "")).zfill(6)
            stock_name = str(stock.get("name") or ticker)

            if callable(should_stop) and should_stop():
                cancelled = True
                break

            try:
                if hasattr(analyzer, "analyze_stock"):
                    analyzed = loop.run_until_complete(analyzer.analyze_stock(stock_name, stock))
                    if isinstance(analyzed, dict):
                        results[ticker] = analyzed
                else:
                    batch_result = loop.run_until_complete(analyzer.analyze_batch([stock]))
                    if isinstance(batch_result, dict):
                        batch_item = batch_result.get(ticker)
                        if isinstance(batch_item, dict):
                            results[ticker] = batch_item
            except Exception as error:
                logger.error(f"[VCP Reanalysis] {stock_name} 분석 실패: {error}")
            finally:
                if callable(on_progress):
                    try:
                        on_progress(idx, total, ticker)
                    except Exception as callback_error:
                        logger.debug(f"[VCP Reanalysis] progress callback 실패: {callback_error}")

        if callable(should_stop) and should_stop():
            cancelled = True
    finally:
        loop.close()
        asyncio.set_event_loop(None)

    return results, cancelled


def validate_vcp_reanalysis_source_frame(
    signals_df: pd.DataFrame,
) -> tuple[int | None, dict[str, Any] | None]:
    """VCP 실패 재분석용 원본 DataFrame 유효성을 검증한다."""
    if signals_df.empty:
        return 404, {"status": "error", "message": "signals_log.csv 데이터가 없습니다."}

    if "ticker" not in signals_df.columns:
        return 400, {"status": "error", "message": "signals_log.csv에 ticker 컬럼이 없습니다."}

    if "signal_date" not in signals_df.columns:
        return 400, {"status": "error", "message": "signals_log.csv에 signal_date 컬럼이 없습니다."}

    return None, None


def build_vcp_reanalysis_no_targets_payload(
    target_date: str,
    total_in_scope: int,
    mode_label: str | None = None,
) -> dict[str, Any]:
    if mode_label:
        message = f"{mode_label} 강제 재분석 대상이 없습니다."
    else:
        message = "재분석이 필요한 실패/누락 항목이 없습니다."
    return {
        "status": "success",
        "message": message,
        "target_date": target_date,
        "total_in_scope": total_in_scope,
        "failed_targets": 0,
        "updated_count": 0,
        "still_failed_count": 0,
        "cache_files_updated": 0,
    }


def build_vcp_reanalysis_success_payload(
    target_date: str,
    total_in_scope: int,
    failed_targets: int,
    updated_count: int,
    still_failed_count: int,
    cache_files_updated: int,
    mode_label: str | None = None,
) -> dict[str, Any]:
    if mode_label:
        message = f"{mode_label} 강제 재분석 {failed_targets}건 중 {updated_count}건 완료"
    else:
        message = f"실패 {failed_targets}건 중 {updated_count}건 재분석 완료"
    return {
        "status": "success",
        "message": message,
        "target_date": target_date,
        "total_in_scope": total_in_scope,
        "failed_targets": failed_targets,
        "updated_count": updated_count,
        "still_failed_count": still_failed_count,
        "cache_files_updated": cache_files_updated,
    }


def build_vcp_reanalysis_cancelled_payload(
    target_date: str,
    total_in_scope: int,
    failed_targets: int,
    updated_count: int,
    still_failed_count: int,
    cache_files_updated: int,
    mode_label: str | None = None,
) -> dict[str, Any]:
    if mode_label:
        message = f"사용자 요청으로 {mode_label} 강제 재분석이 중지되었습니다."
    else:
        message = "사용자 요청으로 실패 AI 재분석이 중지되었습니다."
    return {
        "status": "cancelled",
        "message": message,
        "target_date": target_date,
        "total_in_scope": total_in_scope,
        "failed_targets": failed_targets,
        "updated_count": updated_count,
        "still_failed_count": still_failed_count,
        "cache_files_updated": cache_files_updated,
    }


def _reanalysis_input_fingerprint(frame: pd.DataFrame, target_date: str, columns: list[str]) -> tuple[str, ...]:
    """AI가 읽은 판정과 기술 지표를 비교한다. 실시간 가격과 생명주기 상태는 제외한다."""
    records = frame.reindex(columns=columns).to_dict("records")
    fingerprints = [vcp_publication_fingerprint(records, target_date)]
    for field in ("entry_price", "vcp_score", "contraction_ratio", "foreign_5d", "inst_5d", "foreign_1d", "inst_1d", "is_vcp"):
        if field in columns:
            projected = [
                {"signal_date": row.get("signal_date"), "ticker": row.get("ticker"),
                 "score": row.get(field), "ai_action": field}
                for row in records
            ]
            fingerprints.append(vcp_publication_fingerprint(projected, target_date))
    return tuple(fingerprints)


def _commit_reanalysis_publication(
    *, signals_path: str, signals_df: pd.DataFrame, target_indexes: list[Any],
    target_date: str, ai_results: dict[str, Any], updated_recommendations: dict[str, Any],
    load_csv_file: Callable[..., Any] | None, logger: logging.Logger,
    expected_fingerprint: tuple[str, ...], fingerprint_columns: list[str],
) -> int | None:
    """지문이 있는 게시 결과는 CSV·메타데이터·AI 캐시를 함께 갱신한다."""
    from app.routes.kr_market_vcp_signal_helpers import _is_vcp_ai_analysis_failed
    from services.common_update_ai_analysis_service import _prepare_ai_analysis_files, _valid_recommendations

    data_dir = os.path.dirname(signals_path) or "."
    latest_path = os.path.join(data_dir, "vcp_signals_latest.json")
    with result_publication_lock(data_dir):
        with signals_log_lock(signals_path):
            with signals_log_lock(latest_path):
                if not os.path.isfile(signals_path):
                    return None
                latest = None
                if os.path.isfile(latest_path):
                    with open(latest_path, encoding="utf-8") as source:
                        latest = json.load(source)
                    if not isinstance(latest, dict) or not isinstance(latest.get("signals"), list):
                        raise ValueError("VCP 게시 메타데이터 형식이 잘못되었습니다.")
                loader = load_csv_file or (lambda _name, **_kwargs: pd.read_csv(signals_path, dtype={"ticker": str}))
                merged = _merge_reanalysis_updates_into_full_signals_frame(
                    updated_signals_df=signals_df, signals_path=signals_path,
                    load_csv_file=loader, target_indexes=target_indexes,
                )
                merged["ticker"] = merged["ticker"].astype(str).str.zfill(6)
                before = loader(os.path.basename(signals_path))
                before_dates = before["signal_date"].astype(str).str.replace("-", "", regex=False)
                current_scope = before.loc[before_dates == target_date.replace("-", "")]
                if _reanalysis_input_fingerprint(current_scope, target_date, fingerprint_columns) != expected_fingerprint:
                    raise ValueError("AI 분석 중 VCP 시그널이 변경되어 재분석 결과 저장을 중단했습니다.")
                latest_date = str(latest.get("date") or "") if latest is not None else ""
                if latest is not None:
                    latest_before = before.loc[before_dates == latest_date.replace("-", "")]
                    if "publication_ai_fingerprints" in latest:
                        validate_vcp_ai_publication(data_dir, latest["publication_ai_fingerprints"])
                    old_fingerprint = latest.get("publication_fingerprint")
                    if old_fingerprint is None:
                        csv_tickers = sorted(normalize_ticker(ticker) for ticker in latest_before["ticker"])
                        json_tickers = sorted(normalize_ticker(row.get("ticker")) for row in latest["signals"] if isinstance(row, dict))
                        if csv_tickers != json_tickers or len(json_tickers) != len(latest["signals"]):
                            raise ValueError("VCP 게시 시그널 종목이 일치하지 않습니다.")
                    elif (vcp_publication_fingerprint(latest_before.to_dict("records"), latest_date) != old_fingerprint
                          or vcp_publication_fingerprint(latest["signals"], latest_date) != old_fingerprint):
                        raise ValueError("VCP 게시 시그널 지문이 일치하지 않습니다.")
                writes = {"signals_log.csv": "\ufeff" + merged.to_csv(index=False)}
                if latest_date == target_date:
                    day_rows = merged.loc[merged["signal_date"].astype(str).str.replace("-", "", regex=False) == latest_date.replace("-", "")].to_dict("records")
                    latest["signals"] = day_rows
                    latest["publication_fingerprint"] = vcp_publication_fingerprint(day_rows, latest_date)
                    if isinstance(latest.get("ai_summary"), dict):
                        latest["ai_summary"]["target_count"] = len(day_rows)
                        latest["ai_summary"]["signals_with_recommendation"] = sum(not _is_vcp_ai_analysis_failed(row) for row in day_rows)
                rows = {}
                for ticker, payload in (ai_results or {}).items():
                    key = normalize_ticker(ticker)
                    if key and isinstance(payload, dict):
                        rows[key] = {**payload, "ticker": key}
                for ticker, recommendation in (updated_recommendations or {}).items():
                    key = normalize_ticker(ticker)
                    if key and isinstance(recommendation, dict) and recommendation:
                        row = rows.setdefault(key, {"ticker": key})
                        if "gemini_recommendation" not in _valid_recommendations(row):
                            row["gemini_recommendation"] = recommendation
                updates = {key: row for key, row in rows.items() if _valid_recommendations(row)}
                with signals_log_lock(os.path.join(data_dir, "kr_ai_analysis.json")):
                    if updates:
                        writes.update(_prepare_ai_analysis_files(
                            data_dir=data_dir, analysis_date=target_date,
                            results={"signals": list(rows.values())}, updates=updates,
                        ))
                    if latest_date == target_date:
                        latest["publication_ai_fingerprints"] = vcp_ai_publication_fingerprints(data_dir, latest_date, writes)
                        writes["vcp_signals_latest.json"] = json.dumps(sanitize_for_json(latest), ensure_ascii=False, indent=2, cls=NumpyEncoder, allow_nan=False)
                    commit_result_files(data_dir, writes)
                logger.info("VCP 재분석 게시 완료: %s", target_date)
                return len(updates)


def execute_vcp_failed_ai_reanalysis(
    target_date: str | None,
    signals_df: pd.DataFrame,
    signals_path: str,
    update_cache_files: Callable[[str, dict[str, Any]], int],
    logger: logging.Logger,
    force_provider: str | None = None,
    load_csv_file_for_persist: Callable[[str], Any] | None = None,
    should_stop: Callable[[], bool] | None = None,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> tuple[int, dict[str, Any]]:
    """VCP 실패 AI 재분석 전체 파이프라인을 실행한다."""
    try:
        from app.routes.kr_market_helpers import (
            _apply_vcp_reanalysis_updates,
            _build_vcp_stock_payloads,
            _is_vcp_ai_analysis_failed,
        )
        from engine.vcp_ai_analyzer import get_vcp_analyzer

        normalized_target_date = str(target_date).strip() if target_date else None
        normalized_target_date, scoped_df = prepare_vcp_signals_scope(
            signals_df=signals_df,
            target_date=normalized_target_date,
        )
        normalized_force_provider = normalize_vcp_force_provider(force_provider)
        mode_label = _resolve_reanalysis_mode_label(normalized_force_provider)

        if scoped_df.empty:
            return 404, {
                "status": "error",
                "message": f"해당 날짜({normalized_target_date})의 VCP 시그널 데이터가 없습니다.",
            }

        fingerprint_columns = [
            column for column in (
                "signal_date", "ticker", "score", "ai_action", "ai_confidence", "ai_reason",
                "entry_price", "vcp_score", "contraction_ratio", "foreign_5d", "inst_5d",
                "foreign_1d", "inst_1d", "is_vcp",
            )
            if column in scoped_df.columns
        ]
        expected_fingerprint = _reanalysis_input_fingerprint(
            scoped_df, normalized_target_date, fingerprint_columns,
        )

        ticker_series = scoped_df["ticker"].astype(str).str.strip().str.zfill(6)
        scoped_tickers: set[str] = {
            ticker
            for ticker in ticker_series.tolist()
            if ticker and ticker != "000000"
        }

        failed_rows, total_in_scope = collect_failed_vcp_rows(
            scoped_df=scoped_df,
            is_failed=_is_vcp_ai_analysis_failed,
        )

        # 설정값이 아니라 analyzer 가 확정한 provider 를 읽는다. 설정값과 확정값이 갈리면
        # 캐시 판정이 실행 결과가 없는 칸을 기다려, 재분석을 부를 때마다 스코프 전체가
        # 다시 호출된다.
        analyzer = get_vcp_analyzer()
        providers = getattr(analyzer, "providers", ["gemini"])
        if {"gpt", "claude"}.intersection(providers) and "gemini" not in providers and not analyzer.second_provider:
            return 503, {
                "status": "error",
                "message": (
                    "Claude 분석을 사용할 수 없습니다. Anthropic 프로젝트 키를 확인하세요."
                    if "claude" in providers else
                    "GPT 분석을 사용할 수 없습니다. OpenAI 키와 VCP 제공자 설정을 확인하세요."
                ),
            }
        effective_second_provider = analyzer.second_provider
        second_profile = getattr(analyzer, "claude_profile" if effective_second_provider == "claude" else "gpt_profile", None)
        second_recommendation_key = (
            resolve_vcp_second_recommendation_key(effective_second_provider)
            if effective_second_provider
            else None
        )
        require_gemini = (
            "gemini" in getattr(analyzer, "providers", ["gemini"])
            and getattr(analyzer, "gemini_client", True) is not None
        )
        required_recommendation_keys = {_GEMINI_RECOMMENDATION_FIELD} if require_gemini else set()
        if second_recommendation_key:
            required_recommendation_keys.add(second_recommendation_key)

        cache_exists = False
        ai_data_map: dict[str, dict[str, Any]] = {}
        if normalized_force_provider not in {"gemini", "second"}:
            claude_input_keys = None
            if effective_second_provider in {"claude", "codex"}:
                claude_input_keys = {
                    stock["ticker"]: claude_vcp_input_key(claude_vcp_prompt(stock))
                    for stock in _build_vcp_stock_payloads(scoped_df.to_dict("records"))
                }
            cache_exists, ai_data_map = load_vcp_ai_cache_map(
                target_date=normalized_target_date,
                signals_path=signals_path,
                logger=logger,
                ticker_filter=scoped_tickers,
                required_recommendation_keys=required_recommendation_keys,
                gpt_profile=(second_profile.model, second_profile.effort)
                if second_recommendation_key and second_profile else None,
                claude_input_keys=claude_input_keys,
                input_provider=effective_second_provider or "claude",
            )

        if normalized_force_provider in {"gemini", "second"}:
            target_rows = collect_scoped_vcp_rows(scoped_df)
        else:
            target_rows = list(failed_rows)
            if cache_exists or effective_second_provider in {"claude", "codex"}:
                missing_rows = collect_missing_vcp_ai_rows(
                    scoped_df=scoped_df,
                    ai_data_map=ai_data_map,
                    second_recommendation_key=second_recommendation_key,
                    require_gemini=require_gemini,
                )
                target_rows = merge_vcp_reanalysis_target_rows(target_rows, missing_rows)

        failed_targets = len(target_rows)

        if failed_targets == 0:
            return 200, build_vcp_reanalysis_no_targets_payload(
                target_date=normalized_target_date,
                total_in_scope=total_in_scope,
                mode_label=mode_label,
            )

        if not analyzer.get_available_providers():
            return 503, {
                "status": "error",
                "message": "사용 가능한 AI Provider가 없습니다.",
            }

        # get_available_providers 는 클라이언트가 떠 있는지만 보고 두 번째 자리가 확정되었는지는
        # 보지 않는다. 이 검사가 없으면 Second 강제 재분석이 스코프 전체를 대상으로 잡은 뒤
        # 아무 provider 도 실행하지 못해, 원인을 알리지 않은 채 전 종목을 실패로 집계한다.
        if normalized_force_provider == "second" and not effective_second_provider:
            return 503, {
                "status": "error",
                "message": (
                    "두 번째 AI Provider를 실행할 수 없습니다. "
                    "VCP_SECOND_PROVIDER·VCP_AI_PROVIDERS 설정과 프로젝트 API 키를 확인하세요. "
                    "바꾼 값은 워커를 모두 재기동해야 반영됩니다."
                ),
            }

        apply_rows: list[tuple[int, dict[str, Any]]] = []
        second_only_rows: list[tuple[int, dict[str, Any]]] = []
        skip_gemini_tickers: set[str] = set()
        skip_second_tickers: set[str] = set()

        if normalized_force_provider == "gemini":
            apply_rows = list(target_rows)
            for _, row in target_rows:
                ticker = str(row.get("ticker", "")).zfill(6)
                skip_second_tickers.add(ticker)
        elif normalized_force_provider == "second":
            second_only_rows = list(target_rows)
            for _, row in target_rows:
                ticker = str(row.get("ticker", "")).zfill(6)
                skip_gemini_tickers.add(ticker)
        else:
            failed_indexes = {idx for idx, _ in failed_rows}
            for idx, row in target_rows:
                ticker = str(row.get("ticker", "")).zfill(6)
                ai_item = ai_data_map.get(ticker, {})
                has_cached_gemini = not require_gemini or isinstance(ai_item.get("gemini_recommendation"), dict)
                has_cached_second = not second_recommendation_key or isinstance(
                    ai_item.get(second_recommendation_key), dict
                )

                is_second_only = (
                    idx not in failed_indexes
                    and has_cached_gemini
                    and not has_cached_second
                )
                is_gemini_only = (
                    idx not in failed_indexes
                    and not has_cached_gemini
                    and has_cached_second
                )
                if is_second_only:
                    second_only_rows.append((idx, row))
                    skip_gemini_tickers.add(ticker)
                    continue
                if is_gemini_only:
                    skip_second_tickers.add(ticker)

                apply_rows.append((idx, row))

        stocks_to_analyze = _build_vcp_stock_payloads([row for _, row in target_rows])
        for stock_item in stocks_to_analyze:
            ticker = str(stock_item.get("ticker", "")).zfill(6)
            if ticker in skip_gemini_tickers:
                stock_item["skip_gemini"] = True
            if ticker in skip_second_tickers:
                stock_item["skip_second"] = True

        if callable(should_stop) or callable(on_progress):
            # 배치 루프는 처리한 종목마다(분석이 예외로 끝나도) finally 에서 진행 콜백을 부른다
            processed_tickers: set[str] = set()

            def _track_progress(done: int, total: int, ticker: str) -> None:
                processed_tickers.add(ticker)
                if callable(on_progress):
                    on_progress(done, total, ticker)

            ai_results, cancelled = run_async_analyzer_batch_with_control(
                analyzer=analyzer,
                stocks_to_analyze=stocks_to_analyze,
                should_stop=should_stop,
                on_progress=_track_progress,
                logger=logger,
            )
            if cancelled:
                # 닿지 않은 행에 실패 값을 쓰면 기존 AI 값을 지운다([VCP-039]). 판정은 티커 단위라
                # 같은 티커의 행은 함께 남으며, 결과도 ai_results[ticker] 하나를 공유한다
                apply_rows = [e for e in apply_rows if str(e[1].get("ticker", "")).zfill(6) in processed_tickers]
                second_only_rows = [
                    e for e in second_only_rows if str(e[1].get("ticker", "")).zfill(6) in processed_tickers
                ]
        else:
            ai_results = run_async_analyzer_batch(
                analyzer=analyzer,
                stocks_to_analyze=stocks_to_analyze,
            )
            cancelled = False

        for column in ("ai_action", "ai_reason"):
            if column in signals_df.columns:
                signals_df[column] = signals_df[column].astype(object)
        updated_count, still_failed_count, updated_recommendations = _apply_vcp_reanalysis_updates(
            signals_df,
            apply_rows,
            ai_results,
            keep_valid_verdicts=normalized_force_provider is None,
        )

        second_only_success_count = 0
        second_only_failed_count = 0
        for _, row in second_only_rows:
            ticker = str(row.get("ticker", "")).zfill(6)
            rec_payload = ai_results.get(ticker, {}) if isinstance(ai_results, dict) else {}
            second_rec = rec_payload.get(second_recommendation_key) if isinstance(rec_payload, dict) else None
            if isinstance(second_rec, dict) and second_rec:
                second_only_success_count += 1
            else:
                second_only_failed_count += 1

        updated_count += second_only_success_count
        still_failed_count += second_only_failed_count

        cache_files_updated = _commit_reanalysis_publication(
            signals_path=signals_path, signals_df=signals_df,
            target_indexes=[idx for idx, _ in apply_rows], target_date=normalized_target_date,
            ai_results=ai_results, updated_recommendations=updated_recommendations,
            load_csv_file=load_csv_file_for_persist, logger=logger,
            expected_fingerprint=expected_fingerprint, fingerprint_columns=fingerprint_columns,
        )
        if cache_files_updated is None:
            with signals_log_lock(signals_path):
                write_vcp_signals_csv_atomic(
                    signals_df, signals_path, load_csv_file=load_csv_file_for_persist,
                    logger=logger, target_indexes=[idx for idx, _ in apply_rows],
                )
            try:
                cache_files_updated = update_cache_files(
                    normalized_target_date, updated_recommendations, ai_results,
                )
            except TypeError:
                cache_files_updated = update_cache_files(normalized_target_date, updated_recommendations)

        if cancelled:
            return 200, build_vcp_reanalysis_cancelled_payload(
                target_date=normalized_target_date,
                total_in_scope=total_in_scope,
                failed_targets=failed_targets,
                updated_count=updated_count,
                still_failed_count=still_failed_count,
                cache_files_updated=cache_files_updated,
                mode_label=mode_label,
            )

        return 200, build_vcp_reanalysis_success_payload(
            target_date=normalized_target_date,
            total_in_scope=total_in_scope,
            failed_targets=failed_targets,
            updated_count=updated_count,
            still_failed_count=still_failed_count,
            cache_files_updated=cache_files_updated,
            mode_label=mode_label,
        )
    except Exception as e:
        logger.error(f"Error reanalyzing VCP failed AI: {e}")
        return 500, {"status": "error", "message": str(e)}


__all__ = [
    "prepare_vcp_signals_scope",
    "collect_failed_vcp_rows",
    "resolve_vcp_second_recommendation_key",
    "normalize_vcp_force_provider",
    "load_vcp_ai_cache_map",
    "collect_missing_vcp_ai_rows",
    "merge_vcp_reanalysis_target_rows",
    "write_vcp_signals_csv_atomic",
    "run_async_analyzer_batch",
    "run_async_analyzer_batch_with_control",
    "validate_vcp_reanalysis_source_frame",
    "build_vcp_reanalysis_no_targets_payload",
    "build_vcp_reanalysis_success_payload",
    "build_vcp_reanalysis_cancelled_payload",
    "execute_vcp_failed_ai_reanalysis",
]
