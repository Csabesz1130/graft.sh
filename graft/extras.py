"""How to add an optional extra (train, sign, modal, smt) to the graft that is running.

graft-sh is not on PyPI, so a message that names only "graft-sh[smt]" cannot be followed: every message about a
missing package calls install_hint. A development version has no release wheel; its hint installs from the checkout
graft runs from, or asks for one.

For a release the extras come from the release wheel of the installed version, so the hint names that
wheel by URL, for the Python that runs graft now. The installer (install.sh) takes GRAFT_EXTRAS instead; the hint
passes GRAFT_REF=v<this version>, because the installer's own pinned release may be an older one, and installing
that would replace this graft with it.
"""
from __future__ import annotations

import importlib.util
import shlex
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


def install_hint(*extras: str) -> str:
    """A command that adds these extras to this graft, and the installer's way of doing the same. Goes at the end of
    a message: "graft harden needs Z3: " + install_hint("smt", "policy")."""
    extra = ",".join(extras)
    if ".dev" in __version__:
        command = _add_command(f".[{extra}]")
        checkout = Path(__file__).resolve().parent.parent
        if (checkout / "pyproject.toml").is_file():
            return f"cd {shlex.quote(str(checkout))} && {command}   (adds graft-sh[{extra}])"
        return f"from the matching Graft checkout, run {command} to add graft-sh[{extra}]"
    spec = f"graft-sh[{extra}] @ {wheel_url(__version__)}"
    return (f"{_add_command(spec)} (if install.sh installed graft: "
            f"curl -fsSL {INSTALLER} | GRAFT_REF=v{__version__} GRAFT_EXTRAS={extra} bash; "
            f"from a checkout: pip install '.[{extra}]')")
