#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
LLM Analyzer 응답 파서 모듈.
"""

from __future__ import annotations

import json
import re
from typing import Dict, List, Optional

from engine.pandas_utils_safe import safe_confidence
from engine.exceptions import LLMResponseParseError


_JSON_OBJECT_PATTERN = re.compile(r"\{.*\}", re.DOTALL)
_JSON_ARRAY_PATTERN = re.compile(r"\[.*\]", re.DOTALL)


def _strip_markdown_code_fence(text: str) -> str:
    normalized = (text or "").strip()
    if normalized.startswith("```") and normalized.endswith("```"):
        lines = normalized.splitlines()
        if len(lines) >= 2:
            return "\n".join(lines[1:-1]).strip()
    return normalized


def _extract_json_candidate(text: str, pattern: re.Pattern[str]) -> str:
    candidate = _strip_markdown_code_fence(text)
    if not candidate:
        return ""

    # 응답이 이미 JSON 형태면 정규식 스캔을 생략해 파싱 비용을 줄인다.
    first_char = candidate[:1]
    last_char = candidate[-1:]
    if (first_char == "{" and last_char == "}") or (first_char == "[" and last_char == "]"):
        return candidate

    matched = pattern.search(candidate)
    return matched.group(0) if matched else candidate


def normalize_model_name(model: str) -> str:
    """표시용 모델명 정규화."""
    if model == "gemini-flash-latest":
        return "Gemini Flash (Latest)"
    return model


def parse_json_response(
    *,
    response_text: str,
    stock_name: str,
    model_name: str,
    logger,
) -> Optional[Dict]:
    """단일 종목 JSON 응답 파싱."""

    result_text = response_text.strip()
    if not result_text:
        logger.warning(f"Empty response for {stock_name}")
        return None

    json_str = _extract_json_candidate(result_text, _JSON_OBJECT_PATTERN)

    try:
        result = json.loads(json_str)
    except json.JSONDecodeError as error:
        logger.error(f"JSON 파싱 실패 ({stock_name}): {error}")
        logger.debug(f"Raw: {result_text}")
        return None

    if isinstance(result, dict) and "model" not in result:
        result["model"] = normalize_model_name(model_name)
    return result


def parse_batch_response(*, response_text: str, logger) -> List[Dict]:
    """배치 JSON 응답 파싱."""

    json_str = _extract_json_candidate(response_text, _JSON_ARRAY_PATTERN)

    try:
        return json.loads(json_str)
    except json.JSONDecodeError as error:
        logger.error(f"배치 JSON 파싱 실패: {error}")
        return []


def build_result_map(*, results_list: List[Dict], model_name: str) -> Dict[str, Dict]:
    """배치 분석 결과를 종목명 키 맵으로 변환."""

    normalized_model = normalize_model_name(model_name)
    final_map: Dict[str, Dict] = {}

    for item in results_list:
        name = item.get("name")
        if not name:
            continue
        final_map[name] = {
            "score": item.get("score", 0),
            "action": item.get("action", "HOLD"),
            "confidence": safe_confidence(item.get("confidence")),
            "reason": item.get("reason", ""),
            "model": normalized_model,
        }

    return final_map


__all__ = [
    "normalize_model_name",
    "parse_json_response",
    "parse_batch_response",
    "build_result_map",
]


_KOREAN_QUANTITY = re.compile(
    r"(?P<num>[영공일이삼사오육칠팔구십백천만억조수]+|한|두|세|네|다섯|여섯|일곱|여덟|아홉|열|몇)"
    r"(?P<gap>\s*[십백천만억조]*\s*)(?P<unit>원|달러|유로|엔|위안|퍼센트|배|점)"
)
# 숫자 글자 뒤에 붙으면 조사가 되는 글자. 이 글자 뒤의 숫자(수급은두배)는 단어의 일부로 보지 않는다
_JOSA = set("은는이가을를의에도과와로만서")
# 앞 글자에 붙어 단어를 이루는 숫자 글자(연구원·회사원·시사점·제한점·동일원·수원). 그 밖의 글자는 붙어 있어도 수량이다(약오원)
_WORD_INTERNAL_NUMERALS = set("구사한일이수")
# 붙여 쓰면 단어인 조합(이점·일원·사원·만점…). 띄어 쓴 「이 점」은 지시어다. 「오점」은 「점수는오점」과 구별할 수 없어 넣지 않는다
_WORD_FORMS = {("이", "점"), ("일", "원"), ("사", "원"), ("영", "원"), ("공", "원"), ("구", "원"), ("수", "원"),
               ("만", "점")}
# 단어 안의 한 글자로 볼 수 있는 단위. 배·퍼센트 등은 앞 단어에 붙어도 수량이다(거래대금세배, 약칠퍼센트)
_WORD_INTERNAL_UNITS = {"원", "점"}
# 단어로도 쓰이는 숫자 글자가 단위 뒤 글자와 이어 단어가 되는 경우(이 배경·일원화·증가세 점차·삼원계)
_WORD_NUMERALS = {"이", "일", "세", "삼"}
_UNIT_WORD_TAILS = {"원": "화인자전래칙가리천산활료격금계유청", "엔": "진터비화", "배": "경치당열분제려출송터임",
                    "점": "차검진유포심등령", "달러": "화", "위안": "화"}


def _is_word(prose: str, match: re.Match) -> bool:
    """수량 모양이지만 단어인 경우. 자릿수(십·백…)가 붙었거나 두 글자 이상인 수는 항상 수량이다."""
    num, gap, unit = match.group("num"), match.group("gap"), match.group("unit")
    if len(num) != 1 or gap.strip():
        return False
    before = prose[match.start() - 1] if match.start() else ""
    after = prose[match.end()] if match.end() < len(prose) else ""
    if ("가" <= before <= "힣" and before not in _JOSA and num in _WORD_INTERNAL_NUMERALS
            and unit in _WORD_INTERNAL_UNITS):
        return True  # 단어 안의 한 글자: 연구원, 시사점, 매수세 점차, 제한점
    if (num, unit) in _WORD_FORMS and (not gap or (num, unit) == ("이", "점")):
        return True
    if num == "이" and gap and unit in ("점", "달러", "위안", "엔"):
        return True  # 지시어: 이 점, 이 달러 강세
    return num in _WORD_NUMERALS and after in _UNIT_WORD_TAILS.get(unit, "") and after != ""


def _unverified_number(prose: str) -> Optional[str]:
    """설명에 섞인 수치 표현의 첫 조각. 없으면 None."""
    for char in prose:
        if char.isnumeric() or char in "%％₩￦":
            return char
    for match in _KOREAN_QUANTITY.finditer(prose):
        if not _is_word(prose, match):
            return match.group(0)
    return None


def validate_jongga_results(*, results: Dict[str, Dict], items: List[Dict]) -> Dict[str, Dict]:
    """모델 정성 설명을 검사한 뒤 코드가 계산한 원자료 수치만 붙인다."""
    from engine.llm_analyzer_formatters import (
        extract_stock_info, _format_trading_value_eok, _resolve_jongga_supply_text,
    )
    expected = {extract_stock_info(item["stock"])[0]: item for item in items}
    if set(results) != set(expected) or len(expected) != len(items):
        raise LLMResponseParseError("", "종가 응답의 종목 누락/중복/불일치")
    checked = {}
    for name, result in results.items():
        reason = result.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            raise LLMResponseParseError("", "종가 분석 근거 없음")
        sections = re.findall(r"([①②③④⑤])\s*([^:：\n]{1,24})[:：]([^①②③④⑤]+)", reason)
        if ([part[0] for part in sections] != list("①②③④⑤")
                or len(reason) < 350 or any(len(part[2].strip()) < 60 for part in sections)):
            raise LLMResponseParseError("", "종가 설명의 필수 섹션/내용이 불완전함")
        # 위 섹션 판정과 같은 기준으로 제목 앞 마커만 지운다. 제목 없이 쓴 ③ 등은 수치로 남는다
        # 콜론 뒤 본문까지 요구한다. 「③배:」 바로 뒤가 다음 마커나 끝이면 마커가 아니라 수치다
        prose = re.sub(r"[①②③④⑤](?=\s*[^:：\n①②③④⑤]{1,24}[:：][^①②③④⑤])", "", reason)
        # 평가 중인 종목명(삼원강재·세원정공)은 수치가 아니다
        # 앞에 붙은 글자가 없는 독립된 종목명만 지우고, 양옆이 이어져 새 단어가 되지 않게 공백으로 바꾼다
        fragment = _unverified_number(re.sub(rf"(?<![가-힣]){re.escape(name)}", " ", prose))
        if fragment:
            raise LLMResponseParseError("", f"정성 설명에 검증되지 않은 수치가 포함됨: '{fragment}' ({name})")
        item = expected[name]
        _, _, price, _, trading = extract_stock_info(item["stock"])
        facts = (
            f"\n[원자료 수치] 현재가: {int(price):,}원; "
            f"거래대금: {_format_trading_value_eok(trading)} ({int(trading):,}원); "
            f"{_resolve_jongga_supply_text(item)}. "
            "손절·목표가는 화면의 시스템 계산값을 따릅니다."
        )
        checked[name] = {**result, "reason": reason.strip() + facts}
    return checked
