#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Naver collector HTTP request mixin
"""

import logging
import time
from typing import Dict

import requests

from engine.http_retry import retry_after_seconds


logger = logging.getLogger(__name__)


class NaverRequestMixin:
    """네이버 요청 재시도 로직을 제공한다."""

    _MAX_RETRY_WAIT_SECONDS = 3.0

    def _request(self, url: str, headers: Dict = None, timeout: int = 10, retries: int = 3):
        """
        HTTP 요청 헬퍼 (재시도 로직 포함)

        Args:
            url: 요청 URL
            headers: 헤더
            timeout: 타임아웃 (초)
            retries: 재시도 횟수

        Returns:
            Response 객체 또는 None
        """
        for attempt in range(retries):
            try:
                response = requests.get(url, headers=headers, timeout=timeout)

                status = response.status_code
                if status != 429 and not 500 <= status < 600:
                    return response
                if attempt + 1 >= retries:
                    logger.warning("Naver HTTP %d: 재시도 횟수를 모두 사용했습니다.", status)
                    return None

                wait_time = min((2 ** attempt) * 0.5, self._MAX_RETRY_WAIT_SECONDS)
                retry_after = getattr(response, "headers", {}).get("Retry-After")
                wait_time = max(wait_time, retry_after_seconds(retry_after, wait_time))
                if wait_time > self._MAX_RETRY_WAIT_SECONDS:
                    logger.warning("Naver HTTP %d: Retry-After가 요청 대기 한도를 넘었습니다.", status)
                    return None
                logger.warning("Naver HTTP %d: %.2f초 뒤 재시도합니다.", status, wait_time)
                time.sleep(wait_time)

            except requests.RequestException as e:
                if attempt < retries - 1:
                    wait_time = min((2 ** attempt) * 0.5, self._MAX_RETRY_WAIT_SECONDS)
                    logger.debug(f"Request failed ({e}). Retrying in {wait_time}s...")
                    time.sleep(wait_time)
                else:
                    logger.error(f"Request failed after {retries} attempts: {url}")
                    return None

        return None


__all__ = ["NaverRequestMixin"]
