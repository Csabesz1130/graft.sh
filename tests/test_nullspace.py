"""Deterministic small matrices with known solutions, no model or network."""
import contextlib
import hashlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

if importlib.util.find_spec("numpy"):
    import numpy as np

    from graft.nullspace import NoEdit, Shield


@unittest.skipUnless(importlib.util.find_spec("numpy"), "needs numpy")
class Algebra(unittest.TestCase):
    def setUp(self):
        self.rng = np.random.default_rng(42)
        self.preserve = self.rng.normal(size=(11, 3))
        self.shield = Shield(np.column_stack([self.preserve, self.preserve[:, 0]]))
        self.k = self.rng.normal(size=(11, 5))
        self.y = self.rng.normal(size=(6, 5))

    def test_full_rank_matches_dense_weighted_ridge(self):
        w = np.arange(1, 6)
        b, a = self.shield.solve(self.k, self.y, weights=w, ridge=0.25)
        x = self.shield.project(self.k)
        dense = np.linalg.solve((x * w) @ x.T + 0.25 * np.eye(11), (x * w) @ self.y.T).T
        self.assertEqual(self.shield.rank, 3)
        self.assertEqual(a.shape, (5, 11))
        np.testing.assert_allclose(b @ a, dense, atol=1e-13)
        np.testing.assert_allclose(a @ self.preserve, 0, atol=1e-13)

    def test_zero_ridge_is_the_minimum_norm_solution_for_repeated_inputs(self):
        k = np.column_stack([self.k[:, :4], self.k[:, 0]])
        b, a = self.shield.solve(k, self.y, ridge=0)
        expected = self.y @ np.linalg.pinv(self.shield.project(k))
        np.testing.assert_allclose(b @ a, expected, atol=1e-13)
        np.testing.assert_allclose(a @ self.preserve, 0, atol=1e-13)
        self.assertGreater(np.linalg.norm(b @ (a @ k) - self.y), 0.1)

    def test_exact_observed_span_does_not_protect_unseen_directions(self):
        shield = Shield(np.eye(4)[:, :2])
        keys = np.vstack([np.eye(2), np.eye(2)])
        b, a = shield.solve(keys, np.diag([1., 4.]), ridge=0, rank=2)
        expected = np.array([[0., 0., 1., 0.], [0., 0., 0., 4.]])
        np.testing.assert_allclose(b @ a, expected, atol=1e-14)
        np.testing.assert_allclose(b @ (a @ [0., 0., 0., 1.]), [0., 4.], atol=1e-14)

    def test_rank_constraint_minimizes_fit_loss_instead_of_weight_error(self):
        shield = Shield(np.eye(3)[:, 2:])
        k = np.diag([10., 1., 0.])[:, :2]
        y = np.diag([3., 1.])
        b, a = shield.solve(k, y, rank=1, ridge=1)
        # Truncating the unconstrained weight SVD keeps 1/2, but the first column
        # accounts for more of the objective. The optimal rank-one fit keeps 30/101.
        np.testing.assert_allclose(b @ a, [[30/101, 0, 0], [0, 0, 0]], atol=1e-13)

    def test_columns_can_be_repeated_and_outnumber_input_or_output_features(self):
        k = np.tile(self.k, 4)
        b, a = self.shield.solve(k, np.tile(self.y[:2], 4), ridge=0.04)
        b0, a0 = self.shield.solve(self.k, self.y[:2], ridge=0.01)
        self.assertEqual(a.shape, (2, 11))
        np.testing.assert_allclose(b @ a, b0 @ a0, atol=1e-13)

    def test_rank_limit_and_unseen_drift(self):
        # 32 linearly independent edits. The best rank-16 approximation misses half the energy.
        shield = Shield(np.eye(33)[:, 32:])
        k = np.eye(33)[:, :32]
        for rank, expected in ((16, np.sqrt(0.5)), (32, 0.0)):
            b, a = shield.solve(k, np.eye(32), rank=rank, ridge=1e-10)
            error = np.linalg.norm(b @ (a @ k) - np.eye(32)) / np.sqrt(32)
            self.assertAlmostEqual(error, expected, places=8)
            np.testing.assert_allclose(b @ (a @ shield.basis), 0, atol=1e-12)
            self.assertGreater(np.linalg.norm(b @ (a @ np.ones(33))), 1)

    def test_no_forced_low_variance_directions(self):
        for matrix in (np.eye(3), np.diag([1., 1., 1e-9]), np.zeros((3, 2))):
            with self.assertRaises(NoEdit):
                Shield(matrix)
        with self.assertRaises(NoEdit):
            self.shield.solve(self.preserve, self.y[:, :3])
        with self.assertRaises(NoEdit):
            self.shield.solve(self.k, self.y * 0)

    def test_random_shift_fixture_and_unseen_inputs_in_the_same_population(self):
        from scripts.nullspace_lora_cpu import fixture, proposed_projector, proposed_solve
        w, k0, k, v, unseen = fixture(128, 62)
        shield, p = Shield(k0), proposed_projector(k0)
        y = v - w @ k
        for rank in (16, 32):
            for b, a in (proposed_solve(k, y, p, rank, 1e-3), shield.solve(k, y, rank=rank, ridge=1e-3)):
                b, a = b.astype(np.float32), a.astype(np.float32)
                error = np.linalg.norm(w @ k + b @ (a @ k) - v) / np.linalg.norm(v)
                self.assertLess(np.linalg.norm(b @ (a @ k0)) / np.linalg.norm(w @ k0), 1e-3)
                self.assertGreater(np.linalg.norm(b @ (a @ unseen)) / np.linalg.norm(w @ unseen), 0.1)
                if rank == 16:
                    self.assertGreater(error, 0.5)
                else:
                    self.assertLess(error, 0.01)

    def test_reject_invalid_inputs(self):
        for kwargs in ({"rank": 0}, {"rank": 2.5}, {"ridge": np.nan}, {"ridge": -1}, {"ridge": True},
                       {"ridge": [0.1]}, {"weights": [1]}, {"weights": [1, 1, 0, 1, 1]}, {"weights": [1j] * 5}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.shield.solve(self.k, self.y, **kwargs)
        for k in (self.k.ravel(), self.k[:, :4], self.k[:3], self.k * np.nan, self.k[:, :0]):
            with self.assertRaises(ValueError):
                self.shield.solve(k, self.y)
        with self.assertRaises(ValueError):
            self.shield.project(self.k[:, 0])


@unittest.skipUnless(importlib.util.find_spec("numpy"), "needs numpy")
class Residuals(unittest.TestCase):
    def test_margin_against_all_competitors_and_no_change_if_already_ahead(self):
        from graft.nullspace import token_shifts
        head = np.array([[1., 0.], [0., 1.], [0.7, 0.7]])
        norm = np.array([1.5, 1.])
        hidden = np.array([[0., 3.], [4., 0.]])
        shifts = token_shifts(hidden, norm, head, np.array([0, 0]), 0.2, 1e-6)
        np.testing.assert_array_equal(shifts[1], 0)
        scores = ((hidden + shifts) * norm) @ head.T
        self.assertAlmostEqual(scores[0, 0] - max(scores[0, 1:]), 0.2 * np.sqrt(4.5 + 1e-6))

    def test_tied_readouts_cannot_separate(self):
        from graft.nullspace import token_shifts
        with self.assertRaises(NoEdit):
            token_shifts(np.ones((1, 2)), np.ones(2), np.ones((2, 2)), np.array([0]), 1, 1e-6)

    def test_token_bounds_and_shapes(self):
        from graft.nullspace import token_shifts
        for labels in ([-1], [2], [0, 1], [0.5], [[1]]):
            with self.subTest(labels=labels), self.assertRaises(ValueError):
                token_shifts(np.ones((1, 2)), np.ones(2), np.eye(2), labels, 1, 1e-6)
        with self.assertRaises(ValueError):
            token_shifts(np.ones((1, 2)), np.ones(1), np.eye(2), [0], 1, 1e-6)

    @unittest.skipUnless(importlib.util.find_spec("safetensors"), "needs safetensors")
    def test_checkpoint_roundtrip(self):
        from safetensors.numpy import load_file

        from graft.nullspace import save_adapter
        name = "model.layers.2.mlp.down_proj"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "adapter"
            a, b = np.eye(2, 3), np.eye(4, 2)
            save_adapter(path, "example", name, b, a)
            with self.assertRaises(FileExistsError):
                save_adapter(path, "example", name, b, a)
            cfg = json.loads((path / "adapter_config.json").read_text())
            self.assertEqual(cfg["target_modules"], [name])
            self.assertEqual(cfg["r"], cfg["lora_alpha"])
            tensors = load_file(path / "adapter_model.safetensors")
            prefix = f"base_model.model.{name}."
            self.assertEqual(set(tensors), {prefix + f"lora_{part}.weight" for part in "AB"})
            np.testing.assert_array_equal(tensors[prefix + "lora_B.weight"] @ tensors[prefix + "lora_A.weight"], b @ a)


@unittest.skipUnless(all(importlib.util.find_spec(p) for p in ("numpy", "safetensors")), "needs nullspace extra")
class ShieldCache(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "basis.safetensors"
        self.args = {"base": "model-revision-1", "module": "model.layers.0.mlp.down_proj",
                     "k0": np.array([[1., 0., 1.], [0., 2., 2.], [0., 0., 0.], [0., 0., 0.]]),
                     "v0": np.array([[4., 0., 4.], [0., 1., 1.]])}

    def test_reload_skips_svd_and_matches_known_projector(self):
        prepared = Shield.prepare(self.path, **self.args)
        self.assertEqual(prepared.basis.shape, (4, 2))
        with self.assertRaises(FileExistsError):
            Shield.prepare(self.path, **self.args)
        self.args["k0"] = np.asfortranarray(self.args["k0"])
        with patch("numpy.linalg.svd", side_effect=AssertionError("unexpected SVD")):
            loaded = Shield.load(self.path, **self.args)
        np.testing.assert_array_equal(loaded.basis, prepared.basis)
        np.testing.assert_allclose(loaded.project(np.eye(4)), np.diag([0., 0., 1., 1.]), atol=1e-14)

    def test_reject_stale_capture_dtype_contents_model_and_module(self):
        Shield.prepare(self.path, **self.args)
        for key, value in (("base", "model-revision-2"), ("module", "model.layers.1.mlp.down_proj"),
                           ("k0", self.args["k0"].astype(np.float32)), ("v0", self.args["v0"][:, ::-1]),
                           ("k0", np.nextafter(self.args["k0"], 1.)), ("v0", np.nextafter(self.args["v0"], 1.))):
            with self.subTest(field=key), self.assertRaisesRegex(ValueError, "mismatch"):
                Shield.load(self.path, **{**self.args, key: value})

    def test_reject_bad_shape_metadata_integrity_and_geometry(self):
        from safetensors import safe_open
        from safetensors.numpy import save_file

        Shield.prepare(self.path, **self.args)
        with safe_open(str(self.path), framework="np") as archive:
            metadata = archive.metadata()
        bad = self.path.with_name("bad.safetensors")
        bad.write_bytes(b"truncated")
        with self.assertRaisesRegex(ValueError, "invalid shield"):
            Shield.load(bad, **self.args)
        for basis, reason in ((np.eye(3), "dimensions"), (np.ones((4, 1)) * np.nan, "finite"),
                              (np.eye(4)[:, 2:], "mismatch"), (2 * np.eye(4)[:, :2], "orthonormal"),
                              (np.eye(4)[:, 2:], "cover"), (np.eye(4)[:, :3], "unobserved")):
            basis = np.ascontiguousarray(basis)
            info = metadata.copy()
            if reason in ("orthonormal", "cover", "unobserved"):
                # Even a rewritten checksum cannot make an invalid basis pass the numerical tests.
                header = f"{basis.dtype.str}:{basis.shape}:".encode("ascii")
                info["basis_sha256"] = hashlib.sha256(header + basis.tobytes()).hexdigest()
            save_file({"basis": basis}, str(bad), metadata=info)
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                Shield.load(bad, **self.args)

    def test_invalid_protection_data_cannot_leave_a_cache(self):
        for fields in ({"v0": np.ones((3, 5))}, {"k0": np.eye(3)}, {"base": ""}, {"module": ".invalid"}):
            with self.assertRaises(ValueError):
                Shield.prepare(self.path, **{**self.args, **fields})
            self.assertFalse(self.path.exists())


@unittest.skipUnless(all(importlib.util.find_spec(p) for p in ("numpy", "safetensors")), "needs nullspace extra")
class Checkpoint(unittest.TestCase):
    """Test the export boundary with hand-derived factors, independent of the solver."""

    def setUp(self):
        from scripts.nullspace_lora_cpu import toy_captures
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "adapter"
        self.b = np.diag([1., 2.])
        self.a = np.column_stack([np.zeros((2, 2)), self.b])
        self.data = toy_captures()
        self.module = "model.layers.0.mlp.down_proj"

    def test_reject_bad_config_or_factors_without_writing(self):
        from graft.nullspace import save_adapter
        for base, module, b, a in (
            ("", self.module, self.b, self.a), ("a", "foo..bar", self.b, self.a),
            ("a", self.module, self.b[:0], self.a), ("a", self.module, self.b, self.a[:1]),
            ("a", self.module, self.b * np.nan, self.a), ("a", self.module, self.b * 1e100, self.a),
            ("a", self.module, self.b, self.a * 1e-70), ("a", self.module, self.b, self.a * 1j),
        ):
            with self.assertRaises(ValueError):
                save_adapter(self.path, base, module, b, a)
            self.assertFalse(self.path.exists())

    def test_failed_readback_leaves_no_checkpoint_or_staging_files(self):
        from graft.nullspace import save_adapter
        with patch("safetensors.safe_open"), self.assertRaisesRegex(OSError, "metadata"):
            save_adapter(self.path, "a", self.module, self.b, self.a)
        self.assertEqual(list(self.path.parent.iterdir()), [])

    def test_installed_matrix_cli_can_prepare_and_reuse_a_shield(self):
        from graft.nullspace import main

        cache = self.path.parent / "basis.safetensors"
        with contextlib.redirect_stdout(io.StringIO()) as first:
            self.assertEqual(main(["--prepare-shield", str(cache)]), 0)
        self.assertEqual(json.loads(first.getvalue())["protected_rank"], 2)
        with contextlib.redirect_stdout(io.StringIO()) as second:
            self.assertEqual(main(["--export", str(self.path), "--shield", str(cache)]), 0)
        report = json.loads(second.getvalue())
        self.assertTrue(report["shield_reused"])
        self.assertTrue(report["checkpoint_readback"])
        self.assertEqual(report["residual_relative_error"], 0)

    def test_capture_cli_and_fp32_readback(self):
        from safetensors.numpy import load_file

        from scripts.nullspace_lora_cpu import main
        source = self.path.parent / "captures.npz"
        cache = self.path.parent / "shield.safetensors"
        np.savez(source, k0=self.data["k0"], v0=self.data["v0"])
        common = ["--captures", str(source), "--base", "a", "--module", self.module]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main([*common, "--prepare-shield", str(cache)]), 0)
        np.savez(source, **self.data, weights=[1., 2.])
        stdout = io.StringIO()
        with (patch.object(Shield, "solve", return_value=(self.b, self.a)) as solve, contextlib.redirect_stdout(stdout),
              patch("numpy.linalg.svd", side_effect=AssertionError("unexpected SVD"))):
            code = main([*common, "--shield", str(cache), "--export", str(self.path),
                         "--ridge", "0", "--rank", "2", "--max-error", "0"])
        self.assertEqual(code, 0)
        np.testing.assert_array_equal(solve.call_args.kwargs["weights"], [1., 2.])
        self.assertEqual(solve.call_args.kwargs["ridge"], 0)
        report = json.loads(stdout.getvalue())
        self.assertTrue(report["shield_reused"])
        self.assertTrue(report["checkpoint_readback"])
        for field in ("protected_layer_relative_drift", "worst_protected_position_relative_drift",
                      "residual_relative_error"):
            self.assertEqual(report[field], 0)
        tensors = load_file(self.path / "adapter_model.safetensors")
        a, b = [tensors[f"base_model.model.{self.module}.lora_{v}.weight"] for v in "AB"]
        np.testing.assert_array_equal(b @ (a @ self.data["k1"]), self.data["residuals"])
        np.testing.assert_array_equal(b @ (a @ self.data["k0"]), 0)
        np.testing.assert_array_equal(b @ (a @ [0., 0., 0., 1.]), [0., 4.])

    def test_per_position_drift_cannot_hide_behind_large_norms(self):
        from graft.nullspace import compile_adapter
        self.a[0, 0] = 1e-4
        for scale in (0., 1.):
            self.data["v0"] = np.diag([scale, 1e6])
            if scale:
                cache = self.path.parent / "basis"
                Shield.prepare(cache, "a", self.module, k0=self.data["k0"], v0=self.data["v0"])
                self.data["shield_path"] = cache
            with patch.object(Shield, "solve", return_value=(self.b, self.a)), self.assertRaisesRegex(NoEdit, "drift"):
                compile_adapter(self.path, "a", self.module, **self.data)
            self.assertFalse(self.path.exists())

    def test_poor_fit_returns_no_edit_without_export(self):
        from scripts.nullspace_lora_cpu import main
        stderr = io.StringIO()
        factors = self.b[:, :1], self.a[:1]
        with patch.object(Shield, "solve", return_value=factors), contextlib.redirect_stderr(stderr):
            self.assertEqual(main(["--export", str(self.path), "--rank", "1"]), 4)
        self.assertIn("relative residual error", stderr.getvalue())
        self.assertFalse(self.path.exists())

    def test_reject_malformed_or_pickled_captures(self):
        from scripts.nullspace_lora_cpu import read_captures
        source = self.path.parent / "captures.npz"
        for data in ({"k0": self.data["k0"]}, dict(self.data, v0=np.array([None], dtype=object))):
            np.savez(source, **data)
            with self.assertRaises(ValueError):
                read_captures(source)
