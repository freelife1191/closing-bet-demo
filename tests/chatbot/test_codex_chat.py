from pathlib import Path
from types import SimpleNamespace

import pytest

from chatbot import codex_chat
from engine import codex_subscription


@pytest.mark.parametrize('logged_in', [True, False])
def test_codex_uses_chatgpt_login_and_private_text_transport(monkeypatch, tmp_path, logged_in):
    monkeypatch.setattr(codex_subscription.shutil, 'which', lambda _: '/fixture/codex')
    monkeypatch.setattr(codex_subscription.tempfile, 'gettempdir', lambda: str(tmp_path))
    monkeypatch.setenv('OPENAI_API_KEY', 'fixture-api-key')
    monkeypatch.setattr('engine.openai_profiles.read_ai_settings', lambda: {'ADMIN_CODEX_EFFORT': 'high'})
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        assert 'OPENAI_API_KEY' not in kwargs['env']
        if args[1] == 'login':
            login = 'Logged in using ChatGPT' if logged_in else 'Logged in using an API key'
            return SimpleNamespace(returncode=0, stdout=login, stderr='')
        assert '--ignore-user-config' in args and '--ephemeral' in args
        assert 'forced_login_method="chatgpt"' in args
        assert 'model_reasoning_effort="low"' in args
        assert args[args.index('--model') + 1] == 'gpt-6.2-sol'
        assert '저장 질문' in kwargs['input']
        Path(args[args.index('--output-last-message') + 1]).write_text('테스트 답변', encoding='utf-8')
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(codex_subscription.subprocess, 'run', run)
    stream = codex_chat.stream_codex_chat(
        [{'role': 'user', 'parts': [{'text': '저장 질문'}]}], ['새 질문'], 'fixture', None,
        model='gpt-6.2-sol', effort='low',
    )
    if logged_in:
        assert list(stream)[0]['chunk'] == '테스트 답변'
        assert [args[1] for args in calls] == ['login', 'exec']
    else:
        with pytest.raises(ValueError, match='로그인'):
            list(stream)
        assert [args[1] for args in calls] == ['login']
