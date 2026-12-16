"""Integration test against a real mpv (audio sent to the null device).
Skipped automatically if mpv isn't installed."""

import queue
import shutil
import time
import unittest
from pathlib import Path

from jukebox.player import MpvPlayer, find_mpv

ROOT = Path(__file__).resolve().parent.parent
CLIP = ROOT / "media" / "system" / "n7.wav"      # ~1.6 s
LONG = ROOT / "media" / "songs" / "_placeholder" / "a.wav"  # ~9.5 s


def _have_mpv():
    p = find_mpv()
    return Path(p).is_file() or shutil.which(p)


@unittest.skipUnless(_have_mpv() and CLIP.exists() and LONG.exists(), "needs mpv and tools/prepare.py output")
class MpvPlayerTest(unittest.TestCase):
    def setUp(self):
        self.q = queue.Queue()
        self.p = MpvPlayer(self.q.put, fade_ms=120, extra_args=["--ao=null"])
        self.p.start()

    def tearDown(self):
        self.p.close()

    def _wait_finished(self, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                ev = self.q.get(timeout=0.1)
            except queue.Empty:
                continue
            if ev[0] == "finished_entry":
                return self.p.token_for(ev[1], ev[2])
            if ev[0] == "finished":
                return ev[1]
        return None

    def test_play_to_end_reports_token(self):
        tok = self.p.play(CLIP)
        self.assertEqual(self._wait_finished(5), tok)

    def test_replace_and_stop_do_not_report_finished(self):
        self.p.play(LONG)
        time.sleep(0.3)
        tok2 = self.p.play(CLIP)  # replaces LONG: no "finished" for LONG
        self.assertEqual(self._wait_finished(5), tok2)
        self.p.play(LONG)
        time.sleep(0.3)
        self.p.stop(fade=True)
        self.assertIsNone(self._wait_finished(1.5))

    def test_pause_holds_playback(self):
        tok = self.p.play(CLIP)
        self.p.set_paused(True)
        self.assertIsNone(self._wait_finished(2.5))
        self.p.set_paused(False)
        self.assertEqual(self._wait_finished(3), tok)

    def test_missing_file_still_reports_finished(self):
        tok = self.p.play(ROOT / "media" / "nope.mp3")
        self.assertEqual(self._wait_finished(3), tok)

    def test_volume_and_restart(self):
        self.p.set_volume(40)
        self.p.restart()
        self.assertEqual(self.p._command("get_property", "volume"), 40)
        tok = self.p.play(CLIP)
        self.assertEqual(self._wait_finished(5), tok)


if __name__ == "__main__":
    unittest.main()
