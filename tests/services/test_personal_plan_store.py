import sqlite3

import pytest
from cryptography.fernet import Fernet

from services.personal_plan_store import PersonalPlanStore


def test_admission_opens_one_sqlite_connection_and_busy_requests_never_decrypt(monkeypatch, tmp_path):
    from services.personal_plan_chat import PersonalPlanUnavailable, StoredPersonalPlanBackend

    store = PersonalPlanStore(tmp_path / 'plan.sqlite3', Fernet.generate_key())
    link = store.connect('owner', 'registration', 'access', 'refresh', 9_999_999_999)
    store.select(link, 'owner', True)
    backend = StoredPersonalPlanBackend(store, lambda _: 'model')
    opened = []
    original_open = store._open

    def open_db():
        opened.append(True)
        return original_open()

    monkeypatch.setattr(store, '_open', open_db)
    turn = backend.admit('owner', 'first', vcp=False)
    try:
        assert len(opened) == 1
        opened.clear()
        def reject_decrypt(*args):
            pytest.fail('진행 중인 사용자의 새 요청은 자격을 복호화할 필요가 없습니다.')
        monkeypatch.setattr(store._cipher, 'decrypt', reject_decrypt)
        with pytest.raises(PersonalPlanUnavailable) as rejected:
            backend.admit('owner', 'overlap', vcp=False)
        assert rejected.value.code == 'PERSONAL_PLAN_BUSY'
        assert len(opened) == 1
    finally:
        turn.release()


def test_released_before_provider_dispatch_is_retryable_but_dispatched_id_is_not(tmp_path):
    from services.personal_plan_chat import PersonalPlanUnavailable, StoredPersonalPlanBackend

    store = PersonalPlanStore(tmp_path / 'plan.sqlite3', Fernet.generate_key())
    link = store.connect('owner', 'registration', 'access', 'refresh', 9_999_999_999)
    store.select(link, 'owner', True)
    backend = StoredPersonalPlanBackend(store, lambda _: 'model')
    backend.admit('owner', 'request', vcp=False).release()
    second = backend.admit('owner', 'request', vcp=False)
    try:
        second.validate()
    finally:
        second.release()
    with pytest.raises(PersonalPlanUnavailable) as rejected:
        backend.admit('owner', 'request', vcp=False)
    assert rejected.value.code == 'PERSONAL_PLAN_DUPLICATE'


def test_backend_refuses_usage_when_user_has_not_selected_personal_plan(tmp_path):
    from services.personal_plan_chat import PersonalPlanUnavailable, StoredPersonalPlanBackend

    store = PersonalPlanStore(tmp_path / 'connections.sqlite3', Fernet.generate_key())
    store.connect('owner', 'registration', 'fixture-access', 'fixture-refresh', 9_999_999_999)
    backend = StoredPersonalPlanBackend(store, lambda vcp: 'model')
    with pytest.raises(PersonalPlanUnavailable) as rejected:
        backend.admit('owner', 'request', vcp=False)
    assert rejected.value.code == 'PERSONAL_PLAN_NOT_SELECTED'


def test_provider_cooldown_is_shared_and_expires(monkeypatch, tmp_path):
    from services import personal_plan_chat

    clock = 100.0
    monkeypatch.setattr(personal_plan_chat, 'time', type('Clock', (), {'time': lambda: clock}))
    path = tmp_path / 'connections.sqlite3'
    key = Fernet.generate_key()
    store = PersonalPlanStore(path, key)
    link = store.connect('owner', 'registration', 'access', 'refresh', 2_000)
    store.select(link, 'owner', True)
    first = personal_plan_chat.StoredPersonalPlanBackend(store, lambda vcp: 'model')
    second = personal_plan_chat.StoredPersonalPlanBackend(PersonalPlanStore(path, key), lambda vcp: 'model')
    turn = first.admit('owner', 'first', vcp=False)
    turn.validate()
    turn.pause(30.0)
    turn.release()
    clock = 102.0
    with pytest.raises(personal_plan_chat.PersonalPlanUnavailable) as failed:
        second.admit('owner', 'second', vcp=True)
    assert failed.value.code == 'PERSONAL_PLAN_RATE_LIMITED'
    clock = 130.0
    second.admit('owner', 'second', vcp=True).release()


