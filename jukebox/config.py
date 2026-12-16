"""Load config.toml into plain dataclasses."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from . import SONG_KEYS


@dataclass
class SongEntry:
    key: str
    title: str = ""
    artist: str = ""
    file: str = ""
    intro: str = ""


@dataclass
class Settings:
    switch_cooldown: float = 1.5
    space_cooldown: float = 0.5
    intro_gap: float = 0.4
    shuffle_gap: float = 1.0
    stale_key_seconds: float = 5.0
    fade_ms: int = 150
    max_percent: int = 80
    default_level: int = 6
    combo: tuple[str, ...] = ("ctrl", "alt", "p")
    hold_seconds: float = 3.0
    parent_timeout: float = 60.0
    confirm_seconds: float = 5.0
    output_priority: tuple[str, ...] = ("bluetooth", "usb", "jack")
    bluetooth_mac: str = ""


@dataclass
class Config:
    path: Path
    media_dir: Path
    settings: Settings
    songs: dict[str, SongEntry] = field(default_factory=dict)
    raw: dict = field(default_factory=dict)


def load_config(path: str | Path) -> Config:
    path = Path(path).resolve()
    with open(path, "rb") as f:
        raw = tomllib.load(f)

    player = raw.get("player", {})
    volume = raw.get("volume", {})
    parent = raw.get("parent", {})
    audio = raw.get("audio", {})
    d = Settings()
    s = Settings(
        switch_cooldown=float(player.get("switch_cooldown", d.switch_cooldown)),
        space_cooldown=float(player.get("space_cooldown", d.space_cooldown)),
        intro_gap=float(player.get("intro_gap", d.intro_gap)),
        shuffle_gap=float(player.get("shuffle_gap", d.shuffle_gap)),
        stale_key_seconds=float(player.get("stale_key_seconds", d.stale_key_seconds)),
        fade_ms=int(player.get("fade_ms", d.fade_ms)),
        max_percent=max(1, min(100, int(volume.get("max_percent", d.max_percent)))),
        default_level=max(1, min(10, int(volume.get("default_level", d.default_level)))),
        combo=tuple(str(k).lower() for k in parent.get("combo", d.combo)),
        hold_seconds=float(parent.get("hold_seconds", d.hold_seconds)),
        parent_timeout=float(parent.get("timeout_seconds", d.parent_timeout)),
        confirm_seconds=float(parent.get("confirm_seconds", d.confirm_seconds)),
        output_priority=tuple(audio.get("output_priority", d.output_priority)),
        bluetooth_mac=str(audio.get("bluetooth_mac", "")).strip(),
    )

    songs: dict[str, SongEntry] = {}
    raw_songs = {str(k).lower(): v for k, v in raw.get("songs", {}).items()}
    for key in SONG_KEYS:
        v = raw_songs.get(key, {}) or {}
        songs[key] = SongEntry(
            key=key,
            title=str(v.get("title", "")).strip(),
            artist=str(v.get("artist", "")).strip(),
            file=str(v.get("file", "")).strip(),
            intro=str(v.get("intro", "")).strip(),
        )

    media_dir = Path(raw.get("media_dir", "media"))
    if not media_dir.is_absolute():
        media_dir = path.parent / media_dir
    return Config(path=path, media_dir=media_dir, settings=s, songs=songs, raw=raw)
