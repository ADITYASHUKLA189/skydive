"""Click-through companion overlay, on-screen drawings, and confirmation countdown pill."""

from __future__ import annotations

import ctypes
import math
import sys
import time
from dataclasses import dataclass, field
from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QGuiApplication, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .theme import PALETTE, exclude_from_capture

COLOR_NAMES: dict[str, str] = {
    "red": "#EF4444",
    "orange": "#F97316",
    "yellow": "#EAB308",
    "green": "#22C55E",
    "mint": "#34D399",
    "teal": "#14B8A6",
    "cyan": "#06B6D4",
    "blue": "#3B82F6",
    "indigo": "#6366F1",
    "purple": "#A855F7",
    "pink": "#EC4899",
    "brown": "#A16207",
    "gray": "#9CA3AF",
    "white": "#F8FAFC",
    "black": "#0F172A",
}

STATE_COLORS: dict[str, str] = {
    "Ready": PALETTE["canopy"],
    "Idle": PALETTE["canopy"],
    "Listening": PALETTE["sky"],
    "Thinking": PALETTE["thinking"],
    "Working": PALETTE["canopy_hi"],
    "Waiting for you": PALETTE["hold"],
    "Paused": PALETTE["hold"],
    "Error": PALETTE["cutaway"],
    "Done": PALETTE["canopy"],
}


def _parse_color(value: str | None, default: str = "#38BDF8") -> QColor:
    if not value:
        return QColor(default)
    low = value.strip().lower()
    if low in COLOR_NAMES:
        return QColor(COLOR_NAMES[low])
    c = QColor(value.strip())
    return c if c.isValid() else QColor(default)


@dataclass
class DrawItem:
    item_id: str | None
    verb: str
    args: dict[str, Any]
    frame_w: int
    frame_h: int
    created_at: float = field(default_factory=time.monotonic)
    ttl_s: float | None = 6.0


