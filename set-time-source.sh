#!/usr/bin/env bash
# Point the Pi's clock at the robot PC's time server (the robot network has no internet).
# Run on the Pi:  sudo bash set-time-source.sh [server]     (default 2.2.2.2)
set -euo pipefail
SERVER="${1:-2.2.2.2}"
if [[ $EUID -ne 0 ]]; then echo "Please run with sudo"; exit 1; fi

mkdir -p /etc/systemd/timesyncd.conf.d
cat > /etc/systemd/timesyncd.conf.d/pmtemp.conf <<EOF
[Time]
NTP=$SERVER
FallbackNTP=
EOF
timedatectl set-ntp true
systemctl restart systemd-timesyncd
echo "Waiting for the clock to sync with $SERVER ..."
for i in $(seq 1 20); do
  if timedatectl show -p NTPSynchronized --value | grep -q yes; then break; fi
  sleep 1
done
timedatectl status | grep -E "Local time|synchronized"
timedatectl timesync-status 2>/dev/null | grep -E "Server|Offset" || true
# Restart PMTemp so its uptime/recording times start from the corrected clock.
systemctl restart pmtemp 2>/dev/null || true
echo "Done."
