"""Settings window for Freefall on Windows."""

from __future__ import annotations

import os

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .. import __version__
from ..app_notes import AppNotes, AppNotesError
from . import win_cred
from .brain_client import BrainClient
from .prefs import (
    DECIDER_PRESETS,
    MODEL_PRESETS,
    STT_PRESETS,
    SUPPORTED_KEY_ENVS,
    WindowsAppPrefs,
    brain_log_path,
    prefs_path,
)
from .theme import PALETTE


class SettingsWindow(QWidget):
    """Tabbed settings matching Freefall.app (General, Models & Keys, Voice, Safety, Privacy & Notes, About)."""

    prefs_applied = Signal(bool, bool)  # restart_brain, reconnect
    memory_updated = Signal()
    run_onboarding_requested = Signal()

    TABS = ("General", "Models & Keys", "Voice", "Safety", "Privacy & Notes", "About")

    def __init__(self, prefs: WindowsAppPrefs, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.prefs = prefs
        self.setWindowTitle("Freefall Settings")
        self.resize(740, 540)

        root = QHBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(14)

        self._nav = QListWidget(self)
        self._nav.setFixedWidth(165)
        for name in self.TABS:
            self._nav.addItem(name)
        self._nav.currentRowChanged.connect(self._on_tab_changed)
        root.addWidget(self._nav)

        right = QVBoxLayout()
        right.setSpacing(12)
        self._title = QLabel("General", self)
        self._title.setStyleSheet("font-size: 20px; font-weight: 700;")
        right.addWidget(self._title)

        self._pages = QStackedWidget(self)
        self._pages.addWidget(self._build_general())
        self._pages.addWidget(self._build_models())
        self._pages.addWidget(self._build_voice())
        self._pages.addWidget(self._build_safety())
        self._pages.addWidget(self._build_privacy())
        self._pages.addWidget(self._build_about())
        right.addWidget(self._pages, 1)

        footer = QHBoxLayout()
        footer.addStretch()
        apply_btn = QPushButton("Save & Apply", self)
        apply_btn.setObjectName("PrimaryBtn")
        apply_btn.clicked.connect(self._save_and_apply)
        footer.addWidget(apply_btn)
        right.addLayout(footer)
        root.addLayout(right, 1)

        self._nav.setCurrentRow(0)
        self.load_from_prefs()

    def show_tab(self, name: str) -> None:
        if name in self.TABS:
            self._nav.setCurrentRow(self.TABS.index(name))
        self.load_from_prefs()
        self.show()
        self.raise_()
        self.activateWindow()

    def _on_tab_changed(self, row: int) -> None:
        if 0 <= row < len(self.TABS):
            self._title.setText(self.TABS[row])
            self._pages.setCurrentIndex(row)

    # ------------------------------------------------------------ Pages
    def _build_general(self) -> QWidget:
        w = QWidget(self)
        form = QFormLayout(w)
        form.setSpacing(12)

        self._mode_combo = QComboBox(w)
        self._mode_combo.addItem("Dry-run (plan only)", "dry-run")
        self._mode_combo.addItem("Drive (real mouse & keyboard)", "drive")
        self._mode_combo.addItem("Guide (draw & explain)", "guide")
        form.addRow("Input mode", self._mode_combo)

        self._show_buddy = QCheckBox("Show companion overlay orb", w)
        self._follow_cursor = QCheckBox("Follow cursor when idle", w)
        self._drawing_on = QCheckBox("Let Freefall draw shapes & steps on screen", w)
        self._auto_brain = QCheckBox("Start brain server automatically", w)
        form.addRow("", self._show_buddy)
        form.addRow("", self._follow_cursor)
        form.addRow("", self._drawing_on)
        form.addRow("", self._auto_brain)

        self._brain_url = QLineEdit(w)
        form.addRow("Brain WebSocket URL", self._brain_url)

        ob_btn = QPushButton("Run onboarding again", w)
        ob_btn.clicked.connect(self.run_onboarding_requested.emit)
        form.addRow("Setup", ob_btn)
        return w

    def _build_models(self) -> QWidget:
        w = QWidget(self)
        lay = QVBoxLayout(w)
        lay.setSpacing(12)

        form = QFormLayout()
        form.setSpacing(10)
        self._provider_combo = QComboBox(w)
        for label, spec, _env, _note in MODEL_PRESETS:
            self._provider_combo.addItem(f"{label} ({spec})", spec)
        self._provider_combo.addItem("Custom", "")
        self._provider_combo.currentIndexChanged.connect(self._on_provider_pick)
        form.addRow("Planner preset", self._provider_combo)

        self._provider_edit = QLineEdit(w)
        form.addRow("Planner spec", self._provider_edit)

        self._decider_combo = QComboBox(w)
        for label, spec in DECIDER_PRESETS:
            self._decider_combo.addItem(label, spec)
        form.addRow("Safety decider", self._decider_combo)
        lay.addLayout(form)

        key_box = QFrame(w)
        key_box.setObjectName("Card")
        kl = QVBoxLayout(key_box)
        kl.setContentsMargins(12, 10, 12, 10)
        kl.setSpacing(8)
        kl.addWidget(QLabel("<b>Windows Credential Manager API Keys</b>", key_box))

        k_row = QHBoxLayout()
        self._key_var_combo = QComboBox(key_box)
        for var in SUPPORTED_KEY_ENVS:
            self._key_var_combo.addItem(var, var)
        self._key_var_combo.currentIndexChanged.connect(self._refresh_key_badge)
        k_row.addWidget(self._key_var_combo)

        self._key_secret = QLineEdit(key_box)
        self._key_secret.setEchoMode(QLineEdit.EchoMode.Password)
        self._key_secret.setPlaceholderText("Paste new API key")
        k_row.addWidget(self._key_secret, 1)

        save_k = QPushButton("Save Key", key_box)
        save_k.clicked.connect(self._save_key)
        k_row.addWidget(save_k)

        del_k = QPushButton("Remove", key_box)
        del_k.clicked.connect(self._delete_key)
        k_row.addWidget(del_k)
        kl.addLayout(k_row)

        self._key_badge = QLabel("", key_box)
        self._key_badge.setStyleSheet(f"color: {PALETTE['ink2']}; font-size: 12px;")
        kl.addWidget(self._key_badge)
        lay.addWidget(key_box)
        lay.addStretch()
        return w

    def _build_voice(self) -> QWidget:
        w = QWidget(self)
        form = QFormLayout(w)
        form.setSpacing(12)

        self._stt_combo = QComboBox(w)
        for label, spec in STT_PRESETS:
            self._stt_combo.addItem(label, spec)
        form.addRow("Speech-to-text", self._stt_combo)

        self._stt_lang = QLineEdit(w)
        self._stt_lang.setPlaceholderText("auto (or ISO code: en, es, fr, de, hi, zh...)")
        form.addRow("Spoken language", self._stt_lang)

        self._live_provider = QLineEdit(w)
        self._live_provider.setPlaceholderText("gemini-live:gemini-4-live")
        form.addRow("Live realtime model", self._live_provider)

        self._speak_replies = QCheckBox("Speak Live replies aloud", w)
        form.addRow("", self._speak_replies)

        self._cont_voice = QCheckBox("Keep Hands-Free (VAD) voice listening on startup", w)
        form.addRow("", self._cont_voice)

        mic_status = "Ready (sounddevice installed)" if BrainClient.voice_available() else "Missing sounddevice: pip install -e \".[voice]\""
        form.addRow("Microphone", QLabel(mic_status, w))
        return w

    def _build_safety(self) -> QWidget:
        w = QWidget(self)
        form = QFormLayout(w)
        form.setSpacing(12)

        self._confirm_risky = QCheckBox("Ask before sending, deleting, paying, or entering passwords", w)
        form.addRow("", self._confirm_risky)

        self._countdown_spin = QSpinBox(w)
        self._countdown_spin.setRange(3, 60)
        self._countdown_spin.setSuffix(" s")
        form.addRow("Confirmation countdown", self._countdown_spin)

        self._drive_consent = QCheckBox("Allow Drive mode (real mouse & keyboard control)", w)
        form.addRow("", self._drive_consent)

        note = QLabel("Esc twice within 1 second stops every running task and releases held keys.", w)
        note.setWordWrap(True)
        note.setStyleSheet(f"color: {PALETTE['ink2']};")
        form.addRow("Kill switch", note)
        return w

    def _build_privacy(self) -> QWidget:
        w = QWidget(self)
        lay = QVBoxLayout(w)
        lay.setSpacing(10)

        self._mem_enabled = QCheckBox("Remember recent tasks & preferences in session memory", w)
        lay.addWidget(self._mem_enabled)

        self._mem_text = QTextEdit(w)
        self._mem_text.setMaximumHeight(85)
        self._mem_text.setPlaceholderText("Optional instructions/preferences kept in session context only...")
        lay.addWidget(self._mem_text)

        lay.addWidget(QLabel("<b>Per-app notes</b> (sent only while that app is focused)", w))
        add_row = QHBoxLayout()
        self._note_app = QLineEdit(w)
        self._note_app.setPlaceholderText("App window title / name (e.g. Notepad)")
        add_row.addWidget(self._note_app, 1)
        self._note_text = QLineEdit(w)
        self._note_text.setPlaceholderText("Note for this app")
        add_row.addWidget(self._note_text, 2)
        add_btn = QPushButton("Add Note", w)
        add_btn.clicked.connect(self._add_app_note)
        add_row.addWidget(add_btn)
        lay.addLayout(add_row)

        self._notes_list = QListWidget(w)
        lay.addWidget(self._notes_list, 1)

        btn_row = QHBoxLayout()
        rm_btn = QPushButton("Remove Selected App Notes", w)
        rm_btn.clicked.connect(self._remove_selected_note)
        btn_row.addWidget(rm_btn)
        btn_row.addStretch()
        lay.addLayout(btn_row)
        return w

    def _build_about(self) -> QWidget:
        w = QWidget(self)
        lay = QVBoxLayout(w)
        lay.setSpacing(10)
        info = QLabel(
            f"<b>Freefall for Windows</b> v{__version__}<br><br>"
            f"<b>Preferences file:</b> <code>{prefs_path()}</code><br>"
            f"<b>Brain log:</b> <code>{brain_log_path()}</code><br><br>"
            "Keys are stored in Windows Credential Manager and handed only to the local brain process.",
            w,
        )
        info.setWordWrap(True)
        lay.addWidget(info)
        lay.addStretch()
        return w

    # ------------------------------------------------------------ State sync
    def load_from_prefs(self) -> None:
        m_idx = self._mode_combo.findData(self.prefs.mode)
        if m_idx >= 0:
            self._mode_combo.setCurrentIndex(m_idx)
        self._show_buddy.setChecked(self.prefs.show_buddy)
        self._follow_cursor.setChecked(self.prefs.follow_cursor)
        self._drawing_on.setChecked(self.prefs.drawing_on)
        self._auto_brain.setChecked(self.prefs.auto_start_brain)
        self._brain_url.setText(self.prefs.brain_url)

        p_idx = self._provider_combo.findData(self.prefs.provider)
        self._provider_combo.setCurrentIndex(p_idx if p_idx >= 0 else self._provider_combo.count() - 1)
        self._provider_edit.setText(self.prefs.provider)

        d_idx = self._decider_combo.findData(self.prefs.decider)
        self._decider_combo.setCurrentIndex(d_idx if d_idx >= 0 else 0)

        s_idx = self._stt_combo.findData(self.prefs.stt)
        self._stt_combo.setCurrentIndex(s_idx if s_idx >= 0 else 0)
        self._stt_lang.setText(self.prefs.stt_language)
        self._live_provider.setText(self.prefs.live_provider)
        self._speak_replies.setChecked(self.prefs.speak_replies)
        self._cont_voice.setChecked(self.prefs.continuous_voice)

        self._confirm_risky.setChecked(self.prefs.confirm_risky)
        self._countdown_spin.setValue(self.prefs.countdown_s)
        self._drive_consent.setChecked(self.prefs.drive_consent)

        self._mem_enabled.setChecked(self.prefs.memory_enabled)
        self._mem_text.setPlainText(self.prefs.memory_text)

        self._refresh_key_badge()
        self._refresh_notes_list()

    def _on_provider_pick(self) -> None:
        spec = self._provider_combo.currentData()
        if spec:
            self._provider_edit.setText(spec)

    def _refresh_key_badge(self) -> None:
        var = str(self._key_var_combo.currentData() or "")
        if win_cred.has_key(var):
            self._key_badge.setText(f"{var}: saved in Windows Credential Manager.")
        elif os.environ.get(var):
            self._key_badge.setText(f"{var}: set in environment.")
        else:
            self._key_badge.setText(f"{var}: not set.")

    def _save_key(self) -> None:
        var = str(self._key_var_combo.currentData() or "")
        secret = self._key_secret.text().strip()
        if not secret:
            return
        win_cred.write_key(var, secret)
        self._key_secret.clear()
        self._refresh_key_badge()
        self.prefs_applied.emit(True, True)

    def _delete_key(self) -> None:
        var = str(self._key_var_combo.currentData() or "")
        win_cred.delete_key(var)
        self._refresh_key_badge()
        self.prefs_applied.emit(True, True)

    def _notes_store(self) -> AppNotes:
        from .prefs import data_root

        return AppNotes.in_data_dir(data_root())

    def _refresh_notes_list(self) -> None:
        self._notes_list.clear()
        try:
            notes = self._notes_store().all()
        except Exception:
            return
        for app, lines in notes.items():
            for line in lines:
                item = self._notes_list.addItem(f"{app}: {line}")
                _ = item
        if self._notes_list.count() == 0:
            self._notes_list.addItem("No per-app notes yet.")

    def _add_app_note(self) -> None:
        app = self._note_app.text().strip()
        text = self._note_text.text().strip()
        if not app or not text:
            return
        try:
            self._notes_store().add(app, text)
            self._note_text.clear()
            self._refresh_notes_list()
        except AppNotesError as exc:
            QMessageBox.warning(self, "App Notes", str(exc))

    def _remove_selected_note(self) -> None:
        item = self._notes_list.currentItem()
        if item is None:
            return
        text = item.text()
        if ":" not in text:
            return
        app = text.split(":", 1)[0].strip()
        self._notes_store().remove(app)
        self._refresh_notes_list()

    def _save_and_apply(self) -> None:
        old_brain = (self.prefs.provider, self.prefs.decider, self.prefs.stt, self.prefs.stt_language, self.prefs.brain_url)
        old_sess = (
            self.prefs.mode,
            self.prefs.drive_consent,
            self.prefs.confirm_risky,
            self.prefs.drawing_on,
            self.prefs.speak_replies,
        )

        self.prefs.drive_consent = self._drive_consent.isChecked()
        chosen_mode = str(self._mode_combo.currentData() or "dry-run")
        if chosen_mode == "drive" and not self.prefs.drive_consent:
            QMessageBox.information(self, "Drive mode", "Enable 'Allow Drive mode' to use Drive mode; keeping Dry-run.")
            chosen_mode = "dry-run"
        self.prefs.mode = chosen_mode
        self.prefs.show_buddy = self._show_buddy.isChecked()
        self.prefs.follow_cursor = self._follow_cursor.isChecked()
        self.prefs.drawing_on = self._drawing_on.isChecked()
        self.prefs.auto_start_brain = self._auto_brain.isChecked()
        self.prefs.brain_url = self._brain_url.text().strip() or "ws://127.0.0.1:8765/v1/session"

        self.prefs.provider = self._provider_edit.text().strip() or "fake:demo"
        self.prefs.decider = str(self._decider_combo.currentData() or "local")
        self.prefs.stt = str(self._stt_combo.currentData() or "openai:gpt-4o-mini-transcribe")
        self.prefs.stt_language = self._stt_lang.text().strip()
        self.prefs.live_provider = self._live_provider.text().strip() or "gemini-live:gemini-4-live"
        self.prefs.speak_replies = self._speak_replies.isChecked()
        self.prefs.continuous_voice = self._cont_voice.isChecked()

        self.prefs.confirm_risky = self._confirm_risky.isChecked()
        self.prefs.countdown_s = int(self._countdown_spin.value())

        self.prefs.memory_enabled = self._mem_enabled.isChecked()
        self.prefs.memory_text = self._mem_text.toPlainText()[:2000]
        self.prefs.save()

        new_brain = (self.prefs.provider, self.prefs.decider, self.prefs.stt, self.prefs.stt_language, self.prefs.brain_url)
        new_sess = (
            self.prefs.mode,
            self.prefs.drive_consent,
            self.prefs.confirm_risky,
            self.prefs.drawing_on,
            self.prefs.speak_replies,
        )

        self.memory_updated.emit()
        self.prefs_applied.emit(new_brain != old_brain, (new_brain != old_brain) or (new_sess != old_sess))
        self.hide()
