import random
import string
import unittest

from jukebox import SONG_KEYS
from jukebox.config import Settings
from jukebox.core import KID, PARENT, Jukebox


class FakeAudio:
    def __init__(self):
        self.played = []  # list of clip names
        self.tokens = 0
        self.stops = []
        self.paused = False
        self.volume = None

    def play(self, path):
        self.tokens += 1
        self.played.append(path)
        self.paused = False
        return self.tokens

    def stop(self, fade):
        self.stops.append(fade)

    def set_paused(self, paused):
        self.paused = paused

    def set_volume(self, percent):
        self.volume = percent


class FakeLibrary:
    def __init__(self, missing=()):
        self.missing = set(missing)

    def song(self, key):
        return None if key in self.missing else f"song:{key}"

    def intro(self, key):
        return f"intro:{key}"

    def system(self, name):
        return f"sys:{name}"


class FakeOutputs:
    def __init__(self):
        self.kinds = ["usb", "jack"]
        self.cur = "usb"
        self.preferred = None
        self.bt = []

    def available(self):
        return self.kinds

    def current(self):
        return self.cur

    def prefer(self, kind):
        self.preferred = kind
        self.cur = kind

    def set_bluetooth(self, enabled):
        self.bt.append(enabled)


class FakeSystem:
    def __init__(self):
        self.actions = []
        self.ip = "192.168.1.23"

    def shutdown(self):
        self.actions.append("shutdown")

    def reboot(self):
        self.actions.append("reboot")

    def quit(self):
        self.actions.append("quit")

    def ip_address(self):
        return self.ip


class FakeStore:
    def __init__(self, data=None):
        self.data = data or {}
        self.saves = []

    def load(self):
        return dict(self.data)

    def save(self, data):
        self.saves.append(dict(data))
        self.data = dict(data)


class Harness:
    def __init__(self, missing=(), store=None, **settings):
        self.s = Settings(**settings)
        self.audio = FakeAudio()
        self.outputs = FakeOutputs()
        self.system = FakeSystem()
        self.store = store or FakeStore()
        self.jb = Jukebox(self.s, FakeLibrary(missing), self.audio, self.outputs, self.system,
                          self.store, rng=random.Random(1))
        self.t = 0.0
        self.jb.start(self.t)
        self.finish()  # startup chime
        self.audio.played.clear()

    def at(self, dt):
        self.t += dt
        self.jb.tick(self.t)

    def press(self, key, dt=0.0):
        self.at(dt)
        self.jb.key_down(key, self.t)
        self.jb.key_up(key, self.t + 0.01)

    def down(self, key, dt=0.0):
        self.at(dt)
        self.jb.key_down(key, self.t)

    def up(self, key, dt=0.0):
        self.at(dt)
        self.jb.key_up(key, self.t)

    def finish(self, dt=0.0):
        self.at(dt)
        self.jb.on_finished(self.jb.token, self.t)
        self.at(1.5)  # let any gap elapse

    def hold_combo(self, seconds=3.1):
        for k in self.s.combo:
            self.down(k, 0.05)
        for _ in range(int(seconds / 0.1) + 1):
            self.at(0.1)
        for k in self.s.combo:
            self.up(k, 0.05)

    @property
    def last(self):
        return self.audio.played[-1] if self.audio.played else None


