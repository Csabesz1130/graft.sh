#!/usr/bin/env bash
# Launch a new unprivileged cluster with TCP disabled. Never attach to a host default database.
set -euo pipefail
python="${1:?pass the Python interpreter with verification dependencies}"
binaries="$(pg_config --bindir)"
work="$(mktemp -d "${TMPDIR:?use a private scratch directory}/postgres.XXXXXXXX")"
cleanup() {
  if test -f "$work/data/postmaster.pid"; then
    "$binaries/pg_ctl" -D "$work/data" -m fast -w stop || return 1
  fi
  rm -rf -- "$work"
}
trap cleanup EXIT
mkdir -m 700 "$work/socket"
"$binaries/initdb" -D "$work/data" --username=fixture --auth=trust --encoding=UTF8 --no-locale >/dev/null
"$binaries/pg_ctl" -D "$work/data" -l "$work/pg.log" -w \
  -o "-h '' -k '$work/socket' -c max_connections=12 -c shared_buffers=16MB" start
export GRAFT_DISPOSABLE_POSTGRES="host='$work/socket' dbname=postgres user=fixture"
"$python" -B -m scripts.postgres_contract
"$python" -B -m scripts.postgres_v2
