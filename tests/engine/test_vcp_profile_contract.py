#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import asyncio
from types import SimpleNamespace

import pandas as pd
import pytest

from engine.vcp_ai_analyzer import VCPMultiAIAnalyzer
from services.kr_market_vcp_reanalysis_service import collect_missing_vcp_ai_rows, load_vcp_ai_cache_map


def test_gpt6_uses_responses_with_requested_reasoning_effort():
    calls = []
    client = SimpleNamespace(responses=SimpleNamespace(create=lambda **kw: calls.append(kw) or SimpleNamespace(output_text='{}')))
    analyzer = VCPMultiAIAnalyzer.__new__(VCPMultiAIAnalyzer)
    result = asyncio.run(analyzer._call_openai_chat_json(client=client, model='gpt-6', messages=[{'role': 'user', 'content': 'hi'}], timeout_value=1, max_tokens=100, reasoning_effort='low'))
    assert result == '{}'
    assert calls[0]['reasoning'] == {'effort': 'low'}


async def test_gpt_vcp_credits_exhaustion_stops_repeat_and_paid_fallback(monkeypatch):
    from unittest.mock import AsyncMock

    error = RuntimeError('project credit balance exhausted')
    error.code = 'credit_balance_exhausted'
    analyzer = VCPMultiAIAnalyzer.__new__(VCPMultiAIAnalyzer)
    analyzer.gpt_client = object()
    analyzer.gpt_profile = SimpleNamespace(model='gpt-6-luna', effort='low')
    analyzer.gpt_fallback_profile = SimpleNamespace(model='gpt-6.2-sol', effort='low')
    call = AsyncMock(side_effect=error)
    fallback = AsyncMock()
    monkeypatch.setattr(analyzer, '_call_openai_chat_json', call)
    monkeypatch.setattr(analyzer, '_fallback_from_gpt', fallback)

    assert await analyzer._analyze_with_gpt('가상 종목 A', {}, '가상 입력') is None
    assert await analyzer._analyze_with_gpt('가상 종목 B', {}, '가상 입력') is None
    assert call.await_count == 1
    fallback.assert_not_awaited()


async def test_gpt_vcp_rejects_partial_json_even_if_text_looks_valid():
    import pytest

    analyzer = VCPMultiAIAnalyzer.__new__(VCPMultiAIAnalyzer)
    responses = SimpleNamespace(create=lambda **_: SimpleNamespace(status='incomplete', output_text='{"action":"BUY"}'))
    with pytest.raises(RuntimeError, match='완료'):
        await analyzer._call_openai_chat_json(
            client=SimpleNamespace(responses=responses), model='gpt-6-luna', messages=[{'role': 'user', 'content': '가상 입력'}],
            timeout_value=1, max_tokens=100,
        )


def test_gpt_only_does_not_require_gemini():
    rows = collect_missing_vcp_ai_rows(scoped_df=pd.DataFrame([{'ticker': '000001'}]), ai_data_map={'000001': {'gpt_recommendation': {'action': 'BUY'}}}, second_recommendation_key='gpt_recommendation', require_gemini=False)
    assert rows == []


def test_cache_rejects_stale_model_and_effort_before_searching_other_files(tmp_path):
    import json
    old = {'signal_date': '2026-12-01', 'signals': [{'ticker': '000001', 'gpt_recommendation': {'action': 'BUY', 'model': 'gpt-5', 'reasoning_effort': 'low'}}]}
    new = {'signal_date': '2026-12-01', 'signals': [{'ticker': '000001', 'gpt_recommendation': {'action': 'HOLD', 'model': 'gpt-6', 'reasoning_effort': 'medium'}}]}
    (tmp_path / 'ai_analysis_results_20261201.json').write_text(json.dumps(old))
    (tmp_path / 'ai_analysis_results.json').write_text(json.dumps(new))
    import logging
    _, data = load_vcp_ai_cache_map(target_date='2026-12-01', signals_path=str(tmp_path / 'signals_log.csv'), logger=logging.getLogger(__name__), ticker_filter={'000001'}, required_recommendation_keys={'gpt_recommendation'}, gpt_profile=('gpt-6', 'medium'))
    assert data['000001']['gpt_recommendation']['action'] == 'HOLD'


def test_dated_cache_rejects_payload_with_different_trading_date(tmp_path):
    import json
    import logging

    cache = {'signal_date': '2026-11-30', 'signals': [{'ticker': '000001', 'gpt_recommendation': {'action': 'BUY'}}]}
    (tmp_path / 'ai_analysis_results_20261201.json').write_text(json.dumps(cache))
    exists, data = load_vcp_ai_cache_map(
        target_date='2026-12-01', signals_path=str(tmp_path / 'signals_log.csv'), logger=logging.getLogger(__name__),
    )
    assert not exists
    assert not data