class KidModeTests(unittest.TestCase):
    def test_song_key_plays_intro_then_song_then_idles(self):
        h = Harness()
        h.press("a")
        self.assertEqual(h.last, "intro:a")
        h.jb.on_finished(h.jb.token, h.t)
        self.assertEqual(h.last, "intro:a")  # gap before the song
        h.at(0.5)
        self.assertEqual(h.last, "song:a")
        h.finish()
        self.assertIsNone(h.jb.kind)
        self.assertEqual(h.audio.played, ["intro:a", "song:a"])

    def test_cooldown_blocks_fast_switch(self):
        h = Harness()
        h.press("a")
        h.press("b", 0.5)
        self.assertEqual(h.audio.played, ["intro:a"])
        h.press("c", 1.1)  # 1.6s after A
        self.assertEqual(h.last, "intro:c")
        self.assertTrue(h.audio.stops[-1])  # faded

    def test_chord_is_ignored(self):
        h = Harness()
        h.down("a")
        h.down("b", 0.01)
        h.up("a", 0.05)
        h.up("b")
        self.assertEqual(h.audio.played, ["intro:a"])
        # a palm landing: first key may trigger, but nothing else does even after cooldown
        h.down("x", 2.0)
        h.down("y", 0.0)
        h.down("z", 0.0)
        self.assertEqual(h.last, "intro:x")

    def test_resting_toy_on_a_key_does_not_block_forever(self):
        h = Harness()
        h.down("other:999")  # something heavy on F7
        h.press("a", 1.0)
        self.assertEqual(h.audio.played, [])
        h.press("a", 5.0)
        self.assertEqual(h.last, "intro:a")

    def test_shift_does_not_count_as_chord(self):
        h = Harness()
        h.down("shift")
        h.press("a", 0.1)
        self.assertEqual(h.last, "intro:a")

    def test_same_key_does_not_restart(self):
        h = Harness()
        h.press("a")
        h.finish()
        n = len(h.audio.played)
        h.press("a", 2.0)
        self.assertEqual(len(h.audio.played), n)

    def test_same_key_resumes_when_paused(self):
        h = Harness()
        h.press("a")
        h.press("space", 1.0)
        self.assertTrue(h.audio.paused)
        h.press("a", 2.0)
        self.assertFalse(h.audio.paused)

    def test_space_toggles_with_cooldown(self):
        h = Harness()
        h.press("space")  # nothing playing: no-op
        self.assertFalse(h.jb.paused)
        h.press("a", 0.1)
        h.press("space", 0.1)
        self.assertTrue(h.audio.paused)
        h.press("space", 0.2)  # too fast
        self.assertTrue(h.audio.paused)
        h.press("space", 0.4)
        self.assertFalse(h.audio.paused)

    def test_pause_during_intro_gap_holds_the_song(self):
        h = Harness()
        h.press("a")
        h.jb.on_finished(h.jb.token, h.t)
        h.press("space", 0.1)
        h.at(5)
        self.assertEqual(h.audio.played, ["intro:a"])
        h.press("space")
        h.at(0.1)
        self.assertEqual(h.last, "song:a")

    def test_new_key_while_paused_plays(self):
        h = Harness()
        h.press("a")
        h.press("space", 0.2)
        h.press("b", 2.0)
        self.assertEqual(h.last, "intro:b")
        self.assertFalse(h.jb.paused)

    def test_shuffle_plays_every_song_once_without_intros(self):
        h = Harness()
        h.press("enter")
        seen = [h.last]
        for _ in range(len(SONG_KEYS) - 1):
            h.finish()
            seen.append(h.last)
        self.assertTrue(all(s.startswith("song:") for s in seen))
        self.assertEqual(sorted(seen), sorted(f"song:{k}" for k in SONG_KEYS))
        h.finish()  # keeps going into a new cycle
        self.assertEqual(h.jb.kind, "shuffle")
        self.assertNotEqual(h.last, seen[-1])

    def test_enter_during_shuffle_skips(self):
        h = Harness()
        h.press("enter")
        first = h.last
        h.press("enter", 2.0)
        self.assertNotEqual(h.last, first)
        self.assertEqual(h.jb.kind, "shuffle")

    def test_song_key_during_shuffle_plays_with_intro(self):
        h = Harness()
        h.press("enter")
        h.press("q", 2.0)
        self.assertEqual(h.last, "intro:q")
        self.assertEqual(h.jb.kind, "track")

    def test_missing_song_boops(self):
        h = Harness(missing={"m"})
        h.press("m")
        self.assertEqual(h.last, "sys:boop")
        h.finish()
        self.assertIsNone(h.jb.kind)

    def test_shuffle_skips_missing_songs(self):
        h = Harness(missing=set(SONG_KEYS) - {"a", "b"})
        h.press("enter")
        h.finish()
        h.finish()
        h.finish()
        self.assertTrue(all(p in ("song:a", "song:b") for p in h.audio.played))

    def test_stale_finish_event_ignored(self):
        h = Harness()
        h.press("a")
        old = h.jb.token
        h.press("b", 2.0)
        h.jb.on_finished(old, h.t)
        self.assertEqual(h.jb.kind, "track")
        self.assertEqual(h.jb.current_key, "b")


