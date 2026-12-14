"""Run the shared SQL contract and emit per-scenario observations on a clean pass."""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import os
import sqlite3
import time
import unittest
from pathlib import Path

from scripts.reservation_model import explore
from tests.test_ledger import SQLiteContract

SCENARIOS = {
    "two_agents_share_refund_cap": "two simultaneous refunds",
    "ten_quota_contenders": "ten simultaneous quota clients",
    "live_process_crash_after_reserved": "process exit after reservation",
    "lost_provider_response": "lost reply with blind retry",
    "key_substitution": "idempotency mutation",
    "window_boundary": "rolling window at exact boundary",
    "cascade_handoff": "agent and session handoff",
    "drop_during_confirmation_rolls_back": "connection dropped mid-update",
    "equal_ids_different_tenants": "equal account IDs across tenants",
    "retry_completed": "completed mutation replay",
}


def run(contract):
    observations = {}

    class Results(unittest.TextTestResult):
        def addSuccess(self, test):
            observations[test._testMethodName.removeprefix("test_")] = test.observed
            super().addSuccess(test)

    suite = unittest.defaultTestLoader.loadTestsFromTestCase(contract)
    start = time.monotonic()
    result = unittest.TextTestRunner(resultclass=Results).run(suite)
    if not result.wasSuccessful() or result.skipped or not SCENARIOS.keys() <= observations.keys():
        raise RuntimeError("incomplete SQL contract")
    return {
        "seconds": round(time.monotonic() - start, 3),
        "passed": len(observations),
        "passed_cases": observations,
        "scenarios_passed": len(SCENARIOS.keys() & observations.keys()),
    }


def main(postgres):
    pairs = list(itertools.product(range(1, 4), repeat=2))
    broken = explore((2, 2), 3, broken=True)
    if any(explore(pair, 3) is not None for pair in pairs) or not broken:
        raise ValueError("finite model mismatch")
    sources = ["graft/ledger.py", "tests/test_ledger.py", "scripts/reservation_model.py", "scripts/ledger_contract.py"]
    report = {
        "sqlite": {**run(SQLiteContract), "server": sqlite3.sqlite_version},
        "scenarios": SCENARIOS,
        "finite_pairs": len(pairs),
        "no_reservation_witness": broken,
    }
    if postgres:
        import psycopg

        from scripts.postgres_contract import PostgresContract

        with psycopg.connect(os.environ["GRAFT_DISPOSABLE_POSTGRES"]) as conn:
            version, unix = conn.execute(
                "SELECT current_setting('server_version'), inet_server_addr() IS NULL"
            ).fetchone()
        report["postgresql"] = {**run(PostgresContract), "server": version, "unix_socket": unix}
        sources.append("scripts/postgres_contract.py")
    report["sha256"] = {p: hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in sources}
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--postgres", action="store_true", help="also use the explicit disposable test database")
    print(json.dumps(main(parser.parse_args().postgres), sort_keys=True, indent=2))
