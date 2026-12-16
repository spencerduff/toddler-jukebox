"""PC simulator input: read keys from the terminal.

Terminals only report characters (no key-up, no holding), so each key is sent
as an instant press+release. Special keys:
    `  or  F12   simulate holding the parent-mode combo for its full hold time
    ~            simulate a palm smash (several keys at once)
    Ctrl+C       quit the simulator
"""

from __future__ import annotations

import logging
import sys
import threading
import time

log = logging.getLogger("jukebox.input")

HELP = (
    "Simulator keys: A-Z/0-9 songs, Space pause, Enter shuffle, "
    "` (backtick) or F12 = hold parent combo, ~ = palm smash, Ctrl+C quit.\n"
    "Parent mode: Up/Down volume, H help, O speaker, B bluetooth on/off, I address, "
    "S S shutdown, R R reboot, Q Q quit, Esc back."
)


class TerminalInput(threading.Thread):
    def __init__(self, post, combo=("ctrl", "alt", "p"), hold_seconds=3.0):
        super().__init__(daemon=True, name="terminal-input")
        self.post = post
        self.combo = list(combo)
        self.hold = hold_seconds

    def tap(self, key: str) -> None:
        self.post(("key", key, True))
        self.post(("key", key, False))

    def hold_combo(self) -> None:
        print(f"[sim] holding {'+'.join(self.combo)} for {self.hold + 0.3:.1f}s", flush=True)
        for k in self.combo:
            self.post(("key", k, True))
        time.sleep(self.hold + 0.3)
        for k in reversed(self.combo):
            self.post(("key", k, False))

    def smash(self) -> None:
        keys = ["f", "g", "h", "j", "space", "v", "b"]
        for k in keys:
            self.post(("key", k, True))
        time.sleep(0.15)
        for k in keys:
            self.post(("key", k, False))

    def handle(self, key: str | None) -> None:
        if key is None:
            return
        if key == "combo":
            self.hold_combo()
        elif key == "smash":
            self.smash()
        else:
            self.tap(key)

    def run(self) -> None:
        print(HELP, flush=True)
        if sys.platform == "win32":
            self._run_windows()
        else:
            self._run_posix()

    def _run_windows(self) -> None:
        import msvcrt

        while True:
            ch = msvcrt.getwch()
            if ch in ("\x00", "\xe0"):
                code = msvcrt.getwch()
                self.handle({"H": "up", "P": "down", "\x86": "combo"}.get(code, f"other:{ord(code)}"))
            elif ch == "\x03":
                self.post(("quit", 0))
                return
            else:
                self.handle(_char_key(ch))

    def _run_posix(self) -> None:
        import select
        import termios
        import tty

        fd = sys.stdin.fileno()
        old = termios.tcgetattr(fd)
        try:
            tty.setcbreak(fd)
            while True:
                ch = sys.stdin.read(1)
                if ch == "\x1b":
                    seq = ""
                    while select.select([sys.stdin], [], [], 0.05)[0]:
                        seq += sys.stdin.read(1)
                    if not seq:
                        self.handle("esc")
                    else:
                        self.handle({"[A": "up", "[B": "down", "[24~": "combo"}.get(seq, "other:esc-seq"))
                elif ch in ("\x03", ""):
                    self.post(("quit", 0))
                    return
                else:
                    self.handle(_char_key(ch))
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)


def _char_key(ch: str) -> str:
    if ch in ("\r", "\n"):
        return "enter"
    if ch == " ":
        return "space"
    if ch == "\x1b":
        return "esc"
    if ch == "`":
        return "combo"
    if ch == "~":
        return "smash"
    c = ch.lower()
    if len(c) == 1 and (c.isascii() and c.isalnum()):
        return c
    return f"other:{ord(ch)}"
