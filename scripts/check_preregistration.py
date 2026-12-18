"""Verify the append-only, two-push record for new blind evaluations. Never run a submitted command."""

import argparse
import hashlib
import json
import re
import subprocess

from scripts.preregister import invocation

SHA = re.compile("[0-9a-f]{64}")
PATH = re.compile(r"evaluations/([0-9a-f]{64})/(prediction|result)\.json")


def _unique(items):
    obj = dict(items)
    if len(items) != len(obj):
        raise ValueError("duplicate JSON key")
    return obj


def _parse(raw):
    obj = json.loads(raw, object_pairs_hook=_unique)
    if not isinstance(obj, dict):
        raise ValueError("expected a JSON object")
    return obj


def _digest(obj):
    canonical = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


def read_tree(revision):
    def git(*args):
        return subprocess.check_output(["git", "--no-replace-objects", *args])

    files = {}
    entries = git("ls-tree", "-rz", "--full-tree", "--end-of-options", revision, "--", "evaluations")
    for entry in entries.split(b"\0"):
        if not entry:
            continue
        meta, name = entry.split(b"\t", 1)
        mode, kind, oid = meta.split()
        match = PATH.fullmatch(name.decode())
        if not match or mode != b"100644" or kind != b"blob":
            raise ValueError(f"unexpected evaluation file or mode: {name!r}")
        if int(git("cat-file", "-s", oid)) > 1_000_000:
            raise ValueError("evaluation metadata exceeds 1 MB")
        files[match.groups()] = git("cat-file", "blob", oid)
    return files


def check(previous, proposed):
    for key, raw in previous.items():
        if proposed.get(key) != raw:
            raise ValueError(f"cannot edit or remove a published {key[1]} for {key[0]}")
    for (split, stage), raw in proposed.items():
        obj = _parse(raw)
        if obj.get("split_sha256") != split:
            raise ValueError("use the split SHA-256 as the directory name")
        if stage == "prediction":
            invocation(obj.get("argv"))
            if not isinstance(obj.get("prediction"), str) or not obj["prediction"].strip():
                raise ValueError("prediction required")
            if type(obj.get("episodes")) is not int or obj["episodes"] < 1:
                raise ValueError("positive holdout episode count required")
            for name in ("harness_sha256", "genome_sha256", "config_sha256"):
                if not isinstance(obj.get(name), str) or not SHA.fullmatch(obj[name]):
                    raise ValueError(f"expected a digest for {name}")
            continue
        prediction = previous.get((split, "prediction"))
        if prediction is None:
            raise ValueError("push the prediction to main separately before the run")
        expected = _parse(prediction)
        if obj.get("prediction_sha256") != hashlib.sha256(prediction).hexdigest():
            raise ValueError("result does not bind the exact preregistration")
        if obj.get("argv") != expected.get("argv"):
            raise ValueError("command differs from the preregistration")
        if obj.get("status") == "error":
            if not isinstance(obj.get("error"), str) or not obj["error"].strip() or "certificate" in obj:
                raise ValueError("report why the single attempt failed, without a certificate")
            continue
        if obj.get("status") != "scored":
            raise ValueError("report the single result or an error")
        cert = obj.get("certificate")
        if not isinstance(cert, dict):
            raise ValueError("scored evaluations require a certificate")
        body = {k: v for k, v in cert.items() if k != "digest"}
        if _digest(body) != cert.get("digest"):
            raise ValueError("certificate digest does not match")
        if cert.get("episode_split") != {"split_sha256": split, "episodes": expected["episodes"]}:
            raise ValueError("certified split differs from the preregistration")
        if cert.get("command_digests") != [_digest(expected["argv"])]:
            raise ValueError("expected exactly one certified invocation of the registered command")
        if cert.get("config_digests") != [expected["config_sha256"]]:
            raise ValueError("graft.toml differs from the preregistration")
        _, target, stage = invocation(expected["argv"])
        if cert["target"]["name"] != target or cert["source"]["fingerprint"] != {"runner": "replay"}:
            raise ValueError("use the registered target and recorded references")
        # A statistical consultation is counted only if training cases pass. Even a failed
        # stage has sent the held-out data to the model. Count target stages independently.
        stages = cert.get("ladder")
        if not isinstance(stages, list) or len(stages) != 1 or stages[0]["stage"] != stage:
            raise ValueError("expected exactly one registered target stage")
        harness = cert["harness"]
        if (not isinstance(harness, dict) or harness.get("format") != "graft-harness/1"
                or _digest({k: v for k, v in harness.items() if k != "sha256"}) != harness["sha256"]):
            raise ValueError("inconsistent harness fingerprint")
        safety = cert["envelope"]["safety"]
        if type(safety["looks"]) is not int or safety["looks"] != 1:
            raise ValueError("expected exactly one holdout look")
        if (type(safety["holdout_episodes"]) is not int or safety["holdout_episodes"] != expected["episodes"]
                or cert["genome"]["id"] != expected["genome_sha256"]
                or cert["harness"]["sha256"] != expected["harness_sha256"]):
            raise ValueError("holdout, genome or harness differs from the preregistration")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", help="previously pushed main commit")
    parser.add_argument("candidate", nargs="?", default="HEAD")
    args = parser.parse_args()
    try:
        check(read_tree(args.base), read_tree(args.candidate))
    except (ValueError, KeyError, TypeError) as exc:
        raise SystemExit(f"Invalid preregistration: {exc}") from exc
    print("Evaluation records match the previously pushed predictions.")
