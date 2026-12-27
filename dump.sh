#!/usr/bin/env bash
set -euo pipefail

OUT="$(cd "$(dirname "$0")" && pwd)"
OWNER="${SUDO_USER:-$(id -un)}"

mkdir -p "$OUT/acpi" "$OUT/bmof" "$OUT/ec"

echo "[1/4] Checking iasl (acpica-tools)..."
if ! command -v iasl >/dev/null 2>&1; then
  apt-get update -qq
  apt-get install -y acpica-tools
fi

echo "[2/4] Copying ACPI tables (DSDT + SSDT*)..."
cp /sys/firmware/acpi/tables/DSDT "$OUT/acpi/DSDT.dat"
for f in /sys/firmware/acpi/tables/SSDT*; do
  cp "$f" "$OUT/acpi/$(basename "$f").dat"
done

echo "[3/4] Copying WMI BMOF descriptors..."
for f in /sys/bus/wmi/devices/05901221-D566-11D1-B2F0-00A0C9062910*/bmof; do
  dir="$(basename "$(dirname "$f")")"
  cp "$f" "$OUT/bmof/${dir}.bmf"
done

echo "[4/4] Capturing read-only EC RAM snapshots (no writes!)..."
if modprobe ec_sys 2>/dev/null && [ -r /sys/kernel/debug/ec/ec0/io ]; then
  for state in off dim bright; do
    read -r -p "Press F4 until keyboard backlight is ${state^^}, then press Enter..."
    cp /sys/kernel/debug/ec/ec0/io "$OUT/ec/${state}_1.bin"
    sleep 1
    cp /sys/kernel/debug/ec/ec0/io "$OUT/ec/${state}_2.bin"
    echo "  Captured ${state} (2 samples)."
  done
  # Second round to eliminate slow drift registers
  read -r -p "Bonus pass: press F4 back to OFF, then press Enter..."
  cp /sys/kernel/debug/ec/ec0/io "$OUT/ec/off_3.bin"
  echo "  Captured off_3."
else
  echo "  ec_sys read-only interface unavailable (possibly Secure Boot/lockdown)."
fi

chown -R "$OWNER:$OWNER" "$OUT"
echo "Done! All files saved under $OUT"
