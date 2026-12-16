"""Power actions, network address, persistent state, systemd notifications."""

from __future__ import annotations

import json
import logging
import os
import socket
import subprocess
from pathlib import Path

log = logging.getLogger("jukebox.system")

QUIT_EXIT_CODE = 99  # the systemd unit does not restart on this code


def ip_address() -> str | None:
    """The LAN address of the default route. No packet is sent."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))  # TEST-NET address; UDP connect only picks a route
            ip = s.getsockname()[0]
            return None if ip.startswith("127.") or ip == "0.0.0.0" else ip
    except OSError:
        return None


class PiSystem:
    def shutdown(self) -> None:
        subprocess.Popen(["sudo", "-n", "/usr/bin/systemctl", "poweroff"])

    def reboot(self) -> None:
        subprocess.Popen(["sudo", "-n", "/usr/bin/systemctl", "reboot"])

    def quit(self) -> None:
        raise SystemExit(QUIT_EXIT_CODE)

    def ip_address(self) -> str | None:
        return ip_address()


class SimSystem:
    def shutdown(self) -> None:
        print("[sim] would SHUT DOWN the Pi now", flush=True)
        raise SystemExit(0)

    def reboot(self) -> None:
        print("[sim] would REBOOT the Pi now", flush=True)
        raise SystemExit(0)

    def quit(self) -> None:
        print("[sim] would quit to the console now", flush=True)
        raise SystemExit(QUIT_EXIT_CODE)

    def ip_address(self) -> str | None:
        return ip_address()


class JsonStore:
    """State file written directly (PC simulator)."""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def load(self) -> dict:
        try:
            data = json.loads(self.path.read_text())
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def save(self, data: dict) -> None:
        tmp = self.path.with_name(self.path.name + ".tmp")
        with open(tmp, "w") as f:
            json.dump(data, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)
        log.info("saved state %s", data)


class HelperStore(JsonStore):
    """State on the Pi's boot partition, which stays writable while the root
    filesystem is read-only. Writing needs root, so it goes through a tiny
    sudo-allowed helper that writes atomically and syncs."""

    HELPER = "/usr/local/bin/jukebox-save-state"

    def save(self, data: dict) -> None:
        r = subprocess.run(
            ["sudo", "-n", self.HELPER], input=json.dumps(data), text=True,
            capture_output=True, timeout=10,
        )
        if r.returncode != 0:
            raise OSError(f"save helper failed: {r.stderr.strip()}")
        log.info("saved state %s", data)


def sd_notify(message: str) -> None:
    """Tell systemd we're alive (READY=1 / WATCHDOG=1). No-op elsewhere."""
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr or not hasattr(socket, "AF_UNIX"):
        return
    if addr.startswith("@"):
        addr = "\0" + addr[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.connect(addr)
            s.sendall(message.encode())
    except OSError as e:
        log.debug("sd_notify failed: %s", e)
