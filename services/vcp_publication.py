#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""VCP 게시 결과의 안정적인 내용 지문."""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal, InvalidOperation
from typing import Any

import pandas as pd


def _text(value: Any) -> str:
    if value is None or pd.isna(value):
        return ""
    return str(value).strip()


def _number(value: Any) -> str:
    text = _text(value)
    if not text:
        return ""
    try:
        number = Decimal(text)
    except InvalidOperation:
        return text
    if not number.is_finite():
        return ""
    return format(number.normalize(), "f")


def vcp_publication_fingerprint(rows: list[dict[str, Any]], signal_date: str) -> str:
    """가격·상태의 후속 갱신을 제외하고 시그널 판정의 내용을 비교한다."""
    records = []
    for row in rows:
        row_date = _text(row.get("signal_date")) or signal_date
        records.append({
            "signal_date": row_date.replace("-", ""),
            "ticker": _text(row.get("ticker")).zfill(6),
            "score": _number(row.get("score")),
            "ai_action": "" if _text(row.get("ai_action")).upper() in {"N/A", "NA", "NULL", "NONE", "NAN"} else _text(row.get("ai_action")),
            "ai_confidence": _number(row.get("ai_confidence")),
            "ai_reason": _text(row.get("ai_reason")),
        })
    records.sort(key=lambda item: (item["signal_date"], item["ticker"]))
    payload = {"date": str(signal_date).replace("-", ""), "signals": records}
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _ai_payload_digest(payload: Any) -> str:
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def validate_vcp_ai_publication(data_dir: str, fingerprints: dict[str, str]) -> None:
    """기존 지문에 기록된 AI 결과를 검증한다."""
    import os

    if not isinstance(fingerprints, dict):
        raise ValueError("VCP AI 게시 지문 형식이 잘못되었습니다.")
    for name, expected in fingerprints.items():
        if not isinstance(name, str) or not isinstance(expected, str) or not is_vcp_ai_result_filename(name):
            raise ValueError("VCP AI 게시 지문 파일명이 잘못되었습니다.")
        try:
            with open(os.path.join(data_dir, name), encoding="utf-8") as source:
                actual = _ai_payload_digest(json.load(source))
        except (OSError, ValueError, TypeError) as error:
            raise ValueError("VCP AI 게시 파일을 검증할 수 없습니다.") from error
        if actual != expected:
            raise ValueError("VCP AI 게시 파일 지문이 일치하지 않습니다.")


def is_vcp_ai_result_filename(name: str) -> bool:
    import re

    return re.fullmatch(r"(?:ai_analysis_results|kr_ai_analysis)(?:_[0-9]{8})?\.json", name) is not None


def vcp_ai_publication_fingerprints(data_dir: str, signal_date: str, writes: dict[str, str]) -> dict[str, str]:
    """새 파일과 같은 날짜의 기존 AI 파일 전체에 대해 지문을 만든다."""
    import os

    compact_date = str(signal_date).replace("-", "")
    names = [f"{prefix}{suffix}.json" for prefix in ("ai_analysis_results", "kr_ai_analysis")
             for suffix in (f"_{compact_date}", "")]
    fingerprints = {}
    for name in names:
        if name in writes:
            payload = json.loads(writes[name])
        else:
            path = os.path.join(data_dir, name)
            if not os.path.isfile(path):
                continue
            try:
                with open(path, encoding="utf-8") as source:
                    payload = json.load(source)
            except (OSError, ValueError):
                if name.endswith(f"_{compact_date}.json"):
                    raise
                continue
        if not isinstance(payload, dict):
            raise ValueError("VCP AI 게시 파일 형식이 잘못되었습니다.")
        payload_date = str(payload.get("signal_date") or "").replace("-", "")
        if name.endswith(f"_{compact_date}.json"):
            if payload_date and payload_date != compact_date:
                raise ValueError("VCP AI 게시 파일 날짜가 일치하지 않습니다.")
        elif payload_date != compact_date:
            continue
        fingerprints[name] = _ai_payload_digest(payload)
    return fingerprints
