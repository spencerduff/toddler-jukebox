"""Generate placeholder and system audio into media/.

  media/system/<prompt>.wav          parent-mode voice prompts (text-to-speech)
  media/system/chime.wav, boop.wav   synthesized sound effects
  media/intros/_placeholder/<k>.wav  TTS intro: "A! <title>, by <artist>."
  media/songs/_placeholder/<k>.wav   a short synthesized tune per key

Only regenerates files whose text changed. Your own recordings in
media/intros/<k>.* always win over the placeholders.

TTS: Windows uses the built-in speech synthesizer (SAPI); Linux uses
pico2wave or espeak-ng if installed.

usage: python tools/prepare.py [--config config.toml] [--force]
"""

from __future__ import annotations

import argparse
import json
import math
import random
import shutil
import struct
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jukebox import SONG_KEYS  # noqa: E402
from jukebox.config import load_config  # noqa: E402
from jukebox.library import SOUND_EFFECTS, VOICE_LINES  # noqa: E402

RATE = 22050
TTS_VERSION = 2  # bump to force regenerating all speech


# ---------------------------------------------------------------- tone synthesis

def _write_wav(path: Path, samples: list[float], rate: int = RATE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"".join(struct.pack("<h", int(max(-1, min(1, s)) * 32000)) for s in samples))


def _note(freq: float, dur: float, amp: float = 0.4, decay: float = 4.0, harmonics=(1.0, 0.3, 0.1)) -> list[float]:
    n = int(dur * RATE)
    attack = int(0.008 * RATE)
    out = []
    for i in range(n):
        t = i / RATE
        env = math.exp(-decay * t) * (min(1.0, i / attack) if attack else 1.0)
        tail = min(1.0, (n - i) / (0.02 * RATE))  # avoid clicks
        v = sum(h * math.sin(2 * math.pi * freq * (k + 1) * t) for k, h in enumerate(harmonics))
        out.append(amp * env * tail * v)
    return out


def _mix(dst: list[float], src: list[float], offset: int) -> None:
    if len(dst) < offset + len(src):
        dst.extend([0.0] * (offset + len(src) - len(dst)))
    for i, s in enumerate(src):
        dst[offset + i] += s


def _hz(midi: int) -> float:
    return 440.0 * 2 ** ((midi - 69) / 12)


def make_chime(path: Path) -> None:
    out: list[float] = []
    for i, m in enumerate((72, 76, 79, 84)):  # C E G C
        _mix(out, _note(_hz(m), 1.2, amp=0.25, decay=3.0), int(i * 0.14 * RATE))
    _write_wav(path, out)


def make_boop(path: Path) -> None:
    out: list[float] = []
    _mix(out, _note(_hz(67), 0.25, amp=0.3, decay=6, harmonics=(1.0, 0.15)), 0)
    _mix(out, _note(_hz(60), 0.4, amp=0.3, decay=6, harmonics=(1.0, 0.15)), int(0.18 * RATE))
    _write_wav(path, out)


def make_placeholder_tune(path: Path, key: str) -> None:
    """~12 seconds of cheerful pentatonic noodling, different for every key."""
    rng = random.Random(f"jukebox-{key}")
    root = 60 + rng.choice([0, 2, 4, 5, 7])
    scale = [0, 2, 4, 7, 9, 12, 14, 16]
    beat = rng.choice([0.25, 0.28, 0.3])
    out: list[float] = []
    t = 0.0
    idx = 2
    bars = 8
    for bar in range(bars):
        bass = root - 12 + [0, 5, 7, 0][bar % 4]
        _mix(out, _note(_hz(bass), beat * 4, amp=0.18, decay=1.5, harmonics=(1.0, 0.2)), int(t * RATE))
        for _ in range(4):
            idx = max(0, min(len(scale) - 1, idx + rng.choice([-2, -1, 1, 1, 2])))
            if rng.random() < 0.85:
                _mix(out, _note(_hz(root + scale[idx]), beat * 1.6, amp=0.22, decay=5.0), int(t * RATE))
            t += beat
    _mix(out, _note(_hz(root), 1.5, amp=0.25, decay=2.5), int(t * RATE))
    peak = max(abs(s) for s in out) or 1
    _write_wav(path, [s * 0.8 / peak for s in out])


# ---------------------------------------------------------------- text-to-speech
# A job is (path, segments) where segments are [(text, spell_out)]; spell_out
# makes "A" come out as the letter name rather than the word "a".

def intro_segments(key: str, title: str, artist: str) -> list[tuple[str, bool]]:
    if title and artist:
        rest = f"! {title}, by {artist}."
    elif title:
        rest = f"! {title}."
    else:
        rest = "!"
    return [(key.upper(), True), (rest, False)]


