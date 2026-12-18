"""Small CPU edits of one linear layer. All input matrices store examples in columns.

The solver needs NumPy. Checkpoint export also needs safetensors.
Keep this module out of the standard-library CLI import path.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import zipfile
from numbers import Real
from pathlib import Path
from tempfile import TemporaryDirectory

from graft.extras import install_hint

try:
    import numpy as np
except ImportError:
    if __name__ == "__main__":
        raise SystemExit("the matrix solver needs NumPy. " + install_hint("nullspace")) from None
    raise


class NoEdit(ValueError):
    """No useful edit is available under the requested constraints."""


def _matrix(value: np.ndarray, name: str, dtype=np.float64) -> np.ndarray:
    array = np.asarray(value)
    if array.ndim != 2 or not all(array.shape) or array.dtype.kind not in "fiu":
        raise ValueError(f"{name} must be a nonempty real matrix")
    with np.errstate(over="ignore"):
        array = np.asarray(array, dtype=dtype)
    if not np.isfinite(array).all():
        raise ValueError(f"{name} must be finite in {array.dtype}")
    return array


def _fp32(matrix: np.ndarray, name: str) -> np.ndarray:
    return np.ascontiguousarray(_matrix(matrix, name, np.float32))


def _check_target(base: str, module: str) -> None:
    if not isinstance(base, str) or not base.strip() or not base.isprintable():
        raise ValueError("expected a base model name or path")
    if not isinstance(module, str) or not re.fullmatch(r"[\w-]+(?:\.[\w-]+)*", module):
        raise ValueError("expected a dotted module name")


def _digest(value: np.ndarray) -> str:
    matrix = np.ascontiguousarray(value)
    digest = hashlib.sha256(f"{matrix.dtype.str}:{matrix.shape}:".encode("ascii"))
    digest.update(matrix)
    return digest.hexdigest()


def _shield_inputs(base: str, module: str, k0: np.ndarray, v0: np.ndarray) -> tuple[np.ndarray, dict[str, str]]:
    _check_target(base, module)
    keys = _fp32(k0, "k0")
    if _fp32(v0, "v0").shape[1] != keys.shape[1]:
        raise ValueError("expected one baseline output per protected input")
    # Bind the original captures, including their dtype, even when FP32 rounding would hide a change.
    return keys, {"format": "graft-shield-v1", "base": base, "module": module,
                  "k0_sha256": _digest(k0), "v0_sha256": _digest(v0)}


def _cutoff(matrix: np.ndarray, scale: float) -> float:
    return float(scale * max(matrix.shape) * np.finfo(matrix.dtype).eps)


def _nonnegative(value: float, name: str) -> float:
    try:
        if isinstance(value, Real) and not isinstance(value, bool) and value >= 0 and np.isfinite(float(value)):
            return float(value)
    except OverflowError:
        pass
    raise ValueError(f"{name} must be finite and nonnegative")


class Shield:
    """Reusable orthonormal basis for the protected column space. P = I - U U.T."""

    def __init__(self, preserve: np.ndarray):
        k = _matrix(preserve, "preserve")
        u, s, _ = np.linalg.svd(k, full_matrices=False)
        self.rank = int(np.count_nonzero(s > _cutoff(k, s[0])))
        if self.rank == k.shape[0]:
            raise NoEdit("protected inputs span the layer, leaving no null space")
        if not self.rank:
            raise NoEdit("all protected inputs are zero")
        self.basis = u[:, :self.rank].copy()

    @classmethod
    def prepare(cls, path: str | Path, base: str, module: str, *, k0: np.ndarray, v0: np.ndarray) -> Shield:
        """Compute the protected SVD once and save the thin basis in a new private file."""
        from safetensors.numpy import save_file

        path = Path(path)
        if path.exists() or path.is_symlink():
            raise FileExistsError(f"shield already exists at {path}")
        keys, metadata = _shield_inputs(base, module, k0, v0)
        shield = cls(keys)
        metadata["basis_sha256"] = _digest(shield.basis)
        path.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=path.parent) as temp:
            staged = Path(temp) / "shield.safetensors"
            save_file({"basis": shield.basis}, str(staged), metadata=metadata)
            staged.chmod(0o600)
            os.link(staged, path)  # Atomic, including when another writer targets the same path.
        return shield

    @classmethod
    def load(cls, path: str | Path, base: str, module: str, *, k0: np.ndarray, v0: np.ndarray) -> Shield:
        """Validate a local basis against the current captures without recomputing the SVD."""
        from safetensors import SafetensorError, safe_open

        keys, metadata = _shield_inputs(base, module, k0, v0)
        try:
            with safe_open(str(path), framework="np") as archive:
                if archive.keys() != ["basis"]:
                    raise ValueError("expected a single shield basis")
                shape = archive.get_slice("basis").get_shape()
                if (len(shape) != 2 or shape[0] != keys.shape[0]
                        or not 1 <= shape[1] <= min(keys.shape[0] - 1, keys.shape[1])):
                    raise ValueError("incompatible shield dimensions")
                basis = archive.get_tensor("basis")
                if basis.dtype != np.float64 or not np.isfinite(basis).all():
                    raise ValueError("expected a finite float64 shield basis")
                if archive.metadata() != {**metadata, "basis_sha256": _digest(basis)}:
                    raise ValueError("shield checksum, captures, base model, module or format mismatch")
        except SafetensorError as exc:
            raise ValueError("invalid shield file") from exc
        rank = basis.shape[1]
        tolerance = 16 * max(keys.shape) * np.finfo(np.float64).eps
        if not np.allclose(basis.T @ basis, np.eye(rank), atol=tolerance, rtol=0):
            raise ValueError("shield basis is not orthonormal")
        # Check coverage in blocks to avoid allocating a dense projector or a full second capture matrix.
        norm = np.sqrt(np.einsum("ij,ij->", keys, keys, dtype=np.float64))
        energy = np.zeros(rank, dtype=np.float64)
        for start in range(0, keys.shape[1], 64):
            block = keys[:, start:start + 64]
            coords = basis.T @ block
            energy += np.einsum("ij,ij->i", coords, coords)
            if np.max(np.abs(block - basis @ coords)) > tolerance * norm:
                raise ValueError("shield does not cover the protected inputs")
        if energy.min() <= np.finfo(np.float64).eps**2 * energy.max():
            raise ValueError("shield includes an unobserved direction")
        shield = cls.__new__(cls)
        shield.basis, shield.rank = basis, rank
        return shield

    def project(self, keys: np.ndarray) -> np.ndarray:
        keys = _matrix(keys, "keys")
        if keys.shape[0] != self.basis.shape[0]:
            raise ValueError("keys and protected inputs must have equal feature dimensions")
        return keys - self.basis @ (self.basis.T @ keys)

    def solve(self, keys: np.ndarray, residuals: np.ndarray, *, rank: int = 16, ridge: float = 1e-2,
              weights: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray]:
        """Minimize weighted squared residual error + ridge * ||B A||_F² at rank <= rank.

        For projected weighted inputs X = U diag(s) V.T, write D = B A = H U.T.
        Completing the square gives ||H diag(t) - Y V diag(s/t)||_F² + constant,
        t = sqrt(s² + ridge). Truncate in those coordinates, then undo the scaling.
        Both thin SVDs have at most m columns when m is the number of edit keys.
        With ridge=0 and sufficient rank this gives the minimum-norm solution.
        """
        k, y = _matrix(keys, "keys"), _matrix(residuals, "residuals")
        if k.shape[1] != y.shape[1]:
            raise ValueError("one residual is required per key")
        if isinstance(rank, bool) or not isinstance(rank, (int, np.integer)) or rank < 1:
            raise ValueError("rank must be a positive integer")
        ridge = _nonnegative(ridge, "ridge")
        if weights is not None:
            w = np.asarray(weights)
            if w.dtype.kind not in "fiu" or w.shape != (k.shape[1],) or not np.isfinite(w).all() or (w <= 0).any():
                raise ValueError("expected one finite positive weight per key")
            scale = np.sqrt(w.astype(np.float64))
            k, y = k * scale, y * scale
            if not np.isfinite(y).all():
                raise ValueError("weighted residuals must be finite")
        x = self.project(k)
        u, s, vt = np.linalg.svd(x, full_matrices=False)
        usable = s > _cutoff(k, np.linalg.norm(k))
        if not usable.any():
            raise NoEdit("all edit keys lie in the protected span")
        s = s[usable]
        t = np.hypot(s, np.sqrt(ridge))
        target = (y @ vt[usable].T) * (s / t)
        left, singular, right = np.linalg.svd(target, full_matrices=False)
        r = min(rank, int(np.count_nonzero(singular > _cutoff(target, singular[0]))))
        if not r:
            raise NoEdit("no nonzero residual can be fitted")
        scale = np.sqrt(singular[:r])
        b = left[:, :r] * scale
        # Remove roundoff along protected directions before casting to the export dtype.
        a = self.project(u[:, usable] @ ((right[:r].T / t[:, None]) * scale)).T
        if not (np.isfinite(b).all() and np.isfinite(a).all()):
            raise ValueError("nonfinite adapter factors")
        return b, a


def token_shifts(hidden: np.ndarray, norm: np.ndarray, head: np.ndarray, labels: np.ndarray,
                 margin: float, epsilon: float) -> np.ndarray:
    """Residual shifts for a final RMSNorm followed by an unbiased linear language head.

    Each row is a pre-normalization hidden state. Along the desired token's readout
    direction, solve all pairwise score inequalities at once. The RMS denominator
    is shared across tokens, so only the numerator matters for their ordering.
    The margin uses the original denominator, which may change after the edit.
    """
    margin, epsilon = _nonnegative(margin, "margin"), _nonnegative(epsilon, "epsilon")
    if margin == 0 or epsilon == 0:
        raise ValueError("margin and epsilon must be positive")
    hidden, norm, head, labels = map(np.asarray, (hidden, norm, head, labels))
    if (hidden.ndim != 2 or not all(hidden.shape) or head.ndim != 2 or head.shape[1] != hidden.shape[1]
            or norm.shape != (hidden.shape[1],) or any(t.dtype.kind not in "fiu" for t in (hidden, norm, head))):
        raise ValueError("expected hidden states, normalization weights and a head of matching width")
    if (labels.shape != (len(hidden),) or labels.dtype.kind not in "iu" or (labels < 0).any()
            or (labels >= len(head)).any()):
        raise ValueError("expected one valid token index per hidden state")
    hidden = hidden.astype(np.result_type(hidden.dtype, np.float32), copy=False)
    norm = norm.astype(np.result_type(norm.dtype, np.float32), copy=False)
    direction = head[labels] * norm
    length = np.linalg.norm(direction, axis=1, keepdims=True)
    if (length == 0).any():
        raise NoEdit("a target token has no readout direction")
    direction = direction / length
    scores = (hidden * norm) @ head.T
    slopes = (direction * norm) @ head.T
    if not (np.isfinite(scores).all() and np.isfinite(slopes).all()):
        raise NoEdit("nonfinite token scores")
    rows = np.arange(len(labels))
    rms = np.sqrt(np.mean(hidden**2, axis=1) + epsilon)
    gap = scores - scores[rows, labels, None] + margin * rms[:, None]
    gain = slopes[rows, labels, None] - slopes
    gap[rows, labels] = 0
    lower = np.divide(gap, gain, out=np.zeros_like(gap), where=gain > 0)
    steps = lower.max(axis=1).clip(min=0)
    if not np.isfinite(steps).all():
        raise NoEdit("nonfinite token step")
    if ((gain <= 0) & (gain * steps[:, None] < gap)).any():
        raise NoEdit("the requested token margin is infeasible along a target readout")
    return steps[:, None] * direction


def save_adapter(output, base: str, module: str, b: np.ndarray, a: np.ndarray) -> None:
    """Write and read back a one-module PEFT checkpoint. alpha / rank = 1."""
    from safetensors import safe_open
    from safetensors.numpy import save_file

    output = Path(output)
    if output.exists() or output.is_symlink():
        raise FileExistsError(f"adapter output already exists at {output}")
    _check_target(base, module)
    b, a = _fp32(b, "B"), _fp32(a, "A")
    if b.shape[1] != a.shape[0]:
        raise ValueError("incompatible adapter factor shapes")
    if not np.any(a) or not np.any(b):
        raise NoEdit("an adapter factor vanishes in float32")
    rank = a.shape[0]
    config = {"base_model_name_or_path": base, "peft_type": "LORA", "task_type": "CAUSAL_LM",
              "inference_mode": True, "r": rank, "lora_alpha": rank, "lora_dropout": 0.0,
              "target_modules": [module], "bias": "none"}
    tensors = {f"base_model.model.{module}.lora_{name}.weight": value
               for name, value in (("A", a), ("B", b))}
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temp:
        path = Path(temp)
        weights_path = str(path / "adapter_model.safetensors")
        config_path = path / "adapter_config.json"
        save_file(tensors, weights_path, metadata={"format": "pt"})
        config_path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
        if json.loads(config_path.read_text(encoding="utf-8")) != config:
            raise OSError("unexpected adapter configuration after serialization")
        with safe_open(weights_path, framework="np") as loaded:
            if loaded.metadata() != {"format": "pt"} or set(loaded.keys()) != tensors.keys():
                raise OSError("unexpected adapter metadata after serialization")
            for key, value in tensors.items():
                actual = loaded.get_tensor(key)
                if actual.dtype != np.float32 or not np.array_equal(actual, value):
                    raise OSError(f"{key} differs from the checked factors after serialization")
        path.rename(output)


def compile_adapter(output, base: str, module: str, *, k0: np.ndarray, v0: np.ndarray,
                    k1: np.ndarray, residuals: np.ndarray, rank: int = 16, ridge: float = 1e-2,
                    weights: np.ndarray | None = None, max_error: float | None = None,
                    shield_path: str | Path | None = None) -> dict:
    """Fit one module from local captures. Validate the exported precision before publishing.

    k0 and v0 are paired protected layer inputs and outputs. residuals are target
    output changes on k1, not absolute target outputs. Examples occupy columns.
    """
    import time

    if max_error is not None:
        max_error = _nonnegative(max_error, "max_error")
    start = time.perf_counter()
    cached = Shield.load(shield_path, base, module, k0=k0, v0=v0) if shield_path is not None else None
    k0, v0 = _fp32(k0, "k0"), _fp32(v0, "v0")
    k1, y = _fp32(k1, "k1"), _fp32(residuals, "residuals")
    if v0.shape != (y.shape[0], k0.shape[1]):
        raise ValueError("expected one baseline output per protected input, matching the residual width")
    shield = cached if cached is not None else Shield(k0)
    ready = time.perf_counter()
    b, a = shield.solve(k1, y, rank=rank, ridge=ridge, weights=weights)
    solved = time.perf_counter()
    b, a = _fp32(b, "B"), _fp32(a, "A")
    # Evaluate in the factored FP32 order, then accumulate norms in FP64 so
    # large baseline outputs cannot hide drift by overflowing the denominator.
    with np.errstate(invalid="ignore", over="ignore"):
        error = b @ (a @ k1) - y
        delta = b @ (a @ k0)
    if not (np.isfinite(error).all() and np.isfinite(delta).all()):
        raise NoEdit("nonfinite float32 layer output")
    fit_error = float(np.linalg.norm(error.astype(np.float64)) / np.linalg.norm(y.astype(np.float64)))
    changes = np.linalg.norm(delta.astype(np.float64), axis=0)
    baseline = np.linalg.norm(v0.astype(np.float64), axis=0)
    if ((baseline == 0) & (changes > 0)).any():
        raise NoEdit("protected layer drift on a zero baseline")
    worst = float(np.divide(changes, baseline, out=np.zeros_like(changes), where=baseline > 0).max())
    drift = float(np.linalg.norm(changes) / np.linalg.norm(baseline)) if baseline.any() else 0.0
    if worst > 1e-5:
        raise NoEdit(f"unstable float32 protected layer drift ({worst:.3g} at worst position)")
    if max_error is not None and fit_error > max_error:
        raise NoEdit(f"relative residual error {fit_error:.6g} exceeds {max_error:.6g}")
    save_adapter(output, base, module, b, a)
    end = time.perf_counter()
    return {"module": module, "rank": a.shape[0], "ridge": float(ridge), "shield_reused": cached is not None,
            "edit_positions": k1.shape[1], "protected_positions": k0.shape[1], "protected_rank": shield.rank,
            "residual_relative_error": fit_error, "protected_layer_relative_drift": drift,
            "worst_protected_position_relative_drift": worst, "checkpoint_readback": True,
            "seconds": {"shield": ready - start, "solve": solved - ready, "check_and_export": end - solved,
                        "total": end - start}}


def toy_captures():
    """Two protected axes and two independent edits, with a known exact solution."""
    k0 = np.eye(4, dtype=np.float32)[:, :2]
    k1 = k0 + np.eye(4, dtype=np.float32)[:, 2:]
    return {"k0": k0, "v0": np.diag([4., 1.]), "k1": k1, "residuals": np.diag([1., 4.])}


def read_captures(path, *, protection_only=False):
    """Read trusted local activations only. Never deserialize Python objects."""
    data = np.load(path, allow_pickle=False)
    if not isinstance(data, np.lib.npyio.NpzFile):
        raise ValueError("expected an NPZ archive of layer captures")
    with data:
        protected = {"k0", "v0"}
        required = protected | {"k1", "residuals"}
        names = set(data.files)
        complete = required <= names <= required | {"weights"}
        if len(names) != len(data.files) or not (complete or (protection_only and names == protected)):
            if protection_only:
                raise ValueError("expected k0 and v0 or a complete capture archive")
            raise ValueError("expected k0, v0, k1, residuals and optional weights")
        return {key: data[key] for key in (protected if protection_only else names)}


def _export(args: argparse.Namespace) -> dict:
    if args.captures:
        if not (args.base and args.module):
            raise ValueError("--captures requires --base and --module")
        data = read_captures(args.captures, protection_only=args.prepare_shield is not None)
        scope = "local layer captures only"
        base, module = args.base, args.module
        ridge = 0.01
    else:
        if args.base is not None or args.module is not None:
            raise ValueError("provide --captures to specify a base model and module")
        data = toy_captures()
        scope = "synthetic 4-input, 2-output layer only"
        base, module = "synthetic-linear-4x2", "model.layers.0.mlp.down_proj"
        ridge = 0.0
    if args.prepare_shield:
        shield = Shield.prepare(args.prepare_shield, base, module, k0=data["k0"], v0=data["v0"])
        return {"scope": scope, "shield": str(args.prepare_shield), "base": base, "module": module,
                "protected_rank": shield.rank, "protected_positions": data["k0"].shape[1]}
    result = compile_adapter(args.export, base, module, **data, rank=args.rank if args.rank is not None else 16,
                             ridge=args.ridge if args.ridge is not None else ridge,
                             shield_path=args.shield,
                             max_error=args.max_error if args.max_error is not None else 0.01)
    return {"scope": scope, "output": str(args.export), "base": base, **result}


def add_export_options(parser: argparse.ArgumentParser, *, required: bool = False) -> None:
    checkpoint = parser.add_argument_group("prepare a shield or export a checked PEFT checkpoint")
    action = checkpoint.add_mutually_exclusive_group(required=required)
    action.add_argument("--export", type=Path, help="new directory, defaults to a 4x2 toy example")
    action.add_argument("--prepare-shield", type=Path, help="new local basis file, only k0 and v0 required")
    checkpoint.add_argument("--shield", type=Path, help="validate and reuse a prepared basis during export")
    checkpoint.add_argument("--captures", type=Path, help="trusted NPZ with k0, v0, k1, residuals, optional weights")
    checkpoint.add_argument("--base", help="exact model name or path, written as metadata only")
    checkpoint.add_argument("--module", help="full path of the edited linear module")
    checkpoint.add_argument("--rank", type=int, help="maximum LoRA rank (default 16)")
    checkpoint.add_argument("--ridge", type=float, help="regularization (default 0 for toy, 0.01 otherwise)")
    checkpoint.add_argument("--max-error", type=float, help="maximum relative residual error (default 0.01)")


def run_export(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    if not args.export and any(v is not None for v in (args.shield, args.rank, args.ridge, args.max_error)):
        parser.error("--shield and solver options require --export")
    try:
        result = _export(args)
    except NoEdit as exc:
        print(f"no adapter produced ({exc})", file=sys.stderr)
        return 4
    except ImportError as exc:
        parser.error(f"{exc}. " + install_hint("nullspace"))
    except (ValueError, OSError, EOFError, zipfile.BadZipFile, np.linalg.LinAlgError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, allow_nan=False))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m graft.nullspace",
                                     description="Export an offline CPU adapter or prepare a protected basis.")
    add_export_options(parser, required=True)
    return run_export(parser, parser.parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
