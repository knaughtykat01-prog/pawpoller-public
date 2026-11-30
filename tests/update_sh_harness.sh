#!/usr/bin/env bash
# Exercise update.sh with fake docker/curl/flock/sleep in a throwaway repo pair (4.43.2).
# Run by tests/test_update_tooling.py; never touches a real container or checkout.
set -u
SRC="$1"                                   # path to the real update.sh
T="$(mktemp -d)"; cd "$T"
mkdir bin state
export STATE="$T/state"
export UPDATE_HEALTH_TRIES=3          # not 90: section 6 waits out every try, ~10 process starts each
# Safety net: if update.sh ever reaches these through something a function can't stand in for (timeout, env,
# sudo, xargs), it hits a stub that fails loudly, never the real docker on the machine running the tests.
for c in docker curl flock sleep; do
  printf '#!/bin/sh\necho "harness: the real %s was reached, not the fake" >&2\nexit 99\n' "$c" > "bin/$c"
done
chmod +x bin/*
export PATH="$T/bin:$PATH"

# The fakes are exported bash functions, not scripts on PATH: a script costs `env` + a new bash on every call,
# which under Git for Windows is most of this harness's time. update.sh (bash) inherits them, and runs them under
# its own `set -euo pipefail`, so every variable is guarded and nothing may fail by accident.
flock(){ return 0; }
sleep(){ return 0; }
curl(){
  local a v="" r=""
  for a in "$@"; do case "$a" in *update-claim*) echo '{}'; return 0 ;; esac; done
  [ -f "$STATE/running" ] || return 7
  read -r v < "$STATE/version" || :; read -r r < "$STATE/running" || :
  echo "{\"status\":\"ok\",\"version\":\"$v\",\"commit\":\"$r\"}"
}
docker(){
  echo "docker $*" >> "$STATE/calls"
  case "$*" in
    "ps -q --filter name=pawpoller") echo cid1 ;;
    inspect*) echo pawpoller-pawpoller ;;
    *" ps -q pawpoller") echo cid1 ;;
    *"exec -T pawpoller python - "*) cat > "$STATE/backup_script"; echo "some config noise"; echo "BACKUP:pre-update-TEST-${7:-}.db" ;;
    *"exec -T pawpoller python -c"*) echo "${FAKE_DB:-ok}" ;;
    # FAKE_NO_START: the new build never comes up, so health keeps answering with the old commit.
    *"up -d --build") [ -n "${FAKE_NO_START:-}" ] || echo "${GIT_SHA:-}" > "$STATE/running"; echo "built ${GIT_SHA:-}" >> "$STATE/calls" ;;
    *logs*) printf '%b\n' "${FAKE_LOGS:-2026 [INFO] started}" ;;
  esac
  return 0
}
export -f flock sleep curl docker

git init -q --bare origin.git
git clone -q origin.git work 2>/dev/null
cd work
git config user.email t@example.com; git config user.name t
cp "$SRC" update.sh; echo one > f; git add -A; git commit -qm A; git push -q origin HEAD:master 2>/dev/null
git branch -q -M master; git branch -q -u origin/master 2>/dev/null
A="$(git rev-parse --short HEAD)"
( cd .. && git clone -q origin.git other && cd other && git config user.email t@example.com && git config user.name t \
  && echo two > f && git commit -qam B && git push -q origin HEAD:master )
echo "4.43.1" > "$STATE/version"; echo "$A" > "$STATE/running"

run(){ echo "--- $*"; "$@" 2>&1; echo "exit=$?"; }

echo "=== 1. normal update A -> B"
run ./update.sh
B="$(git rev-parse --short HEAD)"
echo "running=$(cat "$STATE/running") want=$B head_is_B=$([ "$(git rev-parse --short HEAD)" != "$A" ] && echo yes)"
grep -c "sqlite3" "$STATE/backup_script" >/dev/null && echo "backup script received"

echo "=== 2. a traceback in the startup log fails the update"
FAKE_LOGS='x [INFO] up\nTraceback (most recent call last):\n  boom' run ./update.sh

echo "=== 3. a damaged database fails the update"
FAKE_DB='*** in database main ***' run ./update.sh

echo "=== 4. plain [ERROR] lines only warn"
FAKE_LOGS='x [ERROR] FA poll failed' run ./update.sh

echo "=== 5. roll back with --to A, then a normal update returns to the branch"
run ./update.sh --to "$A"
echo "running=$(cat "$STATE/running") (want $A); detached=$(git symbolic-ref -q HEAD || echo yes)"
run ./update.sh
echo "running=$(cat "$STATE/running") (want $B); branch=$(git symbolic-ref --short HEAD)"

echo "=== 6. the new build never starts (health keeps the old commit)"
export FAKE_NO_START=1
run ./update.sh --to "$A"

echo "=== 7. bad --to"
run ./update.sh --to deadbeef

echo "=== 8. the checkout was pulled ahead of what runs: the rollback names what RUNS"
unset FAKE_NO_START
echo "$A" > "$STATE/running"
git checkout -q master 2>/dev/null; git pull -q --ff-only 2>/dev/null
echo "expect-rollback-to=$A head=$(git rev-parse --short HEAD)"
FAKE_LOGS='Traceback (most recent call last):' run ./update.sh

echo "=== 9. a --to that looks like an option never reaches git as one"
run ./update.sh --to --orphan

echo "=== 10. a HANDLED poll error's traceback doesn't fail a healthy deploy"
FAKE_LOGS='pawpoller-1  | 2026-09-30 02:45:00,100 [INFO] app: up\npawpoller-1  | 2026-09-30 02:45:00,275 [ERROR] polling.fn_poller: fn poll failed: behind a bot check\npawpoller-1  | Traceback (most recent call last):\npawpoller-1  |   File "fn_poller.py", line 137\npawpoller-1  | ValueError: blocked\npawpoller-1  | \npawpoller-1  | During handling of the above exception, another exception occurred:\npawpoller-1  | \npawpoller-1  | Traceback (most recent call last):\npawpoller-1  |   boom\npawpoller-1  | 2026-09-30 02:45:01,000 [INFO] app: next' run ./update.sh

echo "=== 11. a crash traceback AFTER a handled one still fails"
FAKE_LOGS='2026-09-30 02:45:00,275 [ERROR] polling.fn_poller: fn poll failed: blocked\nTraceback (most recent call last):\n  File "fn_poller.py"\nException in thread worker:\nTraceback (most recent call last):\n  crash' run ./update.sh

# 12-16 (the log judge's edge cases) run the awk alone: test_the_startup_log_judge.
