#!/usr/bin/env bash
# Primary/standby switch (run from the Windows dev copy, Git Bash). Only one side writes at a time.
#   deploy/failover.sh status     roles, services, replica age on both sides
#   deploy/failover.sh takeover   cloud is down: desktop-wsl becomes writable (it never crawls)
#   deploy/failover.sh failback   cloud is back: push desktop's data to the cloud, cloud primary again
set -euo pipefail
WSL() { wsl.exe -e bash -lc "$1"; }
WSLROOT() { wsl.exe -u root -e bash -lc "$1"; }
case "${1:?status|takeover|failback}" in
status)
  echo "== cloud (lhsg)"; ssh -o ConnectTimeout=8 lhsg 'cd ~/job-tracker; echo "role=$(cat data/ROLE) server=$(systemctl is-active job-tracker) crawl-timer=$(systemctl is-active job-tracker-crawl.timer)"' || echo "unreachable"
  echo "== standby (desktop-wsl)"; WSL 'cd ~/job-tracker; echo "role=$(cat data/ROLE) server=$(systemctl is-active job-tracker) sync=$(systemctl is-active jt-sync.timer) synced_at=$(cat data/SYNCED_AT 2>/dev/null)"'
  ;;
takeover)
  WSLROOT 'systemctl stop jt-sync.timer; cd /home/administrator/job-tracker; echo primary > data/ROLE; systemctl restart job-tracker'
  echo "desktop-wsl is now writable (role=primary). Crawling stays off; the cloud stays untouched."
  ;;
failback)
  echo "1/4 stop writers on the cloud"
  ssh lhsg 'sudo systemctl stop job-tracker-crawl.timer job-tracker.service; echo standby > ~/job-tracker/data/ROLE'
  echo "2/4 push desktop-wsl data to the cloud"
  WSL 'cd ~/job-tracker && sqlite3_rsync data/jobs.db lhsg:/home/ubuntu/job-tracker/data/jobs.db'
  echo "3/4 cloud becomes primary again"
  ssh lhsg 'echo primary > ~/job-tracker/data/ROLE; sudo systemctl start job-tracker.service job-tracker-crawl.timer'
  echo "4/4 desktop-wsl back to standby"
  WSLROOT 'cd /home/administrator/job-tracker; echo standby > data/ROLE; systemctl restart job-tracker; systemctl start jt-sync.timer'
  "$0" status
  ;;
esac
