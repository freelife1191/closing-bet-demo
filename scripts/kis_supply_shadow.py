#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""[INFRA-125] 운영 자료의 읽기 전용 사본과 격리된 진단 DB 로 KIS 수급 shadow 를 한 번 실행한다.

기본 실행은 최신 기준일 결측 목록만 다시 계산하고 KIS 를 부르지 않는다. 실제 KIS 조회는 별도 승인 뒤
--call-kis 로만 실행한다. 전체 업데이트·Toss 백필·AI·알림·운영 CSV 쓰기·.env 변경·재기동을 하지 않으며,
키·토큰·응답 본문·금액은 출력하지 않는다(진단 DB 에도 건수와 날짜만 남는다).

    python scripts/kis_supply_shadow.py --data-dir data
    python scripts/kis_supply_shadow.py --data-dir data --call-kis --multiplier 1
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
from collections import Counter
from datetime import datetime
from typing import Dict, List, Optional

import pandas as pd

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

from services.selection_input_quality import (  # noqa: E402
    selection_supply_window, selection_trade_date, selection_universe, supply_coverage, supply_shortfall_text,
    valid_price_tickers, valid_unique_supply_rows,
)

_INPUTS = ("korean_stocks_list.csv", "daily_prices.csv", "all_institutional_trend_data.csv")
# 배율을 확정하려면 100만 원 이상 금액이 있는 대조 행이 이만큼 있어야 한다
_MIN_UNIT_EVIDENCE = 10
# 거래량 0 규칙을 쓰려면 pykrx 실제 0 표본에서 KIS 거래량도 0 인 투자자 금액이 이만큼 있어야 한다
_MIN_ZERO_EVIDENCE = 3