def _ps_quote(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def tts_windows(jobs: list[tuple[Path, list[tuple[str, bool]]]]) -> None:
    lines = [
        "$ErrorActionPreference = 'Stop'",
        "Add-Type -AssemblyName System.Speech",
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer",
        "try { $s.SelectVoiceByHints([System.Speech.Synthesis.VoiceGender]::Female) } catch {}",
        "$s.Rate = -1",
        "$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(22050, "
        "[System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)",
    ]
    for path, segments in jobs:
        lines.append("$p = New-Object System.Speech.Synthesis.PromptBuilder")
        for text, spell in segments:
            if spell:
                lines.append(f"$p.AppendTextWithHint({_ps_quote(text)}, [System.Speech.Synthesis.SayAs]::SpellOut)")
            else:
                lines.append(f"$p.AppendText({_ps_quote(text)})")
        lines.append(f"$s.SetOutputToWaveFile({_ps_quote(str(path))}, $fmt)")
        lines.append("$s.Speak($p)")
    lines += ["$s.SetOutputToNull()", "$s.Dispose()"]
    with tempfile.TemporaryDirectory() as td:
        script = Path(td) / "tts.ps1"
        script.write_text("\n".join(lines), encoding="utf-8-sig")
        subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
            check=True,
        )


def tts_linux(jobs: list[tuple[Path, list[tuple[str, bool]]]]) -> None:
    pico = shutil.which("pico2wave")
    espeak = shutil.which("espeak-ng") or shutil.which("espeak")
    if not (pico or espeak):
        raise SystemExit("No TTS found: install libttspico-utils or espeak-ng")
    for path, segments in jobs:
        text = " ".join(t for t, _ in segments)
        if pico:
            subprocess.run([pico, "-l", "en-US", "-w", str(path), text], check=True)
        else:
            subprocess.run([espeak, "-s", "140", "-w", str(path), text], check=True)


def trim_silence(path: Path, threshold: int = 300, pad: float = 0.04) -> None:
    """Cut the leading/trailing silence TTS engines add (keeps digit readouts snappy)."""
    with wave.open(str(path), "rb") as w:
        params = w.getparams()
        frames = w.readframes(w.getnframes())
    if params.sampwidth != 2 or params.nchannels != 1:
        return
    n = len(frames) // 2
    samples = struct.unpack(f"<{n}h", frames)
    loud = [i for i in range(n) if abs(samples[i]) > threshold]
    if not loud:
        return
    p = int(pad * params.framerate)
    start, end = max(0, loud[0] - p), min(n, loud[-1] + p)
    with wave.open(str(path), "wb") as w:
        w.setparams(params)
        w.writeframes(frames[start * 2:end * 2])


def run_tts(jobs) -> None:
    if not jobs:
        return
    for path, _ in jobs:
        path.parent.mkdir(parents=True, exist_ok=True)
    print(f"speaking {len(jobs)} clip(s)...")
    if sys.platform == "win32":
        tts_windows(jobs)
    else:
        tts_linux(jobs)
    for path, _ in jobs:
        trim_silence(path)


# ---------------------------------------------------------------- main

def prepare(config_path: Path, force: bool = False) -> None:
    cfg = load_config(config_path)
    media = cfg.media_dir
    system = media / "system"
    manifest_path = media / ".generated.json"
    try:
        manifest = json.loads(manifest_path.read_text())
    except (OSError, ValueError):
        manifest = {}
    new_manifest: dict[str, str] = {}

    def stale(path: Path, signature: str) -> bool:
        rel = path.relative_to(media).as_posix()
        new_manifest[rel] = signature
        return force or not path.exists() or manifest.get(rel) != signature

    # sound effects
    makers = {"chime": make_chime, "boop": make_boop}
    for name in SOUND_EFFECTS:
        p = system / f"{name}.wav"
        if stale(p, "tone-v1"):
            makers[name](p)
            print(f"made {p.relative_to(ROOT)}")

    # placeholder tunes
    for key in SONG_KEYS:
        p = media / "songs" / "_placeholder" / f"{key}.wav"
        if stale(p, "tune-v1"):
            make_placeholder_tune(p, key)
    print("placeholder tunes ready")

    # speech
    jobs = []
    for name, text in VOICE_LINES.items():
        p = system / f"{name}.wav"
        segs = [(text, False)]
        if stale(p, f"tts-v{TTS_VERSION}:{json.dumps(segs)}"):
            jobs.append((p, segs))
    for key in SONG_KEYS:
        e = cfg.songs[key]
        p = media / "intros" / "_placeholder" / f"{key}.wav"
        segs = intro_segments(key, e.title, e.artist)
        if stale(p, f"tts-v{TTS_VERSION}:{json.dumps(segs)}"):
            jobs.append((p, segs))
    run_tts(jobs)

    manifest_path.write_text(json.dumps(new_manifest, indent=1, sort_keys=True))
    print("media prepared")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=str(ROOT / "config.toml"))
    ap.add_argument("--force", action="store_true", help="regenerate everything")
    a = ap.parse_args()
    prepare(Path(a.config), a.force)


if __name__ == "__main__":
    main()
