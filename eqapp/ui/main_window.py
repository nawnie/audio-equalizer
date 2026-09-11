"""
The application window: device routing, presets, and the controls around the
curve display.

The window owns the AudioEngine but never touches audio data on this thread. It
polls the engine on a timer for meter and spectrum values instead, so a slow
repaint can never stall the audio callbacks.
"""

from __future__ import annotations

import atexit

import numpy as np
from PySide6.QtCore import QEvent, Qt, QTimer, QRectF
from PySide6.QtGui import QAction, QBrush, QColor, QPainter, QPen
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QGroupBox,
                               QHBoxLayout, QInputDialog, QLabel, QMenu,
                               QMessageBox, QPushButton, QSlider,
                               QSystemTrayIcon, QVBoxLayout, QWidget)

from .. import dsp, presets
from ..content_auto import ContentAuto
from ..engine import AudioEngine, list_devices
from ..routing import plan_route, prefer_virtual_capture
from ..windows_output import DefaultSwitcher, recover_stale_takeover
from . import theme
from .curve_view import EqualizerView
from .icon import app_icon


class LevelMeter(QWidget):
    """A small horizontal bar showing output level, with a clip warning.

    Level is drawn on a decibel scale, not a linear one. On a linear scale
    everything below half volume is crammed into the left half of the bar and
    normal listening levels barely move it."""

    FLOOR_DB = -54.0

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(132, 12)
        self._level = 0.0
        self._clip_hold = 0

    def set_level(self, peak: float) -> None:
        self._level = float(peak)
        # Latch the clip warning for a moment. A single clipped block lasts
        # 11ms, far too brief to see, but it is exactly what needs noticing.
        if peak >= 0.999:
            self._clip_hold = 45
        elif self._clip_hold > 0:
            self._clip_hold -= 1
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(0, 0, self.width(), self.height())

        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(theme.PANEL_RAISED))
        painter.drawRoundedRect(rect, 3, 3)

        if self._level > 1e-5:
            db = 20.0 * np.log10(max(self._level, 1e-6))
            fraction = float(np.clip((db - self.FLOOR_DB) / (0.0 - self.FLOOR_DB), 0.0, 1.0))
            if fraction > 0.005:
                colour = theme.CLIP if self._clip_hold > 0 else (
                    theme.WARN if db > -6.0 else theme.GOOD)
                painter.setBrush(QBrush(colour))
                painter.drawRoundedRect(
                    QRectF(1, 1, (self.width() - 2) * fraction, self.height() - 2), 2, 2)

        # A tick where clipping begins, so "hot but safe" is distinguishable
        # from "about to distort".
        painter.setPen(QPen(QColor(255, 255, 255, 55), 1))
        mark = (self.width() - 2) * ((-6.0 - self.FLOOR_DB) / (0.0 - self.FLOOR_DB)) + 1
        painter.drawLine(int(mark), 1, int(mark), self.height() - 1)


