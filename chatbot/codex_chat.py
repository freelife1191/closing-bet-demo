#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Codex CLI adapter for private operator chat."""

import json
from collections.abc import Callable, Generator

from engine.codex_subscription import run_codex

from .storage_history_helpers import iter_model_history_text


def stream_codex_chat(
    history: list[dict], parts: list, session_id: str, before_request: Callable[[], None] | None,
    *, model: str | None = None, effort: str | None = None,
) -> Generator[dict, None, tuple[str, dict]]:
    if any(not isinstance(part, str) for part in parts):
        raise ValueError("운영자 Codex 채팅은 텍스트만 지원합니다.")
    messages = [{"role": role, "content": "\n".join(text)} for role, text in iter_model_history_text(history)]
    messages.append({"role": "user", "content": "\n".join(parts)})
    prompt = "아래 대화에 텍스트로만 응답하세요. 도구를 사용하지 마세요.\n" + json.dumps(messages, ensure_ascii=False)
    answer = run_codex(prompt, model=model, effort=effort, before_request=before_request)
    yield {"chunk": answer, "answer_chunk": answer, "session_id": session_id}
    return answer, {}
