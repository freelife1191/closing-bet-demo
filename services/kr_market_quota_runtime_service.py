#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
KR Market Quota Runtime Service
"""

from __future__ import annotations

import fcntl
import hashlib
import logging
import os
import threading
from typing import Callable

logger = logging.getLogger(__name__)


class QuotaFileLock:
    """쿼터 파일의 읽기·수정을 워커 사이에서도 직렬화한다."""

    def __init__(self, path: str) -> None:
        self.path = path
        self._thread_lock = threading.Lock()
        self._fd: int | None = None

    def __enter__(self):
        self._thread_lock.acquire()
        try:
            self._fd = os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            fcntl.flock(self._fd, fcntl.LOCK_EX)
            return self
        except BaseException:
            if self._fd is not None:
                os.close(self._fd)
                self._fd = None
            self._thread_lock.release()
            raise

    def __exit__(self, *_args):
        try:
            if self._fd is not None:
                os.close(self._fd)
                self._fd = None
        finally:
            self._thread_lock.release()


class QuotaReservation:
    def __init__(self, fd: int, path: str, quota_lock: QuotaFileLock) -> None:
        self._fd: int | None = fd
        self._path = path
        self._quota_lock = quota_lock
        self._close_lock = threading.Lock()

    def close(self) -> None:
        with self._close_lock:
            if self._fd is None:
                return
            try:
                with self._quota_lock:
                    try:
                        os.unlink(self._path)
                    except FileNotFoundError:
                        logger.info("Quota reservation file was already removed")
            except OSError as error:
                logger.warning("Quota reservation cleanup failed: %s", error)
            finally:
                os.close(self._fd)
                self._fd = None


def reserve_user_usage(
    *, usage_key: str, max_free_usage: int, quota_lock: QuotaFileLock,
    load_quota_data_unlocked: Callable, load_json_file: Callable, data_dir: str,
) -> QuotaReservation | None:
    """남은 사용량 중 하나를 프로세스 종료 시 자동 해제되는 잠금으로 예약한다."""
    with quota_lock:
        used = int(load_quota_data_unlocked(load_json_file=load_json_file).get(usage_key, 0))
        remaining = max(0, max_free_usage - used)
        if not remaining:
            return None
        slot_dir = os.path.join(data_dir, 'quota_slots')
        os.makedirs(slot_dir, mode=0o700, exist_ok=True)
        key_hash = hashlib.sha256(usage_key.encode('utf-8')).hexdigest()
        active = 0
        candidate_path = None
        for number in range(max_free_usage):
            path = os.path.join(slot_dir, f'{key_hash}-{number}.lock')
            try:
                fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW)
            except FileNotFoundError:
                candidate_path = candidate_path or path
                continue
            try:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    active += 1
                    continue
                os.unlink(path)
                candidate_path = candidate_path or path
            finally:
                os.close(fd)
        if candidate_path is None or active >= remaining:
            return None
        fd = os.open(candidate_path, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BaseException:
            os.close(fd)
            os.unlink(candidate_path)
            raise
        return QuotaReservation(fd, candidate_path, quota_lock)


def get_user_usage(
    *,
    usage_key: str | None,
    quota_lock,
    load_quota_data_unlocked: Callable,
    load_json_file: Callable[[str], dict],
) -> int:
    """사용자 사용량 조회."""
    if not usage_key:
        return 0

    with quota_lock:
        quota_data = load_quota_data_unlocked(load_json_file=load_json_file)
        return int(quota_data.get(usage_key, 0))


def increment_user_usage(
    *,
    usage_key: str | None,
    quota_lock,
    load_quota_data_unlocked: Callable,
    save_quota_data_unlocked: Callable,
    load_json_file: Callable[[str], dict],
    atomic_write_text: Callable[[str, str], None],
    quota_file_path: str,
) -> int:
    """사용자 사용량 증가."""
    if not usage_key:
        return 0

    with quota_lock:
        quota_data = load_quota_data_unlocked(load_json_file=load_json_file)
        current_usage = int(quota_data.get(usage_key, 0))
        new_usage = current_usage + 1
        quota_data[usage_key] = new_usage
        save_quota_data_unlocked(
            quota_data=quota_data,
            atomic_write_text=atomic_write_text,
            quota_file_path=quota_file_path,
        )
        return int(new_usage)


# 충전 이력을 사용량과 같은 파일에 둔다. load_quota_data_unlocked 가 모든 값을
# safe_usage_count 로 정수화하므로 날짜를 문자열로 넣으면 0 으로 뭉개져 제한이 매번
# 통과된다. 그래서 20260907 형태의 정수로 적는다. 이 접두사는 사용량 키(이메일 또는
# anon_ 로 시작하는 익명 ID)와 충돌하지 않는다.
RECHARGE_DAY_PREFIX = "recharge_day:"


def recharge_user_usage(
    *,
    usage_key: str | None,
    amount: int,
    today: int,
    quota_lock,
    load_quota_data_unlocked: Callable,
    save_quota_data_unlocked: Callable,
    load_json_file: Callable[[str], dict],
    atomic_write_text: Callable[[str, str], None],
    quota_file_path: str,
) -> tuple[int, bool]:
    """사용자 사용량을 amount 만큼 감소(충전)한다. 하루 한 번만 허용한다.

    돌려주는 두 번째 값은 실제로 충전했는지 여부다. 부르는 자리가 그것을 보고 안내
    문구를 고른다. 사용량만 돌려주면 거절과 「이미 0회」를 구분할 수 없다.
    """
    if not usage_key:
        return 0, False

    day_key = f"{RECHARGE_DAY_PREFIX}{usage_key}"
    with quota_lock:
        quota_data = load_quota_data_unlocked(load_json_file=load_json_file)
        current_usage = int(quota_data.get(usage_key, 0))
        if int(quota_data.get(day_key, 0)) >= int(today):
            return current_usage, False

        new_usage = max(0, current_usage - int(amount))
        quota_data[usage_key] = new_usage
        quota_data[day_key] = int(today)
        save_quota_data_unlocked(
            quota_data=quota_data,
            atomic_write_text=atomic_write_text,
            quota_file_path=quota_file_path,
        )
    return int(new_usage), True


def delete_user_usage(
    *,
    usage_key: str | None,
    quota_lock,
    load_quota_data_unlocked: Callable,
    save_quota_data_unlocked: Callable,
    load_json_file: Callable[[str], dict],
    atomic_write_text: Callable[[str, str], None],
    quota_file_path: str,
) -> bool:
    """사용량과 충전 날짜를 함께 지운다([FE-045]). 지울 것이 없어도 True 다."""
    if not usage_key:
        return False

    day_key = f"{RECHARGE_DAY_PREFIX}{usage_key}"
    with quota_lock:
        quota_data = load_quota_data_unlocked(load_json_file=load_json_file)
        if usage_key not in quota_data and day_key not in quota_data:
            return True
        quota_data.pop(usage_key, None)
        quota_data.pop(day_key, None)
        save_quota_data_unlocked(
            quota_data=quota_data,
            atomic_write_text=atomic_write_text,
            quota_file_path=quota_file_path,
        )
    return True
