#!/usr/bin/env bash
# Installs the graft command.
#
# pip and pipx use the release URL's #sha256 fragment. For uv we verify the downloaded file first.
# GRAFT_REF=main (or another branch, tag or commit) installs from source. This needs Git and skips the
# release digest check.
# GRAFT_EXTRAS adds optional packages: product (Studio, payments and the policy tools), train (torch, transformers and
# peft for the built-in trainer), sign, modal, or a list such as train,sign.
# Where it installs: with uv or pipx when one of them is on PATH. Otherwise into an active virtual environment
# ($VIRTUAL_ENV), or else into a virtual environment of its own, $GRAFT_HOME (default ~/.local/share/graft/venv),
# with the graft command linked into ~/.local/bin. It never installs into the system Python.
set -euo pipefail

# The release this installer installs by default. Change both together, from the release's SHA256SUMS.
RELEASE=v0.10.0
SHA256=ee95b4cb63f4e995b33e46b17589f7925213bab9c1291ee6dbd3dd208d8ba1df

die() { echo "error: $*" >&2; exit 1; }

REF="${GRAFT_REF:-$RELEASE}"
EXTRAS="${GRAFT_EXTRAS:-}"
case "$EXTRAS" in
  *[!a-z,]*) die "GRAFT_EXTRAS is a comma-separated list such as train,sign,modal; got '$EXTRAS'" ;;
esac

if [ "$REF" = "$RELEASE" ]; then
  SOURCE="https://github.com/Csabesz1130/graft.sh/releases/download/${RELEASE}/graft_sh-${RELEASE#v}-py3-none-any.whl#sha256=${SHA256}"
  echo "installing graft ${RELEASE} from its release wheel (sha256 ${SHA256})"
else
  command -v git >/dev/null 2>&1 \
    || die "GRAFT_REF=${REF} installs from source and needs Git. Leave GRAFT_REF unset for the ${RELEASE} wheel."
  SOURCE="git+https://github.com/Csabesz1130/graft.sh@${REF}"
  echo "installing graft from ${REF} (source; not hash-checked)"
fi
SPEC="graft-sh${EXTRAS:+[$EXTRAS]} @ ${SOURCE}"

new_enough() { "$1" -c 'import sys; sys.exit(sys.version_info < (3, 11))' >/dev/null 2>&1; }

find_python() {  # prints the first Python 3.11 or newer: $GRAFT_PYTHON, then python3.14 ... python3
  if [ -n "${GRAFT_PYTHON:-}" ]; then
    command -v "$GRAFT_PYTHON" >/dev/null 2>&1 && new_enough "$GRAFT_PYTHON" && { command -v "$GRAFT_PYTHON"; return 0; }
    return 1
  fi
  for candidate in python3.14 python3.13 python3.12 python3.11 python3; do
    if command -v "$candidate" >/dev/null 2>&1 && new_enough "$candidate"; then
      command -v "$candidate"
      return 0
    fi
  done
  return 1
}

no_python() {
  local found=none
  if command -v python3 >/dev/null 2>&1; then found="$(python3 --version 2>&1 || true)"; fi
  die "graft needs Python 3.11 or newer; python3 here is: ${found}. Install a newer Python (or set GRAFT_PYTHON to one), or install uv (https://docs.astral.sh/uv/), which can fetch one, then run this again."
}

BIN="${HOME}/.local/bin"
if command -v uv >/dev/null 2>&1; then
  if [ "$REF" = "$RELEASE" ]; then
    # uv tool install 0.13.8 accepts an incorrect #sha256. Only give it bytes we verified.
    (
      # Use an absolute, URL-safe path even when TMPDIR contains a fragment or query.
      tmp=$(mktemp -d /tmp/graft.XXXXXXXXXX)
      trap 'rm -rf -- "$tmp"' EXIT
      file="graft_sh-${RELEASE#v}-py3-none-any.whl"
      curl -q -fsSL --proto '=https' "${SOURCE%#*}" > "$tmp/$file"
      if command -v sha256sum >/dev/null 2>&1; then
        actual=$(sha256sum < "$tmp/$file")
      elif command -v shasum >/dev/null 2>&1; then
        actual=$(shasum -a 256 < "$tmp/$file")
      else
        die "install sha256sum or shasum to verify the wheel before using uv"
      fi
      [ "${actual%% *}" = "$SHA256" ] || die "SHA-256 mismatch for $file"
      uv tool install --force --python ">=3.11" "graft-sh${EXTRAS:+[$EXTRAS]} @ file://$tmp/$file"
    )
  else
    uv tool install --force --python ">=3.11" "${SPEC}"
  fi
elif command -v pipx >/dev/null 2>&1; then
  PY="$(find_python)" || no_python
  pipx install --force --python "${PY}" "${SPEC}"
elif [ -n "${VIRTUAL_ENV:-}" ]; then
  PY="${VIRTUAL_ENV}/bin/python"
  new_enough "$PY" || die "the active virtual environment ${VIRTUAL_ENV} has $("$PY" --version 2>&1 || echo 'no python'); graft needs Python 3.11 or newer"
  "$PY" -m pip install --upgrade "${SPEC}"
else
  PY="$(find_python)" || no_python
  VENV="${GRAFT_HOME:-${XDG_DATA_HOME:-$HOME/.local/share}/graft/venv}"
  if ! "${VENV}/bin/python" -m pip --version >/dev/null 2>&1; then
    # No venv yet, or a half-made one: on Debian and Ubuntu without python3-venv, `python3 -m venv` writes
    # bin/python and then fails at ensurepip. A venv (it has pyvenv.cfg) without pip is made again from scratch.
    CLEAR=""
    if [ -e "${VENV}/pyvenv.cfg" ]; then CLEAR="--clear"; fi
    mkdir -p "$(dirname "${VENV}")"
    "$PY" -m venv ${CLEAR} "${VENV}" \
      || die "could not create a virtual environment at ${VENV} with ${PY}. On Debian and Ubuntu install the venv package for that Python (sudo apt install python3-venv), or install uv or pipx, then run this again."
  fi
  "${VENV}/bin/python" -m pip install --upgrade "${SPEC}"
  mkdir -p "${BIN}"
  ln -sf "${VENV}/bin/graft" "${BIN}/graft"
  echo "installed into ${VENV}; linked ${BIN}/graft"
fi

if command -v graft >/dev/null 2>&1; then
  actual_version=$(graft --version)
  if [ "$REF" = "$RELEASE" ] && [ "$actual_version" != "graft ${RELEASE#v}" ]; then
    die "$(command -v graft) reports '$actual_version', expected graft ${RELEASE#v}. Check your PATH."
  fi
  echo "$actual_version"
else
  echo "installed. Add ~/.local/bin to your PATH to run it: export PATH=\"\$HOME/.local/bin:\$PATH\""
fi
