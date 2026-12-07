#!/usr/bin/env bash
# Server deploy (Vinay 7 Dec). Run on the server, as root, AFTER ./release.sh has pushed to GitHub:
#
#   bash /var/www/treeway_backend/deploy.sh
#
# Steps (any error = STOP with the reason; nothing after it runs):
#   1. one deploy at a time (lock); not near the night/money jobs (the scheduler restart could skip or cut one)
#   2. both folders exist, are git repos on `main`, with no edited tracked files (never overwrite a server change)
#   3. git pull --ff-only origin main in both (the frontend brings its built dist/)
#   4. pip install, only if requirements.txt changed
#   5. config/.env must point to treeway_live, then database migrations (seed.py: new migrations/ files once;
#      never deletes data)
#   6. pm2 must not hold its own DATABASE_URL (7 Dec: the scheduler ran on the old DB), then restart the API and
#      the scheduler and check both stay online (no crash loop)
#   7. nginx -t, then systemctl restart nginx
# Paths and names can be changed with env vars: BACKEND_DIR, FRONTEND_DIR, API_NAME, SCHEDULER_NAME, EXPECT_DB.
#
# Everything is inside main() and runs from the last line: bash reads the whole file first, so the git pull
# below can change this very file safely.
set -Eeuo pipefail

BACKEND_DIR=${BACKEND_DIR:-/var/www/treeway_backend}
FRONTEND_DIR=${FRONTEND_DIR:-/var/www/treeway_frontend}
API_NAME=${API_NAME:-treeway-api}
SCHEDULER_NAME=${SCHEDULER_NAME:-treeway-scheduler}
EXPECT_DB=${EXPECT_DB:-treeway_live}
BRANCH=main

STEP="start"
step() { STEP=$1; echo; echo "==> $1"; }
stop() { echo; echo "STOP ($STEP): $*" >&2; exit 1; }

# pm2 jlist -> "<field>" of one process. pm2 may print a warning before the JSON, so read from the first "[".
pm2_field() {
  pm2 jlist 2>/dev/null | NAME="$1" FIELD="$2" "$BACKEND_DIR/venv/bin/python" -c '
import json, os, sys
raw = sys.stdin.read()
procs = [p for p in json.loads(raw[raw.index("["):]) if p["name"] == os.environ["NAME"]]
if not procs:
    print("missing")
else:
    e = procs[0]["pm2_env"]
    f = os.environ["FIELD"]
    if f == "has_db_url":
        print("yes" if "DATABASE_URL" in e or "DATABASE_URL" in (e.get("env") or {}) else "no")
    else:
        print(e.get(f))'
}

