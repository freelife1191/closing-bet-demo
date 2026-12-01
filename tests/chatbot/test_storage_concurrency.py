#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
[CHAT-033] 한 워커의 스레드들이 같은 저장소 인스턴스를 공유해도 쓰기가 유실되지 않는지 확인한다.
"""

import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import pytest

import chatbot.core as chatbot_core
import chatbot.storage as chatbot_storage
import chatbot.storage_memory_manager as storage_memory_manager
from chatbot.storage_memory_manager import MemoryManager


def _run_threads(targets):
    errors = []

    def _wrap(fn):
        try:
            fn()
        except Exception as error:  # 스레드 안의 예외는 테스트로 올라오지 않으므로 모은다.
            errors.append(error)

    previous = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        threads = [threading.Thread(target=_wrap, args=(fn,)) for fn in targets]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    finally:
        sys.setswitchinterval(previous)
    return errors


def test_memory_update_survives_a_reload_from_another_thread(monkeypatch, tmp_path):
    manager = MemoryManager(user_id="u", data_dir=tmp_path)
    manager.add("k", "old", owner_id="alice")
    readers = []

    class _Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            # update() 가 값을 바꾼 뒤 저장하기 전에 다른 요청 스레드가 view() 로 재적재한다.
            reader = threading.Thread(target=manager.view, args=("alice",))
            reader.start()
            reader.join(0.2)
            readers.append(reader)
            return datetime.fromtimestamp(0, tz)

    monkeypatch.setattr(storage_memory_manager, "datetime", _Clock)
    manager.update("k", "new", owner_id="alice")
    for reader in readers:
        reader.join()

    assert MemoryManager(user_id="v", data_dir=tmp_path).view("alice")["k"]["value"] == "new"


def test_history_manager_threads_keep_every_message(monkeypatch, tmp_path):
    monkeypatch.setattr(chatbot_core, "DATA_DIR", tmp_path)
    manager = chatbot_core.HistoryManager(user_id="u")
    first = manager.create_session(owner_id="alice")
    second = manager.create_session(owner_id="alice")

    def _writer(session_id):
        return lambda: [manager.add_message(session_id, "user", f"{session_id}-{i}") for i in range(20)]

    errors = _run_threads([_writer(first), _writer(second)])

    assert errors == []
    fresh = chatbot_core.HistoryManager(user_id="v")
    assert len(fresh.get_messages(first)) == 20
    assert len(fresh.get_messages(second)) == 20


def test_separate_history_writers_keep_both_turns_in_the_same_session(monkeypatch, tmp_path):
    worker_a = chatbot_storage.HistoryManager('a', data_dir=tmp_path)
    session_id = worker_a.create_session(owner_id='alice')
    worker_b = chatbot_storage.HistoryManager('b', data_dir=tmp_path)
    assert worker_b.get_messages(session_id) == []
    before_first_save = threading.Event()
    second_started = threading.Event()
    second_saved = threading.Event()
    actual_save = worker_a._save

    def pause_first_save():
        before_first_save.set()
        assert second_started.wait(3)
        second_saved.wait(0.25)
        return actual_save()

    def second_turn():
        second_started.set()
        try:
            return worker_b.add_messages(session_id, [('user', 'B 질문'), ('model', 'B 답변')])
        finally:
            second_saved.set()

    monkeypatch.setattr(worker_a, '_save', pause_first_save)
    with ThreadPoolExecutor(max_workers=2) as workers:
        first = workers.submit(worker_a.add_messages, session_id, [('user', 'A 질문'), ('model', 'A 답변')])
        assert before_first_save.wait(3)
        second = workers.submit(second_turn)
        assert first.result(timeout=5) is True
        assert second.result(timeout=5) is True

    for reader in (worker_a, worker_b, chatbot_storage.HistoryManager('fresh', data_dir=tmp_path)):
        messages = [entry['parts'][0]['text'] for entry in reader.get_messages(session_id)]
        assert tuple(messages) in {
            ('A 질문', 'A 답변', 'B 질문', 'B 답변'),
            ('B 질문', 'B 답변', 'A 질문', 'A 답변'),
        }


def test_completed_turn_does_not_recreate_a_session_deleted_during_inference(tmp_path):
    from chatbot.core_command_mixin import CoreCommandMixin

    worker_a = chatbot_storage.HistoryManager('a', data_dir=tmp_path)
    session_id = worker_a.create_session(owner_id='alice')
    worker_b = chatbot_storage.HistoryManager('b', data_dir=tmp_path)
    assert worker_b.delete_session(session_id)
    bot = CoreCommandMixin()
    bot.history = worker_a

    with pytest.raises(RuntimeError, match='기록을 저장하지 못했습니다'):
        bot._persist_chat_history(session_id, '삭제 직전 질문', None, '늦은 답변')
    assert chatbot_storage.HistoryManager('fresh', data_dir=tmp_path).get_session(session_id) is None


def test_reader_does_not_cache_old_history_against_a_newer_disk_signature(monkeypatch, tmp_path):
    writer = chatbot_storage.HistoryManager('writer', data_dir=tmp_path)
    session_id = writer.create_session(owner_id='alice')
    writer.add_message(session_id, 'user', '먼저 저장된 질문')
    reader = chatbot_storage.HistoryManager('reader', data_dir=tmp_path)
    read_snapshot = reader._load
    first_read = threading.Event()
    committed = threading.Event()

    def load_before_another_commit():
        old = read_snapshot()
        monkeypatch.setattr(reader, '_load', read_snapshot)
        first_read.set()
        committed.wait(0.25)
        return old

    def write_during_read():
        writer.add_message(session_id, 'model', '읽는 동안 저장된 답변')
        committed.set()

    monkeypatch.setattr(reader, '_load', load_before_another_commit)
    with ThreadPoolExecutor(max_workers=2) as workers:
        first = workers.submit(reader._reload_sessions, force=True)
        assert first_read.wait(3)
        second = workers.submit(write_during_read)
        first.result(timeout=5)
        second.result(timeout=5)
    messages = [entry['parts'][0]['text'] for entry in reader.get_messages(session_id)]
    assert messages == ['먼저 저장된 질문', '읽는 동안 저장된 답변']


def test_owned_history_does_not_serve_cached_content_during_reload_failure(monkeypatch, tmp_path):
    writer = chatbot_storage.HistoryManager('writer', data_dir=tmp_path)
    session_id = writer.create_session(owner_id='alice')
    writer.add_message(session_id, 'user', '이전 질문')
    reader = chatbot_storage.HistoryManager('reader', data_dir=tmp_path)
    assert reader.get_owned_history(session_id, 'alice') is not None
    writer.add_message(session_id, 'model', '새 답변')

    with monkeypatch.context() as unavailable:
        unavailable.setattr(reader, '_load', lambda: None)
        assert reader.get_owned_history(session_id, 'alice') is None
    snapshot = reader.get_owned_history(session_id, 'alice')
    assert [message['role'] for message in snapshot.messages] == ['user', 'model']


@pytest.mark.parametrize('change', ['clear', 'delete_message'])
def test_history_removal_during_stream_drops_previous_generation(tmp_path, change):
    from types import SimpleNamespace

    from chatbot.chat_handlers import handle_chat_stream
    from chatbot.command_service import clear_current_session_messages
    from chatbot.core_command_mixin import CoreCommandMixin
    from chatbot.core_payload_mixin import CorePayloadMixin
    from chatbot.openai_chat import AISettingsSnapshot

    class Bot(CoreCommandMixin, CorePayloadMixin):
        pass

    bot = Bot()
    bot.history = chatbot_storage.HistoryManager('inference', data_dir=tmp_path)
    session_id = bot.history.create_session(owner_id='alice')
    bot.history.add_message(session_id, 'user', '삭제할 질문')
    created_at = bot.history.get_session(session_id)['created_at']
    other = SimpleNamespace(history=chatbot_storage.HistoryManager('clear', data_dir=tmp_path))

    def provider(**_):
        yield SimpleNamespace(type='response.output_text.delta', delta='늦은 답변')
        if change == 'clear':
            assert clear_current_session_messages(other, session_id)
        else:
            assert other.history.delete_message(session_id, 0)
        assert other.history.add_messages(session_id, [('user', '새 세대 질문'), ('model', '새 세대 답변')])
        yield SimpleNamespace(type='response.completed', response=SimpleNamespace(usage=None))

    client = SimpleNamespace(responses=SimpleNamespace(create=provider))
    bot._resolve_active_client = lambda *_: (client, None)
    def prompt_snapshot(**_):
        snapshot = bot.history.get_owned_history(session_id, 'alice')
        return snapshot.messages, ['검증'], snapshot.generation

    bot._build_chat_payload = prompt_snapshot
    settings = AISettingsSnapshot({'CHATBOT_AI_PROVIDER': 'openai'})
    events = list(handle_chat_stream(bot, '이전 질문', session_id=session_id, owner_id='alice', ai_settings=settings))
    assert events[-1].get('error')
    reader = chatbot_storage.HistoryManager('fresh', data_dir=tmp_path)
    assert reader.get_session(session_id)['created_at'] == created_at
    assert [entry['parts'][0]['text'] for entry in reader.get_messages(session_id)] == ['새 세대 질문', '새 세대 답변']


def test_history_cleared_during_prompt_preparation_is_rejected_before_model_dispatch(tmp_path):
    from types import SimpleNamespace

    from chatbot.chat_handlers import handle_chat_stream
    from chatbot.core_command_mixin import CoreCommandMixin
    from chatbot.core_payload_mixin import CorePayloadMixin
    from chatbot.openai_chat import AISettingsSnapshot

    class Bot(CoreCommandMixin, CorePayloadMixin):
        pass

    bot = Bot()
    bot.history = chatbot_storage.HistoryManager('inference', data_dir=tmp_path)
    session_id = bot.history.create_session(owner_id='alice')
    bot.history.add_message(session_id, 'user', '삭제할 질문')
    writer = chatbot_storage.HistoryManager('clear', data_dir=tmp_path)
    dispatched = []

    def clear_during_preparation():
        assert writer.clear_session_messages(session_id)
        return {}, {}, {}

    def provider(**_):
        dispatched.append(True)
        yield SimpleNamespace(type='response.output_text.delta', delta='늦은 응답')
        yield SimpleNamespace(type='response.completed', response=SimpleNamespace(usage=None))

    bot._resolve_active_client = lambda *_: (SimpleNamespace(responses=SimpleNamespace(create=provider)), None)
    bot._collect_market_context = clear_during_preparation
    bot._build_additional_context = lambda **_: ('', '')
    bot._compose_system_prompt = lambda **_: '검증 프롬프트'
    events = list(handle_chat_stream(bot, '질문', session_id=session_id, owner_id='alice',
                                     ai_settings=AISettingsSnapshot({'CHATBOT_AI_PROVIDER': 'openai'})))
    assert events[-1].get('error')
    assert dispatched == []


def test_legacy_session_without_creation_time_gets_sqlite_generation_after_migration(tmp_path):
    (tmp_path / 'chatbot_history.json').write_text(json.dumps({
        'legacy': {'id': 'legacy', 'owner_id': 'alice', 'messages': []},
    }), encoding='utf-8')
    first = chatbot_storage.HistoryManager('first', data_dir=tmp_path)
    second = chatbot_storage.HistoryManager('second', data_dir=tmp_path)
    generation = first.get_owned_history('legacy', 'alice').generation
    assert generation
    assert generation == second.get_owned_history('legacy', 'alice').generation


def test_message_write_failure_is_distinct_from_a_missing_index(monkeypatch, tmp_path):
    manager = chatbot_storage.HistoryManager('writer', data_dir=tmp_path)
    session_id = manager.create_session(owner_id='alice')
    manager.add_message(session_id, 'user', '남겨야 할 질문')
    assert manager.delete_message(session_id, 1) is False

    monkeypatch.setattr(chatbot_storage, 'apply_history_session_deltas_in_sqlite', lambda *args, **kwargs: False)
    with pytest.raises(RuntimeError, match='chat message delete was not persisted'):
        manager.delete_message(session_id, 0)
    assert manager.get_messages(session_id)[0]['parts'][0]['text'] == '남겨야 할 질문'


def test_failed_delta_save_does_not_delete_another_workers_session(monkeypatch, tmp_path):
    from chatbot.storage_sqlite_history import upsert_history_session_with_messages

    monkeypatch.setattr(chatbot_core, "DATA_DIR", tmp_path)
    worker_b = chatbot_core.HistoryManager(user_id="b")
    own = worker_b.create_session(owner_id="bob")
    created = {}

    def _fail_after_other_worker_writes(*args, **kwargs):
        # 작업 트리의 새 잠금을 사용하지 않는 기존 SQLite 작성자가 먼저 커밋한 상태를 만든다.
        created["id"] = "other-session"
        assert upsert_history_session_with_messages(worker_b.db_path, {
            "id": created["id"], "owner_id": "alice",
            "messages": [{"role": "user", "parts": [{"text": "다른 워커의 대화"}]}],
        }, chatbot_storage.logger)
        return False

    monkeypatch.setattr(chatbot_storage, "apply_history_session_deltas_in_sqlite", _fail_after_other_worker_writes)
    assert worker_b.add_message(own, "user", "저장 실패") is None

    fresh = chatbot_core.HistoryManager(user_id="c")
    assert fresh.get_messages(created["id"])


def test_sqlite_read_failure_does_not_overwrite_sqlite_with_legacy_json(monkeypatch, tmp_path):
    monkeypatch.setattr(chatbot_core, "DATA_DIR", tmp_path)
    writer = chatbot_core.HistoryManager(user_id="w")
    kept = writer.create_session(owner_id="alice")
    writer.add_message(kept, "user", "SQLite 에만 있는 대화")
    (tmp_path / "chatbot_history.json").write_text(
        json.dumps({"legacy": {"id": "legacy", "title": "", "messages": [], "owner_id": None}}),
        encoding="utf-8",
    )

    real_load = chatbot_storage.load_history_sessions_from_sqlite
    monkeypatch.setattr(chatbot_storage, "load_history_sessions_from_sqlite", lambda *a, **k: None)
    chatbot_core.HistoryManager(user_id="x")
    monkeypatch.setattr(chatbot_storage, "load_history_sessions_from_sqlite", real_load)

    assert chatbot_core.HistoryManager(user_id="y").get_messages(kept)


def test_failed_delta_save_does_not_leave_the_change_in_this_workers_view(monkeypatch, tmp_path):
    monkeypatch.setattr(chatbot_core, "DATA_DIR", tmp_path)
    manager = chatbot_core.HistoryManager(user_id="u")
    session_id = manager.create_session(owner_id="alice")
    manager.add_message(session_id, "user", "m1")

    monkeypatch.setattr(chatbot_storage, "apply_history_session_deltas_in_sqlite", lambda *a, **k: False)
    manager.delete_session(session_id)

    # 저장되지 않은 삭제가 이 워커의 응답에 남으면 DB 와 다른 상태로 계속 응답한다.
    assert manager.get_messages(session_id)[0]["parts"][0]["text"] == "m1"


def test_failed_reload_does_not_write_a_stale_copy(monkeypatch, tmp_path):
    monkeypatch.setattr(chatbot_core, "DATA_DIR", tmp_path)
    reader = chatbot_core.HistoryManager(user_id="r")
    session_id = reader.create_session(owner_id="alice")
    reader.add_message(session_id, "user", "m1")
    writer = chatbot_core.HistoryManager(user_id="w")
    writer.add_message(session_id, "user", "m2")

    real_load = chatbot_storage.load_history_sessions_from_sqlite
    monkeypatch.setattr(chatbot_storage, "load_history_sessions_from_sqlite", lambda *a, **k: None)
    reader.add_message(session_id, "user", "m3")
    monkeypatch.setattr(chatbot_storage, "load_history_sessions_from_sqlite", real_load)

    texts = [m["parts"][0]["text"] for m in chatbot_core.HistoryManager(user_id="v").get_messages(session_id)]
    assert texts == ["m1", "m2"]
    # 읽기가 회복되면 같은 인스턴스가 DB 를 다시 읽고 쓰기를 재개한다.
    reader.add_message(session_id, "user", "m4")
    texts = [m["parts"][0]["text"] for m in chatbot_core.HistoryManager(user_id="v").get_messages(session_id)]
    assert texts == ["m1", "m2", "m4"]


def test_read_failure_at_startup_does_not_write_a_stale_copy(monkeypatch, tmp_path):
    monkeypatch.setattr(chatbot_core, "DATA_DIR", tmp_path)
    writer = chatbot_core.HistoryManager(user_id="w")
    session_id = writer.create_session(owner_id="alice")
    writer.add_message(session_id, "user", "m1")

    real_load = chatbot_storage.load_history_sessions_from_sqlite
    monkeypatch.setattr(chatbot_storage, "load_history_sessions_from_sqlite", lambda *a, **k: None)
    booted = chatbot_core.HistoryManager(user_id="b")
    booted.add_message(session_id, "user", "lost")
    monkeypatch.setattr(chatbot_storage, "load_history_sessions_from_sqlite", real_load)

    booted.add_message(session_id, "user", "m2")
    texts = [m["parts"][0]["text"] for m in chatbot_core.HistoryManager(user_id="v").get_messages(session_id)]
    assert texts == ["m1", "m2"]
