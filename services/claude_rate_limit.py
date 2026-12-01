#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""단일 서버의 Claude 프로젝트 호출 간격과 429 대기 시각을 공유한다."""

import json
import os
import time
from hashlib import sha256
from pathlib import Path

from services.kr_market_data_cache_core import atomic_write_text
from services.kr_market_quota_runtime_service import QuotaFileLock

MIN_REQUEST_INTERVAL = 0.5

def key_fingerprint(key: str) -> str:
    return sha256(key.encode()).hexdigest()


def update_admission(fingerprint: str, *, cooldown: float | None = None) -> tuple[float, bool]:
    """대기 초와 429 여부를 반환하고, 즉시 승인했으면 다음 시작 시간을 기록한다."""
    data_dir = Path(os.getenv('DATA_DIR') or Path(__file__).resolve().parents[1] / 'data')
    data_dir.mkdir(parents=True, exist_ok=True)
    state_path = data_dir / 'claude_admission.json'
    with QuotaFileLock(str(state_path) + '.lock'):
        try:
            state = json.loads(state_path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            state = {}
        now = time.time()
        next_start, blocked_until = state.get(fingerprint, (0, 0))
        if cooldown is None:
            if blocked_until > now:
                return blocked_until - now, True
            if next_start > now:
                return next_start - now, False
            next_start = now + MIN_REQUEST_INTERVAL
        else:
            blocked_until = max(blocked_until, now + cooldown)
        state = {key: deadlines for key, deadlines in state.items() if max(deadlines) > now}
        state[fingerprint] = (next_start, blocked_until)
        # 이 파일은 화면용 캐시가 아니다. SQLite 캐시 삭제나 게시 잠금이 필요 없다.
        atomic_write_text(str(state_path), json.dumps(state, allow_nan=False), invalidate_fn=lambda _: None)
        return 0, False
