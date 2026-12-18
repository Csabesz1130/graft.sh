"""How to add an optional extra (train, sign, modal) to the graft that is running.

graft-sh is not on PyPI. The extras come from the release wheel of the installed version, so the hint names that
wheel by URL, for the Python that runs graft now. The installer (install.sh) takes GRAFT_EXTRAS instead; the hint
passes GRAFT_REF=v<this version>, because the installer's own pinned release may be an older one, and installing
that would replace this graft with it.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

from graft import __version__

REPOSITORY = "https://github.com/Csabesz1130/graft.sh"
INSTALLER = "https://raw.githubusercontent.com/Csabesz1130/graft.sh/main/install.sh"


def wheel_url(version: str = __version__) -> str:
    """The wheel a release attaches; release.yml builds it from the tag v<version>."""
    return f"{REPOSITORY}/releases/download/v{version}/graft_sh-{version}-py3-none-any.whl"


def _add_command(spec: str) -> str:
    """The command that adds `spec` to the environment graft runs in. A `uv tool` environment (install.sh's first
    choice) has no pip: uv itself re-installs the tool there."""
    if (Path(sys.prefix) / "uv-receipt.toml").exists():
        return f"uv tool install --force --python '>=3.11' '{spec}'"
    if importlib.util.find_spec("pip") is None:
        return f"uv pip install --python {sys.executable} '{spec}'"
    return f"{sys.executable} -m pip install '{spec}'"


def install_hint(extra: str) -> str:
    """A command that adds `extra` to this graft, and the installer's way of doing the same."""
    if ".dev" in __version__:
        command = _add_command(f".[{extra}]")
        return f"from the matching Graft checkout, run {command} to add graft-sh[{extra}]"
    spec = f"graft-sh[{extra}] @ {wheel_url(__version__)}"
    return (f"{_add_command(spec)} (if install.sh installed graft: "
            f"curl -fsSL {INSTALLER} | GRAFT_REF=v{__version__} GRAFT_EXTRAS={extra} bash; "
            f"from a checkout: pip install '.[{extra}]')")
