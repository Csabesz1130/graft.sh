"""Fingerprint local evaluation code without importing the project or contacting a model."""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict
from pathlib import Path
from typing import Any

from graft.config import ConfigError, Project
from graft.genome import Genome, digest, load_suite

FORMAT = "graft-harness/1"
PACKAGE = Path(__file__).parent


def config_digest(project: Project) -> str:
    """Bind the loaded file per invocation. In-memory projects have only the parsed settings."""
    return project.config_sha256 or digest(project.raw)


def holdout(genome: Genome) -> dict[str, Any]:
    # Hash a multiset of the actual episode contents, independent of aliases, order or case IDs.
    cases = sorted(digest(asdict(c.episode)) for c in genome.cases if c.split == "holdout" and c.episode)
    return {"episodes": len(cases), "split_sha256": digest(cases)}


def _sha(path: Path) -> str:
    try:
        if not path.is_file():
            raise ConfigError(f"missing harness file: {path}")
        with path.open("rb") as source:
            return hashlib.file_digest(source, "sha256").hexdigest()
    except OSError as err:
        raise ConfigError(f"cannot fingerprint harness file {path}: {err}") from err


def _command(root: Path, argv: list[str]) -> dict[str, Any]:
    # Do not publish literal arguments, environment variables or absolute local paths.
    scripts = {}
    for i, arg in enumerate(argv):
        if not isinstance(arg, str) or arg.startswith("-") or len(arg) > 1024:
            continue
        path = root / arg
        if path.suffix not in {".py", ".sh", ".js", ".cjs", ".mjs", ".rb", ".ts"} and not (
                i == 0 and not Path(arg).is_absolute()):
            continue
        try:
            if path.is_file():
                scripts[str(i)] = _sha(path)
        except OSError as err:
            raise ConfigError(f"cannot inspect command argument {i} for a wrapper: {err}") from err
    return {"argv_sha256": digest(argv), "scripts": scripts}


def _verifiers(spec: Any):
    if isinstance(spec, list):
        for item in spec:
            yield from _verifiers(item)
    elif isinstance(spec, dict):
        if spec.get("type") == "command":
            if isinstance(spec.get("argv"), list):
                yield spec["argv"]
        elif "of" in spec:
            yield from _verifiers(spec["of"])


def snapshot(project: Project, genome: Genome, state: dict[str, Any]) -> dict[str, Any]:
    """Include source bytes, effective sandbox class names and explicitly declared helper files."""
    core = {p.relative_to(PACKAGE).as_posix(): _sha(p) for p in sorted(PACKAGE.rglob("*.py"))}
    default = project.raw.get("episodes", {}).get("sandbox") or "ledger"
    cases = list(genome.cases)
    suites = {}
    for name, spec in project.suites.items():
        path = project.root / str(spec["path"])
        # A normal suite conflict can be rechecked under new thresholds. Those belong to
        # config_digests. Suite data and verifier code must stay fixed across continuations.
        suites[digest(name)] = {"path": digest(spec["path"]), "file": _sha(path)}
        cases.extend(load_suite(path))
    specs = {c.episode.sandbox or default for c in cases if c.episode}
    if specs or state.get("preconditions"):
        specs.add(default)
    sandboxes = {}
    for sandbox in sorted(specs):
        filename, sep, _ = sandbox.partition(":")
        # Bind the class selector as well as file bytes. Built-ins are covered by core.
        sandboxes[digest(sandbox)] = _sha(project.root / filename) if sep else sandbox

    commands = {}
    for role in ("target", "source", "cascade"):
        model_name = state.get(role)
        if model_name and (argv := project.model(model_name).get("argv")):
            commands[role] = _command(project.root, argv)
    # Bind the templates before interpolation. The generated adapter is hashed separately.
    hook = state.get("options", {}).get("after_train", project.rebase.get("after_train"))
    for role, argv in (("trainer", project.trainer.get("command")), ("after_train", hook)):
        if argv:
            commands[role] = _command(project.root, argv)
    checks = {digest(argv): argv for c in cases for u in c.units for argv in _verifiers(u.verify)}
    for key, argv in checks.items():
        commands["verifier-" + key] = _command(project.root, argv)

    settings = project.raw.get("harness", {})
    if not isinstance(settings, dict):
        raise ConfigError("[harness] must be a table")
    helpers = settings.get("files", [])
    if not isinstance(helpers, list) or not all(isinstance(p, str) and p for p in helpers):
        raise ConfigError("[harness] files must be a list of paths")
    declared = {digest(p): _sha(project.root / p) for p in helpers}
    stamp = {"format": FORMAT, "core": core, "sandboxes": sandboxes, "commands": commands, "helpers": declared,
             "suites": suites}
    return {**stamp, "sha256": digest(stamp)}


def matches(stamp: Any, expected: str) -> bool:
    if not isinstance(stamp, dict) or stamp.get("format") != FORMAT or not re.fullmatch("[a-f0-9]{64}", expected):
        return False
    fields = {k: v for k, v in stamp.items() if k != "sha256"}
    return stamp.get("sha256") == expected == digest(fields)
