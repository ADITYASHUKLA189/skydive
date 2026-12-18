"""Main Windows tray application orchestrator for Freefall."""

from __future__ import annotations

import base64
import ctypes
import sys
import time
from typing import Any

from PySide6.QtCore import QAbstractNativeEventFilter, QObject, Qt, QTimer
from PySide6.QtGui import QAction, QColor, QGuiApplication, QIcon, QImage, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from .._win32 import ensure_dpi_aware
from ..capture.displays_win import cursor_position
from .brain_client import BrainClient, TaskItem, TaskStep
from .history import HistoryWindow
from .onboarding import OnboardingWindow
from .overlay import ConfirmPillWindow, OverlayWindow
from .popover import PopoverWindow
from .prefs import WindowsAppPrefs
from .settings import SettingsWindow
from .theme import BASE_QSS, PALETTE

WM_HOTKEY = 0x0312
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
VK_SPACE = 0x20
HOTKEY_ID = 0xFF01


class _WinHotkeyFilter(QAbstractNativeEventFilter):
    """Receives WM_HOTKEY on Windows without blocking normal typing."""

    def __init__(self, on_trigger) -> None:
        super().__init__()
        self._on_trigger = on_trigger

    def nativeEventFilter(self, event_type, message):
        if sys.platform == "win32" and event_type == b"windows_generic_MSG":
            try:
                from ctypes import wintypes

                msg = wintypes.MSG.from_address(int(message))
                if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
                    self._on_trigger()
                    return True, 0
            except Exception:
                pass
        return False, 0


def _make_tray_icon(color_hex: str) -> QIcon:
    pix = QPixmap(32, 32)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setBrush(QColor("#111418"))
    p.setPen(QColor(color_hex))
    p.drawRoundedRect(2, 2, 28, 28, 9, 9)
    p.setBrush(QColor(color_hex))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(9, 9, 14, 14)
    p.end()
    return QIcon(pix)


