"""
Filter maths for the equalizer.

This module knows nothing about audio devices or the GUI. It turns a list of
band gains (in decibels) into biquad filter coefficients, and applies those
coefficients to blocks of samples while remembering filter state between blocks
so the audio stays continuous.
"""

from __future__ import annotations

import numpy as np
from scipy import signal

# SciPy renamed sosfreqz to freqz_sos in 1.15. Bind whichever this install has
# so the app runs on both older and newer SciPy without a version pin.
_freqz_sos = getattr(signal, "freqz_sos", None) or signal.sosfreqz


# ---------------------------------------------------------------------------
# Band layout: the fixed frequencies the ten sliders control
# ---------------------------------------------------------------------------
# These are the standard ISO octave centre frequencies used by hardware graphic
# equalizers. Ten bands spaced one octave apart covers 20Hz-20kHz, which is the
# whole range of human hearing.
BAND_FREQUENCIES = (31.0, 62.0, 125.0, 250.0, 500.0,
                    1000.0, 2000.0, 4000.0, 8000.0, 16000.0)

NUM_BANDS = len(BAND_FREQUENCIES)

# How far a slider can travel. Plus or minus 12dB is the range most listeners
# can use without the result becoming unusable, and matches typical hardware.
MAX_GAIN_DB = 12.0

# Preamp travel. The old slider ran to -24dB, which is too wide to hit from a
# TV remote. -8dB still covers a loud curve; +6dB is enough to lift a quiet
# source without inventing clipping on a flat one.
PREAMP_MIN_DB = -8.0
PREAMP_MAX_DB = 6.0
# Half a decibel per button press: coarse enough to use from the couch,
# fine enough to land on Auto's suggestion.
PREAMP_STEP_DB = 0.5

# Default Q, exposed in the GUI as "band width". For bands spaced one octave
# apart, a Q near 1.414 makes each band's skirt meet its neighbour's at the
# halfway point, so a smooth curve across several sliders stays smooth instead
# of turning lumpy.
DEFAULT_Q = 1.414

# The lowest and highest sliders are shelves rather than bells. A bell at 31Hz
# would leave 20-25Hz untouched; a low shelf lifts or cuts everything below its
# corner, which is what someone reaching for the bass slider actually wants.
# The same reasoning applies to the 16kHz slider and treble.
LOW_SHELF_BAND = 0
HIGH_SHELF_BAND = NUM_BANDS - 1

# Shelves ignore the global band-width setting and always use a Butterworth Q.
# A shelf built with the Q that suits a bell (1.414) develops a resonant hump
# past its corner and a matching dip on the other side: asking for +8dB of bass
# actually delivers +9.8dB at 20Hz and -0.6dB at 100Hz. 0.707 is the highest Q
# that produces no overshoot, so the shelf lands on the gain that was asked for.
SHELF_Q = 0.70710678

# Extra headroom the auto-preamp leaves beyond the filter's steady-state peak,
# to absorb the brief overshoot a filter produces on a sudden transient. Half a
# decibel measured enough to keep a full-scale sweep under 0dBFS.
TRANSIENT_MARGIN_DB = 0.5


# ---------------------------------------------------------------------------
# Individual biquad designs (Robert Bristow-Johnson "Audio EQ Cookbook")
# ---------------------------------------------------------------------------
# Each function returns one second-order section as [b0, b1, b2, a0, a1, a2],
# normalised so a0 == 1, which is the layout scipy's sosfilt expects.

def _peaking(freq_hz: float, gain_db: float, q: float, sample_rate: int) -> np.ndarray:
    """A bell curve centred on freq_hz. Boosts or cuts one band and leaves the
    frequencies well above and below it alone."""
    amp = 10.0 ** (gain_db / 40.0)
    omega = 2.0 * np.pi * freq_hz / sample_rate
    alpha = np.sin(omega) / (2.0 * q)
    cos_w = np.cos(omega)

    b = np.array([1.0 + alpha * amp, -2.0 * cos_w, 1.0 - alpha * amp])
    a = np.array([1.0 + alpha / amp, -2.0 * cos_w, 1.0 - alpha / amp])
    return np.concatenate([b / a[0], a / a[0]])


def _low_shelf(freq_hz: float, gain_db: float, q: float, sample_rate: int) -> np.ndarray:
    """Lifts or cuts everything below freq_hz. This is the bass control."""
    amp = 10.0 ** (gain_db / 40.0)
    omega = 2.0 * np.pi * freq_hz / sample_rate
    alpha = np.sin(omega) / (2.0 * q)
    cos_w = np.cos(omega)
    shelf_slope = 2.0 * np.sqrt(amp) * alpha

    b = np.array([
        amp * ((amp + 1) - (amp - 1) * cos_w + shelf_slope),
        2.0 * amp * ((amp - 1) - (amp + 1) * cos_w),
        amp * ((amp + 1) - (amp - 1) * cos_w - shelf_slope),
    ])
    a = np.array([
        (amp + 1) + (amp - 1) * cos_w + shelf_slope,
        -2.0 * ((amp - 1) + (amp + 1) * cos_w),
        (amp + 1) + (amp - 1) * cos_w - shelf_slope,
    ])
    return np.concatenate([b / a[0], a / a[0]])


