"""The jukebox brain: a pure state machine.

No I/O happens here. Everything the outside world does is injected:
  audio    - play(path) -> token, stop(fade), set_paused(bool), set_volume(percent)
  outputs  - available() -> [kind], current() -> kind|None, prefer(kind), set_bluetooth(bool)
  system   - shutdown(), reboot(), quit(), ip_address() -> str|None
  store    - load() -> dict, save(dict)
  library  - song(key), intro(key), system(name) -> path|None

The main loop feeds it key_down / key_up / on_finished / tick with a monotonic
clock, which makes it fully testable with a fake clock (see tests/).
"""

from __future__ import annotations

import logging
import math
import random

from . import SONG_KEYS
from .config import Settings

log = logging.getLogger("jukebox.core")

KID = "kid"
PARENT = "parent"

# Keys that never count as "another key held" (caps insensitivity: Shift+A is just A).
CASE_KEYS = {"shift", "capslock"}
# While one of these is held in parent mode, keys are treated as part of the unlock combo.
COMBO_MODIFIERS = {"ctrl", "alt", "meta"}

VOLUME_MIN = 1
VOLUME_MAX = 10
ACTION_DELAY = 2.5  # seconds between "Shutting down" prompt and doing it
ACTIONS = {"s": "shutdown", "r": "reboot", "q": "quit"}