class FreefallWindowsApp(QObject):
    """Coordinates tray icon, popover, companion overlay, onboarding, settings, and brain."""

    def __init__(self, qt_app: QApplication, *, force_onboarding: bool = False) -> None:
        super().__init__(qt_app)
        self.qt_app = qt_app
        self.prefs = WindowsAppPrefs.load()
        self.client = BrainClient(self.prefs, self)

        self.overlay = OverlayWindow()
        self.confirm_pill = ConfirmPillWindow()
        self.popover = PopoverWindow(self.prefs, self.client)
        self.settings = SettingsWindow(self.prefs)
        self.history = HistoryWindow()
        self.onboarding = OnboardingWindow(self.prefs)

        self._tasks: dict[str, TaskItem] = {}
        self._task_order: list[str] = []
        self._active_task_id: str | None = None
        self._last_frame_size = (1280, 720)
        self._hotkey_registered = False
        self._hotkey_filter: _WinHotkeyFilter | None = None

        self._setup_tray()
        self._wire_signals()
        self._register_hotkey()

        self.overlay.configure(
            show_buddy=self.prefs.show_buddy,
            follow_cursor=self.prefs.follow_cursor,
            drawing_on=self.prefs.drawing_on,
        )

        self._cursor_timer = QTimer(self)
        self._cursor_timer.setInterval(50)
        self._cursor_timer.timeout.connect(self._poll_cursor)
        self._cursor_timer.start()

        qt_app.aboutToQuit.connect(self._cleanup)

        if force_onboarding or not self.prefs.onboarded:
            self.onboarding.show()
            self.onboarding.raise_()
        else:
            self.popover.show_anchored()

        if self.prefs.disclosure_accepted:
            self.client.start()

    def _setup_tray(self) -> None:
        self.tray = QSystemTrayIcon(_make_tray_icon(PALETTE["ink3"]), self.qt_app)
        self.tray.setToolTip("Freefall")
        menu = QMenu()

        open_act = QAction("Open Freefall", menu)
        open_act.triggered.connect(self.toggle_popover)
        menu.addAction(open_act)

        stop_act = QAction("Stop Current Task", menu)
        stop_act.triggered.connect(self.client.stop_task)
        menu.addAction(stop_act)

        clear_act = QAction("Clear Drawings", menu)
        clear_act.triggered.connect(self._clear_drawings)
        menu.addAction(clear_act)

        menu.addSeparator()

        hist_act = QAction("History...", menu)
        hist_act.triggered.connect(self._show_history)
        menu.addAction(hist_act)

        cfg_act = QAction("Settings...", menu)
        cfg_act.triggered.connect(lambda: self.settings.show_tab("General"))
        menu.addAction(cfg_act)

        ob_act = QAction("Run Setup...", menu)
        ob_act.triggered.connect(self._show_onboarding)
        menu.addAction(ob_act)

        menu.addSeparator()

        quit_act = QAction("Quit Freefall", menu)
        quit_act.triggered.connect(self.qt_app.quit)
        menu.addAction(quit_act)

        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()

    def _wire_signals(self) -> None:
        # Popover
        self.popover.open_settings.connect(self.settings.show_tab)
        self.popover.open_history.connect(self._show_history)
        self.popover.open_onboarding.connect(self._show_onboarding)
        self.popover.clear_drawings_button.clicked.connect(self._clear_drawings)
        self.popover.mode_changed.connect(self._on_mode_changed)

        # Onboarding
        self.onboarding.disclosure_accepted.connect(self._on_disclosure_accepted)
        self.onboarding.practice_requested.connect(self._on_practice_requested)
        self.onboarding.finished.connect(self._on_onboarding_finished)

        # Settings
        self.settings.prefs_applied.connect(self._on_settings_applied)
        self.settings.memory_updated.connect(self.client.send_memory)
        self.settings.run_onboarding_requested.connect(self._show_onboarding)

        # History
        self.history.replay_requested.connect(self._on_replay_requested)

        # Confirm pill
        self.confirm_pill.replied.connect(self.client.send_confirm_reply)

        # BrainClient
        self.client.status_changed.connect(self._on_conn_status)
        self.client.label_changed.connect(self._on_label_changed)
        self.client.task_updated.connect(self._on_task_updated)
        self.client.step_started.connect(self._on_step_started)
        self.client.step_finished.connect(self._on_step_finished)
        self.client.clock_reported.connect(self._on_clock_reported)
        self.client.say_received.connect(self._on_say)
        self.client.answer_received.connect(self.popover.show_answer)
        self.client.error_received.connect(self._on_error)
        self.client.confirm_requested.connect(self.confirm_pill.ask)
        self.client.safety_target.connect(self._on_safety_target)
        self.client.draw_command.connect(self.overlay.add_draw_command)
        self.client.ink_draw.connect(self._on_ink_draw)
        self.client.copy_image_requested.connect(self._on_copy_image)
        self.client.recording_changed.connect(self.popover.set_recording)
        self.client.continuous_changed.connect(self.popover.set_continuous_state)
        self.client.live_state_changed.connect(self._on_live_state)
        self.client.live_transcript.connect(self._on_live_transcript)
        self.client.voice_level.connect(self._on_voice_level)
        self.client.frame_size_changed.connect(self._on_frame_size)

    # ------------------------------------------------------------- Hotkeys / Tray
    def _register_hotkey(self) -> None:
        if sys.platform != "win32":
            return
        try:
            ok = ctypes.windll.user32.RegisterHotKey(None, HOTKEY_ID, MOD_CONTROL | MOD_SHIFT, VK_SPACE)
            if ok:
                self._hotkey_registered = True
                self._hotkey_filter = _WinHotkeyFilter(self.toggle_popover)
                self.qt_app.installNativeEventFilter(self._hotkey_filter)
        except Exception:
            pass

    def _cleanup(self) -> None:
        if self._hotkey_registered and sys.platform == "win32":
            try:
                ctypes.windll.user32.UnregisterHotKey(None, HOTKEY_ID)
            except Exception:
                pass
        self.client.stop()
        self.tray.hide()

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in {
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        }:
            self.toggle_popover()

    def toggle_popover(self) -> None:
        if self.popover.isVisible():
            self.popover.hide()
        else:
            self.popover.show_anchored()

    def _poll_cursor(self) -> None:
        if not self.prefs.show_buddy or not self.prefs.follow_cursor:
            return
        try:
            x, y = cursor_position()
            self.overlay.set_cursor_pos_global(x, y)
        except Exception:
            pass

    # ---------------------------------------------------------------- Handlers
    def _clear_drawings(self) -> None:
        self.overlay.clear_drawings()
        self.client.send_draw_event("cleared", by="user")

    def _show_history(self) -> None:
        self.history.set_tasks([self._tasks[tid] for tid in self._task_order if tid in self._tasks])
        self.history.show()
        self.history.raise_()
        self.history.activateWindow()

    def _show_onboarding(self) -> None:
        self.onboarding.show()
        self.onboarding.raise_()
        self.onboarding.activateWindow()

    def _on_mode_changed(self, _mode: str) -> None:
        self.client.update_prefs(self.prefs, restart_brain=False, reconnect=True)

    def _on_disclosure_accepted(self) -> None:
        self.popover.refresh_from_prefs()
        self.client.update_prefs(self.prefs, restart_brain=True, reconnect=True)

    def _on_practice_requested(self) -> None:
        self.prefs.mode = "dry-run"
        self.prefs.save()
        self.popover.refresh_from_prefs()
        self.popover.show_anchored()
        self.client.send_task("show me a dry run")

    def _on_onboarding_finished(self) -> None:
        self.popover.refresh_from_prefs()
        self.popover.show_anchored()

    def _on_settings_applied(self, restart_brain: bool, reconnect: bool) -> None:
        self.overlay.configure(
            show_buddy=self.prefs.show_buddy,
            follow_cursor=self.prefs.follow_cursor,
            drawing_on=self.prefs.drawing_on,
        )
        self.popover.refresh_from_prefs()
        if self.prefs.disclosure_accepted:
            self.client.update_prefs(self.prefs, restart_brain=restart_brain, reconnect=reconnect)

    def _on_replay_requested(self, title: str) -> None:
        if self.prefs.mode == "guide" or (self.prefs.mode == "drive" and not self.prefs.drive_consent):
            self.prefs.mode = "dry-run"
            self.prefs.save()
        self.popover.refresh_from_prefs()
        self.client.update_prefs(self.prefs, restart_brain=False, reconnect=True)
        QTimer.singleShot(350, lambda: self.client.send_task(title, replay=True))
        self.popover.show_anchored()

    def _on_conn_status(self, state: str, note: str) -> None:
        self.popover.set_connection_status(state, note)
        color = {
            "connected": PALETTE["canopy"],
            "connecting": PALETTE["hold"],
            "unreachable": PALETTE["cutaway"],
        }.get(state, PALETTE["ink3"])
        self.tray.setIcon(_make_tray_icon(color))
        if state == "connected":
            if self.prefs.live_auto_start and self.client.voice_available():
                if not self.client._live_on:
                    self.client.start_live()
            elif self.prefs.continuous_voice and self.client.voice_available():
                self.client.start_continuous_voice()

    def _on_label_changed(self, label: str) -> None:
        self.popover.set_activity_label(label)
        self.overlay.set_state_label(label)
        color = {
            "Thinking": PALETTE["thinking"],
            "Working": PALETTE["canopy_hi"],
            "Waiting for you": PALETTE["hold"],
            "Paused": PALETTE["hold"],
        }.get(label, PALETTE["canopy"])
        self.tray.setIcon(_make_tray_icon(color))

    def _on_task_updated(self, data: dict[str, Any]) -> None:
        tid = str(data.get("task_id", ""))
        if not tid:
            return
        notes_raw = data.get("notes") or []
        notes = [str(n) for n in notes_raw] if isinstance(notes_raw, list) else [str(notes_raw)]
        state = str(data.get("state", "active"))
        existing = self._tasks.get(tid)
        if existing is None:
            item = TaskItem(
                task_id=tid,
                title=str(data.get("title", "")),
                state=state,
                notes=notes,
                origin=str(data.get("origin", "user")),
                mode=self.prefs.mode,
            )
            self._tasks[tid] = item
            self._task_order.insert(0, tid)
        else:
            existing.state = state
            existing.notes = notes
            if state in {"done", "stopped"} and existing.ended_at is None:
                existing.ended_at = time.time()
            item = existing

        if state == "active":
            self._active_task_id = tid
        self.popover.set_task(item)
        if self.history.isVisible():
            self.history.set_tasks([self._tasks[k] for k in self._task_order if k in self._tasks])

    def _on_step_started(self, cmd_id: str, line: str, _mode: str) -> None:
        if not self._active_task_id or self._active_task_id not in self._tasks:
            return
        task = self._tasks[self._active_task_id]
        step = next((s for s in task.steps if s.cmd_id == cmd_id), None)
        if step is None:
            task.steps.append(TaskStep(cmd_id=cmd_id, line=line, status="running"))
        else:
            step.status = "running"
        self.popover.set_task(task)

    def _on_step_finished(self, cmd_id: str, status: str, detail: str) -> None:
        if not self._active_task_id or self._active_task_id not in self._tasks:
            return
        task = self._tasks[self._active_task_id]
        step = next((s for s in task.steps if s.cmd_id == cmd_id), None)
        if step is not None:
            step.status = status
            step.detail = detail
            self.popover.set_task(task)

    def _on_frame_size(self, w: int, h: int) -> None:
        self._last_frame_size = (w, h)

    def _on_clock_reported(self, data: dict[str, Any]) -> None:
        cmd_id = str(data.get("cmd_id", ""))
        for tid in self._task_order:
            task = self._tasks[tid]
            step = next((s for s in task.steps if s.cmd_id == cmd_id), None)
            if step is not None:
                step.clocks = {k: data.get(k) for k in ("obs", "net", "inf", "line", "disp", "app", "fb")}
                if self.history.isVisible():
                    self.history.set_tasks([self._tasks[k] for k in self._task_order if k in self._tasks])
                break

    def _on_say(self, text: str) -> None:
        self.popover.show_answer(text)
        self.overlay.set_state_label("Working", notice=text, ttl_s=3.5)

    def _on_error(self, code: str, message: str) -> None:
        self.popover.show_error(code, message)
        self.overlay.set_state_label("Error", notice=message, ttl_s=3.5)
        self.confirm_pill.dismiss()

    def _on_safety_target(self, _cmd_id: str, target: dict[str, Any], withdrawn: bool) -> None:
        if withdrawn or not target:
            self.overlay.release_target()
            return
        fw, fh = self._last_frame_size
        self.overlay.move_to_frame_point(float(target.get("x", 0)), float(target.get("y", 0)), fw, fh)

    def _on_ink_draw(self, payload: dict[str, Any]) -> None:
        fw, fh = self._last_frame_size
        self.overlay.add_ink_draw(payload, frame_w=fw, frame_h=fh)

    def _on_copy_image(self, png_b64: str) -> None:
        try:
            raw = base64.b64decode(png_b64)
            img = QImage.fromData(raw, "PNG")
            if not img.isNull():
                QGuiApplication.clipboard().setImage(img)
        except Exception:
            pass

    def _on_voice_level(self, level: float) -> None:
        self.popover.set_voice_level(level)
        self.overlay.set_voice_level(level)

    def _retry_live_if_wanted(self) -> None:
        if self.prefs.live_auto_start and not self.client._live_on and self.client._ws is not None:
            self.client.start_live()

    def _on_live_state(self, on: bool, provider: str, error: str) -> None:
        self.popover.set_live_state(on, provider, error)
        if on:
            self.overlay.set_state_label("Listening", notice="Live mode on", ttl_s=2.0)
        elif error:
            self.overlay.set_state_label("Error", notice=error, ttl_s=3.5)
            if self.prefs.live_auto_start and "closed" in error.lower():
                QTimer.singleShot(1500, self._retry_live_if_wanted)

    def _on_live_transcript(self, role: str, text: str, final: bool) -> None:
        self.popover.set_live_transcript(role, text, final)
        if role == "user" and text.strip():
            self.overlay.set_state_label("Listening", notice=text.strip(), ttl_s=2.5)


def _acquire_single_instance() -> int | None:
    """Prevent two tray instances from fighting over the brain port."""
    if sys.platform != "win32":
        return 1
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.CreateMutexW(None, False, "Local\\FreefallWindowsApp")
        if not handle:
            return 1
        if kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
            kernel32.CloseHandle(handle)
            return None
        return int(handle)
    except Exception:
        return 1


def run_app(*, force_onboarding: bool = False) -> int:
    ensure_dpi_aware()
    mutex = _acquire_single_instance()
    if mutex is None:
        return 0
    qt_app = QApplication(sys.argv)
    qt_app.setApplicationName("Freefall")
    qt_app.setQuitOnLastWindowClosed(False)
    qt_app.setStyleSheet(BASE_QSS)

    _controller = FreefallWindowsApp(qt_app, force_onboarding=force_onboarding)
    try:
        return int(qt_app.exec())
    finally:
        if sys.platform == "win32" and isinstance(mutex, int) and mutex > 1:
            try:
                ctypes.windll.kernel32.CloseHandle(mutex)
            except Exception:
                pass
