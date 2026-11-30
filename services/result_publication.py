#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""신호 결과 파일 묶음을 준비하고 중단된 게시를 재생한다."""

from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, nullcontext, AbstractContextManager
from pathlib import Path
from shutil import rmtree
from threading import local
from typing import BinaryIO

logger = logging.getLogger(__name__)

_RESULT_NAME = re.compile(
    r"(?:signals_log\.csv|(?:jongga_v2_latest|jongga_v2_results_[0-9]{8}|vcp_signals_latest"
    r"|(?:kr_ai_analysis|ai_analysis_results)(?:_[0-9]{8})?)\.json)"
)
_HELD = local()
_STAGING_NAME = ".result-publication.pending"
_MANIFEST_NAME = "manifest.json"


def is_result_filename(name: str) -> bool:
    return _RESULT_NAME.fullmatch(name) is not None


def _sync_directory(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_durable(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


def _open_read(path: Path) -> BinaryIO:
    return os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb")


def _digest_file(path: Path) -> str:
    with _open_read(path) as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _clear_staging(staging: Path) -> None:
    rmtree(staging)
    _sync_directory(staging.parent)


def _apply_prepared(directory: Path, staging: Path, manifest: dict[str, str]) -> None:
    if not isinstance(manifest, dict) or any(
        not is_result_filename(name) or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
        for name, digest in manifest.items()
    ):
        logger.error("결과 게시 매니페스트에 잘못된 이름이나 해시가 있습니다.")
        raise ValueError("잘못된 결과 게시 매니페스트")
    remaining = []
    for index, (name, digest) in enumerate(manifest.items()):
        part = staging / str(index)
        destination = directory / name
        pending = os.path.lexists(part)
        if _digest_file(part if pending else destination) != digest:
            logger.error("결과 게시 검증 실패: %s", name)
            raise OSError(f"결과 게시 파일 해시 불일치: {name}")
        if pending:
            remaining.append((part, destination))

    for part, destination in remaining:
        os.replace(part, destination)
    _sync_directory(directory)
    _sync_directory(staging)
    _clear_staging(staging)


def _recover(directory: Path) -> None:
    staging = directory / _STAGING_NAME
    if not os.path.lexists(staging):
        return
    if staging.is_symlink() or not staging.is_dir():
        logger.error("결과 게시 임시 경로가 디렉터리가 아닙니다.")
        raise OSError("잘못된 결과 게시 임시 경로")
    try:
        with _open_read(staging / _MANIFEST_NAME) as handle:
            manifest = json.load(handle)
    except FileNotFoundError:
        # 커밋 표식 전에 중단됐으므로 최종 파일을 건드린 적이 없다.
        _clear_staging(staging)
        return
    _apply_prepared(directory, staging, manifest)
    logger.info("중단된 결과 게시를 복구했습니다.")


@contextmanager
def result_publication_lock(data_dir: str | os.PathLike[str]) -> Iterator[None]:
    """묶음 조회나 수정 전에 보류 중인 게시를 복구한다."""
    directory = Path(data_dir).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    key = (os.getpid(), directory)
    held = getattr(_HELD, "directories", None)
    if held is None:
        held = _HELD.directories = set()
    if key in held:
        yield
        return

    fd = os.open(directory / ".result-publication.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        _recover(directory)
        held.add(key)
        try:
            yield
        finally:
            held.remove(key)
    finally:
        os.close(fd)


def result_file_guard(path: str | os.PathLike[str]) -> AbstractContextManager[None]:
    """결과 파일에만 게시 잠금을 적용한다."""
    file_path = Path(path)
    if is_result_filename(file_path.name) and file_path.parent.is_dir():
        return result_publication_lock(file_path.parent)
    return nullcontext()


def commit_result_files(data_dir: str | os.PathLike[str], files: Mapping[str, str | bytes]) -> None:
    """전체 파일을 준비한 뒤 커밋 표식부터 쓰고, 중단 시 나머지 교체를 재생한다."""
    if not files:
        return
    if not all(is_result_filename(name) for name in files):
        logger.error("게시 목록에 결과 파일 외의 경로가 들어 있습니다.")
        raise ValueError("잘못된 결과 게시 파일명")
    with result_publication_lock(data_dir):
        directory = Path(data_dir).resolve()
        staging = directory / _STAGING_NAME
        staging.mkdir(mode=0o700)
        _sync_directory(directory)
        manifest = {}
        for index, (name, content) in enumerate(files.items()):
            data = content.encode("utf-8") if isinstance(content, str) else content
            _write_durable(staging / str(index), data)
            manifest[name] = hashlib.sha256(data).hexdigest()
        temporary_manifest = staging / "manifest.tmp"
        _write_durable(temporary_manifest, json.dumps(manifest).encode("utf-8"))
        os.replace(temporary_manifest, staging / _MANIFEST_NAME)
        _sync_directory(staging)
        _apply_prepared(directory, staging, manifest)
