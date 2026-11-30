#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
generator_result_storage 리팩토링 회귀 테스트
"""

from __future__ import annotations

import json
import os
import sys
from datetime import date
from types import SimpleNamespace
from pathlib import Path


sys.path.insert(
    0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
)

import engine.generator_result_storage as storage


class _DummySignal:
    def __init__(self, payload: dict):
        self._payload = payload

    def to_dict(self) -> dict:
        return dict(self._payload)


def test_reanalysis_updates_both_same_day_projections(tmp_path):
    from services.kr_market_jongga_reanalyze_service import persist_reanalyze_payload

    latest = tmp_path / "jongga_v2_latest.json"
    daily = tmp_path / "jongga_v2_results_20260222.json"
    original = {"date": "2026-02-22", "updated_at": "before", "signals": [{"stock_code": "005930"}]}
    latest.write_text(json.dumps(original), encoding="utf-8")
    daily.write_text(json.dumps(original), encoding="utf-8")
    changed = {**original, "signals": [{"stock_code": "005930", "ai_reason": "updated"}]}
    assert persist_reanalyze_payload(latest, changed)
    assert json.loads(latest.read_text()) == json.loads(daily.read_text())


def test_reanalysis_preserves_newer_same_day_projection(tmp_path):
    from services.kr_market_jongga_reanalyze_service import persist_reanalyze_payload

    latest = tmp_path / "jongga_v2_latest.json"
    daily = tmp_path / "jongga_v2_results_20260222.json"
    original = {"date": "2026-02-22", "updated_at": "before", "signals": []}
    newer = {"date": "2026-02-22", "updated_at": "after", "signals": [{"stock_code": "new"}]}
    latest.write_text(json.dumps(original), encoding="utf-8")
    daily.write_text(json.dumps(newer), encoding="utf-8")
    assert not persist_reanalyze_payload(latest, original)
    assert json.loads(daily.read_text()) == newer
    assert json.loads(latest.read_text()) == original


def _build_result() -> SimpleNamespace:
    return SimpleNamespace(
        date=date(2026, 2, 22),
        total_candidates=2,
        filtered_count=1,
        signals=[
            _DummySignal(
                {
                    "stock_code": "005930",
                    "grade": "A",
                    "score": {"total": 9},
                }
            )
        ],
        by_grade={"A": 1},
        by_market={"KOSPI": 1},
        processing_time_ms=123.4,
        market_status={"status": "GREEN"},
        market_summary="ok",
        trending_themes=["반도체"],
        scanned_count=200,
    )


def test_save_result_to_json_publishes_identical_daily_and_latest(tmp_path: Path):
    storage.save_result_to_json(_build_result(), data_dir=str(tmp_path))
    payload = json.loads((tmp_path / "jongga_v2_latest.json").read_text())
    assert json.loads((tmp_path / "jongga_v2_results_20260222.json").read_text()) == payload
    assert payload["date"] == "2026-02-22"
    assert payload["signals"][0]["stock_code"] == "005930"


def test_update_single_signal_json_updates_daily_and_latest(monkeypatch, tmp_path: Path):
    latest_path = tmp_path / "jongga_v2_latest.json"
    daily_path = tmp_path / "jongga_v2_results_20260222.json"
    latest_path.write_text("{}", encoding="utf-8")
    daily_path.write_text("{}", encoding="utf-8")

    called = []

    def _loader(path: str):
        called.append(path)
        return {
            "date": "2026-02-22",
            "signals": [
                {"stock_code": "005930", "grade": "B", "score": {"total": 1}},
                {"stock_code": "000660", "grade": "S", "score": {"total": 3}},
            ]
        }

    monkeypatch.setattr(storage, "load_json_payload_from_path", _loader)

    storage.update_single_signal_json(
        code="005930",
        signal=_DummySignal({"stock_code": "005930", "grade": "A", "score": {"total": 99}}),
        data_dir=str(tmp_path),
        as_of_date=date(2026, 2, 22),
    )

    assert called == [str(latest_path), str(daily_path)]
    latest_payload = json.loads(latest_path.read_text())
    assert json.loads(daily_path.read_text())["signals"] == latest_payload["signals"]
    assert latest_payload["signals"][0]["stock_code"] == "000660"
    assert any(row["stock_code"] == "005930" and row["score"]["total"] == 99 for row in latest_payload["signals"])


def test_update_single_signal_json_skips_when_cached_payload_invalid(monkeypatch, tmp_path: Path):
    latest_path = tmp_path / "jongga_v2_latest.json"
    latest_path.write_text("{}", encoding="utf-8")

    monkeypatch.setattr(storage, "load_json_payload_from_path", lambda _path: [])

    storage.update_single_signal_json(
        code="005930",
        signal=_DummySignal({"stock_code": "005930", "grade": "A", "score": {"total": 99}}),
        data_dir=str(tmp_path),
        as_of_date=date(2026, 2, 22),
    )

    assert latest_path.read_text(encoding="utf-8") == "{}"