class ParentModeTests(unittest.TestCase):
    def test_combo_enters_and_does_not_play_p(self):
        h = Harness()
        h.hold_combo()
        self.assertEqual(h.jb.mode, PARENT)
        self.assertNotIn("intro:p", h.audio.played)
        self.assertEqual(h.last, "sys:parent_mode")

    def test_short_combo_does_nothing(self):
        h = Harness()
        h.hold_combo(seconds=2.5)
        self.assertEqual(h.jb.mode, KID)

    def test_combo_with_extra_key_does_nothing(self):
        h = Harness()
        h.down("q")
        h.hold_combo()
        self.assertEqual(h.jb.mode, KID)

    def test_combo_needs_release_before_retrigger(self):
        h = Harness()
        for k in h.s.combo:
            h.down(k)
        for _ in range(80):  # hold for 8 seconds
            h.at(0.1)
        self.assertEqual(h.jb.mode, PARENT)

    def test_help(self):
        h = Harness()
        h.hold_combo()
        h.press("h", 0.5)
        self.assertEqual(h.last, "sys:help")

    def test_volume_persists(self):
        store = FakeStore()
        h = Harness(store=store, default_level=6, max_percent=80)
        self.assertEqual(h.audio.volume, 48)
        h.hold_combo()
        for _ in range(10):
            h.press("up", 0.2)
        self.assertEqual(h.jb.volume, 10)
        self.assertEqual(h.audio.volume, 80)
        self.assertEqual(h.last, "sys:n10")
        h.press("down", 0.2)
        h.press("esc", 0.2)
        self.assertEqual(h.jb.mode, KID)
        self.assertEqual(store.saves[-1]["volume_level"], 9)
        h2 = Harness(store=store, default_level=6, max_percent=80)
        self.assertEqual(h2.jb.volume, 9)
        self.assertEqual(h2.audio.volume, 72)

    def test_volume_floor(self):
        h = Harness()
        h.hold_combo()
        for _ in range(15):
            h.press("down", 0.2)
        self.assertEqual(h.jb.volume, 1)

    def test_bad_saved_state_uses_default(self):
        h = Harness(store=FakeStore({"volume_level": "loud"}), default_level=4)
        self.assertEqual(h.jb.volume, 4)

    def test_shutdown_needs_double_press(self):
        h = Harness()
        h.hold_combo()
        h.press("s", 0.2)
        self.assertEqual(h.last, "sys:confirm_shutdown")
        h.at(3)
        self.assertEqual(h.system.actions, [])
        h.press("s", 0.5)
        self.assertEqual(h.last, "sys:do_shutdown")
        h.at(3)
        self.assertEqual(h.system.actions, ["shutdown"])

    def test_confirm_expires(self):
        h = Harness()
        h.hold_combo()
        h.press("r", 0.2)
        h.press("r", 6.0)
        self.assertEqual(h.last, "sys:confirm_reboot")
        h.at(5)
        self.assertEqual(h.system.actions, [])

    def test_other_key_cancels_confirm(self):
        h = Harness()
        h.hold_combo()
        h.press("q", 0.2)
        h.press("h", 0.2)
        h.press("q", 0.2)
        h.at(5)
        self.assertEqual(h.system.actions, [])

    def test_ip_is_spoken_digit_by_digit(self):
        h = Harness()
        h.system.ip = "10.0.0.7"
        h.hold_combo()
        h.press("i", 0.2)
        spoken = [h.last]
        while h.jb.queue or h.jb.token:
            h.finish()
            if h.jb.token:
                spoken.append(h.last)
        self.assertEqual(spoken, ["sys:ip", "sys:n1", "sys:n0", "sys:dot", "sys:n0", "sys:dot",
                                  "sys:n0", "sys:dot", "sys:n7"])

    def test_output_cycle_persists(self):
        store = FakeStore()
        h = Harness(store=store)
        h.hold_combo()
        h.press("o", 0.2)
        self.assertEqual(h.last, "sys:out_jack")
        self.assertEqual(h.outputs.preferred, "jack")
        h.press("esc", 0.2)
        self.assertEqual(store.saves[-1]["output"], "jack")

    def test_bluetooth_toggle_persists(self):
        store = FakeStore()
        h = Harness(store=store)
        self.assertEqual(h.outputs.bt, [True])  # on by default at startup
        h.hold_combo()
        h.press("b", 0.2)
        self.assertEqual(h.last, "sys:bt_off")
        self.assertEqual(h.outputs.bt[-1], False)
        h.press("esc", 0.2)
        self.assertIs(store.saves[-1]["bluetooth"], False)
        h2 = Harness(store=store)
        self.assertEqual(h2.outputs.bt, [False])  # stays off after a restart
        h2.hold_combo()
        h2.press("b", 0.2)
        self.assertEqual(h2.last, "sys:bt_on")
        self.assertEqual(h2.outputs.bt[-1], True)

    def test_bad_saved_bluetooth_means_on(self):
        h = Harness(store=FakeStore({"bluetooth": "nope"}))
        self.assertEqual(h.outputs.bt, [True])

    def test_timeout_returns_to_kid_mode(self):
        h = Harness()
        h.hold_combo()
        h.at(61)
        self.assertEqual(h.jb.mode, KID)
        self.assertEqual(h.last, "sys:kid_mode")

    def test_combo_again_exits(self):
        h = Harness()
        h.hold_combo()
        h.hold_combo()
        self.assertEqual(h.jb.mode, KID)

    def test_song_keys_do_nothing_in_parent_mode(self):
        h = Harness()
        h.hold_combo()
        h.press("a", 0.5)
        self.assertNotIn("intro:a", h.audio.played)


