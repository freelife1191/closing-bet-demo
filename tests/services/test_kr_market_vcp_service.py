#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
KR Market VCP Service 단위 테스트
"""

import logging
import os
import sys
import json
from typing import Any

import pandas as pd


sys.path.insert(
    0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
)

from services.kr_market_vcp_service import (
    collect_failed_vcp_rows,
    collect_missing_vcp_ai_rows,
    execute_vcp_failed_ai_reanalysis,
    load_vcp_ai_cache_map,
    merge_vcp_reanalysis_target_rows,
    prepare_vcp_signals_scope,
    resolve_vcp_second_recommendation_key,
)


def test_prepare_vcp_signals_scope_uses_latest_date_when_target_missing():
    signals_df = pd.DataFrame(
        [
            {"ticker": "1", "signal_date": "2026-02-20", "status": "OPEN", "is_vcp": True, "ai_action": "BUY", "ai_reason": "ok"},
            {"ticker": "2", "signal_date": "2026-02-21", "status": "OPEN", "is_vcp": True, "ai_action": "N/A", "ai_reason": "분석 실패"},
        ]
    )

    date_key, scoped = prepare_vcp_signals_scope(signals_df, target_date=None, today="2026-02-21")

    assert date_key == "2026-02-21"
    assert len(scoped) == 1
    assert scoped.iloc[0]["ticker"] == "000002"


def test_collect_failed_vcp_rows_preserves_index_and_count():
    scoped_df = pd.DataFrame(
        [
            {"ticker": "000001", "ai_action": "BUY", "ai_reason": "ok"},
            {"ticker": "000002", "ai_action": "N/A", "ai_reason": "분석 실패"},
            {"ticker": "000003", "ai_action": "HOLD", "ai_reason": "No analysis available."},
        ],
        index=[10, 20, 30],
    )

    def is_failed(row):
        return row.get("ai_action") not in {"BUY", "SELL", "HOLD"} or row.get("ai_reason") in {
            "분석 실패",
            "No analysis available.",
        }

    failed_rows, total_count = collect_failed_vcp_rows(scoped_df, is_failed=is_failed)

    assert total_count == 3
    assert [idx for idx, _ in failed_rows] == [20, 30]
    assert failed_rows[0][1]["ticker"] == "000002"
    assert failed_rows[1][1]["ticker"] == "000003"


def test_collect_missing_vcp_ai_rows_flags_gemini_or_second_missing():
    scoped_df = pd.DataFrame(
        [
            {"ticker": "000001"},
            {"ticker": "000002"},
            {"ticker": "000003"},
        ],
        index=[1, 2, 3],
    )
    ai_data_map = {
        "000001": {
            "gemini_recommendation": {"action": "BUY"},
            "perplexity_recommendation": {"action": "HOLD"},
        },
        "000002": {
            "gemini_recommendation": {"action": "BUY"},
        },
        "000003": {
            "perplexity_recommendation": {"action": "SELL"},
        },
    }

    rows = collect_missing_vcp_ai_rows(
        scoped_df=scoped_df,
        ai_data_map=ai_data_map,
        second_recommendation_key="perplexity_recommendation",
    )

    assert [idx for idx, _ in rows] == [2, 3]


def test_merge_vcp_reanalysis_target_rows_deduplicates_by_index():
    primary = [(10, {"ticker": "000001"})]
    additional = [(10, {"ticker": "000001"}), (20, {"ticker": "000002"})]

    merged = merge_vcp_reanalysis_target_rows(primary, additional)

    assert [idx for idx, _ in merged] == [10, 20]


def test_resolve_vcp_second_recommendation_key_no_longer_maps_perplexity():
    # [VCP-046] 분석기의 두 번째 자리는 perplexity 가 될 수 없다
    assert resolve_vcp_second_recommendation_key("perplexity") == "gpt_recommendation"


def test_resolve_vcp_second_recommendation_key_supports_zai_aliases():
    assert resolve_vcp_second_recommendation_key("zai") == "gpt_recommendation"
    assert resolve_vcp_second_recommendation_key("z.ai") == "gpt_recommendation"


def test_load_vcp_ai_cache_map_reads_existing_cache_files(tmp_path):
    cache_payload = {
        "signal_date": "2026-02-21",
        "signals": [
            {
                "ticker": "005930",
                "gemini_recommendation": {"action": "BUY"},
                "perplexity_recommendation": {"action": "HOLD"},
            },
            {
                "stock_code": "000660",
                "gpt_recommendation": {"action": "SELL"},
            },
        ]
    }
    (tmp_path / "ai_analysis_results.json").write_text(
        json.dumps(cache_payload, ensure_ascii=False),
        encoding="utf-8",
    )
    signals_path = tmp_path / "signals_log.csv"
    signals_path.write_text("ticker,signal_date\n005930,2026-02-21\n", encoding="utf-8")

    cache_exists, ai_map = load_vcp_ai_cache_map(
        target_date="2026-02-21",
        signals_path=str(signals_path),
        logger=logging.getLogger(__name__),
    )

    assert cache_exists is True
    assert isinstance(ai_map["005930"]["gemini_recommendation"], dict)
    assert isinstance(ai_map["005930"]["perplexity_recommendation"], dict)
    assert isinstance(ai_map["000660"]["gpt_recommendation"], dict)


def test_load_vcp_ai_cache_map_uses_injected_json_loader(tmp_path):
    cache_payload = {
        "signal_date": "2026-02-21",
        "signals": [
            {
                "ticker": "005930",
                "gemini_recommendation": {"action": "BUY"},
            }
        ]
    }
    (tmp_path / "ai_analysis_results.json").write_text("{}", encoding="utf-8")
    signals_path = tmp_path / "signals_log.csv"
    signals_path.write_text("ticker,signal_date\n005930,2026-02-21\n", encoding="utf-8")

    loaded_calls: list[tuple[str, dict[str, Any]]] = []

    def _loader(path: str, **kwargs):
        loaded_calls.append((path, dict(kwargs)))
        return cache_payload

    cache_exists, ai_map = load_vcp_ai_cache_map(
        target_date="2026-02-21",
        signals_path=str(signals_path),
        logger=logging.getLogger(__name__),
        load_json_payload_from_path_fn=_loader,
    )

    assert cache_exists is True
    assert loaded_calls
    assert loaded_calls[0][1].get("deep_copy") is False
    assert isinstance(ai_map["005930"]["gemini_recommendation"], dict)


def test_load_vcp_ai_cache_map_applies_ticker_filter(tmp_path):
    cache_payload = {
        "signal_date": "2026-02-21",
        "signals": [
            {
                "ticker": "005930",
                "gemini_recommendation": {"action": "BUY"},
            },
            {
                "ticker": "000660",
                "gemini_recommendation": {"action": "SELL"},
            },
        ]
    }
    (tmp_path / "ai_analysis_results.json").write_text(
        json.dumps(cache_payload, ensure_ascii=False),
        encoding="utf-8",
    )
    signals_path = tmp_path / "signals_log.csv"
    signals_path.write_text("ticker,signal_date\n005930,2026-02-21\n", encoding="utf-8")

    cache_exists, ai_map = load_vcp_ai_cache_map(
        target_date="2026-02-21",
        signals_path=str(signals_path),
        logger=logging.getLogger(__name__),
        ticker_filter={"005930"},
    )

    assert cache_exists is True
    assert "005930" in ai_map
    assert "000660" not in ai_map


def test_load_vcp_ai_cache_map_stops_early_when_required_keys_resolved(tmp_path):
    cache_payload = {
        "signal_date": "2026-02-21",
        "signals": [
            {
                "ticker": "005930",
                "gemini_recommendation": {"action": "BUY"},
                "perplexity_recommendation": {"action": "HOLD"},
            },
            {
                "ticker": "000660",
                "gemini_recommendation": {"action": "SELL"},
                "perplexity_recommendation": {"action": "BUY"},
            },
        ]
    }
    (tmp_path / "ai_analysis_results.json").write_text("{}", encoding="utf-8")
    signals_path = tmp_path / "signals_log.csv"
    signals_path.write_text("ticker,signal_date\n005930,2026-02-21\n", encoding="utf-8")

    call_count = {"count": 0}

    def _loader(_path: str):
        call_count["count"] += 1
        return cache_payload

    cache_exists, ai_map = load_vcp_ai_cache_map(
        target_date="2026-02-21",
        signals_path=str(signals_path),
        logger=logging.getLogger(__name__),
        load_json_payload_from_path_fn=_loader,
        ticker_filter={"005930"},
        required_recommendation_keys={"gemini_recommendation", "perplexity_recommendation"},
    )

    assert cache_exists is True
    assert call_count["count"] == 1
    assert "005930" in ai_map
    assert "000660" not in ai_map


def test_load_vcp_ai_cache_map_ignores_undated_cache_of_other_date(tmp_path):
    # 날짜 없는 파일이 전날 자료면 겹치는 종목을 캐시 있음으로 보고 재분석에서 빼면 안 된다 [VCP-044]
    cache_payload = {
        "signal_date": "2026-02-20",
        "signals": [{"ticker": "005930", "gemini_recommendation": {"action": "BUY"}}],
    }
    for filename in ("ai_analysis_results.json", "kr_ai_analysis.json"):
        (tmp_path / filename).write_text(json.dumps(cache_payload), encoding="utf-8")
    signals_path = tmp_path / "signals_log.csv"
    signals_path.write_text("ticker,signal_date\n005930,2026-02-21\n", encoding="utf-8")

    cache_exists, ai_map = load_vcp_ai_cache_map(
        target_date="2026-02-21",
        signals_path=str(signals_path),
        logger=logging.getLogger(__name__),
    )

    assert cache_exists is False
    assert ai_map == {}


def test_execute_vcp_failed_ai_reanalysis_writes_signals_csv_atomically(monkeypatch, tmp_path):
    signals_df = pd.DataFrame(
        [
            {
                "ticker": "005930",
                "signal_date": "2026-02-21",
                "name": "삼성전자",
                "ai_action": "N/A",
                "ai_reason": "분석 실패",
                "ai_confidence": 0,
                "current_price": 10000,
                "entry_price": 9900,
                "score": 8,
                "vcp_score": 7,
                "contraction_ratio": 10,
                "foreign_5d": 1,
                "inst_5d": 1,
                "foreign_1d": 1,
                "inst_1d": 1,
            }
        ]
    )
    signals_path = tmp_path / "signals_log.csv"
    signals_df.to_csv(signals_path, index=False, encoding="utf-8-sig")

    class _DummyAnalyzer:
        # 재분석 서비스가 캐시 키를 정할 때 읽는 확정값.
        second_provider = "gpt"

        @staticmethod
        def get_available_providers():
            return ["gemini", "gpt"]

        @staticmethod
        async def analyze_batch(_stocks):
            return {
                "005930": {
                    "gemini_recommendation": {
                        "action": "BUY",
                        "confidence": 80,
                        "reason": "재분석 완료",
                    },
                    "gpt_recommendation": {
                        "action": "HOLD",
                        "confidence": 65,
                        "reason": "보조 분석",
                    },
                }
            }

    import engine.vcp_ai_analyzer as vcp_ai_analyzer
    import services.kr_market_vcp_reanalysis_service as reanalysis_service

    monkeypatch.setattr(vcp_ai_analyzer, "get_vcp_analyzer", lambda: _DummyAnalyzer())

    write_calls: dict[str, str] = {}

    def _atomic_write(path: str, content: str, *, invalidate_fn=None):
        del invalidate_fn
        write_calls["path"] = path
        write_calls["content"] = content

    monkeypatch.setattr(reanalysis_service, "atomic_write_text", _atomic_write)

    status_code, payload = execute_vcp_failed_ai_reanalysis(
        target_date="2026-02-21",
        signals_df=signals_df,
        signals_path=str(signals_path),
        update_cache_files=lambda *_args, **_kwargs: 0,
        logger=logging.getLogger(__name__),
    )

    assert status_code == 200
    assert payload["updated_count"] == 1
    content = signals_path.read_text(encoding="utf-8")
    assert content.startswith("\ufeff")
    assert "005930" in content


def test_execute_vcp_failed_ai_reanalysis_preserves_full_csv_columns_with_partial_source(
    monkeypatch,
    tmp_path,
):
    full_signals_df = pd.DataFrame(
        [
            {
                "ticker": "005930",
                "signal_date": "2026-02-21",
                "name": "삼성전자",
                "ai_action": "N/A",
                "ai_reason": "분석 실패",
                "ai_confidence": 0,
                "current_price": 10000,
                "entry_price": 9900,
                "score": 8,
                "vcp_score": 7,
                "contraction_ratio": 10,
                "foreign_5d": 1,
                "inst_5d": 1,
                "foreign_1d": 1,
                "inst_1d": 1,
                "extra_note": "보존필드",
            }
        ]
    )
    partial_signals_df = full_signals_df[
        [
            "ticker",
            "signal_date",
            "name",
            "current_price",
            "entry_price",
            "score",
            "vcp_score",
            "contraction_ratio",
            "foreign_5d",
            "inst_5d",
            "foreign_1d",
            "inst_1d",
            "ai_action",
            "ai_reason",
            "ai_confidence",
        ]
    ].copy()
    signals_path = tmp_path / "signals_log.csv"
    full_signals_df.to_csv(signals_path, index=False, encoding="utf-8-sig")

    class _DummyAnalyzer:
        # 재분석 서비스가 캐시 키를 정할 때 읽는 확정값.
        second_provider = "gpt"

        @staticmethod
        def get_available_providers():
            return ["gemini", "gpt"]

        @staticmethod
        async def analyze_batch(_stocks):
            return {
                "005930": {
                    "gemini_recommendation": {
                        "action": "BUY",
                        "confidence": 80,
                        "reason": "재분석 완료",
                    },
                    "gpt_recommendation": {
                        "action": "HOLD",
                        "confidence": 65,
                        "reason": "보조 분석",
                    },
                }
            }

    import engine.vcp_ai_analyzer as vcp_ai_analyzer
    import services.kr_market_vcp_reanalysis_service as reanalysis_service

    monkeypatch.setattr(vcp_ai_analyzer, "get_vcp_analyzer", lambda: _DummyAnalyzer())

    write_calls = {}

    def _atomic_write(path: str, content: str, *, invalidate_fn=None):
        del invalidate_fn
        write_calls["path"] = path
        write_calls["content"] = content

    loader_calls = []

    def _load_csv_file_for_persist(filename: str):
        loader_calls.append(filename)
        return full_signals_df.copy()

    monkeypatch.setattr(reanalysis_service, "atomic_write_text", _atomic_write)

    status_code, payload = execute_vcp_failed_ai_reanalysis(
        target_date="2026-02-21",
        signals_df=partial_signals_df,
        signals_path=str(signals_path),
        update_cache_files=lambda *_args, **_kwargs: 0,
        logger=logging.getLogger(__name__),
        load_csv_file_for_persist=_load_csv_file_for_persist,
    )

    assert status_code == 200
    assert payload["updated_count"] == 1
    content = signals_path.read_text(encoding="utf-8")
    assert loader_calls and all(name == "signals_log.csv" for name in loader_calls)
    assert "extra_note" in content
    assert "보존필드" in content


def test_execute_vcp_failed_ai_reanalysis_prefers_deep_copy_false_for_persist_loader(
    monkeypatch,
    tmp_path,
):
    full_signals_df = pd.DataFrame(
        [
            {
                "ticker": "005930",
                "signal_date": "2026-02-21",
                "name": "삼성전자",
                "ai_action": "N/A",
                "ai_reason": "분석 실패",
                "ai_confidence": 0,
                "current_price": 10000,
                "entry_price": 9900,
                "score": 8,
                "vcp_score": 7,
                "contraction_ratio": 10,
                "foreign_5d": 1,
                "inst_5d": 1,
                "foreign_1d": 1,
                "inst_1d": 1,
                "extra_note": "보존필드",
            }
        ]
    )
    partial_signals_df = full_signals_df[
        [
            "ticker",
            "signal_date",
            "name",
            "current_price",
            "entry_price",
            "score",
            "vcp_score",
            "contraction_ratio",
            "foreign_5d",
            "inst_5d",
            "foreign_1d",
            "inst_1d",
            "ai_action",
            "ai_reason",
            "ai_confidence",
        ]
    ].copy()
    signals_path = tmp_path / "signals_log.csv"
    full_signals_df.to_csv(signals_path, index=False, encoding="utf-8-sig")

    class _DummyAnalyzer:
        # 재분석 서비스가 캐시 키를 정할 때 읽는 확정값.
        second_provider = "gpt"

        @staticmethod
        def get_available_providers():
            return ["gemini", "gpt"]

        @staticmethod
        async def analyze_batch(_stocks):
            return {
                "005930": {
                    "gemini_recommendation": {
                        "action": "BUY",
                        "confidence": 80,
                        "reason": "재분석 완료",
                    },
                    "gpt_recommendation": {
                        "action": "HOLD",
                        "confidence": 65,
                        "reason": "보조 분석",
                    },
                }
            }

    import engine.vcp_ai_analyzer as vcp_ai_analyzer
    import services.kr_market_vcp_reanalysis_service as reanalysis_service

    monkeypatch.setattr(vcp_ai_analyzer, "get_vcp_analyzer", lambda: _DummyAnalyzer())

    write_calls: dict[str, str] = {}

    def _atomic_write(path: str, content: str, *, invalidate_fn=None):
        del invalidate_fn
        write_calls["path"] = path
        write_calls["content"] = content

    persist_loader_calls: list[tuple[str, dict[str, object]]] = []

    def _load_csv_file_for_persist(filename: str, **kwargs):
        persist_loader_calls.append((filename, dict(kwargs)))
        return full_signals_df.copy()

    monkeypatch.setattr(reanalysis_service, "atomic_write_text", _atomic_write)

    status_code, payload = execute_vcp_failed_ai_reanalysis(
        target_date="2026-02-21",
        signals_df=partial_signals_df,
        signals_path=str(signals_path),
        update_cache_files=lambda *_args, **_kwargs: 0,
        logger=logging.getLogger(__name__),
        load_csv_file_for_persist=_load_csv_file_for_persist,
    )

    assert status_code == 200
    assert payload["updated_count"] == 1
    assert signals_path.is_file()
    assert persist_loader_calls
    assert persist_loader_calls[0][0] == "signals_log.csv"
    assert persist_loader_calls[0][1].get("deep_copy") is False


def test_execute_vcp_failed_ai_reanalysis_force_gemini_skips_cache_load(monkeypatch, tmp_path):
    signals_df = pd.DataFrame(
        [
            {
                "ticker": "005930",
                "signal_date": "2026-02-21",
                "name": "삼성전자",
                "ai_action": "BUY",
                "ai_reason": "기존 분석",
                "ai_confidence": 80,
                "current_price": 10000,
                "entry_price": 9900,
                "score": 8,
                "vcp_score": 7,
                "contraction_ratio": 10,
                "foreign_5d": 1,
                "inst_5d": 1,
                "foreign_1d": 1,
                "inst_1d": 1,
            }
        ]
    )
    signals_path = tmp_path / "signals_log.csv"
    signals_df.to_csv(signals_path, index=False, encoding="utf-8-sig")

    class _DummyAnalyzer:
        # 재분석 서비스가 캐시 키를 정할 때 읽는 확정값.
        second_provider = "gpt"

        @staticmethod
        def get_available_providers():
            return ["gemini", "gpt"]

        @staticmethod
        async def analyze_batch(_stocks):
            return {
                "005930": {
                    "gemini_recommendation": {
                        "action": "SELL",
                        "confidence": 70,
                        "reason": "Gemini 강제 재분석",
                    }
                }
            }

    import engine.vcp_ai_analyzer as vcp_ai_analyzer
    import services.kr_market_vcp_reanalysis_service as reanalysis_service

    monkeypatch.setattr(vcp_ai_analyzer, "get_vcp_analyzer", lambda: _DummyAnalyzer())

    def _must_not_call(*_args, **_kwargs):
        raise AssertionError("force gemini 경로에서 AI 캐시 로드를 호출하면 안됩니다.")

    monkeypatch.setattr(reanalysis_service, "load_vcp_ai_cache_map", _must_not_call)

    status_code, payload = execute_vcp_failed_ai_reanalysis(
        target_date="2026-02-21",
        signals_df=signals_df,
        signals_path=str(signals_path),
        update_cache_files=lambda *_args, **_kwargs: 0,
        logger=logging.getLogger(__name__),
        force_provider="gemini",
    )

    assert status_code == 200
    assert payload["failed_targets"] == 1
    assert payload["updated_count"] == 1


def test_execute_vcp_failed_ai_reanalysis_targets_missing_second_ai(monkeypatch, tmp_path):
    signals_df = pd.DataFrame(
        [
            {
                "ticker": "005930",
                "signal_date": "2026-02-21",
                "name": "삼성전자",
                "ai_action": "BUY",
                "ai_reason": "기존 Gemini 분석 완료",
                "ai_confidence": 80,
                "current_price": 10000,
                "entry_price": 9900,
                "score": 8,
                "vcp_score": 7,
                "contraction_ratio": 10,
                "foreign_5d": 1,
                "inst_5d": 1,
                "foreign_1d": 1,
                "inst_1d": 1,
            }
        ]
    )
    signals_path = tmp_path / "signals_log.csv"
    signals_df.to_csv(signals_path, index=False, encoding="utf-8-sig")

    # second provider(gpt) 추천 누락 상태를 만든다.
    (tmp_path / "ai_analysis_results.json").write_text(
        json.dumps(
            {
                "signal_date": "2026-02-21",
                "signals": [
                    {
                        "ticker": "005930",
                        "gemini_recommendation": {
                            "action": "BUY",
                            "confidence": 80,
                            "reason": "기존 Gemini 분석 완료",
                        }
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    captured_stocks = {"items": []}

    class _DummyAnalyzer:
        # 재분석 서비스가 캐시 키를 정할 때 읽는 확정값.
        second_provider = "gpt"

        @staticmethod
        def get_available_providers():
            return ["gemini", "gpt"]

        @staticmethod
        async def analyze_batch(_stocks):
            captured_stocks["items"] = list(_stocks)
            return {
                "005930": {
                    "gemini_recommendation": {
                        "action": "HOLD",
                        "confidence": 66,
                        "reason": "재분석 갱신",
                    },
                    "gpt_recommendation": {
                        "action": "BUY",
                        "confidence": 71,
                        "reason": "Second AI 갱신",
                    },
                }
            }

    import engine.vcp_ai_analyzer as vcp_ai_analyzer

    monkeypatch.setattr(vcp_ai_analyzer, "get_vcp_analyzer", lambda: _DummyAnalyzer())

    captured = {"called": 0, "ai_results": None}

    def _update_cache_files(_target_date, _updated_recommendations, ai_results=None):
        captured["called"] += 1
        captured["ai_results"] = ai_results
        return 1

    status_code, payload = execute_vcp_failed_ai_reanalysis(
        target_date="2026-02-21",
        signals_df=signals_df,
        signals_path=str(signals_path),
        update_cache_files=_update_cache_files,
        logger=logging.getLogger(__name__),
    )

    assert status_code == 200
    assert payload["failed_targets"] == 1
    assert payload["updated_count"] == 1
    assert payload["cache_files_updated"] == 1
    assert captured["called"] == 0
    stored = json.loads((tmp_path / "ai_analysis_results_20260221.json").read_text())
    assert isinstance(stored["signals"][0]["gpt_recommendation"], dict)
    assert captured_stocks["items"]
    assert captured_stocks["items"][0].get("skip_gemini") is True


def test_collect_missing_vcp_ai_rows_ignores_second_column_when_key_is_none():
    """두 번째 provider 를 실행할 수 없으면 그 열의 공백을 누락으로 세지 않는다.

    채울 수 없는 열을 계속 기다리면 재분석을 부를 때마다 스코프 전체가 대상이 되어
    Gemini 호출이 매번 다시 일어난다.
    """
    scoped_df = pd.DataFrame(
        [{"ticker": "000001"}, {"ticker": "000002"}],
        index=[1, 2],
    )
    ai_data_map = {
        "000001": {"gemini_recommendation": {"action": "BUY"}},
        "000002": {"perplexity_recommendation": {"action": "SELL"}},
    }

    rows = collect_missing_vcp_ai_rows(
        scoped_df=scoped_df,
        ai_data_map=ai_data_map,
        second_recommendation_key=None,
    )

    assert [idx for idx, _ in rows] == [2]


def test_execute_vcp_failed_ai_reanalysis_cache_key_follows_analyzer_fallback(
    monkeypatch, tmp_path
):
    """설정이 perplexity 여도 analyzer 가 GPT 로 확정했으면 캐시 판정도 GPT 를 본다.

    설정값만 읽던 시절에는 폴백이 채운 gpt_recommendation 을 못 보고
    perplexity_recommendation 을 기다려, second_missing 이 항상 참이 되었다. 그러면
    재분석 버튼을 누를 때마다 스코프 안의 전 종목이 Gemini 와 GPT 를 다시 호출한다.
    """
    signals_df = pd.DataFrame(
        [
            {
                "ticker": "005930",
                "signal_date": "2026-02-21",
                "name": "삼성전자",
                "ai_action": "BUY",
                "ai_reason": "기존 분석 완료",
                "ai_confidence": 80,
                "current_price": 10000,
                "entry_price": 9900,
                "score": 8,
                "vcp_score": 7,
                "contraction_ratio": 10,
                "foreign_5d": 1,
                "inst_5d": 1,
                "foreign_1d": 1,
                "inst_1d": 1,
            }
        ]
    )
    signals_path = tmp_path / "signals_log.csv"
    signals_df.to_csv(signals_path, index=False, encoding="utf-8-sig")

    # 폴백이 만든 결과는 gpt_recommendation 에 담긴다. perplexity_recommendation 은 없다.
    (tmp_path / "ai_analysis_results.json").write_text(
        json.dumps(
            {
                "signal_date": "2026-02-21",
                "signals": [
                    {
                        "ticker": "005930",
                        "gemini_recommendation": {
                            "action": "BUY",
                            "confidence": 80,
                            "reason": "기존 Gemini 분석",
                        },
                        "gpt_recommendation": {
                            "action": "HOLD",
                            "confidence": 70,
                            "reason": "폴백으로 실행한 GPT",
                        },
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    called = {"analyze_batch": 0}

    class _DummyAnalyzer:
        # VCP_SECOND_PROVIDER 는 perplexity 이지만 [VCP-046] 이후 GPT 로 확정된 상태.
        second_provider = "gpt"

        @staticmethod
        def get_available_providers():
            return ["gemini", "gpt"]

        @staticmethod
        async def analyze_batch(_stocks):
            called["analyze_batch"] += 1
            return {}

    import engine.vcp_ai_analyzer as vcp_ai_analyzer

    monkeypatch.setattr(vcp_ai_analyzer, "get_vcp_analyzer", lambda: _DummyAnalyzer())
    # [VCP-046] 이후 perplexity 설정도 gpt_recommendation 으로 풀리므로, 이 검사는 캐시 키를
    # app_config 에서 다시 읽는 회귀를 더는 잡지 못한다. 그 회귀는 바로 아래
    # test_execute_vcp_failed_ai_reanalysis_skips_second_column_when_provider_is_unset
    # (분석기 second_provider=None, 설정 기본값 gpt)가 잡는다.
    monkeypatch.setenv("VCP_SECOND_PROVIDER", "perplexity")

    status_code, payload = execute_vcp_failed_ai_reanalysis(
        target_date="2026-02-21",
        signals_df=signals_df,
        signals_path=str(signals_path),
        update_cache_files=lambda *_args, **_kwargs: 0,
        logger=logging.getLogger(__name__),
    )

    assert status_code == 200
    assert payload["failed_targets"] == 0
    assert called["analyze_batch"] == 0


def test_execute_vcp_failed_ai_reanalysis_skips_second_column_when_provider_is_unset(
    monkeypatch, tmp_path
):
    """두 번째 provider 가 없으면 그 열의 공백을 재분석 사유로 삼지 않는다.

    Gemini 가 캐시된 종목은 대상에서 빠지고, Gemini 만 빠진 종목은 대상이 되되
    두 번째 자리를 건너뛰라는 표시를 달고 넘어간다. 채울 수 없는 열을 기다리면 재분석을
    부를 때마다 스코프 전체가 Gemini 를 다시 호출한다.
    """
    signals_df = pd.DataFrame(
        [
            {
                "ticker": "005930",
                "signal_date": "2026-02-21",
                "name": "삼성전자",
                "ai_action": "BUY",
                "ai_reason": "기존 분석 완료",
                "ai_confidence": 80,
                "current_price": 10000,
                "entry_price": 9900,
                "score": 8,
                "vcp_score": 7,
                "contraction_ratio": 10,
                "foreign_5d": 1,
                "inst_5d": 1,
                "foreign_1d": 1,
                "inst_1d": 1,
            },
            {
                "ticker": "000660",
                "signal_date": "2026-02-21",
                "name": "SK하이닉스",
                "ai_action": "BUY",
                "ai_reason": "기존 분석 완료",
                "ai_confidence": 75,
                "current_price": 20000,
                "entry_price": 19800,
                "score": 9,
                "vcp_score": 8,
                "contraction_ratio": 12,
                "foreign_5d": 1,
                "inst_5d": 1,
                "foreign_1d": 1,
                "inst_1d": 1,
            },
        ]
    )
    signals_path = tmp_path / "signals_log.csv"
    signals_df.to_csv(signals_path, index=False, encoding="utf-8-sig")

    # 005930 은 Gemini 가 있고 두 번째 열만 비었다. 000660 은 그 반대다.
    (tmp_path / "ai_analysis_results.json").write_text(
        json.dumps(
            {
                "signal_date": "2026-02-21",
                "signals": [
                    {
                        "ticker": "005930",
                        "gemini_recommendation": {
                            "action": "BUY",
                            "confidence": 80,
                            "reason": "기존 Gemini 분석",
                        },
                    },
                    {
                        "ticker": "000660",
                        "gpt_recommendation": {
                            "action": "HOLD",
                            "confidence": 70,
                            "reason": "예전에 남은 GPT 결과",
                        },
                    },
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    captured_stocks = {"items": []}

    class _DummyAnalyzer:
        # 두 번째 provider 를 실행할 수 없는 구성.
        second_provider = None

        @staticmethod
        def get_available_providers():
            return ["gemini"]

        @staticmethod
        async def analyze_batch(_stocks):
            captured_stocks["items"] = list(_stocks)
            return {
                "000660": {
                    "gemini_recommendation": {
                        "action": "HOLD",
                        "confidence": 60,
                        "reason": "재분석 갱신",
                    }
                }
            }

    import engine.vcp_ai_analyzer as vcp_ai_analyzer

    import services.kr_market_vcp_reanalysis_service as reanalysis_service

    monkeypatch.setattr(vcp_ai_analyzer, "get_vcp_analyzer", lambda: _DummyAnalyzer())
    monkeypatch.setattr(reanalysis_service, "atomic_write_text", lambda *_a, **_k: None)

    status_code, payload = execute_vcp_failed_ai_reanalysis(
        target_date="2026-02-21",
        signals_df=signals_df,
        signals_path=str(signals_path),
        update_cache_files=lambda *_args, **_kwargs: 0,
        logger=logging.getLogger(__name__),
    )

    assert status_code == 200
    # Gemini 가 이미 있는 005930 은 두 번째 열이 비어도 대상이 아니다.
    assert payload["failed_targets"] == 1
    tickers = [str(item.get("ticker", "")).zfill(6) for item in captured_stocks["items"]]
    assert tickers == ["000660"]
    assert captured_stocks["items"][0].get("skip_second") is True


def test_execute_vcp_failed_ai_reanalysis_force_second_reports_unavailable_provider(
    monkeypatch, tmp_path
):
    """두 번째 provider 를 실행할 수 없으면 Second 강제 재분석을 원인과 함께 거절한다.

    get_available_providers 는 클라이언트가 떠 있는지만 본다. 이 가드가 없으면 스코프
    전체가 대상으로 잡힌 뒤 오케스트레이터가 아무것도 실행하지 못해, 사용자에게는 이유를
    알 수 없는 전 종목 실패로 보인다.
    """
    signals_df = pd.DataFrame(
        [
            {
                "ticker": "005930",
                "signal_date": "2026-02-21",
                "name": "삼성전자",
                "ai_action": "BUY",
                "ai_reason": "기존 분석 완료",
                "ai_confidence": 80,
                "current_price": 10000,
                "entry_price": 9900,
                "score": 8,
                "vcp_score": 7,
                "contraction_ratio": 10,
                "foreign_5d": 1,
                "inst_5d": 1,
                "foreign_1d": 1,
                "inst_1d": 1,
            }
        ]
    )
    signals_path = tmp_path / "signals_log.csv"
    signals_df.to_csv(signals_path, index=False, encoding="utf-8-sig")

    called = {"analyze_batch": 0}

    class _DummyAnalyzer:
        # Gemini 만 활성이고 두 번째 자리는 확정되지 않은 상태.
        second_provider = None

        @staticmethod
        def get_available_providers():
            return ["gemini"]

        @staticmethod
        async def analyze_batch(_stocks):
            called["analyze_batch"] += 1
            return {}

    import engine.vcp_ai_analyzer as vcp_ai_analyzer

    monkeypatch.setattr(vcp_ai_analyzer, "get_vcp_analyzer", lambda: _DummyAnalyzer())

    status_code, payload = execute_vcp_failed_ai_reanalysis(
        target_date="2026-02-21",
        signals_df=signals_df,
        signals_path=str(signals_path),
        update_cache_files=lambda *_args, **_kwargs: 0,
        logger=logging.getLogger(__name__),
        force_provider="second",
    )

    assert status_code == 503
    assert "VCP_SECOND_PROVIDER" in payload["message"]
    assert called["analyze_batch"] == 0


def test_execute_vcp_failed_ai_reanalysis_targets_missing_gemini_only(monkeypatch, tmp_path):
    signals_df = pd.DataFrame(
        [
            {
                "ticker": "005930",
                "signal_date": "2026-02-21",
                "name": "삼성전자",
                "ai_action": "BUY",
                "ai_reason": "기존 분석 완료",
                "ai_confidence": 80,
                "current_price": 10000,
                "entry_price": 9900,
                "score": 8,
                "vcp_score": 7,
                "contraction_ratio": 10,
                "foreign_5d": 1,
                "inst_5d": 1,
                "foreign_1d": 1,
                "inst_1d": 1,
            }
        ]
    )
    signals_path = tmp_path / "signals_log.csv"
    signals_df.to_csv(signals_path, index=False, encoding="utf-8-sig")

    # second provider(gpt)는 있고 gemini만 누락된 상태.
    (tmp_path / "ai_analysis_results.json").write_text(
        json.dumps(
            {
                "signal_date": "2026-02-21",
                "signals": [
                    {
                        "ticker": "005930",
                        "gpt_recommendation": {
                            "action": "BUY",
                            "confidence": 72,
                            "reason": "기존 Second 분석",
                        }
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    captured_stocks = {"items": []}

    class _DummyAnalyzer:
        # 재분석 서비스가 캐시 키를 정할 때 읽는 확정값.
        second_provider = "gpt"

        @staticmethod
        def get_available_providers():
            return ["gemini", "gpt"]

        @staticmethod
        async def analyze_batch(_stocks):
            captured_stocks["items"] = list(_stocks)
            return {
                "005930": {
                    "gemini_recommendation": {
                        "action": "HOLD",
                        "confidence": 66,
                        "reason": "Gemini 재분석",
                    },
                }
            }

    import engine.vcp_ai_analyzer as vcp_ai_analyzer

    monkeypatch.setattr(vcp_ai_analyzer, "get_vcp_analyzer", lambda: _DummyAnalyzer())

    status_code, payload = execute_vcp_failed_ai_reanalysis(
        target_date="2026-02-21",
        signals_df=signals_df,
        signals_path=str(signals_path),
        update_cache_files=lambda *_args, **_kwargs: 1,
        logger=logging.getLogger(__name__),
    )

    assert status_code == 200
    assert payload["failed_targets"] == 1
    assert payload["updated_count"] == 1
    assert captured_stocks["items"]
    assert captured_stocks["items"][0].get("skip_second") is True


def test_execute_vcp_failed_ai_reanalysis_force_gemini_reanalyzes_all_scoped_rows(
    monkeypatch,
    tmp_path,
):
    signals_df = pd.DataFrame(
        [
            {
                "ticker": "005930",
                "signal_date": "2026-02-21",
                "name": "삼성전자",
                "ai_action": "BUY",
                "ai_reason": "기존 분석",
                "ai_confidence": 80,
                "current_price": 10000,
                "entry_price": 9900,
                "score": 8,
                "vcp_score": 7,
                "contraction_ratio": 10,
                "foreign_5d": 1,
                "inst_5d": 1,
                "foreign_1d": 1,
                "inst_1d": 1,
            },
            {
                "ticker": "000660",
                "signal_date": "2026-02-21",
                "name": "SK하이닉스",
                "ai_action": "HOLD",
                "ai_reason": "기존 분석",
                "ai_confidence": 60,
                "current_price": 20000,
                "entry_price": 19800,
                "score": 8,
                "vcp_score": 7,
                "contraction_ratio": 10,
                "foreign_5d": 1,
                "inst_5d": 1,
                "foreign_1d": 1,
                "inst_1d": 1,
            },
        ]
    )
    signals_path = tmp_path / "signals_log.csv"
    signals_df.to_csv(signals_path, index=False, encoding="utf-8-sig")

    captured_stocks = {"items": []}

    class _DummyAnalyzer:
        # 재분석 서비스가 캐시 키를 정할 때 읽는 확정값.
        second_provider = "gpt"

        @staticmethod
        def get_available_providers():
            return ["gemini", "gpt"]

        @staticmethod
        async def analyze_batch(_stocks):
            captured_stocks["items"] = list(_stocks)
            return {
                "005930": {
                    "gemini_recommendation": {
                        "action": "SELL",
                        "confidence": 70,
                        "reason": "Gemini 강제 재분석",
                    }
                },
                "000660": {
                    "gemini_recommendation": {
                        "action": "BUY",
                        "confidence": 75,
                        "reason": "Gemini 강제 재분석",
                    }
                },
            }

    import engine.vcp_ai_analyzer as vcp_ai_analyzer

    monkeypatch.setattr(vcp_ai_analyzer, "get_vcp_analyzer", lambda: _DummyAnalyzer())

    status_code, payload = execute_vcp_failed_ai_reanalysis(
        target_date="2026-02-21",
        signals_df=signals_df,
        signals_path=str(signals_path),
        update_cache_files=lambda *_args, **_kwargs: 1,
        logger=logging.getLogger(__name__),
        force_provider="gemini",
    )

    assert status_code == 200
    assert payload["failed_targets"] == 2
    assert payload["updated_count"] == 2
    assert captured_stocks["items"]
    assert all(item.get("skip_second") is True for item in captured_stocks["items"])


def test_execute_vcp_failed_ai_reanalysis_force_second_reanalyzes_all_scoped_rows(
    monkeypatch,
    tmp_path,
):
    signals_df = pd.DataFrame(
        [
            {
                "ticker": "005930",
                "signal_date": "2026-02-21",
                "name": "삼성전자",
                "ai_action": "BUY",
                "ai_reason": "기존 분석",
                "ai_confidence": 80,
                "current_price": 10000,
                "entry_price": 9900,
                "score": 8,
                "vcp_score": 7,
                "contraction_ratio": 10,
                "foreign_5d": 1,
                "inst_5d": 1,
                "foreign_1d": 1,
                "inst_1d": 1,
            }
        ]
    )
    signals_path = tmp_path / "signals_log.csv"
    signals_df.to_csv(signals_path, index=False, encoding="utf-8-sig")

    captured_stocks = {"items": []}

    class _DummyAnalyzer:
        # 재분석 서비스가 캐시 키를 정할 때 읽는 확정값.
        second_provider = "gpt"

        @staticmethod
        def get_available_providers():
            return ["gemini", "gpt"]

        @staticmethod
        async def analyze_batch(_stocks):
            captured_stocks["items"] = list(_stocks)
            return {
                "005930": {
                    "gpt_recommendation": {
                        "action": "HOLD",
                        "confidence": 66,
                        "reason": "Second 강제 재분석",
                    }
                }
            }

    import engine.vcp_ai_analyzer as vcp_ai_analyzer

    monkeypatch.setattr(vcp_ai_analyzer, "get_vcp_analyzer", lambda: _DummyAnalyzer())

    status_code, payload = execute_vcp_failed_ai_reanalysis(
        target_date="2026-02-21",
        signals_df=signals_df,
        signals_path=str(signals_path),
        update_cache_files=lambda *_args, **_kwargs: 1,
        logger=logging.getLogger(__name__),
        force_provider="second",
    )

    assert status_code == 200
    assert payload["failed_targets"] == 1
    assert payload["updated_count"] == 1
    assert payload["still_failed_count"] == 0
    assert captured_stocks["items"]
    assert captured_stocks["items"][0].get("skip_gemini") is True
