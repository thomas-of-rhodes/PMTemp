#!/usr/bin/env bash
# Install (or re-install) PMTemp as a service that starts on boot.
# Run on the Pi from the PMTemp folder:   sudo bash install.sh
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
  echo "Please run with sudo:  sudo bash $0"
  exit 1
fi

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_USER="${SUDO_USER:-$(stat -c %U "$APP_DIR")}"
DATA_DIR="${PMTEMP_DATA:-/home/$APP_USER/pmtemp-data}"

python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' \
  || { echo "PMTemp needs Python 3.8 or newer"; exit 1; }

if [[ ! -e /dev/spidev0.0 ]]; then
  echo "WARNING: /dev/spidev0.0 not found, so SPI looks disabled."
  echo "         Add 'dtparam=spi=on' to /boot/firmware/config.txt and reboot."
  echo "         Until then PMTemp runs on simulated data."
fi

if ! systemctl is-active --quiet pmtemp && ss -ltnH 'sport = :80' | grep -q .; then
  echo "NOTE: something else is using port 80; PMTemp will use port 8080 instead."
fi

mkdir -p "$DATA_DIR"
chown "$APP_USER": "$DATA_DIR"
git config --global --add safe.directory "$APP_DIR" 2>/dev/null || true

cat > /etc/systemd/system/pmtemp.service <<EOF
[Unit]
Description=PMTemp pneumatic monitor
After=network-online.target
Wants=network-online.target

[Service]
WorkingDirectory=$APP_DIR
Environment=PMTEMP_DATA=$DATA_DIR
Environment=PYTHONUNBUFFERED=1
ExecStart=/usr/bin/python3 -m pmtemp
Restart=always
RestartSec=3
# root: needed for port 80 and the SPI/GPIO devices
User=root

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable pmtemp >/dev/null
systemctl restart pmtemp
sleep 3

echo
systemctl --no-pager --lines=15 status pmtemp || true
echo
for ip in $(hostname -I); do
  case "$ip" in 172.*) continue ;; esac
  echo "PMTemp should be at:  http://$ip/"
done
echo "Data folder: $DATA_DIR"
echo "Logs:        journalctl -u pmtemp -f"
