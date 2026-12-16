#!/bin/bash
# One-time Raspberry Pi setup for the Toddler Jukebox. Run as root
# (deploy.ps1 -Setup does this for you). Safe to run again.
set -euo pipefail

if [ "$(id -u)" != 0 ]; then echo "run as root" >&2; exit 1; fi
if [ "$(findmnt -no FSTYPE /)" = "overlay" ]; then
    echo "Read-only protection is on. Run: sudo jukebox-protect off   (reboots), then retry." >&2
    exit 1
fi

HERE="$(cd "$(dirname "$0")" && pwd)"
JB_USER=jukebox

echo "== packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends \
    python3 python3-evdev mpv \
    pipewire pipewire-pulse pipewire-alsa wireplumber libspa-0.2-bluetooth pulseaudio-utils \
    bluez alsa-utils

echo "== user"
if ! id "$JB_USER" >/dev/null 2>&1; then
    useradd --create-home --shell /usr/sbin/nologin "$JB_USER"
fi
for g in audio input video bluetooth; do
    getent group "$g" >/dev/null && usermod -aG "$g" "$JB_USER"
done
loginctl enable-linger "$JB_USER"

echo "== helper scripts"
install -m 0755 "$HERE/jukebox-protect" /usr/local/bin/jukebox-protect
install -m 0755 "$HERE/jukebox-install" /usr/local/bin/jukebox-install
install -m 0755 "$HERE/jukebox-save-state" /usr/local/bin/jukebox-save-state
install -m 0755 "$HERE/bt-pair.sh" /usr/local/bin/jukebox-bt-pair

cat > /etc/sudoers.d/jukebox <<EOF
$JB_USER ALL=(root) NOPASSWD: /usr/bin/systemctl poweroff, /usr/bin/systemctl reboot, /usr/local/bin/jukebox-save-state
EOF
chmod 0440 /etc/sudoers.d/jukebox
visudo -cf /etc/sudoers.d/jukebox

echo "== audio: PipeWire for the jukebox user, Bluetooth without a logged-in seat"
systemctl --global enable pipewire.socket pipewire-pulse.socket wireplumber.service || true
# WirePlumber 0.4 (Bookworm)
mkdir -p /etc/wireplumber/bluetooth.lua.d
cat > /etc/wireplumber/bluetooth.lua.d/80-jukebox-headless.lua <<'EOF'
bluez_monitor.properties["with-logind"] = false
EOF
# WirePlumber 0.5 (Trixie and later)
mkdir -p /etc/wireplumber/wireplumber.conf.d
cat > /etc/wireplumber/wireplumber.conf.d/80-jukebox-headless.conf <<'EOF'
wireplumber.profiles = {
  main = {
    monitor.bluez.seat-monitoring = disabled
  }
}
EOF
systemctl enable bluetooth

echo "== toddler-proofing the OS"
# Ctrl+Alt+Del must never reboot (the jukebox also grabs the keyboard; this is belt and braces)
systemctl mask ctrl-alt-del.target
# Ignore power/sleep/suspend keys some keyboards have
mkdir -p /etc/systemd/logind.conf.d
cat > /etc/systemd/logind.conf.d/90-jukebox.conf <<'EOF'
[Login]
HandlePowerKey=ignore
HandlePowerKeyLongPress=ignore
HandleRebootKey=ignore
HandleRebootKeyLongPress=ignore
HandleSuspendKey=ignore
HandleSuspendKeyLongPress=ignore
HandleHibernateKey=ignore
HandleHibernateKeyLongPress=ignore
HandleLidSwitch=ignore
EOF
# No magic SysRq
echo "kernel.sysrq = 0" > /etc/sysctl.d/90-jukebox.conf
# Hardware watchdog: if the whole Pi ever freezes, it reboots itself
mkdir -p /etc/systemd/system.conf.d
cat > /etc/systemd/system.conf.d/90-jukebox-watchdog.conf <<'EOF'
[Manager]
RuntimeWatchdogSec=15s
RebootWatchdogSec=2min
EOF

echo "== make sure the headphone jack is enabled"
CONFIG_TXT=/boot/firmware/config.txt; [ -f "$CONFIG_TXT" ] || CONFIG_TXT=/boot/config.txt
if ! grep -qE '^\s*dtparam=audio=on' "$CONFIG_TXT"; then
    echo "dtparam=audio=on" >> "$CONFIG_TXT"
fi

echo "== keep the boot partition writable (volume setting is saved there)"
sed -i -E 's#^(\S+\s+/boot(/firmware)?\s+\S+\s+)defaults,ro#\1defaults#' /etc/fstab

echo "setup done"
