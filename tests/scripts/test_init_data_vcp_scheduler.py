#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
init_data 스케줄러 회귀 테스트
"""

import os
import sys
from typing import Dict
import json
import datetime
import types

import pandas as pd
import pytest


sys.path.insert(
    0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
)

from scripts import init_data

_REAL_VALID_PRICE_TICKERS = init_data.valid_price_tickers


@pytest.fixture(autouse=True)
def _all_target_tickers_priced(monkeypatch):
    """수급 테스트 기본값: 모든 종목에 유효 종가가 있다. 종가 판정을 보는 테스트는 실제 함수로 되돌린다."""
    monkeypatch.setattr(init_data, "valid_price_tickers", lambda _prices, expected, _day: set(expected))


class _DummyScreener:
    """create_signals_log 테스트용 스크리너 더미"""

    last_max_stocks: int | None = None

    def __init__(self, target_date=None):
        self.target_date = target_date

    def run_screening(self, max_stocks: int = 600) -> pd.DataFrame:
        self.__class__.last_max_stocks = max_stocks
        return pd.DataFrame(
            [
                {
                    "ticker": "005930",
                    "name": "삼성전자",
                    "score": 65.0,  # B등급 경계
                    "market": "KOSPI",
                    "entry_price": 70000,
                    "contraction_ratio": 0.62,
                    "foreign_net_5d": 123456789,
                    "inst_net_5d": 234567890,
                    "foreign_net_1d": 11111111,
                    "inst_net_1d": 22222222,
                    "vcp_score": 8,
                    "is_vcp": True,
                }
            ]
        )


class _DummyMarketGate:
    """VCP 결과 파일 저장 시 사용되는 MarketGate 더미"""

    def analyze(self) -> Dict:
        return {"status": "중립", "is_gate_open": True}


def test_vcp_latest_records_ai_unavailable_and_input_quality(monkeypatch, tmp_path):
    class FailedAnalyzer:
        async def analyze_batch(self, signals):
            return {}

    (tmp_path / "data").mkdir()
    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr("engine.screener.SmartMoneyScreener", _DummyScreener)
    monkeypatch.setattr("engine.vcp_ai_analyzer.get_vcp_analyzer", lambda: FailedAnalyzer())
    quality = {"trade_date": "2026-02-19", "supply_sources": ["unknown"], "approximate": None}

    assert init_data.create_signals_log("2026-02-19", input_quality=quality) is True
    payload = json.loads((tmp_path / "data" / "vcp_signals_latest.json").read_text())
    assert payload["input_quality"] == quality
    assert payload["ai_summary"] == {"target_count": 1, "signals_with_recommendation": 0}
    assert payload["publication_ai_fingerprints"] == {}


def test_vcp_ai_results_are_not_written_before_publication(monkeypatch, tmp_path):
    from services import result_publication

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr("engine.screener.SmartMoneyScreener", _DummyScreener)

    class Analyzer:
        async def analyze_batch(self, signals):
            return {"005930": {"gemini_recommendation": {
                "action": "HOLD", "confidence": 75, "reason": "실제 분석 경계 합성 응답",
            }}}

    def fail_publication(*args, **kwargs):
        raise OSError("publication unavailable")

    class News:
        def __init__(self, *args):
            pass

        async def get_stock_news(self, *args, **kwargs):
            return []

    monkeypatch.setattr("engine.vcp_ai_analyzer.get_vcp_analyzer", Analyzer)
    monkeypatch.setattr("engine.collectors.EnhancedNewsCollector", News)
    monkeypatch.setattr("pykrx.stock.get_index_ohlcv", lambda *args: pd.DataFrame())
    monkeypatch.setattr(result_publication, "commit_result_files", fail_publication)
    assert init_data.create_signals_log("2026-02-19", run_ai=True) is False
    assert not (data_dir / "ai_analysis_results_20260219.json").exists()
    assert not (data_dir / "kr_ai_analysis_20260219.json").exists()
    assert not (data_dir / "vcp_signals_latest.json").exists()


class _FailingScreener:
    """VCP 분석 예외 상황 재현용 스크리너"""

    def __init__(self, target_date=None):
        self.target_date = target_date

    def run_screening(self, max_stocks: int = 600) -> pd.DataFrame:
        raise RuntimeError("forced failure")


class _VcpGateScreener:
    """VCP 게이트 테스트용 스크리너"""

    def __init__(self, target_date=None):
        self.target_date = target_date

    def run_screening(self, max_stocks: int = 600) -> pd.DataFrame:
        _ = max_stocks
        return pd.DataFrame(
            [
                {
                    "ticker": "005930",
                    "name": "삼성전자",
                    "score": 80.0,
                    "market": "KOSPI",
                    "entry_price": 70000,
                    "contraction_ratio": 0.95,
                    "foreign_net_5d": 100,
                    "inst_net_5d": 200,
                    "foreign_net_1d": 10,
                    "inst_net_1d": 20,
                    "vcp_score": 4,
                    "is_vcp": False,
                },
                {
                    "ticker": "000660",
                    "name": "SK하이닉스",
                    "score": 81.0,
                    "market": "KOSPI",
                    "entry_price": 120000,
                    "contraction_ratio": 0.68,
                    "foreign_net_5d": 110,
                    "inst_net_5d": 210,
                    "foreign_net_1d": 11,
                    "inst_net_1d": 21,
                    "vcp_score": 6,
                    "is_vcp": False,
                },
                {
                    "ticker": "035420",
                    "name": "NAVER",
                    "score": 82.0,
                    "market": "KOSPI",
                    "entry_price": 180000,
                    "contraction_ratio": 0.72,
                    "foreign_net_5d": 120,
                    "inst_net_5d": 220,
                    "foreign_net_1d": 12,
                    "inst_net_1d": 22,
                    "vcp_score": 1,
                    "is_vcp": True,
                },
            ]
        )


class _DummyMessenger:
    """알림 호출 여부 검증용 Messenger 더미"""

    instances = []

    def __init__(self):
        self.sent_results = []
        self.sent_custom_messages = []
        self.__class__.instances.append(self)

    def send_screener_result(self, result) -> None:
        self.sent_results.append(result)

    def send_custom_message(self, title: str, message: str, channels=None) -> None:
        self.sent_custom_messages.append(
            {"title": title, "message": message, "channels": channels}
        )


class _EmptyScreener:
    def __init__(self, target_date=None):
        self.target_date = target_date

    def run_screening(self, max_stocks: int = 600) -> pd.DataFrame:
        _ = max_stocks
        return pd.DataFrame()


def test_create_signals_log_persists_detected_signal(monkeypatch, tmp_path):
    """VCP 결과 1건이 감지되면 signals_log.csv에 실제로 저장되어야 한다."""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr("engine.screener.SmartMoneyScreener", _DummyScreener)
    monkeypatch.setattr("engine.market_gate.MarketGate", _DummyMarketGate)

    result = init_data.create_signals_log(target_date="2026-02-19", run_ai=False)

    assert result is True

    output_path = data_dir / "signals_log.csv"
    assert output_path.exists()

    df = pd.read_csv(output_path, dtype={"ticker": str})
    assert len(df) == 1
    assert df.iloc[0]["ticker"] == "005930"
    assert df.iloc[0]["grade"] == "B"
    assert df.iloc[0]["foreign_1d"] == 11_111_111
    assert df.iloc[0]["inst_1d"] == 22_222_222
    # [VCP-050] 결측이 없으면 5일 값은 정수 표기 그대로다(기존 행이 `123.0` 으로 바뀌지 않게)
    assert ",123456789,234567890," in output_path.read_text(encoding="utf-8-sig")


class _MissingSupplyScreener(_DummyScreener):
    """[VCP-050] 수급 결측 종목(None)과 실제 순매수 0 종목을 함께 돌려준다."""

    def run_screening(self, max_stocks: int = 600) -> pd.DataFrame:
        base = super().run_screening(max_stocks).iloc[0].to_dict()
        missing = {**base, "foreign_net_5d": None, "inst_net_5d": None, "foreign_net_1d": None, "inst_net_1d": None}
        zero = {**base, "ticker": "000660", "foreign_net_5d": 0, "inst_net_5d": 0}
        return pd.DataFrame([missing, zero])


def test_create_signals_log_keeps_missing_supply_blank(monkeypatch, tmp_path):
    """[VCP-050] 결측은 빈 칸, 실제 0 은 0 으로 저장한다. 예전에는 둘 다 0 이었다."""
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr("engine.screener.SmartMoneyScreener", _MissingSupplyScreener)
    monkeypatch.setattr("engine.market_gate.MarketGate", _DummyMarketGate)

    assert init_data.create_signals_log(target_date="2026-02-19", run_ai=False) is True

    df = pd.read_csv(tmp_path / "data" / "signals_log.csv", dtype={"ticker": str}).set_index("ticker")
    assert df.loc["005930", ["foreign_5d", "inst_5d", "foreign_1d", "inst_1d"]].isna().all()
    assert df.loc["000660", "foreign_5d"] == 0
    assert df.loc["000660", "inst_5d"] == 0


def test_create_signals_log_passes_max_stocks(monkeypatch, tmp_path):
    """create_signals_log의 max_stocks 인자가 screener.run_screening으로 전달되어야 한다."""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    _DummyScreener.last_max_stocks = None

    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr("engine.screener.SmartMoneyScreener", _DummyScreener)
    monkeypatch.setattr("engine.market_gate.MarketGate", _DummyMarketGate)

    result = init_data.create_signals_log(target_date="2026-02-19", run_ai=False, max_stocks=123)

    assert result is True
    assert _DummyScreener.last_max_stocks == 123


def test_send_jongga_notification_sends_message_when_no_signals(monkeypatch, tmp_path):
    """신호가 0건이어도 실행 결과 메시지는 발송되어야 한다."""
    _DummyMessenger.instances = []

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    payload = {
        "date": "2026-02-19",
        "signals": [],
        "by_grade": {"S": 0, "A": 0, "B": 0, "C": 0, "D": 0},
        "by_market": {},
    }
    with open(data_dir / "jongga_v2_latest.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)

    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr("engine.messenger.Messenger", _DummyMessenger)

    init_data.send_jongga_notification()

    assert _DummyMessenger.instances, "Messenger 인스턴스가 생성되어야 합니다."
    messenger = _DummyMessenger.instances[-1]
    assert len(messenger.sent_custom_messages) == 1
    assert "신호 없음" in messenger.sent_custom_messages[0]["title"]


def test_send_jongga_notification_skips_duplicate_payload(monkeypatch, tmp_path):
    """동일 종가베팅 결과 payload는 스케줄러가 재호출되어도 한 번만 발송되어야 한다."""
    _DummyMessenger.instances = []

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    payload = {
        "date": "2026-02-19",
        "signals": [],
        "by_grade": {"S": 0, "A": 0, "B": 0, "C": 0, "D": 0},
        "by_market": {},
    }
    with open(data_dir / "jongga_v2_latest.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)

    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr("engine.messenger.Messenger", _DummyMessenger)

    init_data.send_jongga_notification()
    init_data.send_jongga_notification()

    sent_messages = [
        message
        for messenger in _DummyMessenger.instances
        for message in messenger.sent_custom_messages
    ]
    assert len(sent_messages) == 1


def test_send_jongga_notification_skips_duplicate_signal_payload(monkeypatch, tmp_path):
    """신호가 있는 동일 종가베팅 결과도 한 번만 send_screener_result로 전달되어야 한다."""
    _DummyMessenger.instances = []

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    payload = {
        "date": "2026-02-19",
        "signals": [
            {
                "stock_code": "005930",
                "stock_name": "삼성전자",
                "market": "KOSPI",
                "sector": "반도체",
                "signal_date": "2026-02-19",
                "grade": "S",
                "status": "PENDING",
                "score": {"total": 92, "volume": 20, "chart": 18},
                "checklist": {"has_news": True, "supply_positive": True},
                "current_price": 70000,
                "entry_price": 70500,
                "stop_price": 68000,
                "target_price": 76000,
                "trading_value": 1_200_000_000_000,
                "change_pct": 8.2,
                "volume_ratio": 4.1,
                "created_at": "2026-02-19T16:10:00",
            }
        ],
        "by_grade": {"S": 1},
        "by_market": {"KOSPI": 1},
    }
    with open(data_dir / "jongga_v2_latest.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)

    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr("engine.messenger.Messenger", _DummyMessenger)

    init_data.send_jongga_notification()
    init_data.send_jongga_notification()

    sent_results = [
        result
        for messenger in _DummyMessenger.instances
        for result in messenger.sent_results
    ]
    assert len(sent_results) == 1
    assert sent_results[0].signals[0].stock_code == "005930"


def test_send_jongga_notification_skips_changed_signal_payload_same_date(monkeypatch, tmp_path):
    """같은 기준일 결과가 재생성되어 가격/점수가 바뀌어도 메일은 한 번만 발송되어야 한다."""
    _DummyMessenger.instances = []

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    def _write_payload(current_price: int, score_total: int) -> None:
        payload = {
            "date": "2026-05-26",
            "signals": [
                {
                    "stock_code": "005930",
                    "stock_name": "삼성전자",
                    "market": "KOSPI",
                    "sector": "반도체",
                    "signal_date": "2026-05-26",
                    "grade": "S",
                    "status": "PENDING",
                    "score": {"total": score_total, "volume": 20, "chart": 18},
                    "checklist": {"has_news": True, "supply_positive": True},
                    "current_price": current_price,
                    "entry_price": current_price + 500,
                    "stop_price": current_price - 2000,
                    "target_price": current_price + 6000,
                    "trading_value": 1_200_000_000_000,
                    "change_pct": 8.2,
                    "volume_ratio": 4.1,
                    "created_at": "2026-05-26T17:07:00",
                }
            ],
            "by_grade": {"S": 1},
            "by_market": {"KOSPI": 1},
        }
        with open(data_dir / "jongga_v2_latest.json", "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)

    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr("engine.messenger.Messenger", _DummyMessenger)

    _write_payload(current_price=70000, score_total=92)
    init_data.send_jongga_notification()
    _write_payload(current_price=70100, score_total=93)
    init_data.send_jongga_notification()

    sent_results = [
        result
        for messenger in _DummyMessenger.instances
        for result in messenger.sent_results
    ]
    assert len(sent_results) == 1
    assert sent_results[0].signals[0].current_price == 70000


def test_create_signals_log_returns_false_on_exception(monkeypatch, tmp_path):
    """VCP 내부 예외 시 create_signals_log은 실패(False)를 반환해야 한다."""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr("engine.screener.SmartMoneyScreener", _FailingScreener)

    result = init_data.create_signals_log(target_date="2026-02-19", run_ai=False)

    assert result is False


def test_create_signals_log_keeps_existing_log_on_exception(monkeypatch, tmp_path):
    """[VCP-028] 예외로 끝나도 그동안 쌓인 signals_log.csv 는 그대로 남아야 한다."""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    seeded = pd.DataFrame(
        [
            {"ticker": "005930", "signal_date": "2026-09-19", "status": "OPEN", "score": 80, "is_vcp": True},
            {"ticker": "000660", "signal_date": "2026-09-21", "status": "OPEN", "score": 81, "is_vcp": True},
        ]
    )
    seeded.to_csv(data_dir / "signals_log.csv", index=False)

    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr("engine.screener.SmartMoneyScreener", _FailingScreener)

    result = init_data.create_signals_log(target_date="2026-09-22", run_ai=False)

    assert result is False
    log_df = pd.read_csv(data_dir / "signals_log.csv", dtype={"ticker": str})
    assert log_df["signal_date"].tolist() == ["2026-09-19", "2026-09-21"]
    assert log_df.columns.tolist() == seeded.columns.tolist()


def test_create_signals_log_creates_full_column_log_on_exception_without_file(monkeypatch, tmp_path):
    """[VCP-028] 파일이 없을 때의 빈 로그는 정상 갈래와 같은 열 목록이어야 한다."""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr("engine.screener.SmartMoneyScreener", _FailingScreener)

    result = init_data.create_signals_log(target_date="2026-09-22", run_ai=False)

    assert result is False
    log_df = pd.read_csv(data_dir / "signals_log.csv")
    assert log_df.empty
    assert len(log_df.columns) == 23
    assert {"is_vcp", "vcp_score", "hold_days"} <= set(log_df.columns)


def test_create_signals_log_persists_only_vcp_screening_results(monkeypatch, tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr("engine.screener.SmartMoneyScreener", _VcpGateScreener)
    monkeypatch.setattr("engine.market_gate.MarketGate", _DummyMarketGate)

    result = init_data.create_signals_log(target_date="2026-03-04", run_ai=False)

    assert result is True

    df = pd.read_csv(data_dir / "signals_log.csv", dtype={"ticker": str})
    tickers = set(df["ticker"].astype(str).str.zfill(6).tolist())
    assert "005930" not in tickers
    assert "000660" not in tickers
    assert "035420" in tickers


def test_create_signals_log_writes_latest_metadata_when_no_signals(monkeypatch, tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(
        [
            {"ticker": "005930", "signal_date": "2026-03-05", "score": 80},
            {"ticker": "000660", "signal_date": "2026-03-06", "score": 81},
        ]
    ).to_csv(data_dir / "signals_log.csv", index=False)

    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr("engine.screener.SmartMoneyScreener", _EmptyScreener)
    monkeypatch.setattr("engine.market_gate.MarketGate", _DummyMarketGate)

    result = init_data.create_signals_log(target_date="2026-03-06", run_ai=False)

    assert result is True

    latest_payload = json.loads((data_dir / "vcp_signals_latest.json").read_text(encoding="utf-8"))
    assert latest_payload["date"] == "2026-03-06"
    assert latest_payload["signals"] == []
    assert latest_payload["total_candidates"] == 0

    log_df = pd.read_csv(data_dir / "signals_log.csv", dtype={"ticker": str})
    assert log_df["signal_date"].tolist() == ["2026-03-05"]


def test_vcp_keeps_invalid_latest_when_backfill_cannot_resolve_date(monkeypatch, tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    latest = data_dir / "vcp_signals_latest.json"
    csv_path = data_dir / "signals_log.csv"
    latest.write_bytes(b'{"date": "2026-12-01", "signals":')
    csv_path.write_text("ticker,signal_date,score\n", encoding="utf-8")
    before = (latest.read_bytes(), csv_path.read_bytes())
    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr("engine.screener.SmartMoneyScreener", _EmptyScreener)

    assert init_data.create_signals_log(target_date="2026-11-30", run_ai=False) is False
    assert (latest.read_bytes(), csv_path.read_bytes()) == before


def test_vcp_keeps_previous_group_when_latest_staging_fails(monkeypatch, tmp_path):
    from services import result_publication

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    latest_path = data_dir / "vcp_signals_latest.json"
    signals_path = data_dir / "signals_log.csv"
    previous = '{"date": "2026-03-05", "signals": []}'
    latest_path.write_text(previous, encoding="utf-8")
    original_csv = "ticker,signal_date,score\n"
    signals_path.write_text(original_csv, encoding="utf-8")
    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr("engine.screener.SmartMoneyScreener", _EmptyScreener)

    original_write = result_publication._write_durable

    def fail_latest(path, content):
        if path.name == "1":
            raise OSError("latest staging failed")
        original_write(path, content)

    monkeypatch.setattr(result_publication, "_write_durable", fail_latest)
    assert init_data.create_signals_log(target_date="2026-03-06", run_ai=False) is False

    with result_publication.result_publication_lock(data_dir):
        assert not (data_dir / ".result-publication.pending").exists()
        assert latest_path.read_text(encoding="utf-8") == previous
        assert signals_path.read_text(encoding="utf-8") == original_csv


def test_create_signals_log_returns_false_when_latest_replace_fails(monkeypatch, tmp_path):
    # 최신 파일 교체가 실패하면 기존 파일이 남고 False 로 끝난다.
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    latest_path = data_dir / "vcp_signals_latest.json"
    previous = '{"date": "2026-02-18", "signals": []}'
    latest_path.write_text(previous, encoding="utf-8")
    real_replace = os.replace

    def _failing_replace(src, dst):
        if str(dst).endswith("vcp_signals_latest.json"):
            raise OSError("forced replace failure")
        real_replace(src, dst)

    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr("engine.screener.SmartMoneyScreener", _DummyScreener)
    monkeypatch.setattr("engine.market_gate.MarketGate", _DummyMarketGate)
    monkeypatch.setattr("services.kr_market_data_cache_core.os.replace", _failing_replace)

    assert init_data.create_signals_log(target_date="2026-02-19", run_ai=False) is False
    assert latest_path.read_text(encoding="utf-8") == previous
    assert [p.name for p in data_dir.iterdir() if p.name.startswith("vcp_signals_latest.json.")] == [
        "vcp_signals_latest.json.lock",
    ]


def test_failed_first_vcp_run_does_not_publish_zero_signals(monkeypatch, tmp_path):
    (tmp_path / "data").mkdir()

    class FailedScreener:
        def __init__(self, **kwargs):
            raise RuntimeError("unavailable input")

    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr("engine.screener.SmartMoneyScreener", FailedScreener)
    assert init_data.create_signals_log(target_date="2026-11-30", run_ai=False) is False
    assert not (tmp_path / "data" / "vcp_signals_latest.json").exists()


def test_should_abort_daily_pykrx_bulk_fetch_detects_known_error_signature():
    known_error = KeyError(
        "None of [Index(['시가', '고가', '저가', '종가'], dtype='object')] are in the [columns]"
    )
    unknown_error = RuntimeError("temporary failure")

    assert init_data._should_abort_daily_pykrx_bulk_fetch(known_error) is True
    assert init_data._should_abort_daily_pykrx_bulk_fetch(unknown_error) is False


def test_create_daily_prices_switches_to_yfinance_on_known_pykrx_error(monkeypatch, tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr(
        init_data,
        "get_last_trading_date",
        lambda reference_date=None: ("20260304", datetime.datetime(2026, 3, 4)),
    )

    class _FailingStock:
        @staticmethod
        def get_market_ohlcv(*_args, **_kwargs):
            raise KeyError(
                "None of [Index(['시가', '고가', '저가', '종가'], dtype='object')] are in the [columns]"
            )

    fake_pykrx = types.ModuleType("pykrx")
    fake_pykrx.stock = _FailingStock
    monkeypatch.setitem(sys.modules, "pykrx", fake_pykrx)

    logs: list[tuple[str, str]] = []
    monkeypatch.setattr(init_data, "log", lambda message, level="INFO": logs.append((level, str(message))))

    fallback_calls = {"count": 0}

    def _fake_fallback(*_args, **_kwargs):
        fallback_calls["count"] += 1
        return True

    monkeypatch.setattr(init_data, "fetch_prices_yfinance", _fake_fallback)

    result = init_data.create_daily_prices(target_date="2026-03-04", force=True, lookback_days=1)

    assert result is True
    assert fallback_calls["count"] == 1
    assert any("대체 공급자로 전환" in message for _, message in logs)
    assert not any("날짜별 수집 실패" in message for _, message in logs)


def _krx_ohlcv_frame(rows: Dict[str, tuple]) -> pd.DataFrame:
    """pykrx get_market_ohlcv(date, market="ALL") 모양. rows: {티커: (시가, 고가, 저가, 종가)}"""
    records = [
        {"시가": o, "고가": h, "저가": lo, "종가": c, "거래량": 100 if c else 0, "거래대금": c * 100}
        for o, h, lo, c in rows.values()
    ]
    return pd.DataFrame(records, index=pd.Index(list(rows), name="티커"))


def _run_daily_prices_with_fake_krx(monkeypatch, tmp_path, target, frames, existing_rows, on_fetch=None):
    """기존 파일과 날짜별 가짜 pykrx 응답으로 create_daily_prices 를 돌린다."""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    file_path = data_dir / "daily_prices.csv"
    pd.DataFrame(
        existing_rows,
        columns=["date", "ticker", "open", "high", "low", "close", "volume", "trading_value"],
    ).to_csv(file_path, index=False)

    target_dt = datetime.datetime.strptime(target, "%Y-%m-%d")
    monkeypatch.setattr(init_data.shared_state, "STOP_REQUESTED", False)
    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr(
        init_data,
        "get_last_trading_date",
        lambda reference_date=None: (target_dt.strftime("%Y%m%d"), target_dt),
    )

    class _FakeStock:
        @staticmethod
        def get_market_ohlcv(date_str, *_args, **_kwargs):
            if on_fetch:
                on_fetch(date_str)
            return frames.get(date_str, pd.DataFrame())

    fake_pykrx = types.ModuleType("pykrx")
    fake_pykrx.stock = _FakeStock
    monkeypatch.setitem(sys.modules, "pykrx", fake_pykrx)
    monkeypatch.setattr(init_data, "log", lambda message, level="INFO": None)

    fallback_calls = {"count": 0}

    def _fake_fallback(*_args, **_kwargs):
        fallback_calls["count"] += 1
        return True

    monkeypatch.setattr(init_data, "fetch_prices_yfinance", _fake_fallback)

    result = init_data.create_daily_prices(target_date=target)
    saved = pd.read_csv(file_path, dtype={"ticker": str})
    return result, fallback_calls["count"], saved


_ZERO_DAY = {"000001": (0, 0, 0, 0), "000002": (0, 0, 0, 0)}


def test_create_daily_prices_skips_holiday_zero_close_but_keeps_suspended_ticker(monkeypatch, tmp_path):
    frames = {
        "20260922": _krx_ohlcv_frame(
            {"000001": (100, 110, 90, 105), "000002": (0, 0, 0, 1000), "000003": (0, 0, 0, 0)}
        ),
        "20260923": _krx_ohlcv_frame(_ZERO_DAY),
    }
    existing = [["2026-09-21", "000001", 100, 110, 90, 100, 100, 10000]]

    result, fallbacks, saved = _run_daily_prices_with_fake_krx(
        monkeypatch, tmp_path, "2026-09-23", frames, existing
    )

    assert result is True
    assert fallbacks == 0
    assert sorted(saved["date"].unique()) == ["2026-09-21", "2026-09-22"]
    day = saved[saved["date"] == "2026-09-22"].set_index("ticker")
    assert sorted(day.index) == ["000001", "000002", "000003"]
    assert day.loc["000003", "close"] == 0


def test_create_daily_prices_holiday_only_range_does_not_fall_back(monkeypatch, tmp_path):
    existing = [
        ["2026-09-23", "000001", 100, 110, 90, 105, 100, 10500],
        ["2026-09-23", "000002", 50, 55, 45, 52, 100, 5200],
    ]

    result, fallbacks, saved = _run_daily_prices_with_fake_krx(
        monkeypatch, tmp_path, "2026-09-24", {"20260924": _krx_ohlcv_frame(_ZERO_DAY)}, existing
    )

    assert result is True
    assert fallbacks == 0
    # 직전 거래일 행이 그대로 남고 휴장일 행은 생기지 않는다
    assert saved["date"].tolist() == ["2026-09-23", "2026-09-23"]
    assert saved["close"].tolist() == [105, 52]


def test_create_daily_prices_uses_fallback_when_only_earlier_bars_arrive(monkeypatch, tmp_path):
    existing = [["2026-09-21", "000001", 100, 110, 90, 100, 100, 10000]]
    frames = {
        "20260922": _krx_ohlcv_frame({"000001": (100, 110, 90, 105)}),
    }
    result, fallbacks, saved = _run_daily_prices_with_fake_krx(
        monkeypatch, tmp_path, "2026-09-23", frames, existing
    )

    assert result is True
    assert fallbacks == 1
    assert sorted(saved["date"].unique()) == ["2026-09-21", "2026-09-22"]


def test_create_daily_prices_falls_back_when_holiday_mixes_with_empty_day(monkeypatch, tmp_path):
    existing = [["2026-09-22", "000001", 100, 110, 90, 105, 100, 10500]]
    frames = {"20260923": pd.DataFrame(), "20260924": _krx_ohlcv_frame(_ZERO_DAY)}

    result, fallbacks, _ = _run_daily_prices_with_fake_krx(
        monkeypatch, tmp_path, "2026-09-24", frames, existing
    )

    assert result is True
    assert fallbacks == 1


def test_create_daily_prices_falls_back_when_stopped_after_holiday(monkeypatch, tmp_path):
    # 휴장일 하나를 처리한 뒤 중단되면 뒤 평일을 보지 못했으므로 폴백 생략 대상이 아니다
    monkeypatch.setattr(init_data.shared_state, "STOP_REQUESTED", False)
    existing = [["2026-09-22", "000001", 100, 110, 90, 105, 100, 10500]]

    def _stop(_date_str):
        init_data.shared_state.STOP_REQUESTED = True

    _, fallbacks, _ = _run_daily_prices_with_fake_krx(
        monkeypatch, tmp_path, "2026-09-24", {"20260923": _krx_ohlcv_frame(_ZERO_DAY)}, existing, on_fetch=_stop
    )

    assert fallbacks == 1


def test_create_daily_prices_drops_stored_holiday_rows_on_next_save(monkeypatch, tmp_path):
    existing = [
        ["2026-09-21", "000001", 100, 110, 90, 100, 100, 10000],
        ["2026-09-22", "000001", 0, 0, 0, 0, 0, 0],
        ["2026-09-22", "000002", 0, 0, 0, 0, 0, 0],
    ]
    frames = {
        "20260922": _krx_ohlcv_frame(_ZERO_DAY),
        "20260923": _krx_ohlcv_frame({"000001": (100, 110, 90, 105), "000002": (50, 55, 45, 52)}),
    }
    fetched: list[str] = []

    result, fallbacks, saved = _run_daily_prices_with_fake_krx(
        monkeypatch, tmp_path, "2026-09-23", frames, existing, on_fetch=fetched.append
    )

    assert result is True
    assert fallbacks == 0
    assert sorted(saved["date"].unique()) == ["2026-09-21", "2026-09-23"]
    # 0원 날짜를 빼면 마지막 저장일이 09-21 로 돌아가 09-22 를 다시 조회한다.
    # [INFRA-132] 마지막 저장일(09-21)도 확정값으로 다시 받는다
    assert fetched == ["20260921", "20260922", "20260923"]


def test_create_daily_prices_handles_file_with_only_holiday_rows(monkeypatch, tmp_path):
    existing = [["2026-09-22", "000001", 0, 0, 0, 0, 0, 0]]
    fetched: list[str] = []
    frames = {"20260923": _krx_ohlcv_frame({"000001": (100, 110, 90, 105)})}

    result, fallbacks, saved = _run_daily_prices_with_fake_krx(
        monkeypatch, tmp_path, "2026-09-23", frames, existing, on_fetch=fetched.append
    )

    assert result is True
    assert fallbacks == 0
    assert saved["date"].tolist() == ["2026-09-23"]
    assert len(fetched) > 2  # 기존 자료가 없으므로 기본 90일 구간을 돈다


def test_create_daily_prices_keeps_rows_saved_by_overlapping_run(monkeypatch, tmp_path):
    # 수집하는 사이 다른 실행(스케줄러·Refresh VCP)이 저장한 행을 덮어 지우지 않는다([INFRA-091])
    existing = [["2026-09-21", "000001", 100, 110, 90, 100, 100, 10000]]
    frames = {"20260922": _krx_ohlcv_frame({"000001": (100, 110, 90, 105)})}
    file_path = tmp_path / "data" / "daily_prices.csv"

    def _other_run_saves(_date_str):
        other = pd.read_csv(file_path, dtype={"ticker": str})
        other.loc[len(other)] = ["2026-09-21", "000009", 10, 11, 9, 10, 1, 10]
        other.to_csv(file_path, index=False)

    result, _, saved = _run_daily_prices_with_fake_krx(
        monkeypatch, tmp_path, "2026-09-22", frames, existing, on_fetch=_other_run_saves
    )

    assert result is True
    assert sorted(zip(saved["date"], saved["ticker"])) == [
        ("2026-09-21", "000001"),
        ("2026-09-21", "000009"),
        ("2026-09-22", "000001"),
    ]


def test_create_daily_prices_keeps_existing_file_when_save_fails(monkeypatch, tmp_path):
    # 저장 도중 디스크 오류가 나도 기존 파일은 잘리지 않고 그대로 남는다([INFRA-091])
    existing = [["2026-09-21", "000001", 100, 110, 90, 100, 100, 10000]]
    frames = {"20260922": _krx_ohlcv_frame({"000001": (100, 110, 90, 105)})}
    file_path = tmp_path / "data" / "daily_prices.csv"
    before: dict[str, bytes] = {}

    def _disk_full(_fd):
        raise OSError(28, "No space left on device")

    def _capture(_date_str):
        before["bytes"] = file_path.read_bytes()
        monkeypatch.setattr(init_data.os, "fsync", _disk_full)

    result, fallbacks, _ = _run_daily_prices_with_fake_krx(
        monkeypatch, tmp_path, "2026-09-22", frames, existing, on_fetch=_capture
    )

    assert result is False
    assert fallbacks == 0  # 저장 실패를 yfinance 재수집으로 넘기지 않는다
    assert file_path.read_bytes() == before["bytes"]
    leftovers = [p.name for p in file_path.parent.iterdir() if p.name.startswith("daily_prices.csv.")]
    assert leftovers in ([], ["daily_prices.csv.lock"])


def test_all_zero_close_dates_handles_missing_columns():
    assert init_data._all_zero_close_dates(pd.DataFrame()) == []
    assert init_data._all_zero_close_dates(pd.DataFrame({"date": ["2026-09-22"], "open": [0]})) == []
    mixed = pd.DataFrame({"date": ["2026-09-22", "2026-09-22", "2026-09-23"], "close": [0, "x", 5]})
    assert init_data._all_zero_close_dates(mixed) == ["2026-09-22"]


def test_create_daily_prices_refetches_the_last_stored_day_and_the_target(monkeypatch, tmp_path):
    """[INFRA-132] 2026-12-02 재현. 16:03 에 받은 당일 행이 있으면 17:00 실행이 「이미 최신」으로 끝나 그 시각의 값이
    그대로 남았다. 저장된 마지막 거래일부터 다시 받아 새 값으로 바꾼다."""
    fetched = []
    stale_then_final = {"20261130": _krx_ohlcv_frame({"005930": (197300, 202500, 192100, 192500)})}
    existing = [["2026-11-27", "005930", 1, 1, 1, 193200, 1, 1],
                ["2026-11-30", "005930", 197300, 202500, 193100, 195500, 15896735, 3133012499850]]

    result, fallbacks, saved = _run_daily_prices_with_fake_krx(
        monkeypatch, tmp_path, "2026-11-30", stale_then_final, existing, on_fetch=fetched.append)

    assert result is True and fallbacks == 0
    assert fetched == ["20261130"]
    assert saved.set_index("date")["close"].to_dict() == {"2026-11-27": 193200, "2026-11-30": 192500}

    fetched.clear()
    frames = {"20261130": _krx_ohlcv_frame({"005930": (1, 1, 1, 192500)}),
              "20261201": _krx_ohlcv_frame({"005930": (1, 1, 1, 190000)})}
    result, fallbacks, saved = _run_daily_prices_with_fake_krx(
        monkeypatch, tmp_path, "2026-12-01", frames, existing, on_fetch=fetched.append)

    assert result is True and fallbacks == 0
    assert fetched == ["20261130", "20261201"]
    assert saved.set_index("date")["close"].to_dict() == {
        "2026-11-27": 193200, "2026-11-30": 192500, "2026-12-01": 190000}


def test_create_daily_prices_keeps_a_stored_past_target_when_krx_gives_nothing(monkeypatch, tmp_path):
    """[INFRA-132] 지난 기준일의 시세가 저장돼 있으면 KRX 가 막혀 있어도 대체 수집(종목별 약 2,000건)을 돌리지 않는다."""
    existing = [["2026-09-22", "000001", 100, 110, 90, 105, 100, 10500]]

    result, fallbacks, saved = _run_daily_prices_with_fake_krx(monkeypatch, tmp_path, "2026-09-22", {}, existing)

    assert result is True and fallbacks == 0
    assert saved["close"].tolist() == [105]


def test_create_daily_prices_replaces_stored_same_day_rows_through_the_fallback(monkeypatch, tmp_path):
    """[INFRA-132] 오늘 저장된 행은 받은 시각의 잠정값이다. KRX 가 주지 않으면 대체 수집으로 다시 받는다."""
    today = datetime.datetime.now().strftime("%Y-%m-%d")
    existing = [[today, "000001", 100, 110, 90, 105, 100, 10500]]

    result, fallbacks, _ = _run_daily_prices_with_fake_krx(monkeypatch, tmp_path, today, {}, existing)

    assert result is True and fallbacks == 1


def _price_fallback_case(monkeypatch, tmp_path, kis_rows, kis_reason="ok"):
    """종목 10개, 12-01 가격이 저장된 상태에서 12-02 를 KIS 로 채운다."""
    from services.update_diagnostics import diagnostic_run, price_refresh_details

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    tickers = [f"{number:06d}" for number in range(1, 11)]
    (data_dir / "korean_stocks_list.csv").write_text(
        "ticker,market\n" + "".join(f"{ticker},KOSPI\n" for ticker in tickers), encoding="utf-8")
    output = data_dir / "daily_prices.csv"
    columns = ["date", "ticker", "open", "high", "low", "close", "volume", "trading_value"]
    pd.DataFrame([["2026-12-01", ticker, 1, 1, 1, 100, 1, 100] for ticker in tickers]
                 + [["2026-12-02", "000001", 1, 1, 1, 150, 1, 150]], columns=columns).to_csv(output, index=False)
    asked = []

    def fake_kis(directory, wanted, start, end, stopped, **_kwargs):
        asked.append((directory, sorted(wanted), start, end))
        return pd.DataFrame(kis_rows, columns=columns), kis_reason

    monkeypatch.setattr(init_data, "fetch_kis_daily_prices", fake_kis)
    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr(init_data.shared_state, "STOP_REQUESTED", False)
    monkeypatch.setattr(init_data, "log", lambda *_a, **_k: None)
    yfinance_calls = []
    monkeypatch.setattr(init_data, "fetch_prices_yfinance", lambda *args, **_k: yfinance_calls.append(args) or False)
    with diagnostic_run("run-132"):
        init_data.start_price_refresh()
        result = init_data.fetch_prices_fallback(
            datetime.datetime(2026, 12, 1), datetime.datetime(2026, 12, 2), str(output))
        details = price_refresh_details()
    return result, pd.read_csv(output, dtype={"ticker": str}), asked, yfinance_calls, details, tickers


def test_price_fallback_uses_kis_before_yfinance(monkeypatch, tmp_path):
    """[INFRA-132] KIS 일봉은 KRX 값과 같으므로 저장된 행을 덮어쓴다. 기준일 종목 수가 기준(90%)을 넘어야 저장한다."""
    tickers = [f"{number:06d}" for number in range(1, 11)]
    rows = [["2026-12-02", ticker, 1, 1, 1, 200, 5, 1000] for ticker in tickers[:9]] \
        + [["2026-12-01", "000001", 1, 1, 1, 111, 5, 555]]

    result, saved, asked, yfinance_calls, details, _ = _price_fallback_case(monkeypatch, tmp_path, rows)

    assert result is True and yfinance_calls == []
    assert asked == [(str(tmp_path / "data"), tickers, "2026-12-01", "2026-12-02")]
    closes = saved.set_index(["date", "ticker"])["close"]
    assert closes[("2026-12-02", "000001")] == 200 and closes[("2026-12-01", "000001")] == 111
    assert closes[("2026-12-01", "000002")] == 100 and len(saved) == 19
    assert details["kis_reason"] == "ok" and details["kis_target_valid"] == 9 and "failure" not in details


@pytest.mark.parametrize("count, reason", [(8, "ok"), (0, "rate_limited"), (0, "not_configured")])
def test_price_fallback_moves_on_to_yfinance_when_kis_is_short(monkeypatch, tmp_path, count, reason):
    """[INFRA-132] KIS 가 기준일을 기준만큼 주지 못하면 저장하지 않고 yfinance 로 넘어간다."""
    rows = [["2026-12-02", f"{number:06d}", 1, 1, 1, 200, 5, 1000] for number in range(1, count + 1)]

    result, saved, _, yfinance_calls, details, _ = _price_fallback_case(monkeypatch, tmp_path, rows, reason)

    assert result is False and len(yfinance_calls) == 1
    assert len(saved) == 11 and saved["close"].max() == 150  # 파일은 그대로다
    assert ("kis_reason" in details) == (reason != "not_configured")


def test_price_fallback_stops_at_a_kis_save_failure(monkeypatch, tmp_path):
    """[INFRA-132] 리뷰 지적: KIS 로 받고도 저장하지 못했으면 저장 실패로 남기고 yfinance 로 넘어가지 않는다.
    넘어가면 같은 저장에서 또 실패하고, 사유가 공급자 실패로 바뀌어 앞서 받은 잠정 저장분이 「사용 가능」으로 판정될 수 있다."""
    monkeypatch.setattr(init_data, "_merge_save_csv", lambda *_a, **_k: (_ for _ in ()).throw(OSError("disk")))
    rows = [["2026-12-02", f"{number:06d}", 1, 1, 1, 200, 5, 1000] for number in range(1, 11)]

    result, _, _, yfinance_calls, details, _ = _price_fallback_case(monkeypatch, tmp_path, rows)

    assert result is False and yfinance_calls == []
    assert details["failure"] == "save_failed" and details["error_type"] == "OSError"


def test_price_fallback_does_not_start_kis_after_a_stop_request(monkeypatch, tmp_path):
    """[INFRA-132] 리뷰 지적: 중단된 실행이 KIS 를 열면 토큰 발급 시각만 남겨 다른 조회의 발급을 60초 막는다."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "korean_stocks_list.csv").write_text("ticker,market\n000001,KOSPI\n", encoding="utf-8")
    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr(init_data.shared_state, "STOP_REQUESTED", True)
    monkeypatch.setattr(init_data, "fetch_kis_daily_prices", lambda *_a, **_k: pytest.fail("KIS 를 열면 안 된다"))

    day = datetime.datetime(2026, 12, 2)
    assert init_data.fetch_prices_kis(day, day, str(data_dir / "daily_prices.csv")) is False


