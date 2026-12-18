"""Floating taskbar popover for Freefall on Windows."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from .brain_client import BrainClient, TaskItem, TaskStep
from .prefs import WindowsAppPrefs, is_local_provider, provider_display_name, provider_key_env
from . import win_cred
from .theme import PALETTE, exclude_from_capture


class PopoverWindow(QWidget):
    """Compact 380px floating command popover anchored near the system tray."""

    open_settings = Signal(str)  # tab name
    open_history = Signal()
    open_onboarding = Signal()
    mode_changed = Signal(str)

    def __init__(self, prefs: WindowsAppPrefs, client: BrainClient, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.prefs = prefs
        self.client = client
        self._conn_state = "off"
        self._conn_note = ""
        self._activity_label = "Ready"
        self._current_task: TaskItem | None = None
        self._recording = False
        self._continuous_on = False
        self._live_on = False

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setFixedWidth(388)
        self.setMaximumHeight(640)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        self._shell = QFrame(self)
        self._shell.setObjectName("PopoverShell")
        self._shell.setStyleSheet(
            f"""
            QFrame#PopoverShell {{
                background-color: {PALETTE['bg']};
                border: 1px solid {PALETTE['border']};
                border-radius: 12px;
            }}
            """
        )
        outer.addWidget(self._shell)

        root = QVBoxLayout(self._shell)
        root.setContentsMargins(14, 12, 14, 10)
        root.setSpacing(10)

        # Header
        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        self._dot = QLabel("●", self._shell)
        self._dot.setStyleSheet(f"color: {PALETTE['ink3']}; font-size: 11px;")
        hdr.addWidget(self._dot)

        title = QLabel("Freefall", self._shell)
        title.setStyleSheet("font-size: 15px; font-weight: 700;")
        hdr.addWidget(title)

        self._status_lbl = QLabel("Not connected", self._shell)
        self._status_lbl.setStyleSheet(f"color: {PALETTE['ink2']}; font-size: 12px;")
        hdr.addWidget(self._status_lbl)
        hdr.addStretch()

        hist_btn = QPushButton("History", self._shell)
        hist_btn.setObjectName("GhostBtn")
        hist_btn.clicked.connect(self.open_history.emit)
        hdr.addWidget(hist_btn)

        cfg_btn = QPushButton("Settings", self._shell)
        cfg_btn.setObjectName("GhostBtn")
        cfg_btn.clicked.connect(lambda: self._emit_settings_tab("General"))
        hdr.addWidget(cfg_btn)

        hide_btn = QPushButton("✕", self._shell)
        hide_btn.setObjectName("GhostBtn")
        hide_btn.setFixedWidth(26)
        hide_btn.clicked.connect(self.hide)
        hdr.addWidget(hide_btn)
        root.addLayout(hdr)

        # Disclosure / connection / model notice banner
        self._banner = QFrame(self._shell)
        self._banner.setObjectName("SunkenCard")
        b_lay = QHBoxLayout(self._banner)
        b_lay.setContentsMargins(10, 8, 10, 8)
        b_lay.setSpacing(8)
        self._banner_lbl = QLabel("", self._banner)
        self._banner_lbl.setWordWrap(True)
        self._banner_lbl.setStyleSheet(f"color: {PALETTE['ink2']}; font-size: 12px;")
        b_lay.addWidget(self._banner_lbl, 1)
        self._banner_btn = QPushButton("Fix", self._banner)
        self._banner_btn.clicked.connect(self._on_banner_action)
        b_lay.addWidget(self._banner_btn)
        self._banner_action = "retry"
        root.addWidget(self._banner)

        # Provider / screen sharing summary line
        self._share_lbl = QLabel("", self._shell)
        self._share_lbl.setStyleSheet(f"color: {PALETTE['ink3']}; font-size: 11px;")
        root.addWidget(self._share_lbl)

        # Ask row
        ask_row = QHBoxLayout()
        ask_row.setSpacing(6)
        self._ask_edit = QLineEdit(self._shell)
        self._ask_edit.setPlaceholderText("Ask Freefall to do something on screen...")
        self._ask_edit.returnPressed.connect(self._on_submit)
        ask_row.addWidget(self._ask_edit, 1)

        self._mic_btn = QPushButton("Mic", self._shell)
        self._mic_btn.setToolTip("Click to start/stop voice input")
        self._mic_btn.clicked.connect(self._toggle_mic)
        ask_row.addWidget(self._mic_btn)

        self._send_btn = QPushButton("Run", self._shell)
        self._send_btn.setObjectName("PrimaryBtn")
        self._send_btn.clicked.connect(self._on_submit_or_stop)
        ask_row.addWidget(self._send_btn)
        root.addLayout(ask_row)

        self._voice_bar = QProgressBar(self._shell)
        self._voice_bar.setTextVisible(False)
        self._voice_bar.setFixedHeight(3)
        self._voice_bar.setMaximum(100)
        self._voice_bar.hide()
        root.addWidget(self._voice_bar)

        # Continuous voice & Live mode bar
        voice_row = QHBoxLayout()
        voice_row.setSpacing(6)
        self._live_btn = QPushButton("Live (Realtime)", self._shell)
        self._live_btn.setToolTip("Always-on realtime voice + screen mode (acts rapidly while you talk)")
        self._live_btn.setCheckable(True)
        self._live_btn.clicked.connect(self._toggle_live)
        voice_row.addWidget(self._live_btn, 1)

        self._cont_btn = QPushButton("Hands-Free (VAD)", self._shell)
        self._cont_btn.setToolTip("Continuously listen and run each spoken command automatically")
        self._cont_btn.setCheckable(True)
        self._cont_btn.clicked.connect(self._toggle_continuous)
        voice_row.addWidget(self._cont_btn, 1)
        root.addLayout(voice_row)

        self._live_lbl = QLabel("", self._shell)
        self._live_lbl.setWordWrap(True)
        self._live_lbl.setStyleSheet(f"color: {PALETTE['sky']}; font-size: 11px;")
        self._live_lbl.hide()
        root.addWidget(self._live_lbl)

        self._hint_lbl = QLabel("", self._shell)
        self._hint_lbl.setStyleSheet(f"color: {PALETTE['ink3']}; font-size: 11px;")
        root.addWidget(self._hint_lbl)

        # Mode switcher
        mode_card = QFrame(self._shell)
        mode_card.setObjectName("SunkenCard")
        m_lay = QHBoxLayout(mode_card)
        m_lay.setContentsMargins(4, 4, 4, 4)
        m_lay.setSpacing(4)
        self._mode_btns: dict[str, QPushButton] = {}
        for key, label in [("dry-run", "Dry-run"), ("drive", "Drive"), ("guide", "Guide")]:
            btn = QPushButton(label, mode_card)
            btn.setObjectName("SegBtn")
            btn.setCheckable(True)
            btn.clicked.connect(lambda _checked=False, m=key: self._select_mode(m))
            m_lay.addWidget(btn, 1)
            self._mode_btns[key] = btn
        root.addWidget(mode_card)

        # Scrollable activity body (Answer + Current Task + Recent)
        scroll = QScrollArea(self._shell)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget(scroll)
        self._body_lay = QVBoxLayout(body)
        self._body_lay.setContentsMargins(0, 0, 0, 0)
        self._body_lay.setSpacing(8)
        scroll.setWidget(body)
        root.addWidget(scroll, 1)

        # Answer card
        self._answer_card = QFrame(body)
        self._answer_card.setObjectName("Card")
        a_lay = QVBoxLayout(self._answer_card)
        a_lay.setContentsMargins(10, 8, 10, 8)
        a_lay.setSpacing(6)
        a_hdr = QHBoxLayout()
        a_title = QLabel("Reply", self._answer_card)
        a_title.setStyleSheet(f"color: {PALETTE['sky']}; font-weight: 600; font-size: 12px;")
        a_hdr.addWidget(a_title)
        a_hdr.addStretch()
        copy_btn = QPushButton("Copy", self._answer_card)
        copy_btn.setObjectName("GhostBtn")
        copy_btn.clicked.connect(self._copy_answer)
        a_hdr.addWidget(copy_btn)
        ins_btn = QPushButton("Insert", self._answer_card)
        ins_btn.setObjectName("GhostBtn")
        ins_btn.clicked.connect(self._insert_answer)
        a_hdr.addWidget(ins_btn)
        a_lay.addLayout(a_hdr)
        self._answer_lbl = QLabel("", self._answer_card)
        self._answer_lbl.setWordWrap(True)
        self._answer_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        a_lay.addWidget(self._answer_lbl)
        self._answer_card.hide()
        self._body_lay.addWidget(self._answer_card)

        # Current task card
        self._task_card = QFrame(body)
        self._task_card.setObjectName("Card")
        t_lay = QVBoxLayout(self._task_card)
        t_lay.setContentsMargins(10, 8, 10, 8)
        t_lay.setSpacing(6)
        self._task_title = QLabel("", self._task_card)
        self._task_title.setWordWrap(True)
        self._task_title.setStyleSheet("font-weight: 600;")
        t_lay.addWidget(self._task_title)
        self._task_meta = QLabel("", self._task_card)
        self._task_meta.setStyleSheet(f"color: {PALETTE['ink2']}; font-size: 11px;")
        t_lay.addWidget(self._task_meta)
        self._steps_list = QListWidget(self._task_card)
        self._steps_list.setMaximumHeight(160)
        t_lay.addWidget(self._steps_list)
        self._task_card.hide()
        self._body_lay.addWidget(self._task_card)

        # Recent prompts
        rec_lbl = QLabel("Recent", body)
        rec_lbl.setStyleSheet(f"color: {PALETTE['ink3']}; font-size: 11px; font-weight: 600;")
        self._body_lay.addWidget(rec_lbl)
        self._recent_list = QListWidget(body)
        self._recent_list.setMaximumHeight(135)
        self._recent_list.itemClicked.connect(self._on_recent_clicked)
        self._body_lay.addWidget(self._recent_list)
        self._body_lay.addStretch()

        # Footer
        ftr = QHBoxLayout()
        self._clear_draw_btn = QPushButton("Clear drawings", self._shell)
        self._clear_draw_btn.setObjectName("GhostBtn")
        ftr.addWidget(self._clear_draw_btn)
        ftr.addStretch()
        quit_btn = QPushButton("Quit", self._shell)
        quit_btn.setObjectName("GhostBtn")
        quit_btn.clicked.connect(QGuiApplication.instance().quit)
        ftr.addWidget(quit_btn)
        root.addLayout(ftr)

        self.refresh_from_prefs()

    @property
    def clear_drawings_button(self) -> QPushButton:
        return self._clear_draw_btn

    def refresh_from_prefs(self) -> None:
        for m, btn in self._mode_btns.items():
            btn.setChecked(self.prefs.mode == m)
        self._hint_lbl.setText(f"{self.prefs.hotkey_toggle.upper()} to toggle · Esc×2 stops everything")
        pname = provider_display_name(self.prefs.provider)
        if self._conn_state == "connected":
            self._share_lbl.setText(f"Screen → {pname} ({self.prefs.provider})")
        else:
            self._share_lbl.setText(f"Model: {self.prefs.provider}")
        self._refresh_banner()
        self._refresh_recent()
        voice_ok = self.client.voice_available()
        self._mic_btn.setEnabled(voice_ok and not self._live_on and not self._continuous_on)
        self._live_btn.setEnabled(voice_ok)
        self._cont_btn.setEnabled(voice_ok and not self._live_on)
        if not voice_ok:
            tip = "Install voice extra: pip install -e '.[voice]'"
            self._mic_btn.setToolTip(tip)
            self._live_btn.setToolTip(tip)
            self._cont_btn.setToolTip(tip)

    def _refresh_recent(self) -> None:
        self._recent_list.clear()
        if not self.prefs.recent_prompts:
            item = QListWidgetItem('Try: "show me a dry run"')
            item.setData(Qt.ItemDataRole.UserRole, "show me a dry run")
            self._recent_list.addItem(item)
            return
        for text in self.prefs.recent_prompts:
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, text)
            self._recent_list.addItem(item)

    def _refresh_banner(self) -> None:
        if not self.prefs.disclosure_accepted:
            self._banner_lbl.setText("Complete onboarding to allow screen capture and connect.")
            self._banner_btn.setText("Setup")
            self._banner_action = "onboarding"
            self._banner.show()
            return
        if self._conn_state in {"unreachable", "off"} and self._conn_note:
            self._banner_lbl.setText(self._conn_note)
            self._banner_btn.setText("Retry")
            self._banner_action = "retry"
            self._banner.show()
            return
        if self._conn_state == "connecting":
            self._banner_lbl.setText(self._conn_note or "Starting brain...")
            self._banner_btn.setText("Settings")
            self._banner_action = "models"
            self._banner.show()
            return
        req_env = provider_key_env(self.prefs.provider)
        if req_env and not win_cred.has_key(req_env) and not self._env_present(req_env):
            self._banner_lbl.setText(f"Missing {req_env} for {self.prefs.provider}.")
            self._banner_btn.setText("Add Key")
            self._banner_action = "models"
            self._banner.show()
            return
        if self.prefs.provider.startswith("fake:"):
            self._banner_lbl.setText("Demo model active (scripted dry-run only). Pick a real model in Settings.")
            self._banner_btn.setText("Models")
            self._banner_action = "models"
            self._banner.show()
            return
        if self.prefs.mode == "dry-run" and self.prefs.drive_consent:
            self._banner_lbl.setText("Dry-run mode active — Freefall won't click or type until you switch to Drive.")
            self._banner_btn.setText("Use Drive")
            self._banner_action = "drive"
            self._banner.show()
            return
        self._banner.hide()

    @staticmethod
    def _env_present(var: str) -> bool:
        import os

        return bool(os.environ.get(var))

    def _emit_settings_tab(self, tab: str) -> None:
        self.open_settings.emit(tab)

    def _on_banner_action(self) -> None:
        if self._banner_action == "onboarding":
            self.open_onboarding.emit()
        elif self._banner_action == "retry":
            self.client.restart_brain_and_reconnect()
        elif self._banner_action == "drive":
            self._select_mode("drive")
        else:
            self._emit_settings_tab("Models & Keys")

    def set_connection_status(self, state: str, note: str) -> None:
        self._conn_state = state
        self._conn_note = note
        self._update_header_status()
        self.refresh_from_prefs()

    def set_activity_label(self, label: str) -> None:
        self._activity_label = label or "Ready"
        busy = self._activity_label in {"Thinking", "Working", "Waiting for you"}
        self._send_btn.setText("Stop" if busy else "Run")
        self._send_btn.setObjectName("DangerBtn" if busy else "PrimaryBtn")
        self._send_btn.style().unpolish(self._send_btn)
        self._send_btn.style().polish(self._send_btn)
        self._update_header_status()

    def _update_header_status(self) -> None:
        if self._conn_state == "off":
            text, color = "Not connected", PALETTE["ink3"]
        elif self._conn_state == "connecting":
            text, color = "Connecting", PALETTE["hold"]
        elif self._conn_state == "unreachable":
            text, color = "Not reachable", PALETTE["cutaway"]
        else:
            text = "Ready" if self._activity_label in {"Idle", "Listening"} else self._activity_label
            color = {
                "Ready": PALETTE["canopy"],
                "Thinking": PALETTE["thinking"],
                "Working": PALETTE["canopy_hi"],
                "Waiting for you": PALETTE["hold"],
                "Paused": PALETTE["hold"],
            }.get(text, PALETTE["canopy"])
        self._status_lbl.setText(text)
        self._dot.setStyleSheet(f"color: {color}; font-size: 11px;")

    def show_answer(self, text: str) -> None:
        clean = text.strip()
        if not clean:
            return
        self._answer_lbl.setText(clean)
        self._answer_card.show()

    def show_error(self, code: str, message: str) -> None:
        self._task_card.show()
        self._task_meta.setText(f"Error ({code}): {message}")
        self._task_meta.setStyleSheet(f"color: {PALETTE['cutaway']}; font-size: 11px;")
        if code == "missing_key":
            self._refresh_banner()

    def set_task(self, task: TaskItem) -> None:
        self._current_task = task
        self._task_card.show()
        self._task_title.setText(task.title)
        notes = " · ".join(task.notes) if task.notes else task.state
        self._task_meta.setStyleSheet(f"color: {PALETTE['ink2']}; font-size: 11px;")
        self._task_meta.setText(f"{task.mode} · {task.state}" + (f" — {notes}" if notes != task.state else ""))
        self._render_steps(task.steps)

    def _render_steps(self, steps: list[TaskStep]) -> None:
        self._steps_list.clear()
        for s in steps:
            glyph = {"done": "✓", "error": "✕", "denied": "⊘", "running": "›"}.get(s.status, "•")
            suffix = f" ({s.detail})" if s.detail and s.status in {"error", "denied"} else ""
            self._steps_list.addItem(f"{glyph}  {s.line}{suffix}")
        if steps:
            self._steps_list.scrollToBottom()

    def set_recording(self, recording: bool) -> None:
        self._recording = recording
        if self._live_on or self._continuous_on:
            self._mic_btn.setText("Mic")
            self._mic_btn.setObjectName("")
        else:
            self._mic_btn.setText("Send Mic" if recording else "Mic")
            self._mic_btn.setObjectName("DangerBtn" if recording else "")
        self._mic_btn.style().unpolish(self._mic_btn)
        self._mic_btn.style().polish(self._mic_btn)
        self._voice_bar.setVisible(recording)

    def set_continuous_state(self, on: bool) -> None:
        self._continuous_on = on
        self._cont_btn.setChecked(on)
        self._cont_btn.setText("Hands-Free: ON" if on else "Hands-Free (VAD)")
        self._cont_btn.setObjectName("PrimaryBtn" if on else "")
        self._cont_btn.style().unpolish(self._cont_btn)
        self._cont_btn.style().polish(self._cont_btn)
        if on:
            self._live_lbl.setText("Listening continuously — speak anytime (say 'stop' to cancel).")
            self._live_lbl.show()
        elif not self._live_on:
            self._live_lbl.hide()
        self.refresh_from_prefs()

    def set_live_state(self, on: bool, provider: str, error: str) -> None:
        self._live_on = on
        self._live_btn.setChecked(on)
        self._live_btn.setText("Live: ON" if on else "Live (Realtime)")
        self._live_btn.setObjectName("PrimaryBtn" if on else "")
        self._live_btn.style().unpolish(self._live_btn)
        self._live_btn.style().polish(self._live_btn)
        if on:
            self._live_lbl.setText(f"Live connected ({provider}) — talk continuously.")
            self._live_lbl.show()
        elif error:
            self._live_lbl.setText(f"Live stopped: {error}")
            self._live_lbl.show()
        elif not self._continuous_on:
            self._live_lbl.hide()
        self.refresh_from_prefs()

    def set_live_transcript(self, role: str, text: str, _final: bool) -> None:
        clean = text.strip()
        if not clean:
            return
        who = "You" if role == "user" else "Freefall"
        self._live_lbl.setText(f"{who}: {clean}")
        self._live_lbl.show()
        if role == "agent":
            self.show_answer(clean)

    def set_voice_level(self, level: float) -> None:
        self._voice_bar.setValue(int(max(0.0, min(1.0, level)) * 100))

    def _on_submit(self) -> None:
        text = self._ask_edit.text().strip()
        if not text:
            return
        self._ask_edit.clear()
        self._answer_card.hide()
        if self.prefs.mode == "drive":
            # Yield focus back to the desktop/target app before Drive acts.
            self.hide()
        self.client.send_task(text)
        self._refresh_recent()

    def _on_submit_or_stop(self) -> None:
        if self._activity_label in {"Thinking", "Working", "Waiting for you"}:
            self.client.stop_task()
        else:
            self._on_submit()

    def _toggle_mic(self) -> None:
        if self._recording:
            if self.prefs.mode == "drive":
                self.hide()
            self.client.stop_voice_capture(send_end=True)
        else:
            ok, err = self.client.start_voice_capture()
            if not ok and err:
                QMessageBox.information(self, "Voice input", err)

    def _toggle_live(self) -> None:
        if self._live_on:
            self.prefs.live_auto_start = False
            self.prefs.save()
            self.client.stop_live()
            return
        self.prefs.continuous_voice = False
        self.prefs.live_auto_start = True
        self.prefs.save()
        ok, err = self.client.start_live()
        if not ok and err:
            self.prefs.live_auto_start = False
            self.prefs.save()
            self._live_btn.setChecked(False)
            QMessageBox.information(self, "Live mode", err)
        elif self.prefs.mode == "drive":
            self.hide()

    def _toggle_continuous(self) -> None:
        if self._continuous_on:
            self.prefs.continuous_voice = False
            self.prefs.save()
            self.client.stop_continuous_voice()
            return
        if self._live_on or self.prefs.live_auto_start:
            self.prefs.live_auto_start = False
            self.client.stop_live()
        ok, err = self.client.start_continuous_voice()
        if not ok and err:
            self._cont_btn.setChecked(False)
            QMessageBox.information(self, "Hands-Free voice", err)
        else:
            self.prefs.continuous_voice = True
            self.prefs.save()
            if self.prefs.mode == "drive":
                self.hide()

    def _select_mode(self, mode: str) -> None:
        if mode == "drive" and not self.prefs.drive_consent:
            reply = QMessageBox.question(
                self,
                "Allow Drive mode?",
                "Drive mode uses your real mouse and keyboard.\n"
                "Moving the mouse or pressing Esc twice stops everything.\n\n"
                "Allow Drive mode?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                self.refresh_from_prefs()
                return
            self.prefs.drive_consent = True
        self.prefs.mode = mode
        self.prefs.save()
        self.refresh_from_prefs()
        self.mode_changed.emit(mode)

    def _on_recent_clicked(self, item: QListWidgetItem) -> None:
        text = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if text:
            self._ask_edit.setText(text)
            self._ask_edit.setFocus()

    def _copy_answer(self) -> None:
        QGuiApplication.clipboard().setText(self._answer_lbl.text())

    def _insert_answer(self) -> None:
        self.client.send_answer_insert(self._answer_lbl.text())

    def show_anchored(self) -> None:
        screen = QGuiApplication.primaryScreen()
        self.adjustSize()
        if screen is not None:
            avail = screen.availableGeometry()
            h = min(self.sizeHint().height(), 620)
            self.resize(self.width(), h)
            x = avail.right() - self.width() - 14
            y = avail.bottom() - self.height() - 14
            self.move(max(avail.left() + 8, x), max(avail.top() + 8, y))
        self.show()
        exclude_from_capture(self)
        self.raise_()
        self.activateWindow()
        self._ask_edit.setFocus()
