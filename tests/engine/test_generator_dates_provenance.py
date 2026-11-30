#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import asyncio
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from types import SimpleNamespace

from engine import generator, generator_result_storage as storage, generator_runtime_helpers as helpers


def result(day, quality=None):
    return SimpleNamespace(date=day, total_candidates=0, filtered_count=0, signals=[],
                           by_grade={}, by_market={}, processing_time_ms=0, market_status={},
                           market_summary='', trending_themes=[], input_quality=quality)


def read(path):
    return json.loads(path.read_text())


def test_older_result_never_replaces_latest_even_concurrently(tmp_path):
    days = [date(2026, 9, 1), date(2026, 9, 2)] * 10
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda day: storage.save_result_to_json(result(day), str(tmp_path)), days))
    assert read(tmp_path / 'jongga_v2_latest.json')['date'] == '2026-09-02'
    assert read(tmp_path / 'jongga_v2_results_20260901.json')['date'] == '2026-09-01'


def test_single_update_only_changes_matching_dates(monkeypatch, tmp_path):
    monkeypatch.setattr(storage, 'load_json_payload_from_path', lambda path: read(Path(path)))
    signal = SimpleNamespace(to_dict=lambda: {'stock_code': '1', 'grade': 'A', 'score': 9})
    latest = tmp_path / 'jongga_v2_latest.json'
    daily = tmp_path / 'jongga_v2_results_20260901.json'
    latest.write_text(json.dumps({'date': '2026-09-02', 'signals': [{'stock_code': '1', 'score': 2}]}))
    daily.write_text(json.dumps({'date': '2026-09-01', 'signals': [{'stock_code': '1', 'score': 1}]}))
    storage.update_single_signal_json('1', signal, str(tmp_path), date(2026, 9, 1))
    assert read(latest)['signals'][0]['score'] == 2
    assert read(daily)['signals'][0]['score'] == 9


def test_concurrent_single_updates_preserve_both_signals(monkeypatch, tmp_path):
    monkeypatch.setattr(storage, 'load_json_payload_from_path', lambda path: read(Path(path)))
    payload = {'date': '2026-09-01', 'signals': [
        {'stock_code': code, 'grade': 'A', 'score': 1} for code in ('1', '2')
    ]}
    for name in ('jongga_v2_latest.json', 'jongga_v2_results_20260901.json'):
        (tmp_path / name).write_text(json.dumps(payload))
    def update(code):
        signal = SimpleNamespace(to_dict=lambda: {'stock_code': code, 'grade': 'A', 'score': 9})
        storage.update_single_signal_json(code, signal, str(tmp_path), date(2026, 9, 1))
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(update, ('1', '2')))
    for name in ('jongga_v2_latest.json', 'jongga_v2_results_20260901.json'):
        assert {row['score'] for row in read(tmp_path / name)['signals']} == {9}


def test_single_update_without_matching_payload_does_not_create_files(tmp_path):
    storage.update_single_signal_json('1', SimpleNamespace(), str(tmp_path), date(2026, 9, 1))
    assert not (tmp_path / 'jongga_v2_latest.json').exists()
    assert not (tmp_path / 'jongga_v2_results_20260901.json').exists()


def test_market_gate_receives_target_date(monkeypatch):
    calls = []
    class Gate:
        def analyze(self, target_date=None):
            calls.append(('analyze', target_date))
            return {'status': 'GREEN'}
        def save_analysis(self, value, target_date=None):
            calls.append(('save', target_date))
    monkeypatch.setattr(helpers, 'MarketGate', Gate)
    helpers.run_market_gate_analysis(logger=logging.getLogger(__name__), target_date=date(2026, 9, 1))
    assert calls == [('analyze', '2026-09-01'), ('save', '2026-09-01')]


def test_historical_market_gate_keeps_latest(monkeypatch, tmp_path):
    from engine.market_gate import MarketGate
    gate = MarketGate.__new__(MarketGate)
    gate.data_dir = str(tmp_path)
    gate.analyze = lambda target_date=None: {'status': 'GREEN', 'date': target_date}
    monkeypatch.setattr(helpers, 'MarketGate', lambda: gate)
    latest = tmp_path / 'market_gate.json'
    latest.write_text('{"status":"CURRENT"}')
    helpers.run_market_gate_analysis(logger=logging.getLogger(__name__), target_date=date(2026, 9, 1))
    assert read(latest) == {'status': 'CURRENT'}
    assert read(tmp_path / 'market_gate_20260901.json')['date'] == '2026-09-01'


def test_run_screener_propagates_optional_quality_and_date(monkeypatch, tmp_path):
    class Generator:
        def __init__(self, **kwargs):
            self.scan_stats = {}
            self.llm_analyzer = None
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def generate(self, **kwargs): return []
        def get_summary(self, signals): return {'by_grade': {}, 'by_market': {}}
    async def summary(**kwargs): return ''
    dates = []
    monkeypatch.setattr(generator, 'SignalGenerator', Generator)
    monkeypatch.setattr(generator, '_run_market_gate_analysis_impl', lambda **kw: dates.append(kw.get('target_date')) or {})
    monkeypatch.setattr(generator, '_generate_market_summary_impl', summary)
    monkeypatch.setattr(generator, 'save_result_to_json', lambda value: storage.save_result_to_json(value, str(tmp_path)))
    quality = {'trade_date': '2026-09-01', 'supply_sources': ['fake'], 'approximate': True}
    output = asyncio.run(generator.run_screener(target_date='2026-09-01', input_quality=quality))
    assert output.input_quality == quality
    assert dates == [date(2026, 9, 1)]
    assert read(tmp_path / 'jongga_v2_results_20260901.json')['input_quality'] == quality
    asyncio.run(generator.run_screener(target_date='2026-09-02'))
    assert 'input_quality' not in read(tmp_path / 'jongga_v2_latest.json')
