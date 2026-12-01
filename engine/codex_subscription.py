#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Run a trusted private workload through the operator’s Codex CLI."""

import fcntl
import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
from collections.abc import Callable
from pathlib import Path


CODEX_CHAT_MODELS = (
    'codex', 'gpt-6.2-sol', 'gpt-6.2-astra', 'gpt-6.1-terra', 'gpt-6.1-sol',
    'gpt-6-sol', 'gpt-6-astra', 'gpt-6-luna', 'gpt-5.6-sol', 'gpt-5.6-terra', 'gpt-5.6-luna', 'gpt-5.5',
)

DISABLED_FEATURES = (
    'shell_tool', 'unified_exec', 'apps', 'plugins', 'remote_plugin', 'browser_use', 'browser_use_external',
    'computer_use', 'multi_agent', 'hooks', 'goals', 'code_mode', 'code_mode_host', 'code_mode_only',
    'skill_search', 'memories', 'view_image', 'image_generation',
)



def _codex_environment() -> dict[str, str]:
    return {key: os.environ[key] for key in ("PATH", "HOME", "CODEX_HOME", "TMPDIR", "USER", "LOGNAME", "LANG")
           if key in os.environ}


def _has_chatgpt_login(binary: str, work: str, env: dict[str, str]) -> bool:
    status = subprocess.run([binary, "login", "status"], cwd=work, env=env,
                            text=True, capture_output=True, timeout=10)
    return status.returncode == 0 and "Logged in using ChatGPT" in status.stdout + status.stderr


def codex_login_status() -> str:
    binary = shutil.which("codex")
    if not binary:
        return "unavailable"
    try:
        with tempfile.TemporaryDirectory(prefix="closing-bet-codex-status-") as work:
            return "connected" if _has_chatgpt_login(binary, work, _codex_environment()) else "disconnected"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def run_codex(
    prompt: str, *, model: str | None = None, effort: str | None = None, timeout: float = 90, before_request: Callable[[], None] | None = None,
) -> str:
    from engine.openai_profiles import OPENAI_EFFORTS, read_ai_settings

    effort = effort or read_ai_settings().get("ADMIN_CODEX_EFFORT") or "medium"
    if effort not in OPENAI_EFFORTS:
        raise ValueError("지원하지 않는 Codex 추론 강도입니다.")
    if model is not None and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", model):
        raise ValueError("Codex 모델 식별자가 올바르지 않습니다.")
    if len(prompt.encode("utf-8")) > 128 * 1024:
        raise ValueError("Codex 대화 문맥이 너무 깁니다. 새 대화에서 다시 시도해 주세요.")
    binary = shutil.which("codex")
    if binary is None:
        raise ValueError("서버에서 Codex CLI를 찾을 수 없습니다.")
    env = _codex_environment()
    lock_path = Path(tempfile.gettempdir()) / f"closing-bet-codex-{os.getuid()}.lock"
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        lock_info = os.fstat(fd)
        if lock_info.st_uid != os.getuid() or not stat.S_ISREG(lock_info.st_mode):
            raise ValueError("Codex 요청 잠금 파일을 확인해 주세요.")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("다른 Codex 요청이 진행 중입니다.") from None
        saved_cooldown = os.read(fd, 64).strip()
        if saved_cooldown.isdigit() and time.time() < int(saved_cooldown):
            raise ValueError("Codex 사용량 제한 대기 중입니다.")
        with tempfile.TemporaryDirectory(prefix="closing-bet-codex-chat-") as work:
            output = Path(work) / "answer"
            flags = [arg for feature in DISABLED_FEATURES for arg in ("--disable", feature)]
            args = [
                binary, "exec", "--ignore-user-config", "--ignore-rules", "--skip-git-repo-check",
                "--ephemeral", "-s", "read-only", "-c", 'forced_login_method="chatgpt"',
                "-c", 'approval_policy="never"', "-c", 'web_search="disabled"',
                "-c", "mcp_servers={}", "-c", "project_doc_max_bytes=0",
                *flags, *(["--model", model] if model else []), "-c", f'model_reasoning_effort="{effort}"', "--output-last-message", str(output), "-",
            ]
            if not _has_chatgpt_login(binary, work, env):
                raise ValueError("서버 실행 계정에서 Codex를 ChatGPT로 로그인해 주세요.")
            if before_request is not None:
                before_request()
            result = subprocess.run(args, input=prompt, cwd=work, env=env, text=True,
                                    capture_output=True, timeout=min(timeout, 90))
            if result.returncode and re.search(r"\b429\b|rate[ _-]?limit|usage limit", result.stdout + result.stderr, re.I):
                os.ftruncate(fd, 0)
                os.lseek(fd, 0, os.SEEK_SET)
                os.write(fd, str(int(time.time()) + 60).encode("ascii"))
                raise ValueError("Codex 사용량 제한에 도달했습니다. 잠시 후 다시 시도해 주세요.")
            if result.returncode or not output.is_file():
                raise ValueError("Codex 요청에 실패했습니다. 서버 로그인과 구독 사용량을 확인해 주세요.")
            answer = output.read_text(encoding="utf-8").strip()
            if not answer:
                raise ValueError("Codex가 빈 응답을 반환했습니다.")
    except subprocess.TimeoutExpired:
        raise ValueError("Codex 응답 시간이 초과되었습니다.") from None
    finally:
        os.close(fd)
    return answer