def _digest(path: str) -> str:
    with open(path, "rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest()


def missing_report(directory: str, trade_date: str) -> Dict[str, object]:
    """기준일 결측 목록(읽기 전용). 유효 종가가 있고 과거 하루만 빠진 종목을 결측일별로 센다."""
    read = lambda name: pd.read_csv(os.path.join(directory, name), dtype={"ticker": str, "date": str})
    expected = selection_universe(read(_INPUTS[0])["ticker"])
    priced = valid_price_tickers(read(_INPUTS[1]), expected, trade_date)
    supply = read(_INPUTS[2])
    counts = supply_coverage(supply, expected, trade_date, priced)
    dates = selection_supply_window(trade_date)
    valid = valid_unique_supply_rows(supply, priced, dates)
    days = valid.groupby("ticker")["date"].agg(set) if not valid.empty else pd.Series(dtype=object)
    one_day = Counter(next(iter(dates - set(days.get(t, set())))) for t in priced
                      if len(dates - set(days.get(t, set()))) == 1)
    return {"trade_date": trade_date, **counts, "shortfall": supply_shortfall_text(counts),
            "priced_one_day_missing": sum(one_day.values()),
            "one_day_missing_by_date": dict(sorted(one_day.items()))}


def summarize(db_path: str, run_id: str, trade_date: str) -> Dict[str, object]:
    """격리 진단 DB 의 한 실행을 판정용으로 모은다. 금액은 원래 기록되지 않는다."""
    with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as db:
        events = [(kind, subject, json.loads(details)) for kind, subject, details in db.execute(
            "SELECT kind, subject, details FROM update_events WHERE run_id = ? ORDER BY id", (run_id,))]
    summary = next((d for kind, _, d in reversed(events) if kind == "kis_supply"), {})
    attempts = [(subject, d) for kind, subject, d in events if kind == "kis_attempt"]
    samples = [d for _, d in attempts if d.get("role") == "sample"]
    totals: Counter = Counter()
    unit_fit: Counter = Counter()
    unit_near_fit: Counter = Counter()
    for details in samples:
        totals.update({k: v for k, v in details.items() if isinstance(v, int) and not isinstance(v, bool)})
        unit_fit.update(details.get("unit_fit", {}))
        unit_near_fit.update(details.get("unit_near_fit", {}))
    evidence = totals["unit_evidence"]
    # 1단위 오차까지 허용해 한 배율만 모든 근거 행을 설명할 때 배율로 본다. 정확 반올림 건수는 따로 보고한다
    fitting = [unit for unit, count in unit_near_fit.items() if evidence and count == evidence]
    unit = fitting[0] if len(fitting) == 1 and evidence >= _MIN_UNIT_EVIDENCE else None
    candidates = [(subject, d) for subject, d in attempts if d.get("role") != "sample"]
    past = [d for _, d in candidates if any(day < trade_date for day in d.get("wanted_dates", ()))]
    past_recovered = sum(d.get("outcome") == "recovered" for d in past)
    past_returned = sum(d.get("returned_wanted") == d.get("wanted") for d in past)
    cases = {case: totals[case] for case in ("foreign_pos", "foreign_neg", "inst_pos", "inst_neg",
                                             "foreign_small", "inst_small")}
    recovered = [d for _, d in candidates if d.get("outcome") == "recovered"]
    checks = {
        "unit": unit,
        "unit_evidence": evidence,
        "unit_fit": dict(unit_fit),
        "unit_near_fit": dict(unit_near_fit),
        "compared": totals["compared"],
        "foreign_fit": totals["foreign_fit"],
        "inst_fit": totals["inst_fit"],
        # 등록 외국인 금액(frgn_reg_ntby_pbmn)의 설정 배율 대조. pykrx 「외국인」 정의와 맞는 필드를 가린다
        "foreign_reg_fit": f"{totals['foreign_reg_fit']}/{totals['foreign_reg_compared']}",
        "foreign_reg_near": f"{totals['foreign_reg_near']}/{totals['foreign_reg_compared']}",
        "sign_mismatch": totals["sign_mismatch"],
        "scale_mismatch": totals["scale_mismatch"],
        "sample_cases": cases,
        "rounded_zero": totals["rounded_zero"],
        "real_zero_kis_zero": f"{totals['zero_pairs_kis_zero']}/{totals['zero_pairs']}",
        # 거래량 0 규칙 검증: pykrx 실제 0 중 KIS 거래량 0, 거래량 0 인데 pykrx 가 0 이 아닌 충돌
        "real_zero_volume_zero": f"{totals['real_zero_volume_zero']}/{totals['zero_pairs']}",
        "zero_volume_conflict": totals["zero_volume_conflict"],
        "candidate_outcomes": dict(Counter(d.get("outcome", "unknown") for _, d in candidates)),
        "candidate_unverified_zero": sum(d.get("unverified_zero", 0) for _, d in candidates),
        "candidate_zero_amount_rows": sum(d.get("zero_amount_rows", 0) for _, d in candidates),
        # 배율이 1이 아니면 0 이 섞인 행은 저장하지 않으므로 그때도 복구로 남는 후보 수
        "recovered_without_zero": sum(not d.get("zero_amount_rows") for d in recovered),
        "candidate_zero_volume_confirmed": sum(d.get("zero_volume_confirmed", 0) for _, d in candidates),
        "past_date_returned": past_returned,
        "past_date_recovered": past_recovered,
    }
    pending, notes = [], []
    plausible = [candidate for candidate, count in unit_near_fit.items() if count]
    compared = totals["compared"]
    if unit is None and len(plausible) == 1 and compared and totals["inst_fit"] == compared > totals["foreign_fit"]:
        # 기관은 모두 맞고 외국인만 어긋나면 배율이 아니라 외국인 분류 차이다
        pending.append(
            f"외국인 금액 불일치: 배율은 {plausible[0]}로 보이고 기관은 {compared}/{compared}건 맞았지만 외국인 합계는 "
            f"{totals['foreign_fit']}/{compared}건만 맞았다. pykrx 「외국인」은 기타외국인을 뺀 값이므로 등록 외국인 필드 "
            f"대조({checks['foreign_reg_fit']})로 어느 필드를 쓸지 정한다")
    elif unit is None:
        pending.append(
            f"배율 미확정: 100만 원 이상 대조 행 {_MIN_UNIT_EVIDENCE}건 이상에서 한 배율만 1단위 오차 안에 모두 맞아야 한다 "
            f"(근거 {evidence}건, 정확 반올림 {dict(unit_fit)}, 1단위 이내 {dict(unit_near_fit)})")
    elif unit_fit[unit] < evidence:
        notes.append(f"배율 {unit}에서 근거 {evidence}건 중 {evidence - unit_fit[unit]}건은 1단위 어긋남: "
                     "매수·매도를 따로 반올림한 값으로 추정되며 kis_rounded 로 저장된다")
    if compared and totals["foreign_reg_compared"] == totals["foreign_reg_fit"] == compared > totals["foreign_fit"]:
        notes.append("등록 외국인 금액(frgn_reg_ntby_pbmn)이 pykrx 외국인과 모두 맞았다: 외국인 금액 필드를 바꿀 근거다")
    if checks["sign_mismatch"] or min(cases.values(), default=0) == 0:
        pending.append("부호 근거 부족: 외국인·기관 각각 양수·음수·작은 금액 표본이 있고 부호 불일치가 0이어야 한다")
    if totals["zero_pairs"] and totals["zero_pairs_kis_zero"] < totals["zero_pairs"]:
        pending.append("pykrx 실제 0 인데 KIS 가 0 이 아닌 금액이 있다: 투자자 분류나 자료 시점을 먼저 확인한다")
    if checks["rounded_zero"]:
        notes.append(f"반올림 0 {checks['rounded_zero']}건: 배율이 1이 아니면 KIS 0 은 실제 0 으로 확정할 수 없어 "
                     "저장하지 않고 그 날짜는 결측으로 남는다")
    if totals["zero_volume_conflict"]:
        pending.append(f"거래량 0 인데 pykrx 금액이 0 이 아닌 경우 {totals['zero_volume_conflict']}건: "
                       "거래량 0 으로 실제 0 을 확정하는 규칙을 쓸 수 없다")
    if totals["real_zero_volume_zero"] < _MIN_ZERO_EVIDENCE or totals["real_zero_volume_zero"] < totals["zero_pairs"]:
        pending.append(f"실제 0 확인 규칙 근거 부족: pykrx 실제 0 이 {_MIN_ZERO_EVIDENCE}건 이상이고 모두 KIS 거래량 0 이어야 한다 "
                       f"(거래량 0 {totals['real_zero_volume_zero']}/{totals['zero_pairs']})")
    if not past_returned:
        pending.append("과거 결측일 반환 미확인: 과거 날짜가 빠진 후보 중 그 날짜가 응답에 포함된 건이 1건 이상이어야 한다")
    elif past_recovered < len(past):
        notes.append(f"과거 결측일은 {past_returned}/{len(past)}건 반환됐지만 복구는 {past_recovered}건: "
                     "나머지는 금액을 확정하지 못해 결측으로 남는다")
    pending.append("당일 자료 확정 시각 미확인: 같은 거래일을 다른 시각에 다시 shadow 해 kst_time 별 결과를 비교해야 한다")
    return {
        "kis_supply": {k: summary.get(k) for k in ("reason", "requests", "valid_rows", "kst_time", "missing")
                       if k in summary},
        "checks": checks,
        "attempts": [{"ticker": subject, **{k: d.get(k) for k in (
            "role", "outcome", "reason", "wanted_dates", "missing_dates", "earliest_date", "latest_date",
            "returned_wanted", "unverified_zero", "zero_amount_rows", "requests") if k in d}} for subject, d in attempts],
        # 확정 시각은 한 번의 실행으로 판정할 수 없으므로 이 스크립트는 backfill 가능으로 판정하지 않는다
        "backfill_ready": False,
        "pending": pending,
        "notes": notes,
    }


def run(data_dir: str, trade_date: Optional[str], multiplier: str, call_kis: bool,
        work_dir: Optional[str] = None) -> Dict[str, object]:
    trade_date = trade_date or selection_trade_date(None)
    sources = [os.path.join(data_dir, name) for name in _INPUTS]
    before = [_digest(path) for path in sources]
    result: Dict[str, object] = {"missing": missing_report(data_dir, trade_date)}
    if call_kis:
        # 공급자 경로는 사본 디렉터리만 본다. 진단 DB·잠금 파일도 사본 쪽에 생긴다
        work = work_dir or tempfile.mkdtemp(prefix="kis_shadow_")
        os.makedirs(work, exist_ok=True)
        for path in sources:
            shutil.copy2(path, work)
        result["work_dir"] = work
        from dotenv import dotenv_values

        from services.kis_supply import collect_kis_supply

        # 운영 .env 는 읽기만 한다. 키는 이 프로세스 환경에만 두고 shadow 로 고정한다
        env = dotenv_values(os.path.join(_ROOT, ".env"))
        for name in ("KIS_APP_KEY", "KIS_APP_SECRET", "KIS_SUPPLY_ENV"):
            if env.get(name) and not os.environ.get(name):
                os.environ[name] = env[name] or ""
        os.environ["KIS_SUPPLY_MODE"] = "shadow"
        os.environ["KIS_SUPPLY_KRW_MULTIPLIER"] = multiplier
        run_id = f"shadow-{datetime.now().strftime('%Y%m%d%H%M%S')}"
        supply = pd.read_csv(os.path.join(work, _INPUTS[2]), dtype={"ticker": str, "date": str})
        stocks = pd.read_csv(os.path.join(work, _INPUTS[0]), dtype={"ticker": str})
        rows = collect_kis_supply(work, run_id, trade_date, selection_universe(stocks["ticker"]), supply, lambda: False)
        if rows:
            raise RuntimeError("shadow 가 행을 반환했다")
        result["shadow"] = summarize(os.path.join(work, "update_diagnostics.db"), run_id, trade_date)
    if [_digest(path) for path in sources] != before:
        raise RuntimeError("운영 입력 파일이 실행 중 바뀌었다")
    result["sources_unchanged"] = True
    return result


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data-dir", default="data")
    parser.add_argument("--trade-date")
    parser.add_argument("--multiplier", default="1", choices=["1", "1000", "10000", "1000000"])
    parser.add_argument("--call-kis", action="store_true", help="실제 KIS 를 호출한다. 별도 승인 뒤에만 쓴다")
    parser.add_argument("--work-dir", help="이전 shadow 의 작업 디렉터리. 시도 이력을 이어 받아 다른 표본·후보를 고른다")
    args = parser.parse_args(argv)
    print(json.dumps(run(args.data_dir, args.trade_date, args.multiplier, args.call_kis, args.work_dir),
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
