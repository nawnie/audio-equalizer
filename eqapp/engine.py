"""
The live audio path: capture what Windows is playing, run it through the EQ,
and push it back out to a speaker.

The shape of the problem
------------------------
Windows will not let a normal program insert itself into the system audio path
-- that needs a signed driver. What it will do is let us *listen* to any output
device via WASAPI loopback, which hands us a copy of everything mixed to that
device. So the app works as a detour:

    app plays to device A  ->  we loopback-capture A  ->  EQ  ->  we play to B

Device A has to be one nobody is listening to, or the EQ'd audio gets captured
again and the loop howls. See the feedback guard in AudioEngine.start().
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from math import gcd

import numpy as np
import pyaudiowpatch as pyaudio
from scipy import signal

from .dsp import EqualizerProcessor

# Audio is handed to us in blocks. Smaller blocks mean less delay between an app
# making a sound and hearing it, but leave the CPU less slack before it misses a
# deadline and the audio stutters. 512 frames is about 11ms at 48kHz, which
# stays under the threshold where lip-sync on video becomes noticeable.
DEFAULT_BLOCK_FRAMES = 512

# We always work in stereo. Loopback endpoints present a stereo mix regardless of
# how many speakers are physically attached, so this is not a limitation in
# practice, and it keeps the filter state a fixed shape.
CHANNELS = 2


@dataclass(frozen=True)
class AudioDevice:
    """One selectable entry in the input or output dropdown."""
    index: int
    name: str
    sample_rate: int
    channels: int
    is_loopback: bool = False

    @property
    def label(self) -> str:
        suffix = "  (system audio)" if self.is_loopback else ""
        return f"{self.name}{suffix}"


# ---------------------------------------------------------------------------
# Finding devices
# ---------------------------------------------------------------------------

def list_devices():
    """Return (capture_sources, playback_targets, default_playback_name).

    Capture sources are WASAPI loopback endpoints -- one per output device --
    plus any real recording inputs like a line-in or Stereo Mix. Playback
    targets are ordinary output devices."""
    audio = pyaudio.PyAudio()
    capture_sources: list[AudioDevice] = []
    playback_targets: list[AudioDevice] = []
    default_playback = ""

    try:
        wasapi = audio.get_host_api_info_by_type(pyaudio.paWASAPI)
        wasapi_index = wasapi["index"]

        try:
            default_playback = audio.get_device_info_by_index(
                wasapi["defaultOutputDevice"])["name"]
        except (OSError, KeyError):
            default_playback = ""

        # Loopback endpoints: these are what let us hear the system mix. They
        # are virtual devices PyAudioWPatch exposes alongside each real output.
        for info in audio.get_loopback_device_info_generator():
            capture_sources.append(AudioDevice(
                index=int(info["index"]),
                # The name arrives as 'Speakers (Realtek) [Loopback]'. The tag is
                # noise in a dropdown that is already labelled "capture from".
                name=str(info["name"]).replace(" [Loopback]", ""),
                sample_rate=int(info["defaultSampleRate"]),
                channels=int(info["maxInputChannels"]),
                is_loopback=True,
            ))

        # Real inputs and outputs on the WASAPI host API.
        for i in range(audio.get_device_count()):
            info = audio.get_device_info_by_index(i)
            if info["hostApi"] != wasapi_index:
                continue
            if info.get("isLoopbackDevice", False):
                continue

            if info["maxOutputChannels"] > 0:
                playback_targets.append(AudioDevice(
                    index=i,
                    name=str(info["name"]),
                    sample_rate=int(info["defaultSampleRate"]),
                    channels=int(info["maxOutputChannels"]),
                ))
            elif info["maxInputChannels"] > 0:
                # A microphone or line-in. Useful for EQ'ing a turntable or an
                # instrument coming in on the sound card.
                capture_sources.append(AudioDevice(
                    index=i,
                    name=str(info["name"]),
                    sample_rate=int(info["defaultSampleRate"]),
                    channels=int(info["maxInputChannels"]),
                ))
    finally:
        audio.terminate()

    return capture_sources, playback_targets, default_playback


# ---------------------------------------------------------------------------
# Rate conversion between two devices that disagree
# ---------------------------------------------------------------------------

class Resampler:
    """Converts a stream from one sample rate to another, block by block.

    Why this is needed: the capture device runs at whatever rate the app feeding
    it chose, and the speaker we play out of has its own rate fixed by its
    Windows 'Default Format'. Those often differ -- 48000Hz into a 44100Hz
    headset is the common case -- and WASAPI simply refuses to open a stream at
    the wrong rate.

    Why it keeps a tail: resampling is a filtering operation, so producing
    correct output near the start of a block needs the samples immediately
    before it. Handed each block in isolation, the filter would guess (with
    zeros) at both edges and stamp a click into the audio every 11ms. Keeping
    the tail of the previous block and prepending it gives the filter real
    history, and the corresponding output samples are then dropped because the
    previous block already produced them.
    """

    # The history must cover the resampling filter's half-length. resample_poly
    # builds a filter of 20*max(up, down)+1 taps, and for the awkward 48k<->44.1k
    # ratio that is around 3200, so half of it is roughly 1600 samples.
    MIN_HISTORY_FRAMES = 2048

    def __init__(self, source_rate: int, target_rate: int, channels: int):
        self.source_rate = int(source_rate)
        self.target_rate = int(target_rate)
        self.channels = channels

        # Express the conversion as the smallest whole-number ratio. 48000 to
        # 44100 reduces to 147/160, so the polyphase filter only needs 160
        # phases rather than tens of thousands.
        divisor = gcd(self.source_rate, self.target_rate)
        self.up = self.target_rate // divisor
        self.down = self.source_rate // divisor

        # Everything here works in whole ratio-units: exactly `down` input
        # samples always become exactly `up` output samples. That is what keeps
        # the conversion phase-continuous. Converting an arbitrary block length
        # instead means the true output length is fractional (512 input frames
        # at 147/160 is 470.4 output frames), and rounding that off every block
        # bleeds a fraction of a sample each time. The error accumulates into a
        # growing phase slip and audibly clicks at every block seam.
        self._history_frames = -(-self.MIN_HISTORY_FRAMES // self.down) * self.down
        self._history = np.zeros((self._history_frames, channels), dtype=np.float32)

        # Input that arrived but did not fill a whole ratio-unit; it waits here
        # for the next block rather than being converted with a guessed edge.
        self._pending = np.zeros((0, channels), dtype=np.float32)

    @property
    def is_identity(self) -> bool:
        return self.up == self.down

    def process(self, block: np.ndarray) -> np.ndarray:
        """Convert one block. The returned length varies slightly between calls
        because the ratio is not a whole number; the ring buffer absorbs that."""
        if self.is_identity or block.size == 0:
            return block

        self._pending = np.concatenate([self._pending, block], axis=0)

        # Take only as much as divides evenly into ratio-units. The remainder
        # stays pending, so no sample is ever dropped or invented.
        usable = (len(self._pending) // self.down) * self.down
        if usable == 0:
            return np.zeros((0, self.channels), dtype=np.float32)

        consume = self._pending[:usable]
        self._pending = self._pending[usable:]

        # Prepend real history so the filter has genuine context at the leading
        # edge instead of zeros, then drop the output that history produced --
        # the previous call already emitted it.
        padded = np.concatenate([self._history, consume], axis=0)

        # Kaiser beta 8 rather than resample_poly's default of 5. It uses the
        # same number of filter taps, so it costs nothing extra, but pushes the
        # conversion artefacts from about 74dB down to about 85dB below the
        # signal -- comfortably beneath anything audible.
        converted = signal.resample_poly(
            padded, self.up, self.down, axis=0, window=("kaiser", 8.0))

        # Both lengths are exact multiples of `down`, so this skip is an exact
        # integer with no rounding error to accumulate.
        skip = (self._history_frames // self.down) * self.up
        produced = (usable // self.down) * self.up

        self._history = padded[-self._history_frames:].copy()
        return converted[skip:skip + produced].astype(np.float32)


# ---------------------------------------------------------------------------
# The buffer that sits between the two sound cards
# ---------------------------------------------------------------------------

class RingBuffer:
    """A fixed-size circular store of audio frames.

    Capture and playback run on two separate hardware clocks that are never
    exactly in step -- a card nominally at 48000Hz might really run at 48000.5Hz.
    Over an hour that is tens of thousands of samples of drift. This buffer
    absorbs the difference: the writer fills it at one rate, the reader empties
    it at another, and the engine nudges the level back to target when the gap
    grows."""

    def __init__(self, capacity_frames: int, channels: int):
        self._buffer = np.zeros((capacity_frames, channels), dtype=np.float32)
        self._capacity = capacity_frames
        self._channels = channels
        self._write_at = 0
        self._read_at = 0
        self._filled = 0
        self._lock = threading.Lock()

        # Counters the GUI shows so a user chasing a dropout can see whether the
        # buffer is starving (raise the buffer size) or overflowing.
        self.underruns = 0
        self.overruns = 0

    @property
    def filled(self) -> int:
        with self._lock:
            return self._filled

    @property
    def capacity(self) -> int:
        return self._capacity

    def reset(self) -> None:
        with self._lock:
            self._buffer.fill(0.0)
            self._write_at = self._read_at = self._filled = 0
            self.underruns = self.overruns = 0

    def write(self, block: np.ndarray) -> None:
        """Add captured frames. If the buffer is full the oldest audio is
        discarded -- better to lose a few old milliseconds than to block the
        capture callback, which would stall the whole sound card."""
        frames = len(block)
        if frames == 0:
            return

        with self._lock:
            if frames > self._capacity - self._filled:
                overflow = frames - (self._capacity - self._filled)
                self._read_at = (self._read_at + overflow) % self._capacity
                self._filled -= overflow
                self.overruns += 1

            # The write may straddle the end of the array, so it can need two
            # copies: one to the tail, one wrapping round to the head.
            first = min(frames, self._capacity - self._write_at)
            self._buffer[self._write_at:self._write_at + first] = block[:first]
            if first < frames:
                self._buffer[:frames - first] = block[first:]

            self._write_at = (self._write_at + frames) % self._capacity
            self._filled += frames

    def read(self, frames: int) -> np.ndarray:
        """Take frames for playback. If capture has not kept up, the shortfall
        comes back as silence rather than stale audio, because repeating the
        last block is far more audible than a brief gap."""
        out = np.zeros((frames, self._channels), dtype=np.float32)

        with self._lock:
            available = min(frames, self._filled)
            if available < frames:
                self.underruns += 1
            if available == 0:
                return out

            first = min(available, self._capacity - self._read_at)
            out[:first] = self._buffer[self._read_at:self._read_at + first]
            if first < available:
                out[first:available] = self._buffer[:available - first]

            self._read_at = (self._read_at + available) % self._capacity
            self._filled -= available

        return out

    def discard(self, frames: int) -> None:
        """Throw away the oldest frames. Used by drift correction to bring an
        over-full buffer back to target one sample at a time."""
        with self._lock:
            frames = min(frames, self._filled)
            self._read_at = (self._read_at + frames) % self._capacity
            self._filled -= frames


# ---------------------------------------------------------------------------
# The engine itself
# ---------------------------------------------------------------------------

class AudioEngine:
    """Owns the two audio streams, the buffer between them, and the EQ.

    Nothing here touches the GUI directly. The window polls `spectrum_frame`
    and the level properties on a timer instead, which keeps FFTs and widget
    repaints off the audio thread where they would cause dropouts."""

    def __init__(self):
        self.processor = EqualizerProcessor(48000, CHANNELS)

        self._audio: pyaudio.PyAudio | None = None
        self._capture_stream = None
        self._playback_stream = None
        self._ring: RingBuffer | None = None

        # Only set when the speaker refuses the capture rate. None means the two
        # devices agree and audio passes straight through.
        self._resampler: Resampler | None = None

        self.running = False
        self.sample_rate = 48000     # rate audio is captured and EQ'd at
        self.output_rate = 48000     # rate the speaker is actually fed at
        self.block_frames = DEFAULT_BLOCK_FRAMES
        self.last_error: str | None = None
        # Capture/playback callbacks used to swallow every exception. That made
        # a reshape or filter failure look like "EQ does nothing" because the
        # stream kept running and played silence.
        self.last_callback_error: str | None = None

        # Most recent processed block, for the GUI's spectrum display. Written
        # by the audio thread, read by the GUI -- a plain attribute swap is
        # atomic enough for a display that tolerates the occasional stale frame.
        self.spectrum_frame: np.ndarray | None = None
        # Pre-EQ copy so content-follow classifies the mix, not its own curve.
        self.capture_frame: np.ndarray | None = None

        self._input_peak = 0.0
        self._output_peak = 0.0

        # How full we try to keep the ring. Two blocks gives the playback side a
        # cushion to survive a late capture callback without going silent.
        self._target_fill = DEFAULT_BLOCK_FRAMES * 2

        # Both streams go live at the same moment, but the speaker asks for audio
        # before the capture side has delivered any, so the first few playback
        # callbacks find an empty buffer. Emitting the partial reads that result
        # produces a burst of clicks every time the user hits Start. Instead the
        # playback side stays silent until the buffer has filled to target.
        self._primed = False

    # -- level meters -------------------------------------------------------

    @property
    def input_peak(self) -> float:
        return self._input_peak

    @property
    def output_peak(self) -> float:
        return self._output_peak

    @property
    def buffer_health(self) -> float:
        """0.0 to 1.0, how full the ring is. Around 0.5 is healthy."""
        if not self._ring or self._ring.capacity == 0:
            return 0.0
        return self._ring.filled / self._ring.capacity

    # -- starting and stopping ---------------------------------------------

    def start(self, source: AudioDevice, target: AudioDevice,
              block_frames: int = DEFAULT_BLOCK_FRAMES) -> bool:
        """Open both streams and begin routing. Returns False and sets
        `last_error` if the devices cannot be opened."""
        self.stop()
        self.last_error = None
        self.last_callback_error = None

        # Feedback guard. Capturing a device's loopback while also playing to
        # that same device sends our output straight back into our input, which
        # builds into a howl within a second or two.
        if source.is_loopback and source.name.strip() == target.name.strip():
            self.last_error = (
                f"'{target.name}' cannot be both the source and the destination "
                "-- the output would feed straight back into the input. Point "
                "Windows at a device you do not listen to and capture that one."
            )
            return False

        self.block_frames = int(block_frames)
        self._target_fill = self.block_frames * 2

        # The capture device dictates the rate: it is producing the audio and we
        # cannot ask it to run at a different speed than the app feeding it.
        self.sample_rate = source.sample_rate
        self.processor.set_format(self.sample_rate, CHANNELS)

        # Room for roughly eight blocks. Large enough to ride out a scheduling
        # hiccup, small enough that the added delay stays under ~90ms.
        self._ring = RingBuffer(self.block_frames * 8, CHANNELS)
        self._primed = False

        try:
            self._audio = pyaudio.PyAudio()

            # start=False: PortAudio otherwise begins callbacks before playback
            # is open, and the first blocks land in a ring we then replace when
            # the speaker needs a different rate.
            self._capture_stream = self._audio.open(
                format=pyaudio.paFloat32,
                channels=CHANNELS,
                rate=self.sample_rate,
                input=True,
                input_device_index=source.index,
                frames_per_buffer=self.block_frames,
                stream_callback=self._on_capture,
                start=False,
            )

            self._playback_stream = self._open_playback(target)

            self._capture_stream.start_stream()
            self._playback_stream.start_stream()
            self.running = True
            return True

        except Exception as exc:  # noqa: BLE001 - surfaced to the user verbatim
            self.last_error = self._explain_open_failure(exc, target)
            self.stop()
            return False

    def _open_playback(self, target: AudioDevice):
        """Open the speaker, converting the rate if it insists on its own.

        The fast path is opening the speaker at the same rate the capture side
        produces, which costs nothing. Only when the device refuses that rate do
        we fall back to its native rate and put a resampler in the chain."""
        def open_at(rate: int):
            return self._audio.open(
                format=pyaudio.paFloat32,
                channels=CHANNELS,
                rate=int(rate),
                output=True,
                output_device_index=target.index,
                frames_per_buffer=self.block_frames,
                stream_callback=self._on_playback,
                start=False,
            )

        try:
            stream = open_at(self.sample_rate)
            self._resampler = None
            self.output_rate = self.sample_rate
            return stream
        except Exception:  # noqa: BLE001 - fall through to the conversion path
            pass

        stream = open_at(target.sample_rate)
        self.output_rate = int(target.sample_rate)
        self._resampler = Resampler(self.sample_rate, self.output_rate, CHANNELS)

        # The ring now holds audio at the output rate, so its capacity and the
        # drift target have to be re-expressed in output frames or the buffer
        # sits at the wrong depth and the drift correction fights itself.
        scale = self.output_rate / self.sample_rate
        output_block = max(1, int(round(self.block_frames * scale)))

        # A deeper cushion than the same-rate path. The resampler only converts
        # whole ratio-units, so it holds back up to `down - 1` input samples and
        # then emits a burst: its output arrives unevenly even though the average
        # rate is exact. Two blocks of cushion is marginal against that jitter
        # and the buffer runs dry every few seconds. Three costs about 11ms more
        # delay and removes the dropouts.
        self._target_fill = output_block * 3
        self._ring = RingBuffer(output_block * 10, CHANNELS)
        return stream

    def _explain_open_failure(self, exc: Exception, target: AudioDevice) -> str:
        """Turn PortAudio's terse errors into something actionable."""
        text = str(exc)
        if "Device unavailable" in text or "-9985" in text:
            return (f"'{target.name}' is unavailable -- another app may hold it in "
                    "exclusive mode, or the device was unplugged.")
        if "Invalid sample rate" in text or "-9997" in text:
            return (f"'{target.name}' refused both {self.sample_rate}Hz and its own "
                    f"reported rate of {target.sample_rate}Hz. Check the device's "
                    "Default Format under Windows Sound Settings -> Advanced.")
        return f"Could not start audio: {text}"

    def stop(self) -> None:
        """Close both streams. Safe to call when nothing is running."""
        self.running = False

        for stream in (self._capture_stream, self._playback_stream):
            if stream is None:
                continue
            try:
                if stream.is_active():
                    stream.stop_stream()
                stream.close()
            except Exception:  # noqa: BLE001 - a closing stream may already be gone
                pass

        self._capture_stream = None
        self._playback_stream = None
        self._resampler = None

        if self._audio is not None:
            try:
                self._audio.terminate()
            except Exception:  # noqa: BLE001
                pass
            self._audio = None

        self._input_peak = 0.0
        self._output_peak = 0.0
        self.spectrum_frame = None
        self.capture_frame = None

    # -- the two audio callbacks -------------------------------------------

    def _on_capture(self, in_data, frame_count, time_info, status):
        """Runs on the capture card's thread every time a block arrives.

        Everything in here is on a hard deadline. Overrunning it means a gap in
        the audio, so there is no locking beyond the ring's short critical
        section, no allocation of anything large, and no exceptions escaping."""
        try:
            block = np.frombuffer(in_data, dtype=np.float32).reshape(-1, CHANNELS)
            self._input_peak = float(np.max(np.abs(block))) if block.size else 0.0

            self.capture_frame = block.copy()
            processed = self.processor.process(block)

            # Hand the GUI a copy for the spectrum display. The buffer behind
            # `in_data` is reused by PortAudio, so this must be a copy.
            self.spectrum_frame = processed.copy()
            self._output_peak = self.processor.last_peak

            # Convert to the speaker's rate if it disagreed with the source. The
            # EQ deliberately runs before this, at the original rate, so band
            # centres stay where the sliders say they are.
            if self._resampler is not None:
                processed = self._resampler.process(processed)

            if self._ring is not None:
                self._ring.write(processed)
        except Exception as exc:  # noqa: BLE001 - never let an exception kill the stream
            self.last_callback_error = f"capture: {exc}"

        return (None, pyaudio.paContinue)

    def _on_playback(self, in_data, frame_count, time_info, status):
        """Runs on the playback card's thread whenever it needs more audio.

        This is also where clock drift is corrected. If the buffer has crept
        above target, one extra frame is dropped; that is a single sample of
        discontinuity roughly once every few seconds, which is inaudible, and it
        stops the delay growing without bound over a long listening session."""
        silence = b"\x00" * (frame_count * CHANNELS * 4)
        if self._ring is None:
            return (silence, pyaudio.paContinue)

        try:
            # Stay quiet until the buffer has built its cushion, otherwise the
            # first moments of every session are a burst of underrun clicks.
            if not self._primed:
                if self._ring.filled < self._target_fill:
                    return (silence, pyaudio.paContinue)
                self._primed = True
                # Underruns counted while filling are expected, not a fault. Zero
                # them so the GUI's dropout count means "something is wrong".
                self._ring.underruns = 0
                self._ring.overruns = 0

            # Keep the buffer near target, because every frame sitting in it is
            # a frame of delay between the app making a sound and the speaker
            # producing it. Correction is graduated:
            #
            #   a little over  -> drop a single sample. Inaudible, and enough to
            #                     absorb the slow drift between two sound cards
            #                     whose clocks differ by a few parts per million.
            #   a lot over     -> drop straight back to target in one go. This
            #                     happens after a stall, where trickling out one
            #                     sample per callback would take minutes to
            #                     recover and leave the delay audible meanwhile.
            filled = self._ring.filled
            excess = filled - self._target_fill
            slack = self.block_frames // 2

            if excess > frame_count * 2:
                self._ring.discard(excess)
            elif excess > slack:
                self._ring.discard(1)
            elif excess < -slack and filled > frame_count:
                # Running dry. The mirror of dropping a sample: take one fewer
                # frame from the buffer and repeat the last one to fill the gap,
                # which hands the writer one extra sample-time to catch up.
                #
                # This side matters more than it looks. The resampler converts
                # at the nominal ratio (48000/44100), but neither card runs at
                # exactly its nominal rate, so the conversion can under-produce
                # by a few samples a second. Without this the buffer drains
                # steadily until it underruns, which is an audible gap -- far
                # worse than one repeated sample nobody can hear.
                block = self._ring.read(frame_count - 1)
                block = np.concatenate([block, block[-1:]], axis=0)
                return (block.tobytes(), pyaudio.paContinue)

            block = self._ring.read(frame_count)
            return (block.tobytes(), pyaudio.paContinue)
        except Exception as exc:  # noqa: BLE001
            self.last_callback_error = f"playback: {exc}"
            return (silence, pyaudio.paContinue)
