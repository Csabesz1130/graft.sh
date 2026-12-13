"""Reproduce the two billing policy gaps using just the historical sandbox modules."""

import json
import subprocess
import tempfile
from pathlib import Path

from graft.audit import audit
from graft.episodes import sandbox_class

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / "examples/saas-billing-ops"
REVISIONS = {
    5: "c419a8461bb86df3f1896f833043a88e275b257a",
    7: "bdd446f0fe84c281572207c6c874065ee6a4a748",
}
TARGETS = {"cash_only", "no_partial_above_cap", "cumulative_cap"}


def check_history():
    plan = sandbox_class("audit.py:Plan", PACK)
    for count, sha in REVISIONS.items():
        spec = f"{sha}:examples/saas-billing-ops/sandbox.py"
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "billing.py"
            path.write_bytes(subprocess.check_output(["git", "--no-replace-objects", "show", spec], cwd=ROOT))
            factory = sandbox_class("billing.py:BillingDesk", Path(work))
            if len(factory.precondition_rules) != count:
                raise ValueError(f"unexpected billing policy at {sha}")
            result = audit(plan, factory, 10000)
            print(json.dumps({"revision": sha, "rules": count, **result, "witnesses": "omitted"}, sort_keys=True))
            observed = TARGETS.intersection(result["violations"])
            if observed != (TARGETS if count == 5 else set()):
                raise ValueError(f"historical control failed at {sha}")
            if result["llm_usd"] or result["seconds"] >= 5:
                raise ValueError(f"historical audit exceeded its time or spend budget at {sha}")


if __name__ == "__main__":
    check_history()
