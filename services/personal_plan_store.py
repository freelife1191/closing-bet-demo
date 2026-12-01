#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""개인 플랜의 자격과 사용 경로를 서버 재시작 사이에 보존한다."""

import fcntl
import hashlib
import json
import logging
import os
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from math import ceil
from pathlib import Path
from typing import NamedTuple
from uuid import uuid4

from cryptography.fernet import Fernet, InvalidToken

from services.sqlite_utils import build_sqlite_pragmas, connect_sqlite

logger = logging.getLogger(__name__)
_PRAGMAS = build_sqlite_pragmas(busy_timeout_ms=2_000)
_MIN_INTERVAL_SECONDS = 1
_REQUEST_RETENTION_SECONDS = 86_400


class AdmissionDecision(NamedTuple):
    state: str
    retry_after: int | None = None


@dataclass(frozen=True)
class PersonalConnection:
    connection_id: str
    owner_id: str = field(repr=False)
    registration_id: str = field(repr=False)
    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    expires_at: int
    version: int
    use_for_chat: bool


class PersonalPlanStore:
    def __init__(self, path: Path, encryption_key: bytes) -> None:
        self.path = path
        self._db_uri = path.absolute().as_uri() + '?mode=rw'
        self._cipher = Fernet(encryption_key)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
        with self._open() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('''CREATE TABLE IF NOT EXISTS personal_connections (
                owner_id TEXT PRIMARY KEY NOT NULL,
                connection_id TEXT NOT NULL UNIQUE,
                credentials BLOB NOT NULL,
                expires_at INTEGER NOT NULL,
                version INTEGER NOT NULL,
                use_for_chat INTEGER NOT NULL CHECK(use_for_chat IN (0, 1))
            )''')
            columns = {column[1] for column in db.execute('PRAGMA table_info(personal_connections)')}
            for name in ('paused_until', 'next_dispatch_at'):
                if name not in columns:
                    db.execute(f'ALTER TABLE personal_connections ADD COLUMN {name} REAL NOT NULL DEFAULT 0')
            db.execute('''CREATE TABLE IF NOT EXISTS personal_turns (
                owner_id TEXT NOT NULL, request_id TEXT NOT NULL,
                created_at REAL NOT NULL,
                PRIMARY KEY(owner_id, request_id)
            )''')
            db.execute('CREATE INDEX IF NOT EXISTS personal_turn_expiry ON personal_turns(created_at)')
            db.execute('DROP INDEX IF EXISTS personal_turn_owner_recent')

    def _open(self) -> sqlite3.Connection:
        return connect_sqlite(self._db_uri, timeout_seconds=2, pragmas=_PRAGMAS, ensure_parent_dir=False)

    def _encrypt(self, owner_id: str, connection_id: str, registration_id: str, access: str, refresh: str) -> bytes:
        return self._cipher.encrypt(json.dumps([owner_id, connection_id, registration_id, access, refresh]).encode())

    def connect(self, owner_id: str, registration_id: str, access: str, refresh: str, expires_at: int) -> str:
        """검증 완료된 등록만 받은 뒤 기존 연결을 교체하고 개인 선택을 초기화한다."""
        connection_id = uuid4().hex
        credentials = self._encrypt(owner_id, connection_id, registration_id, access, refresh)
        with self._open() as db:
            db.execute('''INSERT INTO personal_connections(owner_id, connection_id, credentials, expires_at, version, use_for_chat)
                VALUES (?, ?, ?, ?, 1, 0)
                ON CONFLICT(owner_id) DO UPDATE SET connection_id=excluded.connection_id,
                credentials=excluded.credentials, expires_at=excluded.expires_at, version=1, use_for_chat=0,
                paused_until=0, next_dispatch_at=0''',
                (owner_id, connection_id, credentials, expires_at))
        return connection_id

    def get(self, owner_id: str) -> PersonalConnection | None:
        with self._open() as db:
            row = self._get_row(db, owner_id)
        if row is None:
            return None
        return self._decode_connection(owner_id, row)

    def _get_row(self, db: sqlite3.Connection, owner_id: str) -> tuple[str, bytes, int, int, int] | None:
        return db.execute('''SELECT connection_id, credentials, expires_at, version, use_for_chat
            FROM personal_connections WHERE owner_id=?''', (owner_id,)).fetchone()

    def _decode_connection(self, owner_id: str, row: tuple[str, bytes, int, int, int]) -> PersonalConnection:
        connection_id, encrypted, expires, version, selected = row
        owner, connection, registration, access, refresh = json.loads(self._cipher.decrypt(encrypted))
        if (owner, connection) != (owner_id, connection_id):
            logger.warning('개인 AI 연결 데이터의 소유권이 일치하지 않습니다.')
            raise InvalidToken
        return PersonalConnection(connection, owner, registration, access, refresh, expires, version, bool(selected))

    def select(self, connection_id: str, owner_id: str, enabled: bool) -> bool:
        with self._open() as db:
            return db.execute('''UPDATE personal_connections SET use_for_chat=?
                WHERE owner_id=? AND connection_id=?''', (int(enabled), owner_id, connection_id)).rowcount == 1

    def disconnect(self, owner_id: str) -> bool:
        with self._open() as db:
            return db.execute('DELETE FROM personal_connections WHERE owner_id=?', (owner_id,)).rowcount == 1

    def delete_owner(self, owner_id: str) -> bool:
        """계정 삭제는 연결과 중복 발신 이력을 함께 지운다. 호출자가 소유자 잠금을 잡는다."""
        with self._open() as db:
            db.execute('DELETE FROM personal_connections WHERE owner_id=?', (owner_id,))
            db.execute('DELETE FROM personal_turns WHERE owner_id=?', (owner_id,))
        return True

    def refresh(self, snapshot: PersonalConnection, access: str, refresh: str, expires_at: int) -> bool:
        credentials = self._encrypt(snapshot.owner_id, snapshot.connection_id, snapshot.registration_id, access, refresh)
        with self._open() as db:
            return db.execute('''UPDATE personal_connections SET credentials=?, expires_at=?, version=version+1
                WHERE owner_id=? AND connection_id=? AND version=?''', (credentials, expires_at, snapshot.owner_id,
                  snapshot.connection_id, snapshot.version)).rowcount == 1

    def _connection_state(
        self, db: sqlite3.Connection, owner_id: str, expected: tuple[str, int, int], now: float,
    ) -> AdmissionDecision:
        row = db.execute('SELECT connection_id, version, expires_at, use_for_chat, paused_until, next_dispatch_at '
                         'FROM personal_connections '
                         'WHERE owner_id=?', (owner_id,)).fetchone()
        if row is None or row[:3] != expected or row[2] <= now:
            return AdmissionDecision('changed')
        if not row[3]:
            return AdmissionDecision('not_selected')
        if row[4] > now:
            return AdmissionDecision('rate_limited', ceil(row[4] - now))
        return AdmissionDecision('busy' if row[5] > now else 'accepted')

    def _turn_state(
        self, db: sqlite3.Connection, owner_id: str, expected: tuple[str, int, int], request_id: str, now: float,
    ) -> AdmissionDecision:
        decision = self._connection_state(db, owner_id, expected, now)
        if decision.state in {'accepted', 'busy'} and db.execute(
            'SELECT 1 FROM personal_turns WHERE owner_id=? AND request_id=? AND created_at>?',
            (owner_id, request_id, now - _REQUEST_RETENTION_SECONDS),
        ).fetchone():
            return AdmissionDecision('duplicate')
        return decision

    def begin_dispatch(self, snapshot: PersonalConnection, request_id: str, *, clock: Callable[[], float]) -> AdmissionDecision:
        with self._open() as db:
            db.execute('BEGIN IMMEDIATE')
            now = clock()
            decision = self._turn_state(
                db, snapshot.owner_id, (snapshot.connection_id, snapshot.version, snapshot.expires_at), request_id, now,
            )
            if decision.state != 'accepted':
                return decision
            db.execute('DELETE FROM personal_turns WHERE rowid IN (SELECT rowid FROM personal_turns '
                       'WHERE created_at<=? LIMIT 50)', (now - _REQUEST_RETENTION_SECONDS,))
            db.execute('INSERT INTO personal_turns(owner_id, request_id, created_at) VALUES (?, ?, ?) '
                       'ON CONFLICT(owner_id, request_id) DO UPDATE SET created_at=excluded.created_at',
                       (snapshot.owner_id, request_id, now))
            db.execute('UPDATE personal_connections SET next_dispatch_at=? WHERE owner_id=? AND connection_id=?',
                       (now + _MIN_INTERVAL_SECONDS, snapshot.owner_id, snapshot.connection_id))
        return decision

    def pause_dispatch(self, snapshot: PersonalConnection, *, until: float) -> None:
        with self._open() as db:
            db.execute('UPDATE personal_connections SET paused_until=MAX(paused_until, ?) '
                       'WHERE owner_id=? AND connection_id=?', (until, snapshot.owner_id, snapshot.connection_id))

    @contextmanager
    def try_lock_owner(self, owner_id: str) -> Iterator[bool]:
        directory = self.path.with_name(self.path.name + '.turn-locks')
        directory.mkdir(mode=0o700, exist_ok=True)
        digest = hashlib.sha256(owner_id.encode()).hexdigest()
        fd = os.open(directory / digest, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
                return
            yield True
        finally:
            os.close(fd)

    @contextmanager
    def hold_turn(
        self, owner_id: str, request_id: str, *, clock: Callable[[], float],
    ) -> Iterator[tuple[AdmissionDecision, PersonalConnection | None]]:
        """한 연결에서 자격과 승인 상태를 읽고, 승인된 경우 개인 턴 잠금을 유지한다."""
        with ExitStack() as lock:
            with self._open() as db:
                row = self._get_row(db, owner_id)
                if row is None or row[2] <= clock():
                    decision = AdmissionDecision('changed')
                elif not lock.enter_context(self.try_lock_owner(owner_id)):
                    decision = AdmissionDecision('busy')
                else:
                    connection_id, _, expires, version, _ = row
                    decision = self._turn_state(db, owner_id, (connection_id, version, expires), request_id, clock())
            connection = self._decode_connection(owner_id, row) if row is not None and decision.state == 'accepted' else None
            yield decision, connection
