#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
챗봇 SQLite 스토리지 공통 유틸
"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path
from typing import Callable, TypeVar

from services.sqlite_ready_gate import SqliteReadyGate, run_with_schema_recovery
from services.sqlite_utils import (
    build_sqlite_pragmas,
    connect_sqlite,
    is_sqlite_missing_table_error,
    run_sqlite_with_retry,
    sqlite_db_path_exists,
)


_SQLITE_INIT_PRAGMAS = build_sqlite_pragmas(
    busy_timeout_ms=30_000,
    include_foreign_keys=True,
)
_SQLITE_SESSION_PRAGMAS = build_sqlite_pragmas(
    busy_timeout_ms=30_000,
    include_foreign_keys=True,
    base_pragmas=("PRAGMA temp_store=MEMORY", "PRAGMA cache_size=-8000"),
)
_SQLITE_TIMEOUT_SECONDS = 30
_SQLITE_RETRY_ATTEMPTS = 2
_SQLITE_RETRY_DELAY_SECONDS = 0.03
_SCHEMA_GATE = SqliteReadyGate()
_SCHEMA_READY_LOCK = _SCHEMA_GATE.lock
_SCHEMA_READY_CONDITION = _SCHEMA_GATE.condition
_SCHEMA_READY_DB_PATHS = _SCHEMA_GATE.ready_keys
_SCHEMA_READY_MAX_ENTRIES = 2_048
_SCHEMA_INIT_IN_PROGRESS = _SCHEMA_GATE.in_progress_keys
_T = TypeVar("_T")


def resolve_chatbot_storage_db_path(data_dir: Path) -> Path:
    return data_dir / "chatbot_storage.db"


def _is_duplicate_column_error(error: Exception) -> bool:
    if not isinstance(error, sqlite3.OperationalError):
        return False
    return "duplicate column name" in str(error).lower()


def _load_table_columns(cursor: sqlite3.Cursor, table_name: str) -> set[str]:
    rows = cursor.execute(f"PRAGMA table_info({table_name})").fetchall()
    columns: set[str] = set()
    for row in rows:
        if len(row) < 2:
            continue
        columns.add(str(row[1]))
    return columns


