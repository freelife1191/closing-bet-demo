#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
KR Market VCP 시그널 헬퍼
"""

import math
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from app.routes.kr_market_signal_common import (
    _format_signal_date,
    _is_meaningful_ai_reason,
    _none_if_nan,
    _normalize_text,
    _safe_float,
    _safe_optional_float,
    _VALID_AI_ACTIONS,
)
from engine.config import config as signal_config
from engine.pandas_utils_safe import safe_bool, safe_confidence, safe_optional_float
from engine.screening_runtime import resolve_vcp_signals_to_show
from engine.signal_tracker_ai_helpers import AI_PROMPT_NUMERIC_FIELDS, resolve_ai_prompt_price
from engine.vcp_ai_orchestration_helpers import VCP_AI_RECOMMENDATION_FIELDS

# AI 추천을 담는 세 필드. legacy 보강과 시그널 병합이 같은 목록을 봐야 한다. 두 번째
# 판정은 [VCP-046] 이후 gpt_recommendation 에만 쓰지만, data/ 의 2026-02-12~02-20
# 캐시는 perplexity_recommendation 에만 담고 있다. 그러므로 보강 목록이 부분집합이면
# 그 날짜의 두 번째 판정이 응답에 닿지 못한다.
def _row_get(row: Any, key: str, default: Any = None) -> Any:
    if isinstance(row, dict):
        return row.get(key, default)
    return getattr(row, key, default)


def _is_valid_ai_verdict(action: Any, reason: Any) -> bool:
    """AI 판정 한 건이 실제 분석 결과인지 가린다.

    action 이 BUY/SELL/HOLD 가 아니거나 사유가 비어 있으면 실패다. 실패해도 두
    필드는 "N/A" 와 "분석 실패" 로 채워지므로 값의 존재만 보면 정상으로 통과한다.
    CSV 행과 캐시의 추천 dict 는 필드 이름이 다를 뿐 같은 문턱을 넘어야 하므로,
    기준을 한 곳에 두어 한쪽만 고쳐지는 일을 막는다.
    """
    if _normalize_text(action).upper() not in _VALID_AI_ACTIONS:
        return False
    return _is_meaningful_ai_reason(reason)


def _is_vcp_ai_analysis_failed(row: Any) -> bool:
    """CSV 행의 AI 분석 실패 여부 판별.

    dict 와 itertuples 가 만드는 namedtuple 을 모두 받는다. 응답을 조립하는
    경로가 namedtuple 을 넘기기 때문이다.
    """
    return not _is_valid_ai_verdict(_row_get(row, "ai_action"), _row_get(row, "ai_reason"))


def _is_valid_ai_recommendation(recommendation: Any) -> bool:
    """캐시에서 온 추천 dict 가 실제 분석 결과인지 판별한다."""
    if not isinstance(recommendation, dict):
        return False
    return _is_valid_ai_verdict(recommendation.get("action"), recommendation.get("reason"))


def _build_vcp_stock_payload(row: dict) -> dict:
    """VCP 재분석 요청용 단일 종목 payload 생성."""
    payload: dict = {
        "ticker": str(row.get("ticker", "")).zfill(6),
        "name": row.get("name", ""),
    }

    signal_date = row.get("signal_date")
    if signal_date is not None and pd.notna(signal_date):
        payload["signal_date"] = str(signal_date)

    current_price = resolve_ai_prompt_price(
        signal_date, row.get("current_price"), row.get("entry_price"),
    )
    if current_price is not None:
        payload["current_price"] = current_price

    for field in AI_PROMPT_NUMERIC_FIELDS:
        value = safe_optional_float(row.get(field))
        if value is not None:
            payload[field] = value
    return payload


def _build_vcp_stock_payloads(rows: List[dict]) -> List[dict]:
    """VCP 재분석 요청용 종목 payload 목록 생성."""
    if not isinstance(rows, list):
        return []
    return [_build_vcp_stock_payload(row) for row in rows if isinstance(row, dict)]


def _extract_vcp_ai_recommendation(
    ai_results: Any,
    ticker: str,
) -> Tuple[bool, str, Optional[int], str]:
    """
    ai_results에서 ticker 대상 추천 하나를 고른다. Gemini → GPT → Perplexity 순서로
    유효한 첫 추천이다. 수집 병합(scripts/init_data.py)과 실패 재분석이 이 규칙 하나를
    같이 쓴다([VCP-040]). Perplexity 는 [VCP-046] 이전 캐시에서만 읽힌다.
    반환값: (is_valid, action, confidence, reason)

    추천을 찾지 못하면 확신도는 0 이 아니라 None 이다. 이 값은 signals_log 의
    ai_confidence 열로 그대로 들어가는데, 그 열은 float64 라서 None 이 결측으로
    저장된다. 0 을 넣으면 AI 가 0 을 낸 종목과 구분되지 않는다.
    """
    if not isinstance(ai_results, dict):
        return False, "N/A", None, "분석 실패"

    ai_res = ai_results.get(ticker, {})
    if not isinstance(ai_res, dict):
        return False, "N/A", None, "분석 실패"

    recommendation = next(
        (
            ai_res.get(field)
            for field in VCP_AI_RECOMMENDATION_FIELDS
            if _is_valid_ai_recommendation(ai_res.get(field))
        ),
        None,
    )
    if recommendation is None:
        return False, "N/A", None, "분석 실패"

    return (
        True,
        _normalize_text(recommendation.get("action")).upper(),
        safe_confidence(recommendation.get("confidence")),
        _normalize_text(recommendation.get("reason")),
    )


def _apply_vcp_reanalysis_updates(
    signals_df: Any,
    failed_rows: List[Tuple[int, dict]],
    ai_results: Any,
    *,
    keep_valid_verdicts: bool = False,
) -> Tuple[int, int, Dict[str, dict]]:
    """
    재분석 결과를 signals_df에 반영한다.
    반환값: (updated_count, still_failed_count, updated_recommendations)

    keep_valid_verdicts 는 자동 모드용이다. 수집이 GPT 판정을 쓴 행은 캐시 gemini 칸이
    비어 Gemini 만 다시 불리는데, 그 재시도가 실패해도 유효한 기존 판정을 덮지 않는다.
    강제 모드는 처리했지만 실패한 행을 실패로 기록한다([VCP-039]).
    """
    updated_count = 0
    still_failed_count = 0
    updated_recommendations: Dict[str, dict] = {}

    for idx, row in failed_rows:
        ticker = str(row.get("ticker", "")).zfill(6)
        is_valid, action, confidence_val, reason = _extract_vcp_ai_recommendation(
            ai_results,
            ticker,
        )
        if keep_valid_verdicts and not is_valid and not _is_vcp_ai_analysis_failed(row):
            # 이미 유효한 판정을 실패한 재시도로 덮지 않는다([VCP-040])
            still_failed_count += 1
            continue

        signals_df.at[idx, "ai_action"] = action
        signals_df.at[idx, "ai_confidence"] = confidence_val
        signals_df.at[idx, "ai_reason"] = reason

        if is_valid:
            ai_res = ai_results.get(ticker) if isinstance(ai_results, dict) else None
            # update_vcp_ai_cache_files 가 이 값을 gemini_recommendation 칸에 덮어쓴다.
            # 다른 프로바이더 결과는 ai_results 로 제 칸에 들어간다([VCP-040]).
            if isinstance(ai_res, dict) and _is_valid_ai_recommendation(
                ai_res.get("gemini_recommendation")
            ):
                updated_recommendations[ticker] = {
                    "action": action,
                    "confidence": confidence_val,
                    "reason": reason,
                }
            updated_count += 1
        else:
            still_failed_count += 1

    return updated_count, still_failed_count, updated_recommendations


def _filter_signals_dataframe_by_date(
    signals_df: Any,
    req_date: Optional[str],
    default_today: str,
) -> Tuple[Any, str]:
    """
    signals_log DataFrame를 요청 날짜 기준으로 필터링한다.
    반환값: (필터된 DataFrame, 비교 기준 today 문자열)

    날짜 없는 조회는 오늘 자 행을 우선하되, 오늘 자 시그널이 없으면 오늘 이하의 최신 유효
    날짜 행으로 대체한다([VCP-026]). 유효 날짜의 기준은 날짜 목록이 쓰는 `_is_vcp_signal_row`
    와 같다. 유효 날짜가 하나도 없으면 오늘 행(빈 것이거나 판정 탈락분)을 그대로 넘겨 안내
    문구가 「오늘 기준 없음」을 말하게 둔다([VCP-019]). 미래 날짜는 대체하지 않는다.
    돌려주는 today 는 정규화한 오늘이며 대체해도 바뀌지 않는다.
    """
    today = default_today
    if not isinstance(signals_df, pd.DataFrame):
        return pd.DataFrame(), today
    if signals_df.empty or "signal_date" not in signals_df.columns:
        return signals_df, today

    filtered_df = signals_df
    normalized_dates = filtered_df["signal_date"].astype(str).map(_format_signal_date)

    if req_date:
        normalized_req_date = _format_signal_date(req_date)
        filtered_df = filtered_df[normalized_dates == normalized_req_date]
        return filtered_df, today

    normalized_today = _format_signal_date(default_today)
    if not normalized_today:
        return filtered_df, today

    qualifying_dates = {
        signal_date
        for signal_date, row in zip(normalized_dates, filtered_df.itertuples(index=False))
        if signal_date and signal_date <= normalized_today and _is_vcp_signal_row(row)
    }
    # 집합의 날짜는 모두 오늘 이하라, 오늘이 들어 있으면 max 가 곧 오늘이다.
    target_date = max(qualifying_dates, default=normalized_today)
    return filtered_df[normalized_dates == target_date], normalized_today


def _build_vcp_gemini_recommendation(row: Any) -> Optional[dict]:
    """CSV 행에서 gemini_recommendation 형태를 생성한다.

    분석에 실패한 행은 추천을 만들지 않는다. 실패해도 action 에는 "N/A" 가,
    reason 에는 "분석 실패" 가 채워지므로 값의 존재만 보면 정상으로 통과하고,
    화면은 그 행에 관망 배지를 단다.
    """
    if _is_vcp_ai_analysis_failed(row):
        return None

    return {
        # 판정은 정규화한 값으로 했으므로 내보내는 값도 같은 형태여야 한다. "buy " 를
        # 그대로 내보내면 화면이 배지 표에서 찾지 못해 미분석으로 표시한다.
        "action": _normalize_text(_row_get(row, "ai_action")).upper(),
        "confidence": safe_confidence(_row_get(row, "ai_confidence")),
        "reason": _row_get(row, "ai_reason"),
        "news_sentiment": "positive",
    }


def _resolve_vcp_exit_prices(
    entry_price: Any, target_price: Any, stop_price: Any
) -> Tuple[Optional[float], Optional[float]]:
    """목표가와 손절가를 진입가 기준으로 확정한다.

    signals_log 에는 두 열이 아예 없어서 값이 늘 비어 있다. 그 자리를 화면이
    현재가로 메우면, 신호 발생 뒤 주가가 오른 종목은 손절가가 진입가 위에 놓인다.
    매수 포지션에서 그 주문은 체결되는 순간 이익 실현이 되므로 성립하지 않는다.
    기준가는 진입가이며, 비율은 engine/position_sizer.py 가 쓰는 SignalConfig 와
    같은 출처를 본다. 진입가가 없으면 임의로 만들지 않고 비워 둔다.
    """
    entry = _safe_float(entry_price, default=0.0)
    resolved_target = _none_if_nan(target_price)
    resolved_stop = _none_if_nan(stop_price)

    # NaN 과 inf 도 여기서 함께 걸린다. 걸러 두지 않으면 round() 가 한 행 때문에
    # OverflowError 를 내고 응답 전체가 무너진다.
    if not math.isfinite(entry) or entry <= 0:
        return resolved_target, resolved_stop

    if not resolved_target:
        resolved_target = round(entry * (1 + signal_config.take_profit_pct))
    if not resolved_stop:
        resolved_stop = round(entry * (1 - signal_config.stop_loss_pct))
    return resolved_target, resolved_stop


def _is_vcp_signal_row(row: Any) -> bool:
    """signals_log 한 행이 VCP 시그널로 노출되는 행인지 가린다.

    날짜 목록과 시그널 조회는 같은 `signals_log.csv` 를 읽는다. 이 판정을 한쪽에만
    적용하면 목록에 있는 날짜를 눌러도 표가 비고, 화면은 그 이유를 알릴 방법이 없다.
    `[VCP-008]` 이 그 상태였다. 기준을 이 함수 하나에 둔다.

    합산 점수는 조건이 아니다([VCP-032]). 스크리너가 패턴 통과 종목을 점수 순으로 저장하므로
    여기서 점수를 다시 자르면 저장된 시그널이 화면에서 사라진다.
    """
    if str(_row_get(row, "status", "OPEN")) != "OPEN":
        return False
    return safe_bool(_row_get(row, "is_vcp", False))


def _build_vcp_signal_from_row(row: dict) -> Optional[dict]:
    """signals_log 단일 행을 API 응답 스키마 시그널로 변환한다."""
    if not _is_vcp_signal_row(row):
        return None

    score = _safe_float(_row_get(row, "score", 0), default=0.0)
    is_vcp = safe_bool(_row_get(row, "is_vcp", False))

    entry_price = _none_if_nan(_row_get(row, "entry_price"))
    target_price, stop_price = _resolve_vcp_exit_prices(
        entry_price,
        _row_get(row, "target_price"),
        _row_get(row, "stop_price"),
    )

    return {
        "ticker": str(_row_get(row, "ticker", "")).zfill(6),
        "name": _row_get(row, "name"),
        "signal_date": _format_signal_date(_row_get(row, "signal_date")),
        "market": _row_get(row, "market"),
        "status": _row_get(row, "status"),
        "score": score,
        "contraction_ratio": _none_if_nan(_row_get(row, "contraction_ratio")),
        "entry_price": entry_price,
        "target_price": target_price,
        "stop_price": stop_price,
        # [VCP-054] 수급 결측은 빈 칸으로 저장된다([VCP-050]). 0 으로 채우면 화면이 「순매수 0」을 그린다
        "foreign_5d": _safe_optional_float(_row_get(row, "foreign_5d")),
        "inst_5d": _safe_optional_float(_row_get(row, "inst_5d")),
        # [VCP-011] 프롬프트는 이 열의 실수 원값을 싣는다. 여기서 `_safe_int` 로 버리면
        # 16.5 가 화면에서는 16, AI 사유에서는 16.5 가 되어 같은 값이 어긋나 보인다.
        # 기본값 0 을 두던 것도 없앤다. 값이 없는 행까지 `0.0` 으로 그려서 화면의
        # `?? '-'` 갈래에 영영 닿지 못했다.
        "vcp_score": safe_optional_float(_row_get(row, "vcp_score")),
        "is_vcp": is_vcp,
        "current_price": _none_if_nan(_row_get(row, "current_price")),
        "return_pct": _none_if_nan(_row_get(row, "return_pct")),
        "gemini_recommendation": _build_vcp_gemini_recommendation(row),
    }


def _build_vcp_signals_from_dataframe(signals_df: Any) -> List[dict]:
    """signals_log DataFrame를 VCP 시그널 리스트로 변환한다."""
    if not isinstance(signals_df, pd.DataFrame) or signals_df.empty:
        return []

    signals: List[dict] = []
    for row in signals_df.itertuples(index=False):
        signal = _build_vcp_signal_from_row(row)
        if signal:
            signals.append(signal)
    return signals


def _sort_and_limit_vcp_signals(
    signals: List[dict],
    limit: int | None = None,
) -> List[dict]:
    """점수 내림차순 정렬 후 상위 N개를 반환한다."""
    if not isinstance(signals, list):
        return []

    if limit is None:
        resolved_limit = resolve_vcp_signals_to_show(default=20, minimum=0)
    else:
        try:
            resolved_limit = max(int(limit), 0)
        except (TypeError, ValueError):
            resolved_limit = resolve_vcp_signals_to_show(default=20, minimum=0)

    sorted_signals = sorted(signals, key=lambda x: x.get("score", 0), reverse=True)
    return sorted_signals[:resolved_limit]


def _build_ai_data_map(ai_payload: Any) -> Dict[str, dict]:
    """AI payload(signals 배열)를 ticker 기준 맵으로 변환한다."""
    ai_data_map: Dict[str, dict] = {}
    if not isinstance(ai_payload, dict):
        return ai_data_map

    for item in ai_payload.get("signals", []):
        if not isinstance(item, dict):
            continue
        ticker = str(item.get("ticker", "")).zfill(6)
        if ticker and ticker != "000000":
            ai_data_map[ticker] = item
    return ai_data_map


def _merge_legacy_ai_fields_into_map(ai_data_map: Dict[str, dict], legacy_payload: Any) -> None:
    """legacy AI payload의 누락 필드를 ai_data_map에 보강한다."""
    if not isinstance(ai_data_map, dict) or not isinstance(legacy_payload, dict):
        return

    for item in legacy_payload.get("signals", []):
        if not isinstance(item, dict):
            continue
        ticker = str(item.get("ticker", "")).zfill(6)
        if ticker not in ai_data_map:
            continue

        current = ai_data_map[ticker]
        for field in VCP_AI_RECOMMENDATION_FIELDS:
            # 비어 있는 자리만 채운다. 값이 이미 있으면 그것이 실패 기록이어도 legacy 로
            # 바꾸지 않는다. 이 맵은 다음 단계에서 CSV 가 만든 시그널 판정을 덮어쓰므로,
            # 실패 기록을 legacy 의 정상 판정으로 대체하면 오늘 CSV 의 판정이 지난 달
            # 판정에 밀려난다. 화면의 getAIBadge 는 병합이 끝난 값을 보고 legacy 를
            # 고르므로, 그 자리에서 같은 일을 이미 안전하게 하고 있다.
            if not current.get(field) and item.get(field):
                current[field] = item[field]


def _drop_csv_verdict_copied_from_another_provider(signal: dict, ai_item: dict) -> None:
    """캐시 gemini 칸이 비고 다른 AI 추천이 유효하면 CSV 에서 만든 gemini 판정을 뺀다.

    시그널의 gemini_recommendation 은 CSV 행에서 만든다. [VCP-040] 부터 CSV 판정은
    Gemini 가 비었을 때 GPT 등에서 오므로, 그대로 두면 화면의 Gemini 열에 GPT 판정이
    뜬다. 캐시 gemini 칸이 유효하면 뒤의 병합이 덮으므로 건드리지 않는다. 판정·사유
    대조로 출처를 좁히지 않는다. 강제 Second 재분석은 CSV 를 쓰지 않아 CSV 의 옛 GPT
    판정과 캐시의 새 GPT 판정이 달라지기 때문이다. 캐시 gemini 칸이 실패인데 CSV 에
    진짜 Gemini 판정이 남은 드문 경우([VCP-018])에는 Gemini 열이 빈다. 다른 AI 판정을
    Gemini 라벨로 보이는 것보다 비어 있는 편이 낫다.
    """
    if _is_valid_ai_recommendation(ai_item.get("gemini_recommendation")):
        return
    if any(_is_valid_ai_recommendation(ai_item.get(field)) for field in VCP_AI_RECOMMENDATION_FIELDS[1:]):
        signal["gemini_recommendation"] = None


def _merge_ai_data_into_vcp_signals(signals: List[dict], ai_data_map: Dict[str, dict]) -> int:
    """VCP 시그널 리스트에 AI 추천/뉴스 필드를 합친다."""
    if not isinstance(signals, list) or not isinstance(ai_data_map, dict):
        return 0

    merged_count = 0
    for signal in signals:
        if not isinstance(signal, dict):
            continue
        ticker = signal.get("ticker")
        if ticker not in ai_data_map:
            continue
        ai_item = ai_data_map[ticker]
        _drop_csv_verdict_copied_from_another_provider(signal, ai_item)
        # 캐시에 없거나 실패 기록인 추천으로 기존 값을 덮어쓰지 않는다.
        for field in VCP_AI_RECOMMENDATION_FIELDS:
            recommendation = ai_item.get(field)
            if _is_valid_ai_recommendation(recommendation):
                signal[field] = recommendation
        if "news" in ai_item and not signal.get("news"):
            signal["news"] = ai_item["news"]
        merged_count += 1
    return merged_count
