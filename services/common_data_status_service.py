#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Common Data Status Service

공통 라우트의 데이터 파일 상태 조회 로직을 분리한다.
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections import OrderedDict
from contextlib import ExitStack
from datetime import datetime
from typing import Any, Callable

import pandas as pd

from services.common_update_status_service import public_update_status
from services.result_publication import is_result_filename, result_publication_lock

from services.file_row_count_cache import (
    clear_file_row_count_cache,
    file_signature,
    get_cached_file_row_count,
)


_METADATA_CACHE: OrderedDict[str, tuple[tuple, float, tuple[str | None, str | None]]] = OrderedDict()
_METADATA_CACHE_LOCK = threading.Lock()
_METADATA_CACHE_TTL_SECONDS = 60.0
_METADATA_CACHE_MAX_ENTRIES = 256


def clear_common_data_status_cache() -> None:
    """테스트/운영에서 row-count 캐시를 명시적으로 비운다."""
    clear_file_row_count_cache()
    with _METADATA_CACHE_LOCK:
        _METADATA_CACHE.clear()


def _format_size(size_bytes: int) -> str:
    if size_bytes > 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.1f} MB"
    if size_bytes > 1024:
        return f"{size_bytes / 1024:.1f} KB"
    return f"{size_bytes} B"