def test_yfinance_rows_do_not_replace_stored_days_or_invent_untraded_prices(monkeypatch, tmp_path):
    """[INFRA-132] yfinance 는 거래정지 종목에 엉뚱한 값을 주고(000300: 21,086,206, 실제 4,200) 거래량 0 인 행의
    가격도 틀린다. 지난 거래일의 저장 행은 덮지 않고, 거래량 0 인데 직전 저장 종가와 다른 행은 버린다."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    normal = [f"1{number:05d}" for number in range(36)]
    tickers = ["000001", "000002", "000300", "000004", "000005", *normal]
    (data_dir / "korean_stocks_list.csv").write_text(
        "ticker,market\n" + "".join(f"{ticker},KOSPI\n" for ticker in tickers), encoding="utf-8")
    output = data_dir / "daily_prices.csv"
    columns = ["date", "ticker", "open", "high", "low", "close", "volume", "trading_value"]
    today = datetime.datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    past, day = (today - datetime.timedelta(days=1)).strftime("%Y-%m-%d"), today.strftime("%Y-%m-%d")
    older = (today - datetime.timedelta(days=2)).strftime("%Y-%m-%d")
    pd.DataFrame([
        [past, "000001", 0, 0, 0, 1000, 0, 0], [past, "000002", 0, 0, 0, 2000, 0, 0],
        [past, "000300", 0, 0, 0, 4200, 0, 0], [older, "000005", 0, 0, 0, 300, 0, 0],
        [day, "000001", 1, 1, 1, 1005, 5, 5025],                       # 장중에 받은 당일 행
    ], columns=columns).to_csv(output, index=False)

    def bars(*rows):
        return pd.DataFrame([{"Open": c, "High": c, "Low": c, "Close": c, "Volume": v} for _, c, v in rows],
                            index=pd.DatetimeIndex([d for d, _, _ in rows]))

    fake_yf = types.ModuleType("yfinance")
    fake_yf.download = lambda *_a, **_k: pd.concat({
        "000001.KS": bars((past, 999, 10), (day, 1010, 10)),    # 지난 날은 저장 행 유지, 당일은 갱신
        "000002.KS": bars((past, 1900, 10), (day, 2000, 0)),    # 거래 없이 직전 종가 그대로: 유지
        "000300.KS": bars((past, 21086206, 0), (day, 21086206, 0)),  # 거래정지 종목의 엉뚱한 값
        "000004.KS": bars((day, 500, 0)),                       # 직전 저장 종가가 없는 거래량 0 행
        "000005.KS": bars((past, 330, 10), (day, 330, 0)),      # 어제 거래되고 오늘은 거래 없음: 어제 종가가 기준
        **{f"{ticker}.KS": bars((day, 700, 10)) for ticker in normal},
    }, axis=1)
    monkeypatch.setitem(sys.modules, "yfinance", fake_yf)
    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr(init_data.shared_state, "STOP_REQUESTED", False)
    monkeypatch.setattr(init_data, "log", lambda *_a, **_k: None)

    assert init_data.fetch_prices_yfinance(today - datetime.timedelta(days=1), today, str(output)) is True

    saved = pd.read_csv(output, dtype={"ticker": str})
    saved = saved[~saved["ticker"].isin(normal)].set_index(["date", "ticker"])["close"].to_dict()
    assert saved == {(past, "000001"): 1000, (past, "000002"): 2000, (past, "000300"): 4200,
                     (day, "000001"): 1010, (day, "000002"): 2000,
                     (older, "000005"): 300, (past, "000005"): 330, (day, "000005"): 330}


def _fake_pykrx(monkeypatch, ohlcv):
    fake = types.ModuleType("pykrx")
    fake.stock = types.SimpleNamespace(get_index_ohlcv_by_date=ohlcv)
    monkeypatch.setitem(sys.modules, "pykrx", fake)


@pytest.mark.parametrize("fail", ["empty", "raise", "missing"])
def test_get_last_trading_date_warns_and_strict_raises_when_unconfirmed(monkeypatch, caplog, fail):
    # [INFRA-106] 지수 조회가 비거나 실패하거나 pykrx 가 없으면 WARNING 을 남기고 주말 처리 날짜를 돌려준다. strict 면 예외
    def _ohlcv(*_a, **_k):
        if fail == "raise":
            raise KeyError("지수명")
        return pd.DataFrame()

    if fail == "missing":
        monkeypatch.setitem(sys.modules, "pykrx", None)
    else:
        _fake_pykrx(monkeypatch, _ohlcv)
    ref = datetime.datetime(2026, 9, 27)  # 일요일 → 금요일 09-25

    with caplog.at_level("WARNING"):
        assert init_data.get_last_trading_date(reference_date=ref)[0] == "20260923"
    assert any(r.levelname == "WARNING" and "개장일 미확인" in r.getMessage() for r in caplog.records)
    with pytest.raises(RuntimeError):
        init_data.get_last_trading_date(reference_date=ref, strict=True)


def test_get_last_trading_date_strict_returns_confirmed_date(monkeypatch):
    # [INFRA-106] 지수로 확인되면 strict 여도 그 날짜를 돌려준다(추석 연휴 09-25 대신 09-24)
    _fake_pykrx(monkeypatch, lambda *_a, **_k: pd.DataFrame({"종가": [1.0]}, index=pd.DatetimeIndex(["2026-09-24"])))
    ref = datetime.datetime(2026, 9, 27)

    assert init_data.get_last_trading_date(reference_date=ref, strict=True)[0] == "20260924"


def test_extract_yfinance_ohlcv_handles_price_first_multiindex():
    index = pd.DatetimeIndex(
        [datetime.datetime(2026, 3, 3), datetime.datetime(2026, 3, 4)], name="Date"
    )
    columns = pd.MultiIndex.from_product(
        [["Open", "High", "Low", "Close", "Volume"], ["005930.KS"]]
    )
    values = [
        [10, 12],
        [11, 13],
        [9, 11],
        [10.5, 12.5],
        [1000, 1200],
    ]
    raw_df = pd.DataFrame(
        [list(row) for row in zip(*values)],
        index=index,
        columns=columns,
    )

    normalized = init_data._extract_yfinance_ohlcv(raw_df, "005930.KS")

    assert list(normalized.columns) == ["open", "high", "low", "close", "volume"]
    assert len(normalized) == 2
    assert int(normalized.iloc[0]["open"]) == 10


def test_fetch_prices_yfinance_uses_chunked_download_with_timeout(monkeypatch, tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    stocks_df = pd.DataFrame(
        [
            {"ticker": "005930", "market": "KOSPI"},
            {"ticker": "000660", "market": "KOSPI"},
            {"ticker": "035420", "market": "KOSPI"},
            {"ticker": "247540", "market": "KOSDAQ"},
            {"ticker": "086520", "market": "KOSDAQ"},
        ]
    )
    stocks_df.to_csv(data_dir / "korean_stocks_list.csv", index=False, encoding="utf-8-sig")

    calls = []

    def _fake_download(symbols, **kwargs):
        symbols_list = [symbols] if isinstance(symbols, str) else list(symbols)
        calls.append({"symbols": symbols_list, "kwargs": kwargs})

        index = pd.DatetimeIndex(
            [datetime.datetime(2026, 3, 3), datetime.datetime(2026, 3, 4)], name="Date"
        )
        per_symbol = {}
        for symbol in symbols_list:
            per_symbol[symbol] = pd.DataFrame(
                {
                    "Open": [100, 101],
                    "High": [102, 103],
                    "Low": [99, 100],
                    "Close": [101, 102],
                    "Volume": [1000, 1100],
                },
                index=index,
            )

        if len(symbols_list) == 1:
            return per_symbol[symbols_list[0]]
        return pd.concat(per_symbol, axis=1)

    fake_yf = types.ModuleType("yfinance")
    fake_yf.download = _fake_download
    monkeypatch.setitem(sys.modules, "yfinance", fake_yf)
    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))

    output_file = data_dir / "daily_prices.csv"
    result = init_data.fetch_prices_yfinance(
        datetime.datetime(2026, 3, 2),
        datetime.datetime(2026, 3, 4),
        str(output_file),
        chunk_size=2,
        request_timeout=3,
        use_threads=False,
    )

    assert result is True
    assert len(calls) == 3
    assert all(len(call["symbols"]) <= 2 for call in calls)
    assert all(call["kwargs"]["timeout"] == 3 for call in calls)

    saved = pd.read_csv(output_file, dtype={"ticker": str})
    assert set(saved["ticker"].unique()) == {"005930", "000660", "035420", "247540", "086520"}


@pytest.mark.parametrize("bar_date", ["2026-03-03", "2026-03-04"])
def test_fetch_prices_yfinance_rejects_missing_or_partial_target_day(monkeypatch, tmp_path, bar_date):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "korean_stocks_list.csv").write_text(
        "ticker,market\n005930,KOSPI\n000660,KOSPI\n", encoding="utf-8",
    )
    output = data_dir / "daily_prices.csv"
    original = "date,ticker,close\n2026-03-03,005930,100\n"
    output.write_text(original, encoding="utf-8")
    frame = pd.DataFrame(
        {"Open": [100], "High": [110], "Low": [90], "Close": [105], "Volume": [1000]},
        index=pd.DatetimeIndex([bar_date]),
    )
    fake_yf = types.ModuleType("yfinance")
    fake_yf.download = lambda *_args, **_kwargs: pd.concat({"005930.KS": frame}, axis=1)
    monkeypatch.setitem(sys.modules, "yfinance", fake_yf)
    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))

    requested = datetime.datetime(2026, 3, 4)
    assert init_data.fetch_prices_yfinance(requested, requested, str(output)) is False
    assert output.read_text(encoding="utf-8") == original


def test_fetch_prices_yfinance_aborts_on_max_runtime(monkeypatch, tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    stocks_df = pd.DataFrame(
        [
            {"ticker": "005930", "market": "KOSPI"},
            {"ticker": "000660", "market": "KOSPI"},
            {"ticker": "035420", "market": "KOSPI"},
        ]
    )
    stocks_df.to_csv(data_dir / "korean_stocks_list.csv", index=False, encoding="utf-8-sig")

    calls = []

    def _fake_download(symbols, **_kwargs):
        symbols_list = [symbols] if isinstance(symbols, str) else list(symbols)
        calls.append(symbols_list)
        index = pd.DatetimeIndex([datetime.datetime(2026, 3, 4)], name="Date")
        if len(symbols_list) == 1:
            return pd.DataFrame(
                {
                    "Open": [100],
                    "High": [101],
                    "Low": [99],
                    "Close": [100],
                    "Volume": [1000],
                },
                index=index,
            )
        return pd.concat(
            {
                symbol: pd.DataFrame(
                    {
                        "Open": [100],
                        "High": [101],
                        "Low": [99],
                        "Close": [100],
                        "Volume": [1000],
                    },
                    index=index,
                )
                for symbol in symbols_list
            },
            axis=1,
        )

    fake_yf = types.ModuleType("yfinance")
    fake_yf.download = _fake_download
    monkeypatch.setitem(sys.modules, "yfinance", fake_yf)
    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))

    tick = {"value": 0.0}

    def _fake_time():
        tick["value"] += 2.0
        return tick["value"]

    monkeypatch.setattr(init_data.time, "time", _fake_time)

    result = init_data.fetch_prices_yfinance(
        datetime.datetime(2026, 3, 2),
        datetime.datetime(2026, 3, 4),
        str(data_dir / "daily_prices.csv"),
        chunk_size=1,
        request_timeout=3,
        use_threads=False,
        max_runtime_seconds=3,
    )

    assert result is False
    assert len(calls) == 1


def test_create_institutional_trend_returns_false_when_latest_date_is_stale(monkeypatch, tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    stocks_df = pd.DataFrame(
        [
            {"ticker": "005930", "market": "KOSPI"},
            {"ticker": "000660", "market": "KOSPI"},
        ]
    )
    stocks_df.to_csv(data_dir / "korean_stocks_list.csv", index=False, encoding="utf-8-sig")

    stale_df = pd.DataFrame(
        [
            {"date": "2026-02-27", "ticker": "005930", "foreign_buy": 100, "inst_buy": 200},
            {"date": "2026-02-27", "ticker": "000660", "foreign_buy": 120, "inst_buy": 220},
        ]
    )
    stale_df.to_csv(
        data_dir / "all_institutional_trend_data.csv",
        index=False,
        encoding="utf-8-sig",
    )

    class _EmptyStock:
        @staticmethod
        def get_market_net_purchases_of_equities_by_ticker(*_args, **_kwargs):
            return pd.DataFrame()

    fake_pykrx = types.ModuleType("pykrx")
    fake_pykrx.stock = _EmptyStock
    monkeypatch.setitem(sys.modules, "pykrx", fake_pykrx)

    class _EmptyTossCollector:
        def get_investor_trend(self, code, days=5):
            _ = code, days
            return {"details": []}

    fake_toss_module = types.ModuleType("engine.toss_collector")
    fake_toss_module.TossCollector = _EmptyTossCollector
    monkeypatch.setitem(sys.modules, "engine.toss_collector", fake_toss_module)

    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr(
        init_data,
        "get_last_trading_date",
        lambda reference_date=None: ("20260304", datetime.datetime(2026, 3, 4)),
    )

    result = init_data.create_institutional_trend(
        target_date="2026-03-04",
        force=True,
        lookback_days=1,
    )

    assert result is False


def test_create_institutional_trend_uses_toss_backfill_when_pykrx_is_empty(monkeypatch, tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    pd.DataFrame([{"ticker": "005930", "market": "KOSPI"}]).to_csv(
        data_dir / "korean_stocks_list.csv",
        index=False,
        encoding="utf-8-sig",
    )

    pd.DataFrame(
        [{"date": "2026-02-26", "ticker": "005930", "foreign_buy": 100, "inst_buy": 200}]
    ).to_csv(
        data_dir / "all_institutional_trend_data.csv",
        index=False,
        encoding="utf-8-sig",
    )

    class _EmptyStock:
        @staticmethod
        def get_market_net_purchases_of_equities_by_ticker(*_args, **_kwargs):
            return pd.DataFrame()

    class _DummyTossCollector:
        def get_investor_trend(self, code, days=5):
            assert code == "005930"
            assert days == 5
            return {
                "foreign": 0,
                "institution": 0,
                "individual": 0,
                "days": 5,
                "details": [
                    {
                        "baseDate": "2026-03-06",
                        "close": 1000,
                        "netForeignerBuyVolume": 10,
                        "netInstitutionBuyVolume": 5,
                    },
                    {
                        "baseDate": "2026-03-05",
                        "close": 900,
                        "netForeignerBuyVolume": -2,
                        "netInstitutionBuyVolume": 4,
                    },
                ],
            }

    fake_pykrx = types.ModuleType("pykrx")
    fake_pykrx.stock = _EmptyStock
    monkeypatch.setitem(sys.modules, "pykrx", fake_pykrx)
    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr(
        init_data,
        "get_last_trading_date",
        lambda reference_date=None: ("20260306", datetime.datetime(2026, 3, 6)),
    )
    monkeypatch.setattr(init_data, "shared_state", types.SimpleNamespace(STOP_REQUESTED=False))

    fake_toss_module = types.ModuleType("engine.toss_collector")
    fake_toss_module.TossCollector = _DummyTossCollector
    monkeypatch.setitem(sys.modules, "engine.toss_collector", fake_toss_module)

    result = init_data.create_institutional_trend(
        target_date="2026-03-06",
        force=True,
        lookback_days=1,
    )

    assert result is False  # [INFRA-123] 5거래일 수급이 미완성이면 행을 보존해도 성공이 아니다

    updated = pd.read_csv(
        data_dir / "all_institutional_trend_data.csv",
        dtype={"ticker": str, "date": str},
    ).sort_values(["date", "ticker"])
    latest_rows = updated[updated["date"].isin(["2026-03-05", "2026-03-06"])]

    assert updated["date"].max() == "2026-03-06"
    assert latest_rows.to_dict("records") == [
        {
            "date": "2026-03-05",
            "ticker": "005930",
            "foreign_buy": -1800,
            "inst_buy": 3600,
            "source": "toss",
        },
        {
            "date": "2026-03-06",
            "ticker": "005930",
            "foreign_buy": 10000,
            "inst_buy": 5000,
            "source": "toss",
        },
    ]


def _run_trend_with_fake_krx(monkeypatch, tmp_path, on_fetch, toss_rows=None, frames=None):
    # 기존 파일(09-21)에 09-22 를 더하는 수급 수집 한 번. pykrx 가 빈 응답이면 Toss 백필로 간다
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    pd.DataFrame([{"ticker": "000001"}]).to_csv(data_dir / "korean_stocks_list.csv", index=False)
    file_path = data_dir / "all_institutional_trend_data.csv"
    pd.DataFrame(
        [
            {"date": "2026-09-21", "ticker": t, "foreign_buy": 1, "inst_buy": 2}
            for t in ("000001", "069500")
        ]
    ).to_csv(file_path, index=False, encoding="utf-8-sig")

    class _Stock:
        @staticmethod
        def get_market_net_purchases_of_equities_by_ticker(start, _end, _market, investor):
            if investor == "외국인":
                on_fetch()
            if frames is not None:
                return frames[investor]
            if toss_rows is not None:
                return pd.DataFrame()
            return pd.DataFrame({"순매수거래대금": [30, 40]}, index=["000001", "069500"])

    class _Toss:
        def get_investor_trend(self, code, days=5):
            return {"details": toss_rows if code == "000001" else []}

    fake_pykrx = types.ModuleType("pykrx")
    fake_pykrx.stock = _Stock
    monkeypatch.setitem(sys.modules, "pykrx", fake_pykrx)
    fake_toss = types.ModuleType("engine.toss_collector")
    fake_toss.TossCollector = _Toss
    monkeypatch.setitem(sys.modules, "engine.toss_collector", fake_toss)
    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr(init_data, "shared_state", types.SimpleNamespace(STOP_REQUESTED=False))
    monkeypatch.setattr(init_data.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        init_data,
        "get_last_trading_date",
        lambda reference_date=None: ("20260922", datetime.datetime(2026, 9, 22)),
    )
    result = init_data.create_institutional_trend(target_date="2026-09-22")
    return result, file_path


def _other_trend_run_saves(file_path):
    def _save():
        other = pd.read_csv(file_path, dtype={"ticker": str, "date": str})
        other.loc[len(other)] = ["2026-09-21", "000009", 5, 6]
        other.to_csv(file_path, index=False)

    return _save


def test_create_institutional_trend_keeps_rows_saved_by_overlapping_run(monkeypatch, tmp_path):
    # 수집하는 사이 다른 실행이 저장한 수급 행을 덮어 지우지 않는다([INFRA-092])
    file_path = tmp_path / "data" / "all_institutional_trend_data.csv"
    result, _ = _run_trend_with_fake_krx(monkeypatch, tmp_path, _other_trend_run_saves(file_path))

    saved = pd.read_csv(file_path, dtype={"ticker": str, "date": str})
    assert result is True
    assert sorted(zip(saved["date"], saved["ticker"])) == [
        ("2026-09-16", "000001"), ("2026-09-16", "069500"),
        ("2026-09-17", "000001"), ("2026-09-17", "069500"),
        ("2026-09-18", "000001"), ("2026-09-18", "069500"),
        ("2026-09-21", "000001"),
        ("2026-09-21", "000009"),
        ("2026-09-21", "069500"),
        ("2026-09-22", "000001"),
        ("2026-09-22", "069500"),
    ]


def test_toss_trend_backfill_keeps_rows_saved_by_overlapping_run(monkeypatch, tmp_path):
    # Toss 백필 경로도 잠금 안에서 파일을 다시 읽어 병합한다([INFRA-092])
    file_path = tmp_path / "data" / "all_institutional_trend_data.csv"
    toss_rows = [
        {"baseDate": "2026-09-22", "close": 1000, "netForeignerBuyVolume": 1, "netInstitutionBuyVolume": 1}
    ]
    result, _ = _run_trend_with_fake_krx(
        monkeypatch, tmp_path, _other_trend_run_saves(file_path), toss_rows=toss_rows
    )

    saved = pd.read_csv(file_path, dtype={"ticker": str, "date": str})
    assert result is False  # [INFRA-123] 5거래일 수급이 미완성이면 행을 보존해도 성공이 아니다
    assert ("2026-09-21", "000009") in set(zip(saved["date"], saved["ticker"]))
    assert ("2026-09-22", "000001") in set(zip(saved["date"], saved["ticker"]))


def test_toss_trend_backfill_does_not_overwrite_existing_rows(monkeypatch, tmp_path):
    # Toss 근사값은 빈 (date, ticker) 만 채우고 pykrx 로 저장된 값은 덮지 않는다([INFRA-093])
    file_path = tmp_path / "data" / "all_institutional_trend_data.csv"

    saved_once = False

    def _other_run_saves_exact_value():
        nonlocal saved_once
        if saved_once:
            return
        saved_once = True
        other = pd.read_csv(file_path, dtype={"ticker": str, "date": str})
        other.loc[len(other)] = ["2026-09-22", "000001", 30, 40]
        other.to_csv(file_path, index=False)

    toss_rows = [
        {"baseDate": d, "close": 1000, "netForeignerBuyVolume": 7, "netInstitutionBuyVolume": 9}
        for d in ("2026-09-22", "2026-09-21", "2026-09-18")
    ]
    result, _ = _run_trend_with_fake_krx(
        monkeypatch, tmp_path, _other_run_saves_exact_value, toss_rows=toss_rows
    )

    saved = pd.read_csv(file_path, dtype={"ticker": str, "date": str})
    values = {
        (d, t): (f, i)
        for d, t, f, i in zip(saved["date"], saved["ticker"], saved["foreign_buy"], saved["inst_buy"])
    }
    assert result is False  # [INFRA-123] 5거래일 수급이 미완성이면 행을 보존해도 성공이 아니다
    assert values[("2026-09-21", "000001")] == (1, 2)
    assert values[("2026-09-22", "000001")] == (30, 40)
    assert values[("2026-09-18", "000001")] == (7000, 9000)


def test_toss_backfill_repairs_invalid_row_but_preserves_valid_zero(monkeypatch, tmp_path):
    path = tmp_path / "supply.csv"
    path.write_text(
        "date,ticker,foreign_buy,inst_buy\n"
        "2026-11-30,005930,,40\n"
        "2026-11-30,000660,0,0\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(init_data, "shared_state", types.SimpleNamespace(STOP_REQUESTED=False))
    monkeypatch.setattr(init_data.time, "sleep", lambda _: None)
    monkeypatch.setattr(init_data, "_collect_toss_trend_rows_for_ticker", lambda ticker, *_: [
        {"date": "2026-11-30", "ticker": ticker, "foreign_buy": 50, "inst_buy": 60, "source": "toss"}
    ])

    assert not init_data._backfill_institutional_trend_from_toss(
        tickers_set={"005930", "000660"}, file_path=str(path), expected_latest_dt=datetime.datetime(2026, 11, 30),
    )
    assert _saved_rows_on(path, "2026-11-30") == [("000660", 0, 0), ("005930", 50, 60)]


def test_toss_backfill_replaces_duplicated_existing_rows_with_one_valid_row(monkeypatch, tmp_path):
    """[INFRA-123] 중복 키는 선정 단계가 결측으로 본다. 대체 행을 버리면 그 종목을 매 실행 다시 요청한다."""
    path = tmp_path / "supply.csv"
    path.write_text(
        "date,ticker,foreign_buy,inst_buy\n"
        "2026-11-30,000002,3,4\n"
        "2026-11-30,000002,5,6\n"
        "2026-11-30,000001,0,0\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(init_data, "shared_state", types.SimpleNamespace(STOP_REQUESTED=False))
    monkeypatch.setattr(init_data.time, "sleep", lambda _: None)
    monkeypatch.setattr(init_data, "_collect_toss_trend_rows_for_ticker", lambda ticker, *_: [
        {"date": "2026-11-30", "ticker": ticker, "foreign_buy": 50, "inst_buy": 60, "source": "toss"}
    ])
    init_data._backfill_institutional_trend_from_toss(
        tickers_set={"000001", "000002"}, file_path=str(path), expected_latest_dt=datetime.datetime(2026, 11, 30),
    )
    assert _saved_rows_on(path, "2026-11-30") == [("000001", 0, 0), ("000002", 50, 60)]


@pytest.mark.parametrize("details,outcome", [
    ([{"baseDate": "2026-12-02", "close": 1000, "netForeignerBuyVolume": 1, "netInstitutionBuyVolume": 1}], "ok"),
    ([{"baseDate": "2026-12-01", "close": None, "netForeignerBuyVolume": 1, "netInstitutionBuyVolume": 1}],
     "parse_error"),
    ([{"close": 1000}], "parse_error"),
    (["not-a-row"], "parse_error"),
])
def test_toss_rows_after_target_day_only_are_empty_not_parse_error(monkeypatch, details, outcome):
    """[INFRA-123] 기준일 이후 행뿐인 응답은 빈 응답이다. 호출부가 ok 를 no_data 로 기록한다."""
    collector = types.SimpleNamespace(last_request_outcome="ok",
                                      get_investor_trend=lambda code, days=5: {"details": details})
    assert init_data._collect_toss_trend_rows_for_ticker("000001", datetime.datetime(2026, 12, 1), collector) == []
    assert collector.last_request_outcome == outcome


def test_toss_backfill_coverage_counts_existing_valid_rows_and_excludes_duplicates(monkeypatch, tmp_path):
    path = tmp_path / "supply.csv"
    path.write_text(
        "date,ticker,foreign_buy,inst_buy\n"
        "2026-11-30,000001,1,2\n"
        "2026-11-30,000002,3,4\n"
        "2026-11-30,000002,3,4\n"
        "2026-11-30,000003,,4\n"
        "2026-11-27,000003,7,8\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(init_data, "shared_state", types.SimpleNamespace(STOP_REQUESTED=False))
    monkeypatch.setattr(init_data.time, "sleep", lambda _: None)
    monkeypatch.setattr(init_data, "SCREENING", types.SimpleNamespace(
        SUPPLY_FALLBACK_MAX_TICKERS=10, SUPPLY_FALLBACK_MIN_INTERVAL_SECONDS=0,
        SUPPLY_FALLBACK_PROVIDER_ERROR_LIMIT=10, SELECTION_INPUT_MIN_COVERAGE=0.75,
    ))
    monkeypatch.setattr(init_data, "_collect_toss_trend_rows_for_ticker", lambda ticker, *_: (
        [{"date": "2026-11-30", "ticker": ticker, "foreign_buy": 0, "inst_buy": 6}]
        if ticker == "000004" else []
    ))

    result = init_data._backfill_institutional_trend_from_toss(
        tickers_set={"000001", "000002", "000003", "000004"},
        file_path=str(path), expected_latest_dt=datetime.datetime(2026, 11, 30),
    )

    assert result is False
    assert _saved_rows_on(path, "2026-11-27") == [("000003", 7, 8)]
    assert len([row for row in _saved_rows_on(path, "2026-11-30") if row[0] == "000002"]) == 2
    assert ("000004", 0, 6) in _saved_rows_on(path, "2026-11-30")


def test_toss_backfill_coverage_includes_complete_existing_ticker(monkeypatch, tmp_path):
    path = tmp_path / "supply.csv"
    pd.DataFrame([
        {"date": day, "ticker": "000001", "foreign_buy": 0, "inst_buy": 1}
        for day in ("2026-11-24", "2026-11-25", "2026-11-26", "2026-11-27", "2026-11-30")
    ]).to_csv(path, index=False)
    monkeypatch.setattr(init_data, "shared_state", types.SimpleNamespace(STOP_REQUESTED=False))
    monkeypatch.setattr(init_data, "SCREENING", types.SimpleNamespace(
        SUPPLY_FALLBACK_MAX_TICKERS=10, SUPPLY_FALLBACK_MIN_INTERVAL_SECONDS=0,
        SUPPLY_FALLBACK_PROVIDER_ERROR_LIMIT=10, SELECTION_INPUT_MIN_COVERAGE=1.0,
    ))
    fetched = []

    def collect(ticker, *_):
        fetched.append(ticker)
        return [{"date": "2026-11-30", "ticker": ticker, "foreign_buy": 2, "inst_buy": 3}]

    monkeypatch.setattr(init_data, "_collect_toss_trend_rows_for_ticker", collect)
    assert not init_data._backfill_institutional_trend_from_toss(
        tickers_set={"000001", "000002"}, file_path=str(path),
        expected_latest_dt=datetime.datetime(2026, 11, 30),
    )
    assert fetched == ["000002"]
    assert _saved_rows_on(path, "2026-11-30") == [("000001", 0, 1), ("000002", 2, 3)]


def test_toss_backfill_does_not_replace_invalid_row_with_invalid_value(monkeypatch, tmp_path):
    path = tmp_path / "supply.csv"
    path.write_text("date,ticker,foreign_buy,inst_buy\n2026-11-30,005930,,40\n", encoding="utf-8")
    monkeypatch.setattr(init_data, "shared_state", types.SimpleNamespace(STOP_REQUESTED=False))
    monkeypatch.setattr(init_data, "_collect_toss_trend_rows_for_ticker", lambda ticker, *_: [
        {"date": "2026-11-30", "ticker": ticker, "foreign_buy": float("inf"), "inst_buy": 60}
    ])

    assert not init_data._backfill_institutional_trend_from_toss(
        tickers_set={"005930"}, file_path=str(path), expected_latest_dt=datetime.datetime(2026, 11, 30),
    )
    row = pd.read_csv(path).iloc[0]
    assert pd.isna(row["foreign_buy"])
    assert row["inst_buy"] == 40


def test_toss_backfill_rejects_duplicate_collected_keys(monkeypatch, tmp_path):
    path = tmp_path / "supply.csv"
    path.write_text("date,ticker,foreign_buy,inst_buy\n2026-11-30,005930,,40\n", encoding="utf-8")
    monkeypatch.setattr(init_data, "shared_state", types.SimpleNamespace(STOP_REQUESTED=False))
    monkeypatch.setattr(init_data, "_collect_toss_trend_rows_for_ticker", lambda ticker, *_: [
        {"date": "2026-11-30", "ticker": ticker, "foreign_buy": 10, "inst_buy": 20},
        {"date": "2026-11-30", "ticker": ticker, "foreign_buy": 30, "inst_buy": 40},
    ])

    assert not init_data._backfill_institutional_trend_from_toss(
        tickers_set={"005930"}, file_path=str(path), expected_latest_dt=datetime.datetime(2026, 11, 30),
    )
    row = pd.read_csv(path).iloc[0]
    assert pd.isna(row["foreign_buy"])
    assert row["inst_buy"] == 40


def _saved_rows_on(file_path, date):
    saved = pd.read_csv(file_path, dtype={"ticker": str, "date": str})
    new = saved[saved["date"] == date]
    return list(zip(new["ticker"], new["foreign_buy"], new["inst_buy"]))


def test_create_institutional_trend_treats_one_sided_listing_as_zero_for_the_other_investor(monkeypatch, tmp_path):
    # [INFRA-131] KRX 순매수 목록은 그 투자자가 거래한 종목만 싣는다. 한쪽 목록에만 있으면 다른 쪽 순매수는 0 이다.
    # (2026-12-02 대조: 외국인 목록에만 있던 136종목의 KRX 종목별 기관 값이 모두 0)
    frames = {
        "외국인": pd.DataFrame({"순매수거래대금": [30, 40]}, index=["000001", "069500"]),
        "기관합계": pd.DataFrame({"순매수거래대금": [50, 60]}, index=["000001", "000777"]),
    }
    result, file_path = _run_trend_with_fake_krx(monkeypatch, tmp_path, lambda: None, frames=frames)

    assert result is True
    # 대상이 아닌 종목(000777)은 저장하지 않는다
    assert _saved_rows_on(file_path, "2026-09-22") == [("000001", 30, 50), ("069500", 40, 0)]


@pytest.mark.parametrize("frames", [
    {"외국인": pd.DataFrame({"순매수거래대금": [30]}, index=["000001"]), "기관합계": pd.DataFrame()},
    {"외국인": pd.DataFrame(), "기관합계": pd.DataFrame({"순매수거래대금": [50]}, index=["000001"])},
])
def test_create_institutional_trend_saves_nothing_when_one_investor_frame_is_empty(monkeypatch, tmp_path, frames):
    # [INFRA-095] 한 투자자의 프레임이 통째로 비면 응답 자체를 믿을 수 없다. 그 날짜에 0 을 만들지 않는다
    _, file_path = _run_trend_with_fake_krx(monkeypatch, tmp_path, lambda: None, frames=frames)

    assert _saved_rows_on(file_path, "2026-09-22") == []


def test_create_institutional_trend_skips_nan_value_but_keeps_real_zero(monkeypatch, tmp_path):
    # [INFRA-095] 값이 빈 종목만 건너뛰고 그 날짜의 나머지는 저장한다. 실제 0 은 결측이 아니다
    frames = {
        "외국인": pd.DataFrame({"순매수거래대금": [0, float("nan")]}, index=["000001", "069500"]),
        "기관합계": pd.DataFrame({"순매수거래대금": [50, 60]}, index=["000001", "069500"]),
    }
    result, file_path = _run_trend_with_fake_krx(monkeypatch, tmp_path, lambda: None, frames=frames)

    assert result is True
    assert _saved_rows_on(file_path, "2026-09-22") == [("000001", 0, 50)]


def test_create_institutional_trend_skips_date_without_value_column(monkeypatch, tmp_path):
    # [INFRA-095] 순매수거래대금 열이 없으면 그 날짜 전 종목이 0 이 되던 것을 저장하지 않는다
    frames = {
        "외국인": pd.DataFrame({"순매수거래량": [3]}, index=["000001"]),
        "기관합계": pd.DataFrame({"순매수거래대금": [50]}, index=["000001"]),
    }
    _, file_path = _run_trend_with_fake_krx(monkeypatch, tmp_path, lambda: None, frames=frames)

    assert _saved_rows_on(file_path, "2026-09-22") == []


def test_create_institutional_trend_warns_when_one_frame_is_empty(monkeypatch, tmp_path):
    # [INFRA-095] 한쪽 조회만 비면 그 날짜는 저장되지 않는다. 휴장일 DEBUG 로 묻히지 않게 경고한다
    logged = []
    monkeypatch.setattr(init_data, "log", lambda message, level="INFO": logged.append((level, message)))
    frames = {
        "외국인": pd.DataFrame({"순매수거래대금": [30]}, index=["000001"]),
        "기관합계": pd.DataFrame(),
    }
    _, file_path = _run_trend_with_fake_krx(monkeypatch, tmp_path, lambda: None, frames=frames)

    assert _saved_rows_on(file_path, "2026-09-22") == []
    assert any(level == "WARNING" and "2026-09-22" in message and "한쪽" in message for level, message in logged)


def test_create_institutional_trend_holiday_does_not_warn_one_frame_empty(monkeypatch, tmp_path):
    # 두 프레임이 모두 비면 휴장일이다. 한쪽 조회 실패 경고를 남기지 않는다([INFRA-095] 리뷰 low 2)
    logged = []
    monkeypatch.setattr(init_data, "log", lambda message, level="INFO": logged.append((level, message)))
    frames = {"외국인": pd.DataFrame(), "기관합계": pd.DataFrame()}
    _run_trend_with_fake_krx(monkeypatch, tmp_path, lambda: None, frames=frames)

    assert not any("한쪽" in message for _level, message in logged)


def test_toss_trend_backfill_reports_stale_when_latest_rows_are_all_missing(monkeypatch, tmp_path):
    # 최신일 행이 결측으로 모두 버려지면 과거 행만 채우고 성공으로 보고하지 않는다([INFRA-095] 심층 리뷰 M1)
    toss_rows = [
        {"baseDate": "2026-09-22", "close": None, "netForeignerBuyVolume": 1, "netInstitutionBuyVolume": 1},
        {"baseDate": "2026-09-18", "close": 1000, "netForeignerBuyVolume": 2, "netInstitutionBuyVolume": 3},
    ]
    result, file_path = _run_trend_with_fake_krx(monkeypatch, tmp_path, lambda: None, toss_rows=toss_rows)

    assert result is False
    assert _saved_rows_on(file_path, "2026-09-22") == []
    assert _saved_rows_on(file_path, "2026-09-18") == [("000001", 2000, 3000)]


def test_toss_trend_rows_drop_missing_fields_but_keep_real_zero(monkeypatch):
    # [INFRA-095] 빈 종가·순매수 수량을 0 으로 만들지 않는다. 실제 0 수량은 남긴다
    details = [
        {"baseDate": "2026-09-22", "close": 1000, "netForeignerBuyVolume": 0, "netInstitutionBuyVolume": 2},
        {"baseDate": "2026-09-21", "close": None, "netForeignerBuyVolume": 1, "netInstitutionBuyVolume": 1},
        {"baseDate": "2026-09-18", "close": "", "netForeignerBuyVolume": 1, "netInstitutionBuyVolume": 1},
        {"baseDate": "2026-09-17", "close": 0, "netForeignerBuyVolume": 1, "netInstitutionBuyVolume": 1},
        {"baseDate": "2026-09-16", "close": 1000, "netInstitutionBuyVolume": 1},
        {"baseDate": "2026-09-15", "close": 1000, "netForeignerBuyVolume": "nan", "netInstitutionBuyVolume": 1},
        {"baseDate": "2026-09-14", "close": 1000, "netForeignerBuyVolume": 1, "netInstitutionBuyVolume": ""},
        {"baseDate": "2026-09-11", "close": "inf", "netForeignerBuyVolume": 1, "netInstitutionBuyVolume": 1},
        {"baseDate": "2026-09-10", "close": 1000, "netForeignerBuyVolume": 1, "netInstitutionBuyVolume": "nan"},
    ]

    class _Toss:
        def get_investor_trend(self, code, days=5):
            return {"details": details}

    fake_toss = types.ModuleType("engine.toss_collector")
    fake_toss.TossCollector = _Toss
    monkeypatch.setitem(sys.modules, "engine.toss_collector", fake_toss)

    rows = init_data._collect_toss_trend_rows_for_ticker("1", datetime.datetime(2026, 9, 22))

    assert [(r["date"], r["ticker"], r["foreign_buy"], r["inst_buy"]) for r in rows] == [
        ("2026-09-22", "000001", 0, 2000)
    ]


def test_institutional_trend_repairs_required_day_beyond_seven_calendar_days(monkeypatch, tmp_path):
    class _Clock(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2027, 2, 11, 17, 10, tzinfo=tz)

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    file_path = data_dir / "all_institutional_trend_data.csv"
    tickers = ["000001", "069500"]
    pd.DataFrame({"ticker": tickers}).to_csv(data_dir / "korean_stocks_list.csv", index=False)
    required = {"2027-02-02", "2027-02-03", "2027-02-04", "2027-02-05", "2027-02-10"}
    pd.DataFrame([
        {"date": day, "ticker": ticker, "foreign_buy": 1, "inst_buy": 1}
        for day in sorted(required - {"2027-02-02"}) for ticker in tickers
    ]).to_csv(file_path, index=False)
    calls = []
    def collect(day, _end, _market, investor):
        calls.append((day, investor))
        return pd.DataFrame({"순매수거래대금": [1, 1]}, index=tickers)

    fake_pykrx = types.ModuleType("pykrx")
    fake_pykrx.stock = types.SimpleNamespace(get_market_net_purchases_of_equities_by_ticker=collect)
    monkeypatch.setitem(sys.modules, "pykrx", fake_pykrx)
    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr(init_data, "datetime", _Clock)
    monkeypatch.setattr(init_data, "selection_supply_window", lambda _date: required)
    monkeypatch.setattr(init_data.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(init_data, "get_last_trading_date", lambda **_: ("20270210", datetime.datetime(2027, 2, 10)))
    assert init_data.create_institutional_trend(target_date="2027-02-10") is True
    assert calls == [("20270202", "외국인"), ("20270202", "기관합계")]
    assert set(pd.read_csv(file_path)["date"]) == required


@pytest.mark.parametrize("missing_latest_only", [False, True])
def test_institutional_trend_repairs_missing_required_rows(monkeypatch, tmp_path, missing_latest_only):
    from services.selection_input_quality import complete_supply_rows

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    signal_tickers = [f"{number:06d}" for number in range(1, 101)]
    tickers = [*signal_tickers, "069500"]
    sessions = ["2026-11-24", "2026-11-25", "2026-11-26", "2026-11-27", "2026-11-30"]
    pd.DataFrame({"ticker": tickers}).to_csv(data_dir / "korean_stocks_list.csv", index=False)
    path = data_dir / "all_institutional_trend_data.csv"
    pd.DataFrame([
        {"date": day, "ticker": ticker, "foreign_buy": 0, "inst_buy": 0}
        for index, day in enumerate(sessions)
        for ticker in tickers
        if (day != sessions[-1] if missing_latest_only else ticker not in signal_tickers[index * 4:index * 4 + 4])
    ]).to_csv(path, index=False)
    calls = []

    def collect(day, _end, _market, investor):
        calls.append((day, investor))
        return pd.DataFrame({"순매수거래대금": [0] * len(tickers)}, index=tickers)

    fake_pykrx = types.ModuleType("pykrx")
    fake_pykrx.stock = types.SimpleNamespace(get_market_net_purchases_of_equities_by_ticker=collect)
    monkeypatch.setitem(sys.modules, "pykrx", fake_pykrx)
    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr(init_data.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(
        init_data, "get_last_trading_date",
        lambda **_: ("20261130", datetime.datetime(2026, 11, 30)),
    )

    assert init_data.create_institutional_trend(target_date="2026-11-30") is True
    saved = pd.read_csv(path, dtype={"ticker": str})
    complete = complete_supply_rows(saved, set(signal_tickers), frozenset(sessions))
    assert set(complete["ticker"]) == set(signal_tickers)
    fetched_days = sessions[-1:] if missing_latest_only else sessions
    assert set(complete.loc[complete["date"].isin(fetched_days), "source"]) == {"pykrx"}
    assert calls == [(day.replace("-", ""), investor) for day in fetched_days for investor in ("외국인", "기관합계")]


@pytest.mark.parametrize("approx_source", ["toss", "kis_rounded"])
def test_create_institutional_trend_refetches_approx_and_partial_dates_in_window(monkeypatch, tmp_path, approx_source):
    # 창 안의 근사 날짜(Toss, [INFRA-126] KIS 반올림)와 종목이 모자란 날짜는 pykrx 로 다시 받고, 나머지는 Skip 한다([INFRA-094])
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    pd.DataFrame([{"ticker": "000001"}]).to_csv(data_dir / "korean_stocks_list.csv", index=False)
    file_path = data_dir / "all_institutional_trend_data.csv"
    rows = [
        ("2026-09-14", "000001", 1, 1, None),  # 창 밖 부분 날짜
        ("2026-09-17", "000001", 3, 4, None),  # 창 안 부분 날짜
        ("2026-09-18", "000001", 1, 2, None),
        ("2026-09-18", "069500", 1, 2, None),
        ("2026-09-21", "000001", 7000, 9000, approx_source),
        ("2026-09-21", "069500", 7000, 9000, approx_source),
        ("2026-09-22", "000001", 5, 6, None),
        ("2026-09-22", "069500", 5, 6, None),
    ]
    pd.DataFrame(rows, columns=["date", "ticker", "foreign_buy", "inst_buy", "source"]).to_csv(
        file_path, index=False, encoding="utf-8-sig"
    )
    called = []

    class _Stock:
        @staticmethod
        def get_market_net_purchases_of_equities_by_ticker(start, _end, _market, investor):
            if investor == "외국인":
                called.append(start)
            value = 100 if investor == "외국인" else 200
            return pd.DataFrame({"순매수거래대금": [value, value]}, index=["000001", "069500"])

    fake_pykrx = types.ModuleType("pykrx")
    fake_pykrx.stock = _Stock
    monkeypatch.setitem(sys.modules, "pykrx", fake_pykrx)
    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr(init_data, "shared_state", types.SimpleNamespace(STOP_REQUESTED=False))
    monkeypatch.setattr(init_data.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        init_data,
        "get_last_trading_date",
        lambda reference_date=None: ("20260922", datetime.datetime(2026, 9, 22)),
    )

    result = init_data.create_institutional_trend(target_date="2026-09-22")

    saved = pd.read_csv(file_path, dtype={"ticker": str, "date": str})
    values = {
        (d, t): (f, i, s)
        for d, t, f, i, s in zip(
            saved["date"], saved["ticker"], saved["foreign_buy"], saved["inst_buy"], saved["source"].fillna("")
        )
    }
    assert result is True
    assert called == ["20260916", "20260917", "20260921"]
    assert values[("2026-09-14", "000001")] == (1, 1, "")
    assert values[("2026-09-17", "000001")] == (100, 200, "pykrx")
    assert values[("2026-09-17", "069500")] == (100, 200, "pykrx")
    assert values[("2026-09-18", "000001")] == (1, 2, "")
    assert values[("2026-09-21", "000001")] == (100, 200, "pykrx")
    assert values[("2026-09-22", "069500")] == (5, 6, "")


def test_create_institutional_trend_backfills_latest_date_after_refetching_past_dates(monkeypatch, tmp_path):
    # 과거 근사 날짜는 pykrx 로 받았어도 최신일이 비었으면 Toss 백필로 채운다([INFRA-094] critic 지적 1)
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    pd.DataFrame([{"ticker": "000001"}]).to_csv(data_dir / "korean_stocks_list.csv", index=False)
    file_path = data_dir / "all_institutional_trend_data.csv"
    pd.DataFrame(
        [("2026-09-22", t, 7000, 9000, "toss") for t in ("000001", "069500")],
        columns=["date", "ticker", "foreign_buy", "inst_buy", "source"],
    ).to_csv(file_path, index=False, encoding="utf-8-sig")

    class _Stock:
        @staticmethod
        def get_market_net_purchases_of_equities_by_ticker(start, _end, _market, _investor):
            if start == "20260923":
                return pd.DataFrame()
            return pd.DataFrame({"순매수거래대금": [100, 100]}, index=["000001", "069500"])

    class _Toss:
        def get_investor_trend(self, code, days=5):
            return {
                "details": [
                    {"baseDate": d, "close": 1000, "netForeignerBuyVolume": 7, "netInstitutionBuyVolume": 9}
                    for d in ("2026-09-23", "2026-09-22")
                ]
            }

    fake_pykrx = types.ModuleType("pykrx")
    fake_pykrx.stock = _Stock
    monkeypatch.setitem(sys.modules, "pykrx", fake_pykrx)
    fake_toss = types.ModuleType("engine.toss_collector")
    fake_toss.TossCollector = _Toss
    monkeypatch.setitem(sys.modules, "engine.toss_collector", fake_toss)
    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr(init_data, "shared_state", types.SimpleNamespace(STOP_REQUESTED=False))
    monkeypatch.setattr(init_data.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        init_data,
        "get_last_trading_date",
        lambda reference_date=None: ("20260923", datetime.datetime(2026, 9, 23)),
    )

    result = init_data.create_institutional_trend(target_date="2026-09-23")

    saved = pd.read_csv(file_path, dtype={"ticker": str, "date": str})
    values = {
        (d, t): (f, i, s)
        for d, t, f, i, s in zip(
            saved["date"], saved["ticker"], saved["foreign_buy"], saved["inst_buy"], saved["source"].fillna("")
        )
    }
    assert result is True
    assert values[("2026-09-22", "000001")] == (100, 100, "pykrx")
    assert values[("2026-09-23", "000001")] == (7000, 9000, "toss")


def test_create_institutional_trend_refetch_keeps_rows_listed_for_neither_investor(monkeypatch, tmp_path):
    # 다시 받는 날짜에서 두 목록 모두에 없는 종목은 0 으로 덮지 않고 기존 값을 둔다([INFRA-094] 심층 리뷰 M1).
    # 한쪽 목록에만 있는 종목은 KRX 값으로 바꾸고 빠진 쪽은 0 이다([INFRA-131])
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    pd.DataFrame([{"ticker": "000001"}, {"ticker": "000002"}]).to_csv(data_dir / "korean_stocks_list.csv", index=False)
    file_path = data_dir / "all_institutional_trend_data.csv"
    pd.DataFrame(
        [("2026-09-22", t, 7000, 9000, "toss") for t in ("000001", "000002", "069500")],
        columns=["date", "ticker", "foreign_buy", "inst_buy", "source"],
    ).to_csv(file_path, index=False, encoding="utf-8-sig")

    class _Stock:
        @staticmethod
        def get_market_net_purchases_of_equities_by_ticker(_start, _end, _market, investor):
            if investor == "외국인":
                return pd.DataFrame({"순매수거래대금": [100, 100]}, index=["000001", "069500"])
            return pd.DataFrame({"순매수거래대금": [200]}, index=["000001"])

    fake_pykrx = types.ModuleType("pykrx")
    fake_pykrx.stock = _Stock
    monkeypatch.setitem(sys.modules, "pykrx", fake_pykrx)
    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr(init_data, "shared_state", types.SimpleNamespace(STOP_REQUESTED=False))
    monkeypatch.setattr(init_data.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        init_data,
        "get_last_trading_date",
        lambda reference_date=None: ("20260922", datetime.datetime(2026, 9, 22)),
    )

    result = init_data.create_institutional_trend(target_date="2026-09-22")

    saved = pd.read_csv(file_path, dtype={"ticker": str, "date": str})
    values = {
        t: (f, i, s)
        for t, f, i, s in zip(saved["ticker"], saved["foreign_buy"], saved["inst_buy"], saved["source"].fillna(""))
    }
    # 000002 는 두 목록에 없어 기준일 수급이 근사값(toss)뿐이다. 수집 기준 통과 여부는 이 테스트가 보는 것이 아니다
    assert result in (True, False)
    assert values["000001"] == (100, 200, "pykrx")
    assert values["069500"] == (100, 0, "pykrx")
    assert values["000002"] == (7000, 9000, "toss")


def _run_trend_refetch_case(monkeypatch, tmp_path, rows, stock, toss_calls, expected_date="2026-09-22"):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    pd.DataFrame([{"ticker": "000001"}]).to_csv(data_dir / "korean_stocks_list.csv", index=False)
    file_path = data_dir / "all_institutional_trend_data.csv"
    pd.DataFrame(rows, columns=["date", "ticker", "foreign_buy", "inst_buy"]).to_csv(
        file_path, index=False, encoding="utf-8-sig"
    )

    class _TossMustNotRun:
        def get_investor_trend(self, code, days=5):
            toss_calls.append(code)  # 백필 쪽 예외 처리가 삼키므로 호출을 기록해 단언한다
            return {"details": []}

    fake_pykrx = types.ModuleType("pykrx")
    fake_pykrx.stock = stock
    monkeypatch.setitem(sys.modules, "pykrx", fake_pykrx)
    fake_toss = types.ModuleType("engine.toss_collector")
    fake_toss.TossCollector = _TossMustNotRun
    monkeypatch.setitem(sys.modules, "engine.toss_collector", fake_toss)
    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr(init_data.time, "sleep", lambda _s: None)
    expected = datetime.datetime.strptime(expected_date, "%Y-%m-%d")
    monkeypatch.setattr(
        init_data,
        "get_last_trading_date",
        lambda reference_date=None: (expected.strftime("%Y%m%d"), expected),
    )
    return file_path, init_data.create_institutional_trend(target_date=expected_date)


def test_create_institutional_trend_refetch_without_source_column_keeps_file_on_empty_response(monkeypatch, tmp_path):
    # source 열이 없는 기존 파일도 행 수로 부분 날짜를 고르고, pykrx 가 또 비면 파일을 그대로 둔다([INFRA-094])
    called = []

    class _EmptyStock:
        @staticmethod
        def get_market_net_purchases_of_equities_by_ticker(start, _end, _market, _investor):
            called.append(start)
            return pd.DataFrame()

    monkeypatch.setattr(init_data, "shared_state", types.SimpleNamespace(STOP_REQUESTED=False))
    rows = [("2026-09-17", "000001", 3, 4)] + [("2026-09-22", t, 5, 6) for t in ("000001", "069500")]
    toss_calls = []
    file_path, result = _run_trend_refetch_case(monkeypatch, tmp_path, rows, _EmptyStock, toss_calls)
    saved = pd.read_csv(file_path, dtype={"ticker": str, "date": str})
    assert result is False  # [INFRA-123] 5거래일 수급이 미완성이면 행을 보존해도 성공이 아니다
    assert "20260917" in called
    assert sorted(zip(saved["date"], saved["ticker"], saved["foreign_buy"], saved["inst_buy"])) == sorted(rows)
    assert "source" not in saved.columns
    assert toss_calls == ["000001"]  # 당일이 충분해도 선정 창의 결측은 보완한다.


def test_create_institutional_trend_stop_request_skips_toss_backfill(monkeypatch, tmp_path):
    # 사용자 중단 뒤에는 최신일이 비어도 전 종목 Toss 백필을 시작하지 않고 False 로 끝난다([INFRA-094] 리뷰 지적 2)
    state = types.SimpleNamespace(STOP_REQUESTED=False)
    monkeypatch.setattr(init_data, "shared_state", state)

    class _StopAfterFirstDay:
        @staticmethod
        def get_market_net_purchases_of_equities_by_ticker(_start, _end, _market, _investor):
            state.STOP_REQUESTED = True
            return pd.DataFrame({"순매수거래대금": [100, 100]}, index=["000001", "069500"])

    rows = [(day, ticker, 1, 2) for day in ("2026-09-16", "2026-09-17", "2026-09-18")
            for ticker in ("000001", "069500")]
    toss_calls = []
    file_path, result = _run_trend_refetch_case(monkeypatch, tmp_path, rows, _StopAfterFirstDay, toss_calls)

    saved = pd.read_csv(file_path, dtype={"ticker": str, "date": str})
    assert result is False
    assert saved["date"].max() == "2026-09-21"
    assert toss_calls == []


def test_create_institutional_trend_keeps_existing_file_when_save_fails(monkeypatch, tmp_path):
    # 저장 도중 디스크 오류가 나도 기존 수급 파일은 잘리지 않고 그대로 남는다([INFRA-092])
    file_path = tmp_path / "data" / "all_institutional_trend_data.csv"
    before: dict[str, bytes] = {}

    def _disk_full(_fd):
        raise OSError(28, "No space left on device")

    def _capture():
        before["bytes"] = file_path.read_bytes()
        monkeypatch.setattr(init_data.os, "fsync", _disk_full)

    result, _ = _run_trend_with_fake_krx(monkeypatch, tmp_path, _capture)

    assert result is False
    assert file_path.read_bytes() == before["bytes"]
    leftovers = [p.name for p in file_path.parent.iterdir() if p.name.startswith(file_path.name + ".")]
    assert leftovers in ([], [file_path.name + ".lock"])


def test_create_institutional_trend_keeps_unreadable_file(monkeypatch, tmp_path):
    # 기존 파일을 읽지 못하면 새 행만으로 이력을 덮지 않고 파일을 그대로 둔다([INFRA-092])
    file_path = tmp_path / "data" / "all_institutional_trend_data.csv"
    before: dict[str, bytes] = {}

    def _corrupt():
        file_path.write_text("date,ticker,foreign_buy,inst_buy\n2026-09-21,000001,1,2\n2026-09-21,000002,1,2,3,4\n")
        before["bytes"] = file_path.read_bytes()

    result, _ = _run_trend_with_fake_krx(monkeypatch, tmp_path, _corrupt)

    assert result is False
    assert file_path.read_bytes() == before["bytes"]


def test_historical_vcp_analysis_keeps_latest_files(monkeypatch, tmp_path):
    data_dir = tmp_path / 'data'
    data_dir.mkdir()
    for prefix in ['ai_analysis_results', 'kr_ai_analysis']:
        (data_dir / f'{prefix}.json').write_text('latest sentinel')
    latest_vcp = data_dir / "vcp_signals_latest.json"
    latest_bytes = b'{"date":"2026-03-06","signals":[{"ticker":"000660"}]}'
    latest_vcp.write_bytes(latest_bytes)
    monkeypatch.setattr(init_data, 'BASE_DIR', str(tmp_path))
    monkeypatch.setattr('engine.screener.SmartMoneyScreener', _DummyScreener)
    monkeypatch.setattr('engine.market_gate.MarketGate', _DummyMarketGate)
    class Analyzer:
        async def analyze_batch(self, signals):
            return {'005930': {'ticker': '005930', 'gemini_recommendation': {'action': 'HOLD', 'confidence': 75, 'reason': '실제 분석 경계 합성 응답'}}}
    news_calls = []
    index_dates = []
    class News:
        def __init__(self, *args):
            pass
        async def get_stock_news(self, *args, **kwargs):
            news_calls.append(args)
            return []
    monkeypatch.setattr('engine.vcp_ai_analyzer.get_vcp_analyzer', Analyzer)
    monkeypatch.setattr('engine.collectors.EnhancedNewsCollector', News)
    def index_data(*args):
        index_dates.append(args[:2])
        return pd.DataFrame()
    monkeypatch.setattr('pykrx.stock.get_index_ohlcv', index_data)
    assert init_data.create_signals_log('2026-02-19', run_ai=True) is True
    assert news_calls == []
    assert index_dates == [('20260219', '20260219'), ('20260219', '20260219')]
    assert latest_vcp.read_bytes() == latest_bytes
    for prefix in ['ai_analysis_results', 'kr_ai_analysis']:
        assert (data_dir / f'{prefix}.json').read_text() == 'latest sentinel'
        assert json.loads((data_dir / f'{prefix}_20260219.json').read_text())['signals'][0]['gemini_recommendation']['confidence'] == 75


def test_vcp_no_provider_result_does_not_log_save_success(monkeypatch, tmp_path):
    (tmp_path/'data').mkdir()
    monkeypatch.setattr(init_data,'BASE_DIR',str(tmp_path))
    monkeypatch.setattr('engine.screener.SmartMoneyScreener',_DummyScreener)
    monkeypatch.setattr('engine.market_gate.MarketGate',_DummyMarketGate)
    class Analyzer:
        async def analyze_batch(self, stocks):
            return {'005930': {'ticker':'005930','gemini_recommendation':None}}
    class News:
        def __init__(self,*args): pass
        async def get_stock_news(self,*args,**kwargs): return []
    monkeypatch.setattr('engine.vcp_ai_analyzer.get_vcp_analyzer',Analyzer)
    monkeypatch.setattr('engine.collectors.EnhancedNewsCollector',News)
    monkeypatch.setattr('pykrx.stock.get_index_ohlcv',lambda *args:pd.DataFrame())
    logs=[]
    monkeypatch.setattr(init_data,'log',lambda message,level='INFO': logs.append((message,level)))
    assert init_data.create_signals_log('2026-02-19',run_ai=True) is True
    assert not any('분석 완료 및 저장' in message for message,level in logs)
    assert any('기존 캐시 유지' in message and level=='WARNING' for message,level in logs)
    assert not (tmp_path/'data/ai_analysis_results_20260219.json').exists()


def test_today_vcp_analysis_fetches_news_and_same_day_indices(monkeypatch, tmp_path):
    from services.vcp_publication import vcp_ai_publication_fingerprints
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr("engine.screener.SmartMoneyScreener", _DummyScreener)
    news_calls = []
    index_dates = []

    class Analyzer:
        async def analyze_batch(self, signals):
            return {"005930": {"gemini_recommendation": {
                "action": "HOLD", "confidence": 75, "reason": "실제 분석 경계 합성 응답",
            }}}

    class News:
        def __init__(self, *args):
            pass

        async def get_stock_news(self, ticker, **kwargs):
            news_calls.append(ticker)
            return []

    def index_data(*args):
        index_dates.append(args[:2])
        return pd.DataFrame()

    monkeypatch.setattr("engine.vcp_ai_analyzer.get_vcp_analyzer", Analyzer)
    monkeypatch.setattr("engine.collectors.EnhancedNewsCollector", News)
    monkeypatch.setattr("pykrx.stock.get_index_ohlcv", index_data)
    today = datetime.datetime.now(init_data.KST).strftime("%Y-%m-%d")

    assert init_data.create_signals_log(today, run_ai=True) is True
    assert news_calls == ["005930"]
    assert index_dates == [(today.replace("-", ""),) * 2] * 2
    payload = json.loads((tmp_path / "data" / "vcp_signals_latest.json").read_text())
    assert payload["publication_ai_fingerprints"] == vcp_ai_publication_fingerprints(
        str(tmp_path / "data"), today, {},
    )
    assert payload["publication_ai_fingerprints"]



def _run_vcp_collect_with(monkeypatch, tmp_path, results):
    """가짜 분석기가 주어진 결과를 돌려주는 VCP 수집을 돌리고 CSV 첫 행을 돌려준다."""
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr("engine.screener.SmartMoneyScreener", _DummyScreener)
    monkeypatch.setattr("engine.market_gate.MarketGate", _DummyMarketGate)

    class Analyzer:
        async def analyze_batch(self, stocks):
            return results

    class News:
        def __init__(self, *args): pass
        async def get_stock_news(self, *args, **kwargs): return []

    monkeypatch.setattr("engine.vcp_ai_analyzer.get_vcp_analyzer", Analyzer)
    monkeypatch.setattr("engine.collectors.EnhancedNewsCollector", News)
    monkeypatch.setattr("pykrx.stock.get_index_ohlcv", lambda *args: pd.DataFrame())
    assert init_data.create_signals_log("2026-09-21", run_ai=True) is True
    return pd.read_csv(
        tmp_path / "data" / "signals_log.csv", dtype={"ticker": str}, keep_default_na=False
    ).iloc[0]


def test_create_signals_log_uses_gpt_verdict_when_gemini_is_missing(monkeypatch, tmp_path):
    """[VCP-040] Gemini 가 비고 GPT 가 성공하면 CSV 에 GPT 판정이 남는다."""
    gpt = {"action": "HOLD", "confidence": "72", "reason": "돌파 확인이 필요합니다."}
    row = _run_vcp_collect_with(
        monkeypatch, tmp_path,
        {"005930": {"gemini_recommendation": None, "gpt_recommendation": gpt}},
    )

    assert (row["ai_action"], int(row["ai_confidence"]), row["ai_reason"]) == (
        "HOLD", 72, "돌파 확인이 필요합니다.",
    )


def test_create_signals_log_leaves_confidence_blank_when_every_provider_failed(monkeypatch, tmp_path):
    """[VCP-040] 전부 실패하면 확신도는 0 이 아니라 결측이다."""
    row = _run_vcp_collect_with(
        monkeypatch, tmp_path,
        {"005930": {"gemini_recommendation": None, "gpt_recommendation": None}},
    )

    assert row["ai_reason"] == "분석 실패"
    assert row["ai_confidence"] == ""

# [VCP-029] 세 번째 줄의 열 수가 헤더와 달라 pd.read_csv 가 ParserError 를 낸다.
_RAGGED_LOG = (
    "ticker,signal_date,status,score,is_vcp\n"
    "005930,2026-09-19,OPEN,80,True\n"
    "000660,2026-09-21,OPEN,81,True,extra,extra,extra\n"
)


def test_create_signals_log_keeps_unreadable_log_when_merge_fails(monkeypatch, tmp_path):
    """[VCP-029] 기존 로그를 읽지 못해 병합에 실패하면 파일을 그대로 두고 실패를 돌려준다."""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    log_path = data_dir / "signals_log.csv"
    log_path.write_text(_RAGGED_LOG, encoding="utf-8")

    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr("engine.screener.SmartMoneyScreener", _DummyScreener)

    result = init_data.create_signals_log(target_date="2026-09-22", run_ai=False)

    assert result is False
    assert log_path.read_text(encoding="utf-8") == _RAGGED_LOG


def test_create_signals_log_keeps_unreadable_log_when_cleanup_fails(monkeypatch, tmp_path):
    """[VCP-029] 시그널이 없고 기존 로그를 읽지 못하면 빈 파일로 바꾸지 않고 실패를 돌려준다."""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    log_path = data_dir / "signals_log.csv"
    log_path.write_text(_RAGGED_LOG, encoding="utf-8")
    previous = b'{"date":"2026-09-21","signals":[{"ticker":"005930"}]}'
    latest_path = data_dir / "vcp_signals_latest.json"
    latest_path.write_bytes(previous)

    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr("engine.screener.SmartMoneyScreener", _EmptyScreener)

    result = init_data.create_signals_log(target_date="2026-09-22", run_ai=False)

    assert result is False
    assert log_path.read_text(encoding="utf-8") == _RAGGED_LOG
    assert latest_path.read_bytes() == previous


def test_create_signals_log_recovers_from_empty_log_with_signals(monkeypatch, tmp_path):
    """[VCP-030] 0바이트 로그가 있어도 오늘 자 시그널을 저장한다."""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "signals_log.csv").write_bytes(b"")

    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr("engine.screener.SmartMoneyScreener", _DummyScreener)
    monkeypatch.setattr("engine.market_gate.MarketGate", _DummyMarketGate)

    assert init_data.create_signals_log(target_date="2026-02-19", run_ai=False) is True

    raw = (data_dir / "signals_log.csv").read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    df = pd.read_csv(data_dir / "signals_log.csv", dtype={"ticker": str})
    assert df["ticker"].tolist() == ["005930"]


def test_create_signals_log_recovers_from_empty_log_without_signals(monkeypatch, tmp_path):
    """[VCP-030] 0바이트 로그에서 시그널이 없으면 헤더만 있는 로그로 바꾸고 성공한다."""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "signals_log.csv").write_bytes(b"")

    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr("engine.screener.SmartMoneyScreener", _EmptyScreener)
    monkeypatch.setattr("engine.market_gate.MarketGate", _DummyMarketGate)

    assert init_data.create_signals_log(target_date="2026-03-06", run_ai=False) is True

    df = pd.read_csv(data_dir / "signals_log.csv")
    assert df.empty
    assert "signal_date" in df.columns


@pytest.mark.parametrize("screener", [_DummyScreener, _EmptyScreener], ids=["merge", "cleanup"])
def test_create_signals_log_keeps_log_bytes_when_write_fails(monkeypatch, tmp_path, screener):
    """[VCP-030] 병합·당일 정리 쓰기가 도중에 실패해도 기존 로그가 잘리지 않는다."""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    log_path = data_dir / "signals_log.csv"
    pd.DataFrame(
        [{"ticker": "000660", "signal_date": "2026-02-18", "score": 70}]
    ).to_csv(log_path, index=False, encoding="utf-8-sig")
    before = log_path.read_bytes()

    def _failing_fsync(_fd):
        raise OSError("forced fsync failure")

    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr("engine.screener.SmartMoneyScreener", screener)
    monkeypatch.setattr("engine.market_gate.MarketGate", _DummyMarketGate)
    monkeypatch.setattr("services.kr_market_data_cache_core.os.fsync", _failing_fsync)
    assert init_data.create_signals_log(target_date="2026-02-19", run_ai=False) is False
    assert log_path.read_bytes() == before
    # signals_log.csv.lock 은 [VCP-035] 의 잠금 파일이라 계속 남는다. 임시 파일만 본다
    leftovers = [p.name for p in data_dir.iterdir() if p.name.startswith("signals_log.csv.")]
    assert [name for name in leftovers if name != "signals_log.csv.lock"] == []


@pytest.mark.parametrize("recovery_available", [False, True])
def test_toss_backfill_handles_operational_coverage_and_early_empty_results(monkeypatch, tmp_path, recovery_available):
    import sqlite3
    from services.selection_input_quality import selection_supply_window

    path = tmp_path / "supply.csv"
    tickers = {f"{i:06d}" for i in range(1, 1997)}
    missing = sorted(tickers)[:290]
    sessions = sorted(selection_supply_window("2026-12-01"))
    pd.DataFrame([
        {"date": day, "ticker": ticker, "foreign_buy": 0, "inst_buy": 0}
        for ticker in sorted(tickers) for day in sessions
        if day != "2026-12-01" or ticker not in missing
    ]).to_csv(path, index=False)
    monkeypatch.setattr(init_data.time, "sleep", lambda _: None)
    attempted = []

    def collect(ticker, *_):
        attempted.append(ticker)
        return [] if not recovery_available or ticker in missing[:3] else [
            {"date": "2026-12-01", "ticker": ticker, "foreign_buy": 0, "inst_buy": 1, "source": "toss"}
        ]

    monkeypatch.setattr(init_data, "_collect_toss_trend_rows_for_ticker", collect)
    result = init_data._backfill_institutional_trend_from_toss(
        tickers_set=tickers, file_path=str(path), expected_latest_dt=datetime.datetime(2026, 12, 1),
    )
    assert result is recovery_available
    assert 94 <= len(attempted) <= 120
    with sqlite3.connect(tmp_path / "update_diagnostics.db") as db:
        coverage = json.loads(db.execute("SELECT details FROM update_events WHERE kind = 'toss_backfill'").fetchone()[0])
    assert coverage["required"] == 1797
    assert coverage["target_shortfall"] == (0 if recovery_available else 91)
    assert coverage["target_valid"] == len(_saved_rows_on(path, "2026-12-01"))


def _toss_backfill_case(monkeypatch, tmp_path, responses, *, tickers=10):
    """실제 TossCollector 분류를 거치는 백필. responses 는 종목별 (status, body, headers).

    [INFRA-130] body 의 result.body 행(baseDate·close·순매수 수량)은 공식 Open API 의 두 응답으로 나눠 준다.
    투자자 동향에는 날짜와 수량을, 일봉에는 그날 종가를 싣는다. calls 는 투자자 동향 요청만 센다.
    """
    from engine import toss_collector
    from services import update_diagnostics

    monkeypatch.setattr(init_data, "shared_state", types.SimpleNamespace(STOP_REQUESTED=False))
    monkeypatch.setattr(init_data.time, "sleep", lambda _: None)
    monkeypatch.setattr("engine.toss_openapi.access_token", lambda *_a, **_k: "token")
    calls = []
    closes = {}

    def get(_session, url, params=None, **_kwargs):
        if url.endswith("/candles"):
            bars = [{"timestamp": f"{day}T00:00:00.000+09:00", "closePrice": str(close)}
                    for day, close in closes.get(params["symbol"], {}).items()]
            return types.SimpleNamespace(status_code=200, headers={}, json=lambda: {"result": {"candles": bars}})
        ticker = url.rsplit("/stocks/", 1)[1][:6]
        calls.append(ticker)
        status, body, headers = responses.get(ticker, (400, None, {}))
        rows = body.get("result", {}).get("body") if isinstance(body, dict) and isinstance(body.get("result"), dict) else None
        if isinstance(rows, list):
            closes[ticker] = {row["baseDate"]: row["close"] for row in rows}
            body = {"result": {"records": [{
                "date": row["baseDate"],
                "foreigner": {"netBuyVolume": row.get("netForeignerBuyVolume")},
                "institution": {"netBuyVolume": row.get("netInstitutionBuyVolume")},
            } for row in rows]}}
        elif rows is not None:
            body = {"result": {"records": rows}}

        def decode():
            if body is None:
                raise ValueError("fixture body is not JSON")
            return body

        return types.SimpleNamespace(status_code=status, headers=headers, json=decode)

    monkeypatch.setattr(toss_collector.requests.Session, "get", get)
    names = [f"{i:06d}" for i in range(1, tickers + 1)]
    path = tmp_path / "supply.csv"
    with update_diagnostics.diagnostic_run("run"):
        result = init_data._backfill_institutional_trend_from_toss(
            tickers_set=set(names), file_path=str(path), expected_latest_dt=datetime.datetime(2026, 12, 1),
        )
        failure = (update_diagnostics.supply_failure_reason(), update_diagnostics.supply_failure_coverage())
    return result, calls, path, failure


def _toss_events(tmp_path, kind):
    import sqlite3

    with sqlite3.connect(tmp_path / "update_diagnostics.db") as db:
        return [(subject, json.loads(details)) for subject, details in db.execute(
            "SELECT subject, details FROM update_events WHERE kind = ? ORDER BY id", (kind,))]


def test_toss_backfill_stops_after_three_consecutive_http_400_on_different_tickers(monkeypatch, tmp_path):
    body = {"error": {"code": "INVALID_PRODUCT", "message": "fixture text must not be stored"}}
    result, calls, _, failure = _toss_backfill_case(
        monkeypatch, tmp_path, {f"{i:06d}": (400, body, {}) for i in range(1, 11)},
    )
    assert result is False
    assert calls == ["000001", "000002", "000003"]
    attempts = _toss_events(tmp_path, "toss_attempt")
    assert [details for _, details in attempts] == [
        {"outcome": "http_400", "returned_rows": 0, "http_status": 400, "provider_code": "INVALID_PRODUCT",
         "provider_keys": ["error", "error.code", "error.message"]},
    ] * 3
    summary = _toss_events(tmp_path, "toss_backfill")[-1][1]
    assert summary["reason"] == "provider_errors" and summary["attempted"] == 3
    assert failure == ("supply_provider_errors", {
        "target_valid": 0, "window_complete": 0, "required": 9, "expected": 10, "priced": 10,
    })
    raw = (tmp_path / "update_diagnostics.db").read_bytes()
    assert b"fixture text" not in raw


_CLIENT_STATE = {"error": {"code": "invalid-client-state", "message": "fixture text must not be stored",
                           "statusCode": 400}}
_OTHER_400 = {"error": {"code": "INVALID_PRODUCT"}}


def test_invalid_client_state_streak_is_reported_apart_from_no_data(monkeypatch, tmp_path):
    """[INFRA-124] 2026-12-01 23:01 운영 응답 형태. 종목 자료 없음이 아니라 공급자 거부로 남긴다."""
    result, calls, _, failure = _toss_backfill_case(
        monkeypatch, tmp_path, {f"{i:06d}": (400, _CLIENT_STATE, {}) for i in range(1, 11)})
    assert result is False and len(calls) == 3
    assert failure[0] == "supply_provider_client_state"
    attempts = [details for _, details in _toss_events(tmp_path, "toss_attempt")]
    assert attempts == [{
        "outcome": "client_state_rejected", "returned_rows": 0, "http_status": 400,
        "provider_code": "invalid-client-state",
        "provider_keys": ["error", "error.code", "error.message", "error.statusCode"],
    }] * 3
    assert _toss_events(tmp_path, "toss_backfill")[-1][1]["reason"] == "client_state_rejected"
    assert b"fixture text" not in (tmp_path / "update_diagnostics.db").read_bytes()


def test_mixed_400_streak_stays_provider_errors_and_single_rejection_recovers(monkeypatch, tmp_path):
    from services.selection_input_quality import selection_supply_window

    ok = {"result": {"body": [{"baseDate": day, "close": 1000, "netForeignerBuyVolume": 0,
                               "netInstitutionBuyVolume": 0} for day in sorted(selection_supply_window("2026-12-01"))]}}
    responses = {"000001": (400, _CLIENT_STATE, {}), "000002": (200, ok, {}),
                 "000003": (400, _CLIENT_STATE, {}), "000004": (400, _OTHER_400, {}), "000005": (400, _CLIENT_STATE, {})}
    result, calls, _, failure = _toss_backfill_case(monkeypatch, tmp_path, responses)
    assert result is False and calls == ["000001", "000002", "000003", "000004", "000005"]
    assert failure[0] == "supply_provider_errors"
    outcomes = [details["outcome"] for _, details in _toss_events(tmp_path, "toss_attempt")]
    assert outcomes == ["client_state_rejected", "ok", "client_state_rejected", "http_400", "client_state_rejected"]


def test_toss_backfill_stops_at_once_when_toss_is_not_configured(monkeypatch, tmp_path):
    """[INFRA-130] Toss 자격 증명이 없으면 공급자 오류로 세지 않고 첫 종목에서 끝낸다. 사유는 수집 기준 미달로 남는다."""
    from engine import toss_collector
    from services import update_diagnostics

    monkeypatch.setattr(init_data, "shared_state", types.SimpleNamespace(STOP_REQUESTED=False))
    monkeypatch.setattr(init_data.time, "sleep", lambda _: None)
    monkeypatch.setattr("engine.toss_openapi.access_token", lambda *_a, **_k: None)
    monkeypatch.setattr(toss_collector.requests.Session, "get", lambda *_a, **_k: pytest.fail("토큰 없이 요청하면 안 된다"))
    with update_diagnostics.diagnostic_run("run"):
        assert not init_data._backfill_institutional_trend_from_toss(
            tickers_set={f"{i:06d}" for i in range(1, 11)}, file_path=str(tmp_path / "supply.csv"),
            expected_latest_dt=datetime.datetime(2026, 12, 1),
        )
        assert update_diagnostics.supply_failure_reason() == "supply_coverage_shortfall"
    assert [details["outcome"] for _, details in _toss_events(tmp_path, "toss_attempt")] == ["not_configured"]
    assert _toss_events(tmp_path, "toss_backfill")[-1][1]["reason"] == "not_configured"


def test_provider_stop_reason_is_kept_even_when_prices_are_also_short(monkeypatch, tmp_path):
    """[INFRA-123] 종가 부족이 함께 있어도 공급자 400 연속 중단을 사유로 남기고 종가 수는 coverage 로 보인다."""
    monkeypatch.setattr(init_data, "valid_price_tickers", lambda _p, expected, _d: set(sorted(expected)[:5]))
    result, calls, _, failure = _toss_backfill_case(monkeypatch, tmp_path, {})
    assert result is False and len(calls) == 3
    assert failure == ("supply_provider_errors", {
        "target_valid": 0, "window_complete": 0, "required": 9, "expected": 10, "priced": 5,
    })


def test_empty_universe_is_not_reported_as_coverage_met(monkeypatch, tmp_path):
    from services.update_diagnostics import diagnostic_run, supply_failure_reason

    monkeypatch.setattr(init_data, "shared_state", types.SimpleNamespace(STOP_REQUESTED=False))
    with diagnostic_run("run"):
        assert not init_data._backfill_institutional_trend_from_toss(
            tickers_set={"069500"}, file_path=str(tmp_path / "supply.csv"),
            expected_latest_dt=datetime.datetime(2026, 12, 1),
        )
        assert supply_failure_reason() == "supply_universe_empty"
    assert _toss_events(tmp_path, "toss_backfill")[-1][1]["reason"] == "empty_universe"


def test_toss_backfill_continues_after_single_400_and_keeps_meaning_of_other_outcomes(monkeypatch, tmp_path):
    from services.selection_input_quality import selection_supply_window

    sessions = sorted(selection_supply_window("2026-12-01"))
    # 000001 의 기존 정확값(실제 0)은 같은 날짜의 Toss 근사값이 덮지 않는다
    pd.DataFrame([{"date": "2026-11-25", "ticker": "000001", "foreign_buy": 0, "inst_buy": 0, "source": "pykrx"}]).to_csv(
        tmp_path / "supply.csv", index=False,
    )
    ok = {"result": {"body": [
        {"baseDate": day, "close": 1000, "netForeignerBuyVolume": 1, "netInstitutionBuyVolume": 0} for day in sessions
    ]}}
    responses = {
        "000001": (200, ok, {}),
        "000002": (400, None, {}),
        "000003": (200, ok, {}),
        "000004": (404, None, {}),
        "000005": (200, {"result": {"body": []}}, {}),
        "000006": (200, {"result": {"body": "unexpected"}}, {}),
        "000007": (400, None, {}),
        "000008": (400, None, {}),
        "000009": (200, ok, {}),
        "000010": (429, None, {"Retry-After": "120"}),
    }
    result, calls, path, failure = _toss_backfill_case(monkeypatch, tmp_path, responses)
    assert result is False
    assert calls == [f"{i:06d}" for i in range(1, 11)]
    outcomes = [details["outcome"] for _, details in _toss_events(tmp_path, "toss_attempt")]
    assert outcomes == [
        "ok", "http_400", "ok", "no_data", "no_data", "parse_error", "http_400", "http_400", "ok", "cooldown",
    ]
    assert _toss_events(tmp_path, "toss_backfill")[-1][1]["reason"] == "cooldown"
    assert failure[0] == "supply_provider_cooldown"
    saved = pd.read_csv(path, dtype={"ticker": str, "date": str})
    assert set(saved["ticker"]) == {"000001", "000003", "000009"}
    kept = saved[saved["ticker"].eq("000001")].set_index("date")
    assert sorted(kept.index) == sessions
    assert kept.loc["2026-11-25", ["foreign_buy", "inst_buy", "source"]].tolist() == [0, 0, "pykrx"]
    assert set(kept.drop(index="2026-11-25")["source"]) == {"toss"}
    assert sorted(saved.loc[saved["ticker"].eq("000003"), "date"]) == sessions

    # Retry-After 동안 다음 실행은 공급자를 부르지 않는다
    assert _toss_backfill_case(monkeypatch, tmp_path, responses)[1] == []


def test_toss_backfill_user_stop_keeps_saved_rows(monkeypatch, tmp_path):
    ok = {"result": {"body": [{"baseDate": "2026-12-01", "close": 10, "netForeignerBuyVolume": 0,
                                "netInstitutionBuyVolume": 0}]}}
    # 첫 응답을 처리한 직후 사용자가 중단한다
    from engine import toss_collector
    original = toss_collector.TossCollector.get_investor_trend

    def trend(self, code, days=5):
        data = original(self, code, days)
        init_data.shared_state.STOP_REQUESTED = True
        return data

    monkeypatch.setattr(toss_collector.TossCollector, "get_investor_trend", trend)
    result, calls, path, failure = _toss_backfill_case(monkeypatch, tmp_path, {"000001": (200, ok, {})})
    assert result is False and calls == ["000001"]
    assert failure[0] == "supply_stopped"
    assert _saved_rows_on(path, "2026-12-01") == [("000001", 0, 0)]


def test_supply_success_needs_target_day_and_priced_five_session_coverage(monkeypatch, tmp_path):
    from services.selection_input_quality import selection_supply_window

    monkeypatch.setattr(init_data, "valid_price_tickers", _REAL_VALID_PRICE_TICKERS)
    sessions = sorted(selection_supply_window("2026-12-01"))
    names = [f"{i:06d}" for i in range(1, 11)]
    pd.DataFrame({"date": "2026-12-01", "ticker": names, "close": 100}).to_csv(tmp_path / "daily_prices.csv", index=False)
    path = tmp_path / "supply.csv"
    # 당일 수급은 10/10 이지만 5거래일 완전 수급은 0 이다
    pd.DataFrame([{"date": "2026-12-01", "ticker": t, "foreign_buy": 0, "inst_buy": 0} for t in names]).to_csv(path, index=False)
    monkeypatch.setattr(init_data, "shared_state", types.SimpleNamespace(STOP_REQUESTED=False))
    monkeypatch.setattr(init_data.time, "sleep", lambda _: None)
    full = {}

    def collect(ticker, *_):
        return full.get(ticker, [])

    monkeypatch.setattr(init_data, "_collect_toss_trend_rows_for_ticker", collect)
    kwargs = dict(tickers_set=set(names), file_path=str(path), expected_latest_dt=datetime.datetime(2026, 12, 1))
    assert init_data._backfill_institutional_trend_from_toss(**kwargs) is False
    summary = _toss_events(tmp_path, "toss_backfill")[-1][1]
    assert (summary["target_valid"], summary["window_complete"], summary["required"]) == (10, 0, 9)

    full.update({t: [{"date": d, "ticker": t, "foreign_buy": 1, "inst_buy": 1, "source": "toss"} for d in sessions]
                 for t in names})
    assert init_data._backfill_institutional_trend_from_toss(**kwargs) is True
    summary = _toss_events(tmp_path, "toss_backfill")[-1][1]
    assert summary["reason"] == "coverage_met" and summary["window_complete"] >= 9


def test_toss_backfill_skips_unpriced_tickers_that_already_have_target_day(monkeypatch, tmp_path):
    monkeypatch.setattr(init_data, "valid_price_tickers", _REAL_VALID_PRICE_TICKERS)
    names = [f"{i:06d}" for i in range(1, 11)]
    pd.DataFrame({"date": "2026-12-01", "ticker": names[:9], "close": 100}).to_csv(tmp_path / "daily_prices.csv", index=False)
    path = tmp_path / "supply.csv"
    pd.DataFrame([{"date": "2026-12-01", "ticker": t, "foreign_buy": 0, "inst_buy": 0} for t in names]).to_csv(path, index=False)
    monkeypatch.setattr(init_data, "shared_state", types.SimpleNamespace(STOP_REQUESTED=False))
    monkeypatch.setattr(init_data.time, "sleep", lambda _: None)
    fetched = []
    monkeypatch.setattr(init_data, "_collect_toss_trend_rows_for_ticker", lambda t, *_: fetched.append(t) or [])
    assert not init_data._backfill_institutional_trend_from_toss(
        tickers_set=set(names), file_path=str(path), expected_latest_dt=datetime.datetime(2026, 12, 1),
    )
    assert fetched == names[:9]  # 종가 없는 000010 은 당일 행이 있어 어느 기준도 올리지 못한다


@pytest.mark.parametrize("outcome,expected_calls,reason", [
    ("no_data", 4, "request_limit"),
    ("provider_error", 3, "provider_errors"),
    ("cooldown", 1, "cooldown"),
    ("user_stop", 1, "user_stop"),
])
def test_toss_backfill_limits_are_diagnosed_and_later_attempts_rotate(
    monkeypatch, tmp_path, outcome, expected_calls, reason,
):
    import sqlite3
    from engine import toss_collector

    target = datetime.datetime(2026, 12, 1)
    path = tmp_path / "supply.csv"
    tickers = {f"{i:06d}" for i in range(1, 10)}
    calls = []
    shared = types.SimpleNamespace(STOP_REQUESTED=False)
    monkeypatch.setattr(init_data, "shared_state", shared)
    monkeypatch.setattr(init_data, "SCREENING", types.SimpleNamespace(
        SUPPLY_FALLBACK_MAX_TICKERS=4, SUPPLY_FALLBACK_MIN_INTERVAL_SECONDS=0,
        SUPPLY_FALLBACK_PROVIDER_ERROR_LIMIT=3, SELECTION_INPUT_MIN_COVERAGE=0.9,
    ))
    monkeypatch.setattr(toss_collector, "TossCollector", lambda: types.SimpleNamespace(
        last_request_outcome="no_data", cooling_down=False, cooldown_remaining=60,
    ))

    def collect(ticker, _date, collector):
        calls.append(ticker)
        collector.last_request_outcome = outcome
        if outcome == "user_stop":
            shared.STOP_REQUESTED = True
            return [{"date": "2026-12-01", "ticker": ticker, "foreign_buy": 0, "inst_buy": 0}]
        return []

    monkeypatch.setattr(init_data, "_collect_toss_trend_rows_for_ticker", collect)
    kwargs = dict(tickers_set=tickers, file_path=str(path), expected_latest_dt=target)
    assert not init_data._backfill_institutional_trend_from_toss(**kwargs)
    assert len(calls) == expected_calls
    with sqlite3.connect(tmp_path / "update_diagnostics.db") as db:
        record = json.loads(db.execute("SELECT details FROM update_events WHERE kind = 'toss_backfill'").fetchone()[0])
    assert record["reason"] == reason
    assert record["attempted"] == expected_calls
    assert record["target_shortfall"] == (8 if outcome == "user_stop" else 9)
    if outcome == "user_stop":
        assert _saved_rows_on(path, "2026-12-01") == [("000001", 0, 0)]

    seen = set(calls)
    calls.clear()
    shared.STOP_REQUESTED = False
    assert not init_data._backfill_institutional_trend_from_toss(**kwargs)
    if outcome == "cooldown":
        assert not calls
    else:
        assert calls and set(calls).isdisjoint(seen)
        if outcome == "user_stop":
            assert ("000001", 0, 0) in _saved_rows_on(path, "2026-12-01")


def test_pykrx_diagnostics_distinguish_raw_overlap_and_valid_rows(monkeypatch, tmp_path):
    import sqlite3

    frames = {
        "외국인": pd.DataFrame({"순매수거래대금": [float("nan"), 0, 4]}, index=["000001", "069500", "000002"]),
        "기관합계": pd.DataFrame({"순매수거래대금": [5, 0]}, index=["000001", "069500"]),
    }
    result, _ = _run_trend_with_fake_krx(monkeypatch, tmp_path, lambda: None, frames=frames)
    assert result is False
    with sqlite3.connect(tmp_path / "data" / "update_diagnostics.db") as db:
        raw = db.execute(
            "SELECT details FROM update_events WHERE kind = ? AND subject = ?",
            ("pykrx_supply", "2026-09-22"),
        ).fetchone()
    assert json.loads(raw[0]) == {
        "foreign_rows": 3, "institution_rows": 2, "universe_overlap": 1, "valid_rows": 0,
    }


def test_toss_csv_save_error_keeps_attempt_history(monkeypatch, tmp_path):
    import sqlite3
    from engine import toss_collector

    monkeypatch.setattr(init_data, "shared_state", types.SimpleNamespace(STOP_REQUESTED=False))
    monkeypatch.setattr(toss_collector, "TossCollector", lambda: types.SimpleNamespace(cooling_down=False))
    monkeypatch.setattr(init_data, "_collect_toss_trend_rows_for_ticker", lambda *_: [
        {"date": "2026-12-01", "ticker": "000001", "foreign_buy": 0, "inst_buy": 0, "source": "toss"},
    ])

    def fail_write(*args, **kwargs):
        raise OSError("fixture private exception details")

    monkeypatch.setattr(init_data, "_merge_save_csv", fail_write)
    with pytest.raises(OSError):
        init_data._backfill_institutional_trend_from_toss(
            tickers_set={"000001"}, file_path=str(tmp_path / "supply.csv"),
            expected_latest_dt=datetime.datetime(2026, 12, 1),
        )
    with sqlite3.connect(tmp_path / "update_diagnostics.db") as db:
        rows = db.execute("SELECT kind, details FROM update_events ORDER BY id").fetchall()
    assert [kind for kind, _ in rows] == ["toss_attempt", "toss_backfill"]
    assert json.loads(rows[-1][1]) == {"reason": "save_error", "attempted": 1, "error_type": "OSError"}


def test_kis_rows_fill_supply_gaps_through_existing_locked_csv_merge(monkeypatch, tmp_path):
    from services.selection_input_quality import selection_supply_window

    dates = selection_supply_window("2026-09-22")
    monkeypatch.setattr(init_data, "collect_kis_supply", lambda *_: [
        {"date": day, "ticker": "000001", "foreign_buy": 0, "inst_buy": -42, "source": "kis_exact"}
        for day in sorted(dates)
    ])
    monkeypatch.setattr(init_data, "_backfill_institutional_trend_from_toss",
                        lambda **_: pytest.fail("complete verified KIS rows remove the need for Toss"))
    result, path = _run_trend_with_fake_krx(monkeypatch, tmp_path, lambda: None, toss_rows=[])
    saved = pd.read_csv(path, dtype={"ticker": str})
    rows = saved[saved["ticker"].eq("000001")].set_index("date")
    assert result is True and set(rows.index) == dates
    assert rows.loc["2026-09-21", "foreign_buy"] == 1
    assert rows.loc["2026-09-22", "foreign_buy"] == 0
    assert rows.loc["2026-09-22", "source"] == "kis_exact"



def test_kis_rows_received_before_user_stop_are_saved(monkeypatch, tmp_path):
    """[INFRA-125] 리뷰 지적: 중단 전에 받은 검증 행은 저장한다(시도 이력만 남고 행이 버려지지 않게)."""
    def kis(*_args):
        init_data.shared_state.STOP_REQUESTED = True  # KIS 수집 도중 사용자가 중단했다
        return [{"date": "2026-09-22", "ticker": "000001", "foreign_buy": 0, "inst_buy": -42, "source": "kis_exact"}]

    monkeypatch.setattr(init_data, "collect_kis_supply", kis)
    monkeypatch.setattr(init_data, "_backfill_institutional_trend_from_toss",
                        lambda **_: pytest.fail("중단 뒤에는 Toss 를 부르지 않는다"))
    result, path = _run_trend_with_fake_krx(monkeypatch, tmp_path, lambda: None, toss_rows=[])
    saved = pd.read_csv(path, dtype={"ticker": str})
    assert result is False
    assert saved.loc[saved["ticker"].eq("000001") & saved["date"].eq("2026-09-22"), "inst_buy"].tolist() == [-42]

def _trend_with_real_prices(monkeypatch, tmp_path, *, priced, stocks=("000001", "000002")):
    """create_institutional_trend 의 실제 종가 판정 배선. pykrx 가 다섯 거래일을 모두 준다."""
    from services.update_diagnostics import diagnostic_run, supply_failure_coverage, supply_failure_reason

    monkeypatch.setattr(init_data, "valid_price_tickers", _REAL_VALID_PRICE_TICKERS)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    pd.DataFrame({"ticker": list(stocks)}).to_csv(data_dir / "korean_stocks_list.csv", index=False)
    if priced:
        pd.DataFrame({"date": "2026-12-01", "ticker": ["000001", "000002"], "close": 100}).to_csv(
            data_dir / "daily_prices.csv", index=False)

    class _Stock:
        @staticmethod
        def get_market_net_purchases_of_equities_by_ticker(*_args):
            return pd.DataFrame({"순매수거래대금": [0, 5]}, index=["000001", "000002"])

    toss = types.ModuleType("engine.toss_collector")
    toss.TossCollector = lambda: pytest.fail("기준일 수급이 충분하면 Toss 를 부르지 않는다")
    monkeypatch.setitem(sys.modules, "engine.toss_collector", toss)
    monkeypatch.setitem(sys.modules, "pykrx", types.SimpleNamespace(stock=_Stock))
    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr(init_data, "shared_state", types.SimpleNamespace(STOP_REQUESTED=False))
    monkeypatch.setattr(init_data.time, "sleep", lambda _s: None)
    monkeypatch.setattr(init_data, "get_last_trading_date",
                        lambda reference_date=None: ("20261201", datetime.datetime(2026, 12, 1)))
    with diagnostic_run("run"):
        result = init_data.create_institutional_trend(target_date="2026-12-01")
        return result, supply_failure_reason(), supply_failure_coverage()


def test_create_institutional_trend_succeeds_only_with_priced_five_session_supply(monkeypatch, tmp_path):
    result, _, coverage = _trend_with_real_prices(monkeypatch, tmp_path, priced=True)
    assert result is True and coverage is None


@pytest.mark.parametrize("stocks", [
    ("1", "000002", "069500", "12345X7"),
    ("1", "", "000002"),  # 빈 칸이 있으면 선정 쪽은 코드를 float 로 읽는다
])
def test_collection_and_selection_count_the_same_universe(monkeypatch, tmp_path, stocks):
    """[INFRA-123] 0 이 빠진 코드·KODEX 200·형식이 틀린 코드·빈 칸이 섞여도 두 단계의 기준 수가 같다."""
    from services.selection_input_quality import inspect_selection_inputs

    result, _, coverage = _trend_with_real_prices(monkeypatch, tmp_path, priced=True, stocks=stocks)
    assert result is True and coverage is None
    quality = inspect_selection_inputs(tmp_path / "data", "2026-12-01")
    assert (quality.expected_count, quality.price_count, quality.supply_count) == (2, 2, 2)
    assert quality.ready


def test_missing_target_day_prices_is_reported_as_price_cause_without_provider_calls(monkeypatch, tmp_path):
    result, reason, coverage = _trend_with_real_prices(monkeypatch, tmp_path, priced=False)
    assert result is False
    assert reason == "supply_prices_missing"
    assert coverage == {"target_valid": 2, "window_complete": 0, "required": 2, "expected": 2, "priced": 0}


def test_missing_prices_skip_kis_and_toss_even_when_target_day_is_short(monkeypatch, tmp_path):
    """[INFRA-123] 종가가 기준보다 적으면 성공할 수 없으므로 공급자 요청 한도를 쓰지 않는다."""
    monkeypatch.setattr(init_data, "collect_kis_supply", lambda *_a, **_k: pytest.fail("KIS 를 부르면 안 된다"))
    result, reason, coverage = _trend_with_real_prices(
        monkeypatch, tmp_path, priced=False, stocks=("000001", "000002", "000003"))
    assert result is False and reason == "supply_prices_missing"
    assert coverage == {"target_valid": 2, "window_complete": 0, "required": 3, "expected": 3, "priced": 0}


def test_leftover_cooldown_without_candidates_is_not_reported_as_provider_cooldown(monkeypatch, tmp_path):
    import time as time_module

    from services.update_diagnostics import diagnostic_run, supply_failure_reason

    monkeypatch.setattr(init_data, "valid_price_tickers", _REAL_VALID_PRICE_TICKERS)
    path = tmp_path / "supply.csv"
    pd.DataFrame([{"date": "2026-12-01", "ticker": "000001", "foreign_buy": 0, "inst_buy": 0}]).to_csv(path, index=False)
    monkeypatch.setattr(init_data, "shared_state", types.SimpleNamespace(STOP_REQUESTED=False))
    monkeypatch.setattr(init_data, "read_supply_backfill_history", lambda *_a, **_k: ({}, time_module.time() + 600))
    monkeypatch.setattr(init_data, "_collect_toss_trend_rows_for_ticker", lambda *_: pytest.fail("후보가 없다"))
    with diagnostic_run("run"):
        assert not init_data._backfill_institutional_trend_from_toss(
            tickers_set={"000001"}, file_path=str(path), expected_latest_dt=datetime.datetime(2026, 12, 1),
        )
        assert supply_failure_reason() == "supply_prices_missing"
    assert _toss_events(tmp_path, "toss_backfill")[-1][1]["reason"] == "candidate_exhausted"


def test_toss_backfill_skips_window_requests_when_priced_tickers_cannot_reach_threshold(monkeypatch, tmp_path):
    monkeypatch.setattr(init_data, "valid_price_tickers", _REAL_VALID_PRICE_TICKERS)
    names = [f"{i:06d}" for i in range(1, 11)]
    pd.DataFrame({"date": "2026-12-01", "ticker": names[:5], "close": 100}).to_csv(tmp_path / "daily_prices.csv", index=False)
    path = tmp_path / "supply.csv"
    pd.DataFrame([{"date": "2026-12-01", "ticker": t, "foreign_buy": 0, "inst_buy": 0} for t in names]).to_csv(path, index=False)
    monkeypatch.setattr(init_data, "shared_state", types.SimpleNamespace(STOP_REQUESTED=False))
    monkeypatch.setattr(init_data, "_collect_toss_trend_rows_for_ticker", lambda *_: pytest.fail("채울 수 없는 기준에 요청을 쓰지 않는다"))
    assert not init_data._backfill_institutional_trend_from_toss(
        tickers_set=set(names), file_path=str(path), expected_latest_dt=datetime.datetime(2026, 12, 1),
    )


def _forced_refresh_case(monkeypatch, tmp_path, pykrx_frame):
    """[INFRA-127] 12-02 03:23 강제 갱신 재현. 구간의 평일 가격이 모두 저장된 상태에서 12-01 을 강제 갱신한다.
    yfinance 는 기준일 두 종목 중 한 종목만 준다."""
    from services.update_diagnostics import diagnostic_run, price_refresh_details

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "korean_stocks_list.csv").write_text(
        "ticker,market\n005930,KOSPI\n000660,KOSPI\n", encoding="utf-8",
    )
    output = data_dir / "daily_prices.csv"
    days = ["2026-11-25", "2026-11-26", "2026-11-27", "2026-11-30", "2026-12-01"]
    pd.DataFrame([
        {"date": d, "ticker": t, "open": 1, "high": 1, "low": 1, "close": 100, "volume": 1, "trading_value": 100}
        for d in days for t in ("005930", "000660")
    ]).to_csv(output, index=False)
    original = output.read_bytes()

    target = datetime.datetime(2026, 12, 1)
    fetched = []

    def get_market_ohlcv(day, **_k):
        fetched.append(day)
        return pykrx_frame(day) if callable(pykrx_frame) else pykrx_frame

    monkeypatch.setitem(sys.modules, "pykrx", types.SimpleNamespace(
        stock=types.SimpleNamespace(get_market_ohlcv=get_market_ohlcv)))
    bar = pd.DataFrame({"Open": [1], "High": [1], "Low": [1], "Close": [105], "Volume": [10]},
                       index=pd.DatetimeIndex(["2026-12-01"]))
    fake_yf = types.ModuleType("yfinance")
    fake_yf.download = lambda *_a, **_k: pd.concat({"005930.KS": bar}, axis=1)
    monkeypatch.setitem(sys.modules, "yfinance", fake_yf)
    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr(init_data.shared_state, "STOP_REQUESTED", False)
    monkeypatch.setattr(init_data, "get_last_trading_date", lambda reference_date=None: ("20261201", target))
    monkeypatch.setattr(init_data, "log", lambda *_a, **_k: None)
    monkeypatch.setattr(init_data.time, "sleep", lambda _s: None)

    with diagnostic_run("run-1"):
        result = init_data.create_daily_prices(target_date="2026-12-01", force=True)
        details = price_refresh_details()
    return result, fetched, output, original, details


def test_forced_refresh_refetches_stored_past_days_from_pykrx(monkeypatch, tmp_path):
    """[INFRA-127] 강제 갱신은 저장된 과거 거래일도 pykrx 로 다시 받고, yfinance 로 넘어가지 않는다."""
    frame = _krx_ohlcv_frame({"005930": (1, 1, 1, 200), "000660": (1, 1, 1, 300)})
    result, fetched, output, _, details = _forced_refresh_case(monkeypatch, tmp_path, frame)

    assert result is True
    assert fetched == ["20261126", "20261127", "20261130", "20261201"]
    saved = pd.read_csv(output, dtype={"ticker": str})
    target_rows = saved[saved["date"].eq("2026-12-01")].set_index("ticker")["close"].to_dict()
    assert target_rows == {"005930": 200, "000660": 300}
    assert "pykrx_fallback" not in details and details["pykrx_target_valid"] == 2
    assert saved.loc[saved["date"].eq("2026-11-25"), "close"].tolist() == [100, 100]  # 구간 밖 날짜는 그대로


def test_forced_refresh_does_not_replace_valid_stored_close_with_invalid_one(monkeypatch, tmp_path):
    """[INFRA-127] 다시 받은 저장 날짜에서 일부 종목 종가가 0 으로 오면 그 종목은 기존 유효 가격을 유지한다."""
    frame = _krx_ohlcv_frame({"005930": (1, 1, 1, 200), "000660": (0, 0, 0, 0)})
    result, _, output, _, details = _forced_refresh_case(monkeypatch, tmp_path, frame)

    assert result is True
    saved = pd.read_csv(output, dtype={"ticker": str})
    recent = saved[saved["date"].ge("2026-11-26")]
    assert recent.groupby("ticker")["close"].apply(set).to_dict() == {"005930": {200}, "000660": {100}}
    assert details["kept_existing_valid_rows"] == 4
    assert not saved.duplicated(["date", "ticker"]).any()


def test_forced_refresh_without_target_day_from_pykrx_is_not_reported_as_refreshed(monkeypatch, tmp_path):
    """[INFRA-127] 리뷰 지적: pykrx 가 과거 평일만 주고 기준일을 주지 않으면, 파일에 옛 기준일 행이 있어도
    갱신 성공으로 끝내지 않고 기준일만 yfinance 로 다시 받는다(여기서는 기준 미달이라 실패·기존 행 보존)."""
    frame = _krx_ohlcv_frame({"005930": (1, 1, 1, 100), "000660": (1, 1, 1, 100)})
    result, fetched, output, _, details = _forced_refresh_case(
        monkeypatch, tmp_path, lambda day: pd.DataFrame() if day == "20261201" else frame)

    assert result is False and len(fetched) == 4
    assert details["pykrx_fallback"] == "pykrx_target_missing" and details["failure"] == "provider_shortfall"
    saved = pd.read_csv(output, dtype={"ticker": str})
    assert saved.loc[saved["date"].eq("2026-12-01"), "close"].tolist() == [100, 100]


def test_forced_refresh_with_empty_pykrx_keeps_prices_and_records_branch(monkeypatch, tmp_path):
    """[INFRA-127] pykrx 가 빈 응답이면 yfinance 로 넘어가고, 기준일 일부 종목만 오면 기존 가격을 그대로 둔다."""
    result, fetched, output, original, details = _forced_refresh_case(monkeypatch, tmp_path, pd.DataFrame())

    assert result is False
    assert len(fetched) == 4
    assert output.read_bytes() == original
    assert details == {
        "force": 1, "trade_date": "2026-12-01",
        "pykrx_fallback": "pykrx_no_rows", "yfinance_processed": 2,
        "yfinance_target_valid": 1, "yfinance_expected": 2, "failure": "provider_shortfall",
    }


def test_yfinance_save_failure_is_not_reported_as_provider_failure(monkeypatch, tmp_path):
    from services.update_diagnostics import diagnostic_run, price_refresh_details

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "korean_stocks_list.csv").write_text("ticker,market\n005930,KOSPI\n", encoding="utf-8")
    bar = pd.DataFrame({"Open": [1], "High": [1], "Low": [1], "Close": [105], "Volume": [10]},
                       index=pd.DatetimeIndex(["2026-12-01"]))
    fake_yf = types.ModuleType("yfinance")
    fake_yf.download = lambda *_a, **_k: pd.concat({"005930.KS": bar}, axis=1)
    monkeypatch.setitem(sys.modules, "yfinance", fake_yf)
    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr(init_data.shared_state, "STOP_REQUESTED", False)
    monkeypatch.setattr(init_data, "_merge_save_csv", lambda *_a, **_k: (_ for _ in ()).throw(OSError("disk")))

    day = datetime.datetime(2026, 12, 1)
    with diagnostic_run("run-1"):
        init_data.start_price_refresh()
        assert init_data.fetch_prices_yfinance(day, day, str(data_dir / "daily_prices.csv")) is False
        assert price_refresh_details()["failure"] == "save_failed"


def test_supply_failure_keeps_kis_state_next_to_provider_reason(monkeypatch, tmp_path):
    """[INFRA-127] KIS 비활성에서 Toss 보강이 실패하면 상태에 「KIS 비활성」과 Toss 사유·부족 수가 함께 남는다."""
    from services.update_diagnostics import diagnostic_run, supply_failure_coverage, supply_failure_reason

    for name in ("KIS_SUPPLY_MODE", "KIS_APP_KEY", "KIS_APP_SECRET"):
        monkeypatch.delenv(name, raising=False)
    with diagnostic_run("run-127"):
        result, _ = _run_trend_with_fake_krx(monkeypatch, tmp_path, lambda: None, toss_rows=[])
        reason, coverage = supply_failure_reason(), supply_failure_coverage()
    assert result is False
    assert reason == "supply_coverage_shortfall"
    assert coverage["kis_mode"] == "off" and coverage["kis_reason"] == "disabled" and coverage["kis_valid_rows"] == 0
    assert {"target_valid", "window_complete", "required", "expected", "priced"} <= set(coverage)


@pytest.mark.parametrize("case, failure", [("stop", "stopped"), ("timeout", "provider_timeout"),
                                           ("bad_list", "universe_missing")])
def test_yfinance_failure_kinds_are_recorded_at_source(monkeypatch, tmp_path, case, failure):
    """[INFRA-127] 중단·시간 초과·종목 리스트 오류는 각각 다른 실패 종류로 남고 기존 파일은 그대로다."""
    from services.update_diagnostics import diagnostic_run, price_refresh_details

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    stocks = data_dir / "korean_stocks_list.csv"
    if case == "bad_list":
        stocks.write_bytes(b"\xff\xfe\x00bad")
    else:
        stocks.write_text("ticker,market\n005930,KOSPI\n", encoding="utf-8")
    output = data_dir / "daily_prices.csv"
    output.write_text("date,ticker,close\n2026-12-01,005930,100\n", encoding="utf-8")
    bar = pd.DataFrame({"Open": [1], "High": [1], "Low": [1], "Close": [105], "Volume": [10]},
                       index=pd.DatetimeIndex(["2026-12-01"]))
    fake_yf = types.ModuleType("yfinance")
    fake_yf.download = lambda *_a, **_k: pd.concat({"005930.KS": bar}, axis=1)
    monkeypatch.setitem(sys.modules, "yfinance", fake_yf)
    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr(init_data.shared_state, "STOP_REQUESTED", case == "stop")
    monkeypatch.setattr(init_data, "log", lambda *_a, **_k: None)

    if case == "timeout":
        clock = iter(range(0, 10**9, 1000))  # 호출마다 1000초씩 흘러 첫 청크 전에 실행 시간 한도를 넘는다
        monkeypatch.setattr(init_data.time, "time", lambda: next(clock))

    day = datetime.datetime(2026, 12, 1)
    with diagnostic_run("run-1"):
        init_data.start_price_refresh()
        result = init_data.fetch_prices_yfinance(day, day, str(output))
        details = price_refresh_details()
    assert result is False and details["failure"] == failure
    assert output.read_text(encoding="utf-8") == "date,ticker,close\n2026-12-01,005930,100\n"


def test_create_daily_prices_setup_error_is_classified_not_raised(monkeypatch):
    """[INFRA-127] 수집 구간을 정하기 전 오류는 UnboundLocalError 로 빠지지 않고 setup_error 로 남는다."""
    from services.update_diagnostics import diagnostic_run, price_refresh_details

    monkeypatch.setitem(sys.modules, "pykrx", types.SimpleNamespace(stock=object()))
    monkeypatch.setattr(init_data, "log", lambda *_a, **_k: None)
    with diagnostic_run("run-1"):
        assert init_data.create_daily_prices(target_date="2026/12/01", force=True) is False
        assert price_refresh_details()["failure"] == "setup_error"


def _trend_with_krx_lists(monkeypatch, tmp_path, *, now, institution_count, foreign_count=10, total=10, kis_rows=()):
    """[INFRA-131] 2026-12-01 기준 수급 수집 한 번. KRX 일괄 조회는 외국인 목록에 앞의 foreign_count 종목,
    기관 목록에 앞의 institution_count 종목을 싣는다(None 이면 조회 실패). kis_rows 는 KIS 보강이 돌려줄 행이다."""
    from services.update_diagnostics import diagnostic_run, supply_failure_coverage, supply_failure_reason

    class _Clock(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromisoformat(now).replace(tzinfo=tz)

    tickers = [f"{number:06d}" for number in range(1, total + 1)]
    window = ["2026-11-25", "2026-11-26", "2026-11-27", "2026-11-30", "2026-12-01"]
    data_dir = tmp_path / "data"
    data_dir.mkdir(exist_ok=True)
    pd.DataFrame({"ticker": tickers}).to_csv(data_dir / "korean_stocks_list.csv", index=False)
    pd.DataFrame([{"date": day, "ticker": ticker, "open": 9, "high": 11, "low": 8, "close": 10, "volume": 5}
                  for day in window for ticker in tickers]).to_csv(data_dir / "daily_prices.csv", index=False)
    bulk_calls = []

    class _Stock:
        @staticmethod
        def get_market_net_purchases_of_equities_by_ticker(start, _end, _market, investor):
            bulk_calls.append((start, investor))
            if institution_count is None:
                raise ConnectionError("KRX 응답 없음")
            names = tickers[:foreign_count] if investor == "외국인" else tickers[:institution_count]
            return pd.DataFrame({"순매수거래대금": [100] * len(names)}, index=names)

    kis_calls = []

    def kis(*_args, **_kwargs):
        kis_calls.append(1)
        return list(kis_rows)

    toss = types.ModuleType("engine.toss_collector")
    toss.TossCollector = lambda: types.SimpleNamespace(
        cooling_down=False, last_request_outcome="not_configured", get_investor_trend=lambda *_a, **_k: None)
    monkeypatch.setitem(sys.modules, "engine.toss_collector", toss)
    monkeypatch.setitem(sys.modules, "pykrx", types.SimpleNamespace(stock=_Stock))
    monkeypatch.setattr(init_data, "collect_kis_supply", kis)
    monkeypatch.setattr(init_data, "valid_price_tickers", _REAL_VALID_PRICE_TICKERS)
    monkeypatch.setattr(init_data, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr(init_data, "datetime", _Clock)
    monkeypatch.setattr(init_data, "shared_state", types.SimpleNamespace(STOP_REQUESTED=False))
    monkeypatch.setattr(init_data.time, "sleep", lambda _s: None)
    monkeypatch.setattr(init_data, "get_last_trading_date",
                        lambda reference_date=None: ("20261201", datetime.datetime(2026, 12, 1)))
    with diagnostic_run("run-131"):
        result = init_data.create_institutional_trend(target_date="2026-12-01")
        path = data_dir / "all_institutional_trend_data.csv"
        saved = pd.read_csv(path, dtype={"ticker": str, "date": str}) if path.exists() else pd.DataFrame()
        return result, supply_failure_reason(), supply_failure_coverage(), saved, (bulk_calls, kis_calls)


def test_same_day_regular_session_supply_is_used_as_live_and_replaced_once_final(monkeypatch, tmp_path):
    """[INFRA-131] 12-02 17:00 재현. 기관 행이 외국인 행의 87% 미만인 당일 자료는 정규장 기준의 잠정치다.
    기다리지 않고 진행하되 _live 로 표시하고, 기준일이 지난 다음 실행이 확정값으로 바꾼다."""
    result, _, _, saved, _ = _trend_with_krx_lists(monkeypatch, tmp_path, now="2026-12-01T17:00:00", institution_count=8)

    assert result is True
    today = saved.loc[saved["date"].eq("2026-12-01")].set_index("ticker")
    assert set(today["source"]) == {"pykrx_live"} and len(today) == 10
    # 기관 목록에 없던 두 종목의 기관 순매수는 0 이다
    assert today.loc[["000009", "000010"], ["foreign_buy", "inst_buy"]].values.tolist() == [[100, 0], [100, 0]]
    assert set(saved.loc[saved["date"].ne("2026-12-01"), "source"]) == {"pykrx"}

    # 다음 날: 잠정 행이 든 날짜를 다시 받아 확정값으로 덮는다
    result, _, _, saved, (bulk_calls, _) = _trend_with_krx_lists(
        monkeypatch, tmp_path, now="2026-12-02T03:00:00", institution_count=10)

    assert result is True and ("20261201", "외국인") in bulk_calls
    assert set(saved["source"]) == {"pykrx"}
    assert saved.loc[saved["date"].eq("2026-12-01"), "inst_buy"].tolist() == [100] * 10


def test_same_day_rerun_with_nothing_to_fetch_is_not_reported_as_pending(monkeypatch, tmp_path):
    """[INFRA-131] 당일 자료가 이미 다 있어 이번 실행이 일괄 조회를 하지 않으면 「미게시」로 실패하지 않는다."""
    for _ in range(2):
        result, _, _, saved, _ = _trend_with_krx_lists(monkeypatch, tmp_path, now="2026-12-01T20:00:00", institution_count=10)
        assert result is True and set(saved["source"]) == {"pykrx"}


def test_tickers_listed_for_neither_investor_stay_missing(monkeypatch, tmp_path):
    """[INFRA-131] 두 목록 모두에 없는 종목(우선주처럼 목록에 실리지 않는 종목)은 0 으로 보지 않는다.
    12-02 KIS 대조에서 그런 7종목 중 3종목에 외국인 거래가 있었다."""
    result, reason, coverage, saved, _ = _trend_with_krx_lists(
        monkeypatch, tmp_path, now="2026-12-02T03:00:00", institution_count=8, foreign_count=8)

    assert result is False and reason == "supply_coverage_shortfall"
    assert coverage["target_valid"] == 8 and set(saved["ticker"]) == {f"{n:06d}" for n in range(1, 9)}


def test_same_day_bulk_failure_falls_back_to_kis_and_is_pending_only_if_that_is_not_enough(monkeypatch, tmp_path):
    """[INFRA-131] 당일 KRX 일괄 조회가 비었거나 실패하면(미게시·장애·접속 제한) 기다리지 않고 KIS 로 채운다.
    KIS 로도 기준을 못 채우면 미게시 사유로 남겨 정기 실행이 다시 시도하게 한다."""
    window = ["2026-11-25", "2026-11-26", "2026-11-27", "2026-11-30", "2026-12-01"]
    rows = [{"date": day, "ticker": f"{n:06d}", "foreign_buy": 1_000_000, "inst_buy": -2_000_000, "source": "kis_rounded"}
            for day in window for n in range(1, 10)]

    result, _, _, saved, (_, kis_calls) = _trend_with_krx_lists(
        monkeypatch, tmp_path, now="2026-12-01T17:00:00", institution_count=None, kis_rows=rows)
    assert result is True and kis_calls == [1]
    assert set(saved["source"]) == {"kis_rounded"} and len(saved) == 45

    other = tmp_path / "second"
    other.mkdir()
    result, reason, coverage, saved, (_, kis_calls) = _trend_with_krx_lists(
        monkeypatch, other, now="2026-12-01T17:00:00", institution_count=None)
    assert result is False and reason == "supply_source_pending" and kis_calls == [1]
    assert coverage["target_valid"] == 0 and saved.empty
    assert _toss_events(other / "data", "supply_pending")[-1][1]["foreign_rows"] == 0
