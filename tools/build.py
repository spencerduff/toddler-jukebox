"""Build the package that gets deployed to the Pi.

  1. runs prepare.py (placeholders, voice prompts, sound effects)
  2. resolves every key's song + intro (your files, or placeholders)
  3. loudness-normalizes everything with ffmpeg into build/media/ as mp3
     (cached: unchanged files are skipped on the next build)
  4. writes build/config.toml pointing at the normalized files
  5. packs app + config + media + Pi scripts into dist/jukebox.tar.gz

usage: python tools/build.py [--config config.toml] [--jobs 4]
"""

from __future__ import annotations

import argparse
import io
import json
import math
import re
import shutil
import subprocess
import sys
import tarfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from jukebox import SONG_KEYS  # noqa: E402
from jukebox.config import load_config  # noqa: E402
from jukebox.library import SOUND_EFFECTS, VOICE_LINES, Library  # noqa: E402
from prepare import prepare  # noqa: E402

BUILD = ROOT / "build"
DIST = ROOT / "dist"

LOUDNORM = "loudnorm=I=-16:TP=-1.5:LRA=11"

# Voice sits a few dB above the music (-16) so intros are clearly heard. Speech
# has sharp peaks (plosives), so a single-pass loudnorm hits the true-peak
# ceiling and leaves short clips several dB under target. Instead: bring the
# clip to a known level, level it (gentle compressor), catch peaks (fast
# compressor), apply a measured gain, and brick-wall limit what is left.
VOICE_TARGET = -13.0
VOICE_PRE = ("highpass=f=70,volume={gain:.2f}dB,"
             "acompressor=threshold=-26dB:ratio=3:attack=10:release=150,"
             "acompressor=threshold=-20dB:ratio=10:attack=0.1:release=40")
VOICE_LIMIT = "alimiter=limit=0.8:attack=1:release=60:level=false"  # 0.8 = -1.9 dBFS

RECIPES = {
    # name: audio filter, or a description used to invalidate the build cache
    "music": LOUDNORM,
    "voice": f"voice {VOICE_TARGET} LUFS: {VOICE_PRE} | {VOICE_LIMIT}",
    "effect": None,
}


def ffmpeg_convert(src: Path, dst: Path, afilter: str | None) -> None:
    args = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(src), "-vn", "-map_metadata", "-1"]
    if afilter:
        args += ["-af", afilter]
    args += ["-ar", "44100", "-ac", "2", "-c:a", "libmp3lame", "-q:a", "2", str(dst)]
    subprocess.run(args, check=True)


def measure_lufs(src: Path, afilter: str) -> float:
    """Integrated loudness of src after afilter (loudnorm's analysis pass)."""
    r = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-i", str(src), "-vn",
                        "-af", f"{afilter},loudnorm=print_format=json", "-f", "null", "-"],
                       capture_output=True, text=True, check=True)
    m = re.search(r'\{[^{}]*"input_i"[^{}]*\}', r.stderr)
    return float(json.loads(m.group(0))["input_i"]) if m else float("-inf")


def ffmpeg_convert_voice(src: Path, dst: Path) -> None:
    level = measure_lufs(src, "anull")
    if not math.isfinite(level):  # silent or unreadable: fall back to plain loudnorm
        ffmpeg_convert(src, dst, LOUDNORM)
        return
    pre = VOICE_PRE.format(gain=-20.0 - level)
    gain = VOICE_TARGET - measure_lufs(src, pre)
    for _ in range(2):  # the limiter shaves a little loudness off; correct for it
        gain += VOICE_TARGET - measure_lufs(src, f"{pre},volume={gain:.2f}dB,{VOICE_LIMIT}")
    ffmpeg_convert(src, dst, f"{pre},volume={gain:.2f}dB,{VOICE_LIMIT}")


