# Toddler Jukebox

A screenless music player for a Raspberry Pi with a keyboard and speakers.
Each key A–Z and 0–9 plays a song, after a voice intro ("A! Baby Shark, by Pinkfong").
It is built to survive a toddler banging on the keyboard.

## Kid mode

| Key | What happens |
|---|---|
| A–Z, 0–9 | Plays the voice intro, then the song, then goes quiet. The number pad works too. |
| Space | Pause or unpause. |
| Enter | Shuffle all songs (no intros, no repeats until every song has played). Enter again skips to the next song. |
| Anything else | Ignored. |

Protection against key mashing:
- After a song switch, new switches are ignored for 1.5 s.
- Held keys and key repeat are ignored.
- If two or more keys are pressed at once, nothing happens.
- Pressing the key of the song that is already playing does nothing. If that song is paused, it resumes.
- A key held down for more than 5 s (something resting on the keyboard) stops counting as pressed, so it can't block the other keys.

## Parent mode

**To enter:** hold **Ctrl + Alt + P for 3 seconds**, with no other keys down. Holding them again (or pressing Esc) goes back to kid mode. Parent mode also returns to kid mode by itself after 60 s without a key press.

| Key | Action |
|---|---|
| H | Says these options out loud |
| ↑ / ↓ | Volume 1–10, spoken. The setting is kept through restarts and power loss. |
| O | Switch speaker (Bluetooth, USB, headphone jack). The choice is remembered. |
| B | Bluetooth on/off. Off disconnects the speaker and stops the jukebox from reconnecting, so you can use it with something else. The choice is remembered. |
| I | Says the Pi's network address, for SSH |
| S S | Safe shutdown |
| R R | Restart |
| Q Q | Quit to the console. The jukebox stays off until the next restart. |
| Esc | Back to kid mode |

## Try it on your PC first

Requirements: Python 3.11+ and mpv (`winget install shinchiro.mpv`). ffmpeg is needed for building.

```powershell
python tools/prepare.py        # generates the placeholder voices and tunes (about 30 s)
python -m jukebox --sim        # plays through your PC speakers
```

The simulator can't detect held keys, so it has some special keys:

| Simulator key | Does |
|---|---|
| ` (backtick) or F12 | Acts like holding Ctrl+Alt+P |
| ~ | Simulates a palm smash |
| Ctrl+C | Quits |

The simulator saves its volume setting to `state.json` in the project folder.

Run the tests with `python -m unittest`. The tests in `tests/test_player_mpv.py` drive a real mpv with the audio muted.

## Adding songs and your voice recordings

**No audio is included in this repository.** The song list in `config.toml` is an example of one family's setup. Bring your own music files and recordings, or edit the list. A key whose file is missing plays a short placeholder tune, so the jukebox still runs without any of them.

1. **Songs:** copy them into `media/songs/` in any common audio format. Then fill in `config.toml`:
   ```toml
   a = { title = "Baby Shark", artist = "Pinkfong", file = "songs/baby-shark.mp3" }
   ```
   A key with an empty `file` plays a short made-up placeholder tune.
2. **Recordings:** save one file per key in `media/intros/`, named after the key: `a.wav`, `b.m4a`, …, `0.mp3`, … `9.wav`. Any format works.
   - Say it the way you want your child to hear it, e.g. "A! Baby Shark, by Pinkfong!"
   - Until you record a key, its intro is a computer voice reading the title and artist from `config.toml`. Re-run `tools/prepare.py`, or just deploy, after changing titles.
3. **Volume levelling:** you don't need to match levels. The build evens out the loudness of every song and recording, so nothing comes out suddenly louder than the rest.

## Setting up the Raspberry Pi (Pi 3 or 4)

1. **Flash the SD card** with Raspberry Pi Imager, choosing **Raspberry Pi OS Lite (64-bit)**. Under OS customisation, set:
   - hostname `jukebox`
   - a username and password
   - your Wi-Fi
   - **Enable SSH → allow public-key authentication only**, pasting in your PC's public key. To create one: run `ssh-keygen -t ed25519`, then `type $env:USERPROFILE\.ssh\id_ed25519.pub` and copy what it prints.
2. **Boot the Pi.** Plug in the keyboard and speakers and give it a minute or two for the first boot.
   - Recent Raspberry Pi OS releases ask for a password for `sudo`, but the deploy runs `sudo` over SSH with no way to type one. Allow it once (this asks for the Pi password; it should print `parsed OK`):
     ```powershell
     ssh -t you@jukebox.local "echo 'you ALL=(ALL) NOPASSWD: ALL' | sudo tee /etc/sudoers.d/010_you-nopasswd >/dev/null && sudo chmod 0440 /etc/sudoers.d/010_you-nopasswd && sudo visudo -cf /etc/sudoers.d/010_you-nopasswd"
     ```
     Replace every `you` with your Pi username.
3. **Run the first deploy** from this folder:
   ```powershell
   .\deploy.ps1 -Target you@jukebox.local -Setup
   ```
   This installs the packages, creates a `jukebox` service user, and toddler-proofs the OS: Ctrl+Alt+Del is disabled, power and sleep keys are ignored, SysRq is off, and a hardware watchdog is turned on. Then it installs the app, switches on the **read-only SD card protection**, and reboots. When you hear the chime, it's ready.

### Updating songs, recordings or settings later

```powershell
.\deploy.ps1
```

It builds, turns protection off (one reboot), installs, and turns protection back on (a second reboot). It takes about 2–3 minutes and needs no other steps.

### Bluetooth speaker

```powershell
.\deploy.ps1 -Maintenance            # install and leave protection OFF
ssh -t you@jukebox.local sudo jukebox-bt-pair
.\deploy.ps1 -Protect                # protection back ON
```

Speaker priority is **Bluetooth, then USB, then headphone jack**. You can change the order in `config.toml` under `[audio] output_priority`. If the Bluetooth speaker is off, sound uses the next speaker in the list. The jukebox retries the Bluetooth speaker every 20 s. To use the speaker with another device, press B in parent mode to turn the jukebox's Bluetooth off (it then plays through the next speaker in the list), and B again to take the speaker back. Press O in parent mode to pick a specific speaker.

## How it survives a toddler

- **Keyboard takeover:** the app takes exclusive control of every keyboard, so key presses never reach Linux. There's no way to switch consoles, reboot or kill it from the keyboard.
- **Keyboard unplugged:** keyboards are re-scanned every 2 s, so pulling the keyboard out and plugging it back in just works.
- **Auto-restart:** a systemd user service starts the app at boot and restarts it within 1 s if it crashes. A 30 s watchdog restarts it if it hangs. mpv is restarted if it dies.
- **Power loss:** the SD card is read-only (overlay file system), so yanking the power can't corrupt it. The volume and speaker choice are saved to a small file on the boot partition, which stays writable. That file is written atomically and synced.

## Troubleshooting

```bash
ssh you@jukebox.local
jukebox-protect status                                     # on/off
sudo journalctl _SYSTEMD_USER_UNIT=jukebox.service -n 100  # app log (since the last boot)
pactl list short sinks                                     # (as the jukebox user) speakers PipeWire sees
cat /boot/firmware/jukebox-state.json                      # saved volume and speaker
```

## Layout

```
jukebox/        the app (core.py is the state machine; no I/O)
config.toml     key → song mapping and settings
media/          songs/, intros/ (your files) plus generated placeholders and voice prompts
tools/          prepare.py (placeholders), build.py (normalize + package)
pi/             setup script, systemd unit, protect/install/save-state/bt-pair helpers
deploy.ps1      build + install on the Pi
tests/
```
