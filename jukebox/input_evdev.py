"""Raspberry Pi keyboard input: read /dev/input directly and grab it exclusively.

Grabbing (EVIOCGRAB) means key presses reach only this program: the Linux
console, Ctrl+Alt+Del, VT switching, SysRq and logind never see them.
Keyboards are re-scanned every couple of seconds, so unplugging/replugging or
adding a second keyboard just works.
"""

from __future__ import annotations

import logging
import select
import threading
import time

import evdev
from evdev import ecodes as e

log = logging.getLogger("jukebox.input")

RESCAN_SECONDS = 2.0


def _build_keymap() -> dict[int, str]:
    m: dict[int, str] = {}
    for ch in "abcdefghijklmnopqrstuvwxyz":
        m[getattr(e, f"KEY_{ch.upper()}")] = ch
    for d in "0123456789":
        m[getattr(e, f"KEY_{d}")] = d
        m[getattr(e, f"KEY_KP{d}")] = d
    m.update({
        e.KEY_SPACE: "space",
        e.KEY_ENTER: "enter",
        e.KEY_KPENTER: "enter",
        e.KEY_ESC: "esc",
        e.KEY_UP: "up",
        e.KEY_DOWN: "down",
        e.KEY_LEFTCTRL: "ctrl",
        e.KEY_RIGHTCTRL: "ctrl",
        e.KEY_LEFTALT: "alt",
        e.KEY_RIGHTALT: "alt",
        e.KEY_LEFTSHIFT: "shift",
        e.KEY_RIGHTSHIFT: "shift",
        e.KEY_LEFTMETA: "meta",
        e.KEY_RIGHTMETA: "meta",
        e.KEY_CAPSLOCK: "capslock",
    })
    return m


KEYMAP = _build_keymap()


class EvdevInput(threading.Thread):
    def __init__(self, post):
        super().__init__(daemon=True, name="evdev-input")
        self.post = post
        self.devices: dict[str, evdev.InputDevice] = {}
        # Per device, how many times each logical key is down (left+right ctrl both map to "ctrl").
        self.down: dict[str, dict[str, int]] = {}
        self.ignored: set[str] = set()

    def run(self) -> None:
        last_scan = 0.0
        while True:
            try:
                now = time.monotonic()
                if now - last_scan >= RESCAN_SECONDS:
                    last_scan = now
                    self._scan()
                if not self.devices:
                    time.sleep(0.5)
                    continue
                ready, _, _ = select.select(list(self.devices.values()), [], [], 0.5)
                for dev in ready:
                    self._read(dev)
            except Exception:
                log.exception("input loop error")
                time.sleep(0.5)

    def _scan(self) -> None:
        for path in evdev.list_devices():
            if path in self.devices or path in self.ignored:
                continue
            try:
                dev = evdev.InputDevice(path)
            except OSError:
                continue
            keys = dev.capabilities().get(e.EV_KEY, [])
            if not keys:
                self.ignored.add(path)
                dev.close()
                continue
            try:
                dev.grab()
            except OSError as err:
                log.warning("could not grab %s (%s): %s", path, dev.name, err)
                dev.close()
                continue
            log.info("grabbed input device %s: %s", path, dev.name)
            self.devices[path] = dev
            self.down[path] = {}
        # forget ignored paths that disappeared so a new device on that path gets checked
        existing = set(evdev.list_devices())
        self.ignored &= existing

    def _read(self, dev: evdev.InputDevice) -> None:
        path = dev.path
        try:
            events = list(dev.read())
        except OSError:
            self._drop(path)
            return
        down = self.down[path]
        for ev in events:
            if ev.type != e.EV_KEY or ev.value == 2:  # 2 = auto-repeat
                continue
            key = KEYMAP.get(ev.code, f"other:{ev.code}")
            if ev.value == 1:
                down[key] = down.get(key, 0) + 1
                if down[key] == 1:
                    self.post(("key", key, True))
            elif ev.value == 0 and down.get(key):
                down[key] -= 1
                if down[key] == 0:
                    del down[key]
                    self.post(("key", key, False))

    def _drop(self, path: str) -> None:
        dev = self.devices.pop(path, None)
        held = self.down.pop(path, {})
        log.info("input device %s went away", path)
        if dev:
            try:
                dev.close()
            except Exception:
                pass
        for key in held:
            self.post(("key", key, False))
