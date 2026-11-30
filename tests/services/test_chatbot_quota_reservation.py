#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import json
import os
import signal
import subprocess
import sys
from pathlib import Path

from services.kr_market_quota_runtime_service import QuotaFileLock, reserve_user_usage


def test_reservations_respect_remaining_slots_and_release(tmp_path):
    lock = QuotaFileLock(str(tmp_path / 'user_quota.json.lock'))
    load = lambda **_kwargs: {'user@example.net': 8}
    kwargs = dict(usage_key='user@example.net', max_free_usage=10, quota_lock=lock,
                  load_quota_data_unlocked=load, load_json_file=lambda *_args: {}, data_dir=str(tmp_path))
    first = reserve_user_usage(**kwargs)
    second = reserve_user_usage(**kwargs)
    assert first is not None and second is not None
    assert reserve_user_usage(**kwargs) is None
    first.close()
    replacement = reserve_user_usage(**kwargs)
    assert replacement is not None
    replacement.close()
    second.close()


def test_first_reservation_creates_only_one_slot_file(tmp_path, monkeypatch):
    import services.kr_market_quota_runtime_service as runtime

    opened_slots = []
    original_open = runtime.os.open

    def record_open(path, flags, *args):
        if 'quota_slots' in str(path) and flags & os.O_CREAT:
            opened_slots.append(str(path))
        return original_open(path, flags, *args)

    monkeypatch.setattr(runtime.os, 'open', record_open)
    reservation = reserve_user_usage(
        usage_key='user@example.net', max_free_usage=10, quota_lock=QuotaFileLock(str(tmp_path / 'quota.lock')),
        load_quota_data_unlocked=lambda **_kwargs: {}, load_json_file=lambda *_args: {}, data_dir=str(tmp_path),
    )
    assert reservation is not None
    assert len(opened_slots) == 1
    reservation.close()


def test_reservation_is_released_when_cleanup_lock_cannot_open(tmp_path, monkeypatch):
    import services.kr_market_quota_runtime_service as runtime

    lock_path = str(tmp_path / 'quota.lock')
    lock = QuotaFileLock(lock_path)
    kwargs = dict(usage_key='user@example.net', max_free_usage=1, quota_lock=lock,
                  load_quota_data_unlocked=lambda **_kwargs: {}, load_json_file=lambda *_args: {}, data_dir=str(tmp_path))
    reservation = reserve_user_usage(**kwargs)
    original_open = runtime.os.open

    def fail_lock(path, flags, *args):
        if str(path) == lock_path:
            raise OSError('synthetic lock failure')
        return original_open(path, flags, *args)

    with monkeypatch.context() as failure:
        failure.setattr(runtime.os, 'open', fail_lock)
        reservation.close()
    replacement = reserve_user_usage(**kwargs)
    assert replacement is not None
    replacement.close()
    assert not list((tmp_path / 'quota_slots').glob('*.lock'))


def test_dead_process_releases_reservation(tmp_path):
    script = '''
import sys, time
from services.kr_market_quota_runtime_service import QuotaFileLock, reserve_user_usage
path = sys.argv[1]
reservation = reserve_user_usage(usage_key='user@example.net', max_free_usage=1,
    quota_lock=QuotaFileLock(path + '/quota.lock'), load_quota_data_unlocked=lambda **_: {},
    load_json_file=lambda *_: {}, data_dir=path)
assert reservation is not None
print('ready', flush=True)
time.sleep(30)
'''
    project = Path(__file__).resolve().parents[2]
    env = {'PATH': os.environ.get('PATH', ''), 'PYTHONPATH': str(project), 'SCHEDULER_ENABLED': 'false'}
    process = subprocess.Popen([sys.executable, '-c', script, str(tmp_path)], cwd=tmp_path, env=env,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        assert process.stdout.readline().strip() == 'ready'
        lock = QuotaFileLock(str(tmp_path / 'quota.lock'))
        kwargs = dict(usage_key='user@example.net', max_free_usage=1, quota_lock=lock,
                      load_quota_data_unlocked=lambda **_kwargs: {}, load_json_file=lambda *_args: {},
                      data_dir=str(tmp_path))
        assert reserve_user_usage(**kwargs) is None
        process.send_signal(signal.SIGKILL)
        process.wait(timeout=5)
        reservation = reserve_user_usage(**kwargs)
        assert reservation is not None
        reservation.close()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)


def test_two_processes_do_not_lose_quota_updates(tmp_path):
    script = '''
import json, os, sys
from services.kr_market_quota_runtime_service import QuotaFileLock, increment_user_usage
path, user = sys.argv[1:]
quota_file = path + '/quota.json'
def load(**kwargs):
    try:
        with open(quota_file) as handle: return json.load(handle)
    except FileNotFoundError:
        return {}
def save(quota_data, **kwargs):
    temporary = quota_file + '.tmp'
    with open(temporary, 'w') as handle: json.dump(quota_data, handle)
    os.replace(temporary, quota_file)
lock = QuotaFileLock(path + '/quota.lock')
for _ in range(20):
    increment_user_usage(usage_key=user, quota_lock=lock, load_quota_data_unlocked=load,
        save_quota_data_unlocked=save, load_json_file=lambda *_: {}, atomic_write_text=None,
        quota_file_path=quota_file)
'''
    project = Path(__file__).resolve().parents[2]
    env = {'PATH': os.environ.get('PATH', ''), 'PYTHONPATH': str(project), 'SCHEDULER_ENABLED': 'false'}
    workers = [subprocess.Popen([sys.executable, '-c', script, str(tmp_path), user], cwd=tmp_path, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
               for user in ('first', 'second')]
    for worker in workers:
        _, stderr = worker.communicate(timeout=10)
        assert worker.returncode == 0, stderr
    assert json.loads((tmp_path / 'quota.json').read_text()) == {'first': 20, 'second': 20}