def _normalize_data_date_token(value: Any) -> str | None:
    token = str(value or "").strip()
    if not token:
        return None
    if len(token) >= 10:
        token = token[:10]

    for fmt in ("%Y-%m-%d", "%Y%m%d"):
        try:
            return datetime.strptime(token, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def _extract_csv_data_date(path: str) -> str | None:
    for column_name in ("date", "signal_date"):
        try:
            if hasattr(path, "seek"):
                path.seek(0)
            frame = pd.read_csv(path, usecols=[column_name], dtype={column_name: str})
        except Exception:
            continue
        if frame.empty or column_name not in frame.columns:
            continue
        # 전체 행을 strptime 하면 89K행 CSV에서만 초 단위가 걸린다.
        # 정규화 결과는 %Y-%m-%d 문자열이라 최댓값이 곧 최신 날짜이므로 고유 토큰만 처리한다.
        unique_tokens = pd.unique(frame[column_name].astype(str))
        normalized = [token for token in map(_normalize_data_date_token, unique_tokens) if token]
        if normalized:
            return max(normalized)
    return None


def _extract_vcp_metadata(path: str) -> tuple[str | None, str | None]:
    metadata_path = os.path.join(os.path.dirname(path), "vcp_signals_latest.json")
    if not os.path.exists(metadata_path):
        return None, None
    return _extract_json_data_metadata(metadata_path)


def _extract_json_data_metadata(path: str) -> tuple[str | None, str | None]:
    with open(path, encoding="utf-8") as handle:
        payload = json.load(handle)

    return _json_metadata(payload)


def _json_metadata(payload: Any) -> tuple[str | None, str | None]:
    if not isinstance(payload, dict):
        return None, None

    data_timestamp = None
    for key in ("generated_at", "timestamp", "generatedAt", "updatedAt"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            data_timestamp = value.strip()
            break

    for key in ("dataset_date", "date", "signal_date"):
        normalized = _normalize_data_date_token(payload.get(key))
        if normalized:
            return normalized, data_timestamp

    return _normalize_data_date_token(data_timestamp), data_timestamp


def _extract_data_metadata(path: str, logger: Any) -> tuple[str | None, str | None]:
    try:
        if str(path).lower().endswith(".csv"):
            data_date = _extract_csv_data_date(path)
            if data_date:
                return data_date, None
            if os.path.basename(str(path)) == "signals_log.csv":
                return _extract_vcp_metadata(path)
            return None, None
        if str(path).lower().endswith(".json"):
            return _extract_json_data_metadata(path)
    except Exception as error:
        logger.debug(f"Failed to extract logical data date ({path}): {error}")
    return None, None


def _cached_data_metadata(path: str, signature: tuple[int, int], logger: Any) -> tuple[str | None, str | None]:
    normalized_path = os.path.abspath(path)
    fallback_path = os.path.join(os.path.dirname(normalized_path), "vcp_signals_latest.json")
    is_signals_log = os.path.basename(normalized_path) == "signals_log.csv"
    fallback_signature = file_signature(fallback_path) if is_signals_log else None
    cache_signature = (signature, fallback_signature)
    now = time.monotonic()
    with _METADATA_CACHE_LOCK:
        cached = _METADATA_CACHE.get(normalized_path)
        if cached and cached[0] == cache_signature and now < cached[1]:
            _METADATA_CACHE.move_to_end(normalized_path)
            return cached[2]
    result = _extract_data_metadata(normalized_path, logger)
    current_fallback_signature = file_signature(fallback_path) if is_signals_log else None
    if (
        result != (None, None)
        and file_signature(normalized_path) == signature
        and current_fallback_signature == fallback_signature
    ):
        with _METADATA_CACHE_LOCK:
            _METADATA_CACHE[normalized_path] = (cache_signature, now + _METADATA_CACHE_TTL_SECONDS, result)
            _METADATA_CACHE.move_to_end(normalized_path)
            while len(_METADATA_CACHE) > _METADATA_CACHE_MAX_ENTRIES:
                _METADATA_CACHE.popitem(last=False)
    return result


def _snapshot_result_files(data_files_to_check: list[dict[str, Any]], stack: ExitStack) -> dict[str, tuple[Any, os.stat_result] | None]:
    """잠금 중 파일 핸들만 열고, 파싱과 행 집계는 잠금 밖에서 수행한다."""
    grouped: dict[str, set[str]] = {}
    for item in data_files_to_check:
        path = os.path.abspath(item["path"])
        if is_result_filename(os.path.basename(path)):
            grouped.setdefault(os.path.dirname(path), set()).add(path)
            if os.path.basename(path) == "signals_log.csv":
                grouped[os.path.dirname(path)].add(os.path.join(os.path.dirname(path), "vcp_signals_latest.json"))
    snapshots = {}
    for directory, paths in grouped.items():
        with result_publication_lock(directory):
            for path in paths:
                try:
                    handle = stack.enter_context(open(path, "r", encoding="utf-8-sig"))
                    snapshots[path] = (handle, os.fstat(handle.fileno()))
                except OSError:
                    try:
                        snapshots[path] = (None, os.stat(path))
                    except OSError:
                        snapshots[path] = None
    return snapshots


def _snapshot_file_status(file_info: dict[str, Any], snapshots: dict[str, tuple[Any, os.stat_result] | None], logger: Any) -> dict[str, Any]:
    path = os.path.abspath(file_info["path"])
    snapshot = snapshots[path]
    status = {"name": file_info["name"], "path": file_info["path"], "link": file_info.get("link", ""), "menu": file_info.get("menu", "")}
    if snapshot is None:
        return {**status, "exists": False, "lastModified": "", "size": "-", "rowCount": None, "dataDate": None, "dataTimestamp": None}
    handle, stat = snapshot
    if handle is None:
        return {**status, "exists": True, "lastModified": datetime.fromtimestamp(stat.st_mtime_ns / 1_000_000_000).isoformat(),
                "size": _format_size(stat.st_size), "rowCount": None, "dataDate": None, "dataTimestamp": None}
    signature = (int(stat.st_ctime_ns), int(stat.st_size))
    fallback_path = os.path.join(os.path.dirname(path), "vcp_signals_latest.json")
    fallback = snapshots.get(fallback_path) if os.path.basename(path) == "signals_log.csv" else None
    fallback_signature = (int(fallback[1].st_ctime_ns), int(fallback[1].st_size)) if fallback else None
    cache_signature = (signature, fallback_signature)
    now = time.monotonic()
    with _METADATA_CACHE_LOCK:
        cached = _METADATA_CACHE.get(path)
        metadata = cached[2] if cached and cached[0] == cache_signature and now < cached[1] else None
    payload = None
    try:
        if metadata is None:
            if path.lower().endswith(".csv"):
                data_date = _extract_csv_data_date(handle)
                metadata = (data_date, None)
                if not data_date and fallback and fallback[0] is not None:
                    fallback[0].seek(0)
                    metadata = _json_metadata(json.load(fallback[0]))
            else:
                handle.seek(0)
                payload = json.load(handle)
                metadata = _json_metadata(payload)
            if metadata != (None, None):
                with _METADATA_CACHE_LOCK:
                    _METADATA_CACHE[path] = (cache_signature, now + _METADATA_CACHE_TTL_SECONDS, metadata)
                    _METADATA_CACHE.move_to_end(path)
                    while len(_METADATA_CACHE) > _METADATA_CACHE_MAX_ENTRIES:
                        _METADATA_CACHE.popitem(last=False)
    except (OSError, ValueError, TypeError) as error:
        logger.debug("Failed to extract snapshot data date (%s): %s", path, error)
        metadata = (None, None)

    def count_snapshot(_path: str, _logger: Any) -> int | None:
        nonlocal payload
        handle.seek(0)
        if path.lower().endswith(".csv"):
            return max(0, sum(1 for _ in handle) - 1)
        if payload is None:
            payload = json.load(handle)
        if isinstance(payload, dict) and "signals" in payload:
            return len(payload["signals"]) if isinstance(payload["signals"], list) else 0
        return len(payload) if isinstance(payload, list) else None

    try:
        row_count = get_cached_file_row_count(path=path, signature=signature, logger=logger, count_rows_fn=count_snapshot)
    except (OSError, ValueError, TypeError) as error:
        logger.debug("Failed to count snapshot rows (%s): %s", path, error)
        row_count = None
    return {**status, "exists": True, "lastModified": datetime.fromtimestamp(stat.st_mtime_ns / 1_000_000_000).isoformat(),
            "size": _format_size(stat.st_size), "rowCount": row_count, "dataDate": metadata[0], "dataTimestamp": metadata[1]}


def build_common_data_status_payload(
    *,
    data_files_to_check: list[dict[str, Any]],
    load_update_status: Callable[..., dict[str, Any]],
    logger: Any,
    now: datetime | None = None,
    scheduler_closing_run: dict[str, Any] | None = None,
) -> dict[str, Any]:
    files_status: list[dict[str, Any]] = []

    with ExitStack() as stack:
        snapshots = _snapshot_result_files(data_files_to_check, stack)
        files_status = _build_file_statuses(data_files_to_check, snapshots, logger)

    try:
        current_status = load_update_status(deep_copy=False)
    except TypeError:
        current_status = load_update_status()
    # [INFRA-124] 공개 응답이므로 상태 폴링과 같은 허용 기준(스칼라 값만)을 거친다
    public = public_update_status(current_status)
    update_status = {
        "isRunning": public.get("isRunning", False),
        "lastRun": public.get("startTime"),
        "progress": public.get("currentItem") or "",
    }
    return {"files": files_status, "update_status": update_status, "closing_run": scheduler_closing_run}


def _build_file_statuses(data_files_to_check: list[dict[str, Any]], snapshots: dict[str, tuple[Any, os.stat_result] | None], logger: Any) -> list[dict[str, Any]]:
    files_status = []
    for file_info in data_files_to_check:
        path = file_info["path"]
        if os.path.abspath(path) in snapshots:
            files_status.append(_snapshot_file_status(file_info, snapshots, logger))
            continue
        signature = file_signature(path)
        if signature is None:
            files_status.append(
                {
                    "name": file_info["name"],
                    "path": path,
                    "exists": False,
                    "lastModified": "",
                    "size": "-",
                    "rowCount": None,
                    "dataDate": None,
                    "dataTimestamp": None,
                    "link": file_info.get("link", ""),
                    "menu": file_info.get("menu", ""),
                }
            )
            continue

        mtime_ns, size_bytes = signature
        modified_at = datetime.fromtimestamp(mtime_ns / 1_000_000_000)
        data_date, data_timestamp = _cached_data_metadata(path, signature, logger)
        files_status.append(
            {
                "name": file_info["name"],
                "path": path,
                "exists": True,
                "lastModified": modified_at.isoformat(),
                "size": _format_size(int(size_bytes)),
                "rowCount": get_cached_file_row_count(
                    path=path,
                    signature=signature,
                    logger=logger,
                ),
                "dataDate": data_date,
                "dataTimestamp": data_timestamp,
                "link": file_info.get("link", ""),
                "menu": file_info.get("menu", ""),
            }
        )

    return files_status
