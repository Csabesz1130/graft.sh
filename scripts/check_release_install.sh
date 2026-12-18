#!/usr/bin/env bash
# A disposable, anonymous smoke test of the pinned release wheel and of both installers: the one tagged v0.9.1 and
# the one in this checkout. The release and its sha256 are read from this checkout's install.sh.
# Only the installer is mounted. No checkout, developer config or account data enters the container.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
release="$(sed -n 's/^RELEASE=//p' "$root/install.sh")"
hash="$(sed -n 's/^SHA256=//p' "$root/install.sh")"
[ -n "$release" ] && [ -n "$hash" ] || { echo "install.sh has no RELEASE or SHA256 line" >&2; exit 1; }
docker run --rm -i --cpus=1 --memory=384m --pids-limit=96 -e "release=$release" -e "hash=$hash" \
  -v "$root/install.sh:/candidate.sh:ro" python:3.11-slim bash -seu <<'CONTAINER'
export PATH="$HOME/.local/bin:$PATH" PIP_DISABLE_PIP_VERSION_CHECK=1 UV_NO_PROGRESS=1
wheel="https://github.com/Csabesz1130/graft.sh/releases/download/$release/graft_sh-${release#v}-py3-none-any.whl#sha256=$hash"
python -V
python - <<'PY'
from urllib.request import urlretrieve
urlretrieve("https://raw.githubusercontent.com/Csabesz1130/graft.sh/v0.9.1/install.sh", "/tagged.sh")
PY
echo 'f97c08a518e8ba37105a9593c5dbc6bd03b3748868e64227ead24b112cb3786b  /tagged.sh' | sha256sum -c -
# The tagged installer checks out the full repository if Git is available.
# Exercise its no-Git path only. Never fetch the episode tree.
if command -v git; then echo 'Expected a minimal image without git' >&2; exit 1; fi
if bash /tagged.sh >/tmp/no-git 2>&1; then echo 'Unexpected success' >&2; exit 1; fi
grep -F 'git is required' /tmp/no-git
check_graft() {
  test "$("$1" --version)" = "graft ${release#v}"
  "$1" --help >/dev/null
  echo "PASS: $1"
}
# The documented commands: a virtual environment, then the pinned wheel.
python -m venv /tmp/wheel
/tmp/wheel/bin/python -m pip install -q --no-deps "$wheel"
check_graft /tmp/wheel/bin/graft
# A wrong hash is refused.
if /tmp/wheel/bin/python -m pip install -q --no-deps --force-reinstall "${wheel%=*}=$(printf '0%.0s' $(seq 64))"; then
  echo 'pip accepted a wrong hash' >&2; exit 1
fi
# The candidate with no uv, pipx or Git, on a Python marked externally managed (PEP 668), as on Debian 12 and
# Ubuntu 24.04: it must make a virtual environment of its own, not install into the system Python.
stdlib="$(python -c 'import sysconfig; print(sysconfig.get_path("stdlib"))')"
printf '[externally-managed]\nError=marked by check_release_install.sh\n' > "$stdlib/EXTERNALLY-MANAGED"
if python -m pip install -q --user --no-deps "$wheel" 2>/dev/null; then echo 'PEP 668 marker ignored' >&2; exit 1; fi
bash /candidate.sh
test -L "$HOME/.local/bin/graft"
check_graft "$HOME/.local/bin/graft"
rm "$stdlib/EXTERNALLY-MANAGED"
apt-get update -qq
apt-get install -y --no-install-recommends curl
python -m pip install -q uv
# Use distinct tool directories. Prevent accidentally testing the venv installation again.
export UV_PYTHON_DOWNLOADS=never UV_TOOL_DIR=/tmp/uv-tools UV_TOOL_BIN_DIR=/tmp/uv-bin
file="/tmp/graft_sh-${release#v}-py3-none-any.whl"
curl -q -fsSL --proto '=https' "${wheel%#*}" -o "$file"
echo "$hash  $file" | sha256sum -c -
uv tool install --python "$(command -v python)" "$file"
check_graft "$UV_TOOL_BIN_DIR/graft"
export UV_TOOL_DIR=/tmp/installer-tools UV_TOOL_BIN_DIR=/tmp/installer-bin
export PATH="$UV_TOOL_BIN_DIR:$PATH"
bash /candidate.sh
check_graft "$UV_TOOL_BIN_DIR/graft"
CONTAINER