class OverlayWindow(QWidget):
    """Full-screen transparent click-through overlay for companion cursor & drawings."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        self._show_buddy = True
        self._follow_cursor = True
        self._drawing_on = True
        self._state_label = "Idle"
        self._notice_text = ""
        self._notice_until = 0.0
        self._voice_level = 0.0

        self._pos = QPointF(160.0, 160.0)
        self._target = QPointF(160.0, 160.0)
        self._pinned_target = False
        self._trail: list[QPointF] = []
        self._drawings: list[DrawItem] = []
        self._tick_phase = 0.0

        self._sync_screen_geometry()

        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(16)
        self._anim_timer.timeout.connect(self._tick)
        self._anim_timer.start()

    def _sync_screen_geometry(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            self.setGeometry(screen.geometry())

    def configure(self, *, show_buddy: bool, follow_cursor: bool, drawing_on: bool) -> None:
        self._show_buddy = show_buddy
        self._follow_cursor = follow_cursor
        self._drawing_on = drawing_on
        if not drawing_on:
            self._drawings.clear()
        self.update_visibility()
        self.update()

    def update_visibility(self) -> None:
        should_show = self._show_buddy or bool(self._drawings) or bool(self._notice_text)
        if should_show and not self.isVisible():
            self._sync_screen_geometry()
            self.show()
            exclude_from_capture(self)
        elif not should_show and self.isVisible():
            self.hide()

    def set_state_label(self, label: str, notice: str = "", ttl_s: float = 2.8) -> None:
        self._state_label = label or "Idle"
        if notice:
            self._notice_text = notice[:48]
            self._notice_until = time.monotonic() + ttl_s
        if label in {"Ready", "Idle", "Paused"}:
            self._pinned_target = False
        self.update_visibility()
        self.update()

    def set_voice_level(self, level: float) -> None:
        self._voice_level = max(0.0, min(1.0, float(level)))
        self.update()

    def set_cursor_pos_global(self, px_x: float, px_y: float) -> None:
        if self._pinned_target or not self._follow_cursor:
            return
        pt = self._physical_to_local(px_x, px_y)
        self._target = QPointF(pt.x() + 26.0, pt.y() + 24.0)

    def move_to_frame_point(self, x: float, y: float, frame_w: int, frame_h: int, label: str = "") -> None:
        pt = self._frame_to_local(x, y, frame_w, frame_h)
        self._target = pt
        self._pinned_target = True
        if label:
            self._notice_text = label[:48]
            self._notice_until = time.monotonic() + 3.5
        self.update_visibility()

    def release_target(self) -> None:
        self._pinned_target = False

    def clear_drawings(self) -> None:
        self._drawings.clear()
        self.update_visibility()
        self.update()

    def add_ink_draw(self, payload: dict[str, Any], frame_w: int = 1280, frame_h: int = 720) -> None:
        if not self._drawing_on:
            return
        shape = str(payload.get("shape", ""))
        if shape == "clear":
            self.clear_drawings()
            return
        params = dict(payload.get("params", {}))
        if payload.get("color"):
            params["color"] = payload["color"]
        ttl = payload.get("ttl_ms")
        ttl_s = (float(ttl) / 1000.0) if isinstance(ttl, (int, float)) and ttl > 0 else 6.0
        verb = "box" if shape == "rect" else shape
        self._drawings.append(DrawItem(item_id=None, verb=verb, args=params, frame_w=frame_w, frame_h=frame_h, ttl_s=ttl_s))
        self._drawings = self._drawings[-24:]
        self.update_visibility()
        self.update()

    def add_draw_command(self, cmd: dict[str, Any]) -> None:
        if not self._drawing_on:
            return
        verb = str(cmd.get("verb", ""))
        args = dict(cmd.get("args", {}))
        fw = int(cmd.get("frame_w", 1280) or 1280)
        fh = int(cmd.get("frame_h", 720) or 720)
        if verb == "clear":
            self.clear_drawings()
            return
        if verb == "erase":
            eid = args.get("id")
            if eid:
                self._drawings = [d for d in self._drawings if d.item_id != eid]
            else:
                self._drawings.clear()
            self.update_visibility()
            self.update()
            return
        if verb == "point_at":
            self.move_to_frame_point(float(args["x"]), float(args["y"]), fw, fh, str(args.get("label", "")))
            self._drawings.append(DrawItem(item_id=None, verb="point_at", args=args, frame_w=fw, frame_h=fh, ttl_s=4.5))
            self.update_visibility()
            return

        item_id = args.get("id")
        if item_id:
            self._drawings = [d for d in self._drawings if d.item_id != item_id]
        ttl_s = None if args.get("keep") else 6.5
        self._drawings.append(DrawItem(item_id=item_id, verb=verb, args=args, frame_w=fw, frame_h=fh, ttl_s=ttl_s))
        self._drawings = self._drawings[-24:]
        self.update_visibility()
        self.update()

    # --------------------------------------------------------- Coord mapping
    def _physical_to_local(self, px_x: float, px_y: float) -> QPointF:
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return QPointF(px_x, px_y)
        dpr = max(1.0, float(screen.devicePixelRatio()))
        geo = screen.geometry()
        return QPointF((px_x / dpr) - geo.x(), (px_y / dpr) - geo.y())

    def _frame_to_local(self, fx: float, fy: float, fw: int, fh: int) -> QPointF:
        w = max(1, self.width())
        h = max(1, self.height())
        return QPointF((fx / max(1, fw)) * w, (fy / max(1, fh)) * h)

    def _scale_xy(self, fw: int, fh: int) -> tuple[float, float]:
        return self.width() / max(1, fw), self.height() / max(1, fh)

    # ------------------------------------------------------------ Animation
    def _tick(self) -> None:
        now = time.monotonic()
        self._tick_phase = (self._tick_phase + 0.08) % (math.tau * 100.0)
        if self._notice_text and now > self._notice_until:
            self._notice_text = ""

        # Expire faded drawings
        before = len(self._drawings)
        self._drawings = [d for d in self._drawings if d.ttl_s is None or (now - d.created_at) < d.ttl_s]
        if before != len(self._drawings):
            self.update_visibility()

        dx = self._target.x() - self._pos.x()
        dy = self._target.y() - self._pos.y()
        if abs(dx) > 0.3 or abs(dy) > 0.3:
            self._pos = QPointF(self._pos.x() + dx * 0.24, self._pos.y() + dy * 0.24)
            if self._state_label == "Working":
                self._trail.append(QPointF(self._pos))
                self._trail = self._trail[-14:]
        elif self._trail:
            self._trail.pop(0)

        if self.isVisible():
            self.update()

    # --------------------------------------------------------------- Painting
    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        now = time.monotonic()

        for item in self._drawings:
            alpha = 1.0
            if item.ttl_s is not None:
                rem = item.ttl_s - (now - item.created_at)
                if rem < 1.0:
                    alpha = max(0.0, rem)
            try:
                self._paint_draw_item(painter, item, alpha)
            except Exception:
                continue

        if self._show_buddy:
            self._paint_companion(painter)

    def _paint_companion(self, painter: QPainter) -> None:
        color = QColor(STATE_COLORS.get(self._state_label, PALETTE["canopy"]))
        # Motion trail while working
        for i, pt in enumerate(self._trail):
            frac = (i + 1) / max(1, len(self._trail))
            c = QColor(color)
            c.setAlphaF(0.22 * frac)
            painter.setBrush(c)
            painter.setPen(Qt.PenStyle.NoPen)
            r = 4.0 + 5.0 * frac
            painter.drawEllipse(pt, r, r)

        # Listening voice rings
        if self._state_label == "Listening" or self._voice_level > 0.05:
            ring_r = 16.0 + 18.0 * self._voice_level + 3.0 * math.sin(self._tick_phase * 2.0)
            rc = QColor(PALETTE["sky"])
            rc.setAlphaF(0.35)
            painter.setPen(QPen(rc, 2.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(self._pos, ring_r, ring_r)

        # Thinking shimmer halo
        if self._state_label == "Thinking":
            halo_r = 17.0 + 3.5 * math.sin(self._tick_phase * 3.0)
            hc = QColor(color)
            hc.setAlphaF(0.28)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(hc)
            painter.drawEllipse(self._pos, halo_r, halo_r)

        # Companion core orb
        outer = QColor("#0B0E12")
        outer.setAlphaF(0.82)
        painter.setPen(QPen(color, 2.5))
        painter.setBrush(outer)
        painter.drawEllipse(self._pos, 11.0, 11.0)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawEllipse(self._pos, 5.0, 5.0)

        # Pill label next to orb when active or showing notice
        pill_text = self._notice_text or (
            self._state_label if self._state_label not in {"Idle", "Ready"} else ""
        )
        if pill_text:
            font = QFont("Segoe UI", 9, QFont.Weight.DemiBold)
            painter.setFont(font)
            fm = painter.fontMetrics()
            tw = fm.horizontalAdvance(pill_text)
            th = fm.height()
            rect = QRectF(self._pos.x() + 16.0, self._pos.y() - th / 2 - 4.0, tw + 18.0, th + 8.0)
            bg = QColor("#111418")
            bg.setAlphaF(0.9)
            painter.setPen(QPen(color, 1.2))
            painter.setBrush(bg)
            painter.drawRoundedRect(rect, 8.0, 8.0)
            painter.setPen(QColor("#F3F5F8"))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, pill_text)

    def _paint_draw_item(self, painter: QPainter, item: DrawItem, alpha: float) -> None:
        a = item.args
        sx, sy = self._scale_xy(item.frame_w, item.frame_h)
        color = _parse_color(a.get("color"))
        color.setAlphaF(color.alphaF() * alpha)
        width = float(a.get("width", 3.0) or 3.0)
        pen = QPen(color, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        v = item.verb
        if v in {"box", "highlight"}:
            rect = QRectF(a["x"] * sx, a["y"] * sy, a["w"] * sx, a["h"] * sy)
            fill = QColor(color)
            fill.setAlphaF(0.14 * alpha)
            painter.setBrush(fill)
            painter.drawRoundedRect(rect, 6.0, 6.0)
            self._paint_tag(painter, rect.topLeft(), str(a.get("label", "")), color, alpha)
        elif v == "circle":
            if "r" in a:
                cx, cy, r = a["x"] * sx, a["y"] * sy, a["r"] * ((sx + sy) * 0.5)
                painter.drawEllipse(QPointF(cx, cy), r, r)
                self._paint_tag(painter, QPointF(cx - r, cy - r - 24), str(a.get("label", "")), color, alpha)
            else:
                x, y = a.get("x", 0) * sx, a.get("y", 0) * sy
                w = max(4.0, a.get("w", 28) * sx)
                h = max(4.0, a.get("h", 28) * sy)
                painter.drawEllipse(QRectF(x, y, w, h))
                self._paint_tag(painter, QPointF(x, y - 24), str(a.get("label", "")), color, alpha)
        elif v == "ellipse":
            rect = QRectF(a["x"] * sx, a["y"] * sy, a["w"] * sx, a["h"] * sy)
            painter.drawEllipse(rect)
            self._paint_tag(painter, rect.topLeft(), str(a.get("label", "")), color, alpha)
        elif v in {"line", "arrow"}:
            p1 = QPointF(a["x1"] * sx, a["y1"] * sy)
            p2 = QPointF(a["x2"] * sx, a["y2"] * sy)
            painter.drawLine(p1, p2)
            if v == "arrow":
                angle = math.atan2(p2.y() - p1.y(), p2.x() - p1.x())
                head = 13.0
                a1 = QPointF(p2.x() - head * math.cos(angle - 0.45), p2.y() - head * math.sin(angle - 0.45))
                a2 = QPointF(p2.x() - head * math.cos(angle + 0.45), p2.y() - head * math.sin(angle + 0.45))
                painter.drawLine(p2, a1)
                painter.drawLine(p2, a2)
            self._paint_tag(painter, p1, str(a.get("label", "")), color, alpha)
        elif v in {"stroke", "pen", "marker"}:
            pts = a.get("points")
            if not pts and "moves" in a:
                cur_x, cur_y = float(a["x"]), float(a["y"])
                pts = [(cur_x, cur_y)]
                for dx, dy in a["moves"]:
                    cur_x += dx
                    cur_y += dy
                    pts.append((cur_x, cur_y))
            if pts and len(pts) >= 2:
                if v == "marker":
                    mc = QColor(color)
                    mc.setAlphaF(0.35 * alpha)
                    painter.setPen(QPen(mc, max(12.0, width * 3.0), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                path = QPainterPath(QPointF(pts[0][0] * sx, pts[0][1] * sy))
                for px, py in pts[1:]:
                    path.lineTo(px * sx, py * sy)
                painter.drawPath(path)
        elif v == "step":
            pt = QPointF(a["x"] * sx, a["y"] * sy)
            painter.setBrush(color)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(pt, 13.0, 13.0)
            painter.setPen(QColor("#0B0E12"))
            painter.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
            painter.drawText(QRectF(pt.x() - 13, pt.y() - 13, 26, 26), Qt.AlignmentFlag.AlignCenter, str(a.get("n", 1)))
            self._paint_tag(painter, QPointF(pt.x() + 18, pt.y() - 10), str(a.get("label", "")), color, alpha)
        elif v in {"label", "text", "card", "point_at"}:
            pt = QPointF(a["x"] * sx, a["y"] * sy)
            if v == "point_at":
                painter.setBrush(QColor(color))
                painter.drawEllipse(pt, 7.0, 7.0)
            text = str(a.get("text") or a.get("label") or "")
            if text:
                self._paint_tag(painter, QPointF(pt.x() + 10, pt.y() - 12), text, color, alpha)

    def _paint_tag(self, painter: QPainter, pos: QPointF, text: str, color: QColor, alpha: float) -> None:
        if not text:
            return
        painter.setFont(QFont("Segoe UI", 9, QFont.Weight.Medium))
        fm = painter.fontMetrics()
        lines = text.splitlines()[:4]
        w = max(fm.horizontalAdvance(ln) for ln in lines) + 18
        h = fm.height() * len(lines) + 10
        rect = QRectF(max(8.0, pos.x()), max(8.0, pos.y()), min(420.0, w), h)
        bg = QColor("#111418")
        bg.setAlphaF(0.88 * alpha)
        painter.setPen(QPen(color, 1.2))
        painter.setBrush(bg)
        painter.drawRoundedRect(rect, 7.0, 7.0)
        tc = QColor("#F3F5F8")
        tc.setAlphaF(alpha)
        painter.setPen(tc)
        painter.drawText(rect.adjusted(8, 4, -8, -4), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, "\n".join(lines))


class ConfirmPillWindow(QWidget):
    """Interactive floating confirmation countdown pill (Cancel / Now)."""

    replied = Signal(str, bool)  # confirm_id, approved

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFixedWidth(390)
        self._confirm_id = ""
        self._total_s = 10.0
        self._remaining_s = 0.0

        self.setStyleSheet(
            f"""
            QWidget#ConfirmRoot {{
                background-color: {PALETTE['surface']};
                border: 2px solid {PALETTE['hold']};
                border-radius: 12px;
            }}
            """
        )
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        card = QWidget(self)
        card.setObjectName("ConfirmRoot")
        root.addWidget(card)

        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)

        self._title = QLabel("Confirm action", card)
        self._title.setStyleSheet(f"color: {PALETTE['hold']}; font-weight: 600; font-size: 12px;")
        layout.addWidget(self._title)

        self._summary = QLabel("", card)
        self._summary.setWordWrap(True)
        self._summary.setStyleSheet(f"color: {PALETTE['ink']}; font-size: 13px;")
        layout.addWidget(self._summary)

        self._bar = QProgressBar(card)
        self._bar.setTextVisible(False)
        self._bar.setFixedHeight(5)
        self._bar.setStyleSheet(
            f"""
            QProgressBar {{ background: {PALETTE['surface_alt']}; border-radius: 2px; border: none; }}
            QProgressBar::chunk {{ background: {PALETTE['hold']}; border-radius: 2px; }}
            """
        )
        layout.addWidget(self._bar)

        row = QHBoxLayout()
        self._timer_lbl = QLabel("", card)
        self._timer_lbl.setStyleSheet(f"color: {PALETTE['ink2']}; font-size: 12px;")
        row.addWidget(self._timer_lbl)
        row.addStretch()

        cancel_btn = QPushButton("Cancel", card)
        cancel_btn.clicked.connect(lambda: self._finish(False))
        row.addWidget(cancel_btn)

        now_btn = QPushButton("Now", card)
        now_btn.setObjectName("PrimaryBtn")
        now_btn.clicked.connect(lambda: self._finish(True))
        row.addWidget(now_btn)
        layout.addLayout(row)

        self._timer = QTimer(self)
        self._timer.setInterval(100)
        self._timer.timeout.connect(self._tick)

    def ask(self, confirm_id: str, summary: str, countdown_s: float) -> None:
        self._confirm_id = confirm_id
        self._total_s = max(1.0, float(countdown_s))
        self._remaining_s = self._total_s
        self._summary.setText(summary)
        self._bar.setMaximum(100)
        self._bar.setValue(100)
        self._timer_lbl.setText(f"Denies automatically in {int(math.ceil(self._remaining_s))} s")
        self.adjustSize()

        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            x = avail.center().x() - self.width() // 2
            y = avail.bottom() - self.height() - 42
            self.move(x, y)
        self.show()
        exclude_from_capture(self)
        if sys.platform == "win32":
            self._apply_no_activate()
        self._timer.start()

    def _apply_no_activate(self) -> None:
        """Keep Windows focus in the target app/Start Menu even when clicking Now/Cancel."""
        try:
            hwnd = int(self.winId())
            if not hwnd:
                return
            user32 = ctypes.windll.user32
            gwl_exstyle = -20
            ws_ex_noactivate = 0x08000000
            ex = user32.GetWindowLongW(hwnd, gwl_exstyle)
            if not (ex & ws_ex_noactivate):
                user32.SetWindowLongW(hwnd, gwl_exstyle, ex | ws_ex_noactivate)
        except Exception:
            pass

    def dismiss(self) -> None:
        self._timer.stop()
        self._confirm_id = ""
        self.hide()

    def _tick(self) -> None:
        self._remaining_s -= 0.1
        if self._remaining_s <= 0:
            self._finish(False)
            return
        pct = max(0, min(100, int((self._remaining_s / self._total_s) * 100)))
        self._bar.setValue(pct)
        self._timer_lbl.setText(f"Denies automatically in {int(math.ceil(self._remaining_s))} s")

    def _finish(self, approved: bool) -> None:
        cid = self._confirm_id
        self.dismiss()
        if cid:
            self.replied.emit(cid, approved)
