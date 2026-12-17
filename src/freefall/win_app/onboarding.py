"""First-run onboarding wizard for Freefall on Windows."""

from __future__ import annotations

import asyncio
import ctypes
import os
import threading

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..capture.displays import list_displays
from ..config import load_config
from . import win_cred
from .brain_client import BrainClient
from .prefs import (
    MODEL_PRESETS,
    WindowsAppPrefs,
    default_stt_for_provider,
    is_local_provider,
    provider_display_name,
    provider_key_env,
)
from .theme import PALETTE


class OnboardingWindow(QWidget):
    """4-step setup wizard: Welcome -> Model & Key -> Disclosure -> Readiness & Practice."""

    finished = Signal()
    disclosure_accepted = Signal()
    practice_requested = Signal()

    _ping_done = Signal(bool, str)

    def __init__(self, prefs: WindowsAppPrefs, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.prefs = prefs
        self.setWindowTitle("Freefall Setup")
        self.setFixedSize(680, 560)

        self._ping_done.connect(self._on_ping_done)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 22, 24, 20)
        root.setSpacing(14)

        # Progress header
        hdr = QHBoxLayout()
        self._step_lbl = QLabel("Step 1 of 4", self)
        self._step_lbl.setStyleSheet(f"color: {PALETTE['sky']}; font-weight: 600; font-size: 12px;")
        hdr.addWidget(self._step_lbl)
        hdr.addStretch()
        self._skip_btn = QPushButton("Skip to Demo", self)
        self._skip_btn.setObjectName("GhostBtn")
        self._skip_btn.clicked.connect(self._skip_to_disclosure)
        hdr.addWidget(self._skip_btn)
        root.addLayout(hdr)

        self._stack = QStackedWidget(self)
        root.addWidget(self._stack, 1)

        self._stack.addWidget(self._build_welcome_page())
        self._stack.addWidget(self._build_model_page())
        self._stack.addWidget(self._build_disclosure_page())
        self._stack.addWidget(self._build_ready_page())

        # Footer navigation
        nav = QHBoxLayout()
        self._back_btn = QPushButton("Back", self)
        self._back_btn.clicked.connect(self._go_back)
        nav.addWidget(self._back_btn)
        nav.addStretch()
        self._next_btn = QPushButton("Continue", self)
        self._next_btn.setObjectName("PrimaryBtn")
        self._next_btn.clicked.connect(self._go_next)
        nav.addWidget(self._next_btn)
        root.addLayout(nav)

        self._set_step(0)

    def _build_welcome_page(self) -> QWidget:
        page = QWidget(self)
        lay = QVBoxLayout(page)
        lay.setSpacing(12)

        t = QLabel("Welcome to Freefall for Windows", page)
        t.setStyleSheet("font-size: 24px; font-weight: 700;")
        lay.addWidget(t)

        sub = QLabel(
            "Freefall watches your screen, plans actions step by step, and lets you stay in control.",
            page,
        )
        sub.setWordWrap(True)
        sub.setStyleSheet(f"color: {PALETTE['ink2']}; font-size: 14px;")
        lay.addWidget(sub)

        modes_card = QFrame(page)
        modes_card.setObjectName("Card")
        mc = QVBoxLayout(modes_card)
        mc.setContentsMargins(16, 14, 16, 14)
        mc.setSpacing(10)
        for name, desc in [
            ("Dry-run (default)", "Plans clicks and typing and moves the companion orb, without touching your apps."),
            ("Drive", "Uses your real mouse and keyboard. Move the mouse or press Esc twice to stop immediately."),
            ("Guide", "Explains and draws boxes, arrows, and steps on screen without acting."),
        ]:
            lbl = QLabel(f"<b>{name}</b><br><span style='color:{PALETTE['ink2']}'>{desc}</span>", modes_card)
            lbl.setWordWrap(True)
            mc.addWidget(lbl)
        lay.addWidget(modes_card)
        lay.addStretch()
        return page

    def _build_model_page(self) -> QWidget:
        page = QWidget(self)
        lay = QVBoxLayout(page)
        lay.setSpacing(12)

        t = QLabel("Pick a model", page)
        t.setStyleSheet("font-size: 22px; font-weight: 700;")
        lay.addWidget(t)

        sub = QLabel(
            "Try the offline Demo model right away, or choose a cloud/local model. API keys are saved in Windows Credential Manager.",
            page,
        )
        sub.setWordWrap(True)
        sub.setStyleSheet(f"color: {PALETTE['ink2']};")
        lay.addWidget(sub)

        self._preset_combo = QComboBox(page)
        for label, spec, _env, _note in MODEL_PRESETS:
            self._preset_combo.addItem(label, spec)
        self._preset_combo.addItem("Custom vendor:model", "")
        self._preset_combo.currentIndexChanged.connect(self._on_preset_changed)
        lay.addWidget(self._preset_combo)

        self._custom_spec = QLineEdit(page)
        self._custom_spec.setPlaceholderText("e.g. openrouter:anthropic/claude-haiku-5.5 or ollama:qwen3-vl:8b")
        self._custom_spec.textChanged.connect(self._refresh_key_ui)
        lay.addWidget(self._custom_spec)

        self._preset_note = QLabel("", page)
        self._preset_note.setWordWrap(True)
        self._preset_note.setStyleSheet(f"color: {PALETTE['ink2']}; font-size: 12px;")
        lay.addWidget(self._preset_note)

        self._key_card = QFrame(page)
        self._key_card.setObjectName("Card")
        kl = QVBoxLayout(self._key_card)
        kl.setContentsMargins(14, 12, 14, 12)
        kl.setSpacing(8)
        self._key_lbl = QLabel("", self._key_card)
        kl.addWidget(self._key_lbl)
        row = QHBoxLayout()
        self._key_edit = QLineEdit(self._key_card)
        self._key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self._key_edit.setPlaceholderText("Paste API key (stored in Windows Credential Manager)")
        row.addWidget(self._key_edit, 1)
        save_btn = QPushButton("Save & Test", self._key_card)
        save_btn.clicked.connect(self._save_and_test_key)
        row.addWidget(save_btn)
        kl.addLayout(row)
        self._key_status = QLabel("", self._key_card)
        self._key_status.setWordWrap(True)
        self._key_status.setStyleSheet(f"color: {PALETTE['ink2']}; font-size: 12px;")
        kl.addWidget(self._key_status)
        lay.addWidget(self._key_card)
        lay.addStretch()

        self._sync_model_from_prefs()
        return page

    def _build_disclosure_page(self) -> QWidget:
        page = QWidget(self)
        lay = QVBoxLayout(page)
        lay.setSpacing(12)

        t = QLabel("What leaves your computer", page)
        t.setStyleSheet("font-size: 22px; font-weight: 700;")
        lay.addWidget(t)

        card = QFrame(page)
        card.setObjectName("Card")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(16, 14, 16, 14)
        cl.setSpacing(10)
        self._disc_text = QLabel("", card)
        self._disc_text.setWordWrap(True)
        self._disc_text.setStyleSheet("font-size: 13px; line-height: 1.4;")
        cl.addWidget(self._disc_text)
        lay.addWidget(card)

        self._disc_check = QCheckBox("I understand and want to enable screen capture and connect.", page)
        self._disc_check.setChecked(self.prefs.disclosure_accepted)
        self._disc_check.toggled.connect(self._update_nav)
        lay.addWidget(self._disc_check)
        lay.addStretch()
        return page

    def _build_ready_page(self) -> QWidget:
        page = QWidget(self)
        lay = QVBoxLayout(page)
        lay.setSpacing(12)

        t = QLabel("Windows readiness & practice run", page)
        t.setStyleSheet("font-size: 22px; font-weight: 700;")
        lay.addWidget(t)

        card = QFrame(page)
        card.setObjectName("Card")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(16, 14, 16, 14)
        cl.setSpacing(8)
        self._checks_lbl = QLabel("", card)
        self._checks_lbl.setWordWrap(True)
        cl.addWidget(self._checks_lbl)
        lay.addWidget(card)

        row = QHBoxLayout()
        practice_btn = QPushButton("Run Practice Dry Run", page)
        practice_btn.clicked.connect(self.practice_requested.emit)
        row.addWidget(practice_btn)
        row.addStretch()
        lay.addLayout(row)

        self._practice_note = QLabel(
            "Freefall runs in Dry-run mode by default. Press Esc twice at any time to stop everything.",
            page,
        )
        self._practice_note.setWordWrap(True)
        self._practice_note.setStyleSheet(f"color: {PALETTE['ink2']}; font-size: 12px;")
        lay.addWidget(self._practice_note)
        lay.addStretch()
        return page

    # ------------------------------------------------------------ Logic
    def _sync_model_from_prefs(self) -> None:
        idx = self._preset_combo.findData(self.prefs.provider)
        if idx >= 0:
            self._preset_combo.setCurrentIndex(idx)
            self._custom_spec.hide()
        else:
            self._preset_combo.setCurrentIndex(self._preset_combo.count() - 1)
            self._custom_spec.setText(self.prefs.provider)
            self._custom_spec.show()
        self._refresh_key_ui()

    def _on_preset_changed(self) -> None:
        spec = self._preset_combo.currentData()
        if spec:
            self._custom_spec.hide()
            self._custom_spec.setText(spec)
        else:
            self._custom_spec.show()
        self._refresh_key_ui()

    def _selected_spec(self) -> str:
        spec = self._preset_combo.currentData()
        return spec if spec else (self._custom_spec.text().strip() or "fake:demo")

    def _refresh_key_ui(self) -> None:
        spec = self._selected_spec()
        note = next((n for _l, s, _e, n in MODEL_PRESETS if s == spec), "")
        self._preset_note.setText(note)
        env_var = provider_key_env(spec)
        if not env_var:
            self._key_card.hide()
            return
        self._key_card.show()
        self._key_lbl.setText(f"API Key ({env_var})")
        saved = win_cred.has_key(env_var)
        in_env = bool(os.environ.get(env_var))
        if saved:
            self._key_status.setText(f"Saved in Windows Credential Manager ({env_var}).")
        elif in_env:
            self._key_status.setText(f"Available from current environment (${env_var}).")
        else:
            self._key_status.setText("No key saved yet. Paste one above, or use Demo / Ollama.")

    def _save_and_test_key(self) -> None:
        spec = self._selected_spec()
        env_var = provider_key_env(spec)
        if not env_var:
            return
        raw = self._key_edit.text().strip()
        if raw:
            win_cred.write_key(env_var, raw)
            self._key_edit.clear()
        secret = win_cred.read_key(env_var) or os.environ.get(env_var)
        if not secret:
            self._key_status.setText("Paste a key first.")
            return
        self._key_status.setText("Testing model connection...")

        def worker() -> None:
            from ..cli import _ping

            old = os.environ.get(env_var)
            os.environ[env_var] = secret
            try:
                cfg = load_config(None, {"provider": spec})
                ok, msg = asyncio.run(_ping(spec, cfg))
            except Exception as exc:
                ok, msg = False, str(exc)
            finally:
                if old is None:
                    os.environ.pop(env_var, None)
                else:
                    os.environ[env_var] = old
            self._ping_done.emit(ok, msg)

        threading.Thread(target=worker, daemon=True).start()

    def _on_ping_done(self, ok: bool, msg: str) -> None:
        color = PALETTE["canopy"] if ok else PALETTE["cutaway"]
        self._key_status.setStyleSheet(f"color: {color}; font-size: 12px;")
        self._key_status.setText(msg)

    def _refresh_disclosure(self) -> None:
        spec = self._selected_spec()
        pname = provider_display_name(spec)
        if is_local_provider(spec):
            msg = (
                f"You selected <b>{pname}</b> (<code>{spec}</code>).<br><br>"
                "Screen frames and requests stay on this computer. Nothing is sent over the network, "
                "and telemetry stays local in your Freefall folder."
            )
        else:
            msg = (
                f"You selected <b>{pname}</b> (<code>{spec}</code>).<br><br>"
                f"While Freefall is running, it captures your display and sends the newest frame and your "
                f"request to <b>{pname}</b>. API keys are stored in Windows Credential Manager and handed "
                "only to the local brain process. There is no telemetry."
            )
        self._disc_text.setText(msg)

    def _refresh_checks(self) -> None:
        try:
            displays = list_displays()
            disp_str = f"{len(displays)} display(s) — main {int(displays[0].width_pt)}×{int(displays[0].height_pt)} px"
        except Exception as exc:
            disp_str = f"Error: {exc}"
        try:
            elevated = bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            elevated = False
        inj = "Full (running as Administrator)" if elevated else "Standard user (cannot inject into Admin windows)"
        mic = "Installed (sounddevice ready)" if BrainClient.voice_available() else "Not installed (pip install -e \".[voice]\")"
        self._checks_lbl.setText(
            f"<b>Screen capture:</b> {disp_str}<br>"
            f"<b>Input injection:</b> {inj}<br>"
            f"<b>Kill switch:</b> Esc twice within 1 second<br>"
            f"<b>Microphone (--voice):</b> {mic}"
        )

    def _set_step(self, idx: int) -> None:
        self._stack.setCurrentIndex(idx)
        self._step_lbl.setText(f"Step {idx + 1} of 4")
        if idx == 2:
            self._refresh_disclosure()
        elif idx == 3:
            self._refresh_checks()
        self._update_nav()

    def _update_nav(self) -> None:
        idx = self._stack.currentIndex()
        self._back_btn.setEnabled(idx > 0)
        self._skip_btn.setVisible(idx < 2)
        if idx == 2:
            self._next_btn.setText("Accept & Continue")
            self._next_btn.setEnabled(self._disc_check.isChecked())
        elif idx == 3:
            self._next_btn.setText("Finish")
            self._next_btn.setEnabled(True)
        else:
            self._next_btn.setText("Continue")
            self._next_btn.setEnabled(True)

    def _skip_to_disclosure(self) -> None:
        self.prefs.provider = "fake:demo"
        self.prefs.save()
        self._sync_model_from_prefs()
        self._set_step(2)

    def _go_back(self) -> None:
        idx = self._stack.currentIndex()
        if idx > 0:
            self._set_step(idx - 1)

    def _go_next(self) -> None:
        idx = self._stack.currentIndex()
        if idx == 1:
            self.prefs.provider = self._selected_spec()
            if (matched_stt := default_stt_for_provider(self.prefs.provider)) and not (
                win_cred.has_key("OPENAI_API_KEY") or os.environ.get("OPENAI_API_KEY")
            ):
                self.prefs.stt = matched_stt
            self.prefs.save()
        elif idx == 2:
            if not self._disc_check.isChecked():
                return
            self.prefs.provider = self._selected_spec()
            self.prefs.disclosure_accepted = True
            self.prefs.disclosure_provider = self.prefs.provider
            self.prefs.save()
            self.disclosure_accepted.emit()
        elif idx == 3:
            self.prefs.onboarded = True
            self.prefs.save()
            self.hide()
            self.finished.emit()
            return
        self._set_step(idx + 1)
