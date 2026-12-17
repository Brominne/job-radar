#!/usr/bin/env bash
# Dated copy of the local database (online backup API), keep 30 days.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p backups
OUT="backups/jobs-$(date +%Y%m%d).db"
python3 - "$OUT" <<'PY'
import sqlite3, sys
src = sqlite3.connect("data/jobs.db"); dst = sqlite3.connect(sys.argv[1]); src.backup(dst); dst.close()
PY
find backups -name 'jobs-*.db' -mtime +30 -delete
echo "backup $OUT ($(du -h "$OUT" | cut -f1))"
