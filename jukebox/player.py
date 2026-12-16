"""Audio playback through a long-lived mpv process controlled over JSON IPC.

Two IPC connections are used: one for request/response commands (events
disabled on it) and one that only listens for events. That avoids ever
reading and writing the same handle from two threads (which deadlocks on
Windows named pipes).
"""

from __future__ import annotations

import itertools
import json
import logging
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time

log = logging.getLogger("jukebox.player")

IS_WINDOWS = sys.platform == "win32"


class PlayerError(Exception):
    pass


def find_mpv() -> str:
    found = shutil.which("mpv")
    if found:
        return found
    if IS_WINDOWS:
        for base in (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("LOCALAPPDATA", "")):
            for sub in ("MPV Player", "mpv"):
                p = os.path.join(base, sub, "mpv.exe")
                if os.path.isfile(p):
                    return p
    return "mpv"


class _Conn:
    """A line-oriented connection to mpv's IPC server."""

    def __init__(self, path: str, timeout: float | None):
        if IS_WINDOWS:
            self._f = open(path, "r+b", buffering=0)
            self._sock = None
        else:
            self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self._sock.settimeout(timeout)
            self._sock.connect(path)
            self._f = None
        self._buf = b""

    def send(self, obj: dict) -> None:
        data = (json.dumps(obj) + "\n").encode()
        if self._sock:
            self._sock.sendall(data)
        else:
            self._f.write(data)

    def readline(self) -> bytes:
        while b"\n" not in self._buf:
            chunk = self._sock.recv(4096) if self._sock else self._f.read(4096)
            if not chunk:
                raise EOFError("mpv IPC closed")
            self._buf += chunk
        line, self._buf = self._buf.split(b"\n", 1)
        return line

    def close(self) -> None:
        try:
            (self._sock or self._f).close()
        except Exception:
            pass