def _high_shelf(freq_hz: float, gain_db: float, q: float, sample_rate: int) -> np.ndarray:
    """Lifts or cuts everything above freq_hz. This is the treble control."""
    amp = 10.0 ** (gain_db / 40.0)
    omega = 2.0 * np.pi * freq_hz / sample_rate
    alpha = np.sin(omega) / (2.0 * q)
    cos_w = np.cos(omega)
    shelf_slope = 2.0 * np.sqrt(amp) * alpha

    b = np.array([
        amp * ((amp + 1) + (amp - 1) * cos_w + shelf_slope),
        -2.0 * amp * ((amp - 1) + (amp + 1) * cos_w),
        amp * ((amp + 1) + (amp - 1) * cos_w - shelf_slope),
    ])
    a = np.array([
        (amp + 1) - (amp - 1) * cos_w + shelf_slope,
        2.0 * ((amp - 1) - (amp + 1) * cos_w),
        (amp + 1) - (amp - 1) * cos_w - shelf_slope,
    ])
    return np.concatenate([b / a[0], a / a[0]])


def _bypass_section() -> np.ndarray:
    """A section that passes audio through untouched.

    Bands sitting at 0dB still get a section so the filter chain always has the
    same shape. That matters because rebuilding the chain with a different
    number of sections would invalidate the saved filter state and click."""
    return np.array([1.0, 0.0, 0.0, 1.0, 0.0, 0.0])


# ---------------------------------------------------------------------------
# Building the whole ten-band chain
# ---------------------------------------------------------------------------

def design_filter_chain(gains_db, sample_rate: int, q: float = DEFAULT_Q) -> np.ndarray:
    """Turn ten slider positions into a stack of biquads ready for sosfilt.

    Returns an (NUM_BANDS, 6) array, one row per band, in SciPy's
    second-order-section format."""
    sections = np.empty((NUM_BANDS, 6), dtype=np.float64)
    nyquist = sample_rate * 0.5

    for index, (freq, gain) in enumerate(zip(BAND_FREQUENCIES, gains_db)):
        # A band's centre must stay below the Nyquist limit or the coefficient
        # maths produces an unstable filter. At 44.1kHz Nyquist is 22kHz so the
        # 16kHz band is fine, but a device running at 32kHz puts it out of range
        # and that band has to drop out.
        if freq >= nyquist * 0.95 or abs(gain) < 0.01:
            sections[index] = _bypass_section()
        elif index == LOW_SHELF_BAND:
            sections[index] = _low_shelf(freq, gain, SHELF_Q, sample_rate)
        elif index == HIGH_SHELF_BAND:
            sections[index] = _high_shelf(freq, gain, SHELF_Q, sample_rate)
        else:
            sections[index] = _peaking(freq, gain, q, sample_rate)

    return sections


def frequency_response(sos: np.ndarray, sample_rate: int, points: int = 480):
    """Work out what the filter chain actually does across the spectrum.

    The GUI draws this as the curve behind the sliders so the user sees the real
    combined result rather than ten independent slider positions. Neighbouring
    bands overlap, so two adjacent +6dB sliders do not give +6dB between them,
    they give more -- this curve is the only honest picture of that.

    Points are spaced logarithmically because that is how pitch is perceived:
    the gap from 100Hz to 200Hz matters as much as the one from 1kHz to 2kHz."""
    top = min(20000.0, sample_rate * 0.49)
    freqs = np.logspace(np.log10(20.0), np.log10(top), points)
    _, response = _freqz_sos(sos, worN=freqs, fs=sample_rate)

    # Clamp before the log so a frequency the filter nulls completely does not
    # become negative infinity and break the drawing code.
    magnitude = np.maximum(np.abs(response), 1e-9)
    return freqs, 20.0 * np.log10(magnitude)


