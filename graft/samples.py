"""Install offline examples in a new directory without overwriting user work."""

from __future__ import annotations

import shutil
import tomllib
from pathlib import Path


def _files():
    base = Path(__file__).resolve().parent.parent
    package = base / "graft_samples"
    if package.is_dir():
        # Use the wheel's own RECORD, even if a different distribution shares site-packages.
        from importlib.metadata import distribution

        paths = (Path(*p.parts[1:]) for p in distribution("graft-sh").files or ()
                 if p.parts[0] == "graft_samples" and "__pycache__" not in p.parts and p.suffix != ".pyc")
    else:
        package = base / "examples"
        with (base / "pyproject.toml").open("rb") as stream:
            patterns = tomllib.load(stream)["tool"]["setuptools"]["package-data"]["graft_samples"]
        paths = (f.relative_to(package) for pattern in patterns for f in package.glob(pattern))
    for relative in sorted(set(paths)):
        source = package / relative
        if not relative.parts or relative.is_absolute() or ".." in relative.parts or (
                not source.is_file() or source.resolve() != source):
            raise ValueError(f"invalid example path {relative}")
        yield source, relative


def unpack(destination: Path) -> int:
    files = list(_files())
    if not files:
        raise ValueError("the installed package contains no examples")
    destination.mkdir(mode=0o700, exist_ok=False)
    for source, relative in files:
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        with source.open("rb") as src, target.open("xb") as dst:
            shutil.copyfileobj(src, dst)
    return len(files)
