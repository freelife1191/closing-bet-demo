#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
KR Market 헬퍼 계약(Contract) 테스트

리팩토링 전/후 동작이 동일해야 하는 판별/재산정 규칙을 고정한다.
"""

import json
import logging
import os
import sys
import types
from datetime import datetime

import pandas as pd
import pytest


sys.path.insert(
    0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
)

from app.routes import kr_market_jongga_normalize_helpers as jongga_normalize
from services import kr_market_backtest_common
from app.routes.kr_market import (
    _apply_gemini_reanalysis_results,
    _apply_vcp_reanalysis_updates,
    _apply_latest_prices_to_jongga_signals,
    _build_jongga_news_analysis_items,
    _build_vcp_stock_payloads,
    _extract_vcp_ai_recommendation,
    _is_jongga_ai_analysis_completed,
    _is_meaningful_ai_reason,
    _is_vcp_ai_analysis_failed,
    _normalize_jongga_signals_for_frontend,
    _normalize_text,
    _recalculate_jongga_grade,
    _recalculate_jongga_grades,
    _select_signals_for_gemini_reanalysis,
    _sort_jongga_signals,
)
from app.routes.kr_market_helpers import (
    _aggregate_cumulative_kpis,
    _build_ai_signals_from_jongga_results,
    _build_cumulative_trade_record,
    _build_vcp_signal_from_row,
    _build_vcp_signals_from_dataframe,
    _extract_jongga_ai_evaluation,
    _filter_signals_dataframe_by_date,
    _paginate_items,
    _prepare_cumulative_price_dataframe,
    _should_use_jongga_ai_payload,
)
from services import kr_market_route_service as route_service


TEST_LOGGER = logging.getLogger("tests.kr_market_route_service")


def test_normalize_text_handles_none_and_strip():
    assert _normalize_text(None) == ""
    assert _normalize_text("  abc  ") == "abc"
    assert _normalize_text(123) == "123"


def test_is_meaningful_ai_reason_rejects_placeholders_case_insensitive():
    assert _is_meaningful_ai_reason("분석 실패") is False
    assert _is_meaningful_ai_reason("No Analysis Available.") is False
    assert _is_meaningful_ai_reason("  ") is False
    assert _is_meaningful_ai_reason(None) is False


def test_is_meaningful_ai_reason_accepts_real_reason():
    assert _is_meaningful_ai_reason("기관/외국인 수급 동시 개선") is True


def test_jongga_completed_when_only_llm_reason_exists_without_ai_eval():
    signal = {"score": {"llm_reason": "실적 모멘텀과 수급이 개선됨"}}
    assert _is_jongga_ai_analysis_completed(signal) is True


def test_jongga_not_completed_when_action_invalid_even_if_reason_exists():
    signal = {
        "ai_evaluation": {"action": "STRONG_BUY", "reason": "수급 개선"},
        "score": {},
    }
    assert _is_jongga_ai_analysis_completed(signal) is False


def test_jongga_completed_when_ai_reason_is_placeholder_but_llm_reason_is_valid():
    signal = {
        "ai_evaluation": {"action": "BUY", "reason": "분석 실패"},
        "score": {"llm_reason": "거래대금과 수급이 동반 증가"},
    }
    assert _is_jongga_ai_analysis_completed(signal) is True


def test_jongga_not_completed_for_non_dict_input():
    assert _is_jongga_ai_analysis_completed(None) is False


def test_vcp_failed_for_non_dict_input():
    assert _is_vcp_ai_analysis_failed(None) is True


def test_vcp_failed_when_reason_is_placeholder():
    row = {"ai_action": "BUY", "ai_reason": "-"}
    assert _is_vcp_ai_analysis_failed(row) is True


def test_vcp_failed_when_action_invalid():
    row = {"ai_action": "N/A", "ai_reason": "의미 있는 분석"}
    assert _is_vcp_ai_analysis_failed(row) is True


def test_vcp_not_failed_when_action_and_reason_are_valid():
    row = {"ai_action": "HOLD", "ai_reason": "변동성 수축이 지속되어 관망"}
    assert _is_vcp_ai_analysis_failed(row) is False


def test_recalculate_jongga_grade_promotes_to_s_on_threshold():
    signal = {
        "grade": "A",
        "trading_value": 1_000_000_000_000,
        "change_pct": 3.0,
        "score": {"total": 10},
        "score_details": {"foreign_net_buy": 1, "inst_net_buy": 1},
    }
    grade, changed = _recalculate_jongga_grade(signal)
    assert grade == "S"
    assert changed is True
    assert signal["grade"] == "S"


def test_recalculate_jongga_grade_allows_zero_change_pct():
    signal = {
        "grade": "D",
        "trading_value": 1_000_000_000_000,
        "change_pct": 0.0,
        "score": {"total": 10},
        "score_details": {"foreign_net_buy": 1, "inst_net_buy": 1},
    }
    grade, changed = _recalculate_jongga_grade(signal)
    assert grade == "S"
    assert changed is True
    assert signal["grade"] == "S"


def test_recalculate_jongga_grade_returns_d_when_parse_fails():
    signal = {
        "grade": "D",
        "trading_value": "not-a-number",
        "change_pct": 3.0,
        "score": {"total": 10},
        "score_details": {"foreign_net_buy": 1, "inst_net_buy": 1},
    }
    grade, changed = _recalculate_jongga_grade(signal)
    assert grade == "D"
    assert changed is False


def test_recalculate_jongga_grade_uses_signal_level_supply_fallback_keys():
    signal = {
        "grade": "A",
        "trading_value": 1_000_000_000_000,
        "change_pct": 0.5,
        "score": {"total": 10},
        "foreign_5d": 1_000_000,
        "inst_5d": 2_000_000,
        "score_details": {},
    }
    grade, changed = _recalculate_jongga_grade(signal)
    assert grade == "S"
    assert changed is True
    assert signal["grade"] == "S"


def test_recalculate_jongga_grade_parses_percent_and_currency_strings():
    signal = {
        "grade": "A",
        "trading_value": "1,000,000,000,000원",
        "change_pct": "0.5%",
        "score": {"total": "10"},
        "score_details": {"foreign_net_buy": "1", "inst_net_buy": "1"},
    }

    grade, changed = _recalculate_jongga_grade(signal)

    assert grade == "S"
    assert changed is True
    assert signal["grade"] == "S"


def test_recalculate_jongga_grades_updates_by_grade_and_unknown_grade_count():
    data = {
        "signals": [
            {
                "grade": "D",
                "trading_value": 1_000_000_000_000,
                "change_pct": 3.0,
                "score": {"total": 10},
                "score_details": {"foreign_net_buy": 1, "inst_net_buy": 1},
            },
            {
                "grade": "Z",
                "trading_value": 1,
                "change_pct": 0,
                "score": {"total": 0},
                "score_details": {"foreign_net_buy": 0, "inst_net_buy": 0},
            },
        ],
        "by_grade": {"S": 0, "A": 0, "B": 0, "C": 0, "D": 2},
    }

    changed = _recalculate_jongga_grades(data)

    assert changed is True
    assert data["by_grade"]["S"] == 1
    assert data["by_grade"]["D"] == 1


def test_recalculate_jongga_grades_returns_false_for_invalid_payload():
    assert _recalculate_jongga_grades({}) is False
    assert _recalculate_jongga_grades({"signals": "invalid"}) is False


def test_sort_jongga_signals_orders_by_grade_then_score():
    signals = [
        {"grade": "A", "score": {"total": 6}, "stock_code": "000001"},
        {"grade": "S", "score": {"total": 5}, "stock_code": "000002"},
        {"grade": "A", "score": {"total": 9}, "stock_code": "000003"},
        {"grade": "D", "score": {"total": 20}, "stock_code": "000004"},
    ]

    _sort_jongga_signals(signals)

    assert [s["stock_code"] for s in signals] == ["000002", "000003", "000001", "000004"]


def test_apply_latest_prices_to_jongga_signals_updates_current_and_return():
    signals = [
        {"ticker": "000001", "entry_price": 10_000},
        {"code": "000002", "close": 20_000},
        {"stock_code": "000003", "entry_price": 0},
    ]
    latest_price_map = {"000001": 10_500, "000002": 19_000}

    updated = _apply_latest_prices_to_jongga_signals(signals, latest_price_map)

    assert updated == 2
    assert signals[0]["current_price"] == 10_500
    assert signals[0]["return_pct"] == 5.0
    assert signals[1]["current_price"] == 19_000
    assert signals[1]["return_pct"] == -5.0
    assert "current_price" not in signals[2]


def test_apply_latest_prices_to_jongga_signals_normalizes_prefixed_ticker():
    signals = [{"ticker": "A005930", "entry_price": 70_000}]
    latest_price_map = {"005930": 71_000}

    updated = _apply_latest_prices_to_jongga_signals(signals, latest_price_map)

    assert updated == 1
    assert signals[0]["current_price"] == 71_000
    assert signals[0]["return_pct"] == round(((71_000 - 70_000) / 70_000) * 100, 2)


def test_normalize_jongga_signals_for_frontend_fills_required_fields():
    signals = [
        {
            "ticker": "1",
            "name": "테스트",
            "score": 7,
            "entry_price": 10_000,
            "current_price": 10_300,
            "ai_action": "BUY",
            "ai_confidence": 70,
            "ai_reason": "근거 있음",
        }
    ]

    _normalize_jongga_signals_for_frontend(signals)
    normalized = signals[0]

    assert normalized["stock_code"] == "000001"
    assert normalized["stock_name"] == "테스트"
    assert normalized["score"]["total"] == 7
    assert normalized["change_pct"] == 3.0
    assert normalized["target_price"] == 10_500
    assert normalized["stop_price"] == 9_700
    assert normalized["ai_evaluation"]["action"] == "BUY"


def test_normalize_jongga_signals_for_frontend_handles_string_supply_values():
    signals = [
        {
            "ticker": "2",
            "name": "문자열수급",
            "score": 5,
            "entry_price": 10_000,
            "current_price": 10_000,
            "foreign_5d": "1200",
            "inst_5d": "-300",
        }
    ]

    _normalize_jongga_signals_for_frontend(signals)

    checklist = signals[0]["checklist"]
    assert checklist["supply_positive"] is True


def test_normalize_jongga_checklist_uses_supply_positive_key():
    """[JONGGA-003] 회귀 검사. 체크리스트의 수급 키는 화면과 engine.models.ChecklistDetail
    이 함께 쓰는 supply_positive 여야 하고, 외국인과 기관 가운데 한쪽만 순매수여도 켜진다."""
    signals = [
        {"ticker": "1", "name": "외국인만", "foreign_5d": 500, "inst_5d": -100},
        {"ticker": "2", "name": "기관만", "foreign_5d": -100, "inst_5d": 500},
        {"ticker": "3", "name": "둘다순매도", "foreign_5d": -100, "inst_5d": -200},
    ]

    _normalize_jongga_signals_for_frontend(signals)

    assert [s["checklist"]["supply_positive"] for s in signals] == [True, True, False]


def test_normalize_jongga_target_and_stop_follow_backtest_constants(monkeypatch):
    """[JONGGA-007] 회귀 검사. 화면에 채워 넣는 목표가와 손절가는 백테스트가 승패를
    재는 폭과 같은 상수에서 나와야 한다. 폭을 바꿨는데 표시값이 따라오지 않으면
    화면이 말하는 목표가와 백테스트가 재는 목표가가 갈라진다."""
    monkeypatch.setattr(kr_market_backtest_common, "JONGGA_TARGET_PCT", 0.20)
    monkeypatch.setattr(kr_market_backtest_common, "JONGGA_STOP_PCT", 0.10)

    signals = [{"ticker": "1", "name": "폭변경", "entry_price": 10_000}]
    _normalize_jongga_signals_for_frontend(signals)

    assert signals[0]["target_price"] == 12_000
    assert signals[0]["stop_price"] == 9_000


def test_normalize_jongga_signals_for_frontend_backfills_ticker_and_name_from_stock_fields():
    signals = [
        {
            "stock_code": "5930",
            "stock_name": "삼성전자",
            "score": {"total": 9},
            "entry_price": "100,000",
            "current_price": "101,500",
        }
    ]

    _normalize_jongga_signals_for_frontend(signals)
    normalized = signals[0]

    assert normalized["stock_code"] == "005930"
    assert normalized["ticker"] == "005930"
    assert normalized["stock_name"] == "삼성전자"
    assert normalized["name"] == "삼성전자"
    assert normalized["change_pct"] == 1.5


def test_build_vcp_stock_payloads_maps_numeric_fields_safely():
    rows = [
        {
            "ticker": "1",
            "name": "Alpha",
            "current_price": "10000",
            "score": "7.5",
            "vcp_score": None,
            "contraction_ratio": "x",
        }
    ]

    payloads = _build_vcp_stock_payloads(rows)

    assert len(payloads) == 1
    assert payloads[0]["ticker"] == "000001"
    assert payloads[0]["current_price"] == 10000.0
    assert payloads[0]["score"] == 7.5
    # [VCP-011] 읽을 수 없는 값은 0 으로 채우지 않고 키째로 뺀다. 예전에는 여기서 0.0 을
    # 단언했는데, 그 0 이 build_vcp_prompt 를 거쳐 「VCP 패턴 보조 점수: 0.0점」과
    # 「수축 비율: 0.0」이라는 사실 진술이 되었다. 0 은 완벽한 수축을 뜻하므로 값이 없는
    # 것과 정반대의 뜻을 AI 에게 전달한다.
    assert "vcp_score" not in payloads[0]
    assert "contraction_ratio" not in payloads[0]


def test_build_vcp_stock_payloads_omits_columns_absent_from_signals_log():
    """[VCP-011] signals_log.csv 에 없는 열을 지어내지 않는다.

    그 파일에는 foreign_1d·inst_1d 열이 없다. 예전에는 기본값 0 이 실려 프롬프트가
    「외국인 1일(오늘) 순매수: 0.0주」를 사실처럼 적었고, 프롬프트는 바로 다음 줄에서
    오늘의 수급 변화를 중요하게 보라고 지시한다. data/kr_ai_analysis_20260505.json 의
    Gemini·GPT 두 사유가 실제로 그 0 을 근거 삼아 「단기 수급 공백」이라며 관망을 권했다.
    """
    row = {
        "ticker": "034730",
        "name": "SK",
        "entry_price": 475500,
        "score": 100,
        "vcp_score": 17.0,
        "contraction_ratio": 0.406,
        "foreign_5d": 113011707500,
        "inst_5d": 32458164500,
    }

    payload = _build_vcp_stock_payloads([row])[0]

    assert "foreign_1d" not in payload
    assert "inst_1d" not in payload
    assert payload["current_price"] == 475500.0
    assert payload["contraction_ratio"] == 0.406
    assert payload["vcp_score"] == 17.0


def test_vcp_prompt_numbers_match_the_values_the_screen_shows():
    """[VCP-011] 프롬프트에 넘긴 숫자가 화면이 그리는 숫자와 같은지 고정한다.

    화면 payload(_build_vcp_signal_from_row)와 프롬프트 payload(_build_vcp_stock_payload)는
    같은 CSV 행에서 나오지만 생성기가 서로 다르다. 어긋나면 AI 사유가 표·차트와 다른
    수축비율과 점수를 말하게 되고, 프롬프트에 넘긴 값은 어디에도 남지 않으므로 나중에
    출처를 되짚을 수 없다. 그래서 두 payload 를 실제 프롬프트 문자열까지 끌고 가 대조한다.
    """
    from engine.vcp_ai_analyzer_helpers import build_vcp_prompt

    row = {
        "ticker": "034730",
        "name": "SK",
        "signal_date": "2026-05-05",
        "market": "KOSPI",
        "status": "OPEN",
        "score": 100,
        "vcp_score": 17.0,
        "contraction_ratio": 0.406,
        "entry_price": 475500,
        "current_price": 475500,
        "foreign_5d": 113011707500,
        "inst_5d": 32458164500,
        "is_vcp": True,
    }

    screen = _build_vcp_signal_from_row(row)
    prompt = build_vcp_prompt("SK", _build_vcp_stock_payloads([row])[0])

    assert f"- 수축 비율: {screen['contraction_ratio']}" in prompt
    assert f"- 종합 시그널 점수: {screen['score']}점" in prompt
    assert f"- VCP 패턴 보조 점수: {screen['vcp_score']}점" in prompt
    assert "- 분석 기준일: 2026-05-05" in prompt
    # 자료에 없는 1일 수급은 0 이 아니라 N/A 로 나간다.
    assert "- 외국인 1일(기준일) 순매수: N/A주" in prompt
    assert "- 기관 1일(기준일) 순매수: N/A주" in prompt


def test_vcp_signal_keeps_the_fractional_part_of_vcp_score():
    """[VCP-011] 화면이 내보내는 `vcp_score` 를 프롬프트와 같은 값으로 고정한다.

    `_safe_int` 로 버리면 16.5 가 화면에서는 16, AI 사유에서는 16.5 가 되어 같은 값이
    어긋나 보인다. 값이 없는 행은 `0` 이 아니라 비어야 화면이 `-` 를 그린다.
    """
    base = {
        "ticker": "034730",
        "name": "SK",
        "signal_date": "2026-05-05",
        "status": "OPEN",
        "score": 100,
        "entry_price": 475500,
        "is_vcp": True,
    }

    assert _build_vcp_signal_from_row({**base, "vcp_score": 16.5})["vcp_score"] == 16.5
    assert _build_vcp_signal_from_row(base)["vcp_score"] is None


def test_extract_vcp_ai_recommendation_valid_and_invalid_cases():
    ai_results = {
        "000001": {
            "gemini_recommendation": {
                "action": "BUY",
                "confidence": "77",
                "reason": "의미 있는 분석",
            }
        },
        "000002": {
            "gemini_recommendation": {
                "action": "N/A",
                "confidence": 0,
                "reason": "분석 실패",
            }
        },
    }

    valid = _extract_vcp_ai_recommendation(ai_results, "000001")
    invalid = _extract_vcp_ai_recommendation(ai_results, "000002")

    assert valid == (True, "BUY", 77, "의미 있는 분석")
    # [JONGGA-008] 추천을 찾지 못한 자리의 확신도는 0 이 아니라 값 없음이다. 0 을 돌려주면
    # signals_log 에 0 이 저장되고, 화면은 AI 가 실제로 0 을 낸 종목과 구분하지 못한다.
    assert invalid == (False, "N/A", None, "분석 실패")


def test_apply_vcp_reanalysis_updates_writes_success_and_failure_rows():
    import pandas as pd

    signals_df = pd.DataFrame(
        [
            {"ticker": "000001", "ai_action": "", "ai_confidence": 0, "ai_reason": ""},
            {"ticker": "000002", "ai_action": "", "ai_confidence": 0, "ai_reason": ""},
        ]
    )
    failed_rows = [
        (0, {"ticker": "000001"}),
        (1, {"ticker": "000002"}),
    ]
    ai_results = {
        "000001": {
            "gemini_recommendation": {
                "action": "HOLD",
                "confidence": 66,
                "reason": "추가 확인 필요",
            }
        },
        "000002": {
            "gemini_recommendation": {
                "action": "N/A",
                "confidence": 0,
                "reason": "분석 실패",
            }
        },
    }

    updated_count, still_failed_count, recommendations = _apply_vcp_reanalysis_updates(
        signals_df,
        failed_rows,
        ai_results,
    )

    assert updated_count == 1
    assert still_failed_count == 1
    assert recommendations["000001"]["action"] == "HOLD"
    assert signals_df.at[0, "ai_action"] == "HOLD"
    assert signals_df.at[1, "ai_action"] == "N/A"


def test_reanalysis_updates_find_results_by_padded_ticker():
    """넘어온 행의 종목 코드가 정수여도 재분석 결과를 찾아낸다.

    failed_rows 는 호출부가 만들어 넘기는 자유로운 형태의 리스트이고, 이 함수는
    그 안의 코드로 ai_results 를 조회한다. ai_results 쪽 키는 여섯 자리이므로
    조회 전에 자릿수를 맞추지 않으면 모든 행이 실패로 집계된다.

    오늘의 유일한 호출부인 services/kr_market_vcp_reanalysis_service.py:654 는
    prepare_vcp_signals_scope 가 zfill(6) 을 건 행만 넘기므로 이 방어가 지금
    막고 있는 것은 없다. 그래도 함수가 스스로 지키는 계약이라 검사를 둔다.
    새 호출부가 정규화를 거치지 않은 행을 넘기면 여기가 마지막 방어선이다.
    """
    import pandas as pd

    signals_df = pd.DataFrame(
        [{"ticker": 5930, "ai_action": "", "ai_confidence": 0, "ai_reason": ""}]
    )
    ai_results = {
        "005930": {
            "gemini_recommendation": {
                "action": "BUY",
                "confidence": 80,
                "reason": "수급이 개선되었습니다.",
            }
        }
    }

    updated_count, still_failed_count, recommendations = _apply_vcp_reanalysis_updates(
        signals_df, [(0, {"ticker": 5930})], ai_results
    )

    assert (updated_count, still_failed_count) == (1, 0)
    assert recommendations["005930"]["action"] == "BUY"


def test_select_signals_for_gemini_reanalysis_with_target_tickers():
    all_signals = [
        {"stock_code": "000001", "stock_name": "Alpha"},
        {"stock_code": "000002", "stock_name": "Beta"},
    ]

    selected = _select_signals_for_gemini_reanalysis(
        all_signals=all_signals,
        target_tickers=["000002"],
        force_update=False,
    )

    assert len(selected) == 1
    assert selected[0]["stock_code"] == "000002"


def test_select_signals_for_gemini_reanalysis_smart_mode_uses_completion_state():
    all_signals = [
        {"stock_code": "000001", "ai_evaluation": {"action": "BUY", "reason": "완료"}, "score": {}},
        {"stock_code": "000002", "ai_evaluation": {"action": "N/A", "reason": "분석 실패"}, "score": {}},
    ]

    selected = _select_signals_for_gemini_reanalysis(
        all_signals=all_signals,
        target_tickers=[],
        force_update=False,
    )

    assert len(selected) == 1
    assert selected[0]["stock_code"] == "000002"


def test_build_jongga_news_analysis_items_skips_missing_news():
    signals = [
        {"stock_name": "Alpha", "news_items": [{"title": "a"}]},
        {"stock_name": "Beta", "news_items": []},
        {"stock_name": "", "news_items": [{"title": "b"}]},
    ]

    items = _build_jongga_news_analysis_items(signals)

    assert len(items) == 1
    assert items[0]["stock"]["stock_name"] == "Alpha"


def test_apply_gemini_reanalysis_results_matches_name_and_updates_fields():
    signals = [
        {"stock_name": "삼성전자", "stock_code": "005930", "score": {}},
        {"stock_name": "하이닉스", "stock_code": "000660", "score": {}},
    ]
    results_map = {
        "삼성전자 (005930)": {"action": "BUY", "confidence": 80, "reason": "호재", "score": 2},
        "000660": {"action": "HOLD", "confidence": 65, "reason": "관망", "score": 1},
    }

    updated_count = _apply_gemini_reanalysis_results(signals, results_map)

    assert updated_count == 2
    assert signals[0]["score"]["llm_reason"] == "호재"
    assert signals[0]["ai_evaluation"]["action"] == "BUY"
    assert signals[1]["score"]["news"] == 1
    assert signals[1]["ai_evaluation"]["action"] == "HOLD"


def test_apply_gemini_reanalysis_results_keeps_reason_in_ai_payload():
    """재분석 사유가 AI payload 의 gemini_recommendation.reason 까지 살아서 도달한다."""
    signals = [{"stock_name": "삼성전자", "stock_code": "005930", "score": {}}]
    results_map = {
        "삼성전자 (005930)": {
            "action": "BUY",
            "confidence": 80,
            "reason": "외국인 순매수가 5일 연속 이어졌다",
            "score": 2,
        }
    }

    _apply_gemini_reanalysis_results(signals, results_map)
    ai_signals = _build_ai_signals_from_jongga_results(
        signals,
        include_without_ai=False,
        allow_numeric_score_fallback=False,
    )

    assert len(ai_signals) == 1
    recommendation = ai_signals[0]["gemini_recommendation"]
    assert recommendation["reason"] == "외국인 순매수가 5일 연속 이어졌다"
    assert recommendation["action"] == "BUY"


def test_extract_jongga_ai_evaluation_falls_back_to_llm_reason():
    """ai_evaluation 의 사유가 비어 있으면 score.llm_reason 으로 채우되 원본은 그대로 둔다."""
    signal = {
        "score": {"llm_reason": "기관 수급이 개선되었다"},
        "ai_evaluation": {"action": "BUY", "confidence": 70},
    }

    ai_eval = _extract_jongga_ai_evaluation(signal)

    assert ai_eval["reason"] == "기관 수급이 개선되었다"
    assert ai_eval["action"] == "BUY"
    assert "reason" not in signal["ai_evaluation"]


def _qualifying_row(signal_date: str, ticker: str, **overrides):
    """`_is_vcp_signal_row` 를 통과하는 행. 날짜 목록과 대체 판정이 같은 기준을 쓴다."""
    row = {"signal_date": signal_date, "ticker": ticker, "status": "OPEN", "score": 90, "is_vcp": True}
    row.update(overrides)
    return row


def test_filter_signals_dataframe_by_date_falls_back_to_latest_qualifying_date_when_today_missing():
    """[VCP-026] 오늘 자 행이 없으면 오늘 이하의 최신 유효 날짜로 대체한다.

    판정에서 떨어지는 날짜(CLOSED)와 미래 날짜는 건너뛴다. 돌려주는 today 는 실제 오늘이라
    안내 문구가 오늘을 그대로 말할 수 있다.
    """
    signals_df = pd.DataFrame(
        [
            _qualifying_row("2026-02-20", "1"),
            _qualifying_row("2026-02-21", "2"),
            _qualifying_row("2026-02-22", "3", status="CLOSED"),
            _qualifying_row("2026-02-25", "4"),
        ]
    )

    filtered_df, today = _filter_signals_dataframe_by_date(
        signals_df,
        req_date=None,
        default_today="2026-02-23",
    )

    assert today == "2026-02-23"
    assert [str(value) for value in filtered_df["ticker"]] == ["2"]


def test_filter_signals_dataframe_by_date_uses_today_when_today_has_qualifying_rows():
    signals_df = pd.DataFrame(
        [
            _qualifying_row("2026-02-20", "1"),
            _qualifying_row("2026-02-23", "2"),
        ]
    )

    filtered_df, today = _filter_signals_dataframe_by_date(
        signals_df,
        req_date=None,
        default_today="2026-02-23",
    )

    assert today == "2026-02-23"
    assert [str(value) for value in filtered_df["ticker"]] == ["2"]


def test_filter_signals_dataframe_by_date_keeps_today_rows_when_no_date_qualifies():
    """유효한 날짜가 하나도 없으면 오늘 행만 돌려준다. 오늘 자 행이 판정에서 전부 떨어져도
    그 행을 넘겨야 안내 문구가 「오늘 기준 없음」을 말한다([VCP-019])."""
    signals_df = pd.DataFrame(
        [
            _qualifying_row("2026-02-20", "1", status="CLOSED"),
            _qualifying_row("2026-02-23", "2", status="CLOSED"),
        ]
    )

    filtered_df, today = _filter_signals_dataframe_by_date(
        signals_df,
        req_date=None,
        default_today="2026-02-23",
    )

    assert today == "2026-02-23"
    assert [str(value) for value in filtered_df["ticker"]] == ["2"]


def test_filter_signals_dataframe_by_date_normalizes_datetime_date_values():
    signals_df = pd.DataFrame(
        [
            {"signal_date": "2025-11-26 00:00:00", "ticker": "1"},
            {"signal_date": "2025-11-27 00:00:00", "ticker": "2"},
        ]
    )

    filtered_df, today = _filter_signals_dataframe_by_date(
        signals_df,
        req_date="2025-11-26",
        default_today="2025-11-28",
    )

    assert today == "2025-11-28"
    assert len(filtered_df) == 1
    assert str(filtered_df.iloc[0]["ticker"]) == "1"


def test_build_vcp_signals_from_dataframe_filters_closed_but_keeps_low_score():
    """종료된 행만 거른다. 합산 점수는 조건이 아니다([VCP-032])."""
    signals_df = pd.DataFrame(
        [
            {"ticker": "1", "status": "OPEN", "score": 70, "signal_date": "2026-02-21", "vcp_score": 6, "is_vcp": True},
            {"ticker": "2", "status": "CLOSED", "score": 95, "signal_date": "2026-02-21", "vcp_score": 8, "is_vcp": True},
            {"ticker": "3", "status": "OPEN", "score": 55, "signal_date": "2026-02-21", "vcp_score": 9, "is_vcp": True},
        ]
    )

    signals = _build_vcp_signals_from_dataframe(signals_df)

    assert [signal["ticker"] for signal in signals] == ["000001", "000003"]
    assert [signal["score"] for signal in signals] == [70.0, 55.0]


def test_build_ai_signals_from_jongga_results_include_without_ai_option():
    jongga_signals = [
        {
            "stock_code": "005930",
            "stock_name": "삼성전자",
            "grade": "S",
            "score": {"total": 11, "llm_reason": "상승 모멘텀"},
            "score_details": {"ai_evaluation": {"action": "BUY", "confidence": 90, "reason": "강세"}},
        },
        {
            "stock_code": "000660",
            "stock_name": "하이닉스",
            "grade": "A",
            "score": {"total": 8},
        },
    ]

    with_ai_only = _build_ai_signals_from_jongga_results(
        jongga_signals,
        include_without_ai=False,
        allow_numeric_score_fallback=True,
    )
    include_all = _build_ai_signals_from_jongga_results(
        jongga_signals,
        include_without_ai=True,
        allow_numeric_score_fallback=False,
    )

    assert len(with_ai_only) == 1
    assert with_ai_only[0]["ticker"] == "005930"
    assert len(include_all) == 2


def test_should_use_jongga_ai_payload_uses_timestamp_priority():
    jongga_data = {"updated_at": "2026-02-21T09:30:00", "signals": [{"stock_code": "1"}]}
    newer_vcp = {"generated_at": "2026-02-21T09:31:00", "signals": [{"ticker": "1"}]}
    older_vcp = {"generated_at": "2026-02-21T09:00:00", "signals": [{"ticker": "1"}]}

    assert _should_use_jongga_ai_payload(jongga_data, older_vcp) is True
    assert _should_use_jongga_ai_payload(jongga_data, newer_vcp) is False


def test_cumulative_trade_record_and_kpi_follow_target_stop_rules():
    raw_price_df = pd.DataFrame(
        [
            {"date": "2026-02-20", "ticker": "005930", "open": 100, "high": 101, "low": 99, "close": 100},
            {"date": "2026-02-21", "ticker": "005930", "open": 101, "high": 110, "low": 100, "close": 108},
            {"date": "2026-02-21", "ticker": "000660", "open": 100, "high": 102, "low": 94, "close": 95},
        ]
    )
    price_df = _prepare_cumulative_price_dataframe(raw_price_df)

    win_signal = {"ticker": "005930", "entry_price": 100, "grade": "S", "name": "삼성전자", "score": {"total": 10}}
    loss_signal = {"ticker": "000660", "entry_price": 100, "grade": "A", "name": "하이닉스", "score": {"total": 8}}

    win_trade = _build_cumulative_trade_record(win_signal, "2026-02-20", price_df)
    loss_trade = _build_cumulative_trade_record(loss_signal, "2026-02-20", price_df)

    assert win_trade["outcome"] == "WIN"
    assert win_trade["roi"] == 5.0
    assert loss_trade["outcome"] == "LOSS"
    assert loss_trade["roi"] == -3.0

    kpi = _aggregate_cumulative_kpis([win_trade, loss_trade], price_df, datetime(2026, 2, 21))
    assert kpi["totalSignals"] == 2
    assert kpi["wins"] == 1
    assert kpi["losses"] == 1
    assert kpi["winRate"] == 50.0


def test_paginate_items_normalizes_invalid_page_limit():
    items = [{"id": i} for i in range(5)]
    page_items, page_meta = _paginate_items(items, page=0, limit=-1)

    assert len(page_items) == 5
    assert page_meta["page"] == 1
    assert page_meta["limit"] == 50


def test_route_service_target_date_ai_payload_prefers_jongga_results():
    payloads = {
        "jongga_v2_results_20260220.json": {
            "signals": [{"stock_code": "000001"}],
            "updated_at": "2026-02-20T09:00:00",
        }
    }

    result = route_service.build_ai_analysis_payload_for_target_date(
        target_date="2026-02-20",
        load_json_file=lambda name: payloads.get(name, {}),
        build_ai_signals_from_jongga_results=lambda *_args, **_kwargs: [{"stock_code": "000001"}],
        normalize_ai_payload_tickers=lambda data: {"normalized": data},
        logger=TEST_LOGGER,
        now=datetime(2026, 2, 21, 9, 0, 0),
    )

    assert result["source"] == "jongga_v2_integrated_history"
    assert result["signal_date"] == "2026-02-20"
    assert result["generated_at"] == "2026-02-20T09:00:00"
    assert len(result["signals"]) == 1


def test_route_service_latest_ai_payload_falls_back_to_kr_ai():
    payloads = {
        "jongga_v2_latest.json": {},
        "ai_analysis_results.json": {},
        "kr_ai_analysis.json": {"signals": [{"ticker": "000001"}]},
    }

    result = route_service.build_latest_ai_analysis_payload(
        load_json_file=lambda name: payloads.get(name, {}),
        should_use_jongga_ai_payload=lambda *_args: False,
        build_ai_signals_from_jongga_results=lambda *_args, **_kwargs: [],
        normalize_ai_payload_tickers=lambda data: {"normalized": True, **data},
        format_signal_date=lambda value: value,
    )

    assert result["normalized"] is True
    assert len(result["signals"]) == 1


def test_route_service_jongga_latest_no_data_payload(tmp_path):
    result = route_service.build_jongga_latest_payload(
        data_dir=str(tmp_path),
        load_json_file=lambda _name: {},
        get_data_path=lambda filename: str(tmp_path / filename),
        recalculate_jongga_grades=lambda _payload: False,
        sort_jongga_signals=lambda _signals: None,
        normalize_jongga_signals_for_frontend=lambda _signals: None,
        apply_latest_prices_to_jongga_signals=lambda _signals, _price_map: 0,
        logger=TEST_LOGGER,
        now=datetime(2026, 2, 21, 9, 0, 0),
    )

    assert result["status"] == "no_data"
    assert result["signals"] == []
    assert result["date"] == "2026-02-21"


def test_route_service_jongga_latest_keeps_published_file_when_calculating_display(tmp_path):
    latest_payload = {
        "date": "2026-02-21",
        "signals": [{"ticker": "000001", "entry_price": 10000, "grade": "A"}],
    }
    latest_file = tmp_path / "jongga_v2_latest.json"
    latest_file.write_text(json.dumps(latest_payload), encoding="utf-8")
    before = latest_file.read_bytes()
    (tmp_path / "daily_prices.csv").write_text(
        "date,ticker,close\n2026-02-21,000001,10150\n",
        encoding="utf-8",
    )

    flags = {"sorted": False, "normalized": False, "price_updated": False}

    def _recalculate(payload):
        payload["recalculated"] = True
        return True

    def _sort(_signals):
        flags["sorted"] = True

    def _normalize(_signals):
        flags["normalized"] = True

    def _apply_prices(signals, latest_price_map):
        signals[0]["current_price"] = latest_price_map["000001"]
        flags["price_updated"] = True
        return 1

    result = route_service.build_jongga_latest_payload(
        data_dir=str(tmp_path),
        load_json_file=lambda _name: latest_payload,
        get_data_path=lambda filename: str(tmp_path / filename),
        recalculate_jongga_grades=_recalculate,
        sort_jongga_signals=_sort,
        normalize_jongga_signals_for_frontend=_normalize,
        apply_latest_prices_to_jongga_signals=_apply_prices,
        logger=TEST_LOGGER,
        now=datetime(2026, 2, 21, 18, 0, 0),
    )

    assert flags["price_updated"] is True
    assert flags["sorted"] is True
    assert flags["normalized"] is True
    assert result["signals"][0]["current_price"] == 10150.0

    assert result["recalculated"] is True
    assert latest_file.read_bytes() == before






def test_route_service_background_pipeline_error_still_releases_claim_once(monkeypatch):
    # [INFRA-118] 파이프라인은 상태를 쓰지 않고, 실행권을 잡은 launcher 가 오류에도 한 번만 내린다
    import threading

    from services.kr_market_jongga_runtime_service import launch_jongga_v2_screener

    status_calls = []
    released = threading.Event()

    def _save(running):
        status_calls.append(running)
        if running is False:
            released.set()

    async def _run_screener(*_args, **_kwargs):
        raise RuntimeError("engine failed")

    def _save_result(_result):
        raise AssertionError("save_result_to_json should not be called")

    generator_module = types.ModuleType("engine.generator")
    generator_module.run_screener = _run_screener
    generator_module.save_result_to_json = _save_result

    monkeypatch.setattr(route_service, "_reload_engine_submodules", lambda: None)
    monkeypatch.setitem(sys.modules, "engine.generator", generator_module)

    status_code, _ = launch_jongga_v2_screener(
        req_data={},
        load_v2_status=lambda: {"isRunning": False},
        save_v2_status=_save,
        run_jongga_background=lambda **kwargs: route_service.run_jongga_v2_background_pipeline(
            **kwargs, logger=TEST_LOGGER
        ),
        logger=TEST_LOGGER,
    )

    assert status_code == 200
    assert released.wait(5)
    assert status_calls == [True, False]
