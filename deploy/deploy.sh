#!/usr/bin/env bash
# Deploy from the Windows dev copy (Git Bash).
#   deploy/deploy.sh cloud [--enable-crawl]   code -> lhsg (primary), units, restart dashboard
#   deploy/deploy.sh standby                  code -> desktop-wsl (standby), units, restart dashboard
# Never touches data/ (the database, ROLE, SYNCED_AT) except creating ROLE when missing.
set -euo pipefail
cd "$(dirname "$0")/.."
TARGET="${1:?cloud|standby}"
pack() { tar --exclude=./data --exclude=./.git --exclude=./design/preview --exclude=__pycache__ \
             --exclude=./backups --exclude=./training -czf - . ; }

case "$TARGET" in
cloud)
  pack | ssh lhsg 'mkdir -p ~/job-tracker/data && tar xzf - -C ~/job-tracker'
  ssh lhsg 'bash -s' -- "${2:-}" <<'REMOTE'
set -euo pipefail
cd ~/job-tracker
[ -f data/ROLE ] || echo primary > data/ROLE
sudo cp deploy/cloud/*.service deploy/cloud/*.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now job-tracker.service >/dev/null
sudo systemctl restart job-tracker.service
sudo systemctl enable --now job-tracker-alerts.timer >/dev/null
if [ "${1:-}" = "--enable-crawl" ]; then sudo systemctl enable --now job-tracker-crawl.timer; fi
sleep 1
echo "role=$(cat data/ROLE) server=$(systemctl is-active job-tracker) crawl-timer=$(systemctl is-enabled job-tracker-crawl.timer 2>/dev/null || true) alerts-timer=$(systemctl is-enabled job-tracker-alerts.timer 2>/dev/null || true)"
REMOTE
  ;;
standby)
  pack | wsl.exe -e bash -lc 'mkdir -p ~/job-tracker/data && tar xzf - -C ~/job-tracker'
  wsl.exe -u root -e bash -lc '
set -euo pipefail
cd /home/administrator/job-tracker
[ -f data/ROLE ] || { echo standby > data/ROLE; chown administrator: data/ROLE; }
chmod +x deploy/*.sh
cp deploy/standby/*.service deploy/standby/*.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now job-tracker.service jt-sync.timer jt-backup.timer >/dev/null
systemctl restart job-tracker.service
sleep 1
echo "role=$(cat data/ROLE) server=$(systemctl is-active job-tracker) sync=$(systemctl is-active jt-sync.timer) backup=$(systemctl is-active jt-backup.timer)"
'
  ;;
*) echo "unknown target $TARGET"; exit 2 ;;
esac