def build(config_path: Path, jobs: int = 4) -> Path:
    prepare(config_path)
    cfg = load_config(config_path)
    lib = Library(cfg)
    have_ffmpeg = shutil.which("ffmpeg") is not None
    if not have_ffmpeg:
        print("WARNING: ffmpeg not found; copying audio without loudness normalization")

    out_media = BUILD / "media"
    cache_path = BUILD / ".cache.json"
    try:
        cache = json.loads(cache_path.read_text())
    except (OSError, ValueError):
        cache = {}

    # (src, dst_stem relative to out_media, recipe)
    work: list[tuple[Path, str, str]] = []
    songs_out: dict[str, str] = {}
    for key in SONG_KEYS:
        song = lib.song(key)
        if song:
            work.append((song, f"songs/{key}", "music"))
        intro = lib.intro(key)
        if intro:
            work.append((intro, f"intros/{key}", "voice"))
    for name in VOICE_LINES:
        p = lib.system(name)
        if p:
            work.append((p, f"system/{name}", "voice"))
    for name in SOUND_EFFECTS:
        p = lib.system(name)
        if p:
            work.append((p, f"system/{name}", "effect"))

    new_cache: dict[str, dict] = {}

    def do(item):
        src, stem, recipe = item
        ext = ".mp3" if have_ffmpeg else src.suffix.lower()
        rel = stem + ext
        dst = out_media / rel
        st = src.stat()
        sig = {"src": str(src.resolve()), "size": st.st_size, "mtime": st.st_mtime_ns,
               "recipe": RECIPES[recipe] or "", "ffmpeg": have_ffmpeg}
        if cache.get(rel) == sig and dst.exists():
            return rel, sig, False
        dst.parent.mkdir(parents=True, exist_ok=True)
        if have_ffmpeg and recipe == "voice":
            ffmpeg_convert_voice(src, dst)
        elif have_ffmpeg:
            ffmpeg_convert(src, dst, RECIPES[recipe])
        else:
            shutil.copy2(src, dst)
        return rel, sig, True

    converted = 0
    print(f"building {len(work)} audio files ({'ffmpeg' if have_ffmpeg else 'copy'})...")
    with ThreadPoolExecutor(max_workers=jobs) as ex:
        for rel, sig, did in ex.map(do, work):
            new_cache[rel] = sig
            converted += did
            if did:
                print(f"  {rel}")
            if rel.startswith("songs/"):
                songs_out[Path(rel).stem] = rel
    print(f"{converted} converted, {len(work) - converted} unchanged")

    # remove files that are no longer part of the build
    for f in out_media.rglob("*"):
        if f.is_file() and f.relative_to(out_media).as_posix() not in new_cache:
            f.unlink()
    cache_path.write_text(json.dumps(new_cache, indent=1))

    write_config(cfg.raw, songs_out, BUILD / "config.toml")
    return package()


# ---------------------------------------------------------------- config writer

def _toml_value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, str):
        return json.dumps(v)  # JSON string escaping is valid TOML basic-string escaping
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{_toml_key(k)} = {_toml_value(x)}" for k, x in v.items()) + " }"
    raise TypeError(f"can't write {type(v)} to TOML")


def _toml_key(k: str) -> str:
    return k if k.replace("_", "").replace("-", "").isalnum() else json.dumps(k)


def write_config(raw: dict, songs_out: dict[str, str], dst: Path) -> None:
    raw_songs = {str(k).lower(): v for k, v in raw.get("songs", {}).items()}
    lines = ["# Generated by tools/build.py: edit config.toml in the project instead.", "", "[songs]"]
    for key in SONG_KEYS:
        e = dict(raw_songs.get(key, {}))
        e["file"] = songs_out.get(key, "")
        e.pop("intro", None)  # built intros live at intros/<key>.mp3
        lines.append(f"{_toml_key(key)} = {_toml_value(e)}")
    for section, values in raw.items():
        if section in ("songs", "media_dir") or not isinstance(values, dict):
            continue
        lines += ["", f"[{section}]"]
        for k, v in values.items():
            lines.append(f"{_toml_key(k)} = {_toml_value(v)}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ---------------------------------------------------------------- packaging

def package() -> Path:
    DIST.mkdir(exist_ok=True)
    out = DIST / "jukebox.tar.gz"

    def mode(ti: tarfile.TarInfo, executable: bool = False) -> tarfile.TarInfo:
        ti.uid = ti.gid = 0
        ti.uname = ti.gname = "root"
        if ti.isdir():
            ti.mode = 0o755
        else:
            ti.mode = 0o755 if executable else 0o644
        return ti

    with tarfile.open(out, "w:gz") as tar:
        for f in sorted((ROOT / "jukebox").glob("*.py")):
            tar.add(f, f"jukebox/{f.name}", filter=mode)
        tar.add(BUILD / "config.toml", "config.toml", filter=mode)
        for f in sorted((BUILD / "media").rglob("*")):
            if f.is_file():
                tar.add(f, "media/" + f.relative_to(BUILD / "media").as_posix(), filter=mode)
        for f in sorted((ROOT / "pi").rglob("*")):
            if f.is_file():
                rel = f.relative_to(ROOT / "pi").as_posix()
                data = f.read_bytes().replace(b"\r\n", b"\n")  # never ship CRLF shell scripts
                ti = mode(tarfile.TarInfo(f"pi/{rel}"), executable=f.suffix in ("", ".sh"))
                ti.size = len(data)
                tar.addfile(ti, io.BytesIO(data))
    size = out.stat().st_size / 1e6
    print(f"package: {out.relative_to(ROOT)} ({size:.1f} MB)")
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=str(ROOT / "config.toml"))
    ap.add_argument("--jobs", type=int, default=4, help="parallel ffmpeg jobs")
    a = ap.parse_args()
    build(Path(a.config), a.jobs)


if __name__ == "__main__":
    main()
