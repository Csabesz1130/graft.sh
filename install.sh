#!/usr/bin/env bash
# Install main from source with Git, or the pinned release wheel on a machine without Git.
# GRAFT_REF picks a branch or tag. GRAFT_EXTRAS=train also installs torch, transformers and peft for the built-in trainer.
set -euo pipefail
REF="${GRAFT_REF:-main}"
EXTRAS="${GRAFT_EXTRAS:-}"
die() { echo "error: $*" >&2; exit 1; }
RELEASE=v0.9.1
if [ -z "${GRAFT_REF:-}" ] && ! command -v git >/dev/null; then
  echo "Git unavailable. Using the published wheel for ${RELEASE}."
  REF=$RELEASE
fi
if [ "$REF" = "$RELEASE" ]; then
  SHA=67b41a870c1015e5b49f1a64a8f3b22895ed254b769f2171641dc3b3fc10cd42
  SOURCE="https://github.com/Csabesz1130/graft.sh/releases/download/$REF/graft_sh-${REF#v}-py3-none-any.whl#sha256=$SHA"
else
  command -v git >/dev/null || die "Git is required for $REF. Use GRAFT_REF=$RELEASE for the published wheel."
  SOURCE="git+https://github.com/csabesz1130/graft.sh@${REF}"
fi
SPEC="graft-sh${EXTRAS:+[$EXTRAS]} @ ${SOURCE}"
echo "installing graft from ${REF} ..."
if command -v uv >/dev/null; then
  uv tool install --force --python ">=3.11" "${SPEC}"
elif command -v pipx >/dev/null; then
  pipx install --force "${SPEC}"
else
  PY="$(command -v python3 || true)"
  [ -n "${PY}" ] || die "python 3.11 or newer is required"
  "${PY}" -c 'import sys; sys.exit(sys.version_info < (3, 11))' || die "python 3.11 or newer is required, found $("${PY}" --version)"
  if [ -n "${VIRTUAL_ENV:-}" ]; then
    "${PY}" -m pip install --upgrade "${SPEC}"
  else
    "${PY}" -m pip install --user --upgrade "${SPEC}"
  fi
fi
if command -v graft >/dev/null; then
  graft --version
else
  echo "installed. add ~/.local/bin to your PATH to run it: export PATH=\"\$HOME/.local/bin:\$PATH\""
fi
