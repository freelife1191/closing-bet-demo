#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""[INFRA-130] Toss 증권 공식 Open API 공용 접근 (https://developers.tossinvest.com).

클라이언트당 유효한 토큰은 하나뿐이라 다시 발급하면 앞의 토큰이 폐기된다. gunicorn 워커와 스크립트가
각자 발급하면 서로의 토큰을 계속 폐기하므로, 토큰을 0600 파일로 공유하고 발급은 파일 잠금 안에서 한다.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
import time
from typing import Any

logger = logging.getLogger(__name__)
BASE_URL = "https://openapi.tossinvest.com"
# 작업 디렉터리 기준(운영은 저장소 루트). 스케줄러 상태 파일과 같은 data/ 에 둔다
_TOKEN_FILE = os.path.join("data", "toss_openapi_token.json")
# 발급이 거부된 뒤 다시 시도하기까지의 대기(초). 허용 IP 미등록 같은 거부가 요청마다 발급을 부르지 않게 한다
_REFUSAL_WAIT_SECONDS = 60
# 방금 받은 토큰이 다시 거부되면 폐기가 아닌 다른 원인이다. 이 시간 안에는 다시 발급하지 않는다(다른 프로그램의 토큰을 폐기한다)
_MIN_TOKEN_AGE_SECONDS = 30
_refused_until = 0.0


def _read_token(client: str, rejected: str | None) -> tuple[str | None, bool]:
    """(쓸 수 있는 토큰, 방금 받은 토큰이 거부됐는지)."""
    try:
        with open(_TOKEN_FILE, encoding="utf-8") as handle:
            cached = json.load(handle)
        token, expires_at = cached["token"], float(cached["expires_at"])
        issued_at = float(cached.get("issued_at", 0))
    except (OSError, ValueError, KeyError, TypeError):
        return None, False
    if cached.get("client") != client or not isinstance(token, str) or expires_at <= time.time():
        return None, False
    if token == rejected:
        return None, time.time() - issued_at < _MIN_TOKEN_AGE_SECONDS
    return token, False


def access_token(session: Any, *, rejected: str | None = None, timeout: float = 8.0) -> str | None:
    """공유 토큰을 돌려준다. 자격 증명이 없거나 발급이 거부되면 None 이다.

    rejected 는 방금 401 을 받은 토큰이다. 파일의 토큰이 그와 다르면 다른 프로세스가 이미 새로 받은 것이므로
    발급하지 않고 그것을 쓴다.
    """
    global _refused_until
    client_id, client_secret = (os.getenv(name, "").strip() for name in ("TOSS_CLIENT_ID", "TOSS_CLIENT_SECRET"))
    if not client_id or not client_secret or time.monotonic() < _refused_until:
        return None
    client = hashlib.sha256(client_id.encode()).hexdigest()[:16]
    os.makedirs(os.path.dirname(_TOKEN_FILE), exist_ok=True)
    with open(f"{_TOKEN_FILE}.lock", "a", encoding="utf-8") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        token, rejected_too_soon = _read_token(client, rejected)
        if token:
            return token
        if rejected_too_soon:
            logger.warning("Toss Open API 가 방금 발급한 토큰을 거부했습니다. 다시 발급하지 않습니다.")
            return None
        try:
            response = session.post(f"{BASE_URL}/oauth2/token", timeout=timeout, data={
                "grant_type": "client_credentials", "client_id": client_id, "client_secret": client_secret,
            })
            payload = response.json() if response.status_code == 200 else {}
            token, ttl = payload.get("access_token"), float(payload.get("expires_in", 0))
        except Exception as error:
            # 요청 예외에는 본문·자격 증명이 실릴 수 있어 종류만 남긴다
            logger.warning("Toss Open API 토큰 발급 실패: %s", type(error).__name__)
            _refused_until = time.monotonic() + _REFUSAL_WAIT_SECONDS
            return None
        if not isinstance(token, str) or not token or ttl <= 0:
            # 403 은 허용 IP 미등록일 때 온다. 응답 본문은 기록하지 않는다
            logger.warning("Toss Open API 토큰 발급 거부: HTTP %s", response.status_code)
            _refused_until = time.monotonic() + _REFUSAL_WAIT_SECONDS
            return None
        temporary = f"{_TOKEN_FILE}.{os.getpid()}.tmp"
        with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as handle:
            now = time.time()
            json.dump({"client": client, "token": token, "issued_at": now, "expires_at": now + ttl - 60}, handle)
        os.replace(temporary, _TOKEN_FILE)
        return token


def request(session: Any, path: str, params: dict[str, Any] | None = None, *, timeout: float = 8.0) -> Any | None:
    """GET 응답 객체를 돌려준다. 토큰이 없으면 요청하지 않고 None 이다. 401 이면 토큰을 한 번 다시 받아 재시도한다."""
    token = access_token(session, timeout=timeout)
    response = None
    for _ in range(2):
        if not token:
            break
        response = session.get(f"{BASE_URL}{path}", params=params, headers={"Authorization": f"Bearer {token}"},
                               timeout=timeout)
        if response.status_code != 401:
            break
        token = access_token(session, rejected=token, timeout=timeout)
    return response
