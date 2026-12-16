"""Tests for Pi-only code that can still run on a PC (with a stand-in evdev)."""

import sys
import tomllib
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class _Codes(types.ModuleType):
    """Fake evdev.ecodes: every KEY_*/EV_* name gets a stable unique int."""

    def __init__(self):
        super().__init__("evdev.ecodes")
        self._codes = {"EV_KEY": 1}

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return self._codes.setdefault(name, 1000 + len(self._codes))


def _install_fake_evdev():
    if "evdev" in sys.modules and not getattr(sys.modules["evdev"], "_fake", False):
        return sys.modules["evdev"].ecodes
    ev = types.ModuleType("evdev")
    ev._fake = True
    ev.ecodes = _Codes()
    ev.InputDevice = object
    ev.list_devices = lambda: []
    sys.modules["evdev"] = ev
    sys.modules["evdev.ecodes"] = ev.ecodes
    return ev.ecodes


E = _install_fake_evdev()
from jukebox.input_evdev import EvdevInput  # noqa: E402
from jukebox.outputs import classify_sink  # noqa: E402


class Ev:
    def __init__(self, code, value, type_=None):
        self.type = E.EV_KEY if type_ is None else type_
        self.code = code
        self.value = value


class FakeDev:
    def __init__(self, path, events=(), fail=False):
        self.path = path
        self.events = list(events)
        self.fail = fail
        self.closed = False

    def read(self):
        if self.fail:
            raise OSError("No such device")
        evs, self.events = self.events, []
        return evs

    def close(self):
        self.closed = True


class EvdevInputTests(unittest.TestCase):
    def setUp(self):
        self.posted = []
        self.inp = EvdevInput(self.posted.append)

    def feed(self, path, events):
        dev = self.inp.devices.get(path) or FakeDev(path)
        self.inp.devices[path] = dev
        self.inp.down.setdefault(path, {})
        dev.events = events
        self.inp._read(dev)

    def test_letters_digits_keypad(self):
        self.feed("/dev/input/event0", [Ev(E.KEY_A, 1), Ev(E.KEY_A, 0), Ev(E.KEY_KP7, 1), Ev(E.KEY_7, 0)])
        self.assertEqual(self.posted, [("key", "a", True), ("key", "a", False),
                                       ("key", "7", True), ("key", "7", False)])

    def test_autorepeat_ignored(self):
        self.feed("/dev/input/event0", [Ev(E.KEY_B, 1), Ev(E.KEY_B, 2), Ev(E.KEY_B, 2), Ev(E.KEY_B, 0)])
        self.assertEqual(self.posted, [("key", "b", True), ("key", "b", False)])

    def test_left_and_right_ctrl_merge(self):
        self.feed("/dev/input/event0", [
            Ev(E.KEY_LEFTCTRL, 1), Ev(E.KEY_RIGHTCTRL, 1), Ev(E.KEY_LEFTCTRL, 0), Ev(E.KEY_RIGHTCTRL, 0),
        ])
        self.assertEqual(self.posted, [("key", "ctrl", True), ("key", "ctrl", False)])

    def test_unknown_keys_are_reported_as_other(self):
        self.feed("/dev/input/event0", [Ev(E.KEY_F7, 1)])
        self.assertEqual(self.posted[0][1][:6], "other:")

    def test_non_key_events_ignored(self):
        self.feed("/dev/input/event0", [Ev(E.KEY_A, 1, type_=4)])
        self.assertEqual(self.posted, [])

    def test_unplug_releases_held_keys(self):
        self.feed("/dev/input/event0", [Ev(E.KEY_SPACE, 1), Ev(E.KEY_LEFTALT, 1)])
        self.posted.clear()
        dev = self.inp.devices["/dev/input/event0"]
        dev.fail = True
        self.inp._read(dev)
        self.assertNotIn("/dev/input/event0", self.inp.devices)
        self.assertTrue(dev.closed)
        self.assertEqual(sorted(self.posted), [("key", "alt", False), ("key", "space", False)])


class SinkTests(unittest.TestCase):
    def test_classify(self):
        self.assertEqual(classify_sink("bluez_output.AA_BB_CC_DD_EE_FF.1"), "bluetooth")
        self.assertEqual(classify_sink("bluez_output.AA_BB_CC_DD_EE_FF.a2dp-sink"), "bluetooth")
        self.assertEqual(classify_sink("alsa_output.usb-Generic_USB_Audio-00.analog-stereo"), "usb")
        self.assertEqual(classify_sink("alsa_output.platform-bcm2835_audio.stereo-fallback"), "jack")
        self.assertEqual(classify_sink("alsa_output.platform-fef00700.hdmi.hdmi-stereo"), "hdmi")
        self.assertEqual(classify_sink("alsa_output.platform-107c701400.hdmi.hdmi-stereo"), "hdmi")


class BuildConfigTests(unittest.TestCase):
    def test_written_config_round_trips(self):
        sys.path.insert(0, str(ROOT / "tools"))
        from build import write_config

        raw = {
            "songs": {"a": {"title": 'Baby "Shark"', "artist": "Pinkfong", "file": "x.mp3", "intro": "i.wav"},
                      "0": {"title": "Zéro", "artist": "", "file": ""}},
            "player": {"switch_cooldown": 1.5, "fade_ms": 150},
            "parent": {"combo": ["ctrl", "alt", "p"]},
            "audio": {"bluetooth_mac": ""},
        }
        out = ROOT / "build" / "test-config.toml"
        try:
            write_config(raw, {"a": "songs/a.mp3", "0": "songs/0.mp3"}, out)
            d = tomllib.loads(out.read_text(encoding="utf-8"))
        finally:
            out.unlink(missing_ok=True)
        self.assertEqual(d["songs"]["a"], {"title": 'Baby "Shark"', "artist": "Pinkfong", "file": "songs/a.mp3"})
        self.assertEqual(d["songs"]["0"]["title"], "Zéro")
        self.assertEqual(d["songs"]["b"]["file"], "")
        self.assertEqual(d["parent"]["combo"], ["ctrl", "alt", "p"])
        self.assertEqual(d["player"]["fade_ms"], 150)


if __name__ == "__main__":
    unittest.main()