def suggested_preamp_db(gains_db, sample_rate: int = 48000, q: float = DEFAULT_Q) -> float:
    """The headroom the current curve needs to avoid clipping.

    Boosting a band adds energy. If the source is already near full scale that
    extra energy has nowhere to go, the waveform gets chopped flat, and it
    crackles. Pulling the whole signal down first makes room for the boost.

    How much room is the subtle part. Reading the largest slider is wrong,
    because neighbouring bands overlap: three adjacent bands at +6dB produce
    noticeably more than +6dB where their skirts add together, so a -6dB preamp
    would still clip. Measuring the peak of the actual combined response is the
    only way to get this right, and it costs one filter design."""
    gains = np.asarray(gains_db, dtype=float)
    if gains.size == 0 or np.all(np.abs(gains) < 0.01):
        return 0.0

    sos = design_filter_chain(gains, sample_rate, q)
    _, response = frequency_response(sos, sample_rate, points=256)

    # Only boosts need headroom. A curve that is entirely cuts already has room
    # to spare, and pushing the preamp positive there would invent clipping.
    peak = max(0.0, float(np.max(response)))
    if peak <= 0.0:
        return 0.0

    # The response above is the steady-state gain. A filter also overshoots
    # briefly when the signal changes suddenly, so a preamp set exactly to the
    # steady-state peak still lets transients through by a fraction of a
    # decibel. A small fixed margin covers that and is inaudible.
    return clamp_preamp_db(-(peak + TRANSIENT_MARGIN_DB))


def clamp_preamp_db(preamp_db: float) -> float:
    """Keep the preamp inside the slider's -8 to +6 range."""
    return float(min(PREAMP_MAX_DB, max(PREAMP_MIN_DB, preamp_db)))


def nudge_preamp_db(preamp_db: float, steps: int) -> float:
    """Move the preamp by `steps` of PREAMP_STEP_DB and stop at the ends."""
    return clamp_preamp_db(preamp_db + steps * PREAMP_STEP_DB)


# ---------------------------------------------------------------------------
# What to do when the signal is still too loud
# ---------------------------------------------------------------------------

def design_highpass(cutoff_hz: float, sample_rate: int) -> np.ndarray | None:
    """Two-pole Butterworth high-pass, or None when rumble filter is off.

    Mixing consoles put this before the graphic EQ so 31 Hz energy from
    footsteps and HVAC never reaches the speakers. Below ~12 Hz it is a no-op
    because the cutoff would sit under the first FFT bin we care about."""
    cutoff = float(cutoff_hz)
    nyquist = sample_rate * 0.45
    if cutoff < 12.0 or cutoff >= nyquist:
        return None
    return signal.butter(2, cutoff, btype="highpass", fs=sample_rate, output="sos")


def protect_output(block: np.ndarray, soft: bool = False) -> np.ndarray:
    """Decide how the app behaves when EQ'd audio exceeds full scale.

    The preamp makes room for the *expected* peak, but it cannot guarantee the
    result never goes over: the source may already be mastered to 0dBFS, or the
    user may drag the preamp up because the result was too quiet. Something has
    to happen to the samples above 1.0, and the choice is audible.

    The realistic options, roughly from most transparent to most protective:

      Hard clamp (what this does now)
          Anything past full scale becomes exactly full scale. Simple and
          predictable, but a clamped waveform has sharp corners, and sharp
          corners are broadband harmonics -- it sounds like crackling or
          buzzing on the loudest moments.

      Soft clip, e.g. block / (1 + |block|) or tanh
          Rounds the peaks instead of shearing them. The distortion is gentler
          and mostly low-order harmonics, which reads as "warm" rather than
          "broken". Costs a little loudness and is never truly transparent,
          because it bends samples that were not going to clip either.

      Look-ahead limiter
          Detect an approaching peak and duck the gain smoothly before it
          arrives, then recover. Genuinely clean -- this is what mastering
          software does -- but it needs a delay line the length of the
          look-ahead window, which adds latency to a path that already has
          about 30ms of it.

      Adaptive preamp
          Notice the clipping and quietly wind the preamp down until it stops.
          Nothing distorts, but the volume changes by itself, which is
          disconcerting when the user did not ask for it.

    TODO(Shawn): pick the behaviour you want here. The clip light in the status
    bar already shows when this is being hit, so "leave it clamped and show the
    warning" is a legitimate answer -- it keeps the app honest about what the
    curve is doing rather than hiding it.

    Args:
        block: EQ'd audio, shape (frames, channels), float32, nominally -1..1.

    Returns:
        The block to send to the speaker, same shape and dtype.
    """
    if soft:
        # tanh rounds the peaks instead of shearing them. Divide by tanh(1) so
        # a full-scale sample still lands at full scale and quieter samples
        # stay nearly linear.
        return (np.tanh(block) / np.tanh(1.0)).astype(np.float32)
    return np.clip(block, -1.0, 1.0).astype(np.float32)


# ---------------------------------------------------------------------------
# The live filter: applies the chain to audio as it streams past
# ---------------------------------------------------------------------------