class MainWindow(QWidget):
    """Everything the user sees."""

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Audio Equalizer")
        self.setWindowIcon(app_icon())
        # The previous 940px floor was larger than a 1366px laptop at 125% or
        # 150% Windows scaling. Let Qt scale fonts and controls while keeping a
        # compact minimum that still leaves the curve legible.
        self.setMinimumSize(760, 540)
        screen = self.screen().availableGeometry() if self.screen() else None
        if screen:
            self.resize(min(1180, int(screen.width() * 0.82)),
                        min(820, int(screen.height() * 0.82)))
        self.setStyleSheet(theme.stylesheet(1.0))

        self.engine = AudioEngine()
        self._content_auto = ContentAuto()
        self._follow_last_label = ""
        self._settings_dirty = False
        # Holds the user's real default speakers for the life of a session so
        # Stop / closing the window / a crash all put Windows back.
        self._switcher = DefaultSwitcher()
        atexit.register(self._switcher.restore)
        self._sources: list = []
        self._targets: list = []
        self._default_playback = ""
        self._loading = False        # suppresses signal handlers during setup

        self._build_ui()

        # Undo a takeover a previous run died holding. If the app was killed
        # while routing, Windows has been playing everything into a silent
        # virtual device ever since, and the user has had no sound and no clue
        # why. This has to happen before devices are listed, so the dropdowns
        # and the "current default" hint describe the repaired state.
        stale = recover_stale_takeover()

        self._refresh_devices()
        self._restore_settings()

        if stale:
            QMessageBox.information(self, "Windows output restored", stale)

        # One timer drives the spectrum, the meters and the status line. 33ms is
        # about 30 frames a second: smooth enough to read a moving spectrum,
        # cheap enough to leave the CPU free for the audio thread.
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(33)

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.timeout.connect(self._write_settings)

        # Tray lives for the whole process. Minimize hides the window (and the
        # taskbar button) instead of parking a pythonw.exe entry on the bar.
        self._setup_tray()
        self._apply_ui_scale()

    # -- construction -------------------------------------------------------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(12)

        root.addLayout(self._build_header())

        self.view = EqualizerView()
        self.view.gainsChanged.connect(self._on_gains_changed)
        root.addWidget(self.view, stretch=1)

        root.addWidget(self._build_controls())
        root.addWidget(self._build_advanced())
        root.addWidget(self._build_routing())
        root.addLayout(self._build_status())

    def _build_header(self) -> QHBoxLayout:
        row = QHBoxLayout()

        title = QLabel("Audio Equalizer")
        title.setObjectName("heading")
        row.addWidget(title)
        row.addSpacing(14)

        self.rate_label = QLabel("")
        self.rate_label.setObjectName("hint")
        row.addWidget(self.rate_label)
        row.addStretch()

        self.bypass_button = QPushButton("EQ On")
        self.bypass_button.setObjectName("toggle")
        self.bypass_button.setCheckable(True)
        self.bypass_button.setChecked(True)
        self.bypass_button.setToolTip("Compare the EQ'd sound against the original")
        self.bypass_button.toggled.connect(self._on_bypass_toggled)
        row.addWidget(self.bypass_button)

        self.power_button = QPushButton("Start")
        self.power_button.setObjectName("primary")
        self.power_button.clicked.connect(self._toggle_engine)
        row.addWidget(self.power_button)
        return row

    def _build_controls(self) -> QGroupBox:
        box = QGroupBox("Curve")
        layout = QHBoxLayout(box)
        layout.setSpacing(10)

        layout.addWidget(QLabel("Preset"))
        self.preset_combo = QComboBox()
        self.preset_combo.setMinimumWidth(160)
        self.preset_combo.currentTextChanged.connect(self._on_preset_selected)
        layout.addWidget(self.preset_combo)

        save = QPushButton("Save…")
        save.setToolTip("Save the current curve as a named preset")
        save.clicked.connect(self._save_preset)
        layout.addWidget(save)

        delete = QPushButton("Delete")
        delete.setToolTip("Delete the selected preset (built-in presets cannot be removed)")
        delete.clicked.connect(self._delete_preset)
        layout.addWidget(delete)

        reset = QPushButton("Flatten")
        reset.setToolTip("Return every band to 0 dB")
        reset.clicked.connect(self._flatten)
        layout.addWidget(reset)

        layout.addSpacing(18)

        # Preamp. Boosting bands adds energy that can push the signal past full
        # scale, so this pulls the whole thing down to make room. Range is -8 to
        # +6 dB with 0.5 dB buttons so it is usable from a TV remote.
        layout.addWidget(QLabel("Preamp"))
        self.preamp_down = QPushButton("−")
        self.preamp_down.setObjectName("nudge")
        self.preamp_down.setFixedSize(36, 32)
        self.preamp_down.setToolTip("Lower preamp 0.5 dB")
        self.preamp_down.clicked.connect(lambda: self._nudge_preamp(-1))
        layout.addWidget(self.preamp_down)

        self.preamp_slider = QSlider(Qt.Horizontal)
        self.preamp_slider.setFixedWidth(110)
        self.preamp_slider.setRange(int(dsp.PREAMP_MIN_DB * 10), int(dsp.PREAMP_MAX_DB * 10))
        self.preamp_slider.setSingleStep(int(dsp.PREAMP_STEP_DB * 10))
        self.preamp_slider.setPageStep(int(dsp.PREAMP_STEP_DB * 10))
        self.preamp_slider.setValue(0)
        self.preamp_slider.valueChanged.connect(self._on_preamp_changed)
        layout.addWidget(self.preamp_slider)

        self.preamp_up = QPushButton("+")
        self.preamp_up.setObjectName("nudge")
        self.preamp_up.setFixedSize(36, 32)
        self.preamp_up.setToolTip("Raise preamp 0.5 dB")
        self.preamp_up.clicked.connect(lambda: self._nudge_preamp(1))
        layout.addWidget(self.preamp_up)

        self.preamp_label = QLabel("0.0 dB")
        self.preamp_label.setObjectName("readout")
        self.preamp_label.setFixedWidth(58)
        layout.addWidget(self.preamp_label)

        self.auto_preamp = QPushButton("Fit")
        self.auto_preamp.setToolTip("Set preamp to the headroom this curve needs")
        self.auto_preamp.clicked.connect(self._apply_auto_preamp)
        layout.addWidget(self.auto_preamp)

        layout.addSpacing(18)

        # Q controls how wide each band's influence is.
        layout.addWidget(QLabel("Width"))
        self.q_slider = QSlider(Qt.Horizontal)
        self.q_slider.setFixedWidth(90)
        self.q_slider.setRange(60, 300)            # Q from 0.6 to 3.0, x100
        self.q_slider.setValue(int(dsp.DEFAULT_Q * 100))
        self.q_slider.setToolTip("Narrow bands act surgically; wide bands blend into each other")
        self.q_slider.valueChanged.connect(self._on_q_changed)
        layout.addWidget(self.q_slider)

        layout.addStretch()

        self.spectrum_check = QCheckBox("Spectrum")
        self.spectrum_check.setChecked(True)
        self.spectrum_check.toggled.connect(self.view.set_show_spectrum)
        self.spectrum_check.toggled.connect(lambda: self._mark_settings_dirty())
        layout.addWidget(self.spectrum_check)
        return box

    def _build_advanced(self) -> QGroupBox:
        """Hardware-EQ extras: rumble high-pass, stereo balance, soft clip."""
        box = QGroupBox("Advanced")
        layout = QHBoxLayout(box)
        layout.setSpacing(10)

        layout.addWidget(QLabel("Rumble"))
        self.hpf_slider = QSlider(Qt.Horizontal)
        self.hpf_slider.setRange(0, 80)          # 0 = off, else cutoff in Hz
        self.hpf_slider.setValue(0)
        self.hpf_slider.setFixedWidth(110)
        self.hpf_slider.setToolTip("High-pass before the graphic EQ. Off at 0 Hz.")
        self.hpf_slider.valueChanged.connect(self._on_hpf_changed)
        layout.addWidget(self.hpf_slider)
        self.hpf_label = QLabel("Off")
        self.hpf_label.setObjectName("readout")
        self.hpf_label.setFixedWidth(48)
        layout.addWidget(self.hpf_label)

        layout.addSpacing(12)
        layout.addWidget(QLabel("Balance"))
        self.balance_slider = QSlider(Qt.Horizontal)
        self.balance_slider.setRange(-100, 100)
        self.balance_slider.setValue(0)
        self.balance_slider.setFixedWidth(110)
        self.balance_slider.setToolTip("Equal-power pan. 0 is centre.")
        self.balance_slider.valueChanged.connect(self._on_balance_changed)
        layout.addWidget(self.balance_slider)
        self.balance_label = QLabel("C")
        self.balance_label.setObjectName("readout")
        self.balance_label.setFixedWidth(36)
        layout.addWidget(self.balance_label)

        layout.addSpacing(12)
        self.soft_clip_check = QCheckBox("Soft clip")
        self.soft_clip_check.setToolTip(
            "Round peaks with tanh instead of shearing them. Quieter samples "
            "stay nearly linear.")
        self.soft_clip_check.toggled.connect(self._on_soft_clip_toggled)
        layout.addWidget(self.soft_clip_check)
        layout.addStretch()
        return box

    def _build_routing(self) -> QGroupBox:
        box = QGroupBox("Routing")
        layout = QVBoxLayout(box)

        row = QHBoxLayout()
        row.addWidget(QLabel("Listen to"))
        self.source_combo = QComboBox()
        self.source_combo.setMinimumWidth(180)
        self.source_combo.currentIndexChanged.connect(self._on_routing_changed)
        row.addWidget(self.source_combo, stretch=1)

        arrow = QLabel("→")
        arrow.setObjectName("hint")
        row.addWidget(arrow)

        row.addWidget(QLabel("Play out of"))
        self.target_combo = QComboBox()
        self.target_combo.setMinimumWidth(180)
        self.target_combo.currentIndexChanged.connect(self._on_routing_changed)
        row.addWidget(self.target_combo, stretch=1)

        rescan = QPushButton("Rescan")
        rescan.setToolTip("Look for devices plugged in since the app started")
        rescan.clicked.connect(self._refresh_devices)
        row.addWidget(rescan)
        layout.addLayout(row)

        self.takeover_check = QCheckBox("Take over Windows output while running")
        self.takeover_check.setChecked(True)
        self.takeover_check.setToolTip(
            "Loopback is only a copy. Without this, Windows keeps playing the "
            "dry mix to your speakers and the curve will not change what you hear.")
        self.takeover_check.toggled.connect(self._update_routing_hint)
        self.takeover_check.toggled.connect(lambda: self._mark_settings_dirty())
        layout.addWidget(self.takeover_check)

        # Routing is the one genuinely confusing part of this app, so the hint
        # line explains the current selection in plain language and warns about
        # the feedback loop before the user hits Start and hears a howl.
        self.routing_hint = QLabel("")
        self.routing_hint.setObjectName("hint")
        self.routing_hint.setWordWrap(True)
        layout.addWidget(self.routing_hint)
        return box

    def _build_status(self) -> QHBoxLayout:
        row = QHBoxLayout()
        self.status_label = QLabel("Stopped")
        self.status_label.setObjectName("hint")
        row.addWidget(self.status_label)
        row.addStretch()

        out_label = QLabel("Output")
        out_label.setObjectName("hint")
        row.addWidget(out_label)
        self.meter = LevelMeter()
        row.addWidget(self.meter)
        return row

    # -- devices ------------------------------------------------------------

    def _refresh_devices(self) -> None:
        was_running = self.engine.running
        if was_running:
            self._stop_engine()

        try:
            self._sources, self._targets, self._default_playback = list_devices()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "No audio devices",
                                 f"Could not read the audio devices:\n\n{exc}")
            return

        self._loading = True
        for combo, devices in ((self.source_combo, self._sources),
                               (self.target_combo, self._targets)):
            current = combo.currentText()
            combo.clear()
            for device in devices:
                combo.addItem(device.label)
            index = combo.findText(current)
            if index >= 0:
                combo.setCurrentIndex(index)
        self._loading = False

        self._choose_sensible_defaults()
        self._update_routing_hint()

    def _choose_sensible_defaults(self) -> None:
        """Pick a route that will not howl, if the user has not chosen one.

        The ideal setup captures a device nobody listens to and plays out of the
        real speakers. A virtual device left behind by Steam, OBS or a VB-Cable
        install is perfect for the capture side, so prefer one if it exists."""
        virtual_markers = ("steam streaming speakers", "cable input", "vb-audio",
                           "voicemeeter", "virtual", "obs")
        preferred_source = -1
        for i, device in enumerate(self._sources):
            if device.is_loopback and any(m in device.name.lower() for m in virtual_markers):
                preferred_source = i
                break
        if preferred_source < 0:
            preferred_source = next((i for i, d in enumerate(self._sources)
                                     if d.is_loopback), 0)

        preferred_target = next((i for i, d in enumerate(self._targets)
                                 if d.name == self._default_playback), 0)

        self._loading = True
        if self.source_combo.count():
            self.source_combo.setCurrentIndex(max(0, preferred_source))
        if self.target_combo.count():
            self.target_combo.setCurrentIndex(max(0, preferred_target))
        self._loading = False

    def _selected_source(self):
        i = self.source_combo.currentIndex()
        return self._sources[i] if 0 <= i < len(self._sources) else None

    def _selected_target(self):
        i = self.target_combo.currentIndex()
        return self._targets[i] if 0 <= i < len(self._targets) else None

    def _update_routing_hint(self) -> None:
        source, target = self._selected_source(), self._selected_target()
        if not source or not target:
            self.routing_hint.setText("No audio devices found.")
            return

        plan = plan_route(source, target, self._default_playback)
        note = plan.user_hint
        if plan.illegal_feedback:
            virtual = prefer_virtual_capture(self._sources, avoid=target)
            if virtual is None:
                self.power_button.setEnabled(False)
                self.routing_hint.setText("⚠  " + note)
                return
            note = (
                f"⚠  Both sides are '{target.name}', which cannot work. Start will "
                f"listen to '{virtual.name}' instead and point Windows at that "
                f"device so you hear the EQ on '{target.name}'."
            )

        self.power_button.setEnabled(True)
        if (plan.takeover_required and not self.takeover_check.isChecked()
                and "dry" in plan.user_hint.lower()):
            note = (
                f"Windows is still playing the dry mix to "
                f"'{self._default_playback or 'the current speakers'}'. "
                "The curve will not change what you hear until this box is "
                f"checked, or you set Windows output to '{source.name}' yourself."
            )
        if source.sample_rate != target.sample_rate:
            note += (f"  Rates differ ({source.sample_rate} vs {target.sample_rate}Hz) "
                     "so the audio will be converted.")
        self.routing_hint.setText(note)

    # -- engine control -----------------------------------------------------

    def _toggle_engine(self) -> None:
        if self.engine.running:
            self._stop_engine()
        else:
            self._start_engine()

    def _start_engine(self) -> None:
        source, target = self._selected_source(), self._selected_target()
        if not source or not target:
            return

        plan = plan_route(source, target, self._default_playback)
        if plan.illegal_feedback:
            virtual = prefer_virtual_capture(self._sources, avoid=target)
            if virtual is None:
                QMessageBox.warning(self, "Could not start", plan.user_hint)
                return
            source = virtual
            self._loading = True
            index = next((i for i, device in enumerate(self._sources)
                          if device.index == virtual.index), -1)
            if index >= 0:
                self.source_combo.setCurrentIndex(index)
            self._loading = False
            plan = plan_route(source, target, self._default_playback)

        if plan.takeover_required and self.takeover_check.isChecked():
            error = self._switcher.take_over(plan.takeover_render_name or source.name)
            if error:
                QMessageBox.warning(self, "Could not take over Windows output", error)
                return
            self._default_playback = self._switcher.active_name or source.name

        if not self.engine.start(source, target):
            self._switcher.restore()
            QMessageBox.warning(self, "Could not start", self.engine.last_error or
                                "The audio devices could not be opened.")
            return

        self.view.set_sample_rate(self.engine.sample_rate)
        self.view.set_active(True)
        self.power_button.setText("Stop")
        self.power_button.setObjectName("stop")
        self._restyle(self.power_button)
        self.source_combo.setEnabled(False)
        self.target_combo.setEnabled(False)
        self.takeover_check.setEnabled(False)
        self._update_routing_hint()

    def _stop_engine(self) -> None:
        self.engine.stop()
        self._switcher.restore()
        self.view.set_active(False)
        self.power_button.setText("Start")
        self.power_button.setObjectName("primary")
        self._restyle(self.power_button)
        self.source_combo.setEnabled(True)
        self.target_combo.setEnabled(True)
        self.takeover_check.setEnabled(True)
        self.meter.set_level(0.0)
        self._update_routing_hint()

    def _restyle(self, widget: QWidget) -> None:
        """Qt only re-evaluates a stylesheet selector when the style is reapplied,
        so changing objectName alone leaves the old look in place."""
        widget.style().unpolish(widget)
        widget.style().polish(widget)

    def _on_routing_changed(self) -> None:
        if self._loading:
            return
        self._update_routing_hint()

    # -- curve editing ------------------------------------------------------

    def _is_auto(self) -> bool:
        return self.preset_combo.currentText() == presets.AUTO_PRESET

    def _on_gains_changed(self, gains) -> None:
        """Called continuously while a band is dragged. The processor swaps its
        coefficients in place and keeps its filter state, so the sound morphs
        smoothly instead of clicking on every mouse move."""
        if self._is_auto() and not self._loading:
            self._leave_auto_for_manual()
        self.engine.processor.set_gains(gains)
        self._mark_settings_dirty()

    def _on_preset_selected(self, name: str) -> None:
        if self._loading or not name:
            return
        if name == presets.AUTO_PRESET:
            self._content_auto.reset()
            self._content_auto.gains = np.asarray(self.view.gains(), dtype=np.float64)
            self._follow_last_label = ""
            self._mark_settings_dirty()
            return
        curve = presets.all_presets().get(name)
        if curve is None:
            return
        self.view.set_gains(curve)
        self.engine.processor.set_gains(curve)
        self._apply_auto_preamp()
        self._mark_settings_dirty()

    def _leave_auto_for_manual(self) -> None:
        """Dragging while Auto is on takes over; keep the last followed name."""
        name = self._content_auto.preset_name
        self._loading = True
        index = self.preset_combo.findText(name)
        if index >= 0:
            self.preset_combo.setCurrentIndex(index)
        self._loading = False

    def _reload_presets(self, select: str = "") -> None:
        self._loading = True
        self.preset_combo.clear()
        self.preset_combo.addItem(presets.AUTO_PRESET)
        self.preset_combo.addItems(list(presets.all_presets().keys()))
        if select:
            index = self.preset_combo.findText(select)
            if index >= 0:
                self.preset_combo.setCurrentIndex(index)
        self._loading = False

    def _save_preset(self) -> None:
        name, ok = QInputDialog.getText(self, "Save preset", "Name this curve:")
        name = name.strip()
        if not ok or not name:
            return
        if name in presets.BUILTIN_PRESETS or name == presets.AUTO_PRESET:
            QMessageBox.information(self, "Name in use",
                                    f"'{name}' is a built-in preset. Pick another name.")
            return
        presets.save_user_preset(name, self.view.gains())
        self._reload_presets(select=name)

    def _delete_preset(self) -> None:
        name = self.preset_combo.currentText()
        if name in presets.BUILTIN_PRESETS or name == presets.AUTO_PRESET:
            QMessageBox.information(self, "Built-in preset",
                                    f"'{name}' ships with the app and cannot be deleted.")
            return
        if not name:
            return
        presets.delete_user_preset(name)
        self._reload_presets(select="Flat")

    def _flatten(self) -> None:
        self._loading = True
        index = self.preset_combo.findText("Flat")
        if index >= 0:
            self.preset_combo.setCurrentIndex(index)
        self._loading = False
        flat = np.zeros(dsp.NUM_BANDS)
        self.view.set_gains(flat)
        self.engine.processor.set_gains(flat)
        self.preamp_slider.setValue(0)

    def _on_preamp_changed(self, value: int) -> None:
        db = value / 10.0
        self.preamp_label.setText(f"{db:+.1f} dB")
        self.engine.processor.set_preamp_db(db)
        self._mark_settings_dirty()

    def _set_preamp_db(self, db: float) -> None:
        self.preamp_slider.setValue(int(round(dsp.clamp_preamp_db(db) * 10)))

    def _nudge_preamp(self, steps: int) -> None:
        """The TV-remote path: one press is half a decibel, not a slider drag."""
        self._set_preamp_db(dsp.nudge_preamp_db(self.preamp_slider.value() / 10.0, steps))

    def _apply_auto_preamp(self) -> None:
        """Set the preamp to whatever the current curve needs. The Q matters
        here: widening the bands makes their skirts overlap more, which raises
        the combined peak and so demands more headroom."""
        suggested = dsp.suggested_preamp_db(
            self.view.gains(), self.engine.sample_rate, self.q_slider.value() / 100.0)
        self._set_preamp_db(suggested)

    def _on_q_changed(self, value: int) -> None:
        q = value / 100.0
        self.view.set_q(q)
        self.engine.processor.set_q(q)
        self._mark_settings_dirty()

    def _on_hpf_changed(self, value: int) -> None:
        self.hpf_label.setText("Off" if value < 12 else f"{value} Hz")
        self.engine.processor.set_highpass_hz(value)
        self._mark_settings_dirty()

    def _on_balance_changed(self, value: int) -> None:
        if value == 0:
            self.balance_label.setText("C")
        elif value < 0:
            self.balance_label.setText(f"L{abs(value)}")
        else:
            self.balance_label.setText(f"R{value}")
        self.engine.processor.set_balance(value / 100.0)
        self._mark_settings_dirty()

    def _on_soft_clip_toggled(self, on: bool) -> None:
        self.engine.processor.set_soft_clip(on)
        self._mark_settings_dirty()

    def _on_bypass_toggled(self, on: bool) -> None:
        self.engine.processor.set_enabled(on)
        self.view.set_eq_enabled(on)
        self.bypass_button.setText("EQ On" if on else "EQ Off")

    # -- the periodic refresh ----------------------------------------------

    def _tick(self) -> None:
        if self.engine.running:
            self.view.analyzer.push(self.engine.spectrum_frame)
            self.meter.set_level(self.engine.output_peak)

            latency_ms = self._estimate_latency_ms()
            dropouts = self.engine._ring.underruns if self.engine._ring else 0
            state = f"Running · {self.engine.sample_rate} Hz · ~{latency_ms:.0f} ms delay"
            if self.engine.output_rate != self.engine.sample_rate:
                state += f" · converting to {self.engine.output_rate} Hz"
            if dropouts:
                state += f" · {dropouts} dropouts"
            if self._switcher.holding and self._switcher.active_name:
                state += f" · Windows output is {self._switcher.active_name}"
            if self.engine.last_callback_error:
                state += f" · {self.engine.last_callback_error}"
            if self._is_auto():
                self._apply_content_follow()
                state += f" · Auto → {self._content_auto.preset_name}"
            self.status_label.setText(state)
            self.rate_label.setText(f"{self.engine.sample_rate} Hz")
        else:
            self.status_label.setText("Stopped")
            self.rate_label.setText("")

        self.view.update()

    def _apply_content_follow(self) -> None:
        """Classify the pre-EQ mix and ease the ten bands toward that preset."""
        frame = self.engine.capture_frame
        if frame is None:
            return
        label, gains = self._content_auto.observe(frame, self.engine.sample_rate)
        self.view.set_gains(gains)
        self.engine.processor.set_gains(gains)
        if label != self._follow_last_label:
            self._follow_last_label = label
            self._apply_auto_preamp()

    def _estimate_latency_ms(self) -> float:
        """Round-trip delay: one capture block, whatever is queued in the ring,
        and one playback block."""
        engine = self.engine
        if not engine.running or not engine._ring:
            return 0.0
        capture = engine.block_frames / engine.sample_rate
        queued = engine._ring.filled / max(engine.output_rate, 1)
        playback = engine.block_frames / max(engine.output_rate, 1)
        return (capture + queued + playback) * 1000.0

    # -- persistence --------------------------------------------------------

    def _restore_settings(self) -> None:
        saved = presets.load_settings()
        self._reload_presets()

        gains = saved.get("gains")
        if isinstance(gains, list) and len(gains) == dsp.NUM_BANDS:
            self.view.set_gains(gains)
            self.engine.processor.set_gains(gains)
        else:
            self._loading = True
            self.preset_combo.setCurrentText("Flat")
            self._loading = False

        self._loading = True
        for combo, key in ((self.source_combo, "source"), (self.target_combo, "target")):
            name = saved.get(key)
            if name:
                index = combo.findText(name)
                if index >= 0:
                    combo.setCurrentIndex(index)
        self.takeover_check.setChecked(bool(saved.get("takeover_windows_output", True)))
        preset_name = saved.get("preset")
        if not preset_name:
            preset_name = presets.AUTO_PRESET if saved.get("follow_content") else "Flat"
        if preset_name:
            index = self.preset_combo.findText(str(preset_name))
            if index >= 0:
                self.preset_combo.setCurrentIndex(index)
        self._loading = False

        # Last run saved the soundbar on both sides. That pair cannot modulate
        # the output, so fall back to a silent capture device plus the speakers.
        source, target = self._selected_source(), self._selected_target()
        if source and target:
            plan = plan_route(source, target, self._default_playback)
            if plan.illegal_feedback:
                virtual = prefer_virtual_capture(self._sources, avoid=target)
                if virtual is not None:
                    self._loading = True
                    index = next((i for i, device in enumerate(self._sources)
                                  if device.index == virtual.index), -1)
                    if index >= 0:
                        self.source_combo.setCurrentIndex(index)
                    self._loading = False

        self._set_preamp_db(float(saved.get("preamp_db", 0.0)))
        self.q_slider.setValue(int(saved.get("q", dsp.DEFAULT_Q) * 100))
        self.spectrum_check.setChecked(bool(saved.get("show_spectrum", True)))
        self.hpf_slider.setValue(int(saved.get("highpass_hz", 0)))
        self.balance_slider.setValue(int(round(float(saved.get("balance", 0.0)) * 100)))
        self.soft_clip_check.setChecked(bool(saved.get("soft_clip", False)))
        geom = saved.get("geometry")
        if isinstance(geom, list) and len(geom) == 4:
            x, y, w, h = (int(v) for v in geom)
            if w >= 600 and h >= 400:
                self.setGeometry(x, y, w, h)
        if self._is_auto():
            self._content_auto.reset()
            self._content_auto.gains = np.asarray(self.view.gains(), dtype=np.float64)
        self._update_routing_hint()
        self._apply_ui_scale()

    def _collect_settings(self) -> dict:
        geom = self.geometry()
        return {
            "gains": [round(float(g), 2) for g in self.view.gains()],
            "preamp_db": self.preamp_slider.value() / 10.0,
            "q": self.q_slider.value() / 100.0,
            "source": self.source_combo.currentText(),
            "target": self.target_combo.currentText(),
            "show_spectrum": self.spectrum_check.isChecked(),
            "takeover_windows_output": self.takeover_check.isChecked(),
            "preset": self.preset_combo.currentText(),
            "highpass_hz": self.hpf_slider.value(),
            "balance": self.balance_slider.value() / 100.0,
            "soft_clip": self.soft_clip_check.isChecked(),
            "geometry": [geom.x(), geom.y(), geom.width(), geom.height()],
        }

    def _mark_settings_dirty(self) -> None:
        self._settings_dirty = True
        if hasattr(self, "_save_timer"):
            self._save_timer.start(800)

    def _write_settings(self) -> None:
        if not self._settings_dirty:
            return
        presets.save_settings(self._collect_settings())
        self._settings_dirty = False

    def _apply_ui_scale(self) -> None:
        scale = theme.ui_scale(self.width(), self.height())
        self.setStyleSheet(theme.stylesheet(scale))
        self.view.set_ui_scale(scale)
        nudge = max(28, int(round(36 * scale)))
        self.preamp_down.setFixedSize(nudge, max(26, int(round(32 * scale))))
        self.preamp_up.setFixedSize(nudge, max(26, int(round(32 * scale))))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._apply_ui_scale()
        self._mark_settings_dirty()

    def _setup_tray(self) -> None:
        """One tray icon, same .ico as the desktop shortcut."""
        self._tray = QSystemTrayIcon(app_icon(), self)
        self._tray.setToolTip("Audio Equalizer")
        menu = QMenu()
        show_action = QAction("Show", self)
        show_action.triggered.connect(self.restore_from_tray)
        quit_action = QAction("Quit", self)
        quit_action.triggered.connect(self.close)
        menu.addAction(show_action)
        menu.addSeparator()
        menu.addAction(quit_action)
        self._tray.setContextMenu(menu)
        self._tray.activated.connect(self._on_tray_activated)
        if QSystemTrayIcon.isSystemTrayAvailable():
            self._tray.show()

    def _on_tray_activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self.restore_from_tray()

    def changeEvent(self, event) -> None:
        """The minimize button hides to the tray instead of the taskbar.

        showMinimized() would leave a pythonw.exe button on the bar. hide()
        drops that button; the tray is how you get the window back. If Windows
        has no tray, the ordinary minimize path still runs."""
        if (event.type() == QEvent.WindowStateChange
                and self.isMinimized()
                and QSystemTrayIcon.isSystemTrayAvailable()):
            QTimer.singleShot(0, self._hide_to_tray)
        super().changeEvent(event)

    def _hide_to_tray(self) -> None:
        self.hide()
        self.setWindowState(self.windowState() & ~Qt.WindowMinimized)

    def restore_from_tray(self) -> None:
        """Used by the tray icon and by a second launch of the .lnk."""
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, event):
        self._settings_dirty = True
        self._write_settings()
        self.engine.stop()
        self._switcher.restore()
        if getattr(self, "_tray", None) is not None:
            self._tray.hide()
        super().closeEvent(event)
        app = QApplication.instance()
        if app is not None:
            app.quit()
