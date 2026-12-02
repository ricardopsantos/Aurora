#!/bin/sh
# N5: the nightly run (aurora-nightly.timer). Pulls the checked-out branch, builds the release core, runs clippy, the Rust
# tests and the full Python suite, then the live
# local-model tests (R502) when ~/.config/aurora-nightly.env sets AURORA_LIVE=1 and AURORA_LIVE_URL. One log per night
# in ~/.cache/aurora-nightly; the unit fails when any step fails, so `systemctl --user status` shows it.
set -u
repo=${AURORA_REPO:-$HOME/repositories/Aurora}
logs=$HOME/.cache/aurora-nightly
mkdir -p "$logs" "$HOME/.cache/aurora-tests"
log=$logs/$(date +%F).log
export PATH=$HOME/.cargo/bin:$PATH TMPDIR=$HOME/.cache/aurora-tests
cd "$repo" || exit 1
fail=0
step() { echo "== $*" >>"$log"; "$@" >>"$log" 2>&1 || { echo "!! FAILED: $*" >>"$log"; fail=1; }; }
echo "aurora nightly $(date -Is)" >"$log"
if [ -n "$(git status --porcelain)" ]; then
  echo "== working tree has changes: testing it as it is, no pull" >>"$log"
else
  # the branch the checkout is on (main since 2.0; the aurora-2 branch is gone, so pulling it failed)
  step git pull -q --ff-only origin "$(git rev-parse --abbrev-ref HEAD)"
fi
echo "commit $(git rev-parse --short HEAD)" >>"$log"
# --release: rustcore.binary() prefers target/release, so a debug-only build left an older release binary under test
step cargo build -q --release -p aurora-cli
step cargo clippy -q --workspace --all-targets -- -D warnings
step cargo test -q --workspace
step ./.venv/bin/python -m pytest -q -p no:cacheprovider
if [ "${AURORA_LIVE:-}" = 1 ]; then
  step ./.venv/bin/python -m pytest -q -p no:cacheprovider tests/test_live_r502.py
fi
ls -1t "$logs"/*.log | tail -n +31 | xargs -r rm -f       # keep a month
echo "result: $([ $fail = 0 ] && echo PASS || echo FAIL)" >>"$log"
exit $fail
