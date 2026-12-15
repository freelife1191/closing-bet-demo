#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
LLM Analyzer 응답 파서 모듈.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Dict, List, Optional

from engine.pandas_utils_safe import safe_confidence
from engine.exceptions import LLMResponseParseError

logger = logging.getLogger(__name__)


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
# 앞 단어에 붙어 -원·-점 단어를 이루는 숫자 글자(연구원·회사원·차이점·유사점·제한점·동일점)
_GLUED_WORD_NUMERALS = set("이사구일한수")
# 이 말에 붙은 숫자는 단어가 아니라 수량이다(약이원, 평균구점, 목표치일원)
_QUANTITY_PREFIXES = ("약", "평균", "목표치", "목표", "최대", "최소", "최고", "최저", "주당", "대략", "불과", "무려", "고작",
                      "총", "단가", "종가", "시가", "고가", "저가", "현재가", "목표가", "손절가", "평가", "대비", "기준가",
                      "주가", "매력도")
# 점수 문맥에서도 단어인 -점 단어
_CLEAR_POINT_WORDS = ("시사점", "차이점", "유사점", "특이점", "상이점", "제한점", "상한점", "하한점")
# 붙여 쓰면 단어인 조합(이점·오점·만점·일원·사원…). 점(點) 조합은 점수 문맥이면 점수다
_WORD_FORMS = {("이", "점"), ("일", "원"), ("사", "원"), ("영", "원"), ("공", "원"), ("구", "원"), ("수", "원"),
               ("만", "점"), ("오", "점")}
# 단어로도 쓰이는 숫자 글자가 단위 뒤 글자와 이어 단어가 되는 경우(이 배경·일원화·증가세 점차·삼원계·이 배정)
_WORD_NUMERALS = {"이", "일", "세", "삼"}
_UNIT_WORD_TAILS = {"원": "화인자전래칙가리천산활료격금계유청달", "엔": "진터비화저", "배": "경치당열분제려출송터임정상",
                    "점": "차검진유포심등령", "달러": "화", "위안": "화"}
# 단위 뒤에 이어져도 수량인 말(세 배정도, 세 배상승, 일 점차이, 삼 원가량)
_UNIT_QUANTITY_TAILS = {"배": ("정도", "상승", "상향", "상당"), "점": ("차이",), "원": ("가량",)}
# 띄어 쓴 「이 점」 뒤에 이 말이 오면 점수다(이 점 상향)
_POINT_QUANTITY_WORDS = ("상향", "하향", "상승", "하락", "차이", "차로", "높", "낮", "추가", "증가", "감소", "이상", "이하",
                         "미만", "수준", "정도", "가량", "내외", "만점", "올랐", "오르", "오른", "내려", "내렸", "떨어",
                         "받았", "받은", "받을", "받고", "뒤지", "뒤진")
# 이 말 뒤의 점(點)은 단어가 아니라 점수다(점수는 이점, 총점은 오점). 신용점수는 점수 평가가 아니다
_SCORE_CONTEXT = re.compile(r"(?:(?<!신용)점수|총점|득점|배점|평점)[^.。!?\n]{0,12}$")
# 지시어 「이 달러」 뒤에 오는 말. 「이 달러 수준」은 금액이다
_CURRENCY_TOPICS = ("강세", "약세", "환율", "가치", "흐름")


def _is_word(prose: str, match: re.Match) -> bool:
    """수량 모양이지만 단어인 경우. 자릿수(십·백…)가 붙었거나 두 글자 이상인 수는 항상 수량이다."""
    num, gap, unit = match.group("num"), match.group("gap"), match.group("unit")
    if len(num) != 1 or gap.strip():
        return False
    head = prose[:match.start()]
    rest = prose[match.end():]
    glued_word = re.search(r"[가-힣]+$", head)
    if glued_word and not gap and (glued_word.group(0)[-1] + num + unit) in _CLEAR_POINT_WORDS:
        return True
    if unit == "점" and _SCORE_CONTEXT.search(head):
        return False
    if glued_word and not gap and unit in ("원", "점") and num in _GLUED_WORD_NUMERALS:
        return not glued_word.group(0).endswith(_QUANTITY_PREFIXES)  # 차이점·연구원은 단어, 약이원은 수량
    if not glued_word and (num, unit) in _WORD_FORMS and not gap:
        return True
    if not glued_word and num == "이" and gap and (
            (unit == "점" and not rest.lstrip().startswith(_POINT_QUANTITY_WORDS))  # 지시어: 이 점을, 이 점 참고
            or (unit in ("달러", "위안", "엔") and rest.lstrip().startswith(_CURRENCY_TOPICS))):  # 이 달러 강세
        return True
    # 단위 뒤 글자로 단어가 되는 경우는 붙어 있어도 단어다(매수세 점차, 추세 점검)
    return (num in _WORD_NUMERALS and rest[:1] != "" and rest[0] in _UNIT_WORD_TAILS.get(unit, "")
            and not rest.startswith(_UNIT_QUANTITY_TAILS.get(unit, ())))


