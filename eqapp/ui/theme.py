"""
Colours and the application stylesheet.

The palette is deliberately built around amber on near-black, the way hardware
mixing desks and outboard EQs are lit. It reads clearly in a dark room, which is
where anyone is when they reach for an equalizer, and it keeps the busy part of
the display -- the moving spectrum -- cool and recessive so the EQ curve the
user is actually editing stays the brightest thing on screen.
"""

from PySide6.QtGui import QColor

# -- surfaces ---------------------------------------------------------------
BACKGROUND = QColor("#0e1013")
PANEL = QColor("#171a1f")
PANEL_RAISED = QColor("#1f232a")
BORDER = QColor("#2b303a")

# -- graph furniture --------------------------------------------------------
GRID = QColor("#22262e")
GRID_STRONG = QColor("#333945")     # the 0dB line and decade markers
TEXT = QColor("#d2d7de")
TEXT_DIM = QColor("#6c7482")

# -- the EQ curve and its handles ------------------------------------------
CURVE = QColor("#f0a13c")
CURVE_FILL = QColor(240, 161, 60, 38)
HANDLE = QColor("#ffc87a")
HANDLE_ACTIVE = QColor("#ffe3b0")

# -- the live spectrum, kept cool so it sits behind the curve ---------------
SPECTRUM_LOW = QColor(63, 96, 140, 130)
SPECTRUM_HIGH = QColor(96, 165, 214, 190)
SPECTRUM_PEAK = QColor(150, 190, 225, 110)

# -- status -----------------------------------------------------------------
GOOD = QColor("#4a9d5f")
WARN = QColor("#d9a441")
CLIP = QColor("#e0484d")
INACTIVE = QColor("#4a515e")


DESIGN_WIDTH = 1100
DESIGN_HEIGHT = 720


def ui_scale(width: int, height: int) -> float:
    """How much to grow or shrink type and chrome relative to the design size.

    Uses the smaller axis so a wide-but-short window does not blow the type up
    until it collides with the curve."""
    sx = max(width, 1) / float(DESIGN_WIDTH)
    sy = max(height, 1) / float(DESIGN_HEIGHT)
    scale = min(sx, sy)
    return float(max(0.78, min(1.55, scale)))


def stylesheet(scale: float = 1.0) -> str:
    """The Fusion stylesheet with type sized for the current window."""
    body = max(11, int(round(13 * scale)))
    hint = max(9, int(round(11 * scale)))
    heading = max(13, int(round(15 * scale)))
    nudge = max(14, int(round(18 * scale)))
    pad_y = max(5, int(round(7 * scale)))
    pad_x = max(10, int(round(14 * scale)))
    combo_h = max(16, int(round(18 * scale)))
    return f"""
QWidget {{
    background-color: #0e1013;
    color: #d2d7de;
    font-family: Arial, sans-serif;
    font-size: {body}px;
}}
QGroupBox {{
    border: 1px solid #2b303a;
    border-radius: 6px;
    margin-top: {max(14, int(round(18 * scale)))}px;
    padding-top: {max(8, int(round(10 * scale)))}px;
    font-weight: 600;
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 5px;
    color: #6c7482;
    font-size: {hint}px;
    text-transform: uppercase;
    letter-spacing: 1px;
}}
QComboBox {{
    background-color: #1f232a;
    border: 1px solid #2b303a;
    border-radius: 5px;
    padding: {max(4, int(round(6 * scale)))}px {max(8, int(round(10 * scale)))}px;
    min-height: {combo_h}px;
}}
QComboBox:hover     {{ border-color: #3d4450; }}
QComboBox:disabled  {{ color: #4a515e; }}
QComboBox QAbstractItemView {{
    background-color: #1f232a;
    border: 1px solid #2b303a;
    selection-background-color: #f0a13c;
    selection-color: #0e1013;
    outline: none;
    font-size: {body}px;
}}
QPushButton {{
    background-color: #1f232a;
    border: 1px solid #2b303a;
    border-radius: 5px;
    padding: {pad_y}px {pad_x}px;
    font-weight: 500;
}}
QPushButton:hover    {{ background-color: #262b33; border-color: #3d4450; }}
QPushButton:pressed  {{ background-color: #171a1f; }}
QPushButton:disabled {{ color: #4a515e; border-color: #232830; }}

QPushButton#nudge {{
    font-size: {nudge}px;
    font-weight: 700;
    padding: 0;
}}

QPushButton#primary {{
    background-color: #f0a13c;
    border: none;
    color: #0e1013;
    font-weight: 700;
    padding: {max(7, int(round(9 * scale)))}px {max(14, int(round(20 * scale)))}px;
}}
QPushButton#primary:hover   {{ background-color: #ffb454; }}
QPushButton#primary:pressed {{ background-color: #d88f2f; }}

QPushButton#stop {{
    background-color: #4a2326;
    border: 1px solid #7a3237;
    color: #f5c6c8;
    font-weight: 700;
    padding: {max(7, int(round(9 * scale)))}px {max(14, int(round(20 * scale)))}px;
}}
QPushButton#stop:hover {{ background-color: #5c2b2f; }}

QPushButton#toggle:checked {{
    background-color: #f0a13c;
    border-color: #f0a13c;
    color: #0e1013;
    font-weight: 700;
}}
QSlider::groove:horizontal {{
    height: {max(3, int(round(4 * scale)))}px;
    background: #2b303a;
    border-radius: 2px;
}}
QSlider::handle:horizontal {{
    background: #f0a13c;
    width: {max(11, int(round(13 * scale)))}px;
    height: {max(11, int(round(13 * scale)))}px;
    margin: -5px 0;
    border-radius: 6px;
}}
QSlider::handle:horizontal:hover {{ background: #ffc87a; }}
QSlider::sub-page:horizontal {{
    background: #8a6027;
    border-radius: 2px;
}}
QLabel#hint     {{ color: #6c7482; font-size: {hint}px; }}
QLabel#readout  {{ color: #f0a13c; font-weight: 600; font-family: Consolas, monospace; }}
QLabel#heading  {{ color: #d2d7de; font-size: {heading}px; font-weight: 600; }}
QToolTip {{
    background-color: #1f232a;
    color: #d2d7de;
    border: 1px solid #3d4450;
    padding: 5px;
    font-size: {hint}px;
}}
"""


STYLESHEET = stylesheet(1.0)
