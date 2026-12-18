"""How to add an optional extra (train, sign, modal) to the graft that is running.

graft-sh is not on PyPI. The extras come from the release wheel of the installed version, so the hint names that
wheel by URL, for the Python that runs graft now. The installer (install.sh) takes GRAFT_EXTRAS instead.
"""
from __future__ import annotations

import sys

from graft import __version__

REPOSITORY = "https://github.com/Csabesz1130/graft.sh"
INSTALLER = "https://raw.githubusercontent.com/Csabesz1130/graft.sh/main/install.sh"


def wheel_url(version: str = __version__) -> str:
    """The wheel a release attaches; release.yml builds it from the tag v<version>."""
    return f"{REPOSITORY}/releases/download/v{version}/graft_sh-{version}-py3-none-any.whl"


def install_hint(extra: str) -> str:
    """A command that adds `extra` to this graft, and the installer's way of doing the same."""
    spec = f"graft-sh[{extra}] @ {wheel_url()}"
    return (f"{sys.executable} -m pip install '{spec}' (if install.sh installed graft: "
            f"curl -fsSL {INSTALLER} | GRAFT_EXTRAS={extra} bash; from a checkout: pip install '.[{extra}]')")