class MashingFuzzTests(unittest.TestCase):
    def test_random_mashing_never_breaks(self):
        keys = list(SONG_KEYS) + ["space", "enter", "esc", "up", "down", "shift", "other:59", "other:87"]
        for seed in range(30):
            rng = random.Random(seed)
            h = Harness()
            held = set()
            for _ in range(2000):
                r = rng.random()
                if r < 0.45:
                    k = rng.choice(keys)
                    h.down(k, rng.random() * 0.2)
                    held.add(k)
                elif r < 0.85 and held:
                    k = rng.choice(sorted(held))
                    h.up(k, rng.random() * 0.2)
                    held.discard(k)
                elif r < 0.95:
                    h.jb.on_finished(h.jb.token, h.t)
                else:
                    h.at(rng.random() * 3)
                # invariants
                self.assertIn(h.jb.mode, (KID,))  # no combo keys in the mix
                if h.jb.kind is None:
                    self.assertIsNone(h.jb.token)
                    self.assertEqual(h.jb.queue, [])
            # after letting go of everything, a song key still works
            for k in list(held):
                h.up(k)
            h.press("a", 5.0)
            h.press("b", 2.0)
            self.assertEqual(h.last, "intro:b", f"seed {seed}")


if __name__ == "__main__":
    unittest.main()
