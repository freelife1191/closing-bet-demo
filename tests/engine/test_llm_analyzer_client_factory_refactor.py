#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
LLM analyzer client factory/초기화 분해 회귀 테스트
"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from engine import llm_analyzer
from engine.llm_analyzer_client_factory import resolve_api_key


def test_report_provider_selects_openai_responses(monkeypatch):
    """관리자 설정의 공급자 및 모델을 실제 리포트 호출에 전달한다."""
    calls = []
    monkeypatch.setenv("AI_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("OPENAI_MODEL", "gpt-6.1-terra")
    monkeypatch.setenv("OPENAI_REASONING_EFFORT", "high")
    monkeypatch.setenv("LLM_PROVIDER", "zai")

    def create(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(output_text="report", status="completed")

    monkeypatch.setattr("openai.OpenAI", lambda **_: SimpleNamespace(
        responses=SimpleNamespace(create=create),
    ))
    analyzer = llm_analyzer.LLMAnalyzer()
    assert asyncio.run(analyzer._execute_llm_call("prompt", 3.0)) == "report"
    assert len(calls) == 1
    assert calls[0]["model"] == "gpt-6.1-terra"
    assert calls[0]["input"] == "prompt"
    assert calls[0].get("reasoning") == {"effort": "high"}


def test_report_provider_can_switch_back_to_gemini(monkeypatch):
    """Gemini 선택 시 레거시 공급자보다 화면의 설정을 우선한다."""
    monkeypatch.setenv("AI_PROVIDER", "gemini")
    monkeypatch.setenv("LLM_PROVIDER", "zai")
    monkeypatch.setattr(llm_analyzer.LLMAnalyzer, "_init_client", lambda self: None)
    assert llm_analyzer.LLMAnalyzer().provider == "gemini"


def test_resolve_api_key_prefers_explicit_source():
    config = SimpleNamespace(ZAI_API_KEY="zai-key")
    resolved = resolve_api_key("zai", "explicit-key", config)
    assert resolved == "explicit-key"


def test_resolve_api_key_uses_provider_specific_defaults(monkeypatch):
    """Vertex AI 전환 후 Gemini는 ADC 기반이라 명시적 키가 비어 있어야 한다.

    Vertex가 환경에 구성되어 있으면 'vertex' sentinel, 아니면 '' 반환.
    """
    config = SimpleNamespace(ZAI_API_KEY="zai-key")
    assert resolve_api_key("zai", None, config) == "zai-key"

    # Vertex 미구성 환경: 빈 문자열
    monkeypatch.setattr(
        "engine.genai_client.vertex_configured", lambda: False, raising=False
    )
    assert resolve_api_key("gemini", None, config) == ""

    # Vertex 구성 환경: 'vertex' sentinel
    monkeypatch.setattr(
        "engine.genai_client.vertex_configured", lambda: True, raising=False
    )
    assert resolve_api_key("gemini", None, config) == "vertex"


def test_llm_analyzer_init_skips_zai_creation_when_key_missing(monkeypatch):
    monkeypatch.setenv("AI_PROVIDER", "")
    monkeypatch.setenv("LLM_PROVIDER", "zai")
    monkeypatch.setenv("ZAI_API_KEY", "")

    calls = {"create": 0}

    def _fake_create(self, _api_key):
        calls["create"] += 1

    monkeypatch.setattr(llm_analyzer.LLMAnalyzer, "_create_client", _fake_create, raising=True)

    analyzer = llm_analyzer.LLMAnalyzer()
    assert calls["create"] == 0
    assert analyzer.client is None


def test_analyzer_keeps_snapshot_and_new_worker_reads_saved_settings(tmp_path, monkeypatch):
    from services import common_env_service

    env = tmp_path / ".env"
    env.write_text("AI_PROVIDER=openai\nOPENAI_API_KEY=old-key\nOPENAI_MODEL=old-model\n")
    monkeypatch.setattr(common_env_service, "resolve_env_path", lambda: str(env))
    monkeypatch.setenv("AI_PROVIDER", "gemini")
    monkeypatch.setenv("OPENAI_API_KEY", "stale-key")
    clients = []
    monkeypatch.setattr("openai.OpenAI", lambda **kwargs: clients.append(kwargs) or SimpleNamespace())

    first = llm_analyzer.LLMAnalyzer()
    common_env_service.update_env_file(str(env), {"OPENAI_API_KEY": "new-key"}, {})
    env.write_text(env.read_text().replace("old-model", "new-model"))
    assert first.client is not None
    second = llm_analyzer.LLMAnalyzer()
    assert [client["api_key"] for client in clients] == ["old-key", "new-key"]
    assert first._retry_strategy.get_model_name() == "old-model"
    assert second._retry_strategy.get_model_name() == "new-model"


def test_failed_save_does_not_change_new_analyzer(tmp_path, monkeypatch):
    from services import common_env_service

    env = tmp_path / ".env"
    env.write_text("AI_PROVIDER=openai\nOPENAI_API_KEY=old-key\nOPENAI_MODEL=gpt-6.1-terra\n")
    monkeypatch.setattr(common_env_service, "resolve_env_path", lambda: str(env))
    monkeypatch.delenv("OPENAI_MODEL", raising=False)
    monkeypatch.setattr(common_env_service, "atomic_write_text", lambda *args: (_ for _ in ()).throw(OSError("failed")))
    clients = []
    monkeypatch.setattr("openai.OpenAI", lambda **kwargs: clients.append(kwargs) or SimpleNamespace())
    environ = {"OPENAI_API_KEY": "old-key"}
    with pytest.raises(OSError):
        common_env_service.update_env_file(str(env), {"OPENAI_API_KEY": "new-key"}, environ)
    analyzer = llm_analyzer.LLMAnalyzer()
    assert environ["OPENAI_API_KEY"] == clients[0]["api_key"] == "old-key"
    assert analyzer._retry_strategy.get_model_name() == "gpt-6.1-terra"


def test_removed_key_does_not_reappear_from_worker_environment(tmp_path, monkeypatch):
    from services import common_env_service

    env = tmp_path / ".env"
    env.write_text("AI_PROVIDER=openai\nOPENAI_API_KEY=old-key\n")
    monkeypatch.setattr(common_env_service, "resolve_env_path", lambda: str(env))
    monkeypatch.setenv("OPENAI_API_KEY", "stale-key")
    common_env_service.update_env_file(str(env), {"OPENAI_API_KEY": ""}, {})
    assert llm_analyzer.LLMAnalyzer().client is None


def test_gemini_model_is_fixed_on_each_instance(tmp_path, monkeypatch):
    from services import common_env_service

    env = tmp_path / ".env"
    env.write_text("AI_PROVIDER=gemini\nANALYSIS_GEMINI_MODEL=old-model\n")
    monkeypatch.setattr(common_env_service, "resolve_env_path", lambda: str(env))
    monkeypatch.setattr("engine.genai_client.vertex_configured", lambda: True)
    monkeypatch.setattr("engine.genai_client.build_genai_client", lambda **kwargs: object())
    first = llm_analyzer.LLMAnalyzer()
    env.write_text("AI_PROVIDER=gemini\nANALYSIS_GEMINI_MODEL=new-model\n")
    second = llm_analyzer.LLMAnalyzer()
    assert first._retry_strategy.get_model_name() == "old-model"
    assert second._retry_strategy.get_model_name() == "new-model"


def test_snapshot_reads_complete_atomic_file_during_replacement(tmp_path, monkeypatch):
    from engine.config import report_settings_snapshot
    from services import common_env_service

    env = tmp_path / ".env"
    versions = [
        "AI_PROVIDER=openai\nOPENAI_API_KEY=key-a\nOPENAI_MODEL=model-a\n",
        "AI_PROVIDER=openai\nOPENAI_API_KEY=key-b\nOPENAI_MODEL=model-b\n",
    ]
    env.write_text(versions[0])
    monkeypatch.setattr(common_env_service, "resolve_env_path", lambda: str(env))

    def write_versions():
        for index in range(100):
            common_env_service.atomic_write_text(str(env), versions[index % 2])

    with ThreadPoolExecutor(max_workers=1) as executor:
        writer = executor.submit(write_versions)
        snapshots = [report_settings_snapshot() for _ in range(100)]
        writer.result()
    assert {(item["keys"]["openai"], item["models"]["openai"]) for item in snapshots} <= {
        ("key-a", "model-a"), ("key-b", "model-b"),
    }


def test_ai_settings_snapshot_excludes_unrelated_admin_credentials(tmp_path, monkeypatch):
    from engine.openai_profiles import read_ai_settings
    from services import common_env_service

    env = tmp_path / ".env"
    env.write_text("OPENAI_API_KEY=fixture-openai-key\nADMIN_API_TOKEN=fixture-admin-token\n")
    monkeypatch.setattr(common_env_service, "resolve_env_path", lambda: str(env))

    settings = read_ai_settings()

    assert settings["OPENAI_API_KEY"] == "fixture-openai-key"
    assert "ADMIN_API_TOKEN" not in settings
    assert "fixture-openai-key" not in repr(settings)
