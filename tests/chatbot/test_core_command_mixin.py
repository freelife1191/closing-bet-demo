#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
CoreCommandMixin 명령 저장 회귀 테스트
"""

import os
import sqlite3
import sys

import pytest

sys.path.insert(
    0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
)

from chatbot.core_command_mixin import CoreCommandMixin
from chatbot.openai_chat import AISettingsSnapshot
from chatbot.session_access import is_ephemeral_command
from chatbot.storage import HistoryManager


class _RecordingHistory:
    def __init__(self):
        self.saved: list[tuple[str, str, str]] = []

    def add_messages(self, session_id, messages, *, require_existing=False, generation=None):
        self.saved.extend((session_id, role, content) for role, content in messages)
        return True


class _CommandBot(CoreCommandMixin):
    def __init__(self):
        self.history = _RecordingHistory()

    def _handle_command(self, command, session_id=None, owner_id=None):
        _ = (session_id, owner_id)
        return f"응답:{command}"


def _run_command(command: str):
    bot = _CommandBot()
    ephemeral = is_ephemeral_command(command, files=None)
    handled, response, error = bot._execute_command(
        user_message=command,
        session_id="s1",
        files=None,
        is_ephemeral=ephemeral,
        owner_id="owner-a",
    )
    return bot, handled, response, error


def test_state_changing_commands_are_persisted_to_history():
    for command in ("/clear", "/model gemini-3.7-flash", "/memory add 메모"):
        bot, handled, response, error = _run_command(command)

        assert handled is True, command
        assert error is None, command
        assert response == f"응답:{command}", command
        assert bot.history.saved == [
            ("s1", "user", command),
            ("s1", "model", f"응답:{command}"),
        ], command


def test_lightweight_commands_leave_no_history():
    for command in ("/status", "/help"):
        bot, handled, _response, error = _run_command(command)

        assert handled is True, command
        assert error is None, command
        assert bot.history.saved == [], command


def test_clear_all_does_not_recreate_history_for_its_own_command():
    bot, handled, response, error = _run_command("/clear all")
    assert handled is True
    assert response == "응답:/clear all"
    assert error is None
    assert bot.history.saved == []


def test_plain_message_is_not_treated_as_command():
    bot, handled, response, error = _run_command("삼성전자 어때?")

    assert handled is False
    assert response is None
    assert error is None
    assert bot.history.saved == []


@pytest.mark.parametrize(('provider', 'owned'), [('openai', True), ('claude', True), ('gemini', False)])
def test_failed_session_preparation_releases_only_request_owned_client(monkeypatch, provider, owned):
    closed = []

    class Client:
        def close(self):
            closed.append(True)

    def fail_session(*_):
        raise OSError('fixture history unavailable')

    bot = _CommandBot()
    monkeypatch.setattr(bot, '_resolve_active_client', lambda *_: (Client(), None))
    monkeypatch.setattr(bot, '_ensure_session_access', fail_session)
    settings = AISettingsSnapshot({'CHATBOT_AI_PROVIDER': provider})
    with pytest.raises(OSError, match='fixture history unavailable'):
        bot._prepare_chat_request('질문', None, 'fixture-model', None, None, 'owner', settings)
    assert closed == ([True] if owned else [])


def test_chat_turn_saves_two_messages_and_refreshes_read_cache_with_one_write(monkeypatch, tmp_path):
    bot = _CommandBot()
    history = bot.history = HistoryManager('fixture', data_dir=tmp_path)
    session = history.create_session(owner_id='google:fixture')
    assert history.get_messages(session) == []
    assert history.get_all_sessions(owner_id='google:fixture') == []
    saves = []
    original_save = history._save

    def save_once():
        saves.append(True)
        return original_save()

    monkeypatch.setattr(history, '_save', save_once)
    bot._persist_chat_history(session, '시장 질문', None, '시장 답변')
    assert saves == [True]
    assert len(history.get_all_sessions(owner_id='google:fixture')) == 1
    restored = HistoryManager('fixture', data_dir=tmp_path)
    for manager in (history, restored):
        messages = manager.get_messages(session)
        assert [item['role'] for item in messages] == ['user', 'model']
        assert [item['parts'][0]['text'] for item in messages] == ['시장 질문', '시장 답변']


def test_chat_turn_rolls_back_both_messages_when_assistant_insert_fails(tmp_path):
    bot = _CommandBot()
    history = bot.history = HistoryManager('fixture', data_dir=tmp_path)
    session = history.create_session(owner_id='google:fixture')
    with sqlite3.connect(history.db_path) as db:
        db.execute("""
            CREATE TRIGGER fixture_reject_model BEFORE INSERT ON chatbot_messages
            WHEN NEW.role = 'model' BEGIN SELECT RAISE(ABORT, 'fixture write failure'); END
        """)
    with pytest.raises(RuntimeError, match='채팅 응답 기록을 저장하지 못했습니다'):
        bot._persist_chat_history(session, '시장 질문', None, '시장 답변')
    assert history.get_messages(session) == []
    assert HistoryManager('fixture', data_dir=tmp_path).get_messages(session) == []
