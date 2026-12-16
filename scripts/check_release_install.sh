#!/usr/bin/env bash
# A disposable, anonymous smoke test of the public v0.9.1 wheel and both installer versions.
# Only the installer is mounted. No checkout, developer config or account data enters the container.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
docker run --rm -i --cpus=1 --memory=384m --pids-limit=96 \
  -v "$root/install.sh:/candidate.sh:ro" python:3.11-slim bash -seu <<'CONTAINER'
export PATH="$HOME/.local/bin:$PATH" PIP_DISABLE_PIP_VERSION_CHECK=1 UV_NO_PROGRESS=1
base=https://github.com/Csabesz1130/graft.sh/releases/download/v0.9.1
hash=67b41a870c1015e5b49f1a64a8f3b22895ed254b769f2171641dc3b3fc10cd42
wheel="$base/graft_sh-0.9.1-py3-none-any.whl#sha256=$hash"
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
  test "$("$1" --version)" = "graft 0.9.1"
  "$1" --help >/dev/null
  echo "PASS: $1"
}
python -m venv /tmp/wheel
/tmp/wheel/bin/python -m pip install -q --no-deps "$wheel"
check_graft /tmp/wheel/bin/graft
# With no Git, the new default uses the same wheel.
bash /candidate.sh
check_graft "$HOME/.local/bin/graft"
python -m pip install -q uv
# Use distinct tool directories. Prevent accidentally testing the pip installation again.
export UV_PYTHON_DOWNLOADS=never UV_TOOL_DIR=/tmp/uv-tools UV_TOOL_BIN_DIR=/tmp/uv-bin
uv tool install --python "$(command -v python)" "$wheel"
check_graft "$UV_TOOL_BIN_DIR/graft"
export UV_TOOL_DIR=/tmp/installer-tools UV_TOOL_BIN_DIR=/tmp/installer-bin
export PATH="$UV_TOOL_BIN_DIR:$PATH"
GRAFT_REF=v0.9.1 bash /candidate.sh
check_graft "$UV_TOOL_BIN_DIR/graft"
CONTAINER
