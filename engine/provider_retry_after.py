#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""공급자의 Retry-After 응답을 대기 시간으로 변환한다."""

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime


def retry_after_seconds(value: str | None, default: float = 30.0) -> float:
    if not value:
        return default
    if value.isascii() and value.isdecimal() and len(value) <= 9:
        return max(1, int(value))
    try:
        scheduled = parsedate_to_datetime(value)
    except (ValueError, OverflowError):
        return default
    if scheduled.tzinfo is None:
        return default
    return max(1, (scheduled - datetime.now(timezone.utc)).total_seconds())
