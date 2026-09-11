"""
The main display: a live spectrum with the EQ curve drawn over it, and the ten
band handles dragged directly on that curve.

Why a curve instead of ten sliders: neighbouring bands overlap, so two adjacent
sliders at +6dB do not produce +6dB between them, they produce more. A row of
sliders hides that; drawing the combined response makes it the thing you are
looking at while you edit it.
"""

from __future__ import annotations

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (QBrush, QColor, QFont, QLinearGradient, QPainter,
                           QPainterPath, QPen)
from PySide6.QtWidgets import QWidget

from .. import dsp
from . import theme


# ---------------------------------------------------------------------------
# Turning audio blocks into something drawable
# ---------------------------------------------------------------------------

class SpectrumAnalyzer:
    """Keeps a rolling window of recent audio and reduces it to display bars.

    The FFT runs here, on the GUI's timer, rather than in the audio callback.
    An FFT that overruns its deadline in the audio thread is a dropout; one that
    overruns here is a dropped frame nobody notices.
    """

    # 4096 samples at 48kHz is about 85ms of audio and gives 11.7Hz resolution.
    # Shorter windows cannot separate bass notes -- at 1024 the bins are 47Hz
    # apart, which smears everything below about 200Hz into one blur.
    FFT_SIZE = 4096

    def __init__(self, bars: int = 104):
        self.bars = bars
        self._buffer = np.zeros(self.FFT_SIZE, dtype=np.float32)
        self._window = np.hanning(self.FFT_SIZE).astype(np.float32)

        self._levels = np.full(bars, -120.0)
        self._peaks = np.full(bars, -120.0)

        # Bin ranges per bar, rebuilt whenever the sample rate changes.
        self._cached_rate = 0
        self._bin_lo = np.zeros(bars, dtype=int)
        self._bin_hi = np.zeros(bars, dtype=int)
        self._centres = np.logspace(np.log10(20.0), np.log10(20000.0), bars)

    def push(self, block: np.ndarray) -> None:
        """Add a freshly processed audio block to the rolling window."""
        if block is None or block.size == 0:
            return
        mono = block.mean(axis=1) if block.ndim > 1 else block
        count = len(mono)
        if count >= self.FFT_SIZE:
            self._buffer[:] = mono[-self.FFT_SIZE:]
        else:
            self._buffer[:-count] = self._buffer[count:]
            self._buffer[-count:] = mono

    def _rebuild_bins(self, sample_rate: int) -> None:
        """Work out which FFT bins belong to each display bar.

        Bars are spaced logarithmically but FFT bins are spaced linearly, so the
        top bar covers hundreds of bins while the bottom bars cover less than
        one. Both cases are handled at draw time; this just records the ranges."""
        freqs = np.fft.rfftfreq(self.FFT_SIZE, 1.0 / sample_rate)
        edges = np.logspace(np.log10(20.0), np.log10(min(20000.0, sample_rate * 0.5)),
                            self.bars + 1)
        self._bin_lo = np.searchsorted(freqs, edges[:-1], side="left")
        self._bin_hi = np.searchsorted(freqs, edges[1:], side="right")
        self._centres = np.sqrt(edges[:-1] * edges[1:])
        self._cached_rate = sample_rate

    def compute(self, sample_rate: int, active: bool):
        """Return (levels_db, peaks_db) ready to draw."""
        if sample_rate != self._cached_rate:
            self._rebuild_bins(sample_rate)

        if not active:
            # Sink towards silence when the engine stops rather than freezing the
            # last frame on screen, which looks like the app has hung.
            self._levels += (-120.0 - self._levels) * 0.15
            self._peaks += (-120.0 - self._peaks) * 0.08
            return self._levels, self._peaks

        spectrum = np.abs(np.fft.rfft(self._buffer * self._window))
        # Scale so a full-scale sine reads 0dB: the window halves the amplitude
        # on average, and rfft folds the negative frequencies onto the positive.
        spectrum *= 4.0 / self.FFT_SIZE
        magnitudes = 20.0 * np.log10(np.maximum(spectrum, 1e-7))

        raw = np.empty(self.bars)
        for i in range(self.bars):
            lo, hi = self._bin_lo[i], self._bin_hi[i]
            if hi > lo:
                # Several bins in this bar: show the loudest, so a narrow peak
                # is not averaged away into the noise around it.
                raw[i] = magnitudes[lo:hi].max()
            else:
                # Fewer than one bin per bar, which happens in the bass. Read
                # between the neighbouring bins instead of leaving a gap.
                raw[i] = magnitudes[min(lo, len(magnitudes) - 1)]

        # Rise quickly so transients are visible, fall slowly so the display is
        # readable instead of flickering. This asymmetry is what makes a meter
        # feel responsive rather than twitchy.
        rising = raw > self._levels
        self._levels += (raw - self._levels) * np.where(rising, 0.55, 0.16)

        # Peak markers hang at the highest recent value and sink gently.
        self._peaks = np.maximum(self._peaks - 0.45, self._levels)
        return self._levels, self._peaks


