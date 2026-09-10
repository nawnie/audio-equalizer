"""Decide how the equalizer must sit in the Windows audio graph.

Loopback capture is a copy of a device's mix, not an insert. If the user is
still listening to the same device Windows is mixing into, the EQ'd copy is
either a delayed double of the dry signal or complete silence, and dragging
the curve does nothing useful. The only working detour is:

    Windows default output  ->  silent/virtual device (capture)
    Audio Equalizer         ->  the speakers the user actually hears

This module is the rules. Switching the Windows default is windows_output.py.
"""

from __future__ import annotations

from dataclasses import dataclass

from .engine import AudioDevice

# Names that mean "nothing is physically attached, safe to capture".
VIRTUAL_MARKERS = (
    "steam streaming speakers",
    "cable input",
    "vb-audio",
    "voicemeeter",
    "virtual cable",
    "obs-audio",
)


def normalize_endpoint_name(name: str) -> str:
    """Collapse PortAudio / Windows / UI decorations so two labels of the same
    endpoint compare equal. Headphones show up as 20'' in one API and 20\" in
    another; loopback devices carry a [Loopback] tag the UI already strips."""
    text = (name or "").strip()
    text = text.replace(" [Loopback]", "")
    if text.endswith("(system audio)"):
        text = text[: -len("(system audio)")].rstrip()
    text = text.replace("''", '"').replace("’", "'")
    return " ".join(text.lower().split())


def is_feedback_pair(source: AudioDevice, target: AudioDevice) -> bool:
    """True when we would capture the speakers we are also playing to."""
    if not source.is_loopback:
        return False
    return normalize_endpoint_name(source.name) == normalize_endpoint_name(target.name)


@dataclass(frozen=True)
class RoutePlan:
    """What Start has to do for the selected Listen-to / Play-out-of pair."""

    illegal_feedback: bool
    takeover_required: bool
    takeover_render_name: str | None
    user_hint: str


def plan_route(source: AudioDevice, target: AudioDevice,
               default_playback: str = "") -> RoutePlan:
    """Describe the selected route without touching any device.

    takeover_required means Windows' default output must become the capture
    device while we run, otherwise the user keeps hearing the dry mix on
    `default_playback`.
    """
    if is_feedback_pair(source, target):
        return RoutePlan(
            illegal_feedback=True,
            takeover_required=False,
            takeover_render_name=None,
            user_hint=(
                f"'{target.name}' cannot be both sides. The EQ'd audio would feed "
                "straight back into the input and howl. Capture a silent device "
                "(Steam Streaming Speakers is on this machine) and play out of "
                "the speakers you actually listen to."
            ),
        )

    if not source.is_loopback:
        return RoutePlan(
            illegal_feedback=False,
            takeover_required=False,
            takeover_render_name=None,
            user_hint=(
                f"Capturing the '{source.name}' input and playing it out of "
                f"'{target.name}'."
            ),
        )

    default_is_capture = (
        normalize_endpoint_name(default_playback) == normalize_endpoint_name(source.name)
    )
    if default_is_capture:
        hint = (
            f"'{source.name}' is already the Windows default output, so everything "
            f"you play is captured and sent to '{target.name}'."
        )
    else:
        hint = (
            f"Windows is still playing the dry mix to '{default_playback or 'the current speakers'}'. "
            f"While this is running the app will point Windows at '{source.name}' "
            f"so the equalizer, not the dry mix, is what you hear on '{target.name}'."
        )

    return RoutePlan(
        illegal_feedback=False,
        takeover_required=True,
        takeover_render_name=source.name,
        user_hint=hint,
    )


def prefer_virtual_capture(sources: list[AudioDevice],
                           avoid: AudioDevice | None = None) -> AudioDevice | None:
    """Pick a loopback source that is not the speakers the user is listening to."""
    avoid_name = normalize_endpoint_name(avoid.name) if avoid is not None else ""
    virtual = []
    other = []
    for device in sources:
        if not device.is_loopback:
            continue
        if avoid_name and normalize_endpoint_name(device.name) == avoid_name:
            continue
        if any(marker in device.name.lower() for marker in VIRTUAL_MARKERS):
            virtual.append(device)
        else:
            other.append(device)
    if virtual:
        return virtual[0]
    if other:
        return other[0]
    return None
