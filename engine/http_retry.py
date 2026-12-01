#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""시장 데이터 공급자의 Retry-After 응답 헤더를 읽는다."""

import logging
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

logger = logging.getLogger(__name__)


def retry_after_seconds(header: str | None, fallback: float) -> float:
    if not header:
        return fallback
    header = header.strip()
    try:
        if header.isdecimal():
            return float(int(header))
        retry_at = parsedate_to_datetime(header)
        if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=timezone.utc)
        return max(0, (retry_at - datetime.now(timezone.utc)).total_seconds())
    except (ValueError, TypeError, OverflowError):
        logger.debug("유효하지 않은 Retry-After 값에 기본 대기 시간을 적용합니다.")
        return fallback
