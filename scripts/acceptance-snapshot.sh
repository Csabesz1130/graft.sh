#!/usr/bin/env bash
# One fresh checkout, two acceptance configurations, an isolated wheel and four public audit plans.
# Run on a suitable disposable machine. The JSON summary goes to stdout and progress to stderr.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
ROOT="$PWD"
base="$ROOT/.graft-scratch"
[[ ! -L "$base" ]]
mkdir -p "$base"
S="$(mktemp -d "$base/acceptance.XXXXXXXX")"
trap 'python3 -B -c "import shutil,sys; shutil.rmtree(sys.argv[1])" "$S"; rmdir "$base" 2>/dev/null || true' EXIT
mkdir -p "$S"/{home,tmp,run,cache}
if [ -n "${GRAFT_REVISION:-}" ]; then printf '%s\n' "$GRAFT_REVISION" >"$S/REVISION"
else git rev-parse HEAD >"$S/REVISION"; fi
unset OPENROUTER_API_KEY OPENAI_API_KEY ANTHROPIC_API_KEY HF_TOKEN PYTHONPATH
export HOME="$S/home" TMPDIR="$S/tmp" XDG_CACHE_HOME="$S/cache" PYTHONDONTWRITEBYTECODE=1
export PIP_CACHE_DIR="$S/cache/pip" PIP_DISABLE_PIP_VERSION_CHECK=1
export CUDA_VISIBLE_DEVICES="" OMP_NUM_THREADS=2 MKL_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2 RAYON_NUM_THREADS=2
export MAX_JOBS=2 CARGO_BUILD_JOBS=2 HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1
GRAFT_TEST_PYTHON="$(command -v "${GRAFT_TEST_PYTHON:-python3}")"
export GRAFT_TEST_PYTHON GRAFT_TEST_PORT=0 GRAFT_TORCH_INDEX_URL=https://download.pytorch.org/whl/cpu
V="$S/venv"; PY="$S/venv/bin/python"
export S PATH="$V/bin:$PATH"
{
set +e
for mode in base train; do
  args=()
  test "$mode" != train || args=(--train)
  echo "Starting $mode"
  nice -n 10 scripts/server-test.sh "${args[@]}" >"$S/run/$mode.log" 2>&1
  status=$?
  printf '%s\n' "$status" >"$S/run/$mode.exit"
  echo "$mode exit $status"
  grep -E '^Ran [0-9]+ tests|^OK|^FAIL|^ERROR|^torch |^All checks|^ok    |^Python |^python:|^== ' "$S/run/$mode.log" | tail -23
done
set -e
"$GRAFT_TEST_PYTHON" -m venv "$V"
python -m pip install -q "mypy==1.19.1" "ruff==0.17.0" "shellcheck-py" >"$S/run/tools.log" 2>&1 || { grep -E '^ERROR: ' "$S/run/tools.log" | cut -c1-120 | head -3; exit 1; }
mkdir -p "$S/src" "$S/dist"
cp -R LICENSE NOTICE TRADEMARKS.md README.md pyproject.toml graft "$S/src/"
python -m pip wheel --no-deps -q --wheel-dir "$S/dist" "$S/src/" >"$S/run/wheel.log" 2>&1 || { echo 'wheel failed'; exit 1; }
echo 'Wheel built'
"$GRAFT_TEST_PYTHON" -m venv "$S/clean"
CLEAN="$S/clean/bin"
"$CLEAN/python" -m pip install --no-index --no-deps -q "$S"/dist/*.whl
cd "$S"
"$CLEAN/python" -I -c 'from graft import registration, trial, guard, proxy, audit'
"$CLEAN/graft" --version | tee "$S/run/version.txt"
"$CLEAN/python" -I "$ROOT/examples/end-to-end-zero-trust-receipt/chain.py" --tamper >"$S/run/chain.json"
cat "$S/run/chain.json"
billing="$ROOT/examples/saas-billing-ops"
"$CLEAN/graft" wrap --sandbox "$billing/sandbox.py:BillingDesk" "$billing/shadow.jsonl" >"$S/run/wrap.json"
for pack in saas-billing-ops ecommerce-chargeback-ops clinical-intake-phi-ops devops-prod-change-ops; do
  "$CLEAN/graft" audit-policy "$ROOT/examples/$pack" --count 10000 >"$S/run/$pack.json"
  "$PY" - "$S/run/$pack.json" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]));print(sys.argv[1].split('/')[-1],{k:d[k] for k in ('sequences','attempted','errors','preconditions','violations','llm_usd')})
PY
done
cd "$ROOT"
set +e
ruff check --no-cache graft tests scripts \
  examples/adversarial-ops-120 examples/clinical-intake-phi-ops examples/devops-prod-change-ops examples/ecommerce-chargeback-ops examples/end-to-end-zero-trust-receipt examples/saas-billing-ops examples/sql-conventions examples/suites examples/support-desk examples/support-ledger >"$S/run/ruff.log" 2>&1; echo $? >"$S/run/ruff.exit"; tail -3 "$S/run/ruff.log"
shellcheck -S warning install.sh scripts/server-test.sh >"$S/run/shellcheck.log" 2>&1; echo $? >"$S/run/shellcheck.exit"; tail -3 "$S/run/shellcheck.log"
mypy --ignore-missing-imports --cache-dir "$S/cache/mypy" graft >"$S/run/mypy.log" 2>&1; echo $? >"$S/run/mypy.exit"; tail -8 "$S/run/mypy.log"
set -e
"$PY" - <<'PY'
import pathlib,os,zipfile,hashlib
d=pathlib.Path(os.environ['S'])
w,=(d/'dist').glob('*.whl')
print(w.name,hashlib.sha256(w.read_bytes()).hexdigest())
with zipfile.ZipFile(w) as f:
 assert not any('blind' in p.lower() or '..' in p.split('/') or p.endswith(('.env','.jwt','.key','.sqlite','.pem')) for p in f.namelist())
 print('wheel members',len(f.namelist()))
PY
} >&2
"$PY" scripts/acceptance_summary.py "$S"
