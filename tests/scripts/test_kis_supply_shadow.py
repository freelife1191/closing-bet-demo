#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""[INFRA-125] 격리 shadow 실행기: 운영 입력 무변경, 격리 진단 DB, 비밀 미출력, 판정 보류 조건."""

import importlib.util
import json
import os
import sys
from types import SimpleNamespace

import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
_spec = importlib.util.spec_from_file_location("kis_supply_shadow", os.path.join(ROOT, "scripts", "kis_supply_shadow.py"))
shadow = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(shadow)

DAYS = ["2026-11-25", "2026-11-26", "2026-11-27", "2026-11-30", "2026-12-01"]


def _write_inputs(directory):
    tickers = [f"{i:06d}" for i in range(1, 6)]
    pd.DataFrame({"ticker": tickers}).to_csv(directory / "korean_stocks_list.csv", index=False)
    pd.DataFrame({"ticker": tickers, "date": DAYS[-1], "close": 100}).to_csv(directory / "daily_prices.csv", index=False)
    amounts = [(2_400_000, -3_100_000), (-5_100_000, 1_200_000), (300_000, 0), (7_700_000, -8_800_000),
               (-1_200_000, 4_600_000)]
    rows = [{"date": day, "ticker": "000001", "foreign_buy": f, "inst_buy": i, "source": "pykrx"}
            for day, (f, i) in zip(DAYS, amounts)]
    for ticker in tickers[1:]:
        rows += [{"date": day, "ticker": ticker, "foreign_buy": 1, "inst_buy": 1, "source": "toss"}
                 for day in DAYS if not (ticker == "000002" and day == DAYS[1])]
    pd.DataFrame(rows).to_csv(directory / "all_institutional_trend_data.csv", index=False)
    return amounts


def test_dry_run_recomputes_missing_list_without_calling_kis(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    _write_inputs(data)
    monkeypatch.setattr("requests.Session.request", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("no KIS")))
    result = shadow.run(str(data), DAYS[-1], "1", call_kis=False)
    missing = result["missing"]
    assert (missing["target_valid"], missing["window_complete"], missing["required"]) == (5, 4, 5)
    assert missing["shortfall"] == "당일 기준 충족, 5거래일 1종목 부족"
    assert missing["one_day_missing_by_date"] == {DAYS[1]: 1}
    assert result["sources_unchanged"] and "work_dir" not in result
    assert sorted(path.name for path in data.iterdir()) == sorted(
        ["korean_stocks_list.csv", "daily_prices.csv", "all_institutional_trend_data.csv"])


def test_call_kis_uses_isolated_copy_and_never_prints_secrets_or_marks_backfill_ready(tmp_path, monkeypatch, capsys):
    from services import kis_supply

    data = tmp_path / "data"
    data.mkdir()
    amounts = _write_inputs(data)
    before = {path.name: path.read_bytes() for path in data.iterdir()}
    monkeypatch.setattr(kis_supply, "_TOKEN", None)
    monkeypatch.setattr(kis_supply, "_MIN_INTERVAL", 0)
    monkeypatch.setattr(kis_supply, "_kst_now", lambda: pd.Timestamp("2026-12-01T18:00:00+09:00"))
    # 실행기가 이 프로세스 환경에 쓰는 값도 테스트 뒤 되돌린다
    for name, value in {"KIS_SUPPLY_MODE": "off", "KIS_SUPPLY_KRW_MULTIPLIER": "1", "KIS_SUPPLY_ENV": "real"}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("KIS_APP_KEY", "test-key-value")
    monkeypatch.setenv("KIS_APP_SECRET", "test-secret-value")

    def request(_session, method, _url, **kwargs):
        if method == "POST":
            return SimpleNamespace(status_code=200, headers={}, json=lambda: {"access_token": "tok-value", "expires_in": 3600})
        ticker = kwargs["params"]["FID_INPUT_ISCD"]
        # 000001 은 백만 원 단위 반올림 값, 000002 는 빠진 11/26 을 돌려준다
        values = ([(str(round(f / 1e6)), str(round(i / 1e6))) for f, i in amounts] if ticker == "000001"
                  else [("3", "-4")] * 5)
        payload = {"rt_cd": "0", "output2": [
            {"stck_bsop_date": day.replace("-", ""), "frgn_ntby_tr_pbmn": f, "orgn_ntby_tr_pbmn": i}
            for day, (f, i) in zip(DAYS, values)]}
        return SimpleNamespace(status_code=200, headers={}, json=lambda: payload)

    monkeypatch.setattr(kis_supply.requests.Session, "request", request)
    assert shadow.main(["--data-dir", str(data), "--trade-date", DAYS[-1], "--multiplier", "1000000",
                        "--call-kis"]) == 0
    printed = capsys.readouterr().out
    result = json.loads(printed)
    work = result["work_dir"]
    try:
        assert {path.name: path.read_bytes() for path in data.iterdir()} == before  # 운영 입력·진단 DB 무변경
        assert os.path.exists(os.path.join(work, "update_diagnostics.db"))
        for secret in ("test-key-value", "test-secret-value", "tok-value"):
            assert secret not in printed
            assert secret.encode() not in open(os.path.join(work, "update_diagnostics.db"), "rb").read()
        checks = result["shadow"]["checks"]
        assert checks["unit_evidence"] == 4 and checks["unit_fit"]["1000000"] == 4 and checks["unit_fit"]["1"] == 0
        assert checks["unit"] is None  # 근거 4건으로는 배율을 확정하지 않는다
        assert checks["sign_mismatch"] == 0 and checks["past_date_recovered"] == 1
        assert checks["candidate_outcomes"] == {"recovered": 1}
        assert result["shadow"]["backfill_ready"] is False
        assert any("확정 시각" in item for item in result["shadow"]["pending"])
        assert any("배율 미확정" in item for item in result["shadow"]["pending"])
    finally:
        import shutil

        shutil.rmtree(work, ignore_errors=True)
