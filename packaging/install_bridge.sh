#!/usr/bin/env bash
# Installa il ponte UDP autonomo come servizio systemd dell'utente.
# Da qui in poi il fine QSO di WSJT-X arriva a WavelogGate anche con
# DX Cluster Map chiusa. Per rimuoverlo:
#   systemctl --user disable --now dxcm-bridge && rm ~/.config/systemd/user/dxcm-bridge.service
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
UNIT_DIR="$HOME/.config/systemd/user"
UNIT="$UNIT_DIR/dxcm-bridge.service"

mkdir -p "$UNIT_DIR"
cat > "$UNIT" <<EOF
[Unit]
Description=DX Cluster Map UDP bridge (WSJT-X -> WavelogGate)
After=network.target

[Service]
ExecStart=/usr/bin/python3 -u "$ROOT/udp_bridge.py"
Restart=on-failure
RestartSec=2

[Install]
WantedBy=default.target
EOF

systemctl --user daemon-reload
systemctl --user enable --now dxcm-bridge.service
echo "✓ Ponte UDP autonomo attivo (2237 -> WavelogGate 2238, copia vista 2240, controllo 2241)"
systemctl --user --no-pager status dxcm-bridge.service | head -8