main() {
  trap 'echo "STOP ($STEP): the command on line $LINENO failed. Nothing after this step was done." >&2' ERR

  step "1. lock and time"
  exec 9>/tmp/treeway-deploy.lock
  flock -n 9 || stop "another deploy is running right now."
  local hm
  hm=$(TZ=Asia/Kolkata date +%H%M)
  hm=$((10#$hm))
  # 00:00 Single Leg, 00:20 ranks (missed if the scheduler restarts then), 18:00 monthly payouts.
  if [ "${FORCE:-0}" != 1 ] && { [ "$hm" -ge 2345 ] || [ "$hm" -lt 130 ] || { [ "$hm" -ge 1745 ] && [ "$hm" -lt 1830 ]; }; }; then
    stop "it is $(TZ=Asia/Kolkata date +%H:%M) IST: the night jobs (23:45-01:30) or monthly payouts (17:45-18:30) may be running. Deploy at another time."
  fi
  echo "time ok: $(TZ=Asia/Kolkata date '+%d %b %H:%M') IST"

  step "2. check folders"
  local dir branch edited
  for dir in "$BACKEND_DIR" "$FRONTEND_DIR"; do
    [ -d "$dir" ] || stop "folder $dir does not exist."
    git -C "$dir" rev-parse --is-inside-work-tree >/dev/null 2>&1 || stop "$dir is not a git repo."
    branch=$(git -C "$dir" branch --show-current)
    [ "$branch" = "$BRANCH" ] || stop "$dir is on branch '$branch', not '$BRANCH'."
    edited=$(git -C "$dir" status --porcelain --untracked-files=no)
    [ -z "$edited" ] || stop "$dir has files changed on the server. Check them first (git -C $dir diff):
$edited"
  done
  [ -x "$BACKEND_DIR/venv/bin/python" ] || stop "$BACKEND_DIR/venv/bin/python not found."
  [ -f "$BACKEND_DIR/config/.env" ] || stop "$BACKEND_DIR/config/.env not found."
  local name status
  for name in "$API_NAME" "$SCHEDULER_NAME"; do
    status=$(pm2_field "$name" status || true)
    [ -n "$status" ] && [ "$status" != missing ] || stop "pm2 has no process '$name', or pm2 jlist failed (see: pm2 ls)."
    [ "$(pm2_field "$name" has_db_url || true)" = no ] || stop "pm2 '$name' holds its own DATABASE_URL (it wins over config/.env). Fix:
  pm2 delete $name, then 'unset DATABASE_URL' and start it again, then run this script again."
  done
  echo "folders, venv, .env and pm2 ok"

  step "3. git pull"
  local old_req new_req before
  old_req=$(git -C "$BACKEND_DIR" rev-parse "HEAD:requirements.txt" 2>/dev/null || echo none)
  for dir in "$BACKEND_DIR" "$FRONTEND_DIR"; do
    before=$(git -C "$dir" rev-parse --short HEAD)
    git -C "$dir" pull -q --ff-only origin "$BRANCH" || stop "git pull failed in $dir (no network, or not a fast-forward)."
    echo "$dir: $before -> $(git -C "$dir" rev-parse --short HEAD) ($(git -C "$dir" log -1 --format=%s))"
  done
  [ -f "$FRONTEND_DIR/dist/index.html" ] || stop "$FRONTEND_DIR/dist/index.html is missing: was the release built?"

  step "4. python packages"
  new_req=$(git -C "$BACKEND_DIR" rev-parse "HEAD:requirements.txt" 2>/dev/null || echo none)
  if [ "$old_req" != "$new_req" ]; then
    "$BACKEND_DIR/venv/bin/pip" install -q -r "$BACKEND_DIR/requirements.txt" || stop "pip install failed."
    echo "requirements.txt changed: installed."
  else
    echo "requirements.txt unchanged: skipped."
  fi

  step "5. database"
  # A DATABASE_URL in this shell would win over config/.env (load_dotenv does not override): never pass one on.
  local db
  db=$(cd "$BACKEND_DIR" && env -u DATABASE_URL ./venv/bin/python -c '
import asyncio
from base import cpo
async def main():
    try:
        print(await cpo.fetch_val("SELECT current_database()"))
    finally:
        await cpo.close()
asyncio.run(main())' | tail -1) || stop "could not read the database name (error above)."
  echo "database: $db"
  [ "$db" = "$EXPECT_DB" ] || stop "config/.env points to database '$db', expected '$EXPECT_DB'. Nothing was migrated or restarted."
  (cd "$BACKEND_DIR" && env -u DATABASE_URL ./venv/bin/python seed.py) || stop "seed.py (migrations) failed."

  step "6. pm2 restart"
  local restarts
  for name in "$API_NAME" "$SCHEDULER_NAME"; do
    pm2 restart "$name" >/dev/null || stop "pm2 restart $name failed."
  done
  sleep "${SETTLE:-3}"
  local first="" n
  for name in "$API_NAME" "$SCHEDULER_NAME"; do first="$first $(pm2_field "$name" restart_time)"; done
  sleep "${WATCH:-12}"
  n=0
  for name in "$API_NAME" "$SCHEDULER_NAME"; do
    n=$((n + 1))
    status=$(pm2_field "$name" status || true)
    restarts=$(pm2_field "$name" restart_time || true)
    [ "$status" = online ] && [ "$restarts" = "$(echo $first | cut -d' ' -f$n)" ] \
      || stop "$name is not running well (status '$status', it restarted again). See: pm2 logs $name --lines 50 --nostream"
    echo "$name: online"
  done
  pm2 save >/dev/null

  step "7. nginx"
  sudo nginx -t || stop "nginx config test failed: nginx NOT restarted (the site keeps running on the old config)."
  sudo systemctl restart nginx || stop "systemctl restart nginx failed."
  systemctl is-active --quiet nginx || stop "nginx is not running after the restart."
  echo "nginx: active"

  trap - ERR
  echo
  echo "DONE: backend $(git -C "$BACKEND_DIR" rev-parse --short HEAD), frontend $(git -C "$FRONTEND_DIR" rev-parse --short HEAD), database $db."
  echo "Last step by hand: Cloudflare -> Caching -> Purge Everything (so phones get the new app)."
}

main "$@"; exit
