#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""[INFRA-125] 격리 shadow 실행기: 운영 입력 무변경, 격리 진단 DB, 비밀 미출력, 판정 보류 조건."""

import importlib.util
import json
import os
import sys
from types import SimpleNamespace

import pandas as pd
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
_spec = importlib.util.spec_from_file_location("kis_supply_shadow", os.path.join(ROOT, "scripts", "kis_supply_shadow.py"))
shadow = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(shadow)


@pytest.fixture(autouse=True)
def _no_repo_env(tmp_path, monkeypatch):
    """[INFRA-126] --call-kis 경로가 저장소의 실제 .env 를 읽지 않게 한다."""
    monkeypatch.setattr(shadow, "_ROOT", str(tmp_path / "repo-root"))


def test_work_dir_equal_to_data_dir_is_rejected_before_any_copy_or_call(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    _write_inputs(data)
    before = sorted(path.name for path in data.iterdir())
    monkeypatch.setattr("requests.Session.request", lambda *_a, **_k: pytest.fail("KIS 를 부르면 안 된다"))
    with pytest.raises(SystemExit):
        shadow.run(str(data), DAYS[-1], "1000000", call_kis=True, work_dir=str(data))
    assert sorted(path.name for path in data.iterdir()) == before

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
            {"stck_bsop_date": day.replace("-", ""), "frgn_reg_ntby_pbmn": f, "orgn_ntby_tr_pbmn": i}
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


def _write_evidence_inputs(directory):
    """pykrx 대조 종목 3개(근거 15행, 그중 1행은 1단위 오차)와 11/26 이 빠진 후보 000004."""
    tickers = [f"{i:06d}" for i in range(1, 6)]
    pd.DataFrame({"ticker": tickers}).to_csv(directory / "korean_stocks_list.csv", index=False)
    pd.DataFrame({"ticker": tickers, "date": DAYS[-1], "close": 100}).to_csv(directory / "daily_prices.csv", index=False)
    exact = {t: [(2_400_000 * (k + 1), -3_100_000 * (k + 1)) for k in range(5)] for t in tickers[:3]}
    exact["000002"][0] = (300_000, -3_100_000)   # 작은 양수
    exact["000003"][0] = (-1_200_000, 0)         # 음수와 실제 0
    rows = [{"date": day, "ticker": t, "foreign_buy": f, "inst_buy": i, "source": "pykrx"}
            for t, values in exact.items() for day, (f, i) in zip(DAYS, values)]
    rows += [{"date": day, "ticker": t, "foreign_buy": 1, "inst_buy": 1, "source": "toss"}
             for t in tickers[3:] for day in DAYS if not (t == "000004" and day == DAYS[1])]
    pd.DataFrame(rows).to_csv(directory / "all_institutional_trend_data.csv", index=False)
    return exact


def test_shadow_judges_million_won_with_one_unit_gap_and_reports_zero_rows_lost_at_that_unit(
        tmp_path, monkeypatch, capsys):
    from services import kis_supply

    data = tmp_path / "data"
    data.mkdir()
    exact = _write_evidence_inputs(data)
    monkeypatch.setattr(kis_supply, "_TOKEN", None)
    monkeypatch.setattr(kis_supply, "_MIN_INTERVAL", 0)
    monkeypatch.setattr(kis_supply, "_kst_now", lambda: pd.Timestamp("2026-12-01T18:00:00+09:00"))
    for name, value in {"KIS_SUPPLY_MODE": "off", "KIS_SUPPLY_KRW_MULTIPLIER": "1", "KIS_SUPPLY_ENV": "real",
                        "KIS_APP_KEY": "k", "KIS_APP_SECRET": "s"}.items():
        monkeypatch.setenv(name, value)

    def request(_session, method, _url, **kwargs):
        if method == "POST":
            return SimpleNamespace(status_code=200, headers={}, json=lambda: {"access_token": "t", "expires_in": 3600})
        ticker = kwargs["params"]["FID_INPUT_ISCD"]
        if ticker in exact:
            values = [[round(f / 1e6), round(i / 1e6)] for f, i in exact[ticker]]
            if ticker == "000001":
                values[1][0] += 1  # 매수·매도 각각 반올림한 것 같은 1단위 오차
        else:
            values = [[0, -4]] * 5  # 후보의 외국인 금액 0: 배율 1 에서는 저장되지만 백만 원 단위면 확정할 수 없다
        payload = {"rt_cd": "0", "output2": [
            {"stck_bsop_date": day.replace("-", ""), "frgn_reg_ntby_pbmn": str(f), "orgn_ntby_tr_pbmn": str(i)}
            for day, (f, i) in zip(DAYS, values)]}
        return SimpleNamespace(status_code=200, headers={}, json=lambda: payload)

    monkeypatch.setattr(kis_supply.requests.Session, "request", request)
    work = tmp_path / "work"
    assert shadow.main(["--data-dir", str(data), "--trade-date", DAYS[-1], "--call-kis", "--work-dir", str(work)]) == 0
    result = json.loads(capsys.readouterr().out)["shadow"]
    checks = result["checks"]
    assert checks["unit_evidence"] == 15
    assert checks["unit_fit"]["1000000"] == 14 and checks["unit_near_fit"]["1000000"] == 15
    assert checks["unit"] == "1000000"
    assert any("1단위 어긋남" in note for note in result["notes"])
    assert checks["real_zero_kis_zero"] == "1/1"
    assert checks["candidate_outcomes"] == {"recovered": 1}
    assert (checks["candidate_zero_amount_rows"], checks["recovered_without_zero"]) == (1, 0)
    assert result["backfill_ready"] is False
    assert [item for item in result["pending"] if "배율" in item] == []


def test_summary_separates_returned_past_dates_from_recovery_and_requires_zero_volume_evidence(tmp_path):
    """[INFRA-125] 두 번째 운영 shadow 처럼 과거 결측일은 돌아왔지만 금액 0 을 확정하지 못하면
    「반환 미확인」이 아니라 반환·복구를 나눠 보고하고, 거래량 0 규칙 근거가 부족하면 보류한다."""
    from services.update_diagnostics import record_update_events

    unit = {"1": 0, "1000": 0, "10000": 0, "1000000": 12}
    sample = {"role": "sample", "compared": 15, "unit_evidence": 12, "unit_fit": unit, "unit_near_fit": unit,
              "foreign_pos": 3, "foreign_neg": 3, "inst_pos": 3, "inst_neg": 3, "foreign_small": 2, "inst_small": 2,
              "zero_pairs": 4, "zero_pairs_kis_zero": 4, "real_zero_volume_zero": 2, "zero_volume_conflict": 0}
    candidate = {"role": "candidate", "outcome": "unusable_amounts", "wanted_dates": [DAYS[1]], "wanted": 1,
                 "returned_wanted": 1, "unverified_zero": 1, "zero_amount_rows": 1, "zero_volume_confirmed": 0}
    record_update_events(str(tmp_path), "r", DAYS[-1], [
        ("kis_attempt", "000001", sample), ("kis_attempt", "000002", candidate),
        ("kis_supply", "shadow", {"reason": "candidates_exhausted"})])
    result = shadow.summarize(str(tmp_path / "update_diagnostics.db"), "r", DAYS[-1])
    checks = result["checks"]
    assert checks["unit"] == "1000000"
    assert (checks["past_date_returned"], checks["past_date_recovered"]) == (1, 0)
    assert checks["real_zero_volume_zero"] == "2/4"
    assert not any("반환 미확인" in item for item in result["pending"])
    assert any("실제 0 확인 규칙 근거 부족" in item for item in result["pending"])
    assert any("반환됐지만 복구는 0건" in note for note in result["notes"])


def test_summary_reports_foreign_definition_gap_instead_of_unknown_multiplier(tmp_path):
    """[INFRA-125] 세 번째 운영 shadow 처럼 기관은 모두 맞고 외국인 합계만 어긋나면 배율 미확정이 아니라
    외국인 분류 차이로 보고한다."""
    from services.update_diagnostics import record_update_events

    sample = {"role": "sample", "compared": 15, "unit_evidence": 15, "foreign_fit": 11, "inst_fit": 15,
              "unit_fit": {"1": 0, "1000": 0, "10000": 0, "1000000": 11},
              "unit_near_fit": {"1": 0, "1000": 0, "10000": 0, "1000000": 12}}
    record_update_events(str(tmp_path), "r", DAYS[-1], [("kis_attempt", "000001", sample)])
    result = shadow.summarize(str(tmp_path / "update_diagnostics.db"), "r", DAYS[-1])
    assert result["checks"]["unit"] is None
    assert any(item.startswith("외국인 금액 불일치: 배율은 1000000") for item in result["pending"])
    assert not any(item.startswith("배율 미확정") for item in result["pending"])
