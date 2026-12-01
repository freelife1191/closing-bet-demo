#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import sqlite3
from concurrent.futures import ThreadPoolExecutor

from services.update_diagnostics import read_supply_backfill_history, record_update_events


def test_parallel_diagnostic_batches_keep_all_attempts(tmp_path):
    def write(index: int) -> None:
        record_update_events(str(tmp_path), f"run-{index}", "2026-12-01", [
            ("toss_attempt", f"{index:06d}", {"outcome": "no_data"}),
            ("toss_backfill", "supply", {"reason": "candidate_exhausted"}),
        ])

    with ThreadPoolExecutor(max_workers=4) as executor:
        list(executor.map(write, range(12)))

    attempts, retry_at = read_supply_backfill_history(str(tmp_path), "2026-12-01")
    assert set(attempts) == {f"{index:06d}" for index in range(12)}
    assert retry_at == 0
    with sqlite3.connect(tmp_path / "update_diagnostics.db") as db:
        assert db.execute("PRAGMA quick_check").fetchone() == ("ok",)
        assert db.execute("SELECT COUNT(*) FROM update_events").fetchone() == (24,)


def test_shorter_cooldown_cannot_replace_longer_provider_wait(tmp_path):
    import time

    now = time.time()
    for trade_date, deadline in [("2026-11-30", now + 120), ("2026-12-01", now + 10)]:
        record_update_events(str(tmp_path), trade_date, trade_date, [
            ("toss_cooldown", "supply", {"retry_at_epoch": deadline}),
        ])
    _, deadline = read_supply_backfill_history(str(tmp_path), "2026-12-01")
    assert deadline == now + 120


def test_cooldowns_do_not_block_an_independent_supply_provider(tmp_path):
    import time

    now = time.time()
    record_update_events(str(tmp_path), "run", "2026-12-01", [
        ("kis_cooldown", "supply", {"retry_at_epoch": now + 120}),
        ("toss_cooldown", "supply", {"retry_at_epoch": now + 30}),
    ])
    _, kis_wait = read_supply_backfill_history(str(tmp_path), "2026-12-01", provider="kis")
    _, toss_wait = read_supply_backfill_history(str(tmp_path), "2026-12-01")
    assert (kis_wait, toss_wait) == (now + 120, now + 30)


def test_invalid_cooldown_rows_keep_valid_deadlines_and_attempt_history(tmp_path):
    import time

    future = time.time() + 120
    record_update_events(str(tmp_path), "run", "2026-12-01", [
        ("kis_attempt", "005930", {"valid_rows": 0}),
        ("kis_cooldown", "supply", {"retry_at_epoch": future}),
        ("kis_cooldown", "supply", {"retry_at_epoch": "invalid"}),
        ("kis_cooldown", "supply", {"retry_at_epoch": "Infinity"}),
        ("kis_cooldown", "supply", {}),
    ])
    attempts, deadline = read_supply_backfill_history(str(tmp_path), "2026-12-01", provider="kis")
    assert set(attempts) == {"005930"}
    assert deadline == future