def test_claude_cache_requires_same_prompt_and_valid_result(tmp_path):
    import json
    import logging

    from engine.vcp_claude_analysis import claude_vcp_input_key, claude_vcp_prompt

    base = {'ticker': '000001', 'name': '테스트', 'signal_date': '2020-01-02', 'score': 70, 'entry_price': 100}
    key = claude_vcp_input_key(claude_vcp_prompt({**base, 'current_price': 999}))
    assert key == claude_vcp_input_key(claude_vcp_prompt({**base, 'score': 70.0, 'current_price': 100}))
    changed_key = claude_vcp_input_key(claude_vcp_prompt({**base, 'score': 71}))
    assert changed_key != key

    cache = tmp_path / 'ai_analysis_results_20200102.json'
    recommendation = {'provider': 'claude', 'model': 'claude-sonnet-5-5', 'reasoning_effort': 'low',
                      'action': 'HOLD', 'confidence': 0, 'reason': '수급 확인이 필요합니다.', 'input_key': key}
    for wanted, confidence, usable in [(key, 0, True), (changed_key, 0, False), (key, 101, False)]:
        cache.write_text(json.dumps({'signal_date': '2020-01-02', 'signals': [
            {'ticker': '000001', 'gpt_recommendation': {**recommendation, 'confidence': confidence}},
        ]}))
        _, result = load_vcp_ai_cache_map(
            target_date='2020-01-02', signals_path=str(tmp_path / 'signals_log.csv'), logger=logging.getLogger(__name__),
            gpt_profile=('claude-sonnet-5-5', 'low'), claude_input_keys={'000001': wanted},
        )
        assert ('gpt_recommendation' in result['000001']) is usable


def test_only_gemini_does_not_require_gpt():
    rows = collect_missing_vcp_ai_rows(
        scoped_df=pd.DataFrame([{'ticker': '000001'}]),
        ai_data_map={'000001': {'gemini_recommendation': {'action': 'BUY'}}},
        second_recommendation_key=None,
    )
    assert rows == []


def test_missing_effort_cannot_satisfy_reasoning_profile(tmp_path):
    import json
    import logging

    payload = {'signal_date': '2026-12-01', 'signals': [{'ticker': '000001', 'gpt_recommendation': {'action': 'BUY', 'model': 'gpt-6'}}]}
    (tmp_path / 'ai_analysis_results_20261201.json').write_text(json.dumps(payload))
    exists, data = load_vcp_ai_cache_map(
        target_date='2026-12-01', signals_path=str(tmp_path / 'signals_log.csv'),
        logger=logging.getLogger(__name__), gpt_profile=('gpt-6', 'low'),
    )
    assert exists
    assert 'gpt_recommendation' not in data['000001']


def test_collection_cache_requires_active_gpt_profile(monkeypatch, tmp_path):
    import json
    import logging
    from services import common_update_ai_analysis_service as service

    row = {'ticker': '000001', 'signal_date': '2026-12-01', 'score': 90}
    good = {'action': 'BUY', 'reason': '수급이 안정적이고 거래량이 확인되어 추세가 이어질 가능성이 있습니다.'}
    payload = {'signal_date': '2026-12-01', 'signals': [{**row, 'gemini_recommendation': good, 'gpt_recommendation': {**good, 'model': 'old-model', 'reasoning_effort': 'low'}}]}
    (tmp_path / 'ai_analysis_results_20261201.json').write_text(json.dumps(payload))
    analyzer = SimpleNamespace(providers=['gemini', 'gpt'], gemini_client=object(), second_provider='gpt', gpt_profile=SimpleNamespace(model='gpt-6', effort='low'))
    monkeypatch.setattr(service, 'get_vcp_analyzer', lambda: analyzer)
    result = service.run_ai_analysis_step(target_date='2026-12-01', selected_items=['VCP Signals'], vcp_df=pd.DataFrame([row]), update_item_status=lambda *args: None, shared_state=SimpleNamespace(STOP_REQUESTED=False), logger=logging.getLogger(__name__), data_dir=str(tmp_path))
    assert result.get('error')


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_collection_reuses_only_exact_vcp_payload_and_never_recalls(monkeypatch, tmp_path, provider):
    import json
    import logging
    from engine.vcp_claude_analysis import claude_vcp_input_key, claude_vcp_prompt
    from services import common_update_ai_analysis_service as service

    row = {'ticker': '000001', 'name': '테스트', 'signal_date': '2020-01-02', 'entry_price': 100, 'score': 90}
    model, effort = ('claude-sonnet-5-5', 'low') if provider == 'claude' else ('codex', None)
    recommendation = {
        'provider': provider, 'model': model, 'reasoning_effort': effort, 'action': 'HOLD', 'confidence': 70,
        'reason': '수급이 안정적이고 거래량이 확인되어 추세가 이어질 가능성이 있습니다.',
        'input_key': claude_vcp_input_key(claude_vcp_prompt(row)),
    }
    (tmp_path / 'ai_analysis_results_20200102.json').write_text(json.dumps({
        'signal_date': '2020-01-02', 'signals': [{**row, 'gpt_recommendation': recommendation}],
    }))
    profile = SimpleNamespace(model=model, effort=effort)
    analyzer = SimpleNamespace(providers=[provider], gemini_client=None, second_provider=provider,
                               claude_profile=profile, gpt_profile=profile)
    monkeypatch.setattr(service, 'get_vcp_analyzer', lambda: analyzer)

    def unexpected_call(*_args):
        raise AssertionError('수집 직후 AI 검수는 추가 모델 호출이 없어야 합니다.')

    monkeypatch.setattr(service, 'run_async_analyzer_batch', unexpected_call)
    common = dict(target_date='2020-01-02', selected_items=['VCP Signals'], update_item_status=lambda *_: None,
                  shared_state=SimpleNamespace(STOP_REQUESTED=False), logger=logging.getLogger(__name__), data_dir=str(tmp_path))
    assert service.run_ai_analysis_step(vcp_df=pd.DataFrame([row]), **common) == {'count': 1, 'reused': True}
    stale = service.run_ai_analysis_step(vcp_df=pd.DataFrame([{**row, 'score': 91}]), **common)
    assert stale['count'] == 0 and '필수 VCP 분석 결과' in stale['error']


