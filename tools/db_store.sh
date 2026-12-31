#!/usr/bin/env bash
# Keep the price database safe in the "database" release.
#
#   db_store.sh download   fetch data/wowah.db; if the main copy is missing or damaged, use the newest backup;
#                          if there is no good copy at all, FAIL. It never lets a run start an empty database.
#   db_store.sh upload     store a new dated backup first, and only then replace the main copy.
#
# Why: `gh release upload --clobber` deletes the old file before it sends the new one. On 31 Dec 2026 GitHub
# answered HTTP 500 in between, the database was gone, and the next run started an empty one.
set -uo pipefail
TAG=database
DB=data/wowah.db

retry() {   # up to 5 tries, waiting longer each time
  local n
  for n in 1 2 3 4 5; do
    "$@" && return 0
    echo "try $n failed: ${*:1:4}" >&2
    [ "$n" -lt 5 ] && sleep "${RETRY_WAIT:-$((n * 5))}"
  done
  return 1
}

assets() { gh release view "$TAG" --json assets --jq '.assets[].name'; }

good() {   # an intact database that holds at least one snapshot
  python3 - "$1" <<'PY'
import sqlite3, sys
try:
    c = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
    ok = c.execute("PRAGMA quick_check").fetchone()[0] == "ok"
    n, first, last = c.execute("SELECT COUNT(*), MIN(ts), MAX(ts) FROM snapshots").fetchone()
except Exception as err:
    sys.exit(f"{sys.argv[1]}: not usable ({err})")
print(f"{sys.argv[1]}: {n} snapshots, {first} to {last}")
sys.exit(0 if ok and n else 1)
PY
}

fetch() {   # fetch NAME: download one copy and test it
  rm -f "data/$1" "$DB"
  retry gh release download "$TAG" -p "$1" -D data --clobber && gunzip -c "data/$1" > "$DB" && rm -f "data/$1" && good "$DB"
}

backups() { grep -E '^backup-[0-9]{8}-[0-9]{2}\.db\.gz$' <<<"$1" | sort -r; }

download() {
  local names name
  mkdir -p data
  names=$(retry assets) || { echo "::error::cannot list the stored files; stopping so nothing is overwritten"; return 1; }
  for name in $(grep -x 'wowah.db.gz' <<<"$names") $(backups "$names"); do
    if fetch "$name"; then
      [ "$name" = wowah.db.gz ] || echo "::warning::main copy missing or damaged; restored from $name"
      return 0
    fi
  done
  rm -f "$DB"
  echo "::error::no usable database in the release; stopping instead of starting an empty one"
  return 1
}

upload() {
  local stamp name old
  good "$DB" || return 1
  stamp=$(date -u +%Y%m%d-%H)
  gzip -c "$DB" > "backup-$stamp.db.gz" && cp "backup-$stamp.db.gz" data/wowah.db.gz || return 1
  # 1. the backup, under a new name: nothing older is touched
  retry gh release upload "$TAG" "backup-$stamp.db.gz" --clobber || { echo "::error::backup failed; main copy left as it was"; return 1; }
  # 2. the main copy
  retry gh release upload "$TAG" data/wowah.db.gz --clobber || { echo "::error::main copy failed; next run restores backup-$stamp"; return 1; }
  # 3. thin out backups: the newest 24, and the newest one of each of the last 14 days
  old=$(backups "$(assets)")
  comm -23 <(sort <<<"$old") <({ head -24 <<<"$old"; sort -r <<<"$old" | awk -F- '!seen[$2]++' | head -14; } | sort -u) |
    while read -r name; do
      if [ -n "$name" ]; then gh release delete-asset "$TAG" "$name" -y </dev/null || true; fi
    done
  rm -f "backup-$stamp.db.gz"
}

case "${1:-}" in
  download) download ;;
  upload) upload ;;
  files) shift; retry gh release upload "$TAG" "$@" --clobber ;;
  *) echo "usage: db_store.sh download|upload|files FILE..." >&2; exit 2 ;;
esac
