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
from jukebox import outputs as outputs_mod  # noqa: E402
from jukebox.outputs import PipeWireOutputs, classify_sink  # noqa: E402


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


class FakeBluez:
    """Stands in for pactl and bluetoothctl."""

    BT_SINK = "bluez_output.AA_BB_CC_DD_EE_FF.1"
    JACK_SINK = "alsa_output.platform-bcm2835_audio.stereo-fallback"

    def __init__(self):
        self.powered = True
        self.connected = True
        self.calls = []

    def __call__(self, args, timeout=5.0):
        self.calls.append(" ".join(args))
        if args == ["pactl", "list", "short", "sinks"]:
            lines = [f"1\t{self.JACK_SINK}\tmodule\ts16le 2ch 48000Hz\tSUSPENDED"]
            if self.connected:
                lines.append(f"2\t{self.BT_SINK}\tmodule\ts16le 2ch 48000Hz\tRUNNING")
            return "\n".join(lines)
        if args[:2] == ["bluetoothctl", "power"]:
            self.powered = args[2] == "on"
            if not self.powered:
                self.connected = False
            return ""
        if args[:3] == ["bluetoothctl", "devices", "Connected"]:
            return "Device AA:BB:CC:DD:EE:FF Speaker\n" if self.connected else ""
        if args[:3] == ["bluetoothctl", "devices", "Paired"]:
            return "Device AA:BB:CC:DD:EE:FF Speaker\n"
        if args[:2] == ["bluetoothctl", "disconnect"]:
            self.connected = False
            return "Successful disconnected"
        if args[:2] == ["bluetoothctl", "connect"]:
            if self.powered:
                self.connected = True
                return "Connection successful"
            return "Failed to connect"
        return ""


class BluetoothSwitchTests(unittest.TestCase):
    def setUp(self):
        self.bz = FakeBluez()
        self._orig = outputs_mod._run
        outputs_mod._run = self.bz
        self.out = PipeWireOutputs(("bluetooth", "usb", "jack"))

    def tearDown(self):
        outputs_mod._run = self._orig

    def test_on_uses_bluetooth(self):
        self.out._poll()
        self.assertEqual(self.out.current(), "bluetooth")

    def test_off_disconnects_powers_down_and_stops_retrying(self):
        self.out._poll()
        self.out.set_bluetooth(False)
        self.out._poll()
        self.assertFalse(self.bz.connected)
        self.assertFalse(self.bz.powered)
        self.assertEqual(self.out.current(), "jack")
        self.assertNotIn("bluetooth", self.out.available())
        self.bz.calls.clear()
        self.out._bt_next_try = 0.0  # even when a retry would be due
        for _ in range(3):
            self.out._poll()
        self.assertFalse(any("connect" in c or "power on" in c for c in self.bz.calls))

    def test_off_kicks_the_speaker_again_if_it_comes_back(self):
        self.out.set_bluetooth(False)
        self.out._poll()
        self.bz.connected = self.bz.powered = True  # something turned the radio back on
        self.out._bt_next_try = 0.0
        self.out._poll()
        self.assertFalse(self.bz.connected)
        self.assertEqual(self.out.current(), "jack")

    def test_back_on_powers_up_and_reconnects_right_away(self):
        self.out.set_bluetooth(False)
        self.out._poll()
        self.out.set_bluetooth(True)
        self.out._poll()  # powers on and connects
        self.assertTrue(self.bz.powered)
        self.assertTrue(self.bz.connected)
        self.out._poll()  # sees the speaker
        self.assertEqual(self.out.current(), "bluetooth")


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
