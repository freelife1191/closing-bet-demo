#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
데이터 초기화 스크립트 (Data Initialization Script)
- 실시간 시장 데이터 수집 (yfinance)
- 필요한 데이터 파일 생성
- 에러 처리 및 진행률 표시 개선
"""

import os
import sys
import pandas as pd
import json
import math
import socket
import yfinance as yf
import time
import random
import logging
from collections import deque
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from datetime import datetime, timedelta, timezone

# [FIX] Filter out pykrx's broken logging calls
class PykrxFilter(logging.Filter):
    def filter(self, record):
        # pykrx.website.comm.util calls logging.info(args, kwargs) which causes TypeError
        if 'pykrx' in record.pathname and 'util.py' in record.pathname:
            return False
        return True

# Apply filter to root logger (Logger.filter runs before handlers/formatting)
logging.getLogger().addFilter(PykrxFilter())
# If no handlers yet (basicConfig not called), we might need to add it later or rely on basicConfig


# 네트워크 타임아웃 설정 (30초) - 무한 대기 방지
socket.setdefaulttimeout(30)

# Import shared state for stop logic
try:
    import engine.shared as shared_state
except ImportError:
    import sys, os
    root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if root_dir not in sys.path:
        sys.path.append(root_dir)
    try:
        import engine.shared as shared_state
    except ImportError:
        class MockShared:
            STOP_REQUESTED = False
        shared_state = MockShared()

# yfinance for real market data
try:
    import yfinance as yf
    YFINANCE_AVAILABLE = True
except ImportError:
    YFINANCE_AVAILABLE = False

# 루트 디렉토리 설정
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)
import asyncio

from numpy_json_encoder import NumpyEncoder
from engine.config import config, app_config
from engine.constants import SCREENING
from engine.data_sources_stock_price import fetch_stock_price_from_toss
from engine.constants_market_system import TickerSymbols
from engine.collectors import EnhancedNewsCollector
from engine.llm_analyzer import LLMAnalyzer
from engine.market_schedule import MarketSchedule
from engine.pandas_utils_safe import safe_bool, safe_optional_float
from engine.vcp_ai_orchestration_helpers import VCP_AI_RECOMMENDATION_FIELDS
from services.kis_market import fetch_daily_prices as fetch_kis_daily_prices
from services.kis_supply import collect_kis_supply, last_kis_outcome
from services.kr_market_data_cache_core import atomic_write_text
from services.kr_market_vcp_reanalysis_service import signals_log_lock, write_vcp_signals_csv_atomic
from services.selection_input_quality import (
    KST, LIVE_SUFFIX, SelectionInputQuality, complete_supply_rows, live_supply_rows, require_selection_inputs, selection_supply_window, selection_universe,
    supply_candidate_order, supply_coverage, supply_coverage_ready, supply_shortfall_text, valid_price_tickers,
    valid_supply_amounts, valid_unique_supply_rows,
)
from services.kr_market_data_cache_service import load_csv_file

from services.update_diagnostics import (
    diagnostic_run_id, note_price_refresh, read_supply_backfill_history, record_update_events,
    set_supply_failure, start_price_refresh, supply_failure_coverage, supply_failure_reason,
)

# =====================================================
# 주말/휴일 처리를 위한 유틸리티 함수
# =====================================================


def get_last_trading_date(reference_date=None, strict=False):
    """
    마지막 개장일 날짜를 반환합니다.
    - 주말(토/일)인 경우 금요일로 이동
    - 금요일이 휴일인 경우 pykrx를 통해 실제 마지막 개장일 확인
    
    Args:
        reference_date: 기준 날짜 (datetime 객체). None이면 오늘 날짜 사용.
        strict: True 면 지수로 개장일을 확인하지 못했을 때 달력 폴백 대신 RuntimeError
    
    Returns:
        tuple: (last_trading_date_str, last_trading_date_obj)
               - last_trading_date_str: 'YYYYMMDD' 형식의 문자열
               - last_trading_date_obj: datetime 객체
    """
    if reference_date is None:
        reference_date = datetime.now()

    # 한국 정규장 마감(15:30 KST) + 데이터 갱신 마진 이전이면, 오늘이 거래일이어도
    # 종가 데이터가 없거나 불완전하므로 직전 거래일을 기준으로 잡는다.
    now_kst = datetime.now(timezone(timedelta(hours=9)))
    if reference_date.date() == now_kst.date() and now_kst.hour < 16:
        reference_date = reference_date - timedelta(days=1)

    target_date = reference_date

    # 1차: 주말 처리 (토/일 → 금요일로 이동)
    if target_date.weekday() == 5:  # 토요일
        target_date -= timedelta(days=1)
    elif target_date.weekday() == 6:  # 일요일
        target_date -= timedelta(days=2)
    
    # 2차: pykrx를 통해 실제 개장일 확인
    try:
        from pykrx import stock
        
        # 최근 10일간 거래일 조회 (휴일 연속 대비)
        start_check = (target_date - timedelta(days=10)).strftime('%Y%m%d')
        end_check = target_date.strftime('%Y%m%d')
        
        # KOSPI 지수의 OHLCV로 개장일 확인
        kospi_data = stock.get_index_ohlcv_by_date(start_check, end_check, "1001")
        
        if not kospi_data.empty:
            # 마지막 거래일을 가져옴
            last_trading_date = kospi_data.index[-1]
            last_trading_date_str = last_trading_date.strftime('%Y%m%d')
            log(f"마지막 개장일 확인: {last_trading_date_str}", "DEBUG")
            return last_trading_date_str, last_trading_date
        else:
            log(f"개장일 미확인: pykrx 지수 데이터 없음 (기준 {target_date.strftime('%Y%m%d')}, 휴장일일 수 있음)", "WARNING")

    except ImportError:
        log("개장일 미확인: pykrx 미설치", "WARNING")
    except Exception as e:
        # [INFRA-106] 지수명 KeyError, KRX 미인증·점검 등. 공휴일을 거래일로 볼 수 있으므로 WARNING 으로 남긴다
        log(f"개장일 미확인: pykrx 지수 조회 실패 ({e})", "WARNING")

    if strict:
        raise RuntimeError("마지막 개장일을 확인하지 못했습니다")
    holidays = set(MarketSchedule.known_holidays())
    while target_date.weekday() >= 5 or target_date.date() in holidays:
        target_date -= timedelta(days=1)
    log(f"등록된 거래일 달력으로 진행합니다: {target_date.strftime('%Y%m%d')}", "WARNING")
    return target_date.strftime('%Y%m%d'), target_date


# =====================================================
# 실시간 시장 데이터 수집 함수
# =====================================================


def fetch_stock_price(ticker):
    """개별 종목 실시간 가격 수집"""
    import requests
    
    # 1. Try yfinance
    if YFINANCE_AVAILABLE:
        try:
            # 한국 종목은 .KS (KOSPI) 또는 .KQ (KOSDAQ) 접미사 필요
            yahoo_ticker = f"{ticker}.KS"
            
            # yfinance 에러 로그 억제 및 안전한 다운로드
            import logging as _logging
            yf_logger = _logging.getLogger('yfinance')
            original_level = yf_logger.level
            yf_logger.setLevel(_logging.CRITICAL)
            
            hist = pd.DataFrame()
            try:
                 hist = yf.download(yahoo_ticker, period='5d', progress=False, threads=False)
            except: pass
            finally:
                 yf_logger.setLevel(original_level)

            # 데이터 유효성 검사 (Close 컬럼 존재 여부)
            is_valid = False
            if not hist.empty:
                 if isinstance(hist.columns, pd.MultiIndex):
                      if 'Close' in hist.columns.get_level_values(0): is_valid = True
                 elif 'Close' in hist.columns:
                      is_valid = True
            
            if not is_valid:
                # KOSDAQ 시도
                yahoo_ticker = f"{ticker}.KQ"
                yf_logger.setLevel(_logging.CRITICAL)
                try:
                    hist = yf.download(yahoo_ticker, period='5d', progress=False, threads=False)
                except: pass
                finally:
                    yf_logger.setLevel(original_level)

            if not hist.empty:
                # Extract Close series safely
                close_series = None
                if isinstance(hist.columns, pd.MultiIndex):
                    try:
                        close_series = hist['Close']
                        if isinstance(close_series, pd.DataFrame): 
                            close_series = close_series.iloc[:, 0]
                    except:
                        # 최악의 경우 첫 번째 컬럼
                        close_series = hist.iloc[:, 0]
                elif 'Close' in hist.columns:
                    close_series = hist['Close']
                else:
                    close_series = hist.iloc[:, 0]
                
                # Ensure it is a Series
                if isinstance(close_series, pd.DataFrame):
                    close_series = close_series.iloc[:, 0]

                if not close_series.empty:
                    # 스칼라 값 변환 (.item() 사용)
                    def get_val(s, idx):
                        val = s.iloc[idx]
                        return val.item() if hasattr(val, 'item') else val

                    current = get_val(close_series, -1)
                    prev = get_val(close_series, -2) if len(close_series) > 1 else current
                    
                    change_pct = ((current - prev) / prev) * 100 if prev > 0 else 0
                    return {
                        'price': round(float(current), 0),
                        'change_pct': round(float(change_pct), 2),
                        'prev_close': round(float(prev), 0)
                    }
        except Exception as e:
            pass

    # 2. Try Toss Securities API (Fallback 1)
    try:
        toss = fetch_stock_price_from_toss(ticker)
        if toss:
            return {key: toss[key] for key in ('price', 'change_pct', 'prev_close')}
    except Exception as e:
        log(f"Toss 시세 조회 실패 ({ticker}): {type(e).__name__}", "DEBUG")

    # 3. Try Naver Securities API (Fallback 2)
    try:
        naver_url = f"https://m.stock.naver.com/api/stock/{str(ticker).zfill(6)}/basic"
        headers = {'User-Agent': 'Mozilla/5.0'}
        res = requests.get(naver_url, headers=headers, timeout=3)
        if res.status_code == 200:
            data = res.json()
            if 'closePrice' in data:
                current = float(data['closePrice'].replace(',', ''))
                change_pct = float(data.get('fluctuationsRatio', 0))
                prev = float(data.get('compareToPreviousClosePrice', '0').replace(',', ''))
                
                # Naver 'compareToPreviousClosePrice' is the diff, not the price itself usually? 
                # Actually closer inspection of Naver API:
                # compareToPreviousClosePrice is the diff value. 
                # prev_close = current - diff (if up) or current + diff (if down)
                # But safer to calculate from percentage if available.
                # Let's derive prev from current and change_pct to be safe
                
                prev_calc = current / (1 + (change_pct / 100)) if change_pct != -100 else 0
                
                return {
                    'price': round(current, 0),
                    'change_pct': round(change_pct, 2),
                    'prev_close': round(prev_calc, 0)
                }
    except Exception as e:
        # log(f"Naver API Fallback failed for {ticker}: {e}", "WARNING")
        pass

    return None


# 색상 코드 (터미널)
class Colors:
    HEADER = '\033[95m'
    OKBLUE = '\033[94m'
    OKCYAN = '\033[96m'
    OKGREEN = '\033[92m'
    WARNING = '\033[93m'
    FAIL = '\033[91m'
    ENDC = '\033[0m'
    BOLD = '\033[1m'
    UNDERLINE = '\033[4m'

def log(message, level="INFO"):
    # File logging
    if level == "ERROR":
        logging.error(f"[init_data] {message}")
    elif level == "WARNING":
        logging.warning(f"[init_data] {message}")
    elif level == "SUCCESS":
        logging.info(f"[init_data] ✅ {message}")
    elif level == "DEBUG":
        logging.debug(f"[init_data] {message}")
    else:
        logging.info(f"[init_data] {message}")

    # Console logging
    if level == "SUCCESS":
        print(f"{Colors.OKGREEN}✅ {message}{Colors.ENDC}", flush=True)
    elif level == "ERROR":
        print(f"{Colors.FAIL}❌ {message}{Colors.ENDC}", flush=True)
    elif level == "WARNING":
        print(f"{Colors.WARNING}⚠️  {message}{Colors.ENDC}", flush=True)
    elif level == "HEADER":
        print(f"\n{Colors.HEADER}{Colors.BOLD}{'='*60}{Colors.ENDC}", flush=True)
        print(f"{Colors.HEADER}{message}{Colors.ENDC}", flush=True)
        print(f"{Colors.HEADER}{'='*60}{Colors.ENDC}", flush=True)
    elif level == "DEBUG":
        pass  # Skip console output for debug
    else:
        # INFO logs also skipped in console if not important, but keep default behavior for now or strict?
        # User wants "only errors when there is an error", but some info might be useful.
        # Let's keep INFO printing but move verbose logs to DEBUG.
        print(f"📌 {message}", flush=True)


def ensure_directory(dir_path):
    """디렉토리가 존재하는지 확인하고, 없으면 생성합니다."""
    if not os.path.exists(dir_path):
        os.makedirs(dir_path)
        log(f"디렉토리 생성됨: {dir_path}", "SUCCESS")
    else:
        log(f"디렉토리 확인됨: {dir_path}")


def _normalize_trend_date_token(value):
    """수급 상세 응답의 날짜 토큰을 YYYY-MM-DD 문자열로 정규화한다."""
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


def _collect_toss_trend_rows_for_ticker(ticker: str, expected_latest_dt: datetime, collector=None) -> list[dict]:
    """Toss 최신 5거래일 상세를 date/ticker/foreign_buy/inst_buy 행으로 변환한다."""
    try:
        if collector is None:
            from engine.toss_collector import TossCollector

            collector = TossCollector()
        trend_payload = collector.get_investor_trend(ticker, days=5) or {}
    except Exception as error:
        if collector is not None:
            collector.last_request_outcome = "provider_error"
        log(f"[Supply Trend][Toss] {ticker} 조회 실패: {type(error).__name__}", "DEBUG")
        return []

    details = trend_payload.get("details", [])
    if not isinstance(details, list):
        collector.last_request_outcome = "parse_error"
        return []

    rows = []
    future_rows = 0
    for item in details:
        if not isinstance(item, dict):
            continue

        normalized_date = _normalize_trend_date_token(
            item.get("baseDate") or item.get("tradeDate") or item.get("date")
        )
        if not normalized_date:
            continue

        try:
            row_dt = datetime.strptime(normalized_date, "%Y-%m-%d")
        except ValueError:
            continue

        if row_dt.date() > expected_latest_dt.date():
            future_rows += 1
            continue

        # [INFRA-095] 빈 종가·순매수 수량을 0 으로 채우지 않고 그 행을 버린다. 실제 0 수량은 저장한다
        try:
            close = float(item["close"])
            foreign_volume = float(item["netForeignerBuyVolume"])
            institution_volume = float(item["netInstitutionBuyVolume"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (close > 0 and math.isfinite(close) and math.isfinite(foreign_volume) and math.isfinite(institution_volume)):
            continue
        foreign_amount = foreign_volume * close
        institution_amount = institution_volume * close
        if not (math.isfinite(foreign_amount) and math.isfinite(institution_amount)):
            continue
        rows.append(
            {
                "date": normalized_date,
                "ticker": str(ticker).zfill(6),
                "foreign_buy": int(foreign_amount),
                "inst_buy": int(institution_amount),
                "source": "toss",
            }
        )

    # 기준일 이후 행뿐이면 기준일까지의 자료가 없는 빈 응답(no_data)이고, 그 밖에 읽은 행이 없으면 파싱 실패다
    if details and not rows and future_rows < len(details):
        collector.last_request_outcome = "parse_error"
    return rows


def _backfill_institutional_trend_from_toss(
    *,
    tickers_set: set[str],
    file_path: str,
    expected_latest_dt: datetime,
    run_id: str | None = None,
) -> bool:
    """유효 행을 보존하며 선정에 필요한 거래일의 결측만 복구한다."""
    from engine.toss_collector import TossCollector

    target_day = expected_latest_dt.strftime("%Y-%m-%d")
    dates = selection_supply_window(target_day)
    expected_tickers = selection_universe(tickers_set)
    directory = os.path.dirname(file_path) or "."
    run_id = run_id or diagnostic_run_id()
    existing = pd.DataFrame()
    if os.path.exists(file_path):
        try:
            existing = pd.read_csv(file_path, dtype={"ticker": str, "date": str})
        except pd.errors.EmptyDataError:
            pass

    valid = valid_unique_supply_rows(existing, expected_tickers, dates)
    coverage = {ticker: set(group["date"]) for ticker, group in valid.groupby("ticker")} if not valid.empty else {}
    priced = valid_price_tickers(load_csv_file(directory, "daily_prices.csv", deep_copy=False), expected_tickers, target_day)
    counts = supply_coverage(existing, expected_tickers, target_day, priced)
    threshold, target_count, complete_count = counts["required"], counts["target_valid"], counts["window_complete"]
    attempts, retry_at = read_supply_backfill_history(directory, target_day)
    # [INFRA-125] KIS 와 같은 순서. 줄일 수 있는 부족분이 많은 종목 → 시도하지 않은 종목 → 빠진 거래일이 적은 종목.
    # 유효 종가 종목이 기준보다 적으면 5거래일 기준은 백필로 채울 수 없으므로 그 요청을 쓰지 않는다
    candidates = supply_candidate_order(
        expected_tickers, coverage, dates, target_day, priced, attempts,
        target_short=target_count < threshold,
        window_short=complete_count < threshold and counts["priced"] >= threshold,
    )
    incomplete_priced = deque(ticker for ticker in candidates if ticker in priced) if counts["priced"] >= threshold else deque()
    missing_target = deque(ticker for ticker in candidates if target_day not in coverage.get(ticker, ()))
    attempted = set()
    collected_rows: list[dict] = []
    events = []
    consecutive_errors = client_state_streak = 0
    # 대상 종목이 없으면 0 >= 0 으로 기준 충족처럼 보이지 않게 사유를 따로 둔다
    stop_reason = "candidate_exhausted" if expected_tickers else "empty_universe"
    collector = TossCollector() if candidates else None
    while True:
        if shared_state.STOP_REQUESTED:
            stop_reason = "user_stop"
            break
        if expected_tickers and target_count >= threshold and complete_count >= threshold:
            stop_reason = "coverage_met"
            break
        if target_count < threshold and missing_target:
            queue = missing_target
        elif complete_count < threshold and incomplete_priced:
            queue = incomplete_priced
        else:
            break
        if retry_at > time.time() or getattr(collector, "cooling_down", False):
            stop_reason = "cooldown"
            break
        ticker = queue.popleft()
        if ticker in attempted:
            continue
        if len(attempted) >= SCREENING.SUPPLY_FALLBACK_MAX_TICKERS:
            stop_reason = "request_limit"
            break
        if attempted:
            time.sleep(SCREENING.SUPPLY_FALLBACK_MIN_INTERVAL_SECONDS)
            if shared_state.STOP_REQUESTED:
                stop_reason = "user_stop"
                break
        attempted.add(ticker)
        ticker_rows = _collect_toss_trend_rows_for_ticker(ticker, expected_latest_dt, collector)
        outcome = getattr(collector, "last_request_outcome", "no_data")
        days = coverage.setdefault(ticker, set())
        missing_rows = [row for row in ticker_rows if row["date"] in dates and row["date"] not in days]
        if missing_rows:
            frame = valid_unique_supply_rows(pd.DataFrame(missing_rows), {ticker}, dates)
            if not frame.empty:
                collected_rows.extend(frame.to_dict("records"))
                added = set(frame["date"])
                target_count += int(target_day in added)
                days.update(added)
                complete_count += int(ticker in priced and days == dates)
            outcome = "ok" if not frame.empty else "parse_error"
        elif ticker_rows:
            outcome = "no_missing_dates"
        elif outcome == "ok":
            outcome = "no_data"
        details = {"outcome": outcome, "returned_rows": len(ticker_rows)}
        http_status = getattr(collector, "last_http_status", None)
        if isinstance(http_status, int):
            details["http_status"] = http_status
        provider_code = getattr(collector, "last_provider_code", None)
        if isinstance(provider_code, str):
            details["provider_code"] = provider_code
        provider_keys = getattr(collector, "last_provider_keys", None)
        if isinstance(provider_keys, list) and provider_keys:
            details["provider_keys"] = provider_keys
        events.append(("toss_attempt", ticker, details))
        # [INFRA-123] 서로 다른 종목의 연속 HTTP 400 도 공급자 오류다. 404·빈 응답·파싱 실패·요청 제한은 세지 않는다
        # [INFRA-124] invalid-client-state 거부도 같은 연속 오류로 세고, 연속 구간이 모두 거부였는지 따로 본다
        if outcome in {"provider_error", "http_400", "client_state_rejected"}:
            consecutive_errors += 1
            client_state_streak = client_state_streak + 1 if outcome == "client_state_rejected" else 0
        else:
            consecutive_errors = client_state_streak = 0
        if outcome == "not_configured":
            # [INFRA-130] Toss 자격 증명이 없거나 토큰 발급이 거부됐다. 공급자 장애가 아니므로 오류로 세지 않고 끝낸다
            stop_reason = "not_configured"
            break
        if outcome == "cooldown" or getattr(collector, "cooling_down", False):
            retry_at = time.time() + float(getattr(collector, "cooldown_remaining", 0))
            events.append(("toss_cooldown", "supply", {"retry_at_epoch": retry_at}))
            stop_reason = "cooldown"
            break
        if consecutive_errors >= SCREENING.SUPPLY_FALLBACK_PROVIDER_ERROR_LIMIT:
            stop_reason = "client_state_rejected" if client_state_streak == consecutive_errors else "provider_errors"
            break

    try:
        final_df = _merge_save_csv(pd.DataFrame(collected_rows), file_path, repair_supply=True) if collected_rows else existing
    except Exception as error:
        error_type = type(error).__name__
        events.append(("toss_backfill", "supply", {
            "reason": "save_error", "attempted": len(attempted), "error_type": error_type,
        }))
        record_update_events(directory, run_id, target_day, events)
        log(f"수급 Toss 백필 저장 실패: {error_type}", "ERROR")
        raise
    counts = supply_coverage(final_df, expected_tickers, target_day, priced)
    target_count, complete_count = counts["target_valid"], counts["window_complete"]
    ready = supply_coverage_ready(counts)
    if shared_state.STOP_REQUESTED:
        stop_reason = "user_stop"
    elif stop_reason == "candidate_exhausted" and ready:
        stop_reason = "coverage_met"
    events.append(("toss_backfill", "supply", {
        "reason": stop_reason, **counts,
        "target_shortfall": max(0, threshold - target_count),
        "window_shortfall": max(0, threshold - complete_count),
        "attempted": len(attempted), "retry_at_epoch": retry_at,
    }))
    record_update_events(directory, run_id, target_day, events)
    log(
        f"수급 Toss 백필 종료: {target_day} 당일 {target_count}/{len(expected_tickers)}, "
        f"유효 종가 5거래일 {complete_count}/{len(expected_tickers)}, 기준 {threshold} "
        f"({supply_shortfall_text(counts)}), 사유 {stop_reason}",
        "WARNING",
    )
    success = ready and stop_reason != "user_stop"
    if not success:
        reason = {
            "cooldown": "supply_provider_cooldown",
            "provider_errors": "supply_provider_errors",
            "client_state_rejected": "supply_provider_client_state",
            "user_stop": "supply_stopped",
            "empty_universe": "supply_universe_empty",
        }.get(stop_reason, "supply_coverage_shortfall")
        # 공급자 중단 사유는 그대로 두고, 공급자 문제가 없는데 미달이면 기준일 종가가 원인이다(수치는 coverage.priced)
        if reason == "supply_coverage_shortfall" and counts["priced"] < threshold:
            reason = "supply_prices_missing"
        set_supply_failure(reason, counts)
    return success


def _build_vcp_signals_latest_payload(
    *, target_date: str | None, signals: list[dict] | None,
    input_quality: dict | None = None, screening_stats: dict | None = None,
    ai_summary: dict | None = None,
) -> dict:
    payload = {
        "date": str(target_date or datetime.now().strftime("%Y-%m-%d")),
        "generated_at": datetime.now().isoformat(),
        "total_candidates": len(signals or []),
        "filtered_count": len(signals or []),
        "signals": signals or [],
    }
    if input_quality is not None:
        payload["input_quality"] = input_quality
    if screening_stats is not None:
        payload["screening_stats"] = screening_stats
    if ai_summary is not None:
        payload["ai_summary"] = ai_summary
    return payload

def create_korean_stocks_list():
    """한국 주식 목록 생성 - pykrx로 시가총액 상위 종목 조회"""
    log("한국 주식 목록 생성 중 (pykrx 시가총액 상위)...")
    try:
        from pykrx import stock
        # from datetime import datetime
        
        today = datetime.now().strftime('%Y%m%d')
        
        all_data = []
        
        def get_market_cap_safe(target_date, market):
            try:
                df = stock.get_market_cap(target_date, market=market)
                if not df.empty:
                    return df
            except:
                pass
            return pd.DataFrame()

        # KOSPI
        kospi_cap = get_market_cap_safe(today, "KOSPI")
        if kospi_cap.empty: # 오늘 데이터 없으면 하루 전 시도
             from datetime import timedelta
             prev_date = (datetime.now() - timedelta(days=1)).strftime('%Y%m%d')
             log(f"오늘({today}) KOSPI 데이터 없음. 전일({prev_date}) 데이터 시도...", "WARNING")
             kospi_cap = get_market_cap_safe(prev_date, "KOSPI")

        if not kospi_cap.empty:
            # 시가총액 순 정렬 후 상위 1000개 (VCP 발굴 확률 확대를 위해 대폭 증가)
            kospi_cap = kospi_cap.sort_values('시가총액', ascending=False).head(1000)
            for ticker in kospi_cap.index:
                try:
                    name = stock.get_market_ticker_name(ticker)
                    all_data.append({'ticker': ticker, 'name': name, 'market': 'KOSPI', 'sector': ''})
                except: pass
            log(f"KOSPI 시가총액 상위 {len(kospi_cap)} 종목 수집", "SUCCESS")
        else:
            log("KOSPI 시가총액 조회 실패", "WARNING")

        # KOSDAQ
        kosdaq_cap = get_market_cap_safe(today, "KOSDAQ")
        if kosdaq_cap.empty: 
             from datetime import timedelta
             prev_date = (datetime.now() - timedelta(days=1)).strftime('%Y%m%d')
             log(f"오늘({today}) KOSDAQ 데이터 없음. 전일({prev_date}) 데이터 시도...", "WARNING")
             kosdaq_cap = get_market_cap_safe(prev_date, "KOSDAQ")

        if not kosdaq_cap.empty:
            # 시가총액 순 정렬 후 상위 1000개 (코스닥 포함 요청 반영)
            kosdaq_cap = kosdaq_cap.sort_values('시가총액', ascending=False).head(1000)
            for ticker in kosdaq_cap.index:
                try:
                    name = stock.get_market_ticker_name(ticker)
                    all_data.append({'ticker': ticker, 'name': name, 'market': 'KOSDAQ', 'sector': ''})
                except: pass
            log(f"KOSDAQ 시가총액 상위 {len(kosdaq_cap)} 종목 수집", "SUCCESS")
        else:
            log("KOSDAQ 시가총액 조회 실패", "WARNING")
        
        if all_data:
            df = pd.DataFrame(all_data)
            file_path = os.path.join(BASE_DIR, 'data', 'korean_stocks_list.csv')
            df.to_csv(file_path, index=False, encoding='utf-8-sig')
            log(f"종목 목록 생성 완료: {file_path} ({len(df)} 종목)", "SUCCESS")
            return True
        else:
            raise Exception("시가총액 데이터 수집 실패")
        
    except Exception as e:
        log(f"pykrx 종목 조회 실패: {e} - 기본 종목 사용", "WARNING")
        # 폴백: 시가총액 상위 주요 종목 (KOSPI + KOSDAQ)
        data = {
            'ticker': [
                # KOSPI 상위 20개
                '005930', '000660', '005380', '373220', '207940', '000270', '035420', '068270', '105560', '055550',
                '035720', '003550', '015760', '028260', '017670', '032830', '009150', '251270', '012330', '034730',
                # KOSDAQ 상위 10개 + 인기/급등주 (알테오젠, 리노공업 등)
                '247540', '086520', '196170', '263750', '145020', '403870', '328130', '091990', '336370', '058470',
                '293490', '214150', '035900', '041510', '036930', '039030', '035760', '022100', '042700', '064350'
            ],
            'name': [
                # KOSPI
                '삼성전자', 'SK하이닉스', '현대차', 'LG에너지솔루션', '삼성바이오로직스', '기아', 'NAVER', '셀트리온', 'KB금융', '신한지주',
                '카카오', 'LG', '한국전력', '삼성물산', 'SK텔레콤', '삼성생명', '삼성전기', '넷마블', '현대모비스', 'SK',
                # KOSDAQ
                '에코프로비엠', '에코프로', '알테오젠', '펄어비스', '휴젤', '피에이치에이', '루닛', '셀트리온제약', '솔브레인', '리노공업',
                '카카오게임즈', '클래시스', 'JYP Ent.', '에스엠', '주성엔지니어링', '이오테크닉스', 'CJ ENM', '포스코DX', '한미반도체', '현대로템'
            ],
            'market': [
                'KOSPI', 'KOSPI', 'KOSPI', 'KOSPI', 'KOSPI', 'KOSPI', 'KOSPI', 'KOSPI', 'KOSPI', 'KOSPI',
                'KOSPI', 'KOSPI', 'KOSPI', 'KOSPI', 'KOSPI', 'KOSPI', 'KOSPI', 'KOSPI', 'KOSPI', 'KOSPI',
                'KOSDAQ', 'KOSDAQ', 'KOSDAQ', 'KOSDAQ', 'KOSDAQ', 'KOSDAQ', 'KOSDAQ', 'KOSDAQ', 'KOSDAQ', 'KOSDAQ',
                'KOSDAQ', 'KOSDAQ', 'KOSDAQ', 'KOSDAQ', 'KOSDAQ', 'KOSDAQ', 'KOSDAQ', 'KOSDAQ', 'KOSDAQ', 'KOSDAQ'
            ],
            'sector': [
                '반도체', '반도체', '자동차', '2차전지', '헬스케어', '자동차', '인터넷', '헬스케어', '금융', '금융',
                '인터넷', '지주', '에너지', '건설', '통신', '금융', '전기전자', '게임', '자동차부품', '지주',
                '2차전지', '2차전지', '헬스케어', '게임', '헬스케어', '자동차부품', 'AI/의료', '헬스케어', '반도체소재', '반도체장비',
                '게임', '미용기기', '엔터', '엔터', '반도체장비', '반도체장비', '미디어', 'IT서비스', '반도체장비', '방산'
            ],
        }
        df = pd.DataFrame(data)
        file_path = os.path.join(BASE_DIR, 'data', 'korean_stocks_list.csv')
        df.to_csv(file_path, index=False, encoding='utf-8-sig')
        log(f"기본 종목 목록 생성 완료: {file_path} ({len(df)} 종목 - KOSPI 15개 + KOSDAQ 10개)", "SUCCESS")
        return True


def _chunk_items(items, chunk_size):
    """리스트를 chunk_size 단위로 나눈다."""
    safe_chunk_size = max(1, int(chunk_size or 1))
    for idx in range(0, len(items), safe_chunk_size):
        yield items[idx: idx + safe_chunk_size]


def _extract_yfinance_ohlcv(raw_df: pd.DataFrame, symbol: str) -> pd.DataFrame:
    """yfinance download 결과에서 특정 심볼의 OHLCV를 표준 컬럼으로 정규화한다."""
    if raw_df is None or raw_df.empty:
        return pd.DataFrame()

    target_df = raw_df
    if isinstance(raw_df.columns, pd.MultiIndex):
        level0_values = raw_df.columns.get_level_values(0)
        level1_values = raw_df.columns.get_level_values(1)
        if symbol in level0_values:
            target_df = raw_df[symbol].copy()
        elif symbol in level1_values:
            target_df = raw_df.xs(symbol, axis=1, level=1, drop_level=True).copy()
        else:
            return pd.DataFrame()
    else:
        target_df = raw_df.copy()

    rename_map = {}
    for col in target_df.columns:
        normalized = str(col).strip().lower()
        if normalized in {"open", "high", "low", "close", "volume"}:
            rename_map[col] = normalized
        elif normalized == "adj close":
            rename_map[col] = "adj_close"
    target_df = target_df.rename(columns=rename_map)

    required_cols = ["open", "high", "low", "close", "volume"]
    if not all(col in target_df.columns for col in required_cols):
        return pd.DataFrame()

    normalized_df = target_df[required_cols].copy()

    if not isinstance(normalized_df.index, pd.DatetimeIndex):
        normalized_df.index = pd.to_datetime(normalized_df.index, errors="coerce")
    normalized_df = normalized_df[~normalized_df.index.isna()]
    if normalized_df.empty:
        return pd.DataFrame()

    for col in required_cols:
        normalized_df[col] = pd.to_numeric(normalized_df[col], errors="coerce")
    normalized_df = normalized_df.dropna(subset=required_cols)
    if normalized_df.empty:
        return pd.DataFrame()

    normalized_df[required_cols] = normalized_df[required_cols].astype(int)
    return normalized_df


def _append_yfinance_rows(new_data_list: list, ticker: str, normalized_df: pd.DataFrame) -> int:
    """정규화된 OHLCV DataFrame을 최종 저장 포맷으로 변환해 리스트에 추가한다."""
    if normalized_df is None or normalized_df.empty:
        return 0

    subset = normalized_df.reset_index()
    date_col = subset.columns[0]
    subset = subset.rename(columns={date_col: "date"})
    subset["date"] = pd.to_datetime(subset["date"], errors="coerce").dt.strftime("%Y-%m-%d")
    subset = subset.dropna(subset=["date"])
    if subset.empty:
        return 0

    subset["ticker"] = str(ticker).zfill(6)
    subset = subset[["date", "ticker", "open", "high", "low", "close", "volume"]]
    new_data_list.append(subset)
    return len(subset)


def _download_yfinance_with_timeout(
    yf_module,
    symbols,
    *,
    start: str,
    end: str,
    use_threads: bool,
    request_timeout: int,
    call_timeout_seconds: int,
    group_by: str | None = None,
) -> pd.DataFrame:
    """yfinance 호출 자체를 별도 스레드로 실행해 하드 타임아웃을 보장한다."""

    def _run_download():
        kwargs = {
            "start": start,
            "end": end,
            "progress": False,
            "threads": bool(use_threads),
            "timeout": request_timeout,
        }
        if group_by:
            kwargs["group_by"] = group_by
        return yf_module.download(symbols, **kwargs)

    executor = ThreadPoolExecutor(max_workers=1)
    future = executor.submit(_run_download)
    try:
        return future.result(timeout=call_timeout_seconds)
    finally:
        executor.shutdown(wait=False, cancel_futures=True)


def fetch_prices_yfinance(
    start_date,
    end_date,
    file_path,
    chunk_size=100,
    request_timeout=8,
    use_threads=True,
    call_timeout_seconds=20,
    max_runtime_seconds=300,
):
    """yfinance를 이용한 가격 데이터 수집 폴백 (배치 다운로드 + 타임아웃)."""
    try:
        if start_date.date() > end_date.date():
            log(
                f"yfinance 수집: 시작일({start_date.strftime('%Y-%m-%d')})이 종료일({end_date.strftime('%Y-%m-%d')})보다 미래입니다. (최신 상태)",
                "SUCCESS",
            )
            return True

        import yfinance as yf

        log("yfinance 백업 수집 모드 가동...", "DEBUG")
        stocks_file = os.path.join(BASE_DIR, "data", "korean_stocks_list.csv")
        if not os.path.exists(stocks_file):
            log("종목 리스트 파일이 없어 yfinance 수집 불가", "ERROR")
            note_price_refresh(failure="universe_missing")
            return False

        try:
            stocks_df = pd.read_csv(stocks_file, dtype={"ticker": str})
        except (OSError, ValueError, pd.errors.ParserError) as read_error:
            # 종목 리스트를 못 읽은 것은 공급자 실패가 아니다
            log(f"종목 리스트를 읽지 못해 yfinance 수집 불가: {type(read_error).__name__}", "ERROR")
            note_price_refresh(failure="universe_missing", error_type=type(read_error).__name__)
            return False
        if stocks_df.empty or "ticker" not in stocks_df.columns:
            log("종목 리스트가 비어 있어 yfinance 수집을 건너뜁니다.", "WARNING")
            note_price_refresh(failure="universe_missing")
            return False

        stocks_df["ticker"] = stocks_df["ticker"].astype(str).str.zfill(6)
        market_by_ticker = (
            stocks_df.set_index("ticker")["market"].to_dict()
            if "market" in stocks_df.columns
            else {}
        )

        ticker_symbols = []
        for ticker in stocks_df["ticker"].tolist():
            market = str(market_by_ticker.get(ticker, "KOSPI")).upper()
            suffix = ".KS" if market == "KOSPI" else ".KQ"
            ticker_symbols.append((ticker, f"{ticker}{suffix}"))

        safe_chunk_size = max(1, int(chunk_size or 100))
        safe_timeout = max(1, int(request_timeout or 8))
        safe_call_timeout = max(safe_timeout + 2, int(call_timeout_seconds or 20))
        safe_max_runtime = max(1, int(max_runtime_seconds or 300))
        total = len(ticker_symbols)
        total_chunks = (total + safe_chunk_size - 1) // safe_chunk_size
        if total == 0:
            log("yfinance 수집 대상 종목이 없습니다.", "WARNING")
            return True

        download_start = start_date.strftime("%Y-%m-%d")
        download_end = (end_date + timedelta(days=1)).strftime("%Y-%m-%d")
        process_start_ts = time.time()
        processed_tickers = 0
        collected_rows = 0
        new_data_list = []
        runtime_exceeded = False

        for chunk_index, chunk in enumerate(_chunk_items(ticker_symbols, safe_chunk_size), start=1):
            if shared_state.STOP_REQUESTED:
                log("⛔️ 사용자 요청으로 yfinance 수집을 중단합니다.", "WARNING")
                break

            elapsed_before_chunk = time.time() - process_start_ts
            if elapsed_before_chunk > safe_max_runtime:
                runtime_exceeded = True
                log(
                    f"yfinance 백업 수집 최대 실행시간 초과({safe_max_runtime}s). "
                    f"중단 시점: {processed_tickers}/{total}",
                    "ERROR",
                )
                break

            symbols = [item[1] for item in chunk]
            batch_df = pd.DataFrame()
            try:
                batch_df = _download_yfinance_with_timeout(
                    yf,
                    symbols if len(symbols) > 1 else symbols[0],
                    start=download_start,
                    end=download_end,
                    use_threads=bool(use_threads),
                    request_timeout=safe_timeout,
                    call_timeout_seconds=safe_call_timeout,
                    group_by="ticker",
                )
            except FuturesTimeoutError:
                log(
                    f"yfinance 배치 다운로드 타임아웃(chunk {chunk_index}/{total_chunks}, "
                    f"size={len(symbols)}, {safe_call_timeout}s). 개별 재시도합니다.",
                    "WARNING",
                )
            except Exception as batch_error:
                log(
                    f"yfinance 배치 다운로드 실패(chunk {chunk_index}/{total_chunks}, size={len(symbols)}): {batch_error}. 개별 재시도합니다.",
                    "WARNING",
                )

            chunk_rows = 0
            for ticker, symbol in chunk:
                normalized = _extract_yfinance_ohlcv(batch_df, symbol)
                chunk_rows += _append_yfinance_rows(new_data_list, ticker, normalized)

            if chunk_rows == 0 and len(chunk) > 1:
                for ticker, symbol in chunk:
                    try:
                        single_df = _download_yfinance_with_timeout(
                            yf,
                            symbol,
                            start=download_start,
                            end=download_end,
                            use_threads=False,
                            request_timeout=safe_timeout,
                            call_timeout_seconds=safe_call_timeout,
                        )
                        normalized = _extract_yfinance_ohlcv(single_df, symbol)
                        chunk_rows += _append_yfinance_rows(new_data_list, ticker, normalized)
                    except FuturesTimeoutError:
                        continue
                    except Exception:
                        continue

            processed_tickers += len(chunk)
            collected_rows += chunk_rows
            elapsed = max(0.001, time.time() - process_start_ts)
            speed = processed_tickers / elapsed
            remain = max(0, total - processed_tickers)
            eta_seconds = int(remain / speed) if speed > 0 else -1
            eta_text = f"{eta_seconds}s" if eta_seconds >= 0 else "계산중"
            progress_pct = (processed_tickers / total) * 100
            log(
                f"yfinance 진행: {processed_tickers}/{total} ({progress_pct:.1f}%) "
                f"- chunk {chunk_index}/{total_chunks}, 누적행 {collected_rows}, ETA {eta_text}",
                "INFO",
            )

        # [INFRA-127] 실패 종류를 남긴다. 공급자 실패만 기존 기준일 가격 판정으로 넘어가고, 중단·저장 실패는 넘어가지 않는다
        note_price_refresh(yfinance_processed=processed_tickers)
        # 중단 요청 뒤에는 모은 자료가 기준을 넘어도 저장하지 않는다(중단은 기존 파일 유지로 끝낸다)
        if shared_state.STOP_REQUESTED:
            note_price_refresh(failure="stopped")
            return False
        if runtime_exceeded:
            note_price_refresh(failure="provider_timeout")
            return False

        if new_data_list:
            collected = pd.concat(new_data_list, ignore_index=True)
            first_day, last_day = start_date.strftime("%Y-%m-%d"), end_date.strftime("%Y-%m-%d")
            collected = collected[collected["date"].between(first_day, last_day)]
            # [INFRA-132] yfinance 는 거래정지 종목에 엉뚱한 값을 주고(000300: 21,086,206, 실제 4,200) 거래량 0 인
            # 행의 가격도 틀린다. 거래가 없으면 종가는 직전 저장 종가와 같아야 하므로 그렇지 않은 행은 버린다
            # 직전 종가는 저장분에서 찾고, 저장분이 없는 날은 이번에 받은 거래 있는 행으로 채운다(여러 날 구간)
            stored = _stored_closes(file_path)
            untraded = pd.to_numeric(collected["volume"], errors="coerce").fillna(0).le(0)
            known = pd.concat([collected.loc[~untraded, ["date", "ticker", "close"]], stored]).drop_duplicates(
                ["date", "ticker"], keep="last").sort_values("date")
            prior_close = pd.concat([
                rows["ticker"].map(known[known["date"].lt(day)].groupby("ticker")["close"].last())
                for day, rows in collected.groupby("date")
            ]) if not collected.empty else pd.Series(dtype=float)
            collected = collected[~untraded | collected["close"].eq(prior_close.reindex(collected.index))]
            expected_count = stocks_df["ticker"].nunique()
            valid_closes = pd.to_numeric(collected["close"], errors="coerce").gt(0)
            last_day_count = collected.loc[
                collected["date"].eq(last_day) & valid_closes, "ticker"
            ].nunique()
            note_price_refresh(yfinance_target_valid=int(last_day_count), yfinance_expected=int(expected_count))
            if not last_day_count or last_day_count < expected_count * 0.9:
                log(f"yfinance 기준일 {last_day} 수집 부족 ({last_day_count}/{expected_count}), 기존 가격 보존", "WARNING")
                note_price_refresh(failure="provider_shortfall")
                return False
            # 지난 거래일의 저장 행은 KRX·KIS 값이거나 그보다 나을 것이 없는 값이라 yfinance 로 덮지 않는다.
            # 2026-11-25·26 의 KRX 행 1,970건이 이렇게 덮였다. 당일 행은 잠정값이므로 새 값으로 바꾼다
            stored_past = pd.MultiIndex.from_frame(collected[["date", "ticker"]]).isin(
                pd.MultiIndex.from_frame(stored[["date", "ticker"]])
            ) & collected["date"].lt(datetime.now().strftime("%Y-%m-%d")).to_numpy()
            try:
                final_df = _merge_save_csv(collected[~stored_past], file_path)
            except Exception as save_error:
                log(f"yfinance 가격 저장 실패, 기존 파일 유지: {type(save_error).__name__}", "ERROR")
                note_price_refresh(failure="save_failed", error_type=type(save_error).__name__)
                return False
            log(f"yfinance 백업 수집 완료 ({len(final_df)}행)", "SUCCESS")
            return True

        log("yfinance 수집 데이터 없음", "WARNING")
        note_price_refresh(failure="provider_empty", yfinance_target_valid=0)
        return False

    except Exception as e:
        log(f"yfinance 폴백 실패: {e}", "ERROR")
        note_price_refresh(failure="provider_error", error_type=type(e).__name__)
        return False


def _stored_closes(file_path: str) -> pd.DataFrame:
    """저장된 일별 시세에서 종가가 유효한 행의 date·ticker·close. 파일이 없거나 비었으면 빈 프레임이다."""
    try:
        stored = pd.read_csv(file_path, usecols=["date", "ticker", "close"], dtype={"date": str, "ticker": str})
    except (FileNotFoundError, pd.errors.EmptyDataError):
        return pd.DataFrame(columns=["date", "ticker", "close"])
    stored["close"] = pd.to_numeric(stored["close"], errors="coerce")
    return stored[stored["close"].gt(0)]


def fetch_prices_kis(start_date, end_date, file_path) -> bool | None:
    """[INFRA-132] KRX 일괄 조회를 쓸 수 없을 때 KIS 공식 일봉으로 구간을 채운다.

    KIS 일봉(원주가)은 KRX 일별 시세와 같은 값이라 저장된 행을 덮어쓴다. 기준일 종목 수가 기준을 넘어야 저장한다.
    받지 못했으면 False, 받았는데 저장하지 못했으면 None 이다. 저장 실패는 다른 공급자로 넘어가도 같은 저장에서 실패한다.
    """
    if shared_state.STOP_REQUESTED:
        return False  # 중단은 뒤따르는 yfinance 단계가 사유를 남긴다. 여기서 KIS 토큰 발급 기록을 남기지 않는다
    try:
        tickers = set(pd.read_csv(
            os.path.join(BASE_DIR, "data", "korean_stocks_list.csv"), dtype={"ticker": str},
        )["ticker"].str.zfill(6))
    except (OSError, ValueError, KeyError, pd.errors.ParserError):
        return False  # 종목 리스트 문제는 뒤따르는 yfinance 단계가 사유를 남긴다
    first_day, last_day = start_date.strftime("%Y-%m-%d"), end_date.strftime("%Y-%m-%d")
    frame, reason = fetch_kis_daily_prices(
        os.path.dirname(file_path), tickers, first_day, last_day, lambda: bool(shared_state.STOP_REQUESTED))
    if reason == "not_configured":
        return False
    target_valid = int(frame.loc[frame["date"].eq(last_day), "ticker"].nunique())
    note_price_refresh(kis_reason=reason, kis_target_valid=target_valid)
    if shared_state.STOP_REQUESTED or target_valid < len(tickers) * 0.9:
        log(f"KIS 일별 시세 기준일 {last_day} 수집 부족 ({target_valid}/{len(tickers)}, 사유 {reason}), 저장하지 않습니다.", "WARNING")
        return False
    try:
        final_df = _merge_save_csv(frame, file_path)
    except Exception as save_error:
        log(f"KIS 가격 저장 실패, 기존 파일 유지: {type(save_error).__name__}", "ERROR")
        note_price_refresh(failure="save_failed", error_type=type(save_error).__name__)
        return None
    log(f"KIS 일별 시세 수집 완료: {first_day}~{last_day} {len(frame)}행 (기준일 {target_valid}종목, 전체 {len(final_df)}행)", "SUCCESS")
    return True


def fetch_prices_fallback(start_date, end_date, file_path) -> bool:
    """KRX 일괄 조회를 쓸 수 없을 때의 대체 수집. KIS 공식 일봉 → yfinance 순이다."""
    saved = fetch_prices_kis(start_date, end_date, file_path)
    if saved is None:
        return False
    return saved or fetch_prices_yfinance(start_date, end_date, file_path)


def _should_abort_daily_pykrx_bulk_fetch(error: Exception) -> bool:
    """pykrx 전종목 일괄 조회 오류 중 즉시 폴백이 필요한 패턴인지 판별."""
    if isinstance(error, json.JSONDecodeError):
        return True

    message = str(error or "").strip().lower()
    if not message:
        return False

    known_error_signatures = [
        "none of [index(['시가', '고가', '저가', '종가']",
        "expecting value: line 1 column 1",
        "logout",
    ]
    return any(signature in message for signature in known_error_signatures)


def _all_zero_close_dates(df: pd.DataFrame) -> list[str]:
    """종가가 전 종목 0 인 날짜. pykrx 는 평일 휴장일에 이런 행을 돌려준다([INFRA-090])."""
    if df.empty or "date" not in df.columns or "close" not in df.columns:
        return []
    zero = pd.to_numeric(df["close"], errors="coerce").fillna(0).eq(0).groupby(df["date"]).all()
    return [str(d) for d in zero[zero].index]


def _merge_save_csv(new_df: pd.DataFrame, file_path: str, *, repair_supply: bool = False) -> pd.DataFrame:
    """새 행을 (date, ticker) 기준으로 파일에 병합해 원자적으로 저장하고, 저장한 전체 프레임을 돌려준다.

    daily_prices.csv([INFRA-091])와 all_institutional_trend_data.csv([INFRA-092])가 함께 쓴다.
    0원 날짜 제거는 close 열이 있는 가격 파일에만 적용된다.

    병합 기준은 실행 시작 때 읽은 값이 아니라 잠금 안에서 다시 읽은 파일이다. 수집하는 몇 분
    사이에 17:00 스케줄러와 「Refresh VCP」가 겹쳐 저장해도 앞 실행의 행이 유실되지 않는다.
    잠금은 병합과 저장 구간만 잡고 네트워크 수집 동안에는 잡지 않는다. 읽는 쪽은 os.replace
    로 교체된 온전한 파일만 보므로 잠그지 않는다.

    빈 파일(0바이트)은 잃을 행이 없어 비어 있는 것으로 본다. 그 밖의 읽기 오류는 그대로 올려
    저장을 포기한다. 읽지 못한 이력을 새 행만으로 덮지 않기 위해서다.

    Toss 백필은 유효한 기존 값을 보존하고 유효한 대체 행이 있는 결측만 복구한다.
    """
    with signals_log_lock(file_path):
        existing_df = pd.DataFrame()
        if os.path.exists(file_path):
            try:
                existing_df = pd.read_csv(file_path, dtype={"ticker": str})
            except pd.errors.EmptyDataError:
                pass
            zero_dates = _all_zero_close_dates(existing_df)
            if zero_dates:
                existing_df = existing_df[~existing_df["date"].isin(zero_dates)]

        if repair_supply:
            valid_new = new_df.drop_duplicates(["date", "ticker"], keep=False)
            valid_new = valid_new.loc[valid_supply_amounts(valid_new)]
            if not existing_df.empty:
                keys = pd.MultiIndex.from_frame(valid_new[["date", "ticker"]])
                existing_keys = pd.MultiIndex.from_frame(existing_df[["date", "ticker"]])
                # 같은 키가 중복된 행은 선정 단계가 결측으로 보므로 유효한 대체 행이 있으면 바꾼다
                # [INFRA-131] 잠정(_live) 행도 같은 키의 대체 행이 오면 바꾼다. 확정된 뒤의 실행이 그 값을 교체한다
                valid_existing = (valid_supply_amounts(existing_df) & ~existing_df.duplicated(["date", "ticker"], keep=False)
                                  & ~live_supply_rows(existing_df))
                existing_df = existing_df.loc[valid_existing | ~existing_keys.isin(keys)]
                existing_keys = pd.MultiIndex.from_frame(existing_df[["date", "ticker"]])
                valid_new = valid_new.loc[~pd.MultiIndex.from_frame(valid_new[["date", "ticker"]]).isin(existing_keys)]
            final_df = pd.concat([existing_df, valid_new], ignore_index=True)
        else:
            final_df = pd.concat([existing_df, new_df]) if not existing_df.empty else new_df
            final_df = final_df.drop_duplicates(subset=["date", "ticker"], keep="last")
        final_df = final_df.sort_values(["ticker", "date"])
        # 기존 utf-8-sig 저장 형식을 유지한다
        atomic_write_text(file_path, "\ufeff" + final_df.to_csv(index=False))
    return final_df


def create_daily_prices(target_date=None, force=False, lookback_days=5):
    """
    일별 가격 데이터 수집 - pykrx 날짜별 일괄 조회 (속도 최적화)
    Args:
        target_date: 기준 날짜 (기본: 오늘)
        force: 강제 업데이트 여부
        lookback_days: 강제 업데이트 시 재수집할 기간 (기본: 5일)
    """
    log("일별 가격 데이터 수집 중 (Date-based Fast Mode)...", "DEBUG")
    start_price_refresh(force=int(bool(force)))
    try:
        from pykrx import stock
        import time
        from datetime import datetime, timedelta

        # 날짜 설정
        if target_date:
            if isinstance(target_date, str):
                end_date_obj = datetime.strptime(target_date, '%Y-%m-%d')
            else:
                end_date_obj = target_date
        else:
            end_date_obj = datetime.now()

        # 마지막 개장일 확인
        end_date_str, end_date_obj = get_last_trading_date(reference_date=end_date_obj)
        note_price_refresh(trade_date=end_date_obj.strftime('%Y-%m-%d'))

        # [Safety] 미래 날짜 요청 방지
        if end_date_obj > datetime.now():
            log(f"요청 날짜({end_date_str})가 미래이므로 오늘 날짜로 조정합니다.", "WARNING")
            end_date_obj = datetime.now()
            end_date_str = end_date_obj.strftime('%Y%m%d')
        
        # 기존 데이터 로드 및 시작일 결정
        file_path = os.path.join(BASE_DIR, 'data', 'daily_prices.csv')
        existing_df = pd.DataFrame()
        start_date_obj = end_date_obj - timedelta(days=90) # 기본 90일

        if os.path.exists(file_path):
            try:
                existing_df = pd.read_csv(file_path, dtype={'ticker': str})
                zero_dates = _all_zero_close_dates(existing_df)
                if zero_dates:
                    log(f"전 종목 종가 0 인 저장 날짜 {zero_dates} 를 제외합니다. 다음 저장 때 파일에서 빠집니다.", "WARNING")
                    existing_df = existing_df[~existing_df['date'].isin(zero_dates)]
                if not existing_df.empty and 'date' in existing_df.columns:
                    dates_at_or_before_target = existing_df.loc[
                        existing_df["date"].le(end_date_obj.strftime("%Y-%m-%d")), "date"
                    ]
                    max_date_str = dates_at_or_before_target.max() if not dates_at_or_before_target.empty else ""
                    
                    if force:
                        log(f"강제 업데이트: 기존 데이터 무시하고 최근 {lookback_days}일 재수집", "DEBUG")
                        start_date_obj = end_date_obj - timedelta(days=lookback_days)
                    elif max_date_str:
                        # [INFRA-132] 저장된 마지막 거래일부터 다시 받는다. KRX 일별 시세는 그날 저녁까지 계속 바뀌므로
                        # 당일에 받은 행은 잠정값이고, 뒷날 다시 받아야 확정값이 된다. 종전에는 그 다음 날부터 받아
                        # 지난 날의 행이 받은 시각의 값으로 남았고(09-22~11-24 저장 종가의 67% 가 확정 종가와 달랐다),
                        # 당일 행이 이미 있으면 17:00 실행이 아무것도 받지 않았다(2026-12-02 는 16:03 값으로 분석했다)
                        start_date_obj = datetime.strptime(max_date_str, '%Y-%m-%d')
                        log(f"기존 데이터 확인: {max_date_str}까지 존재. 그날부터 다시 수집.", "INFO")
                else:
                    log("기존 데이터 비어있음.", "INFO")
            except Exception as e:
                log(f"기존 데이터 로드 오류: {e}", "WARNING")
             
        req_start_date_str = start_date_obj.strftime('%Y%m%d')
        log(f"수집 구간: {req_start_date_str} ~ {end_date_str}", "DEBUG")

        # 날짜 리스트 생성
        date_range = pd.date_range(start=start_date_obj, end=end_date_obj)
        total_days = len(date_range)
        
        new_data_list = []
        processed_days = 0
        pykrx_bulk_fetch_unavailable = False
        zero_close_days = 0  # 전 종목 종가 0 으로 건너뛴 평일(휴장일)
        missed_days = 0  # 빈 결과나 예외로 자료를 못 받은 평일. 이미 저장된 날짜를 다시 받지 못한 것은 세지 않는다
        stored_dates = set(existing_df['date']) if 'date' in existing_df.columns else set()
        target_day_closed = False
        target_day_fetched = False  # 이번 실행에서 pykrx 가 기준일 시세를 줬는지

        for dt in date_range:
            if shared_state.STOP_REQUESTED:
                log("⛔️ 사용자 요청으로 중단", "WARNING")
                break
                
            cur_date_str = dt.strftime('%Y%m%d')
            cur_date_fmt = dt.strftime('%Y-%m-%d')
            
            # 주말 체크 (토/일) - pykrx가 알아서 빈값 줄 수 있으나 미리 건너뛰면 빠름
            if dt.weekday() >= 5: 
                processed_days += 1
                continue

            try:
                # 해당 날짜의 전 종목 시세 조회 (1회 요청)
                df = stock.get_market_ohlcv(cur_date_str, market="ALL")
                
                if df is None or df.empty:
                    # 휴장일 가능성
                    missed_days += cur_date_fmt not in stored_dates
                    processed_days += 1
                    continue
                    
                # DataFrame 정리
                # index는 ticker, columns: 시가, 고가, 저가, 종가, 거래량, 거래대금, 등락률
                df = df.reset_index() # ticker가 컬럼으로 나옴 ('티커')
                
                # 컬럼 매핑
                # pykrx 버전에 따라 컬럼명이 '티커'일수도, index일수도 있음. 
                # get_market_ohlcv("YYYYMMDD") returns index=티커.
                if '티커' in df.columns:
                    df = df.rename(columns={'티커': 'ticker'})
                else: 
                    # reset_index() 했을 때 기존 index 이름이 '티커'였다면 그게 컬럼명이 됨
                    # 만약 이름이 없었다면 'index'
                    if 'index' in df.columns:
                        df = df.rename(columns={'index': 'ticker'})
                
                # 필수 컬럼 존재 확인 (한글/영문 대응)
                rename_map = {
                    '시가': 'open', '고가': 'high', '저가': 'low', 
                    '종가': 'close', '거래량': 'volume', '거래대금': 'trading_value',
                    'Open': 'open', 'High': 'high', 'Low': 'low', 
                    'Close': 'close', 'Volume': 'volume', 'Amount': 'trading_value'
                }
                
                # 실제 존재하는 컬럼만 rename
                available_map = {k: v for k, v in rename_map.items() if k in df.columns}
                df = df.rename(columns=available_map)
                
                df['ticker'] = df['ticker'].astype(str).str.zfill(6)
                df['date'] = cur_date_fmt
                if cur_date_str == end_date_str and 'close' in df.columns:
                    closes = pd.to_numeric(df['close'], errors='coerce')
                    note_price_refresh(pykrx_target_valid=int(df.loc[closes.gt(0), 'ticker'].nunique()))

                if _all_zero_close_dates(df):
                    target_day_closed = cur_date_str == end_date_str
                    log(f"[Daily Prices] {cur_date_fmt} 전 종목 종가 0, 저장 생략 (휴장일 추정)", "INFO")
                    zero_close_days += 1
                    processed_days += 1
                    continue

                # 필요한 컬럼만 추출
                cols = ['date', 'ticker', 'open', 'high', 'low', 'close', 'volume', 'trading_value']
                # 거래대금 없을 경우 처리
                if 'trading_value' not in df.columns:
                    df['trading_value'] = df['volume'] * df['close']
                    
                df_final = df[cols].copy()
                
                # 리스트에 추가 (메모리 고려: 바로바로 모음)
                # DataFrame to dict list is slow? append DF to list then concat.
                new_data_list.append(df_final)
                target_day_fetched = target_day_fetched or cur_date_str == end_date_str
                
                processed_days += 1
                progress = (processed_days / total_days) * 100
                log(f"[Daily Prices] {cur_date_fmt} 수집 완료 ({len(df_final)}종목) - {progress:.1f}%", "DEBUG")
                
                # Rate Limit 방지
                time.sleep(random.uniform(0.05, 0.1))
                
            except Exception as e:
                if _should_abort_daily_pykrx_bulk_fetch(e):
                    pykrx_bulk_fetch_unavailable = True
                    log(
                        f"pykrx 전종목 시세 수집 불가 감지 ({cur_date_str}): {e}. 대체 공급자로 전환합니다.",
                        "WARNING",
                    )
                    break
                log(f"날짜별 수집 실패 ({cur_date_str}): {e}", "WARNING")
                missed_days += cur_date_fmt not in stored_dates
                processed_days += 1

        target_day = end_date_obj.strftime("%Y-%m-%d")
        # [INFRA-132] 대체 수집(KIS 는 종목별 조회라 약 2,000건)을 돌릴 경우. 저장된 당일 행은 받은 시각의 잠정값이라
        # 다시 받아야 하고, 지난 기준일의 저장 행은 KRX 가 다시 열릴 때까지 그대로 쓴다
        needs_target = force or target_day not in stored_dates or end_date_obj.date() >= datetime.now().date()

        def fallback(first_date, reason):
            note_price_refresh(pykrx_fallback=reason)
            if not needs_target:
                log(f"KRX 시세를 받지 못했습니다({reason}). 저장된 {target_day} 시세를 유지합니다.", "WARNING")
                return True
            log(f"KRX 시세를 받지 못했습니다({reason}). 대체 공급자로 받습니다.", "WARNING")
            return fetch_prices_fallback(first_date, end_date_obj, file_path)

        if pykrx_bulk_fetch_unavailable:
            return fallback(start_date_obj, "pykrx_unavailable")
                
        # 병합 및 저장
        if new_data_list:
            log("데이터 병합 중...", "DEBUG")
            new_chunk_df = pd.concat(new_data_list, ignore_index=True)
            if force and not existing_df.empty and {'date', 'ticker', 'close'}.issubset(existing_df.columns):
                # [INFRA-127] 강제 갱신이 다시 받은 저장 날짜에서 종가가 무효(0·결측)인 응답 행은 유효한 저장 행을 덮지 않는다
                stored_valid = pd.MultiIndex.from_frame(existing_df.loc[
                    pd.to_numeric(existing_df['close'], errors='coerce').gt(0), ['date', 'ticker']].astype(str))
                protected = pd.MultiIndex.from_frame(new_chunk_df[['date', 'ticker']].astype(str)).isin(stored_valid)
                invalid_new = ~pd.to_numeric(new_chunk_df['close'], errors='coerce').gt(0).to_numpy()
                kept_existing = int((protected & invalid_new).sum())
                if kept_existing:
                    log(f"강제 갱신 응답의 무효 종가 {kept_existing}행은 기존 유효 가격을 유지합니다.", "WARNING")
                    note_price_refresh(kept_existing_valid_rows=kept_existing)
                    new_chunk_df = new_chunk_df.loc[~(protected & invalid_new)]
            try:
                final_df = _merge_save_csv(new_chunk_df, file_path)
            except Exception as e:
                # 저장 실패는 수집 실패가 아니다. 아래 except 로 흘리면 yfinance 로 최대 300초
                # 다시 수집한 뒤 같은 저장에서 또 실패한다([INFRA-091] 리뷰)
                log(f"일별 가격 저장 실패, 기존 파일 유지: {e}", "ERROR")
                note_price_refresh(failure="save_failed", error_type=type(e).__name__)
                return False
            log(f"일별 가격 저장 완료: 총 {len(final_df)}행 (신규 {len(new_chunk_df)}행)", "DEBUG")
            if shared_state.STOP_REQUESTED:
                log("일별 가격 수집 중단: 기준일 완료를 확인할 수 없습니다.", "WARNING")
                note_price_refresh(failure="stopped")
                return False
            # [INFRA-127] 강제 갱신은 파일에 옛 기준일 행이 있어도 이번에 받지 못했으면 갱신 실패로 본다
            if not target_day_closed and not target_day_fetched:
                return fallback(end_date_obj, "pykrx_target_missing")
        else:
             # 구간의 평일이 전부 휴장일이면 폴백하지 않는다. yfinance 는 직전 거래일 봉을
             # 일부 종목만 돌려줘 그 날짜를 덮어쓴다([INFRA-088] 3차)
             if zero_close_days and not missed_days and not shared_state.STOP_REQUESTED:
                 log(f"수집 구간의 평일 {zero_close_days}일이 모두 휴장일입니다. 저장할 자료가 없습니다.", "SUCCESS")
                 return True

             return fallback(start_date_obj, "pykrx_no_rows")
                 
        return True

    except Exception as e:
        if 'start_date_obj' not in locals():
            # [INFRA-127] 기준일·수집 구간을 정하기 전의 오류(날짜 형식 등)는 폴백할 구간이 없다. 종전에는
            # UnboundLocalError 로 빠져 실패 판정과 진단이 남지 않았다
            log(f"일별 가격 수집 준비 실패: {type(e).__name__}", "ERROR")
            note_price_refresh(failure="setup_error", error_type=type(e).__name__)
            return False
        log(f"pykrx 수집 중 오류: {e} -> 대체 공급자 시도", "WARNING")
        # pykrx 호출 밖의 처리 오류도 여기로 온다. 사유 이름은 「pykrx 단계의 예외」라는 뜻이다
        note_price_refresh(pykrx_fallback="pykrx_exception", pykrx_error_type=type(e).__name__)
        return fetch_prices_fallback(start_date_obj, end_date_obj, file_path)


def create_institutional_trend(target_date=None, force=False, lookback_days=7):
    """
    수급 데이터 수집 - pykrx 기관/외국인 순매매 (Optimized)
    Args:
        target_date: 기준 날짜
        force: 강제 업데이트 여부
        lookback_days: 강제 업데이트 시 재수집할 기간 (기본: 7일). force 와 무관하게 Toss 근사·부분 날짜를
            다시 받는 창으로도 쓴다([INFRA-094])
    """
    set_supply_failure(None)
    diagnostic_id = diagnostic_run_id()
    target_day = ""
    log("수급 데이터 수집 중 (pykrx 실제 데이터)...", "DEBUG")
    try:
        from pykrx import stock
        
        # 종목 목록 로드
        stocks_file = os.path.join(BASE_DIR, 'data', 'korean_stocks_list.csv')
        tickers_set = set() # 빠른 조회를 위해 set 사용
        if os.path.exists(stocks_file):
            stocks_df = pd.read_csv(stocks_file, dtype={'ticker': str})
            # [INFRA-123] 선정 단계와 같은 정규화·형식 검사를 거친 종목만 쓴다(기준 수가 어긋나지 않게)
            tickers_set = selection_universe(stocks_df.get('ticker', ())) | {TickerSymbols.KODEX_200}
        else:
            tickers_set = {TickerSymbols.KODEX_200, '005930', '000660', '000270', '051910', '006400'}
        
        if target_date:
            if isinstance(target_date, str):
                target_date_obj = datetime.strptime(target_date, '%Y-%m-%d')
            else:
                target_date_obj = target_date
        else:
            target_date_obj = datetime.now()

        # 마지막 개장일 확인 (주말/휴일 자동 처리)
        end_date, end_date_obj = get_last_trading_date(reference_date=target_date_obj)
        target_day = end_date_obj.strftime("%Y-%m-%d")
        watch_tickers = selection_universe(tickers_set)
        diagnostic_events = []
        
        # 기존 데이터 로드
        file_path = os.path.join(BASE_DIR, 'data', 'all_institutional_trend_data.csv')
        existing_df = pd.DataFrame()
        start_date_obj = end_date_obj - timedelta(days=30) # 기본 30일 전
        
        if os.path.exists(file_path):
            try:
                existing_df = pd.read_csv(file_path, dtype={'ticker': str, 'date': str})
                if not existing_df.empty and 'date' in existing_df.columns:
                    # 가장 최근 데이터 날짜 확인
                    comparable_dates = existing_df.loc[
                        existing_df["date"].le(end_date_obj.strftime("%Y-%m-%d")), "date"
                    ]
                    max_date_str = comparable_dates.max() if not comparable_dates.empty else ""
                    
                    # (중요) 단순 날짜 체크만 하지 않고, 종목 수가 부족한지 확인
                    last_date_tickers = len(existing_df[existing_df['date'] == max_date_str])
                    
                    # 신규 추가된 종목이 있는지 확인 (Backfill 필요 여부)
                    existing_tickers = set(existing_df['ticker'].unique())
                    missing_tickers = tickers_set - existing_tickers
                    
                    if start_date_obj.date() > end_date_obj.date() and not missing_tickers:
                        if not force and last_date_tickers >= len(tickers_set) * 0.9: # 90% 이상 차있으면 최신으로 간주
                            log("수급 데이터: 이미 최신 상태이며 데이터가 충분합니다.", "SUCCESS")
                            return True
                        elif force:
                             log(f"수급 데이터: 강제 업데이트 진행 (최근 {lookback_days}일 재수집)", "WARNING")
                             start_date_obj = end_date_obj - timedelta(days=lookback_days)

                    if missing_tickers and not force: # Force일때는 위에서 처리됨
                        log(f"수급 데이터: 신규 종목 {len(missing_tickers)}개가 감지되었습니다. (최적화: 최근 {lookback_days}일만 재수집)", "WARNING")
                        # 신규 종목이 있어도 과도한 재수집 방지 (30일 -> lookback_days)
                        start_date_obj = end_date_obj - timedelta(days=lookback_days)
                    elif last_date_tickers < len(tickers_set) * 0.8:
                        log(f"수급 데이터: 최신 날짜 데이터가 부족합니다({last_date_tickers}/{len(tickers_set)}). 재수집합니다.", "WARNING")
                        start_date_obj = end_date_obj - timedelta(days=lookback_days)     
                    elif not force:
                        # 정상적인 경우 max_date 다음날부터 (Force가 아닐 때만)
                        try:
                            max_date_dt = datetime.strptime(max_date_str, '%Y-%m-%d')
                            start_date_obj = max_date_dt + timedelta(days=1)
                        except: pass
            except Exception as e:
                log(f"기존 수급 데이터 로드 실패 (저장 때 다시 읽지 못하면 기존 파일을 두고 중단): {e}", "WARNING")

        # [INFRA-094] 창 안의 Toss 근사 날짜와 종목이 모자란 날짜는 pykrx 로 다시 받는다
        # 긴 연휴에도 선정에 필요한 다섯 거래일은 복구 범위에 넣는다.
        # pykrx 가 주지 않는 종목(ETF 등)의 Toss 행도 창을 벗어날 때까지 그 날짜를 매 실행 다시 묻게 한다(날짜당 호출 2회)
        refetch_dates = set()
        if not existing_df.empty and 'date' in existing_df.columns:
            window_start = (end_date_obj - timedelta(days=lookback_days)).strftime('%Y-%m-%d')
            required_sessions = selection_supply_window(target_day)
            window_start = min(window_start, min(required_sessions, default=window_start))
            in_window = existing_df[existing_df['date'].between(window_start, target_day)]
            counts = in_window.groupby('date').size()
            refetch_dates = set(counts[counts < len(tickers_set) * 0.8].index)
            refetch_dates.update(required_sessions.difference(counts.index))
            # 아직 없는 오늘 행 때문에 정상 과거 데이터를 매일 다시 받지 않는다.
            observed_sessions = required_sessions.intersection(counts.index)
            if observed_sessions:
                complete = complete_supply_rows(in_window, watch_tickers, observed_sessions)
                required_rows = len(watch_tickers) * len(observed_sessions) * SCREENING.SELECTION_INPUT_MIN_COVERAGE
                if len(complete) < required_rows:
                    refetch_dates.update(
                        day for day in observed_sessions
                        if len(complete_supply_rows(in_window, watch_tickers, frozenset({day}))) < len(watch_tickers)
                    )
            if 'source' in in_window.columns:
                # [INFRA-126] 근사 출처(Toss 수량×종가, KIS 백만 원 반올림)가 든 날짜는 pykrx 정확값으로 다시 받는다.
                # pykrx 가 그 종목을 주지 않으면 repair 병합이 아닌 일반 병합이라도 근사 행은 그대로 남는다
                refetch_dates |= set(in_window.loc[in_window['source'].isin(['toss', 'kis_rounded']), 'date'])
                # [INFRA-131] 잠정(_live) 행이 든 날짜도 다시 받아 확정값으로 바꾼다
                refetch_dates |= set(in_window.loc[live_supply_rows(in_window), 'date'])
        if refetch_dates:
            log(f"수급 데이터: 근사·부분 날짜 {len(refetch_dates)}개를 다시 수집합니다: {sorted(refetch_dates)}", "WARNING")
            start_date_obj = min(start_date_obj, datetime.strptime(min(refetch_dates)[:10], '%Y-%m-%d'))

        start_date = start_date_obj.strftime('%Y%m%d')
        
        log(f"수급 데이터 수집 구간(개선됨): {start_date} ~ {end_date} (Date-based Bulk Fetch)", "DEBUG")
        
        # 날짜 루프 시작
        date_range = pd.date_range(start=start_date_obj, end=end_date_obj)
        holidays = set(MarketSchedule.known_holidays())
        
        new_data_list = []
        
        for dt in date_range:
            if shared_state.STOP_REQUESTED:
                log("⛔️ 사용자 요청으로 수급 데이터 수집 중단", "WARNING")
                break
                
            cur_date_str = dt.strftime('%Y%m%d')
            cur_date_fmt = dt.strftime('%Y-%m-%d')
            
            if dt.weekday() >= 5 or dt.date() in holidays:
                continue
            
            # [Optimization] 이미 수집된 데이터는 건너뛰기 (과거 데이터인 경우만)
            if not existing_df.empty and 'date' in existing_df.columns:
                if cur_date_fmt in existing_df['date'].values and cur_date_fmt not in refetch_dates:
                    # 오늘이 아니면 Skip
                    if dt.date() < datetime.now().date():
                         log(f"  -> {cur_date_fmt} 수급 데이터 존재 (Skip)", "DEBUG")
                         continue
            
            metrics = {"foreign_rows": 0, "institution_rows": 0, "universe_overlap": 0, "valid_rows": 0}
            try:
                # 1. 외국인 순매수 (전 종목)
                df_foreign = stock.get_market_net_purchases_of_equities_by_ticker(cur_date_str, cur_date_str, "ALL", "외국인")
                metrics["foreign_rows"] = len(df_foreign)
                time.sleep(0.2) # Rate limit

                # 2. 기관 순매수 (전 종목)
                df_inst = stock.get_market_net_purchases_of_equities_by_ticker(cur_date_str, cur_date_str, "ALL", "기관합계")
                time.sleep(0.2)
                
                metrics["institution_rows"] = len(df_inst)
                # 데이터 병합
                # 인덱스: 티커
                combined_rows = []
                
                # [INFRA-131] KRX 순매수 목록은 그 투자자가 거래한 종목만 싣는다. 한쪽 목록에만 있는 종목은 다른 쪽
                # 투자자가 거래하지 않은 것이므로 그쪽 순매수는 0 이다. 2026-12-02 대조에서 외국인 목록에만 있던
                # 136종목의 KRX 종목별 기관 값이 모두 0 이었고, KIS 로 본 13종목도 같았다.
                # 두 목록 모두에 없는 종목(우선주 등 목록 자체에 실리지 않는 종목)은 0 으로 보지 않고 결측으로 둔다.
                # 두 프레임 중 하나라도 비면 그 날짜는 저장하지 않는다([INFRA-095]). 값이 빈 칸이면 그 종목만 결측이다.
                # 순매수거래대금 열이 없으면 KeyError 로 아래 except 가 그 날짜를 저장 없이 건너뛴다
                # 당일이고 기관 행이 외국인 행보다 뚜렷이 적으면 정규장 기준의 잠정치다. 값은 쓰고 표시를 남긴다
                row_source = 'pykrx' + (LIVE_SUFFIX if (
                    cur_date_fmt == datetime.now(KST).strftime('%Y-%m-%d')
                    and len(df_inst) < len(df_foreign) * SCREENING.SUPPLY_PROVISIONAL_INSTITUTION_RATIO
                ) else '')
                if row_source != 'pykrx':
                    metrics["provisional"] = 1
                metrics["universe_overlap"] = len(set(df_foreign.index) & set(df_inst.index) & watch_tickers)
                listed = set() if df_foreign.empty or df_inst.empty else (set(df_foreign.index) | set(df_inst.index)) & tickers_set
                # 중복 티커와 비유한 수치는 결측이며 다른 종목의 유효 행은 유지한다.
                listed -= set(df_foreign.index[df_foreign.index.duplicated()])
                listed -= set(df_inst.index[df_inst.index.duplicated()])
                if df_foreign.empty != df_inst.empty:
                    log(f"[Supply Trend] {cur_date_fmt} 한쪽 투자자 프레임만 비어 저장 생략", "WARNING")

                for ticker in listed:
                    f_val = df_foreign.loc[ticker, '순매수거래대금'] if ticker in df_foreign.index else 0
                    i_val = df_inst.loc[ticker, '순매수거래대금'] if ticker in df_inst.index else 0
                    try:
                        if not (math.isfinite(float(f_val)) and math.isfinite(float(i_val))):
                            continue
                        foreign_amount, institution_amount = int(f_val), int(i_val)
                    except (TypeError, ValueError, OverflowError):
                        continue
                    combined_rows.append({
                        'date': cur_date_fmt,
                        'ticker': ticker,
                        'foreign_buy': foreign_amount,
                        'inst_buy': institution_amount,
                        'source': row_source,
                    })
                
                metrics["valid_rows"] = sum(row["ticker"] in watch_tickers for row in combined_rows)
                if combined_rows:
                    new_data_list.extend(combined_rows)
                    log(f"[Supply Trend] {cur_date_fmt} 수집 완료 ({len(combined_rows)}종목)", "DEBUG")
                else:
                    log(f"[Supply Trend] {cur_date_fmt} 데이터 없음 (휴장일?)", "DEBUG")
                
            except Exception as e:
                metrics["error_type"] = type(e).__name__
                log(f"수급 데이터 날짜별 수집 실패 ({cur_date_str}): {type(e).__name__}", "WARNING")
            finally:
                diagnostic_events.append(("pykrx_supply", cur_date_fmt, metrics))
                log(f"[Supply Trend][pykrx] {cur_date_fmt} {metrics}", "DEBUG")

        record_update_events(os.path.dirname(file_path), diagnostic_id, target_day, diagnostic_events)
        target_metrics = next((m for kind, day, m in reversed(diagnostic_events) if day == target_day), {})
        if new_data_list:
            log("수급 데이터 병합 및 저장 중...", "DEBUG")
            existing_df = _merge_save_csv(pd.DataFrame(new_data_list), file_path)
            log(f"수급 자료 저장: 신규 {len(new_data_list)}행", "DEBUG")
        if shared_state.STOP_REQUESTED:
            set_supply_failure("supply_stopped")
            log("⛔️ 사용자 요청으로 중단되어 수급 Toss 백필을 건너뜁니다", "WARNING")
            return False
        data_dir = os.path.dirname(file_path)
        priced = valid_price_tickers(load_csv_file(data_dir, "daily_prices.csv", deep_copy=False), watch_tickers, target_day)
        counts = supply_coverage(existing_df, watch_tickers, target_day, priced)
        record_update_events(data_dir, diagnostic_id, target_day, [("supply_coverage", "pykrx_merged", counts)])
        if counts["priced"] < counts["required"]:
            # [INFRA-123] 기준일 종가가 모자라면 어떤 보강으로도 5거래일 기준을 채울 수 없다.
            # 결과가 정해진 실행에 공급자 요청 한도를 쓰면 종가 복구 뒤 재실행이 요청 제한에 걸릴 수 있다
            set_supply_failure("supply_prices_missing", counts)
            log(f"수급 보강 생략: {target_day} 유효 종가 {counts['priced']}/{counts['expected']}, 기준 {counts['required']}", "WARNING")
            return False
        # [INFRA-131] 이번 실행이 당일 일괄 조회를 했는데 비었거나 실패했다(미게시, 장애, 접속 제한).
        # 기다리지 않고 공식 보조 공급자(KIS)로 채우고, 그래도 모자라면 이 사유로 실패를 남겨 다시 시도하게 한다
        bulk_missing = (target_day == datetime.now(KST).strftime("%Y-%m-%d") and bool(target_metrics)
                        and not target_metrics.get("foreign_rows"))
        if bulk_missing:
            record_update_events(data_dir, diagnostic_id, target_day, [("supply_pending", "pykrx", {
                **counts, "foreign_rows": 0, "institution_rows": target_metrics.get("institution_rows", 0),
            })])
            log(f"KRX 당일 수급 일괄 조회가 비었거나 실패했습니다({target_day}). 보조 공급자로 채웁니다", "WARNING")
        elif target_metrics.get("provisional"):
            log(f"수급 잠정치로 진행: {target_day} 정규장 기준(기관 {target_metrics.get('institution_rows')}행 / "
                f"외국인 {target_metrics.get('foreign_rows')}행). 확정값은 다음 실행이 다시 받습니다", "WARNING")
        kis_rows = collect_kis_supply(
            os.path.dirname(file_path), diagnostic_id, target_day, watch_tickers, existing_df,
            lambda: shared_state.STOP_REQUESTED,
        )
        # 중단되어도 그때까지 받은 검증 행은 저장한다(Toss 백필과 같다). 시도 이력만 남고 행이 버려지면
        # 다음 실행이 그 종목을 뒤로 미뤄 같은 결측을 늦게 복구한다
        if kis_rows:
            existing_df = _merge_save_csv(pd.DataFrame(kis_rows), file_path, repair_supply=True)
            counts = supply_coverage(existing_df, watch_tickers, target_day, priced)
        if shared_state.STOP_REQUESTED:
            set_supply_failure("supply_stopped")
            log("수급 수집 사용자 중단", "WARNING")
            return False
        if supply_coverage_ready(counts):
            return True
        if _backfill_institutional_trend_from_toss(
            tickers_set=watch_tickers, file_path=file_path, expected_latest_dt=end_date_obj, run_id=diagnostic_id,
        ):
            return True
        # [INFRA-127] Toss 중단 사유 옆에 KIS 상태(비활성·설정 부족·요청 한도 등)를 함께 남긴다
        # [INFRA-131] KRX 당일 조회가 비어 보조 공급자로도 못 채웠으면 그 사유를 남겨 정기 실행이 다시 시도하게 한다
        set_supply_failure("supply_source_pending" if bulk_missing else supply_failure_reason(),
                           {**(supply_failure_coverage() or counts), **last_kis_outcome()})
        return False

    except Exception as e:
        log(f"수급 데이터 수집 중 치명적 오류: {type(e).__name__}", "ERROR")
        set_supply_failure("supply_collection_error")
        record_update_events(os.path.join(BASE_DIR, "data"), diagnostic_id, target_day, [
            ("supply_error", "institutional_trend", {"error_type": type(e).__name__}),
        ])
        return False


# signals_log.csv 의 열 목록. 시그널이 없을 때와 예외로 끝났을 때 만드는 빈 파일이 같은
# 열을 갖도록 한 곳에 둔다([VCP-028]).
_SIGNALS_LOG_COLUMNS = [
    'ticker', 'name', 'signal_date', 'market', 'status', 'score', 'grade', 'contraction_ratio',
    'entry_price', 'foreign_5d', 'inst_5d', 'foreign_1d', 'inst_1d', 'vcp_score', 'is_vcp',
    'current_price', 'ai_action', 'ai_confidence', 'ai_reason', 'return_pct', 'exit_price',
    'exit_date', 'hold_days',
]


def _read_signals_log(file_path: str) -> pd.DataFrame:
    """누적 로그를 읽는다. 0바이트·BOM 만 든 파일은 기존 로그가 없는 것으로 본다([VCP-030])."""
    try:
        return pd.read_csv(file_path, dtype={'ticker': str, 'signal_date': str})
    except pd.errors.EmptyDataError:
        log(f"{file_path} 가 비어 있어 기존 로그 없이 이어갑니다.", "WARNING")
        return pd.DataFrame(columns=_SIGNALS_LOG_COLUMNS)


def create_signals_log(
    target_date=None, run_ai=True, max_stocks=None, signal_limit=None, *,
    eligible_tickers: frozenset[str] | None = None,
    input_quality: dict | None = None,
):
    """VCP 시그널 로그 생성 - Using SmartMoneyScreener (engine.screener)"""
    log("VCP 시그널 분석 중 (SmartMoneyScreener)...")
    publication_started = False
    try:
        from engine.screener import SmartMoneyScreener

        def _grade_from_score(score: float) -> str:
            vcp_min_score = float(SCREENING.VCP_MIN_SCORE)
            if score >= 85:
                return "S"
            if score >= 75:
                return "A"
            if score >= vcp_min_score:
                return "B"
            if score >= (vcp_min_score - 10):
                return "C"
            return "D"

        def _optional_int(value):
            # [VCP-050] 결측은 None(빈 칸)이다. 값은 정수로 둬야 결측이 없는 날 기존 행이 `123.0` 표기로 바뀌지 않는다
            number = safe_optional_float(value)
            return None if number is None else int(number)

        resolved_max_stocks = int(SCREENING.VCP_SCREENING_DEFAULT_MAX_STOCKS)
        if max_stocks is not None:
            try:
                parsed_max_stocks = int(max_stocks)
                if parsed_max_stocks > 0:
                    resolved_max_stocks = parsed_max_stocks
            except (TypeError, ValueError):
                resolved_max_stocks = int(SCREENING.VCP_SCREENING_DEFAULT_MAX_STOCKS)

        resolved_signal_limit = int(SCREENING.VCP_SIGNALS_TO_SHOW)
        if signal_limit is not None:
            try:
                parsed_signal_limit = int(signal_limit)
                if parsed_signal_limit > 0:
                    resolved_signal_limit = parsed_signal_limit
            except (TypeError, ValueError):
                resolved_signal_limit = int(SCREENING.VCP_SIGNALS_TO_SHOW)

        # 스크리너 실행 (KOSPI+KOSDAQ 전체 분석)
        screener = SmartMoneyScreener(target_date=target_date)
        options = {"eligible_tickers": eligible_tickers} if eligible_tickers is not None else {}
        df_result = screener.run_screening(max_stocks=resolved_max_stocks, **options)
        screening_stats = getattr(screener, "screening_stats", None)
        
        signals = []
        if not df_result.empty:
            for row in df_result.itertuples(index=False):
                row_vcp_score = float(getattr(row, "vcp_score", 0) or 0)
                row_is_vcp = safe_bool(getattr(row, "is_vcp", False))
                if not row_is_vcp:
                    # run_screening 이 이미 걸러내므로 정상 경로에서는 도달하지 않는다.
                    continue

                signals.append({
                    'ticker': str(getattr(row, 'ticker', '')),
                    'name': str(getattr(row, 'name', '')),
                    'signal_date': target_date if target_date else datetime.now().strftime('%Y-%m-%d'),
                    'market': str(getattr(row, 'market', '')),
                    'status': 'OPEN',
                    'score': round(float(getattr(row, 'score', 0) or 0), 1),
                    'grade': _grade_from_score(float(getattr(row, 'score', 0) or 0)),
                    'contraction_ratio': float(getattr(row, 'contraction_ratio', 0) or 0),
                    'entry_price': int(float(getattr(row, 'entry_price', 0) or 0)),
                    'foreign_5d': _optional_int(getattr(row, 'foreign_net_5d', None)),
                    'inst_5d': _optional_int(getattr(row, 'inst_net_5d', None)),
                    'foreign_1d': safe_optional_float(getattr(row, 'foreign_net_1d', None)),
                    'inst_1d': safe_optional_float(getattr(row, 'inst_net_1d', None)),
                    'vcp_score': int(row_vcp_score),
                    'is_vcp': row_is_vcp,
                    'current_price': int(float(getattr(row, 'entry_price', 0) or 0)) # Approximation or need fetch
                })

        log(f"총 {len(signals)}개 시그널 감지")
        
        # 점수 높은 순 정렬 (상위 N개 제한)
        signals = sorted(signals, key=lambda x: x['score'], reverse=True)[:resolved_signal_limit]
        ai_results = {}
        kr_ai_data = None
        
        # AI 분석 실행 (옵션)
        if run_ai and signals:
            loop = None
            try:
                log(f"[AI Analysis] 감지된 {len(signals)}개 시그널에 대해 AI 정밀 분석 수행...", "INFO")
                from engine.vcp_ai_analyzer import get_vcp_analyzer
                analyzer = get_vcp_analyzer()
                
                # 비동기 실행을 위한 루프 가져오기
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                
                # 배치 분석 실행
                ai_results = loop.run_until_complete(analyzer.analyze_batch(signals)) or {}
                
                # 결과 저장
                if ai_results:
                    date_str = signals[0]['signal_date'].replace('-', '')
                    
                    # 2. kr_ai_analysis.json에도 저장 (프론트엔드 호환 형식)
                    # VCP 시그널 정보 + AI 분석 결과 + 뉴스 통합
                    kr_ai_signals = []
                    
                    # 뉴스 수집기 초기화
                    news_collector = None
                    if signals[0]['signal_date'] == datetime.now(KST).strftime('%Y-%m-%d'):
                        try:
                            from engine.collectors import EnhancedNewsCollector
                            from engine.config import app_config
                            news_collector = EnhancedNewsCollector(app_config)
                            log("[AI Analysis] 뉴스 수집기 초기화 완료", "INFO")
                        except Exception as news_init_err:
                            log(f"[AI Analysis] 뉴스 수집기 초기화 실패: {news_init_err}", "WARNING")
                    
                    for signal in signals:
                        ticker = signal.get('ticker', '')
                        name = signal.get('name', '')
                        ai_data = ai_results.get(ticker, {})
                        
                        # 뉴스 수집 (최대 5개)
                        news_items = []
                        if news_collector:
                            try:
                                news_list = asyncio.get_event_loop().run_until_complete(
                                    news_collector.get_stock_news(ticker, limit=5, name=name)
                                )
                                for news in news_list:
                                    news_items.append({
                                        'title': getattr(news, 'title', str(news)),
                                        'url': getattr(news, 'url', ''),
                                        'source': getattr(news, 'source', 'Naver'),
                                        'date': getattr(news, 'date', '')
                                    })
                            except Exception as news_err:
                                log(f"[AI Analysis] {name} 뉴스 수집 실패: {news_err}", "WARNING")
                        
                        # 현재가 및 수익률 명시적 계산
                        curr_p = int(signal.get('current_price', signal.get('entry_price', 0)))
                        entry_p = int(signal.get('entry_price', curr_p))
                        ret_p = round(((curr_p - entry_p) / entry_p * 100), 2) if entry_p > 0 else 0

                        kr_signal = {
                            'ticker': ticker,
                            'name': name,
                            'market': signal.get('market', 'KOSPI'),
                            'score': signal.get('score', 0),
                            'contraction_ratio': signal.get('contraction_ratio', 0),
                            'foreign_5d': signal.get('foreign_5d', 0),
                            'inst_5d': signal.get('inst_5d', 0),
                            'foreign_1d': signal.get('foreign_1d'),
                            'inst_1d': signal.get('inst_1d'),
                            'entry_price': entry_p,
                            'current_price': curr_p,
                            'return_pct': ret_p,
                            'vcp_score': signal.get('vcp_score', 0),
                            # AI 분석 결과 통합
                            # 뉴스 데이터 추가
                            'news': news_items,
                        }
                        kr_signal.update({
                            field: ai_data.get(field)
                            for field in VCP_AI_RECOMMENDATION_FIELDS
                        })
                        kr_ai_signals.append(kr_signal)
                    
                    # 시장 지수 데이터 수집
                    market_indices = {}
                    try:
                        from pykrx import stock
                        kospi = stock.get_index_ohlcv(date_str, date_str, "1001")  # KOSPI
                        kosdaq = stock.get_index_ohlcv(date_str, date_str, "2001")  # KOSDAQ
                        
                        if not kospi.empty:
                            market_indices['kospi'] = {
                                'value': float(kospi['종가'].iloc[-1]) if len(kospi) > 0 else 0,
                                'change_pct': float(kospi['등락률'].iloc[-1]) if len(kospi) > 0 and '등락률' in kospi.columns else 0
                            }
                        if not kosdaq.empty:
                            market_indices['kosdaq'] = {
                                'value': float(kosdaq['종가'].iloc[-1]) if len(kosdaq) > 0 else 0,
                                'change_pct': float(kosdaq['등락률'].iloc[-1]) if len(kosdaq) > 0 and '등락률' in kosdaq.columns else 0
                            }
                    except Exception as idx_e:
                        log(f"[AI Analysis] 시장 지수 수집 실패 (무시): {idx_e}", "WARNING")
                    
                    kr_ai_data = {
                        'market_indices': market_indices,
                        'signals': kr_ai_signals,
                        'generated_at': datetime.now().isoformat(),
                        'signal_date': signals[0]['signal_date']
                    }
                    
                    # AI 결과는 CSV 및 latest와 함께 게시한다.
                
            except Exception as e:
                log(f"[AI Analysis] 실행 중 오류 발생: {e}", "ERROR")
                import traceback
                traceback.print_exc()
            finally:
                if loop is not None:
                    loop.close()
                    asyncio.set_event_loop(None)

        


        # AI 판정을 CSV 행에 병합한다. 고르는 규칙은 실패 재분석과 같은 함수 하나다([VCP-040])
        if run_ai and signals and ai_results:
            try:
                # 지연 import: app 패키지는 이 분기에 들어올 때 적재한다(_write_ai_analysis_files 도 같다)
                from app.routes.kr_market_vcp_signal_helpers import _extract_vcp_ai_recommendation

                for signal in signals:
                    if signal['ticker'] in ai_results:
                        _, signal['ai_action'], signal['ai_confidence'], signal['ai_reason'] = (
                            _extract_vcp_ai_recommendation(ai_results, signal['ticker'])
                        )
            except Exception as e:
                log(f"AI 결과 병합 중 오류: {e}", "WARNING")

        ai_summary = None
        if run_ai and signals:
            from services.common_update_ai_analysis_service import _valid_recommendations

            ai_summary = {
                "target_count": len(signals),
                "signals_with_recommendation": sum(
                    bool(_valid_recommendations(ai_results.get(signal["ticker"])))
                    for signal in signals
                ),
            }

        data_dir = os.path.join(BASE_DIR, "data")
        file_path = os.path.join(data_dir, "signals_log.csv")
        current_date = str(signals[0]["signal_date"] if signals else target_date or datetime.now(KST).strftime("%Y-%m-%d"))
        from engine.ticker_utils import normalize_ticker
        from services.common_update_ai_analysis_service import (
            _prepare_ai_analysis_files, _valid_recommendations, ai_analysis_lock,
        )
        from services.result_publication import commit_result_files, result_publication_lock
        from services.vcp_publication import (
            validate_vcp_ai_publication, vcp_ai_publication_fingerprints,
            vcp_publication_fingerprint,
        )

        publication_started = True
        with result_publication_lock(data_dir):
            with signals_log_lock(file_path):
                if os.path.exists(file_path):
                    existing = _read_signals_log(file_path)
                    if "signal_date" not in existing.columns:
                        raise ValueError("기존 VCP 로그에 signal_date 열이 없습니다.")
                    existing = existing[existing["signal_date"].astype(str) != current_date]
                else:
                    existing = pd.DataFrame(columns=_SIGNALS_LOG_COLUMNS)

                new_rows = pd.DataFrame(signals)
                if new_rows.empty:
                    combined = existing
                elif existing.empty:
                    combined = new_rows
                else:
                    combined = pd.concat([existing, new_rows], ignore_index=True)
                if "ticker" in combined.columns:
                    tickers = combined["ticker"]
                    combined = combined.assign(ticker=tickers.astype(str).str.zfill(6).where(tickers.notna()))
                if not combined.empty:
                    combined = combined.drop_duplicates(subset=["signal_date", "ticker"], keep="last")
                    combined = combined.sort_values(by=["signal_date", "score"], ascending=[False, False])

                writes = {"signals_log.csv": "\ufeff" + combined.to_csv(index=False)}
                latest_path = os.path.join(data_dir, "vcp_signals_latest.json")
                with signals_log_lock(latest_path):
                    previous = {}
                    if os.path.isfile(latest_path):
                        with open(latest_path, encoding="utf-8") as latest_file:
                            previous = json.load(latest_file)
                        if not isinstance(previous, dict):
                            raise ValueError("기존 VCP 최신 결과의 형식이 잘못되어 결과를 보존합니다.")
                    latest = None
                    if not isinstance(previous, dict) or str(previous.get("date", "")) <= current_date:
                        latest = _build_vcp_signals_latest_payload(
                            target_date=current_date, signals=signals, input_quality=input_quality,
                            screening_stats=screening_stats, ai_summary=ai_summary,
                        )
                        latest["publication_fingerprint"] = vcp_publication_fingerprint(signals, current_date)

                    with ai_analysis_lock(os.path.join(data_dir, "kr_ai_analysis.json")):
                        if isinstance(previous, dict) and "publication_ai_fingerprints" in previous:
                            validate_vcp_ai_publication(data_dir, previous["publication_ai_fingerprints"])
                        if kr_ai_data:
                            updates = {
                                normalize_ticker(row.get("ticker")): row
                                for row in kr_ai_data.get("signals", [])
                                if isinstance(row, dict) and normalize_ticker(row.get("ticker"))
                                and _valid_recommendations(row)
                            }
                            if updates:
                                writes.update(_prepare_ai_analysis_files(
                                    data_dir=data_dir, analysis_date=current_date,
                                    results=kr_ai_data, updates=updates,
                                ))
                            else:
                                log("[AI Analysis] 유효 추천 없음: 기존 캐시 유지", "WARNING")
                        if latest is not None:
                            latest["publication_ai_fingerprints"] = vcp_ai_publication_fingerprints(
                                data_dir, current_date, writes,
                            )
                            writes["vcp_signals_latest.json"] = json.dumps(
                                latest, ensure_ascii=False, indent=2, cls=NumpyEncoder,
                            )
                        elif isinstance(previous, dict) and isinstance(previous.get("publication_ai_fingerprints"), dict):
                            for filename in previous["publication_ai_fingerprints"]:
                                writes.pop(filename, None)
                        commit_result_files(data_dir, writes)

        log(f"VCP 시그널 분석 완료: {len(signals)} 종목 감지 (누적 저장)", "SUCCESS")
        return True

    except Exception as e:
        log(f"VCP 분석 실패: {e}", "WARNING")
        # 누적 로그는 건드리지 않는다. 예외 한 번에 지난 날짜의 행까지 지우면 화면의
        # 최신 저장분 대체와 히스토리가 함께 사라진다([VCP-028]). 파일이 없을 때만
        # 「시그널 없음」 갈래와 같은 23개 열의 빈 파일을 만든다.
        file_path = os.path.join(BASE_DIR, 'data', 'signals_log.csv')
        # 확인과 생성 사이에 다른 경로가 파일을 만들 수 있다([VCP-035]). 잠금을 열지 못한 예외가
        # 이 갈래를 다시 지나면 실패는 False 라는 계약이 깨지므로 여기서 받는다
        if not publication_started:
            try:
                with signals_log_lock(file_path):
                    if not os.path.exists(file_path):
                        write_vcp_signals_csv_atomic(pd.DataFrame(columns=_SIGNALS_LOG_COLUMNS), file_path)
            except OSError as lock_error:
                log(f"빈 VCP 로그 준비 실패: {lock_error}", "WARNING")
        if publication_started:
            log("VCP 결과 게시 미완료 - 게시 상태와 복구 결과를 확인하세요.", "WARNING")
        else:
            log("VCP 분석 오류 - 기존 로그 및 최신 결과 보존", "INFO")
        return False


def create_jongga_v2_latest(*, selection: SelectionInputQuality | None = None) -> bool:
    """종가베팅 V2 최신 결과 생성 - Using Central SignalGenerator"""
    log("종가베팅 V2 분석 중 (SignalGenerator)...")
    try:
        from engine.generator import run_screener
        import asyncio

        # run_screener 가 일자·최신 파일을 원자적으로 저장한다. 여기서 다시 쓰지 않는다.
        quality = selection or require_selection_inputs(os.path.join(BASE_DIR, "data"), None)
        result = asyncio.run(run_screener(
            target_date=quality.trade_date, input_quality=quality.report_metadata(),
            eligible_tickers=quality.eligible_tickers,
        ))

        if result:
            log(f"종가베팅 V2 분석 완료: {len(result.signals)} 종목 (SignalGenerator)", "SUCCESS")
            return True
        else:
            log("종가베팅 분석 결과 없음 (None returned)", "WARNING")
            return False

    except Exception as e:
        log(f"종가베팅 분석 실패: {e}", "ERROR")
        import traceback
        traceback.print_exc()
        return False


def create_kr_ai_analysis(target_date=None):
    """현행 VCP 엔진으로 저장 시그널을 분석한다."""
    from services.common_update_ai_analysis_service import run_ai_analysis_step

    return run_ai_analysis_step(
        target_date=target_date, selected_items=["AI Analysis"], vcp_df=None,
        update_item_status=lambda item, status: log(f"{item}: {status}"),
        shared_state=shared_state, logger=logging.getLogger(__name__),
        data_dir=os.path.join(BASE_DIR, "data"),
    )


def create_kr_ai_analysis_with_key(target_dates=None, api_key=None):
    """종료된 개인 키 모의 분석 진입점. 키와 파일을 사용하지 않는다."""
    log("구형 개인 키 분석은 종료되었습니다. VCP 재분석 기능을 사용하세요.", "WARNING")
    return {"count": 0, "error": "LEGACY_ANALYSIS_RETIRED"}


def send_jongga_notification():
    """종가베팅 V2 결과 알림 발송"""
    data_dir = os.path.join(BASE_DIR, 'data')
    guard_key = None
    guard_claimed = False
    guard_marked = False
    try:
        import json
        from engine.messenger import Messenger
        from engine.models import ScreenerResult, Signal, ScoreDetail, ChecklistDetail, SignalStatus, Grade
        from datetime import datetime
        from services.jongga_notification_guard_service import (
            claim_jongga_notification_send,
            mark_jongga_notification_sent,
        )
        
        data_file = os.path.join(data_dir, 'jongga_v2_latest.json')
        
        if os.path.exists(data_file):
            with open(data_file, 'r', encoding='utf-8') as f:
                file_data = json.load(f)
            
            raw_signals = file_data.get('signals', []) if file_data else []
            notification_type = "daily"

            messenger = Messenger()
            if getattr(getattr(messenger, "config", None), "disabled", False):
                log("종가베팅 알림 비활성화 상태 - 발송 생략", "INFO")
                return

            guard_claimed, guard_key = claim_jongga_notification_send(
                data_dir=data_dir,
                date_str=file_data.get('date') if file_data else None,
                signals=raw_signals,
                notification_type=notification_type,
            )
            if not guard_claimed:
                log(f"중복 종가베팅 알림 생략: {guard_key}", "INFO")
                return

            if raw_signals:
                # 객체 복원 (Messenger 호환성)
                signals = []
                for i, s in enumerate(raw_signals):
                    # ScoreDetail 복원 (total 포함)
                    sc = s.get('score', {})
                    score_obj = ScoreDetail(**sc)
                    
                    # ChecklistDetail 복원
                    cl = s.get('checklist', {})
                    checklist_obj = ChecklistDetail(**cl)
                    
                    # 날짜/시간
                    try:
                        sig_date = datetime.strptime(s.get('signal_date', datetime.now().strftime('%Y-%m-%d')), '%Y-%m-%d').date()
                    except:
                        sig_date = datetime.now().date()
                        
                    try:
                        created_at = datetime.fromisoformat(s.get('created_at', datetime.now().isoformat()))
                    except:
                        created_at = datetime.now()
                    
                    # Enum 처리
                    grade_val = s.get('grade')
                    if isinstance(grade_val, str):
                        try:
                            grade = Grade(grade_val)
                        except:
                            grade = grade_val
                    
                    status_val = s.get('status', 'waiting')
                    if isinstance(status_val, str):
                        try:
                            status = SignalStatus(status_val)
                        except:
                            status = SignalStatus.PENDING
                    
                    target_price = s.get('target_price', 0)
                    if target_price == 0:
                        target_price = s.get('target_price_1', 0)

                    signal_obj = Signal(
                        stock_code=s['stock_code'],
                        stock_name=s['stock_name'],
                        market=s.get('market', ''),
                        sector=s.get('sector', ''),
                        signal_date=sig_date,
                        signal_time=datetime.now(),
                        grade=grade,
                        score=score_obj,
                        checklist=checklist_obj,
                        news_items=s.get('news_items', []),
                        current_price=s.get('current_price', 0.0),
                        entry_price=s.get('entry_price', 0),
                        stop_price=s.get('stop_price', 0),
                        target_price=target_price,
                        r_value=s.get('r_value', 0.0),
                        position_size=s.get('position_size', 0.0),
                        quantity=s.get('quantity', 0),
                        r_multiplier=s.get('r_multiplier', 0.0),
                        trading_value=s.get('trading_value', 0),
                        change_pct=s.get('change_pct', 0.0),
                        status=status,
                        created_at=created_at,
                        volume_ratio=s.get('volume_ratio', 0.0),
                        themes=s.get('themes', []),
                        score_details=s.get('score_details', {})
                    )
                    signals.append(signal_obj)
                    
                # ScreenerResult 생성
                res_date = datetime.now().date()
                try:
                    date_val = file_data.get('date')
                    if date_val:
                        res_date = datetime.strptime(date_val, '%Y-%m-%d').date()
                except:
                    pass
                
                # Calculate statistics if missing
                by_grade = file_data.get('by_grade', {})
                if not by_grade:
                    from collections import Counter
                    grades = [str(s.grade.value if hasattr(s.grade, 'value') else s.grade) for s in signals]
                    by_grade = dict(Counter(grades))
                    
                by_market = file_data.get('by_market', {})
                if not by_market:
                    from collections import Counter
                    markets = [s.market for s in signals]
                    by_market = dict(Counter(markets))
                    
                result = ScreenerResult(
                    date=res_date,
                    total_candidates=file_data.get('total_candidates', 0),
                    filtered_count=len(signals),
                    scanned_count=file_data.get('scanned_count', 0),
                    signals=signals,
                    by_grade=by_grade,
                    by_market=by_market,
                    processing_time_ms=file_data.get('processing_time_ms', 0.0),
                    market_status=file_data.get('market_status'),
                    market_summary=file_data.get('market_summary', ""),
                    trending_themes=file_data.get('trending_themes', [])
                )
                
                messenger.send_screener_result(result)
                mark_jongga_notification_sent(data_dir, guard_key)
                guard_marked = True
                log(f"알림 발송 완료: {len(signals)}개 신호", "SUCCESS")
            else:
                messenger.send_custom_message(
                    title="종가베팅 신호 없음",
                    message="오늘은 발송할 종가베팅 신호가 없습니다. (0개)",
                    channels=None,
                )
                mark_jongga_notification_sent(data_dir, guard_key)
                guard_marked = True
                log("발송할 신호 없음 (0개)", "INFO")
                
    except Exception as notify_error:
        if guard_claimed and guard_key and not guard_marked:
            try:
                from services.jongga_notification_guard_service import release_jongga_notification_claim

                release_jongga_notification_claim(data_dir, guard_key)
            except Exception:
                pass
        log(f"알림 발송 중 오류: {notify_error}", "ERROR")
        import traceback
        traceback.print_exc()

def main():
    log("데이터 초기화 시작...", "HEADER")
    data_dir = os.path.join(BASE_DIR, 'data')
    ensure_directory(data_dir)
    
    tasks = [
        create_korean_stocks_list,
        create_daily_prices,
        create_institutional_trend,
        create_signals_log,
        create_jongga_v2_latest,

    ]

    
    success_count = 0
    total_tasks = len(tasks)
    
    for task in tasks:
        if task():
            success_count += 1
            
    print()
    log("데이터 초기화 완료", "HEADER")
    print(f"완료된 작업: {success_count}/{total_tasks}")
    
    if success_count == total_tasks:
        log("🎉 모든 데이터가 성공적으로 생성되었습니다!", "SUCCESS")
        log("다음 단계: [python3 flask_app.py] 실행 후 프론트엔드 확인")
    else:
        log(f"⚠️ 일부 데이터 생성에 실패했습니다 ({total_tasks - success_count}/{total_tasks}).", "WARNING")
        log("상세 로그를 확인하세요.", "WARNING")


def update_vcp_signals_recent_price():
    """VCP 시그널 로그(signals_log.csv)의 최신 가격 업데이트"""
    log("VCP 시그널 최신 가격 업데이트 시작...")
    try:
        file_path = os.path.join(BASE_DIR, 'data', 'signals_log.csv')
        if not os.path.exists(file_path):
            log("VCP 시그널 파일이 없습니다.", "WARNING")
            return

        df = pd.read_csv(file_path, dtype={'ticker': str})
        
        # 오늘 날짜
        today_str = datetime.now().strftime('%Y%m%d')
        
        # 최신 가격 데이터 로드 (pykrx 사용)
        from pykrx import stock
        import time

        updated_count = 0
        
        # 청산 행은 아래 적용 루프가 건너뛰므로 그 행만 남은 종목은 조회하지 않는다([VCP-060])
        open_rows = df[df['status'] != 'CLOSED'] if 'status' in df.columns else df
        tickers = open_rows['ticker'].unique()
        
        current_prices = {}
        log(f"총 {len(tickers)}개 종목의 현재가 조회 중...")
        
        for ticker in tickers:
            try:
                price_found = False
                current_price = 0
                
                # 1. pykrx 시도
                try:
                    df_price = stock.get_market_ohlcv(today_str, today_str, ticker)
                    if not df_price.empty:
                        current_price = int(df_price['종가'].iloc[-1])
                        if current_price > 0:
                            current_prices[ticker] = current_price
                            price_found = True
                except:
                    pass
                
                # 2. yfinance 폴백 (fetch_stock_price 사용)
                if not price_found:
                    data = fetch_stock_price(ticker)
                    if data and 'price' in data:
                        current_price = int(data['price'])
                        if current_price > 0:
                            current_prices[ticker] = current_price
                            price_found = True
                            # log(f"  -> {ticker} yfinance 폴백 성공: {current_price}", "INFO")

                time.sleep(0.01) # Rate limiting
            except Exception as e:
                # log(f"{ticker} 가격 조회 실패: {e}", "WARNING")
                pass
        
        log(f"{len(current_prices)}개 종목 현재가 확보 완료. 업데이트 적용 중...")
        
        # 시세 조회는 잠금 밖에서 한다. 그동안 다른 경로가 쓴 행을 지우지 않도록 잠금 안에서
        # 다시 읽고 티커 기준으로 적용한다([VCP-035])
        with signals_log_lock(file_path):
            df = pd.read_csv(file_path, dtype={'ticker': str})
            for idx, row in df.iterrows():
                ticker = row['ticker']
                # 청산 행의 현재가·수익률은 청산 시점의 실현값이다([VCP-051])
                if ticker in current_prices and row.get('status') != 'CLOSED':
                    current_p = current_prices[ticker]
                    entry_p = row['entry_price']
                
                    df.at[idx, 'current_price'] = current_p
                    if entry_p > 0:
                        ret = ((current_p - entry_p) / entry_p) * 100
                        df.at[idx, 'return_pct'] = round(ret, 2)
                
                    updated_count += 1

            write_vcp_signals_csv_atomic(df, file_path)
        log(f"VCP 시그널 가격 업데이트 완료: {updated_count}건 갱신", "SUCCESS")
        # kr_ai_analysis.json 의 가격은 /api/kr/ai-analysis 응답에 실리지만 쓰는 소비자가 없어 동기화하지 않는다. 쓰면 AI 판정 병합이 되돌린다([VCP-059])
        
    except Exception as e:
        log(f"가격 업데이트 실패: {e}", "ERROR")

if __name__ == '__main__':
    # run_screener 는 cwd 기준 data/ 에 쓰고 알림(스케줄러)은 BASE_DIR 기준으로 읽으므로 루트에서 돈다. 모듈 수준에 두면 import 하는 쪽 cwd 가 바뀐다 [INFRA-086]
    os.chdir(BASE_DIR)
    if len(sys.argv) > 1:
        cmd = sys.argv[1]
        if cmd == "init-prices":
            create_daily_prices()
        elif cmd == "init-inst":
            create_institutional_trend()
        elif cmd == "init-stocks":
            create_korean_stocks_list()
        elif cmd == "vcp-signal":
             # 특정 날짜 지정 가능 (YYYY-MM-DD)
            target_date = sys.argv[2] if len(sys.argv) > 2 else None
            create_signals_log(target_date)
        elif cmd == "ai-analysis":
            create_kr_ai_analysis()
        elif cmd == "update-prices":
            update_vcp_signals_recent_price()
        elif cmd == "all":
            log("전체 데이터 초기화 시작...")
            create_korean_stocks_list()
            create_daily_prices()
            create_institutional_trend()
            create_signals_log() # VCP 분석
            log("전체 데이터 초기화 완료!", "SUCCESS")
    else:
        main()