class EqualizerProcessor:
    """Applies the ten-band EQ to blocks of audio.

    Audio arrives in small blocks a few milliseconds long. A biquad has memory,
    since its output depends on the two samples before it, so the leftover state
    from one block has to carry into the next or every block boundary clicks.
    This class owns that state.
    """

    def __init__(self, sample_rate: int = 48000, channels: int = 2):
        self.sample_rate = sample_rate
        self.channels = channels
        self.q = DEFAULT_Q

        self._gains_db = np.zeros(NUM_BANDS)
        self._preamp_linear = 1.0
        self._enabled = True
        self._hpf_hz = 0.0
        self._soft_clip = False
        self._balance = 0.0          # -1 full left, +1 full right

        self._sos = design_filter_chain(self._gains_db, sample_rate, self.q)
        self._state = self._fresh_state()
        self._hpf_sos = None
        self._hpf_state = None

        # Peak level of the most recent block, read by the GUI's clip light.
        self.last_peak = 0.0

    def _fresh_state(self) -> np.ndarray:
        """Empty filter memory: two delay slots per section, per channel."""
        return np.zeros((NUM_BANDS, self.channels, 2))

    # -- settings the GUI changes while audio is running --------------------

    def set_gains(self, gains_db) -> None:
        """Move the sliders. Coefficients are swapped in place and the filter
        state is deliberately kept, so dragging a slider glides instead of
        clicking on every mouse move."""
        self._gains_db = np.asarray(gains_db, dtype=np.float64)
        self._sos = design_filter_chain(self._gains_db, self.sample_rate, self.q)

    def set_q(self, q: float) -> None:
        self.q = float(q)
        self.set_gains(self._gains_db)

    def set_preamp_db(self, preamp_db: float) -> None:
        self._preamp_linear = 10.0 ** (clamp_preamp_db(preamp_db) / 20.0)

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = bool(enabled)

    def set_highpass_hz(self, cutoff_hz: float) -> None:
        """Rumble filter. 0 Hz means off."""
        self._hpf_hz = float(cutoff_hz)
        self._hpf_sos = design_highpass(self._hpf_hz, self.sample_rate)
        if self._hpf_sos is None:
            self._hpf_state = None
        else:
            self._hpf_state = np.zeros((self._hpf_sos.shape[0], self.channels, 2))

    def set_soft_clip(self, enabled: bool) -> None:
        self._soft_clip = bool(enabled)

    def set_balance(self, balance: float) -> None:
        """-1 is left only, 0 is centre, +1 is right only."""
        self._balance = float(np.clip(balance, -1.0, 1.0))

    def set_format(self, sample_rate: int, channels: int) -> None:
        """Called when the audio device changes underneath us. Coefficients are
        frequency-dependent, so they must be recalculated for the new rate, and
        the state array resized if the channel count changed."""
        self.sample_rate = int(sample_rate)
        self.channels = int(channels)
        self._sos = design_filter_chain(self._gains_db, self.sample_rate, self.q)
        self._state = self._fresh_state()
        self.set_highpass_hz(self._hpf_hz)

    @property
    def gains_db(self) -> np.ndarray:
        return self._gains_db.copy()

    @property
    def sos(self) -> np.ndarray:
        return self._sos

    # -- the hot path ------------------------------------------------------

    def process(self, block: np.ndarray) -> np.ndarray:
        """Filter one block of audio, shaped (frames, channels).

        This runs inside the audio callback thousands of times a second, so it
        must not allocate unnecessarily, lock, or raise."""
        if block.size == 0:
            return block

        if not self._enabled:
            self.last_peak = float(np.max(np.abs(block)))
            return block

        # Preamp first. Boosting bands adds energy, so the preamp pulls the
        # signal down beforehand to leave room for that boost.
        work = block.astype(np.float64) * self._preamp_linear

        if self._hpf_sos is not None and self._hpf_state is not None:
            work, self._hpf_state = signal.sosfilt(
                self._hpf_sos, work, axis=0, zi=self._hpf_state)

        # sosfilt runs along axis 0 (time) and treats each column as its own
        # independent signal, so both stereo channels filter in a single call.
        work, self._state = signal.sosfilt(self._sos, work, axis=0, zi=self._state)

        if self._balance != 0.0 and work.shape[1] >= 2:
            # Equal-power pan: centre is unchanged, full left/right mute the
            # opposite channel without a hole in the middle.
            angle = (self._balance + 1.0) * 0.25 * np.pi
            work[:, 0] *= np.cos(angle) * np.sqrt(2.0)
            work[:, 1] *= np.sin(angle) * np.sqrt(2.0)

        # Measure before protecting, so the clip light reports how far over the
        # signal actually went rather than the post-clamp value, which by
        # definition never exceeds 1.0 and would never light up.
        self.last_peak = float(np.max(np.abs(work)))
        return protect_output(work.astype(np.float32), soft=self._soft_clip)