def _unverified_number(prose: str) -> Optional[str]:
    """설명에 섞인 수치 표현의 첫 조각. 없으면 None."""
    for char in prose:
        if char.isnumeric() or char in "%％₩￦":
            return char
    for match in _KOREAN_QUANTITY.finditer(prose):
        if not _is_word(prose, match):
            return match.group(0)
    return None


_SECTION = re.compile(r"([①②③④⑤])\s*([^:：\n]{1,24})[:：]([^①②③④⑤]+)")
_SENTENCE_END = re.compile(r"(?<=[.!?。])\s+")


def _check_sections(reason: str) -> List[tuple]:
    sections = _SECTION.findall(reason)
    if ([part[0] for part in sections] != list("①②③④⑤")
            or len(reason) < 350 or any(len(part[2].strip()) < 60 for part in sections)):
        raise LLMResponseParseError("", "종가 설명의 필수 섹션/내용이 불완전함")
    return sections


def _redact_numbers(name: str, reason: str) -> str:
    """[JONGGA-052] 수치가 든 문장을 뺀 설명. 섹션 사이에 남는 글이 있거나, 제목에 수치가 있거나, 빼고 나서
    섹션이 짧아지면 실패한다. 첫 섹션 앞의 머리말은 뺀다."""
    def without_name(text: str) -> str:
        return re.sub(rf"(?<![가-힣]){re.escape(name)}", " ", text)

    matches = list(_SECTION.finditer(reason))
    if any(reason[a.end():b.start()].strip() for a, b in zip(matches, matches[1:])) or reason[matches[-1].end():].strip():
        # 본문 중간의 마커(거래량이 ③배로)가 섹션을 끊었다. 남은 글을 어디에 붙일지 알 수 없다
        raise LLMResponseParseError("", f"종가 설명을 문장 단위로 정리할 수 없음 ({name})")
    preamble = reason[:matches[0].start()].strip()
    parts, removed = [], []
    for match in matches:
        marker, header, body = match.groups()
        if _unverified_number(without_name(header)):
            raise LLMResponseParseError("", f"종가 설명의 섹션 제목에 수치가 포함됨 ({name})")
        kept = []
        for sentence in _SENTENCE_END.split(body.strip()):
            fragment = _unverified_number(without_name(sentence))
            (removed if fragment else kept).append(fragment or sentence)
        parts.append(f"{marker} {header.strip()}: {' '.join(kept)}")
    redacted = "\n".join(parts)
    _check_sections(redacted)
    # 남긴 문장을 이어 붙여 새 조합이 생기지 않았는지 한 번 더 본다
    if _unverified_number(without_name(re.sub(r"[①②③④⑤]", "", redacted))):
        raise LLMResponseParseError("", f"종가 설명의 수치를 문장 단위로 뺄 수 없음 ({name})")
    logger.warning("종가 설명에서 수치 표현이 든 문장 %d개와 머리말 %d자를 뺐습니다 (%s): %s",
                   len(removed), len(preamble), name, removed)
    return redacted


def validate_jongga_results(*, results: Dict[str, Dict], items: List[Dict], redact: bool = False) -> Dict[str, Dict]:
    """모델 정성 설명을 검사한 뒤 코드가 계산한 원자료 수치만 붙인다.

    redact 는 마지막 시도용이다. 수치가 든 문장만 빼고 저장해, 애매한 표현 하나로 그날 분석이 멈추지 않게 한다.
    """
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
        _check_sections(reason)
        # 위 섹션 판정과 같은 기준으로 제목 앞 마커만 지운다. 제목 없이 쓴 ③ 등은 수치로 남는다
        # 콜론 뒤 본문까지 요구한다. 「③배:」 바로 뒤가 다음 마커나 끝이면 마커가 아니라 수치다
        prose = re.sub(r"[①②③④⑤](?=\s*[^:：\n①②③④⑤]{1,24}[:：][^①②③④⑤])", "", reason)
        # 평가 중인 종목명(삼원강재·세원정공)은 수치가 아니다
        # 앞에 붙은 글자가 없는 독립된 종목명만 지우고, 양옆이 이어져 새 단어가 되지 않게 공백으로 바꾼다
        fragment = _unverified_number(re.sub(rf"(?<![가-힣]){re.escape(name)}", " ", prose))
        if fragment and redact:
            reason = _redact_numbers(name, reason)
        elif fragment:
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
