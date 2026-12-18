"""Export an offline CPU adapter or compare two solvers on synthetic activations.

From a checkout run python -m scripts.nullspace_lora_cpu --export ./toy-adapter.
No model download or inference. Timings cover individual numerical operations.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import statistics
import time

import numpy as np

from graft.nullspace import Shield, add_export_options, run_export
from graft.nullspace import read_captures as read_captures
from graft.nullspace import toy_captures as toy_captures


def proposed_projector(preserve, fraction=0.35):
    covariance = preserve @ preserve.T / preserve.shape[1]
    _, vectors = np.linalg.eigh(covariance)
    low = vectors[:, :max(1, int(preserve.shape[0] * fraction))]
    return low @ low.T


def proposed_solve(k, y, projector, rank, ridge):
    """The supplied dual ridge solve and truncated SVD of the fitted weight update."""
    x = projector @ k
    gram = x.T @ x + ridge * np.eye(k.shape[1], dtype=k.dtype)
    alpha = np.linalg.solve(gram, y.T)
    q1, r1 = np.linalg.qr(alpha.T, mode="reduced")
    q2, r2 = np.linalg.qr(x, mode="reduced")
    u, s, vt = np.linalg.svd(r1 @ r2.T, full_matrices=False)
    scale = np.sqrt(s[:rank])
    return (q1 @ u[:, :rank]) * scale, scale[:, None] * (vt[:rank] @ q2.T)


def timed(function, *args, repeats=1, **kwargs):
    times = []
    for _ in range(repeats):
        start = time.perf_counter()
        result = function(*args, **kwargs)
        times.append((time.perf_counter() - start) * 1000)
    return result, {"first_ms": times[0], "median_ms": statistics.median(times), "runs": repeats}


def fixture(d, count):
    rng = np.random.default_rng(42)
    w = rng.normal(0, 0.02, size=(d, d)).astype(np.float32)
    basis = np.linalg.qr(rng.normal(size=(d, int(d * 0.60))))[0].astype(np.float32)
    k0 = basis @ rng.normal(size=(basis.shape[1], count)).astype(np.float32)
    k = rng.normal(size=(d, 32)).astype(np.float32)
    desired = rng.normal(size=(d, 32)).astype(np.float32)
    unseen = basis @ rng.normal(size=(basis.shape[1], 64)).astype(np.float32)
    return w, k0, k, desired, unseen


def synthetic(d=2048, count=1000, repeats=5):
    w, k0, k, desired, unseen = fixture(d, count)
    y = desired - w @ k
    p, setup_p = timed(proposed_projector, k0)
    shield, setup_s = timed(Shield, k0)
    results = []
    for rank in (16, 32):
        for method in ("proposed", "graft"):
            if method == "proposed":
                (b, a), times = timed(proposed_solve, k, y, p, rank, 1e-3, repeats=repeats)
            else:
                (b, a), times = timed(shield.solve, k, y, rank=rank, ridge=1e-3, repeats=repeats)
                b, a = b.astype(np.float32), a.astype(np.float32)

            def relative(error, reference):
                return float(np.linalg.norm(error) / np.linalg.norm(reference))

            results.append({"method": method, "rank": rank, "solve": times,
                            "output_relative_error": relative(w @ k + b @ (a @ k) - desired, desired),
                            "residual_relative_error": relative(b @ (a @ k) - y, y),
                            "captured_relative_drift": relative(b @ (a @ k0), w @ k0),
                            "unseen_same_distribution_relative_drift": relative(b @ (a @ unseen), w @ unseen)})
    return {"input_dim": d, "output_dim": d, "protected_samples": count, "protected_rank": shield.rank,
            "edits": 32, "proposed_shield": setup_p, "graft_shield": setup_s, "results": results}


def wide(repeats):
    """A layer-shaped solve only. The compact shield here represents 128 independent input directions."""
    rng = np.random.default_rng(42)
    preserve = rng.standard_normal((14336, 128), dtype=np.float32)
    k = rng.standard_normal((14336, 32), dtype=np.float32)
    y = rng.standard_normal((4096, 32), dtype=np.float32)
    shield, setup = timed(Shield, preserve)
    (b, a), times = timed(shield.solve, k, y, rank=16, ridge=1e-3, repeats=repeats)
    return {"input_dim": len(k), "output_dim": len(y), "protected_rank": shield.rank,
            "edits": k.shape[1], "rank": len(a), "shield": setup, "solve": times,
            "residual_relative_error": float(np.linalg.norm(b @ (a @ k) - y) / np.linalg.norm(y))}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    add_export_options(parser)
    comparison = parser.add_argument_group("timed synthetic comparison, no output files")
    comparison.add_argument("--small", action="store_true", help="use the 128-dimensional regression fixture")
    comparison.add_argument("--wide", action="store_true", help="add a 14,336-input solve")
    comparison.add_argument("--repeats", type=int, help="solve iterations (default 5)")
    args = parser.parse_args(argv)
    if args.export or args.prepare_shield:
        if args.small or args.wide or args.repeats is not None:
            parser.error("benchmark options cannot be combined with --export or --prepare-shield")
        return run_export(parser, args)
    if not args.export and any(v is not None for v in (args.shield, args.rank, args.ridge, args.max_error)):
        parser.error("--shield and solver options require --export")
    if any(v is not None for v in (args.captures, args.base, args.module)):
        parser.error("capture options require --export or --prepare-shield")
    if args.repeats is None:
        args.repeats = 5
    if args.repeats < 1:
        parser.error("--repeats must be positive")
    result = {"scope": "synthetic layer only", "seed": 42, "platform": platform.platform(),
              "numpy": np.__version__, "threads": {key: os.getenv(key) for key in
                                                 ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS")},
              "synthetic": synthetic(128, 62, args.repeats) if args.small else synthetic(repeats=args.repeats)}
    if args.wide:
        result["wide"] = wide(args.repeats)
    print(json.dumps(result, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
