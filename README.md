# Audio Equalizer

<p align="center"><strong>A focused system audio equalizer for Windows.</strong><br/>Shape the response curve, watch the spectrum, and route the result safely to your headphones.</p>

<p align="center"><img src="assets/equalizer-hero.svg" alt="Audio Equalizer response curve" width="900" /></p>

<p align="center"><a href="#install">Install</a> · <a href="#safe-routing">Safe routing</a> · <a href="#using-it">Controls</a></p>

![Platform](https://img.shields.io/badge/platform-Windows-1677ff?style=flat-square)
![Python](https://img.shields.io/badge/Python-3.13-3776ab?style=flat-square)
![Audio](https://img.shields.io/badge/audio-WASAPI%20loopback-f0a13c?style=flat-square)

Audio Equalizer is a native PySide6 app with a live spectrum analyser, editable ten-band response curve, presets, preamp protection, and WASAPI loopback routing. It is designed to stay readable on high-DPI Windows laptops and external monitors.

<p align="center"><img src="assets/equalizer-routing.svg" alt="Safe audio routing diagram" width="900" /></p>

## Install

Download the latest Windows bundle from [Releases](https://github.com/nawnie/audio-equalizer/releases/latest), unzip it, and double-click **Install Audio Equalizer.bat**. The installer creates a local Python environment, installs the locked dependencies, and launches the app. No system driver or administrator account is required.

For a developer checkout:

```powershell
py -3.13 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\pythonw.exe main.py
```

A ten-band system-wide equalizer for Windows, with a live spectrum analyser and
a directly editable response curve.

![](assets/audioeq.ico)

Launch it from the **Audio Equalizer** shortcut on the desktop, or run
`AudioEQ.bat` from this folder.

---

## Safe routing

This is the one part worth understanding, because it is not obvious and the app
cannot do it for you.

Windows does not let an ordinary program insert itself into the system audio
path. Doing that properly requires a signed kernel driver (which is what
Equalizer APO installs). What Windows *does* allow is **loopback capture**: any
program can ask for a copy of everything being mixed to a given output device.

So the app works as a detour:

```
   your music player
          |
          v
   [ a device you do NOT listen to ]     <- Windows default output
          |
          |  loopback capture
          v
   [ Audio Equalizer: capture -> EQ -> play ]
          |
          v
   [ your real speakers or headphones ]  <- what you actually hear
```

The capture device and the playback device **must be different**. If you capture
the loopback of the same speakers you are playing out of, the equalized audio
gets captured again, goes round the loop, and builds into a howl within a couple
of seconds.

**Take over Windows output while running** (on by default) is the part that
actually makes the curve change what you hear. Loopback is only a copy: if
Windows is still mixing to your headphones, you hear the dry mix no matter
what the sliders do. On Start the app points Windows at the Listen-to device
(Steam Streaming Speakers on this machine); on Stop it puts the previous
output back. If a playing app ignores the new default, pause and resume it.

### Setting it up on this machine

You already have a spare virtual output device — `Steam Streaming Speakers` —
which is ideal, because nothing is physically attached to it.

1. In Audio Equalizer, set:
   - **Listen to** → `Speakers (Steam Streaming Speakers)  (system audio)`
   - **Play out of** → `Headphones (onn. 20'' Soundbar)` (or whatever you are
     actually wearing)
   - Leave **Take over Windows output while running** checked
2. Press **Start**. Windows is moved to Steam Streaming Speakers; sound comes
   back through the equalizer on your headphones.

If both dropdowns were the same device from an older session, Start now retargets
capture to Steam Streaming Speakers instead of refusing.

To go back to normal, press **Stop**.

If you would rather not switch the Windows default around, uncheck takeover and
set the Windows output yourself — or capture a real input such as a line-in.

### If your sound ever disappears

Taking over the default output is a change that outlives the process. If the app
is force-killed, crashes, or the machine loses power mid-session, `Stop` never
runs, and Windows is left playing everything into the silent capture device. You
then get no sound from anything, with no error and no obvious cause.

The app writes down what to restore **before** it changes anything, so the next
launch detects the stale takeover, puts your real speakers back, and says so.
**If you have no sound and the app is closed, just launch it** — that is the fix.

Only one copy runs at a time; launching a second raises the first window instead.
Two copies both taking over the default would leave the machine pointing at a
device neither of them knows to restore.

---

## Using it

| Control | What it does |
| --- | --- |
| **Drag a dot** | Change that band. Hold **Shift** for fine adjustment. |
| **Double-click a dot** | Return that band to 0 dB. |
| **Scroll over a dot** | Nudge in 0.5 dB steps. |
| **EQ On / EQ Off** | Bypass, to A/B the curve against the original. |
| **Fit** | Sets preamp to the headroom the current curve needs. |
| **Rumble / Balance / Soft clip** | Advanced: high-pass before the graphic EQ, equal-power pan, tanh peaks instead of hard clamp. |
| **Minimize** | Goes to the system tray (same `assets/audioeq.ico` as the desktop shortcut). Click the tray icon to restore. The window **X** still quits. |
| **Preset** | **Auto** watches the mix and eases toward TV Dialogue, Game Detail, Punch, In-room, or Quiet Listening. Then seventeen built-in curves. **Save…** stores your own. |
| **Preamp** | Overall level, −8 to +6 dB. **−** / **+** nudge 0.5 dB for TV remotes. |
| **Auto** | Sets the preamp the current curve needs, clamped to that range. |
| **Width** | Band Q. Narrow is surgical, wide blends bands together. |
| **Flatten** | Everything back to 0 dB. |

Last-used curve, devices, window size, Auto, and Advanced controls are saved
locally in `presets/settings.json` (not committed). Type and chrome scale with
the window.

The orange line is the **actual combined response**, not the ten slider
positions. That distinction matters: neighbouring bands overlap, so two adjacent
bands at +6 dB produce more than +6 dB between them. The curve shows the truth.

### About the preamp

Boosting frequencies adds energy. If the music is already mastered near full
scale, that extra energy has nowhere to go, the waveform gets chopped flat, and
it crackles. The preamp pulls everything down first to make room.

**Auto** measures the peak of the real combined response rather than reading the
largest slider, which is why it sometimes asks for more than you would expect —
`Game Detail` needs −6.9 dB even though its tallest band is only +5.0 dB.

The **Output** meter turns red when the signal clips.

---

## Note on Equalizer APO

`C:\Program Files\EqualizerAPO\` on this machine contains a `config` folder and
some device `.reg` backups, but **no program**: no DLLs, no uninstall entry.
Equalizer APO was installed at some point and removed, leaving its configuration
behind.

That matters because writing to `config.txt` there does nothing at all. This app
therefore does its own filtering rather than delegating to APO. If you ever
reinstall Equalizer APO, it will do system-wide EQ at the driver level with no
device juggling and no added latency, which is a better answer than loopback
routing — this app is what works *without* it.

---

## How it works inside

| File | Responsibility |
| --- | --- |
| `eqapp/dsp.py` | Biquad design and the filter that runs on the audio. |
| `eqapp/engine.py` | Capture, resampling, the ring buffer, playback. |
| `eqapp/presets.py` | Built-in curves, saved curves, settings. |
| `eqapp/ui/curve_view.py` | Spectrum analyser and the draggable curve. |
| `eqapp/ui/main_window.py` | Routing, presets, meters, status. |
| `main.py` | Entry point. |

Points worth knowing if you change it:

- **Ten bands, but the outer two are shelves.** A bell filter at 31 Hz would
  leave 20–25 Hz untouched. The bass and treble controls are low and high
  shelves so they move the whole end of the spectrum.
- **Shelves use Q = 0.707, ignoring the Width control.** Any higher and a shelf
  develops a resonant hump past its corner: asking for +8 dB of bass would
  deliver +9.8 dB at 20 Hz and a −0.6 dB dent at 100 Hz.
- **Filtering keeps state between blocks** (`sosfilt` with `zi`), which is what
  stops every 11 ms block boundary from clicking.
- **Resampling only converts whole ratio-units.** 48 kHz → 44.1 kHz is 147/160,
  so 512 input frames is 470.4 output frames. Rounding that every block leaks a
  fraction of a sample each time, and the accumulating phase error clicks.
- **Two sound cards never share a clock.** The ring buffer absorbs the drift and
  the playback callback nudges the level back to target, dropping a single
  sample when it creeps up. Growing buffer = growing delay.

---

## Verified

Measured on this machine, not assumed:

- Filter response matches the design to **0.00 dB** at band centres, offline and
  through real WASAPI loopback capture.
- Block-boundary continuity is **exact** (0.000e+00 difference between filtering
  one long buffer and the same audio in 256-sample blocks).
- Resampling 48 kHz → 44.1 kHz produces **exactly** the right number of samples
  with artefacts about **85 dB** below the signal.
- End-to-end through the Realtek driver: **0.00 dB** error and **0.00 dB**
  run-to-run repeatability.

One caveat found while testing: the **Steam Streaming** virtual devices are not
transparent. Three identical passes through them varied by up to **11.5 dB**,
because they apply their own dynamic processing. They are fine as the silent
capture device in the routing above — whatever they do happens before the EQ and
applies equally either way — but do not use them to *measure* anything.

---

## Requirements

Python 3.13 with the bundled `.venv`. To rebuild it:

```
py -3.13 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

`PyAudioWPatch` is the load-bearing dependency: it is a PyAudio fork carrying
the WASAPI loopback patch. The standard PortAudio build that `sounddevice` ships
does not expose loopback capture on Windows at all.