def test_minimum_interval_is_measured_from_delayed_provider_dispatch(monkeypatch, tmp_path):
    from services import personal_plan_chat

    clock = 100.0
    monkeypatch.setattr(personal_plan_chat, 'time', type('Clock', (), {'time': lambda: clock}))
    store = PersonalPlanStore(tmp_path / 'plan.sqlite3', Fernet.generate_key())
    link = store.connect('owner', 'registration', 'access', 'refresh', 2_000)
    store.select(link, 'owner', True)
    backend = personal_plan_chat.StoredPersonalPlanBackend(store, lambda _: 'model')
    turn = backend.admit('owner', 'first', vcp=False)
    clock = 120.0
    turn.validate()
    turn.release()
    clock = 120.5
    with pytest.raises(personal_plan_chat.PersonalPlanUnavailable) as rejected:
        backend.admit('owner', 'second', vcp=True)
    assert rejected.value.code == 'PERSONAL_PLAN_BUSY'
    clock = 121.0
    backend.admit('owner', 'second', vcp=True).release()


def test_active_backend_turn_does_not_expire_while_stream_is_open(monkeypatch, tmp_path):
    from services import personal_plan_chat

    clock = 100.0
    monkeypatch.setattr(personal_plan_chat, 'time', type('Clock', (), {'time': lambda: clock}))
    path = tmp_path / 'connections.sqlite3'
    key = Fernet.generate_key()
    store = PersonalPlanStore(path, key)
    link = store.connect('owner', 'registration', 'fixture-access', 'fixture-refresh', 2_000)
    store.select(link, 'owner', True)
    first = personal_plan_chat.StoredPersonalPlanBackend(store, lambda vcp: 'model')
    second = personal_plan_chat.StoredPersonalPlanBackend(PersonalPlanStore(path, key), lambda vcp: 'model')
    turn = first.admit('owner', 'first', vcp=False)
    try:
        clock = 300.0
        with pytest.raises(personal_plan_chat.PersonalPlanUnavailable) as failed:
            second.admit('owner', 'next', vcp=False)
        assert failed.value.code == 'PERSONAL_PLAN_BUSY'
    finally:
        turn.release()
    second.admit('owner', 'next', vcp=False).release()


def test_restart_recovers_only_the_owning_accounts_connection(tmp_path):
    path = tmp_path / 'connections.sqlite3'
    key = Fernet.generate_key()
    first = PersonalPlanStore(path, key)
    connection = first.connect('app-owner-a', 'registration-a', 'access-fixture', 'refresh-fixture', 2_000)
    first.select(connection, 'app-owner-a', True)

    restored = PersonalPlanStore(path, key)
    assert path.stat().st_mode & 0o777 == 0o600
    assert restored.get('app-owner-a').use_for_chat
    assert restored.get('app-owner-b') is None
    assert restored.get('app-owner-a').refresh_token == 'refresh-fixture'
    with sqlite3.connect(path) as conn:
        assert b'refresh-fixture' not in conn.execute('SELECT credentials FROM personal_connections').fetchone()[0]


def test_disconnect_wins_against_older_refresh(tmp_path):
    path = tmp_path / 'connections.sqlite3'
    key = Fernet.generate_key()
    first, other = PersonalPlanStore(path, key), PersonalPlanStore(path, key)
    connection = first.connect('app-owner-a', 'registration-a', 'access-fixture', 'refresh-fixture', 2_000)
    snapshot = other.get('app-owner-a')
    assert snapshot.connection_id == connection
    assert first.disconnect('app-owner-a')
    assert not other.refresh(snapshot, 'late-access', 'late-refresh', 3_000)
    assert other.get('app-owner-a') is None
    assert not first.disconnect('app-owner-a')


