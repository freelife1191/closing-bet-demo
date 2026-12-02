#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""[INFRA-130] Toss 증권 공식 Open API 공용 접근. 네트워크 대신 가짜 세션을 쓴다."""

import json
import os
import stat
from types import SimpleNamespace

import pytest

from engine import toss_openapi


class _Session:
    def __init__(self, gets=(), token_status=200):
        self.gets = list(gets)
        self.token_status = token_status
        self.posts = []
        self.calls = []

    def post(self, url, data=None, timeout=0):
        self.posts.append((url, dict(data or {})))
        body = {"access_token": f"token-{len(self.posts)}", "expires_in": 86399}
        return SimpleNamespace(status_code=self.token_status, json=lambda: body)

    def get(self, url, params=None, headers=None, timeout=0):
        self.calls.append((url, dict(params or {}), dict(headers or {})))
        status, body = self.gets.pop(0)
        return SimpleNamespace(status_code=status, json=lambda: body, headers={})


@pytest.fixture(autouse=True)
def _credentials(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TOSS_CLIENT_ID", "client-id")
    monkeypatch.setenv("TOSS_CLIENT_SECRET", "client-secret")
    monkeypatch.setattr(toss_openapi, "_refused_until", 0.0)
    monkeypatch.setattr(toss_openapi, "_MIN_TOKEN_AGE_SECONDS", 0)


def test_token_is_issued_once_and_shared_through_a_private_file(tmp_path):
    """클라이언트당 유효 토큰은 하나다. 두 번째 호출(다른 워커)은 발급하지 않고 파일의 토큰을 쓴다."""
    first, second = _Session(), _Session()

    assert toss_openapi.access_token(first) == "token-1"
    assert toss_openapi.access_token(second) == "token-1"

    assert first.posts == [("https://openapi.tossinvest.com/oauth2/token", {
        "grant_type": "client_credentials", "client_id": "client-id", "client_secret": "client-secret"})]
    assert second.posts == []
    path = tmp_path / "data" / "toss_openapi_token.json"
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert "client-secret" not in path.read_text() and "client-id" not in path.read_text()


def test_expired_token_and_changed_client_are_reissued(monkeypatch):
    clock = [1_000_000.0]
    monkeypatch.setattr(toss_openapi.time, "time", lambda: clock[0])
    session = _Session()

    assert toss_openapi.access_token(session) == "token-1"
    clock[0] += 86399 - 61
    assert toss_openapi.access_token(session) == "token-1"
    clock[0] += 2
    assert toss_openapi.access_token(session) == "token-2"
    monkeypatch.setenv("TOSS_CLIENT_ID", "another-client")
    assert toss_openapi.access_token(session) == "token-3"


def test_rejected_token_is_replaced_only_if_no_one_else_already_did():
    session = _Session()
    assert toss_openapi.access_token(session) == "token-1"

    # 이 프로세스가 쓰던 토큰이 거부됐다. 파일에 아직 그 토큰이 있으면 새로 받는다
    assert toss_openapi.access_token(session, rejected="token-1") == "token-2"
    # 다른 프로세스가 이미 새로 받았다면(파일의 토큰이 거부된 것과 다르다) 발급하지 않고 그것을 쓴다
    assert toss_openapi.access_token(session, rejected="token-1") == "token-2"
    assert len(session.posts) == 2


@pytest.mark.parametrize("client_id, token_status, posts", [("", 200, 0), ("client-id", 403, 1)])
def test_no_token_without_credentials_or_when_issuance_is_refused(monkeypatch, tmp_path, client_id, token_status, posts):
    """자격 증명이 없거나 발급이 거부되면(허용 IP 미등록 등) None 이고 토큰 파일을 만들지 않는다."""
    monkeypatch.setenv("TOSS_CLIENT_ID", client_id)
    session = _Session(token_status=token_status)

    assert toss_openapi.access_token(session) is None
    assert len(session.posts) == posts
    assert not (tmp_path / "data" / "toss_openapi_token.json").exists()


def test_refused_issuance_is_not_retried_on_every_call(monkeypatch):
    """발급이 거부되면(허용 IP 미등록 등) 60초 동안 다시 발급하지 않는다. 가격 동기화가 매분 POST 를 쌓지 않게 한다."""
    clock = [100.0]
    monkeypatch.setattr(toss_openapi.time, "monotonic", lambda: clock[0])
    session = _Session(token_status=403)

    assert toss_openapi.access_token(session) is None and toss_openapi.access_token(session) is None
    assert len(session.posts) == 1
    clock[0] += 61
    assert toss_openapi.access_token(session) is None
    assert len(session.posts) == 2


def test_freshly_issued_token_that_is_rejected_is_not_reissued(monkeypatch):
    """방금 받은 토큰이 401 이면 폐기가 아닌 다른 원인이다. 다시 발급하면 같은 클라이언트의 다른 프로그램 토큰만 폐기한다."""
    monkeypatch.setattr(toss_openapi, "_MIN_TOKEN_AGE_SECONDS", 30)
    session = _Session(gets=[(401, {}), (401, {})])

    assert toss_openapi.request(session, "/api/v1/prices").status_code == 401
    assert len(session.posts) == 1 and len(session.calls) == 1


def test_unreadable_token_file_is_replaced(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "toss_openapi_token.json").write_text("{not json")
    assert toss_openapi.access_token(_Session()) == "token-1"
    assert json.loads((tmp_path / "data" / "toss_openapi_token.json").read_text())["token"] == "token-1"


def test_request_sends_bearer_token_and_reissues_once_on_401():
    session = _Session(gets=[(401, {}), (200, {"result": []})])

    response = toss_openapi.request(session, "/api/v1/prices", {"symbols": "005930"})

    assert response.status_code == 200
    assert [(url, params, headers["Authorization"]) for url, params, headers in session.calls] == [
        ("https://openapi.tossinvest.com/api/v1/prices", {"symbols": "005930"}, "Bearer token-1"),
        ("https://openapi.tossinvest.com/api/v1/prices", {"symbols": "005930"}, "Bearer token-2"),
    ]

    session = _Session(gets=[(401, {}), (401, {})])
    assert toss_openapi.request(session, "/api/v1/prices").status_code == 401
    assert len(session.calls) == 2


def test_request_without_token_makes_no_call(monkeypatch):
    monkeypatch.setenv("TOSS_CLIENT_SECRET", "")
    session = _Session()
    assert toss_openapi.request(session, "/api/v1/prices") is None
    assert session.calls == []