def _ensure_chatbot_sessions_columns(
    cursor: sqlite3.Cursor,
    logger: logging.Logger,
) -> None:
    columns = _load_table_columns(cursor, "chatbot_sessions")
    for column in ("messages_hash", "history_generation"):
        if column in columns:
            continue
        try:
            cursor.execute(f"ALTER TABLE chatbot_sessions ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
        except sqlite3.OperationalError as error:
            if not _is_duplicate_column_error(error):
                logger.error("Failed to migrate chatbot_sessions.%s: %s", column, error)
                raise


def _drop_redundant_chatbot_messages_index(
    cursor: sqlite3.Cursor,
    logger: logging.Logger,
) -> None:
    try:
        cursor.execute("DROP INDEX IF EXISTS idx_chatbot_messages_session_idx")
    except sqlite3.OperationalError as error:
        logger.error(f"Failed to drop redundant chatbot_messages index: {error}")
        raise


def _ensure_chatbot_memories_owner_column(
    cursor: sqlite3.Cursor,
    logger: logging.Logger,
) -> None:
    """chatbot_memories 의 기본 키를 (owner_id, memory_key) 로 옮긴다.

    SQLite 는 기본 키를 ALTER TABLE 로 바꾸지 못하므로 테이블을 다시 만든다.
    기존 행은 소유자를 알 수 없으므로 공용('')으로 옮긴다. 공용은 프롬프트에도
    /memory view 에도 나타나지 않으므로, 옮기는 것만으로 격리된다.

    문장을 하나씩 실행하고 BEGIN IMMEDIATE 로 감싼다. executescript 는 자기
    문장들을 트랜잭션으로 묶지 않아, 중간에 실패하면 새 빈 테이블과 데이터가 든
    legacy 테이블이 함께 남는다. 그러면 다음 실행에서는 owner_id 가 이미 있어
    이 함수가 그냥 돌아 나오므로 갇힌 데이터를 영영 잃는다.

    잠금을 잡은 뒤 컬럼을 한 번 더 본다. 위의 확인과 이 자리 사이에 다른 워커가
    마이그레이션을 끝냈으면, 그대로 진행하는 것은 이미 옮겨 놓은 테이블을 다시
    legacy 로 되돌리는 일이 된다. gunicorn 워커는 별개 프로세스라 이 모듈의
    _SCHEMA_INIT_IN_PROGRESS 잠금이 걸치지 않는다.
    """
    columns = _load_table_columns(cursor, "chatbot_memories")
    if not columns or "owner_id" in columns:
        return

    try:
        cursor.execute("BEGIN IMMEDIATE")
        if "owner_id" in _load_table_columns(cursor, "chatbot_memories"):
            cursor.execute("ROLLBACK")
            return
        cursor.execute(
            "ALTER TABLE chatbot_memories RENAME TO chatbot_memories_legacy"
        )
        cursor.execute(
            """
            CREATE TABLE chatbot_memories (
                owner_id TEXT NOT NULL DEFAULT '',
                memory_key TEXT NOT NULL,
                value_json TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (owner_id, memory_key)
            )
            """
        )
        cursor.execute(
            """
            INSERT INTO chatbot_memories (owner_id, memory_key, value_json, updated_at)
            SELECT '', memory_key, value_json, updated_at FROM chatbot_memories_legacy
            """
        )
        cursor.execute("DROP TABLE chatbot_memories_legacy")
        cursor.execute("COMMIT")
    except sqlite3.Error as error:
        cursor.connection.rollback()
        logger.error(f"Failed to migrate chatbot_memories.owner_id: {error}")
        raise


def ensure_chatbot_storage_schema(
    db_path: Path,
    logger: logging.Logger,
    *,
    force_recheck: bool = False,
) -> bool:
    db_path_text = str(db_path)
    def _initialize_schema() -> None:
        with connect_sqlite(
            db_path_text,
            timeout_seconds=_SQLITE_TIMEOUT_SECONDS,
            pragmas=_SQLITE_INIT_PRAGMAS,
        ) as conn:
            cursor = conn.cursor()
            cursor.executescript(
                """
                CREATE TABLE IF NOT EXISTS chatbot_sessions (
                    session_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    model_name TEXT NOT NULL,
                    owner_id TEXT,
                    messages_hash TEXT NOT NULL DEFAULT '',
                    history_generation TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS chatbot_messages (
                    session_id TEXT NOT NULL,
                    message_index INTEGER NOT NULL,
                    role TEXT NOT NULL,
                    parts_json TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    PRIMARY KEY (session_id, message_index),
                    FOREIGN KEY (session_id) REFERENCES chatbot_sessions(session_id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS chatbot_memories (
                    owner_id TEXT NOT NULL DEFAULT '',
                    memory_key TEXT NOT NULL,
                    value_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (owner_id, memory_key)
                );
                CREATE INDEX IF NOT EXISTS idx_chatbot_sessions_owner_updated
                ON chatbot_sessions(owner_id, updated_at DESC);
                CREATE INDEX IF NOT EXISTS idx_chatbot_sessions_updated
                ON chatbot_sessions(updated_at DESC);
                """
            )
            _ensure_chatbot_sessions_columns(
                cursor=cursor,
                logger=logger,
            )
            _drop_redundant_chatbot_messages_index(
                cursor=cursor,
                logger=logger,
            )
            _ensure_chatbot_memories_owner_column(
                cursor=cursor,
                logger=logger,
            )
            conn.commit()

    return _SCHEMA_GATE.ensure(
        db_path_text,
        initialize=_initialize_schema,
        db_path_exists=sqlite_db_path_exists,
        run_with_retry=run_sqlite_with_retry,
        retry_attempts=_SQLITE_RETRY_ATTEMPTS,
        retry_delay_seconds=_SQLITE_RETRY_DELAY_SECONDS,
        on_failure=lambda error: logger.error(f"Failed to initialize chatbot SQLite schema: {error}"),
        force_recheck=force_recheck,
        max_ready_entries=_SCHEMA_READY_MAX_ENTRIES,
    )


def run_chatbot_sqlite_with_recovery(
    db_path: Path,
    logger: logging.Logger,
    operation: Callable[[], _T],
    *,
    table_names: tuple[str, ...],
) -> _T:
    """테이블이 없어 실패하면 챗봇 스키마를 강제로 다시 만든 뒤 한 번 더 실행한다."""
    return run_with_schema_recovery(
        operation,
        run_with_retry=run_sqlite_with_retry,
        retry_attempts=_SQLITE_RETRY_ATTEMPTS,
        retry_delay_seconds=_SQLITE_RETRY_DELAY_SECONDS,
        is_missing_table=lambda error: is_sqlite_missing_table_error(error, table_names=table_names),
        recover=lambda: ensure_chatbot_storage_schema(db_path, logger, force_recheck=True),
    )


__all__ = [
    "_SQLITE_INIT_PRAGMAS",
    "_SQLITE_SESSION_PRAGMAS",
    "ensure_chatbot_storage_schema",
    "resolve_chatbot_storage_db_path",
    "run_chatbot_sqlite_with_recovery",
]
