"""Speaker selection.

PipeWireOutputs (Pi): polls `pactl list short sinks` every few seconds, picks
the speaker to use (parent's choice if it's connected, otherwise the first
available in output_priority), makes it the default sink, and keeps trying to
reconnect paired Bluetooth speakers in the background.

Bluetooth can be switched off (parent mode, B). Then the speaker is
disconnected, the Pi's Bluetooth radio is powered off so the speaker can't
connect back on its own, and no reconnects are attempted, which leaves the
speaker free for phones and TVs.

NullOutputs (PC simulator): a single "default" speaker.
"""

from __future__ import annotations

import logging
import re
import subprocess
import threading
import time

log = logging.getLogger("jukebox.outputs")

POLL_SECONDS = 3.0
BT_RETRY_SECONDS = 20.0
ORDER = ("bluetooth", "usb", "jack", "hdmi")


def classify_sink(name: str) -> str:
    n = name.lower()
    if n.startswith("bluez_"):
        return "bluetooth"
    if ".usb-" in n or n.startswith("alsa_output.usb"):
        return "usb"
    if "hdmi" in n:
        return "hdmi"
    if "bcm2835" in n or "headphones" in n or "analog" in n:
        return "jack"
    return "usb" if "usb" in n else "jack"


def _run(args: list[str], timeout: float = 5.0) -> str:
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return r.stdout
    except (OSError, subprocess.TimeoutExpired) as e:
        log.debug("%s failed: %s", args[0], e)
        return ""


class NullOutputs:
    def start(self) -> None:
        pass

    def available(self) -> list[str]:
        return ["default"]

    def current(self) -> str | None:
        return "default"

    def prefer(self, kind: str) -> None:
        pass

    def set_bluetooth(self, enabled: bool) -> None:
        log.info("(sim) bluetooth %s", "on" if enabled else "off")


class PipeWireOutputs(threading.Thread):
    def __init__(self, priority, bluetooth_mac: str = "", on_change=None):
        super().__init__(daemon=True, name="outputs")
        self.priority = [p for p in priority if p in ORDER] or list(ORDER)
        self.bluetooth_mac = bluetooth_mac
        self.on_change = on_change  # called (from this thread) when the speaker changes
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._sinks: dict[str, str] = {}  # kind -> sink name (first of each kind)
        self._current_kind: str | None = None
        self._current_sink: str | None = None
        self._preferred: str | None = None
        self._bt_next_try = 0.0
        self._bt_enabled = True
        self._bt_applied: bool | None = None  # radio state last set by us

    # -------------------------------------------------------- API (main thread)

    def available(self) -> list[str]:
        with self._lock:
            return [k for k in ORDER if k in self._sinks]

    def current(self) -> str | None:
        with self._lock:
            return self._current_kind

    def prefer(self, kind: str) -> None:
        with self._lock:
            self._preferred = kind
        self._wake.set()

    def set_bluetooth(self, enabled: bool) -> None:
        """On: power the radio up and keep reconnecting. Off: disconnect,
        power the radio down and leave the speaker alone."""
        with self._lock:
            self._bt_enabled = bool(enabled)
        self._wake.set()

    # -------------------------------------------------------- worker thread

    def run(self) -> None:
        while True:
            try:
                self._poll()
            except Exception:
                log.exception("outputs poll failed")
            self._wake.wait(POLL_SECONDS)
            self._wake.clear()

    def _poll(self) -> None:
        sinks: dict[str, str] = {}
        for line in _run(["pactl", "list", "short", "sinks"]).splitlines():
            parts = line.split("\t")
            if len(parts) >= 2:
                sinks.setdefault(classify_sink(parts[1]), parts[1])
        with self._lock:
            self._sinks = sinks
            preferred = self._preferred
            bt_enabled = self._bt_enabled

        now = time.monotonic()
        if not bt_enabled:
            # Turn the radio off on the change, and again if the speaker shows up anyway.
            if self._bt_applied is not False or ("bluetooth" in sinks and now >= self._bt_next_try):
                self._bt_next_try = now + BT_RETRY_SECONDS
                self._bluetooth_off()
                self._bt_applied = False
            sinks.pop("bluetooth", None)
            with self._lock:
                self._sinks = sinks
        bt_switched_on = bt_enabled and self._bt_applied is not True
        if bt_switched_on:
            self._bt_applied = True
            _run(["bluetoothctl", "power", "on"])

        target = None
        if preferred in sinks:
            target = preferred
        else:
            for kind in self.priority:
                if kind in sinks:
                    target = kind
                    break
            if target is None and sinks:
                target = next(k for k in ORDER if k in sinks)

        if target and sinks[target] != self._current_sink:
            self._select(target, sinks[target])

        # Keep trying Bluetooth while it's missing and would beat what we're using now.
        bt_ranks_higher = "bluetooth" in self.priority and (
            target not in self.priority
            or self.priority.index("bluetooth") < self.priority.index(target)
        )
        want_bt = bt_enabled and "bluetooth" not in sinks and (preferred == "bluetooth" or bt_ranks_higher)
        if bt_switched_on or (want_bt and now >= self._bt_next_try):
            self._bt_next_try = now + BT_RETRY_SECONDS
            self._connect_bluetooth()

    def _select(self, kind: str, sink: str) -> None:
        log.info("speaker -> %s (%s)", kind, sink)
        _run(["pactl", "set-default-sink", sink])
        _run(["pactl", "set-sink-mute", sink, "0"])
        _run(["pactl", "set-sink-volume", sink, "100%"])
        with self._lock:
            self._current_kind = kind
            self._current_sink = sink
        if self.on_change:
            self.on_change(kind)

    def _connect_bluetooth(self) -> None:
        macs = [self.bluetooth_mac] if self.bluetooth_mac else self._paired_devices()
        for mac in macs:
            log.info("trying bluetooth connect %s", mac)
            out = _run(["bluetoothctl", "connect", mac], timeout=15.0)
            if "Connection successful" in out:
                log.info("bluetooth connected %s", mac)
                return

    def _bluetooth_off(self) -> None:
        log.info("bluetooth off: disconnecting and powering the radio down")
        for mac in self._connected_devices():
            _run(["bluetoothctl", "disconnect", mac], timeout=10.0)
        _run(["bluetoothctl", "power", "off"])

    @staticmethod
    def _connected_devices() -> list[str]:
        out = _run(["bluetoothctl", "devices", "Connected"])
        return re.findall(r"Device ((?:[0-9A-F]{2}:){5}[0-9A-F]{2})", out, re.I)

    @staticmethod
    def _paired_devices() -> list[str]:
        out = _run(["bluetoothctl", "devices", "Paired"]) or _run(["bluetoothctl", "paired-devices"])
        return re.findall(r"Device ((?:[0-9A-F]{2}:){5}[0-9A-F]{2})", out, re.I)
