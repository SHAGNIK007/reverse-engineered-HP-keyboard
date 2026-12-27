#!/usr/bin/env bash
set -euo pipefail

SRC_DIR="$(cd "$(dirname "$0")" && pwd)"
OPT_DIR="/opt/hp-kbd-fx"
UNIT="/etc/systemd/system/hp-kbd-fx.service"
USER_NAME="${SUDO_USER:-$(id -un)}"
USER_HOME="$(getent passwd "$USER_NAME" | cut -d: -f6)"

if [ "${1:-}" = "--uninstall" ]; then
  echo "Disabling and removing hp-kbd-fx service..."
  systemctl disable --now hp-kbd-fx.service 2>/dev/null || true
  rm -f "$UNIT"
  rm -rf "$OPT_DIR"
  systemctl daemon-reload
  rm -f "$USER_HOME/.local/bin/kbdfx"
  echo "Uninstalled."
  exit 0
fi

echo "[1/4] Installing root-owned daemon script to $OPT_DIR..."
mkdir -p "$OPT_DIR"
install -o root -g root -m 0755 "$SRC_DIR/hp_kbd_fx.py" "$OPT_DIR/hp_kbd_fx.py"

echo "[2/4] Installing systemd service..."
install -o root -g root -m 0644 "$SRC_DIR/hp-kbd-fx.service" "$UNIT"
sed -i "s|--user [^ ]*|--user $USER_NAME|" "$UNIT"

echo "[3/4] Symlinking kbdfx client to $USER_HOME/.local/bin/kbdfx..."
mkdir -p "$USER_HOME/.local/bin"
ln -sf "$SRC_DIR/kbdfx" "$USER_HOME/.local/bin/kbdfx"
chown -h "$USER_NAME:$USER_NAME" "$USER_HOME/.local/bin/kbdfx"

echo "[4/4] Enabling and starting hp-kbd-fx.service..."
systemctl daemon-reload
systemctl enable --now hp-kbd-fx.service
systemctl --no-pager status hp-kbd-fx.service | head -n 12

echo ""
echo "Installed! Breathing starts automatically at boot."
echo "Switch patterns without sudo using: kbdfx next   (or Super+Alt+B / Super+Alt+Shift+B)"