def test_wrong_key_fails_without_erasing_connection(tmp_path):
    from cryptography.fernet import InvalidToken

    path = tmp_path / 'connections.sqlite3'
    store = PersonalPlanStore(path, Fernet.generate_key())
    store.connect('app-owner', 'registration', 'access-fixture', 'refresh-fixture', 2_000)
    with pytest.raises(InvalidToken):
        PersonalPlanStore(path, Fernet.generate_key()).get('app-owner')
    assert store.get('app-owner').access_token == 'access-fixture'


def test_two_workers_reject_overlap_replay_and_respect_spacing(tmp_path):
    path = tmp_path / 'connections.sqlite3'
    key = Fernet.generate_key()
    first, other = PersonalPlanStore(path, key), PersonalPlanStore(path, key)
    link = first.connect('owner', 'registration', 'access', 'refresh', 200_000)
    first.select(link, 'owner', True)
    current = first.get('owner')
    with first.hold_turn('owner', 'request-a', clock=lambda: 100) as (state, connection):
        assert state.state == 'accepted'
        assert connection == current
        assert first.begin_dispatch(current, 'request-a', clock=lambda: 100).state == 'accepted'
        with other.hold_turn('owner', 'request-b', clock=lambda: 101) as overlapping:
            assert overlapping[0].state == 'busy'
            assert overlapping[1] is None
    for request_id, when, expected in [
        ('request-a', 100, 'duplicate'), ('request-b', 100, 'busy'),
        ('request-b', 101, 'accepted'), ('request-a', 86_500, 'accepted'),
    ]:
        with other.hold_turn('owner', request_id, clock=lambda: when) as (state, connection):
            assert state.state == expected
            assert connection == (current if expected == 'accepted' else None)


def test_worker_exit_releases_os_lock_without_waiting_for_a_lease(tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path

    path = tmp_path / 'connections.sqlite3'
    key = Fernet.generate_key()
    store = PersonalPlanStore(path, key)
    link = store.connect('owner', 'registration', 'access', 'refresh', 2_000)
    store.select(link, 'owner', True)
    snippet = """
import os
import sys
from pathlib import Path
from services.personal_plan_store import PersonalPlanStore
store = PersonalPlanStore(Path(sys.argv[1]), sys.stdin.buffer.read())
with store.hold_turn('owner', 'worker-request', clock=lambda: 100) as (state, _):
    assert state.state == 'accepted'
    os._exit(0)
"""
    repo = Path(__file__).resolve().parents[2]
    subprocess.run([sys.executable, '-c', snippet, str(path)], cwd=repo, input=key,
                   env={**os.environ, 'PYTHONPATH': str(repo)}, check=True, timeout=10)

    with store.hold_turn('owner', 'new-request', clock=lambda: 101) as (state, _):
        assert state.state == 'accepted'


@pytest.mark.parametrize(('change', 'code'), [('deselect', 'PERSONAL_PLAN_NOT_SELECTED'),
                                              ('disconnect', 'PERSONAL_PLAN_RECONNECT'),
                                              ('replace', 'PERSONAL_PLAN_RECONNECT')])
def test_validate_rechecks_connection_after_approval(tmp_path, change, code):
    from services.personal_plan_chat import PersonalPlanUnavailable, StoredPersonalPlanBackend

    store = PersonalPlanStore(tmp_path / 'connections.sqlite3', Fernet.generate_key())
    link = store.connect('owner', 'registration', 'access', 'refresh', 9_999_999_999)
    store.select(link, 'owner', True)
    turn = StoredPersonalPlanBackend(store, lambda vcp: 'model').admit('owner', 'request', vcp=False)
    try:
        if change == 'deselect':
            store.select(link, 'owner', False)
        elif change == 'disconnect':
            store.disconnect('owner')
        else:
            store.connect('owner', 'new-registration', 'new-access', 'new-refresh', 9_999_999_999)
        with pytest.raises(PersonalPlanUnavailable) as rejected:
            turn.validate()
        assert rejected.value.code == code
    finally:
        turn.release()
