"""
Built-in EQ curves, plus saving and loading the user's own.

Preset gains are listed in band order, matching dsp.BAND_FREQUENCIES:
    31   62   125  250  500  1k   2k   4k   8k   16k Hz
"""

from __future__ import annotations

import json
from pathlib import Path

# Everything the app writes lives beside the app itself rather than in the
# registry or AppData, so the whole thing stays portable: copy the folder to
# another machine and the presets come with it.
APP_ROOT = Path(__file__).resolve().parent.parent
PRESET_FILE = APP_ROOT / "presets" / "user_presets.json"
SETTINGS_FILE = APP_ROOT / "presets" / "settings.json"


# ---------------------------------------------------------------------------
# The shipped curves
# ---------------------------------------------------------------------------
# Each is a listening intent rather than a genre label where possible, since
# "what am I trying to hear better" is the question someone actually has.

BUILTIN_PRESETS: dict[str, list[float]] = {
    "Flat":            [0, 0, 0, 0, 0, 0, 0, 0, 0, 0],

    # Lifts the bottom two octaves and leaves the voice range alone, so it adds
    # weight without the muddiness that comes from boosting 250Hz.
    "Bass Boost":      [7.0, 6.0, 4.0, 1.5, 0, 0, 0, 0, 0, 0],

    # Air and detail at the top. The 4kHz band is kept modest because that is
    # where sibilance lives and boosting it makes vocals harsh.
    "Treble Boost":    [0, 0, 0, 0, 0, 1.0, 2.0, 3.0, 5.0, 6.0],

    # The classic smile curve: both ends up, mids scooped. Exciting on casual
    # listening, though it pushes vocals back in the mix.
    "V-Shape":         [5.0, 4.0, 2.0, -1.0, -2.5, -1.5, 0.5, 2.5, 4.0, 5.0],

    # Pulls down the rumble and lifts presence so speech cuts through. Good for
    # podcasts, audiobooks and meetings on laptop speakers.
    "Speech Clarity":  [-6.0, -5.0, -3.0, -0.5, 2.0, 4.0, 4.5, 3.0, 0.5, -2.0],

    # Gentle wide lift at both ends, nothing sharp. Suits acoustic and orchestral
    # material where the recording is already balanced.
    "Classical":       [2.5, 2.0, 1.0, 0, -0.5, 0, 0.5, 1.5, 2.5, 3.0],

    # Sub weight plus a crisp top for electronic music, with a small dip at
    # 500Hz to stop the low end masking everything above it.
    "Electronic":      [6.0, 5.0, 1.5, 0, -1.5, 0.5, 2.0, 3.0, 4.5, 5.0],

    # Human hearing loses sensitivity at both extremes as volume drops, so quiet
    # listening needs both ends lifted to sound tonally correct. This is the
    # old "loudness" button.
    "Quiet Listening": [8.0, 6.5, 3.0, 0.5, 0, 0.5, 1.5, 3.0, 5.0, 7.0],

    # Cuts the low end that travels through walls while keeping speech
    # intelligible, for listening without disturbing anyone.
    "Late Night":      [-8.0, -6.0, -3.0, 0.5, 2.5, 3.0, 2.0, 1.0, -0.5, -2.0],

    # Lifts the 2-8kHz range where footsteps, reloads and directional cues sit,
    # and trims the explosions that otherwise mask them.
    "Game Detail":     [-3.0, -2.0, -0.5, 0, 1.5, 3.0, 4.5, 5.0, 3.0, 0],
}


# ---------------------------------------------------------------------------
# The user's own saved curves
# ---------------------------------------------------------------------------

def load_user_presets() -> dict[str, list[float]]:
    """Read saved curves. A missing or corrupt file is not worth an error
    dialog on startup -- the app just starts with the built-ins."""
    if not PRESET_FILE.exists():
        return {}
    try:
        data = json.loads(PRESET_FILE.read_text(encoding="utf-8"))
        return {str(k): [float(x) for x in v]
                for k, v in data.items() if isinstance(v, list) and len(v) == 10}
    except (json.JSONDecodeError, OSError, TypeError, ValueError):
        return {}


def save_user_preset(name: str, gains) -> None:
    presets = load_user_presets()
    presets[name] = [round(float(g), 2) for g in gains]
    _write_json(PRESET_FILE, presets)


def delete_user_preset(name: str) -> None:
    presets = load_user_presets()
    presets.pop(name, None)
    _write_json(PRESET_FILE, presets)


def all_presets() -> dict[str, list[float]]:
    """Built-ins first, then the user's, so custom names win on a clash."""
    combined = dict(BUILTIN_PRESETS)
    combined.update(load_user_presets())
    return combined


# ---------------------------------------------------------------------------
# Remembering device choices between runs
# ---------------------------------------------------------------------------

def load_settings() -> dict:
    if not SETTINGS_FILE.exists():
        return {}
    try:
        return json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def save_settings(settings: dict) -> None:
    _write_json(SETTINGS_FILE, settings)


def _write_json(path: Path, payload: dict) -> None:
    """Write via a temporary file and swap it in.

    Settings are saved when the window closes, which is exactly when the machine
    might be shutting down. Writing in place risks being interrupted partway and
    leaving a truncated file that fails to parse on next launch."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(path.suffix + ".tmp")
        temp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        temp.replace(path)
    except OSError:
        # Losing a preset is not worth taking the app down for.
        pass