class MpvPlayer:
    def __init__(self, post, mpv_path: str | None = None, fade_ms: int = 150, extra_args=()):
        """post(event_tuple) is called from a background thread for:
        ("finished", token) when a clip ends (naturally or with an error)
        ("player_died",)     when mpv goes away
        """
        self.post = post
        self.mpv_path = mpv_path or find_mpv()
        self.fade_ms = fade_ms
        self.extra_args = list(extra_args)
        self.proc: subprocess.Popen | None = None
        self.cmd: _Conn | None = None
        self.evt: _Conn | None = None
        self._req = itertools.count(1)
        self._tokens = itertools.count(1)
        self._entry_to_token: dict[int, int] = {}
        self._lock = threading.Lock()
        self.volume = 100
        self._generation = 0

    # ------------------------------------------------------------------ process

    def start(self) -> None:
        self._generation += 1
        if IS_WINDOWS:
            ipc = rf"\\.\pipe\jukebox-mpv-{os.getpid()}-{self._generation}"
        else:
            ipc = os.path.join(tempfile.gettempdir(), f"jukebox-mpv-{os.getpid()}-{self._generation}.sock")
            try:
                os.unlink(ipc)
            except FileNotFoundError:
                pass
        args = [
            self.mpv_path,
            "--idle=yes",
            "--no-video",
            "--no-terminal",
            "--no-config",
            "--keep-open=no",
            "--gapless-audio=no",
            "--audio-display=no",
            "--volume-max=100",
            f"--volume={self.volume}",
            f"--input-ipc-server={ipc}",
            *self.extra_args,
        ]
        log.info("starting mpv: %s", " ".join(args))
        flags = subprocess.CREATE_NO_WINDOW if IS_WINDOWS else 0
        self.proc = subprocess.Popen(
            args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=flags,
        )
        self.cmd = self._connect(ipc, timeout=3.0)
        self.evt = self._connect(ipc, timeout=None)
        self._command("disable_event", "all")
        self._entry_to_token.clear()
        gen = self._generation
        threading.Thread(target=self._event_loop, args=(self.evt, gen), daemon=True, name="mpv-events").start()

    def _connect(self, ipc: str, timeout: float | None) -> _Conn:
        deadline = time.monotonic() + 10
        while True:
            try:
                return _Conn(ipc, timeout=timeout)
            except OSError:  # not created yet, or (Windows) pipe instance busy
                if self.proc.poll() is not None:
                    raise PlayerError(f"mpv exited with code {self.proc.returncode}")
                if time.monotonic() > deadline:
                    raise PlayerError("timed out connecting to mpv")
                time.sleep(0.05)

    def restart(self) -> None:
        self.close()
        self.start()

    def close(self) -> None:
        self._generation += 1  # the old event thread must not report "player_died"
        # Kill mpv first: on Windows, closing a pipe handle while another thread
        # is blocked reading it would hang, but the read ends once mpv is gone.
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=3)
        self.proc = None
        for c in (self.cmd, self.evt):
            if c:
                c.close()
        self.cmd = self.evt = None

    # ------------------------------------------------------------------ IPC

    def _command(self, *args):
        if not self.cmd:
            raise PlayerError("mpv not running")
        rid = next(self._req)
        with self._lock:
            try:
                self.cmd.send({"command": list(args), "request_id": rid})
                while True:
                    msg = json.loads(self.cmd.readline())
                    if msg.get("request_id") == rid:
                        break
            except (OSError, EOFError, ValueError) as e:
                raise PlayerError(f"mpv IPC failed: {e}") from e
        if msg.get("error") != "success":
            raise PlayerError(f"mpv {args[0]}: {msg.get('error')}")
        return msg.get("data")

    def _event_loop(self, conn: _Conn, gen: int) -> None:
        try:
            while True:
                msg = json.loads(conn.readline())
                if msg.get("event") != "end-file":
                    continue
                if msg.get("reason") not in ("eof", "error"):
                    continue  # "stop"/"quit"/"redirect": we caused it
                entry = msg.get("playlist_entry_id")
                if msg.get("reason") == "error":
                    log.warning("mpv could not play entry %s: %s", entry, msg.get("file_error"))
                self.post(("finished_entry", gen, entry))
        except Exception as e:
            if gen == self._generation:
                log.error("mpv event stream ended: %s", e)
                self.post(("player_died",))

    def token_for(self, gen: int, entry) -> int | None:
        """Called on the main thread: map an mpv playlist entry to our token."""
        if gen != self._generation:
            return None
        return self._entry_to_token.pop(entry, None)

    # ------------------------------------------------------------------ audio API used by core

    def play(self, path) -> int:
        token = next(self._tokens)
        # Older entries were replaced; their late end-file events should map to nothing.
        self._entry_to_token.clear()
        self._command("set_property", "pause", False)
        data = self._command("loadfile", str(path), "replace")
        entry = data.get("playlist_entry_id") if isinstance(data, dict) else None
        if entry is None:
            try:
                entry = self._command("get_property", "playlist/0/id")
            except PlayerError:
                entry = None
        if entry is None:
            # couldn't identify it; report it finished so the jukebox never waits forever
            log.warning("could not identify playlist entry for %s", path)
            self.post(("finished", token))
        else:
            self._entry_to_token[entry] = token
        log.info("play %s", path)
        return token

    def stop(self, fade: bool) -> None:
        if fade and self.fade_ms > 0 and self.volume > 0:
            steps = 6
            for i in range(steps - 1, 0, -1):
                self._command("set_property", "volume", self.volume * i / steps)
                time.sleep(self.fade_ms / 1000 / steps)
        self._command("stop")
        self._command("set_property", "pause", False)
        if fade:
            self._command("set_property", "volume", self.volume)

    def set_paused(self, paused: bool) -> None:
        self._command("set_property", "pause", paused)

    def set_volume(self, percent: int) -> None:
        self.volume = percent
        self._command("set_property", "volume", percent)

    def reload_output(self) -> None:
        """Reopen the audio device (after the default speaker changed)."""
        try:
            self._command("ao-reload")
        except PlayerError as e:
            log.debug("ao-reload: %s", e)
