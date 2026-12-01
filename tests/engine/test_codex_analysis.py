import asyncio
import json
from importlib import import_module

import pytest

from engine import codex_subscription
from engine.llm_analyzer import LLMAnalyzer
from engine.vcp_ai_analyzer import VCPMultiAIAnalyzer


def test_legacy_report_provider_cannot_enable_codex(monkeypatch):
    config_module = import_module('engine.config')
    monkeypatch.setattr(config_module, 'read_ai_settings', lambda: {'LLM_PROVIDER': 'codex'})
    assert config_module.report_settings_snapshot()['provider'] == 'gemini'


def test_report_uses_codex_only_when_selected(monkeypatch):
    values = {'ADMIN_CODEX_REPORT_ENABLED': 'true', 'ADMIN_CODEX_EFFORT': 'high'}
    monkeypatch.setattr(import_module('engine.config'), 'read_ai_settings', lambda: dict(values))
    requests = []

    def run(prompt, *, timeout, effort):
        requests.append((prompt, timeout, effort))
        return '리포트 결과'

    monkeypatch.setattr(codex_subscription, 'run_codex', run)
    analyzer = LLMAnalyzer()
    assert analyzer.provider == 'codex'
    values['ADMIN_CODEX_EFFORT'] = 'low'
    assert asyncio.run(analyzer._execute_llm_call('리포트 입력', 30)) == '리포트 결과'
    assert requests == [('리포트 입력', 30, 'high')]


@pytest.mark.parametrize('confidence', [75, 150])
def test_vcp_codex_uses_existing_result_slot_and_validates_output(monkeypatch, confidence):
    requests = []

    def run(prompt, *, model, effort):
        requests.append((model, effort))
        return json.dumps({'action': 'HOLD', 'confidence': confidence, 'reason': '검증용 근거'})

    monkeypatch.setattr(codex_subscription, 'run_codex', run)
    analyzer = VCPMultiAIAnalyzer({
        'ADMIN_CODEX_VCP_ENABLED': 'true', 'ADMIN_CODEX_VCP_MODEL': 'gpt-6.2-sol', 'ADMIN_CODEX_EFFORT': 'high',
    })
    assert analyzer.get_available_providers() == ['codex']
    result = asyncio.run(analyzer.analyze_stock('검증 종목', {'ticker': '000001'}))
    assert requests == [('gpt-6.2-sol', 'high')]
    recommendation = result['gpt_recommendation']
    if confidence > 100:
        assert recommendation is None
    else:
        assert recommendation['provider'] == 'codex'
        assert recommendation['model'] == 'gpt-6.2-sol'
        assert recommendation['reasoning_effort'] == 'high'
        assert recommendation['input_key']


def test_codex_usage_limit_skips_the_next_cli_call(monkeypatch, tmp_path):
    from types import SimpleNamespace

    monkeypatch.setattr(codex_subscription.shutil, 'which', lambda _: '/fixture/codex')
    monkeypatch.setattr(codex_subscription.tempfile, 'gettempdir', lambda: str(tmp_path))
    calls = []

    def run(args, **kwargs):
        calls.append(args[1])
        if args[1] == 'login':
            return SimpleNamespace(returncode=0, stdout='Logged in using ChatGPT', stderr='')
        return SimpleNamespace(returncode=1, stdout='', stderr='429 usage limit')

    monkeypatch.setattr(codex_subscription.subprocess, 'run', run)
    with pytest.raises(ValueError, match='사용량 제한에 도달'):
        codex_subscription.run_codex('fixture')
    with pytest.raises(ValueError, match='제한 대기'):
        codex_subscription.run_codex('fixture')
    assert calls == ['login', 'exec']


def test_removed_codex_switch_does_not_reuse_inherited_value(monkeypatch, tmp_path):
    from engine.openai_profiles import read_ai_settings
    from services import common_env_service

    config_file = tmp_path / 'settings.env'
    config_file.write_text('CHATBOT_AI_PROVIDER=gemini\n', encoding='utf-8')
    monkeypatch.setattr(common_env_service, 'resolve_env_path', lambda: str(config_file))
    for name in ('ADMIN_CODEX_CHAT_ENABLED', 'ADMIN_CODEX_REPORT_ENABLED', 'ADMIN_CODEX_VCP_ENABLED'):
        monkeypatch.setenv(name, 'true')
    settings = read_ai_settings()
    assert not any(key.startswith('ADMIN_CODEX_') for key in settings)

def test_codex_vcp_requires_explicit_model():
    with pytest.raises(ValueError, match='ADMIN_CODEX_VCP_MODEL'):
        VCPMultiAIAnalyzer({'ADMIN_CODEX_VCP_ENABLED': 'true'})


def test_vcp_codex_settings_require_model_when_switching_on(tmp_path):
    from services.common_env_service import update_env_file

    env = tmp_path / 'settings.env'
    env.write_text('ADMIN_CODEX_VCP_ENABLED=false\n', encoding='utf-8')
    result = update_env_file(str(env), {'ADMIN_CODEX_VCP_ENABLED': 'true'}, {})
    assert result['rejected']['ADMIN_CODEX_VCP_ENABLED'] == 'invalid_value'
    assert 'ADMIN_CODEX_VCP_ENABLED=false' in env.read_text()
    result = update_env_file(str(env), {'ADMIN_CODEX_VCP_ENABLED': 'true', 'ADMIN_CODEX_VCP_MODEL': 'fixture-model'}, {})
    assert not result['rejected']
    assert 'ADMIN_CODEX_VCP_MODEL=fixture-model' in env.read_text()
