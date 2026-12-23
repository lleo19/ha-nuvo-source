#!/usr/bin/env bash
# Deploy the nuvo_source custom component + test tools to the dev HA box
# and restart it. Usage: ./tools/deploy.sh [host]
set -euo pipefail

HOST="${1:-root@192.168.0.150}"
SRC="$(cd "$(dirname "$0")/.." && pwd)"

# Password for the dev box: export SSHPASS=... in your environment first
: "${SSHPASS:?Set SSHPASS=<dev-box password> in the environment}"
export SSHPASS

echo ">> syncing custom components + tools to $HOST"
sshpass -e ssh "$HOST" 'rm -rf /opt/ha/config/custom_components/nuvo_source /opt/ha/config/custom_components/fake_targets'
sshpass -e scp -r "$SRC/custom_components/nuvo_source" "$HOST:/opt/ha/config/custom_components/"
sshpass -e scp -r "$SRC/tools/fake_targets" "$HOST:/opt/ha/config/custom_components/"
sshpass -e scp "$SRC/tools/fake_nna.py" "$HOST:/opt/ha/tools/"

echo ">> restarting HA"
sshpass -e ssh "$HOST" 'systemctl restart home-assistant-dev'

echo ">> waiting for startup"
sleep 45
sshpass -e ssh "$HOST" 'systemctl is-active home-assistant-dev fake-nna; journalctl -u home-assistant-dev --no-pager --since "1 minute ago" | grep -i "nuvo" | grep -v "not been tested" | tail -5'
echo ">> done"