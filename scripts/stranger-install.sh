#!/usr/bin/env bash
# Inside a new, non-root Ubuntu container per invocation (see stranger.yml).
# The CPU trainer job separately covers the optional multi-GB training stack.
set -euo pipefail
export PATH="$HOME/.local/bin:$PATH" PIP_DISABLE_PIP_VERSION_CHECK=1 UV_PYTHON_DOWNLOADS=never
[[ $(id -u) != 0 && ! -d .git && ! -d graft && -z ${VIRTUAL_ENV:-} ]]
[[ -f "$(python3 -c 'import sysconfig; print(sysconfig.get_path("stdlib"))')/EXTERNALLY-MANAGED" ]]
for tool in git graft pipx uv; do
  if command -v "$tool"; then echo "Unexpected preinstalled $tool" >&2; exit 1; fi
done

check_cli() {
  local actual
  actual=$(graft --version)
  echo "$1 via $(command -v graft) reports $actual"
  [[ "$actual" == "graft $2" ]]
  graft --help >/dev/null
}

# The example subtree replaces the README's git clone. No source package is present.
quickstart() {
  local root=$PWD
  cd examples/support-desk
  python3 mock_models.py &
  trap 'kill "$!"' EXIT
  curl -fsS --retry 5 --retry-connrefused --retry-delay 1 http://127.0.0.1:8811/v1/models >/dev/null
  graft rebase --target new-base
  graft show
  python3 "$root/scripts/server_checks.py" full
  graft export --out verified.zip
  test -s verified.zip
}

mode=$1
if [[ $mode == candidate ]]; then
  wheels=(graft_sh-*.whl)
  [[ ${#wheels[@]} == 1 && -f ${wheels[0]} ]]
  version=${wheels[0]#graft_sh-}
  python3 -m venv candidate
  export PATH="$HOME/candidate/bin:$PATH"
  python3 -m pip install --no-index "${wheels[0]}"
  check_cli "$mode" "${version%%-*}"
  quickstart
  exit 0
fi

release=$(sed -n 's/^RELEASE=//p' install.sh)
hash=$(sed -n 's/^SHA256=//p' install.sh)
[[ $release =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ && $hash =~ ^[0-9a-f]{64}$ ]]
version=${release#v}
wheel="https://github.com/Csabesz1130/graft.sh/releases/download/$release/graft_sh-$version-py3-none-any.whl#sha256=$hash"
bad="${wheel%=*}=$(printf '%064d' 0)"
sed -n '/^## Install$/,/^## /p' README.md >install.md

case "$mode" in
  pip)
    sed -n '/^python3 -m venv /,/^graft --version$/p' install.md >commands
    grep -Fx "python3 -m pip install '$wheel'" commands
    bash -euo pipefail commands
    export PATH="$HOME/.venvs/graft/bin:$PATH"
    check_cli "$mode" "$version"
    if python3 -m pip install --force-reinstall --no-deps "$bad" >bad.log 2>&1; then
      echo "pip accepted the wrong hash" >&2; exit 1
    fi
    grep -i 'do not match the hashes' bad.log
    quickstart
    ;;
  installer)
    bash install.sh
    [[ -L $HOME/.local/bin/graft ]]
    check_cli "$mode" "$version"
    ;;
  public)
    url=https://raw.githubusercontent.com/Csabesz1130/graft.sh/main/install.sh
    # A release-pin PR can legitimately target a newer version than public main.
    if [[ $2 != refs/heads/main ]]; then
      version=$(curl -fsSL "$url" | sed -n 's/^RELEASE=v//p')
      [[ -n $version ]]
    fi
    grep -Fx "curl -fsSL $url | bash" install.md >commands
    bash -euxo pipefail commands
    [[ -L $HOME/.local/bin/graft ]]
    check_cli "$mode" "$version"
    ;;
  uv)
    python3 -m venv tools
    echo 'uv==0.13.8 --hash=sha256:e18a57b8b352eb7c8feb317b9f6f533c8f0ad9673fd6cf34bbe3cf1a9f6a8984' |
      tools/bin/python -m pip install --require-hashes --only-binary=:all: -r /dev/stdin
    export PATH="$HOME/tools/bin:$PATH"
    # uv 0.13.8 accepted a bad #sha256 fragment. Exercise the README's
    # independent verification and install.sh separately, before any success
    # could leave a working graft on PATH.
    sed -n '/^($/,/^```$/{ /^```$/!p; }' install.md >commands
    grep -F "'${wheel%#*}'" commands
    grep -Fx "  echo '$hash  graft_sh-$version-py3-none-any.whl' | sha256sum -c -" commands
    grep -Fx "  uv tool install ./graft_sh-$version-py3-none-any.whl" commands
    for source in commands install.sh; do
      sed "s/$hash/${bad##*=}/g" "$source" >wrong.sh
      if UV_TOOL_DIR="$HOME/$source-tools" UV_TOOL_BIN_DIR="$HOME/$source-bin" \
        bash wrong.sh >bad.log 2>&1; then
        echo "$source accepted the wrong hash" >&2; exit 1
      fi
      [[ ! -e "$HOME/$source-bin/graft" && ! -L "$HOME/$source-bin/graft" ]]
      if [[ $source == commands ]]; then
        grep -F "graft_sh-$version-py3-none-any.whl: FAILED" bad.log
      else
        grep -F 'SHA-256 mismatch' bad.log
      fi
    done
    bash -x commands
    check_cli "$mode" "$version"

    export UV_TOOL_DIR="$HOME/installer-tools" UV_TOOL_BIN_DIR="$HOME/installer-bin"
    export PATH="$UV_TOOL_BIN_DIR:$PATH"
    bash install.sh
    [[ $(command -v graft) == "$UV_TOOL_BIN_DIR/graft" ]]
    check_cli "installer with uv" "$version"
    ;;
  *) exit 2 ;;
esac