# ---------------------------------------------------------------------------
# The interactive graph
# ---------------------------------------------------------------------------

class EqualizerView(QWidget):
    """Draws the spectrum and EQ curve, and lets the user drag the bands."""

    gainsChanged = Signal(object)      # emitted continuously while dragging

    # Vertical range of the curve area. Slightly wider than the +/-12dB the
    # bands allow, so a handle at full travel is not jammed against the edge.
    MIN_DB, MAX_DB = -15.0, 15.0

    # Where the spectrum's silence and full-scale sit on the same vertical axis.
    SPECTRUM_FLOOR, SPECTRUM_CEIL = -78.0, 6.0

    MARGIN_LEFT, MARGIN_RIGHT = 46, 14
    MARGIN_TOP, MARGIN_BOTTOM = 14, 28

    HANDLE_RADIUS = 7
    GRAB_RADIUS = 22                   # generous, because handles are small

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(300)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)

        self._gains = np.zeros(dsp.NUM_BANDS)
        self._q = dsp.DEFAULT_Q
        self._sample_rate = 48000
        self._enabled = True
        self._active = False

        self.analyzer = SpectrumAnalyzer()
        self._show_spectrum = True

        self._dragging = -1
        self._hovered = -1
        self._ui_scale = 1.0
        self._font_pt = 8

        self._curve_freqs = np.array([])
        self._curve_db = np.array([])
        self._rebuild_curve()

    def set_ui_scale(self, scale: float) -> None:
        """Grow axis labels, plot margins and handles with the window."""
        self._ui_scale = float(scale)
        s = self._ui_scale
        type(self).MARGIN_LEFT = max(36, int(round(46 * s)))
        type(self).MARGIN_RIGHT = max(10, int(round(14 * s)))
        type(self).MARGIN_TOP = max(10, int(round(14 * s)))
        type(self).MARGIN_BOTTOM = max(22, int(round(28 * s)))
        type(self).HANDLE_RADIUS = max(5, int(round(7 * s)))
        type(self).GRAB_RADIUS = max(16, int(round(22 * s)))
        self._font_pt = max(7, int(round(8 * s)))
        self.update()

    # -- state fed in from the main window ---------------------------------

    def set_gains(self, gains) -> None:
        self._gains = np.asarray(gains, dtype=float).copy()
        self._rebuild_curve()
        self.update()

    def gains(self) -> np.ndarray:
        return self._gains.copy()

    def set_q(self, q: float) -> None:
        self._q = float(q)
        self._rebuild_curve()
        self.update()

    def set_sample_rate(self, rate: int) -> None:
        self._sample_rate = int(rate)
        self._rebuild_curve()

    def set_eq_enabled(self, enabled: bool) -> None:
        self._enabled = bool(enabled)
        self.update()

    def set_active(self, active: bool) -> None:
        self._active = bool(active)

    def set_show_spectrum(self, show: bool) -> None:
        self._show_spectrum = bool(show)
        self.update()

    def _rebuild_curve(self) -> None:
        """Recalculate the response. Cached because it is far too expensive to
        redo on every repaint at 30 frames a second."""
        sos = dsp.design_filter_chain(self._gains, self._sample_rate, self._q)
        self._curve_freqs, self._curve_db = dsp.frequency_response(
            sos, self._sample_rate, points=400)

    # -- mapping between audio units and pixels ----------------------------

    def _plot_rect(self) -> QRectF:
        return QRectF(self.MARGIN_LEFT, self.MARGIN_TOP,
                      max(1, self.width() - self.MARGIN_LEFT - self.MARGIN_RIGHT),
                      max(1, self.height() - self.MARGIN_TOP - self.MARGIN_BOTTOM))

    def _x_for_freq(self, freq) -> float:
        rect = self._plot_rect()
        span = np.log10(20000.0) - np.log10(20.0)
        return rect.left() + (np.log10(np.clip(freq, 20.0, 20000.0))
                              - np.log10(20.0)) / span * rect.width()

    def _y_for_db(self, db) -> float:
        rect = self._plot_rect()
        frac = (self.MAX_DB - db) / (self.MAX_DB - self.MIN_DB)
        return rect.top() + frac * rect.height()

    def _db_for_y(self, y: float) -> float:
        rect = self._plot_rect()
        frac = (y - rect.top()) / rect.height()
        return self.MAX_DB - frac * (self.MAX_DB - self.MIN_DB)

    def _y_for_spectrum(self, db) -> float:
        rect = self._plot_rect()
        frac = (self.SPECTRUM_CEIL - db) / (self.SPECTRUM_CEIL - self.SPECTRUM_FLOOR)
        return rect.top() + np.clip(frac, 0.0, 1.0) * rect.height()

    def _band_at(self, pos) -> int:
        """Which handle, if any, is under the cursor."""
        best, best_distance = -1, self.GRAB_RADIUS
        for i, freq in enumerate(dsp.BAND_FREQUENCIES):
            dx = pos.x() - self._x_for_freq(freq)
            dy = pos.y() - self._y_for_db(self._gains[i])
            distance = float(np.hypot(dx, dy))
            if distance < best_distance:
                best, best_distance = i, distance
        return best

    # -- interaction --------------------------------------------------------

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            band = self._band_at(event.position())
            if band >= 0:
                self._dragging = band
                self.setCursor(Qt.ClosedHandCursor)

    def mouseMoveEvent(self, event):
        if self._dragging >= 0:
            gain = np.clip(self._db_for_y(event.position().y()),
                           -dsp.MAX_GAIN_DB, dsp.MAX_GAIN_DB)
            # Holding Shift slows the drag for fine adjustment; without it, a
            # 300px tall graph makes every pixel a third of a decibel.
            if event.modifiers() & Qt.ShiftModifier:
                gain = self._gains[self._dragging] + (gain - self._gains[self._dragging]) * 0.25
            # Snap to exactly flat near zero, which is otherwise almost
            # impossible to hit by hand and is the value people want most.
            if abs(gain) < 0.4:
                gain = 0.0
            self._gains[self._dragging] = gain
            self._rebuild_curve()
            self.gainsChanged.emit(self.gains())
            self.update()
            return

        hovered = self._band_at(event.position())
        if hovered != self._hovered:
            self._hovered = hovered
            self.setCursor(Qt.OpenHandCursor if hovered >= 0 else Qt.ArrowCursor)
            self.update()

    def mouseReleaseEvent(self, event):
        if self._dragging >= 0:
            self._dragging = -1
            self.setCursor(Qt.OpenHandCursor if self._hovered >= 0 else Qt.ArrowCursor)
            self.update()

    def mouseDoubleClickEvent(self, event):
        """Double-click a handle to return that band to flat."""
        band = self._band_at(event.position())
        if band >= 0:
            self._gains[band] = 0.0
            self._rebuild_curve()
            self.gainsChanged.emit(self.gains())
            self.update()

    def wheelEvent(self, event):
        """Scroll over a handle to nudge it in half-decibel steps."""
        band = self._band_at(event.position())
        if band < 0:
            event.ignore()
            return
        step = 0.5 if event.angleDelta().y() > 0 else -0.5
        self._gains[band] = float(np.clip(self._gains[band] + step,
                                          -dsp.MAX_GAIN_DB, dsp.MAX_GAIN_DB))
        self._rebuild_curve()
        self.gainsChanged.emit(self.gains())
        self.update()
        event.accept()

    def leaveEvent(self, event):
        self._hovered = -1
        self.update()

    # -- drawing ------------------------------------------------------------

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = self._plot_rect()

        painter.fillRect(self.rect(), theme.BACKGROUND)
        painter.fillRect(rect, theme.PANEL)

        self._draw_grid(painter, rect)
        if self._show_spectrum:
            self._draw_spectrum(painter, rect)
        self._draw_curve(painter, rect)
        self._draw_handles(painter)

        # Outline the plot area. The brush must be cleared first: QPainter keeps
        # whatever brush was last set, and the handles leave theirs behind, so a
        # bare drawRect here would flood the whole graph with handle colour.
        painter.setPen(QPen(theme.BORDER, 1))
        painter.setBrush(Qt.NoBrush)
        painter.drawRect(rect)

    def _draw_grid(self, painter: QPainter, rect: QRectF) -> None:
        font = QFont("Arial", self._font_pt)
        painter.setFont(font)

        # Horizontal decibel lines. 0dB is emphasised because it is the
        # reference the whole curve is judged against.
        for db in (-12, -6, 0, 6, 12):
            y = self._y_for_db(db)
            strong = db == 0
            painter.setPen(QPen(theme.GRID_STRONG if strong else theme.GRID, 1))
            painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
            painter.setPen(QPen(theme.TEXT_DIM if not strong else theme.TEXT, 1))
            painter.drawText(QRectF(0, y - 8, self.MARGIN_LEFT - 8, 16),
                             Qt.AlignRight | Qt.AlignVCenter, f"{db:+d}")

        # Vertical frequency lines, labelled only at the round numbers so the
        # axis stays readable.
        labelled = {20: "20", 50: "50", 100: "100", 200: "200", 500: "500",
                    1000: "1k", 2000: "2k", 5000: "5k", 10000: "10k", 20000: "20k"}
        for freq in (20, 30, 50, 70, 100, 200, 300, 500, 700,
                     1000, 2000, 3000, 5000, 7000, 10000, 20000):
            x = self._x_for_freq(freq)
            painter.setPen(QPen(theme.GRID, 1))
            painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
            if freq in labelled:
                painter.setPen(QPen(theme.TEXT_DIM, 1))
                # The last label sits hard against the right edge, so pull it
                # inwards rather than letting it run off the widget.
                left = x - 22 if freq < 20000 else x - 40
                align = Qt.AlignHCenter if freq < 20000 else Qt.AlignRight
                painter.drawText(QRectF(left, rect.bottom() + 5, 44, 16),
                                 align | Qt.AlignTop, labelled[freq])

        # Unit marker, placed under the decibel column where nothing competes
        # with it. Putting it at the right-hand end collided with the 20k label.
        painter.setPen(QPen(theme.TEXT_DIM, 1))
        painter.drawText(QRectF(0, rect.bottom() + 5, self.MARGIN_LEFT - 8, 16),
                         Qt.AlignRight | Qt.AlignTop, "Hz")

    def _draw_spectrum(self, painter: QPainter, rect: QRectF) -> None:
        levels, peaks = self.analyzer.compute(self._sample_rate, self._active)
        if levels.max() < -110:
            return

        bar_count = len(levels)
        width = rect.width() / bar_count
        gradient = QLinearGradient(0, rect.bottom(), 0, rect.top())
        gradient.setColorAt(0.0, theme.SPECTRUM_LOW)
        gradient.setColorAt(1.0, theme.SPECTRUM_HIGH)
        brush = QBrush(gradient)

        painter.setPen(Qt.NoPen)
        painter.setBrush(brush)
        for i, level in enumerate(levels):
            if level <= self.SPECTRUM_FLOOR:
                continue
            x = rect.left() + i * width
            y = self._y_for_spectrum(level)
            painter.drawRect(QRectF(x, y, max(1.0, width - 1.0), rect.bottom() - y))

        # Peak markers: thin caps that hang above the bars.
        painter.setPen(QPen(theme.SPECTRUM_PEAK, 1))
        for i, peak in enumerate(peaks):
            if peak <= self.SPECTRUM_FLOOR:
                continue
            x = rect.left() + i * width
            y = self._y_for_spectrum(peak)
            painter.drawLine(QPointF(x, y), QPointF(x + max(1.0, width - 1.0), y))

    def _draw_curve(self, painter: QPainter, rect: QRectF) -> None:
        if len(self._curve_freqs) == 0:
            return

        points = [QPointF(self._x_for_freq(f), self._y_for_db(np.clip(d, self.MIN_DB, self.MAX_DB)))
                  for f, d in zip(self._curve_freqs, self._curve_db)]

        # Shade between the curve and 0dB so boost and cut read at a glance.
        zero_y = self._y_for_db(0.0)
        fill = QPainterPath()
        fill.moveTo(points[0].x(), zero_y)
        for point in points:
            fill.lineTo(point)
        fill.lineTo(points[-1].x(), zero_y)
        fill.closeSubpath()
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(theme.CURVE_FILL if self._enabled
                                else QColor(120, 128, 140, 26)))
        painter.drawPath(fill)

        line = QPainterPath()
        line.moveTo(points[0])
        for point in points[1:]:
            line.lineTo(point)

        # When the EQ is bypassed the curve stays visible but greys out and goes
        # dashed, so the settings are still readable while clearly not applied.
        if self._enabled:
            pen = QPen(theme.CURVE, 2.4)
        else:
            pen = QPen(theme.INACTIVE, 1.8, Qt.DashLine)
        pen.setJoinStyle(Qt.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(line)

    def _draw_handles(self, painter: QPainter) -> None:
        painter.setFont(QFont("Consolas", 8, QFont.Bold))
        for i, freq in enumerate(dsp.BAND_FREQUENCIES):
            x = self._x_for_freq(freq)
            y = self._y_for_db(np.clip(self._gains[i], self.MIN_DB, self.MAX_DB))
            engaged = i in (self._dragging, self._hovered)
            radius = self.HANDLE_RADIUS + (2 if engaged else 0)

            colour = theme.HANDLE_ACTIVE if engaged else theme.HANDLE
            if not self._enabled:
                colour = theme.INACTIVE

            painter.setPen(QPen(theme.BACKGROUND, 2))
            painter.setBrush(QBrush(colour))
            painter.drawEllipse(QPointF(x, y), radius, radius)

            # Show the exact value while the band is being touched, so fine
            # adjustments do not need a separate numeric field.
            if engaged:
                painter.setPen(QPen(theme.TEXT, 1))
                painter.drawText(QRectF(x - 30, y - 30, 60, 16),
                                 Qt.AlignHCenter | Qt.AlignVCenter,
                                 f"{self._gains[i]:+.1f} dB")