class Jukebox:
    def __init__(self, settings: Settings, library, audio, outputs, system, store, rng=None):
        self.s = settings
        self.lib = library
        self.audio = audio
        self.outputs = outputs
        self.system = system
        self.store = store
        self.rng = rng or random.Random()

        self.mode = KID
        self.held: dict[str, float] = {}  # key -> time it went down

        # playback
        self.kind: str | None = None  # None (idle) | "track" | "shuffle" | "speech"
        self.current_key: str | None = None
        self.token = None  # token of the clip currently loaded in the player
        self.queue: list = []  # clips still to play in this sequence
        self.queue_gap = 0.0
        self.next_at: float | None = None  # when to start queue[0]
        self.paused = False
        self.last_switch = -math.inf
        self.last_space = -math.inf
        self.shuffle_order: list[str] = []
        self.last_shuffle_key: str | None = None

        # unlock combo
        self.combo = frozenset(settings.combo)
        self.combo_since: float | None = None
        self.combo_armed = True

        # parent mode
        self.parent_last = 0.0
        self.confirm: tuple[str, float] | None = None
        self.pending_action: tuple[float, str] | None = None

        state = {}
        try:
            state = store.load() or {}
        except Exception:
            log.exception("could not load saved state; using defaults")
        level = state.get("volume_level", settings.default_level)
        self.volume = level if isinstance(level, int) and VOLUME_MIN <= level <= VOLUME_MAX else settings.default_level
        out = state.get("output")
        self.preferred_output = out if isinstance(out, str) else None
        bt = state.get("bluetooth", True)
        self.bluetooth_on = bt if isinstance(bt, bool) else True
        self.dirty = False

    # ------------------------------------------------------------------ lifecycle

    def start(self, now: float) -> None:
        self.audio.set_volume(self.volume_percent())
        self.outputs.set_bluetooth(self.bluetooth_on)
        if self.preferred_output:
            self.outputs.prefer(self.preferred_output)
        self._start_sequence("speech", [self.lib.system("chime")], 0.0, now)

    def volume_percent(self) -> int:
        return round(self.s.max_percent * self.volume / VOLUME_MAX)

    def player_reset(self, now: float) -> None:
        """The audio player was restarted; whatever was playing is gone."""
        self.token = None
        self._clear_playback()
        self.audio.set_volume(self.volume_percent())

    # ------------------------------------------------------------------ inputs

    def key_down(self, key: str, now: float) -> None:
        if key in self.held:  # auto-repeat or duplicate
            return
        others = [
            k for k, t in self.held.items()
            if k not in CASE_KEYS and now - t < self.s.stale_key_seconds
        ]
        self.held[key] = now
        self._update_combo(now)
        if self.pending_action:
            return
        if self.mode == PARENT:
            self._parent_key(key, now)
        else:
            self._kid_key(key, others, now)

    def key_up(self, key: str, now: float) -> None:
        self.held.pop(key, None)
        self._update_combo(now)

    def release_all(self, now: float) -> None:
        """A keyboard vanished: forget every held key."""
        self.held.clear()
        self._update_combo(now)

    def on_finished(self, token, now: float) -> None:
        if token is None or token != self.token:
            return  # stale event from something we already stopped
        self.token = None
        if self.queue:
            self.next_at = now + self.queue_gap
        elif self.kind == "shuffle":
            self._next_shuffle(now, gap=self.s.shuffle_gap)
        else:
            self._clear_playback()

    def tick(self, now: float) -> None:
        if (
            self.combo_since is not None
            and self.combo_armed
            and now - self.combo_since >= self.s.hold_seconds
        ):
            self.combo_armed = False
            self.combo_since = None
            if self.mode == KID:
                self._enter_parent(now)
            else:
                self._exit_parent(now)

        if self.pending_action and now >= self.pending_action[0]:
            action = self.pending_action[1]
            self.pending_action = None
            log.info("parent action: %s", action)
            getattr(self.system, action)()

        if self.mode == PARENT and not self.pending_action and now - self.parent_last > self.s.parent_timeout:
            log.info("parent mode timed out")
            self._exit_parent(now)

        if self.next_at is not None and not self.paused and now >= self.next_at and self.token is None:
            self.next_at = None
            self._play_next(now)

    # ------------------------------------------------------------------ kid mode

    def _kid_key(self, key: str, others: list[str], now: float) -> None:
        if key in CASE_KEYS:
            return
        if others:  # palm smash / chord / part of the unlock combo
            return
        if key in SONG_KEYS:
            if self.kind == "track" and self.current_key == key:
                if self.paused:  # her song is paused: pressing it again resumes
                    self.last_space = now
                    self._set_paused(False)
                return
            if now - self.last_switch < self.s.switch_cooldown:
                return
            self.last_switch = now
            self._play_track(key, now)
        elif key == "enter":
            if now - self.last_switch < self.s.switch_cooldown:
                return
            self.last_switch = now
            if self.kind != "shuffle":
                self.shuffle_order = []
            self._stop(fade=True)
            self._next_shuffle(now, gap=0.0)
        elif key == "space":
            if now - self.last_space < self.s.space_cooldown:
                return
            if self.kind in ("track", "shuffle"):
                self.last_space = now
                self._set_paused(not self.paused)
        # every other key: ignored

    def _play_track(self, key: str, now: float) -> None:
        self._stop(fade=True)
        song = self.lib.song(key)
        clips = [self.lib.intro(key), song] if song else [self.lib.system("boop")]
        if not song:
            log.warning("no song file for key %r", key)
        self._start_sequence("track", clips, self.s.intro_gap, now)
        self.current_key = key

    def _next_shuffle(self, now: float, gap: float) -> None:
        if not self.shuffle_order:
            keys = [k for k in SONG_KEYS if self.lib.song(k)]
            if not keys:
                self._start_sequence("speech", [self.lib.system("boop")], 0.0, now)
                return
            self.rng.shuffle(keys)
            if len(keys) > 1 and keys[0] == self.last_shuffle_key:
                keys[0], keys[1] = keys[1], keys[0]
            self.shuffle_order = keys
        key = self.shuffle_order.pop(0)
        self.last_shuffle_key = key
        self.kind = "shuffle"
        self.current_key = key
        self.queue = [self.lib.song(key)]
        self.queue_gap = 0.0
        self.next_at = now + gap
        if gap <= 0:
            self.next_at = None
            self._play_next(now)

    # ------------------------------------------------------------------ parent mode

    def _enter_parent(self, now: float) -> None:
        log.info("entering parent mode")
        self.mode = PARENT
        self.parent_last = now
        self.confirm = None
        self._stop(fade=True)
        self._speak(now, "parent_mode")

    def _exit_parent(self, now: float) -> None:
        log.info("leaving parent mode")
        self.mode = KID
        self.confirm = None
        self._save()
        self._speak(now, "kid_mode")
        # don't let the combo's own key presses count as a song switch
        self.last_switch = now

    def _parent_key(self, key: str, now: float) -> None:
        self.parent_last = now
        if key in CASE_KEYS or any(m in self.held for m in COMBO_MODIFIERS):
            return  # combo in progress
        if key in ACTIONS:
            action = ACTIONS[key]
            if self.confirm and self.confirm[0] == key and now - self.confirm[1] <= self.s.confirm_seconds:
                self.confirm = None
                self._save()
                self._speak(now, f"do_{action}")
                self.pending_action = (now + ACTION_DELAY, action)
            else:
                self.confirm = (key, now)
                self._speak(now, f"confirm_{action}")
            return
        self.confirm = None
        if key == "esc":
            self._exit_parent(now)
        elif key in ("up", "down"):
            step = 1 if key == "up" else -1
            self.volume = max(VOLUME_MIN, min(VOLUME_MAX, self.volume + step))
            self.audio.set_volume(self.volume_percent())
            self.dirty = True
            self._speak(now, f"n{self.volume}")
        elif key == "h":
            self._speak(now, "help")
        elif key == "o":
            kinds = list(self.outputs.available())
            if not kinds:
                self._speak(now, "no_speakers")
                return
            cur = self.outputs.current()
            nxt = kinds[(kinds.index(cur) + 1) % len(kinds)] if cur in kinds else kinds[0]
            self.outputs.prefer(nxt)
            self.preferred_output = nxt
            self.dirty = True
            self._speak(now, f"out_{nxt}")
        elif key == "b":
            self.bluetooth_on = not self.bluetooth_on
            self.outputs.set_bluetooth(self.bluetooth_on)
            self.dirty = True
            self._speak(now, "bt_on" if self.bluetooth_on else "bt_off")
        elif key == "i":
            ip = self.system.ip_address()
            if not ip:
                self._speak(now, "no_network")
            else:
                words = ["ip"] + [("dot" if ch == "." else f"n{ch}") for ch in ip if ch == "." or ch.isdigit()]
                self._speak(now, *words)

    def _save(self) -> None:
        if not self.dirty:
            return
        try:
            self.store.save({
                "volume_level": self.volume,
                "output": self.preferred_output,
                "bluetooth": self.bluetooth_on,
            })
            self.dirty = False
        except Exception:
            log.exception("could not save state")

    def _speak(self, now: float, *names: str) -> None:
        self._stop(fade=False)
        self._start_sequence("speech", [self.lib.system(n) for n in names], 0.05, now)

    # ------------------------------------------------------------------ combo

    def _update_combo(self, now: float) -> None:
        keys = set(self.held)
        if keys == self.combo:
            if self.combo_since is None:
                self.combo_since = now
        else:
            self.combo_since = None
        if not keys & self.combo:
            self.combo_armed = True

    # ------------------------------------------------------------------ playback plumbing

    def _start_sequence(self, kind: str, clips: list, gap: float, now: float) -> None:
        self._stop(fade=False)
        self.kind = kind
        self.current_key = None
        self.queue = [c for c in clips if c]
        self.queue_gap = gap
        if not self.queue:
            self._clear_playback()
            return
        self._play_next(now)

    def _play_next(self, now: float) -> None:
        while self.queue:
            clip = self.queue.pop(0)
            try:
                self.token = self.audio.play(clip)
                return
            except Exception:
                log.exception("could not play %s", clip)
                self.token = None
        if self.kind == "shuffle":
            self._next_shuffle(now, gap=self.s.shuffle_gap)
        else:
            self._clear_playback()

    def _set_paused(self, paused: bool) -> None:
        self.paused = paused
        if self.token is not None:
            self.audio.set_paused(paused)

    def _stop(self, fade: bool) -> None:
        if self.token is not None:
            self.audio.stop(fade and self.s.fade_ms > 0 and not self.paused)
        self.token = None
        self._clear_playback()

    def _clear_playback(self) -> None:
        self.kind = None
        self.current_key = None
        self.queue = []
        self.next_at = None
        self.paused = False
