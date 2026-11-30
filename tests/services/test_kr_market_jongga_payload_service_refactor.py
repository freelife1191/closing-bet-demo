#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
KR Market Jongga Payload Service 리팩토링 회귀 테스트
"""

from __future__ import annotations

import logging
import json
import subprocess
import sys
from pathlib import Path
from datetime import datetime

import pandas as pd

from services.kr_market_jongga_payload_service import build_jongga_latest_payload
import services.kr_market_jongga_payload_latest as latest_payload_module
import services.kr_market_data_cache_core as cache_core


def test_latest_reads_newer_complete_dated_result_without_overwriting_latest(monkeypatch, tmp_path):
    monkeypatch.setattr(latest_payload_module.MarketSchedule, "is_market_open", lambda day: True)
    old = {"date": "2026-11-27", "signals": [{"stock_code": "old"}]}
    newer = {"date": "2026-11-30", "signals": [{"stock_code": "new"}]}
    latest = tmp_path / "jongga_v2_latest.json"
    latest.write_text(json.dumps(old), encoding="utf-8")
    (tmp_path / "jongga_v2_results_20261130.json").write_text(json.dumps(newer), encoding="utf-8")

    result = build_jongga_latest_payload(
        data_dir=str(tmp_path), load_json_file=lambda name: json.loads((tmp_path / name).read_text()),
        get_data_path=lambda name: str(tmp_path / name),
        recalculate_jongga_grades=lambda data: False, sort_jongga_signals=lambda signals: None,
        normalize_jongga_signals_for_frontend=lambda signals: None,
        apply_latest_prices_to_jongga_signals=lambda signals, prices: 0,
        load_latest_price_map=lambda: {}, logger=logging.getLogger(__name__),
        now=datetime(2026, 11, 30, 18),
    )
    assert result["date"] == "2026-11-30"
    assert result["signals"][0]["stock_code"] == "new"
    assert json.loads(latest.read_text()) == old


def test_latest_uses_complete_dated_result_after_writer_process_ends(monkeypatch, tmp_path):
    monkeypatch.setattr(latest_payload_module.MarketSchedule, "is_market_open", lambda day: True)
    latest = tmp_path / "jongga_v2_latest.json"
    latest.write_text(json.dumps({"date": "2026-11-27", "signals": []}), encoding="utf-8")
    script = '''
import os, signal, sys
from datetime import date
from types import SimpleNamespace
from engine import generator_result_storage as storage
from services import result_publication
result = SimpleNamespace(date=date(2026, 11, 30), total_candidates=0, filtered_count=0,
    signals=[], by_grade={}, by_market={}, processing_time_ms=0, market_status={},
    market_summary='', trending_themes=[], input_quality=None)
replace = result_publication.os.replace
def interrupted(source, destination):
    if str(destination).endswith('jongga_v2_latest.json'):
        os.kill(os.getpid(), signal.SIGKILL)
    replace(source, destination)
result_publication.os.replace = interrupted
storage.save_result_to_json(result, sys.argv[1])
'''
    process = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)], check=False,
        cwd=Path(latest_payload_module.__file__).resolve().parent.parent,
    )
    assert process.returncode == -9
    result = build_jongga_latest_payload(
        data_dir=str(tmp_path), load_json_file=lambda name: json.loads((tmp_path / name).read_text()),
        get_data_path=lambda name: str(tmp_path / name), recalculate_jongga_grades=lambda data: False,
        sort_jongga_signals=lambda signals: None, normalize_jongga_signals_for_frontend=lambda signals: None,
        apply_latest_prices_to_jongga_signals=lambda signals, prices: 0,
        load_latest_price_map=lambda: {}, logger=logging.getLogger(__name__), now=datetime(2026, 11, 30, 18),
    )
    assert result["date"] == "2026-11-30"
    assert result["signals"] == []
    assert json.loads(latest.read_text())["date"] == "2026-11-30"
    assert json.loads((tmp_path / "jongga_v2_results_20261130.json").read_text()) == json.loads(latest.read_text())


def test_latest_keeps_same_day_reanalysis_when_dated_result_differs(tmp_path):
    latest = {"date": "2026-11-30", "signals": [{"stock_code": "reanalyzed"}]}
    dated = {"date": "2026-11-30", "signals": [{"stock_code": "original"}]}
    (tmp_path / "jongga_v2_latest.json").write_text(json.dumps(latest), encoding="utf-8")
    (tmp_path / "jongga_v2_results_20261130.json").write_text(json.dumps(dated), encoding="utf-8")
    result = build_jongga_latest_payload(
        data_dir=str(tmp_path), load_json_file=lambda name: json.loads((tmp_path / name).read_text()),
        get_data_path=lambda name: str(tmp_path / name), recalculate_jongga_grades=lambda data: False,
        sort_jongga_signals=lambda signals: None, normalize_jongga_signals_for_frontend=lambda signals: None,
        apply_latest_prices_to_jongga_signals=lambda signals, prices: 0,
        load_latest_price_map=lambda: {}, logger=logging.getLogger(__name__), now=datetime(2026, 11, 30, 18),
    )
    assert result["signals"][0]["stock_code"] == "reanalyzed"


def test_latest_grade_recalculation_does_not_overwrite_saved_report(tmp_path):
    saved = {"date": "2026-11-30", "signals": [{"stock_code": "005930", "grade": "B"}]}
    latest = tmp_path / "jongga_v2_latest.json"
    latest.write_text(json.dumps(saved), encoding="utf-8")

    def recalculate(data):
        data["signals"][0]["grade"] = "A"
        return True

    result = build_jongga_latest_payload(
        data_dir=str(tmp_path), load_json_file=lambda name: json.loads((tmp_path / name).read_text()),
        get_data_path=lambda name: str(tmp_path / name), recalculate_jongga_grades=recalculate,
        sort_jongga_signals=lambda signals: None, normalize_jongga_signals_for_frontend=lambda signals: None,
        apply_latest_prices_to_jongga_signals=lambda signals, prices: 0,
        load_latest_price_map=lambda: {}, logger=logging.getLogger(__name__), now=datetime(2026, 11, 30, 18),
    )
    assert result["signals"][0]["grade"] == "A"
    assert json.loads(latest.read_text()) == saved


def _reset_csv_cache_state() -> None:
    with cache_core.FILE_CACHE_LOCK:
        cache_core.CSV_FILE_CACHE.clear()
    cache_core._CSV_PAYLOAD_SQLITE_READY.clear()


def test_build_jongga_latest_payload_prefers_preloaded_price_map(tmp_path):
    latest_payload = {
        "date": "2026-02-21",
        "signals": [{"ticker": "000001", "entry_price": 10000, "grade": "A"}],
    }
    called = {"load_csv": 0}

    def _load_csv_file(_name: str):
        called["load_csv"] += 1
        raise AssertionError("load_csv_file should not be called when load_latest_price_map is provided")

    def _load_latest_price_map():
        return {"000001": 10123.0}

    def _apply_prices(signals, price_map):
        signals[0]["current_price"] = price_map["000001"]
        return 1

    result = build_jongga_latest_payload(
        data_dir=str(tmp_path),
        load_json_file=lambda _name: dict(latest_payload),
        load_csv_file=_load_csv_file,
        get_data_path=lambda filename: str(tmp_path / filename),
        recalculate_jongga_grades=lambda _payload: False,
        sort_jongga_signals=lambda _signals: None,
        normalize_jongga_signals_for_frontend=lambda _signals: None,
        apply_latest_prices_to_jongga_signals=_apply_prices,
        load_latest_price_map=_load_latest_price_map,
        logger=logging.getLogger(__name__),
        now=datetime(2026, 2, 21, 18, 0, 0),
    )

    assert called["load_csv"] == 0
    assert result["signals"][0]["current_price"] == 10123.0


def test_build_jongga_latest_payload_uses_latest_price_by_date_when_csv_unsorted(tmp_path):
    latest_payload = {
        "date": "2026-02-21",
        "signals": [{"ticker": "005930", "entry_price": 10000, "grade": "A"}],
    }

    def _load_csv_file(_name: str):
        return pd.DataFrame(
            [
                {"date": "2026-02-22", "ticker": "005930", "close": 120.0},
                {"date": "2026-02-20", "ticker": "005930", "close": 100.0},
            ]
        )

    def _apply_prices(signals, price_map):
        signals[0]["current_price"] = price_map["005930"]
        return 1

    result = build_jongga_latest_payload(
        data_dir=str(tmp_path),
        load_json_file=lambda _name: dict(latest_payload),
        load_csv_file=_load_csv_file,
        get_data_path=lambda filename: str(tmp_path / filename),
        recalculate_jongga_grades=lambda _payload: False,
        sort_jongga_signals=lambda _signals: None,
        normalize_jongga_signals_for_frontend=lambda _signals: None,
        apply_latest_prices_to_jongga_signals=_apply_prices,
        logger=logging.getLogger(__name__),
        now=datetime(2026, 2, 21, 18, 0, 0),
    )

    assert result["signals"][0]["current_price"] == 120.0


def _build_stale_latest_payload(monkeypatch, tmp_path, latest_payload, counters):
    """오늘이 개장일인데 저장분이 과거인 상황을 만들어 최신 payload를 구성한다."""
    monkeypatch.setattr(
        latest_payload_module.MarketSchedule,
        "is_market_open",
        lambda _date: True,
    )

    def _count(key):
        counters[key] = counters.get(key, 0) + 1

    return build_jongga_latest_payload(
        data_dir=str(tmp_path),
        load_json_file=lambda _name: dict(latest_payload),
        load_csv_file=lambda _name: pd.DataFrame(),
        get_data_path=lambda filename: str(tmp_path / filename),
        recalculate_jongga_grades=lambda _payload: _count("recalculated") or False,
        sort_jongga_signals=lambda _signals: _count("sorted"),
        normalize_jongga_signals_for_frontend=lambda _signals: _count("normalized"),
        apply_latest_prices_to_jongga_signals=(
            lambda _signals, _price_map: _count("price_applied")
        ),
        logger=logging.getLogger(__name__),
        now=datetime(2026, 3, 4, 18, 0, 0),
    )


def test_build_jongga_latest_payload_serves_latest_saved_report_when_today_is_missing(
    monkeypatch, tmp_path
):
    """오늘 자료가 없으면 가장 최근 저장분을 그대로 내보낸다.

    신호를 지우면 배너는 최신 저장 날짜를 알리는데 화면은 비어 있어서, 사용자가
    존재하는 리포트를 선택기에서 스스로 다시 찾아야 한다.
    """
    counters: dict[str, int] = {}
    latest_payload = {
        "date": "2026-03-03",
        "signals": [{"ticker": "005930", "entry_price": 10000, "grade": "A"}],
    }

    result = _build_stale_latest_payload(monkeypatch, tmp_path, latest_payload, counters)

    assert result["status"] == "stale"
    assert result["is_stale"] is True
    assert [signal["ticker"] for signal in result["signals"]] == ["005930"]
    assert counters.get("sorted") == 1
    assert counters.get("normalized") == 1


def test_build_jongga_latest_payload_stale_date_matches_the_banner_date(
    monkeypatch, tmp_path
):
    """배너가 지목한 날짜와 화면에 실린 자료의 기준일이 같아야 한다."""
    counters: dict[str, int] = {}
    latest_payload = {
        "date": "2026-03-03",
        "signals": [{"ticker": "005930", "entry_price": 10000, "grade": "A"}],
    }

    result = _build_stale_latest_payload(monkeypatch, tmp_path, latest_payload, counters)

    assert result["date"] == "2026-03-03"
    assert result["latest_available_date"] == "2026-03-03"
    assert "2026-03-03" in result["stale_warning"]
    assert "2026-03-04" in result["stale_warning"]


def test_build_jongga_latest_payload_stale_keeps_stored_prices_and_file(monkeypatch, tmp_path):
    """오래된 저장분에 오늘 시세를 덮어쓰거나 저장 파일을 다시 쓰지 않는다."""
    counters: dict[str, int] = {}
    latest_payload = {
        "date": "2026-03-03",
        "signals": [{"ticker": "005930", "entry_price": 10000, "grade": "A"}],
    }

    _build_stale_latest_payload(monkeypatch, tmp_path, latest_payload, counters)

    assert counters.get("price_applied") is None
    assert counters.get("recalculated") is None
    assert not (tmp_path / "jongga_v2_latest.json").exists()


def test_build_jongga_latest_payload_stale_without_signals_falls_back_to_recent_report(
    monkeypatch, tmp_path
):
    """[JONGGA-039] 저장분 자체에 신호가 없으면 가장 최근의 유효 리포트를 그 날짜의 표식과 함께 낸다.

    전날 실행이 0건으로 끝나면 latest 파일이 비어 있는데, 그때 빈 목록에 표식만 붙이면
    다음 개장일 17시까지 화면이 「없다」 는 배너와 빈 목록을 함께 보인다.
    """
    counters: dict[str, int] = {}
    latest_payload = {"date": "2026-03-03", "signals": [], "filtered_count": 0}
    (tmp_path / "jongga_v2_results_20260303.json").write_text(
        '{"date":"2026-03-03","signals":[]}', encoding="utf-8"
    )
    (tmp_path / "jongga_v2_results_20260302.json").write_text(
        '{"date":"2026-03-02","signals":[{"ticker":"005930","grade":"S","score":{"total":12}}]}',
        encoding="utf-8",
    )

    result = _build_stale_latest_payload(monkeypatch, tmp_path, latest_payload, counters)

    assert [signal["ticker"] for signal in result["signals"]] == ["005930"]
    assert result["is_stale"] is True
    assert result["date"] == "2026-03-02"
    assert result["latest_available_date"] == "2026-03-02"
    assert "2026-03-04" in result["stale_warning"]
    assert "주말/휴일" not in result["message"]
    assert counters.get("sorted") == 1
    assert counters.get("normalized") == 1


def test_build_jongga_latest_payload_stale_without_any_valid_report_stays_empty(
    monkeypatch, tmp_path
):
    """유효한 일자 파일이 하나도 없을 때만 빈 상태를 유지하되 오래됐다는 표식은 남긴다."""
    counters: dict[str, int] = {}
    latest_payload = {"date": "2026-03-03", "signals": [], "filtered_count": 0}
    (tmp_path / "jongga_v2_results_20260303.json").write_text(
        '{"date":"2026-03-03","signals":[]}', encoding="utf-8"
    )

    result = _build_stale_latest_payload(monkeypatch, tmp_path, latest_payload, counters)

    assert result["signals"] == []
    assert result["is_stale"] is True
    assert result["date"] == "2026-03-03"
    assert result["latest_available_date"] == "2026-03-03"


def test_build_jongga_latest_payload_keeps_today_empty_result_without_recent_fallback(tmp_path):
    latest_payload = {
        "date": "2026-05-22",
        "signals": [],
        "filtered_count": 0,
        "by_grade": {"S": 0, "A": 0, "B": 0},
    }
    fallback_file = tmp_path / "jongga_v2_results_20260505.json"
    fallback_file.write_text(
        '{"date":"2026-05-05","signals":[{"ticker":"005930","grade":"S","score":{"total":12}}]}',
        encoding="utf-8",
    )

    result = build_jongga_latest_payload(
        data_dir=str(tmp_path),
        load_json_file=lambda _name: dict(latest_payload),
        load_csv_file=lambda _name: pd.DataFrame(),
        get_data_path=lambda filename: str(tmp_path / filename),
        recalculate_jongga_grades=lambda _payload: False,
        sort_jongga_signals=lambda _signals: None,
        normalize_jongga_signals_for_frontend=lambda _signals: None,
        apply_latest_prices_to_jongga_signals=lambda _signals, _price_map: 0,
        logger=logging.getLogger(__name__),
        now=datetime(2026, 5, 22, 18, 0, 0),
    )

    assert result["date"] == "2026-05-22"
    assert result["status"] == "no_data"
    assert result["signals"] == []
    assert result["filtered_count"] == 0
    assert result["by_grade"]["S"] == 0


def test_build_jongga_latest_payload_uses_sqlite_snapshot_when_load_csv_file_is_none(tmp_path, monkeypatch):
    _reset_csv_cache_state()
    latest_payload = {
        "date": "2026-02-21",
        "signals": [{"ticker": "005930", "entry_price": 10000, "grade": "A"}],
    }
    pd.DataFrame(
        [
            {"date": "2026-02-20", "ticker": "005930", "close": 100.0},
            {"date": "2026-02-22", "ticker": "005930", "close": 121.0},
        ]
    ).to_csv(tmp_path / "daily_prices.csv", index=False, encoding="utf-8-sig")

    def _apply_prices(signals, price_map):
        signals[0]["current_price"] = price_map["005930"]
        return 1

    first = build_jongga_latest_payload(
        data_dir=str(tmp_path),
        load_json_file=lambda _name: dict(latest_payload),
        load_csv_file=None,
        get_data_path=lambda filename: str(tmp_path / filename),
        recalculate_jongga_grades=lambda _payload: False,
        sort_jongga_signals=lambda _signals: None,
        normalize_jongga_signals_for_frontend=lambda _signals: None,
        apply_latest_prices_to_jongga_signals=_apply_prices,
        logger=logging.getLogger(__name__),
        now=datetime(2026, 2, 21, 18, 0, 0),
    )
    assert first["signals"][0]["current_price"] == 121.0

    with cache_core.FILE_CACHE_LOCK:
        cache_core.CSV_FILE_CACHE.clear()

    monkeypatch.setattr(
        cache_core.pd,
        "read_csv",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("read_csv should not run")),
    )
    second = build_jongga_latest_payload(
        data_dir=str(tmp_path),
        load_json_file=lambda _name: dict(latest_payload),
        load_csv_file=None,
        get_data_path=lambda filename: str(tmp_path / filename),
        recalculate_jongga_grades=lambda _payload: False,
        sort_jongga_signals=lambda _signals: None,
        normalize_jongga_signals_for_frontend=lambda _signals: None,
        apply_latest_prices_to_jongga_signals=_apply_prices,
        logger=logging.getLogger(__name__),
        now=datetime(2026, 2, 21, 18, 0, 0),
    )
    assert second["signals"][0]["current_price"] == 121.0
