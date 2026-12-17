#!/usr/bin/env bash
# Pull the primary's database into this standby. Consistent snapshot; only changed pages travel.
# Does nothing while this node has taken over (data/ROLE = primary).
set -euo pipefail
cd "$(dirname "$0")/.."
ROLE=$(cat data/ROLE 2>/dev/null || echo standby)
if [ "$ROLE" != "standby" ]; then echo "role is $ROLE; not syncing"; exit 0; fi
PRIMARY="${JT_PRIMARY:-lhsg}"
sqlite3_rsync "$PRIMARY:/home/ubuntu/job-tracker/data/jobs.db" data/jobs.db
date -u +%Y-%m-%dT%H:%M:%SZ > data/SYNCED_AT
echo "synced at $(cat data/SYNCED_AT)"
# Levels.fyi data: the salary estimate reads it (jobtracker/salary/levels_ref.py); a failure here must not stop the sync
sqlite3_rsync "$PRIMARY:/home/ubuntu/job-tracker/data/levels.db" data/levels.db || echo "levels.db not synced"
