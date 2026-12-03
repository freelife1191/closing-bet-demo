#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Common 라우트 분해 회귀 테스트
"""

import json
import os
import sys
from types import SimpleNamespace

import pytest
from flask import Flask, g


sys.path.insert(
    0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
)

from app.routes import common
from app.routes import common_update_routes


def _create_app():
    app = Flask(__name__)
    app.testing = True
    # [INFRA-027] 활동 로그의 user_id 는 before_request 가 검증해 둔 g 에서 온다.
    from app import _register_request_context

    _register_request_context(app)
    app.register_blueprint(common.common_bp, url_prefix="/api")
    return app


def _create_client():
    return _create_app().test_client()


def _admin_client(monkeypatch, admin_email="notify-admin@example.com"):
    """관리자 신원을 세운 클라이언트를 만든다.

    [INFRA-037] 이 알림 발송 라우트에 관리자 게이트를 세웠으므로, 그 뒤의 동작을
    검증하려면 신원이 있어야 한다. 서명을 실제로 검증하는 경로는
    tests/app/test_notification_admin_gate.py 가 보므로 여기서는 검증을 마친
    g.user_email 을 직접 세운다. 따라서 이 파일의 알림 테스트는 게이트를 통과하는지
    여부를 검증하지 않는다. 게이트를 지워도 이 아래 다섯 건은 그대로 통과한다.
    """
    monkeypatch.setenv("ADMIN_EMAILS", admin_email)
    app = _create_app()

    @app.before_request
    def _grant_identity():
        g.user_email = admin_email

    return app.test_client()


def test_admin_check_reads_admin_emails_from_env(monkeypatch):
    # [INFRA-041] 판정이 쿼리에서 신원으로 옮겨졌다. 쉼표 목록 파싱과 대소문자 무시를
    # 보는 자리는 저장소에서 여기뿐이라 목록을 덮어써 남긴다.
    client = _admin_client(monkeypatch, "BETA@example.com")
    monkeypatch.setenv("ADMIN_EMAILS", "alpha@example.com, beta@example.com")

    response = client.get("/api/admin/check")
    assert response.status_code == 200
    assert response.get_json() == {"isAdmin": True}
    # URL 이 요청자마다 갈리지 않게 되었으므로 이 응답은 캐시되면 안 된다.
    assert response.headers["Cache-Control"] == "no-store"


def test_admin_check_ignores_email_query_parameter(monkeypatch):
    """[INFRA-041] 신원 없이 관리자 이메일을 쿼리에 넣어도 관리자가 아니다.

    종전에는 이것이 true 를 돌려주어 ADMIN_EMAILS 명단을 확인해 주는 오라클이었다.
    """
    monkeypatch.setenv("ADMIN_EMAILS", "alpha@example.com")
    client = _create_client()

    response = client.get("/api/admin/check?email=alpha@example.com")
    assert response.status_code == 200
    assert response.get_json() == {"isAdmin": False}


def test_public_update_status_hides_internal_fields_and_keeps_consumed_ones(monkeypatch):
    """[INFRA-124] 인증 없는 폴링은 200 이고, 저장 파일·캐시에 남은 내부 값은 중첩 항목까지 응답에 싣지 않는다."""
    fake_path = "/srv/qa-secret-root/data/update_status.json"
    coverage = {"target_valid": 1836, "window_complete": 1759, "required": 1797, "expected": 1996, "priced": 1990,
                "kis_mode": "off", "kis_reason": "disabled", "kis_valid_rows": 0}
    stored = {
        "isRunning": False, "stopRequested": False, "startTime": "2026-12-01T23:00:00", "currentItem": None,
        "_debug_path": fake_path, "_debug_exists": True, "ownerPid": 123, "ownerPpid": 45,
        "items": [
            {"name": "Institutional Trend", "status": "error", "reason": "supply_provider_client_state",
             "coverage": {**coverage, "_debug_path": fake_path}, "_debug_exists": True, "ownerPid": 9},
            {"name": "VCP Signals", "status": "error", "reason": "blocked_supply"},
        ],
    }
    snapshot = json.loads(json.dumps(stored))
    closing = {"trade_date": "2026-12-01", "status": "failed", "attempt": 1, "stage": "supply",
               "started_at": "2026-12-01T17:00:00+09:00", "finished_at": "2026-12-01T17:03:00+09:00",
               "failed_steps": ["supply"], "ownerPid": 7, "_debug_path": fake_path,
               "input_quality": {"trade_date": "2026-12-01", "expected_count": 1996, "price_count": 1990,
                                 "supply_count": 1759, "supply_sources": ["pykrx"], "approximate": False,
                                 "_debug_path": fake_path}}
    monkeypatch.setattr(common.route_context, "load_update_status", lambda deep_copy=True: stored)
    monkeypatch.setattr(common_update_routes, "get_scheduler_runtime_status",
                        lambda data_dir: {"closing_run": closing, "ownerPid": 1})

    response = _create_client().get("/api/system/update-status")

    assert response.status_code == 200
    body = response.get_data(as_text=True)
    for leaked in ("_debug_path", "_debug_exists", "ownerPid", "ownerPpid", "qa-secret-root"):
        assert leaked not in body
    payload = response.get_json()
    assert payload["isRunning"] is False and payload["scheduler_status_error"] is False
    assert payload["items"] == [
        {"name": "Institutional Trend", "status": "error", "reason": "supply_provider_client_state",
         "coverage": coverage},
        {"name": "VCP Signals", "status": "error", "reason": "blocked_supply"},
    ]
    assert payload["closing_run"]["failed_steps"] == ["supply"]
    assert payload["closing_run"]["input_quality"]["supply_count"] == 1759
    assert stored == snapshot  # 원본 상태 객체를 바꾸지 않는다

    stored["currentItem"] = {"_debug_path": fake_path}  # 허용 키에 객체가 들어와도 싣지 않는다
    stored["items"][1]["reason"] = {"path": fake_path}
    closing["failed_steps"] = [{"path": fake_path}]
    odd = _create_client().get("/api/system/update-status")
    assert odd.status_code == 200 and "qa-secret-root" not in odd.get_data(as_text=True)
    assert "currentItem" not in odd.get_json() and "failed_steps" not in odd.get_json()["closing_run"]

    data_status = _create_client().get("/api/system/data-status").get_data(as_text=True)
    assert "qa-secret-root" not in data_status and "ownerPid" not in data_status


def test_system_update_status_hides_owner_pids(monkeypatch):
    # [INFRA-107] 기동 초기화용 워커 pid 는 공개 폴링 응답에 싣지 않는다
    monkeypatch.setattr(
        common.route_context,
        "load_update_status",
        lambda deep_copy=True: {"isRunning": True, "items": [], "ownerPid": 123, "ownerPpid": 45},
    )

    payload = _create_client().get("/api/system/update-status").get_json()

    assert payload["isRunning"] is True
    assert "ownerPid" not in payload and "ownerPpid" not in payload


def test_system_update_status_merges_scheduler_running_message(monkeypatch):
    monkeypatch.setattr(
        common_update_routes,
        "get_scheduler_runtime_status",
        lambda data_dir="data": {
            "is_data_scheduling_running": True,
            "is_jongga_scheduling_running": False,
            "is_vcp_scheduling_running": False,
        },
    )

    client = _create_client()
    response = client.get("/api/system/update-status")

    assert response.status_code == 200
    payload = response.get_json()
    assert payload["isRunning"] is True
    assert payload["currentItem"] == "전체 스케쥴링 작업 진행 중인 상태"


def test_system_update_status_includes_closing_stage(monkeypatch):
    closing_run = {"trade_date": "2026-12-01", "status": "running", "stage": "vcp"}
    monkeypatch.setattr(
        common_update_routes,
        "get_scheduler_runtime_status",
        lambda data_dir="data": {"is_data_scheduling_running": True, "closing_run": closing_run},
    )
    response = _create_client().get("/api/system/update-status")
    assert response.status_code == 200
    assert response.get_json()["closing_run"] == closing_run


@pytest.mark.parametrize("endpoint", ["/api/system/update-status", "/api/system/data-status"])
def test_status_reads_report_scheduler_corruption_without_blocking_other_data(monkeypatch, endpoint):
    def invalid_scheduler(**kwargs):
        raise ValueError("synthetic invalid status")

    monkeypatch.setattr(common_update_routes, "get_scheduler_runtime_status", invalid_scheduler)
    response = _create_client().get(endpoint)
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["scheduler_status_error"] is True
    assert payload["closing_run"] is None
    if endpoint.endswith("data-status"):
        assert isinstance(payload["files"], list)


def test_system_update_status_passes_context_data_dir_to_scheduler_status(monkeypatch):
    captured = {"data_dir": None}

    def _get_scheduler_runtime_status(*, data_dir="data"):
        captured["data_dir"] = data_dir
        return {
            "is_data_scheduling_running": False,
            "is_jongga_scheduling_running": False,
            "is_vcp_scheduling_running": False,
        }

    monkeypatch.setattr(
        common_update_routes,
        "get_scheduler_runtime_status",
        _get_scheduler_runtime_status,
    )

    client = _create_client()
    response = client.get("/api/system/update-status")

    assert response.status_code == 200
    assert captured["data_dir"] == os.path.dirname(common.route_context.update_status_file)


def test_system_update_status_requests_readonly_status_load(monkeypatch):
    captured = {"kwargs": None}

    def _load_update_status(**kwargs):
        captured["kwargs"] = dict(kwargs)
        return {
            "isRunning": False,
            "startTime": None,
            "currentItem": None,
            "items": [],
        }

    monkeypatch.setattr(common.route_context, "load_update_status", _load_update_status)

    client = _create_client()
    response = client.get("/api/system/update-status")

    assert response.status_code == 200
    assert captured["kwargs"]["deep_copy"] is False


def test_send_test_notification_uses_messenger_compat_interface(monkeypatch):
    created = []

    class _DummyMessenger:
        config = SimpleNamespace(disabled=False)
        def __init__(self):
            self.discord_url = "https://example.com/webhook"
            self.telegram_token = "token"
            self.telegram_chat_id = "chat"
            self.smtp_user = "tester@example.com"
            self.calls = []
            created.append(self)

        def _send_discord(self, payload):
            self.calls.append(("discord", payload))
            return True

        def _send_telegram(self, payload):
            self.calls.append(("telegram", payload))
            return True

        def _send_email(self, payload):
            self.calls.append(("email", payload))
            return True

    import engine.messenger as messenger_module

    monkeypatch.setattr(messenger_module, "Messenger", _DummyMessenger)

    client = _admin_client(monkeypatch)
    response = client.post("/api/notification/send", json={"platform": "discord"})

    assert response.status_code == 200
    assert response.get_json()["status"] == "success"
    assert created
    assert created[0].calls[0][0] == "discord"
    assert created[0].calls[0][1]["title"].startswith("[Test] DISCORD")


def test_send_test_notification_rejects_unknown_platform(monkeypatch):
    client = _admin_client(monkeypatch)
    response = client.post("/api/notification/send", json={"platform": "slack"})

    assert response.status_code == 400
    payload = response.get_json()
    assert payload["status"] == "error"
    assert "Unknown platform" in payload["message"]


def test_send_test_notification_requires_platform(monkeypatch):
    client = _admin_client(monkeypatch)
    response = client.post("/api/notification/send", json={})

    assert response.status_code == 400
    assert response.get_json() == {
        "status": "error",
        "message": "Platform not specified",
    }


def test_send_test_notification_returns_config_error_for_unconfigured_platform(monkeypatch):
    class _DummyMessenger:
        config = SimpleNamespace(disabled=False)
        def __init__(self):
            self.discord_url = ""
            self.telegram_token = "token"
            self.telegram_chat_id = "chat"
            self.smtp_user = "tester@example.com"

        def _send_discord(self, payload):
            raise AssertionError("should not be called")

        def _send_telegram(self, payload):
            raise AssertionError("should not be called")

        def _send_email(self, payload):
            raise AssertionError("should not be called")

    import engine.messenger as messenger_module

    monkeypatch.setattr(messenger_module, "Messenger", _DummyMessenger)

    client = _admin_client(monkeypatch)
    response = client.post("/api/notification/send", json={"platform": "discord"})

    assert response.status_code == 400
    assert response.get_json() == {
        "status": "error",
        "message": "Discord Webhook URL not set in server env",
    }


def test_send_test_notification_handles_send_exception(monkeypatch):
    class _DummyMessenger:
        config = SimpleNamespace(disabled=False)
        def __init__(self):
            self.discord_url = "https://example.com/webhook"
            self.telegram_token = "token"
            self.telegram_chat_id = "chat"
            self.smtp_user = "tester@example.com"

        def _send_discord(self, payload):
            raise RuntimeError("send failed")

        def _send_telegram(self, payload):
            raise RuntimeError("send failed")

        def _send_email(self, payload):
            raise RuntimeError("send failed")

    import engine.messenger as messenger_module

    monkeypatch.setattr(messenger_module, "Messenger", _DummyMessenger)

    client = _admin_client(monkeypatch)
    response = client.post("/api/notification/send", json={"platform": "discord"})

    assert response.status_code == 500
    assert response.get_json() == {
        "status": "error",
        "message": "Notification request failed",
    }


def test_system_log_event_injects_session_id_and_extracts_forwarded_ip(monkeypatch):
    captured = {}

    class _DummyActivityLogger:
        def log_action(self, user_id, action, details, ip_address):
            captured["user_id"] = user_id
            captured["action"] = action
            captured["details"] = details
            captured["ip_address"] = ip_address

    monkeypatch.setattr(
        common_update_routes,
        "_resolve_activity_logger",
        lambda: _DummyActivityLogger(),
    )

    client = _create_client()
    response = client.post(
        "/api/system/log-event",
        json={"action": "LOGIN", "details": {}},
        headers={
            "X-Session-Id": "anon_session-123",
            "X-Forwarded-For": "10.0.0.1, 192.168.0.1",
        },
    )

    assert response.status_code == 200
    assert response.get_json() == {"status": "ok"}
    assert captured["user_id"] == "anon_session-123"
    assert captured["action"] == "LOGIN"
    assert captured["details"]["session_id"] == "anon_session-123"
    assert captured["ip_address"] == "127.0.0.1"


def test_system_log_event_returns_500_when_activity_logger_fails(monkeypatch):
    class _FailingActivityLogger:
        def log_action(self, user_id, action, details, ip_address):
            raise RuntimeError("log failed")

    monkeypatch.setattr(
        common_update_routes,
        "_resolve_activity_logger",
        lambda: _FailingActivityLogger(),
    )

    client = _create_client()
    response = client.post("/api/system/log-event", json={"action": "LOGIN", "details": {}})

    assert response.status_code == 500
    assert response.get_json() == {"error": "Internal Server Error"}


def test_system_env_get_returns_500_on_read_error(monkeypatch, caplog):
    canary = "/private/qa-only/설정.env: synthetic read failure"

    def _raise_read_error(_env_path):
        raise OSError(canary)

    monkeypatch.setattr(common_update_routes, "read_masked_env_vars", _raise_read_error)
    # 이 경로는 [INFRA-025] 이후 관리자 토큰을 요구한다. 검사 대상은 게이트가 아니라
    # 읽기 오류의 응답 형태이므로 게이트를 통과시킨 뒤를 본다.
    monkeypatch.setenv("ADMIN_API_TOKEN", "s3cret-token")

    client = _create_client()
    response = client.get("/api/system/env", headers={"X-Admin-Token": "s3cret-token"})

    assert response.status_code == 500
    assert response.get_json() == {"error": "Internal Server Error"}
    assert canary not in response.get_data(as_text=True)
    assert canary in caplog.text


@pytest.mark.parametrize("body, content_type, expected", [
    ("{", "application/json", 400),
    ("action=LOGIN", "application/x-www-form-urlencoded", 415),
])
def test_log_event_preserves_request_parse_error(body, content_type, expected, caplog):
    response = _create_client().post(
        "/api/system/log-event", data=body, content_type=content_type
    )
    assert response.status_code == expected
    assert "Internal Server Error" not in response.get_data(as_text=True)
    assert not any(record.levelname == "ERROR" for record in caplog.records)


def test_failed_supply_reason_and_coverage_reach_update_status_api(monkeypatch):
    """[INFRA-123] 파이프라인의 실패 사유·수치가 라우트 배선을 거쳐 상태 파일과 폴링 응답에 남는다."""
    coverage = {"target_valid": 1706, "window_complete": 1664, "required": 1797, "expected": 1996, "priced": 1990}

    def fake_pipeline(**kwargs):
        kwargs["update_item_status"]("Institutional Trend", "running")
        kwargs["update_failed_item"]("Institutional Trend", "supply_provider_errors", coverage)
        kwargs["update_failed_item"]("VCP Signals", "blocked_supply")
        kwargs["finish_update"]()

    monkeypatch.setattr(common, "run_background_update_pipeline", fake_pipeline)
    assert common.start_update(["Institutional Trend", "VCP Signals"]) is not False
    common.run_background_update(None, ["Institutional Trend", "VCP Signals"])

    items = {item["name"]: item for item in _create_client().get("/api/system/update-status").get_json()["items"]}
    assert items["Institutional Trend"]["reason"] == "supply_provider_errors"
    assert items["Institutional Trend"]["coverage"] == coverage
    assert items["VCP Signals"]["reason"] == "blocked_supply" and "coverage" not in items["VCP Signals"]


def test_update_status_route_marks_items_the_closing_run_rebuilt(monkeypatch, tmp_path):
    """[INFRA-133] 라우트가 장 마감 기록과 자료 파일의 수정 시각을 상태 응답에 연결한다. 연결이 빠지면 화면의
    실패 이력이 자동 분석 성공 뒤에도 남는다."""
    import datetime
    import os

    stored = {
        "isRunning": False, "startTime": "2026-12-02T16:03:24.353702", "tradeDate": "2026-12-02",
        "items": [{"name": "Institutional Trend", "status": "error", "reason": "supply_provider_client_state"},
                  {"name": "VCP Signals", "status": "error", "reason": "blocked_supply"}],
    }
    closing = {"trade_date": "2026-12-02", "status": "success", "stage": "complete",
               "started_at": "2026-12-02T18:45:09+09:00", "finished_at": "2026-12-02T18:51:23+09:00"}
    files = []
    for name, written in (("Institutional Trend", "2026-12-02T18:46:42+09:00"), ("VCP Signals", "2026-12-02T16:04:00+09:00")):
        path = tmp_path / f"{name}.csv"
        path.write_text("x", encoding="utf-8")
        stamp = datetime.datetime.fromisoformat(written).timestamp()
        os.utime(path, (stamp, stamp))
        files.append({"name": name, "path": str(path)})
    monkeypatch.setattr(common_update_routes, "DATA_FILES_TO_CHECK", files)
    monkeypatch.setattr(common.route_context, "load_update_status", lambda deep_copy=True: stored)
    monkeypatch.setattr(common_update_routes, "get_scheduler_runtime_status", lambda data_dir: {"closing_run": closing})

    payload = _create_client().get("/api/system/update-status").get_json()

    assert payload["items"] == [
        {"name": "Institutional Trend", "status": "done", "superseded_by": "closing_run"},
        {"name": "VCP Signals", "status": "error", "reason": "blocked_supply"},
    ]


def test_update_status_route_uses_the_last_success_while_the_next_closing_run_runs(monkeypatch, tmp_path):
    """[INFRA-136] 다음 날 자동 분석이 도는 동안에도 앞 성공이 대신한 수동 실패는 실패로 보이지 않는다."""
    import datetime
    import os

    stored = {"isRunning": False, "startTime": "2026-12-02T16:03:24.353702", "tradeDate": "2026-12-02",
              "items": [{"name": "Institutional Trend", "status": "error", "reason": "supply_provider_client_state"}]}
    last_success = {"trade_date": "2026-12-02", "status": "success", "stage": "complete",
                    "started_at": "2026-12-02T18:45:09+09:00", "finished_at": "2026-12-02T18:51:23+09:00"}
    running = {"trade_date": "2026-12-03", "status": "running", "stage": "jongga",
               "started_at": "2026-12-03T16:10:00+09:00"}
    path = tmp_path / "supply.csv"
    path.write_text("x", encoding="utf-8")
    stamp = datetime.datetime.fromisoformat("2026-12-03T16:11:03+09:00").timestamp()
    os.utime(path, (stamp, stamp))
    monkeypatch.setattr(common_update_routes, "DATA_FILES_TO_CHECK", [{"name": "Institutional Trend", "path": str(path)}])
    monkeypatch.setattr(common.route_context, "load_update_status", lambda deep_copy=True: stored)
    monkeypatch.setattr(common_update_routes, "get_scheduler_runtime_status", lambda data_dir: {
        "closing_run": running, "last_successful_closing_run": last_success, "is_data_scheduling_running": True})

    payload = _create_client().get("/api/system/update-status").get_json()

    assert payload["items"] == [{"name": "Institutional Trend", "status": "done", "superseded_by": "closing_run"}]
    assert payload["closing_run"]["status"] == "running"   # 화면의 자동 분석 상태는 지금 실행을 보인다
