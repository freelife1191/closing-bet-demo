#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
KR Market VCP Payload Service
"""

from __future__ import annotations

import logging
import os
from functools import wraps
from datetime import datetime
from typing import Any, Callable

import pandas as pd
from engine.screening_runtime import resolve_vcp_signals_to_show

from services.result_publication import result_publication_lock
from services.vcp_publication import validate_vcp_ai_publication, vcp_publication_fingerprint
from services.kr_market_csv_utils import load_csv_readonly as _load_csv_readonly
from services.kr_market_data_cache_service import load_json_payload_from_path
from services.kr_market_vcp_signals_cache import (
    build_vcp_signals_cache_signature,
    get_cached_vcp_signals,
    save_cached_vcp_signals,
)



def _with_publication_snapshot(func):
    @wraps(func)
    def wrapped(*args, **kwargs):
        data_dir = kwargs.get("data_dir", args[14] if len(args) > 14 else "data")
        with result_publication_lock(data_dir):
            return func(*args, **kwargs)
    return wrapped


@_with_publication_snapshot
def build_vcp_signals_payload(
    req_date: str | None,
    load_csv_file: Callable[[str], pd.DataFrame],
    load_json_file: Callable[..., dict[str, Any]],
    filter_signals_dataframe_by_date: Callable[[pd.DataFrame, str | None, str], tuple[pd.DataFrame, str]],
    build_vcp_signals_from_dataframe: Callable[[pd.DataFrame], list[dict[str, Any]]],
    load_latest_vcp_price_map: Callable[[], dict[str, Any]],
    apply_latest_prices_to_jongga_signals: Callable[[list[dict[str, Any]], dict[str, Any]], int],
    sort_and_limit_vcp_signals: Callable[[list[dict[str, Any]], int], list[dict[str, Any]]],
    build_ai_data_map: Callable[[dict[str, Any]], dict[str, Any]],
    merge_legacy_ai_fields_into_map: Callable[[dict[str, Any], dict[str, Any]], None],
    merge_ai_data_into_vcp_signals: Callable[[list[dict[str, Any]], dict[str, Any]], int],
    count_total_scanned_stocks: Callable[[str], int],
    logger: logging.Logger,
    now: datetime | None = None,
    data_dir: str = "data",
) -> dict[str, Any]:
    """VCP 시그널 응답 payload를 구성한다."""
    current_time = now or datetime.now()
    signals, source, stale_warning = _load_vcp_signals(
        req_date=req_date,
        load_csv_file=load_csv_file,
        filter_signals_dataframe_by_date=filter_signals_dataframe_by_date,
        build_vcp_signals_from_dataframe=build_vcp_signals_from_dataframe,
        logger=logger,
        current_time=current_time,
        data_dir=data_dir,
    )

    try:
        latest = load_json_payload_from_path(os.path.join(data_dir, "vcp_signals_latest.json"), deep_copy=False)
    except Exception as error:
        logger.warning("Failed to load latest VCP metadata: %s", error)
        latest = None
    latest_date = latest.get("date") if isinstance(latest, dict) else None
    latest_signals = latest.get("signals") if isinstance(latest, dict) else None
    selected_date = _resolve_single_signal_date(signals)
    metadata_matches = (
        isinstance(latest_date, str)
        and isinstance(latest_signals, list)
        and ((req_date and req_date == latest_date) or (not req_date and (not selected_date or latest_date >= selected_date)))
    )
    publication_conflict = bool(
        (isinstance(latest_date, str) and (
            (not isinstance(latest_signals, list)
             and ((req_date and req_date == latest_date) or (not req_date and selected_date == latest_date)))
            or (selected_date and selected_date > latest_date and (not req_date or req_date == selected_date))
        ))
        or (not latest_date and selected_date and (not req_date or req_date == selected_date)
            and os.path.isfile(os.path.join(data_dir, "vcp_signals_latest.json")))
    )
    if metadata_matches:
        try:
            csv_rows = _load_csv_readonly(
                load_csv_file, "signals_log.csv", usecols=["signal_date", "ticker", "score", "ai_action", "ai_confidence", "ai_reason"],
            )
            if not {"signal_date", "ticker"}.issubset(csv_rows.columns):
                raise ValueError("VCP 시그널 CSV의 날짜 또는 종목 열이 없습니다.")
            day_rows = csv_rows.loc[csv_rows["signal_date"] == latest_date, "ticker"]
            csv_tickers = day_rows.dropna().astype(str).str.strip().str.zfill(6).tolist()
            metadata_tickers = [
                str(item.get("ticker") or "").strip().zfill(6)
                for item in latest_signals if isinstance(item, dict)
            ]
            publication_conflict = (
                len(csv_tickers) != len(set(csv_tickers))
                or len(metadata_tickers) != len(latest_signals)
                or len(metadata_tickers) != len(set(metadata_tickers))
                or set(csv_tickers) != set(metadata_tickers)
            )
            fingerprint = latest.get("publication_fingerprint")
            if "publication_ai_fingerprints" in latest:
                validate_vcp_ai_publication(data_dir, latest["publication_ai_fingerprints"])
            if fingerprint is not None:
                day_frame = csv_rows.loc[csv_rows["signal_date"] == latest_date]
                publication_conflict = publication_conflict or (
                    not isinstance(fingerprint, str)
                    or vcp_publication_fingerprint(day_frame.to_dict("records"), latest_date) != fingerprint
                    or vcp_publication_fingerprint(latest_signals, latest_date) != fingerprint
                )
        except (OSError, ValueError, pd.errors.ParserError) as error:
            logger.warning("VCP 게시 데이터 대조 실패: %s", error)
            publication_conflict = True
    if publication_conflict:
        logger.warning("VCP 최신 메타데이터와 CSV 종목이 일치하지 않습니다.")
        metadata_matches = False
        stale_warning = "VCP 게시 메타데이터와 시그널 기록이 일치하지 않습니다. 저장 상태를 확인해 주세요."
    if metadata_matches and not latest_signals:
        signals = []
        source = "vcp_signals_latest.json"
        stale_warning = None

    try:
        latest_price_map = load_latest_vcp_price_map()
        if latest_price_map:
            apply_latest_prices_to_jongga_signals(signals, latest_price_map)
    except Exception as e:
        logger.warning(f"Failed to inject real-time prices: {e}")

    if signals:
        signals = sort_and_limit_vcp_signals(
            signals,
            limit=resolve_vcp_signals_to_show(default=20, minimum=0),
        )
        if not publication_conflict:
            try:
                _merge_ai_into_vcp_signals(
                    signals=signals,
                    load_json_file=load_json_file,
                    build_ai_data_map=build_ai_data_map,
                    merge_legacy_ai_fields_into_map=merge_legacy_ai_fields_into_map,
                    merge_ai_data_into_vcp_signals=merge_ai_data_into_vcp_signals,
                    logger=logger,
                    current_time=current_time,
                )
            except Exception as e:
                logger.warning(f"Failed to merge AI data into signals: {e}")

    total_scanned = _resolve_total_scanned_stocks_count(
        count_total_scanned_stocks=count_total_scanned_stocks,
        data_dir=data_dir,
        logger=logger,
    )

    payload = {
        "signals": signals,
        "count": len(signals),
        "total_scanned": total_scanned,
        "generated_at": current_time.isoformat(),
        "source": source,
    }
    if publication_conflict:
        payload["publication_conflict"] = True
    if metadata_matches and (not signals or selected_date == latest_date):
        payload["signal_date"] = latest_date
        for key in ("input_quality", "screening_stats", "ai_summary"):
            if key in latest:
                payload[key] = latest[key]
    if stale_warning:
        payload["stale_warning"] = stale_warning
    return payload


def _resolve_total_scanned_stocks_count(
    *,
    count_total_scanned_stocks: Callable[[str], int],
    data_dir: str,
    logger: logging.Logger,
) -> int:
    try:
        value = count_total_scanned_stocks(data_dir)
    except TypeError:
        try:
            # 하위 호환: 무인자 콜백도 허용한다.
            value = count_total_scanned_stocks()
        except Exception as error:
            logger.warning(f"Failed to count scanned stocks: {error}")
            return 0
    except Exception as error:
        logger.warning(f"Failed to count scanned stocks: {error}")
        return 0

    if value is None:
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _load_vcp_signals(
    req_date: str | None,
    load_csv_file: Callable[[str], pd.DataFrame],
    filter_signals_dataframe_by_date: Callable[[pd.DataFrame, str | None, str], tuple[pd.DataFrame, str]],
    build_vcp_signals_from_dataframe: Callable[[pd.DataFrame], list[dict[str, Any]]],
    logger: logging.Logger,
    current_time: datetime,
    data_dir: str,
) -> tuple[list[dict[str, Any]], str, str | None]:
    source = "no_data"
    today = current_time.strftime("%Y-%m-%d")
    cache_signature = build_vcp_signals_cache_signature(
        data_dir=data_dir,
        req_date=req_date,
        today=today,
    )
    cached_signals = get_cached_vcp_signals(
        signature=cache_signature,
        data_dir=data_dir,
        logger=logger,
    )
    if cached_signals is not None:
        # 캐시에 시그널이 있으면 CSV 를 다시 읽지 않는다. 대체 표시 경고는 시그널 날짜만으로
        # 만들 수 있다.
        if cached_signals:
            return (
                cached_signals,
                "signals_log.csv",
                _resolve_fallback_warning_message(req_date=req_date, signals=cached_signals, today=today),
            )
        # 날짜를 지정한 조회는 그 날짜만으로 문구를 만들 수 있어 원본을 읽지 않는다.
        source_df = (
            pd.DataFrame()
            if req_date
            else _load_csv_readonly(load_csv_file, "signals_log.csv", usecols=["signal_date"])
        )
        return (
            cached_signals,
            source,
            _resolve_stale_warning_message(
                req_date=req_date,
                source_df=source_df,
                today=today,
            ),
        )

    signals_df = _load_csv_readonly(
        load_csv_file,
        "signals_log.csv",
        usecols=[
            "ticker",
            "name",
            "signal_date",
            "market",
            "status",
            "score",
            "contraction_ratio",
            "entry_price",
            "target_price",
            "stop_price",
            "foreign_5d",
            "inst_5d",
            "vcp_score",
            "is_vcp",
            "current_price",
            "return_pct",
            "ai_action",
            "ai_reason",
            "ai_confidence",
        ],
    )
    source_df = signals_df
    signals_df, _ = filter_signals_dataframe_by_date(signals_df, req_date, today)
    if req_date:
        logger.debug(f"Signals requested for explicit date: {req_date}")
    elif not signals_df.empty:
        logger.debug(f"Filtered latest signal rows: {len(signals_df)}")

    signals = build_vcp_signals_from_dataframe(signals_df)
    # 날짜 행이 남아 있어도 시그널 판정에서 전부 떨어질 수 있다. 화면이 빈 표를 보이는
    # 기준은 변환 결과이므로 그 결과를 보고 안내 문구를 만든다.
    if signals:
        source = "signals_log.csv"
        stale_warning = _resolve_fallback_warning_message(req_date=req_date, signals=signals, today=today)
    else:
        stale_warning = _resolve_stale_warning_message(
            req_date=req_date,
            source_df=source_df,
            today=today,
        )
    save_cached_vcp_signals(
        signature=cache_signature,
        payload=signals,
        data_dir=data_dir,
        logger=logger,
    )
    return signals, source, stale_warning


def _resolve_fallback_warning_message(
    *,
    req_date: str | None,
    signals: list[dict[str, Any]],
    today: str,
) -> str | None:
    """날짜 없는 조회가 오늘보다 앞선 저장분으로 대체됐으면 그 사실을 알린다([VCP-026]).

    필터가 한 날짜의 행만 넘기므로 시그널 날짜는 하나다. 날짜를 지정한 조회나 오늘 자
    시그널에는 붙이지 않는다.
    """
    if req_date:
        return None
    signal_date = _resolve_single_signal_date(signals)
    if signal_date is None or signal_date >= today:
        return None
    return f"오늘({today}) 기준 VCP 시그널이 없어 최신 저장분({signal_date})을 표시합니다."


def _resolve_stale_warning_message(
    *,
    req_date: str | None,
    source_df: pd.DataFrame,
    today: str,
) -> str | None:
    """시그널이 하나도 없을 때 그 이유를 알리는 문구를 만든다.

    호출부가 결과가 빈 것을 확인한 뒤에 부른다. 날짜를 지정한 조회에는 그 날짜를
    그대로 알린다. 종전에는 이 경우 None 을 돌려주어, 히스토리 탭이 빈 표만 보이고
    왜 비었는지 알릴 수단이 없었다.
    """
    if req_date:
        parsed_req_date = pd.to_datetime(str(req_date), errors="coerce")
        if pd.isna(parsed_req_date):
            # 날짜로 읽히지 않는 입력은 문구에 그대로 싣지 않는다.
            return "요청한 날짜에 저장된 VCP 시그널이 없습니다."
        return f"{parsed_req_date.strftime('%Y-%m-%d')}에 저장된 VCP 시그널이 없습니다."

    if not isinstance(source_df, pd.DataFrame) or source_df.empty or "signal_date" not in source_df.columns:
        return None

    latest_series = pd.to_datetime(source_df["signal_date"], errors="coerce")
    latest_timestamp = latest_series.max()
    today_timestamp = pd.to_datetime(str(today), errors="coerce")
    if pd.isna(latest_timestamp) or pd.isna(today_timestamp):
        return None

    today_date_str = today_timestamp.strftime("%Y-%m-%d")
    if latest_timestamp.date() == today_timestamp.date():
        # 오늘 자 행이 있어도 status·score·is_vcp 판정에서 전부 떨어질 수 있다. 최신 저장
        # 날짜가 오늘 그 자체이므로 「최신 저장 데이터는 …」 을 덧붙이면 앞절과 겹친다.
        # 미래 날짜는 이 갈래에 넣지 않는다. 같은 판정을 쓰는 날짜 목록이 그 날짜를
        # 드롭다운에 보이므로, 배너도 그 날짜를 그대로 알려야 서로 어긋나지 않는다.
        return f"오늘({today_date_str}) 기준 VCP 시그널이 없습니다."

    latest_date_str = latest_timestamp.strftime("%Y-%m-%d")
    return (
        f"오늘({today_date_str}) 기준 VCP 시그널이 없습니다. "
        f"최신 저장 데이터는 {latest_date_str}입니다."
    )


def _merge_ai_into_vcp_signals(
    signals: list[dict[str, Any]],
    load_json_file: Callable[..., dict[str, Any]],
    build_ai_data_map: Callable[[dict[str, Any]], dict[str, Any]],
    merge_legacy_ai_fields_into_map: Callable[[dict[str, Any], dict[str, Any]], None],
    merge_ai_data_into_vcp_signals: Callable[[list[dict[str, Any]], dict[str, Any]], int],
    logger: logging.Logger,
    current_time: datetime,
) -> None:
    if not signals:
        return

    signal_date = _resolve_single_signal_date(signals)
    if signal_date is None:
        logger.warning("Skipped VCP AI merge because signal dates are missing, mixed, or invalid")
        return

    date_str = signal_date.replace("-", "")
    try:
        ai_json = load_json_file(f"ai_analysis_results_{date_str}.json", deep_copy=False)
    except TypeError:
        ai_json = load_json_file(f"ai_analysis_results_{date_str}.json")
    if not _is_date_specific_payload_compatible(ai_json, signal_date):
        ai_json = {}

    # ai map 병합 단계에서 필드를 덮어쓰기 때문에 캐시 원본과 분리된 얕은 복사 맵을 사용한다.
    ai_data_map = {
        ticker: dict(item)
        for ticker, item in build_ai_data_map(ai_json).items()
        if isinstance(item, dict)
    }

    is_current_signal_date = signal_date == current_time.strftime("%Y-%m-%d")
    if is_current_signal_date:
        try:
            try:
                legacy_json = load_json_file("kr_ai_analysis.json", deep_copy=False)
            except TypeError:
                legacy_json = load_json_file("kr_ai_analysis.json")
        except Exception as legacy_error:
            logger.warning(f"Legacy merge failed: {legacy_error}")
            legacy_json = {}

        if _payload_matches_signal_date(legacy_json, signal_date):
            try:
                if not ai_data_map:
                    ai_data_map = {
                        ticker: dict(item)
                        for ticker, item in build_ai_data_map(legacy_json).items()
                        if isinstance(item, dict)
                    }
                else:
                    merge_legacy_ai_fields_into_map(ai_data_map, legacy_json)
            except Exception as legacy_error:
                logger.warning(f"Legacy merge failed: {legacy_error}")

    logger.debug(
        "AI JSON Loaded for %s: %s signals",
        signal_date,
        len(ai_json.get("signals", [])) if isinstance(ai_json, dict) else 0,
    )

    merged_count = merge_ai_data_into_vcp_signals(signals, ai_data_map)
    logger.debug(f"Merged AI data for {merged_count} signals")


def _resolve_single_signal_date(signals: list[dict[str, Any]]) -> str | None:
    """시그널 전체가 동일한 ISO 날짜를 가질 때만 그 날짜를 반환한다."""
    dates: set[str] = set()
    for signal in signals:
        if not isinstance(signal, dict):
            return None
        value = signal.get("signal_date")
        if not isinstance(value, str):
            return None
        try:
            parsed = datetime.strptime(value, "%Y-%m-%d")
        except ValueError:
            return None
        if parsed.strftime("%Y-%m-%d") != value:
            return None
        dates.add(value)

    return dates.pop() if len(dates) == 1 else None


def _payload_matches_signal_date(payload: Any, signal_date: str) -> bool:
    """AI payload가 요청 시그널 날짜를 명시적으로 선언했는지 확인한다."""
    return isinstance(payload, dict) and payload.get("signal_date") == signal_date


def _is_date_specific_payload_compatible(payload: Any, signal_date: str) -> bool:
    """날짜 파일의 선택적 내부 날짜가 요청 날짜와 충돌하지 않는지 확인한다."""
    if not isinstance(payload, dict):
        return False

    payload_date = payload.get("signal_date")
    if payload_date is None:
        # 날짜별 filename은 이미 요청 날짜에서 만들었다. 옛 payload가 내부 날짜를
        # 저장하지 않았더라도 filename 근거까지 버리면 정상 과거 판정을 잃는다.
        return True
    if not isinstance(payload_date, str):
        return False
    try:
        parsed = datetime.strptime(payload_date, "%Y-%m-%d")
    except ValueError:
        return False
    return parsed.strftime("%Y-%m-%d") == signal_date


__all__ = [
    "build_vcp_signals_payload",
]
