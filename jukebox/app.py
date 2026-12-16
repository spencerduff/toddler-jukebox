"""Main loop: wire inputs, player, speakers and the jukebox state machine together.

All jukebox logic runs on this one thread. Background threads (keyboard,
mpv events, speaker monitor) only post events to a queue.
"""

from __future__ import annotations

import argparse
import logging
import queue
import sys
import time
from pathlib import Path

from .config import load_config
from .core import Jukebox
from .library import Library
from .player import MpvPlayer, PlayerError
from .system import (
    HelperStore, JsonStore, PiSystem, SimSystem, sd_notify,
)

log = logging.getLogger("jukebox")

WATCHDOG_EVERY = 5.0
MAX_ERRORS = 20          # this many errors...
ERROR_WINDOW = 30.0      # ...within this many seconds -> exit and let systemd restart us fresh


def parse_args(argv=None):
    root = Path(__file__).resolve().parent.parent
    p = argparse.ArgumentParser(prog="jukebox", description="Toddler Jukebox")
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--pi", action="store_true", help="run on the Raspberry Pi (evdev, PipeWire, systemd)")
    mode.add_argument("--sim", action="store_true", help="PC simulator (terminal keys, local state file)")
    p.add_argument("--config", default=str(root / "config.toml"))
    p.add_argument("--state", help="state file (default: Pi boot partition, or ./state.json in --sim)")
    p.add_argument("--mpv", help="path to mpv")
    p.add_argument("--mpv-arg", action="append", default=[], help="extra mpv option, e.g. --mpv-arg=--ao=null")
    p.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args(argv)


def default_pi_state_path() -> str:
    for d in ("/boot/firmware", "/boot"):
        if Path(d).is_dir() and Path(d, "config.txt").exists():
            return f"{d}/jukebox-state.json"
    return "/boot/firmware/jukebox-state.json"


def main(argv=None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s" if args.sim else "%(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )
    cfg = load_config(args.config)
    s = cfg.settings
    lib = Library(cfg)
    events: queue.Queue = queue.Queue()
    post = events.put

    if args.pi:
        from .input_evdev import EvdevInput
        from .outputs import PipeWireOutputs

        keyboard = EvdevInput(post)
        outputs = PipeWireOutputs(s.output_priority, s.bluetooth_mac, on_change=lambda k: post(("output_changed", k)))
        system = PiSystem()
        store = HelperStore(args.state or default_pi_state_path())
    else:
        from .input_terminal import TerminalInput
        from .outputs import NullOutputs

        keyboard = TerminalInput(post, s.combo, s.hold_seconds)
        outputs = NullOutputs()
        system = SimSystem()
        store = JsonStore(args.state or Path(cfg.path).parent / "state.json")

    player = MpvPlayer(post, mpv_path=args.mpv, fade_ms=s.fade_ms, extra_args=args.mpv_arg)
    player.start()

    jb = Jukebox(s, lib, player, outputs, system, store)
    jb.start(time.monotonic())  # tells outputs the saved Bluetooth on/off before it first polls
    if args.pi:
        outputs.start()
    keyboard.start()
    sd_notify("READY=1")
    log.info("jukebox ready (volume level %d)", jb.volume)

    errors: list[float] = []
    last_watchdog = 0.0
    try:
        while True:
            try:
                ev = events.get(timeout=0.05)
            except queue.Empty:
                ev = None
            now = time.monotonic()
            try:
                if ev is not None:
                    handle(ev, jb, player, now)
                jb.tick(now)
            except PlayerError as e:
                log.error("player error: %s; restarting mpv", e)
                restart_player(jb, player, now)
                errors.append(now)
            except Exception:
                log.exception("error handling %r", ev)
                errors.append(now)
            errors = [t for t in errors if now - t < ERROR_WINDOW]
            if len(errors) >= MAX_ERRORS:
                log.critical("too many errors; exiting for a fresh restart")
                return 1
            if now - last_watchdog >= WATCHDOG_EVERY:
                last_watchdog = now
                sd_notify("WATCHDOG=1")
    except KeyboardInterrupt:
        return 0
    finally:
        try:
            player.close()
        except Exception:
            pass


def handle(ev: tuple, jb: Jukebox, player: MpvPlayer, now: float) -> None:
    kind = ev[0]
    if kind == "key":
        _, key, down = ev
        log.debug("key %s %s", key, "down" if down else "up")
        if down:
            jb.key_down(key, now)
        else:
            jb.key_up(key, now)
    elif kind == "finished_entry":
        _, gen, entry = ev
        jb.on_finished(player.token_for(gen, entry), now)
    elif kind == "finished":
        jb.on_finished(ev[1], now)
    elif kind == "player_died":
        restart_player(jb, player, now)
    elif kind == "output_changed":
        player.reload_output()
    elif kind == "quit":
        raise SystemExit(ev[1])


def restart_player(jb: Jukebox, player: MpvPlayer, now: float) -> None:
    for attempt in range(3):
        try:
            player.restart()
            jb.player_reset(now)
            return
        except Exception as e:
            log.error("mpv restart attempt %d failed: %s", attempt + 1, e)
            time.sleep(1)
    raise SystemExit(1)  # let systemd restart everything