def test_settings_change_rebuilds_analyzer_without_changing_inflight_instance(monkeypatch):
    import engine.vcp_ai_analyzer as module

    values = {'VCP_AI_PROVIDERS': 'gpt', 'OPENAI_API_KEY': 'first', 'VCP_GPT_MODEL': 'gpt-6-luna'}
    monkeypatch.setattr(module, 'read_ai_settings', lambda: dict(values))
    monkeypatch.setattr(module, 'init_gemini_client', lambda *args, **kwargs: None)
    monkeypatch.setattr(module, 'init_gpt_client', lambda *args, **kwargs: SimpleNamespace(key=kwargs['api_key_override']))
    monkeypatch.setattr(module, 'init_zai_client', lambda *args, **kwargs: None)
    monkeypatch.setattr(module, '_vcp_analyzer', None)
    monkeypatch.setattr(module, '_vcp_settings_key', None)
    first = module.get_vcp_analyzer()
    values.update({'OPENAI_API_KEY': 'second', 'VCP_GPT_MODEL': 'gpt-6.2-sol'})
    second = module.get_vcp_analyzer()
    assert first is not second
    assert (first.gpt_profile.model, first.gpt_client.key) == ('gpt-6-luna', 'first')
    assert (second.gpt_profile.model, second.gpt_client.key) == ('gpt-6.2-sol', 'second')


def test_gpt_only_without_key_fails_reanalysis_even_when_csv_is_valid(monkeypatch, tmp_path):
    import logging
    import engine.vcp_ai_analyzer as analyzer_module
    from services.kr_market_vcp_reanalysis_service import execute_vcp_failed_ai_reanalysis

    analyzer = SimpleNamespace(providers=['gpt'], gemini_client=None, gpt_client=None, second_provider=None)
    monkeypatch.setattr(analyzer_module, 'get_vcp_analyzer', lambda: analyzer)
    signals = pd.DataFrame([{'ticker': '000001', 'signal_date': '2026-12-01', 'ai_action': 'BUY', 'ai_reason': '수급과 추세가 안정적이어서 추가 거래량 확인이 필요합니다.'}])
    status, result = execute_vcp_failed_ai_reanalysis(target_date='2026-12-01', signals_df=signals, signals_path=str(tmp_path / 'signals_log.csv'), update_cache_files=lambda *args: 0, logger=logging.getLogger(__name__))
    assert status == 503
    assert result['status'] == 'error'


def test_historical_vcp_analysis_prompt_uses_signal_date():
    from engine.signal_tracker_ai_helpers import build_ai_batch_payload
    from engine.vcp_ai_analyzer_helpers import build_vcp_prompt
    from app.routes.kr_market_vcp_signal_helpers import _build_vcp_stock_payload

    row = {'ticker': '000001', 'name': '테스트', 'signal_date': '2026-11-20', 'foreign_1d': 5}
    batch = build_ai_batch_payload(pd.DataFrame([row]))[0]
    reanalysis = _build_vcp_stock_payload(row)
    for payload in (batch, reanalysis, row):
        prompt = build_vcp_prompt('테스트', payload)
        assert '2026-11-20' in prompt
        assert '1일(오늘)' not in prompt


def test_historical_vcp_payload_does_not_use_refreshed_current_price():
    from engine.signal_tracker_ai_helpers import build_ai_batch_payload
    from app.routes.kr_market_vcp_signal_helpers import _build_vcp_stock_payload

    row = {'ticker': '000001', 'name': '테스트', 'signal_date': '2020-01-02', 'current_price': 999, 'entry_price': 100}
    assert build_ai_batch_payload(pd.DataFrame([row]))[0]['current_price'] == 100
    assert _build_vcp_stock_payload(row)['current_price'] == 100
    row.pop('entry_price')
    assert 'current_price' not in build_ai_batch_payload(pd.DataFrame([row]))[0]
    assert 'current_price' not in _build_vcp_stock_payload(row)
