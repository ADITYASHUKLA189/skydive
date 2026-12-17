"""Shared visual palette and QSS styling for the Freefall Windows desktop app."""

from __future__ import annotations

import ctypes
import sys


def exclude_from_capture(widget) -> bool:
    """Ask Windows DWM to exclude ``widget`` from screen captures (WDA_EXCLUDEFROMCAPTURE).

    Prevents Freefall's companion orb, drawings, and popover from polluting
    screenshots or causing false ``stale_target`` pixel-diff rejections.
    """
    if sys.platform != "win32":
        return False
    try:
        hwnd = int(widget.winId())
        if not hwnd:
            return False
        wda_exclude_from_capture = 0x00000011
        return bool(ctypes.windll.user32.SetWindowDisplayAffinity(hwnd, wda_exclude_from_capture))
    except Exception:
        return False

PALETTE = {
    "bg": "#111418",
    "surface": "#181C22",
    "surface_alt": "#20262E",
    "surface_hover": "#28303A",
    "border": "#2D3540",
    "ink": "#F3F5F8",
    "ink2": "#A7B1BE",
    "ink3": "#6F7B8A",
    "canopy": "#22C55E",  # Ready / Done
    "canopy_hi": "#4ADE80",
    "sky": "#38BDF8",     # Listening / Guide
    "hold": "#F59E0B",    # Waiting / Confirmation / Warning
    "cutaway": "#EF4444", # Error / Stop
    "thinking": "#A855F7",
}

BASE_QSS = f"""
QWidget {{
    background-color: {PALETTE['bg']};
    color: {PALETTE['ink']};
    font-family: "Segoe UI", "Inter", sans-serif;
    font-size: 13px;
}}
QFrame#Card, QWidget#Card {{
    background-color: {PALETTE['surface']};
    border: 1px solid {PALETTE['border']};
    border-radius: 10px;
}}
QFrame#SunkenCard {{
    background-color: {PALETTE['surface_alt']};
    border: 1px solid {PALETTE['border']};
    border-radius: 8px;
}}
QLineEdit, QTextEdit, QPlainTextEdit, QComboBox, QSpinBox {{
    background-color: {PALETTE['surface_alt']};
    color: {PALETTE['ink']};
    border: 1px solid {PALETTE['border']};
    border-radius: 7px;
    padding: 6px 10px;
    selection-background-color: {PALETTE['sky']};
    selection-color: #0B0E12;
}}
QLineEdit:focus, QTextEdit:focus, QComboBox:focus {{
    border: 1px solid {PALETTE['sky']};
}}
QComboBox::drop-down {{
    border: none;
    width: 22px;
}}
QComboBox QAbstractItemView {{
    background-color: {PALETTE['surface']};
    color: {PALETTE['ink']};
    border: 1px solid {PALETTE['border']};
    selection-background-color: {PALETTE['surface_hover']};
}}
QPushButton {{
    background-color: {PALETTE['surface_alt']};
    color: {PALETTE['ink']};
    border: 1px solid {PALETTE['border']};
    border-radius: 7px;
    padding: 6px 12px;
    font-weight: 500;
}}
QPushButton:hover {{
    background-color: {PALETTE['surface_hover']};
}}
QPushButton:disabled {{
    color: {PALETTE['ink3']};
}}
QPushButton#PrimaryBtn {{
    background-color: {PALETTE['canopy']};
    color: #09110C;
    border: none;
    font-weight: 600;
}}
QPushButton#PrimaryBtn:hover {{
    background-color: {PALETTE['canopy_hi']};
}}
QPushButton#DangerBtn {{
    background-color: {PALETTE['cutaway']};
    color: #FFFFFF;
    border: none;
    font-weight: 600;
}}
QPushButton#SegBtn {{
    background-color: transparent;
    border: none;
    border-radius: 6px;
    padding: 5px 10px;
    color: {PALETTE['ink2']};
    font-weight: 500;
}}
QPushButton#SegBtn:checked {{
    background-color: {PALETTE['surface_hover']};
    color: {PALETTE['ink']};
    font-weight: 600;
}}
QPushButton#GhostBtn {{
    background-color: transparent;
    border: none;
    color: {PALETTE['ink2']};
    padding: 4px 8px;
}}
QPushButton#GhostBtn:hover {{
    background-color: {PALETTE['surface_alt']};
    color: {PALETTE['ink']};
}}
QCheckBox {{
    spacing: 8px;
}}
QListWidget {{
    background-color: {PALETTE['surface']};
    border: 1px solid {PALETTE['border']};
    border-radius: 8px;
    outline: none;
}}
QListWidget::item {{
    padding: 7px 10px;
    border-radius: 6px;
}}
QListWidget::item:selected {{
    background-color: {PALETTE['surface_hover']};
}}
QScrollBar:vertical {{
    background: transparent;
    width: 7px;
}}
QScrollBar::handle:vertical {{
    background: {PALETTE['border']};
    border-radius: 3px;
    min-height: 24px;
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0px;
}}
"""
