#!/bin/bash
# Pair a Bluetooth speaker with the jukebox. Run over ssh with read-only
# protection OFF (pairing must be saved to the SD card):
#   ssh -t user@jukebox.local sudo jukebox-bt-pair
set -euo pipefail

if [ "$(findmnt -no FSTYPE /)" = "overlay" ]; then
    echo "Read-only protection is on; the pairing would be forgotten at reboot."
    echo "Run: sudo jukebox-protect off   (it reboots), then run this again."
    exit 1
fi

echo "Put the speaker in pairing mode now. Scanning for 20 seconds..."
bluetoothctl power on >/dev/null
bluetoothctl --timeout 20 scan on >/dev/null || true
echo
echo "Devices found:"
bluetoothctl devices | sed 's/^Device /  /'
echo
read -rp "MAC address of your speaker (e.g. AA:BB:CC:DD:EE:FF): " MAC
MAC="${MAC^^}"
[[ "$MAC" =~ ^([0-9A-F]{2}:){5}[0-9A-F]{2}$ ]] || { echo "that doesn't look like a MAC address"; exit 1; }

bluetoothctl pair "$MAC"
bluetoothctl trust "$MAC"
bluetoothctl connect "$MAC" || true
echo
echo "Paired. The jukebox will use it whenever it's on (it retries every 20 s)."
echo "Optional: put  bluetooth_mac = \"$MAC\"  under [audio] in config.toml to only ever use this one."
echo "When done: sudo jukebox-protect on"
