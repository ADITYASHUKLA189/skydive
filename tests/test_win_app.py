"""Tests for the Windows desktop GUI app (prefs, open resolver, protocol client, and UI widgets)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from freefall.win_app import win_open
from freefall.win_app.brain_client import OWNER_APP_ROLE, OWNER_BRAIN_ROLE, _owner_proof
from freefall.win_app.prefs import WindowsAppPrefs, default_stt_for_provider, provider_display_name, provider_key_env


def test_prefs_roundtrip_and_drive_gate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FREEFALL_DATA_DIR", str(tmp_path))
    p = tmp_path / "windows-app.json"
    prefs = WindowsAppPrefs(
        onboarded=True,
        disclosure_accepted=True,
        provider="openrouter:google/gemini-3.1-flash-lite",
        decider="structured",
        mode="drive",
        drive_consent=False,
        countdown_s=999,
    )
    prefs.remember_prompt("  open notepad  ")
    prefs.remember_prompt("scroll down")
    prefs.remember_prompt("open notepad")
    prefs.save(p)

    loaded = WindowsAppPrefs.load(p)
    assert loaded.onboarded is True
    assert loaded.disclosure_accepted is True
    # Drive mode without drive_consent falls back to dry-run
    assert loaded.mode == "dry-run"
    assert loaded.countdown_s == 60
    assert loaded.recent_prompts == ["open notepad", "scroll down"]
    assert loaded.effective_decider() == "structured:openrouter:google/gemini-3.1-flash-lite"
    assert loaded.max_turns == 24
    assert loaded.max_seconds == 300
    assert loaded.live_auto_start is True


def test_live_agent_resolves_open_commands() -> None:
    import asyncio
    from types import SimpleNamespace
    from freefall.live.agent import LIVE_PROMPT, LiveAgent

    assert 'open "App"' in LIVE_PROMPT and 'open "https://..."' in LIVE_PROMPT
    sess = SimpleNamespace(ring=SimpleNamespace(newest=lambda: None), clock=SimpleNamespace(now=lambda: 0.0))
    agent = LiveAgent(sess, backend=SimpleNamespace(), resolver=SimpleNamespace(), decider=SimpleNamespace())
    line_app, err_app = asyncio.run(agent._resolve_line('open "chrome"'))
    line_url, err_url = asyncio.run(agent._resolve_line('open "https://youtube.com"'))
    assert err_app is None and line_app == 'open "chrome"'
    assert err_url is None and line_url == 'open "https://youtube.com"'


def test_clean_transcript_drops_timestamps_and_noise() -> None:
    from freefall.audio.utterance import clean_transcript

    assert clean_transcript("00:00:00") == ""
    assert clean_transcript("00:00:00.000 --> 00:00:05.000") == ""
    assert clean_transcript("cough") == ""
    assert clean_transcript("open chrome") == "open chrome"


def test_stale_tolerates_subtle_noise_but_catches_real_change() -> None:
    from io import BytesIO
    from PIL import Image
    from freefall.commands import parse_line
    from freefall.server.dispatch import stale
    from freefall.types import Frame

    def make_frame(color: tuple[int, int, int], t: float) -> Frame:
        buf = BytesIO()
        Image.new("RGB", (64, 64), color).save(buf, "JPEG", quality=95)
        return Frame(buf.getvalue(), 64, 64, t=t, seq=1)

    cmd = parse_line("click 32 32")
    old = make_frame((20, 40, 200), 1.0)
    jitter = make_frame((22, 41, 198), 4.0)
    changed = make_frame((220, 20, 20), 4.0)
    assert not stale(cmd, old, jitter, 4.0)
    assert stale(cmd, old, changed, 4.0)


def test_prefs_local_decider_for_local_provider() -> None:
    prefs = WindowsAppPrefs(provider="fake:demo", decider="structured")
    assert prefs.effective_decider() == "local"
    assert provider_key_env("fake:demo") is None
    assert provider_key_env("gemini:gemini-3.1-flash-lite") == "GEMINI_API_KEY"
    assert provider_display_name("openrouter:anthropic/claude-haiku-5.5") == "OpenRouter"
    assert default_stt_for_provider("gemini:gemini-3.1-flash-lite") == "gemini:gemini-3.1-flash-lite"


def test_owner_proof_hmac() -> None:
    token = "a" * 64
    nonce = "b" * 48
    app_p = _owner_proof(token, OWNER_APP_ROLE, nonce)
    brain_p = _owner_proof(token, OWNER_BRAIN_ROLE, nonce)
    assert len(app_p) == 64
    assert len(brain_p) == 64
    assert app_p != brain_p


def test_win_open_resolution() -> None:
    kind, val = win_open.resolve_open_target("example.com")
    assert kind == "url"
    assert val == "https://example.com"

    with pytest.raises(ValueError, match="open_scheme_refused"):
        win_open.resolve_open_target("file:///C:/Windows/System32/cmd.exe")

    if sys.platform == "win32":
        kind, val = win_open.resolve_open_target("notepad")
        assert kind == "exe"
        assert val and val.lower().endswith("notepad.exe")
        msg = win_open.execute_open("notepad", dry_run=True)
        assert msg.startswith("would open exe:")


def test_brain_client_execute_open_uses_text_arg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("PySide6")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("FREEFALL_DATA_DIR", str(tmp_path))

    import asyncio

    from PySide6.QtWidgets import QApplication
    from freefall.types import DisplayGeometry
    from freefall.win_app.brain_client import BrainClient

    _ = QApplication.instance() or QApplication([])
    client = BrainClient(WindowsAppPrefs(provider="fake:demo"))
    disp = DisplayGeometry(1, 0.0, 0.0, 1280.0, 720.0, 1.0, True)
    res = asyncio.run(
        client._execute_one(
            {"cmd_id": "c_1"},
            'open "https://example.com"',
            "dry-run",
            None,
            disp,
        )
    )
    assert res["ok"] is True
    assert res["observed"]["opened_app"] == "would open url: https://example.com"


def test_qt_widgets_instantiate_offscreen(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("PySide6")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("FREEFALL_DATA_DIR", str(tmp_path))

    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    from freefall.win_app.brain_client import BrainClient, TaskItem, TaskStep
    from freefall.win_app.history import HistoryWindow
    from freefall.win_app.onboarding import OnboardingWindow
    from freefall.win_app.overlay import ConfirmPillWindow, OverlayWindow
    from freefall.win_app.popover import PopoverWindow
    from freefall.win_app.settings import SettingsWindow

    app = QApplication.instance() or QApplication([])
    assert app is not None

    prefs = WindowsAppPrefs(provider="fake:demo")
    client = BrainClient(prefs)

    overlay = OverlayWindow()
    overlay.add_draw_command({"verb": "box", "args": {"x": 10, "y": 10, "w": 100, "h": 40, "label": "Target"}, "frame_w": 1280, "frame_h": 720})
    overlay.add_ink_draw({"shape": "circle", "params": {"x": 200, "y": 200, "r": 25}})
    overlay.clear_drawings()

    pill = ConfirmPillWindow()
    assert bool(pill.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus)
    assert pill.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    pill.ask("c1", "press return (send)", 5)
    pill.dismiss()

    popover = PopoverWindow(prefs, client)
    popover.show_answer("Done!")
    popover.set_continuous_state(True)
    popover.set_live_state(True, "gemini-live:gemini-4-live", "")
    popover.set_live_transcript("user", "open chrome", True)
    popover.set_task(TaskItem(task_id="1", title="show me a dry run", state="done", steps=[TaskStep("c1", "move 640 360", "done")]))

    onboarding = OnboardingWindow(prefs)
    settings = SettingsWindow(prefs)
    history = HistoryWindow()
    history.set_tasks([TaskItem(task_id="1", title="test task", state="done", steps=[TaskStep("c1", "click 10 20", "done", clocks={"obs": 10.0, "inf": 50.0})])])

    for w in (overlay, pill, popover, onboarding, settings, history):
        w.close()


def test_brain_client_end_to_end_dry_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("PySide6")
    import brain_host

    brain_host.as_brain_host(monkeypatch, "windows")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("FREEFALL_DATA_DIR", str(tmp_path))

    import asyncio
    import secrets
    import threading
    import time

    from PIL import Image
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    from websockets.asyncio.server import serve as ws_serve

    from freefall.config import load_config
    from freefall.server import Hub
    import freefall.win_app.brain_client as bc_mod
    from freefall.win_app.brain_client import BrainClient

    class _FakeMSS:
        def grab(self, _display, _max_edge):
            return Image.new("RGB", (1280, 720), (32, 48, 64))

    monkeypatch.setattr(bc_mod, "MSSBackend", _FakeMSS)

    app = QApplication.instance() or QApplication([])
    assert app is not None

    cfg = load_config(None, {"provider": "fake:demo", "decider": "local", "data_dir": str(tmp_path)})
    owner_token = secrets.token_hex(32)
    hub = Hub(cfg, owner_token=owner_token)

    port_box: dict[str, int] = {}
    ready = threading.Event()
    stop_ev: asyncio.Event | None = None
    srv_loop: asyncio.AbstractEventLoop | None = None

    def run_srv() -> None:
        nonlocal stop_ev, srv_loop
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        srv_loop = loop
        stop_ev = asyncio.Event()

        async def runner() -> None:
            async with ws_serve(hub.websocket, "127.0.0.1", 0) as server:
                port_box["port"] = server.sockets[0].getsockname()[1]
                ready.set()
                await stop_ev.wait()

        loop.run_until_complete(runner())
        loop.close()

    t = threading.Thread(target=run_srv, daemon=True)
    t.start()
    assert ready.wait(timeout=5.0)

    prefs = WindowsAppPrefs(
        onboarded=True,
        disclosure_accepted=True,
        provider="fake:demo",
        decider="local",
        mode="dry-run",
        auto_start_brain=False,
        brain_url=f"ws://127.0.0.1:{port_box['port']}/v1/session",
    )
    client = BrainClient(prefs)
    client.launcher.owner_token = owner_token
    monkeypatch.setattr(client.launcher, "ensure_running", lambda _p: (True, owner_token, None))

    events: dict[str, list] = {"session": [], "frames": [], "tasks": [], "say": [], "steps": [], "errors": [], "status": []}
    client.session_info.connect(lambda d: events["session"].append(d))
    client.frame_size_changed.connect(lambda w, h: events["frames"].append((w, h)))
    client.task_updated.connect(lambda d: events["tasks"].append(d))
    client.say_received.connect(lambda s: events["say"].append(s))
    client.step_finished.connect(lambda cid, st, det: events["steps"].append((cid, st, det)))
    client.error_received.connect(lambda c, m: events["errors"].append((c, m)))
    client.status_changed.connect(lambda s, n: events["status"].append((s, n)))

    client.start()
    try:
        deadline = time.monotonic() + 4.0
        sent = False
        while time.monotonic() < deadline:
            app.processEvents()
            if events["session"] and events["frames"] and not sent:
                sent = True
                client.send_task("show me a dry run")
            if any(tk.get("state") == "done" for tk in events["tasks"]):
                break
            time.sleep(0.05)

        assert events["session"], f"No session: status={events['status']} errors={events['errors']}"
        assert events["frames"], f"No frames: status={events['status']} errors={events['errors']}"
        assert not events["errors"], f"Errors: {events['errors']} steps={events['steps']}"
        assert events["session"][0]["provider"] == "fake:demo"
        assert "owner_proof" in events["session"][0]
        assert any(tk.get("state") == "done" for tk in events["tasks"]), f"Tasks: {events['tasks']} status={events['status']}"
        assert events["say"], "Expected say event from fake:demo"
        assert any(st == "done" for _cid, st, _det in events["steps"])
    finally:
        client.stop()
        if srv_loop is not None and stop_ev is not None:
            srv_loop.call_soon_threadsafe(stop_ev.set)
        t.join(timeout=3.0)


def test_overlay_circle_bbox_and_radius_render(monkeypatch):
    """OverlayWindow paints both {x,y,r} and LiveAgent find {x,y,w,h} circle payloads without KeyError."""
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtGui import QImage, QPainter
    from PySide6.QtWidgets import QApplication

    from freefall.win_app.overlay import OverlayWindow

    app = QApplication.instance() or QApplication([])
    overlay = OverlayWindow()
    overlay.resize(640, 480)
    overlay.add_ink_draw({"shape": "circle", "params": {"x": 200, "y": 200, "r": 25, "label": "rad"}}, frame_w=1280, frame_h=720)
    overlay.add_ink_draw({"shape": "circle", "params": {"x": 100, "y": 100, "w": 28, "h": 28, "label": "bbox"}}, frame_w=1280, frame_h=720)
    assert len(overlay._drawings) == 2

    img = QImage(640, 480, QImage.Format.Format_ARGB32)
    painter = QPainter(img)
    try:
        for item in overlay._drawings:
            overlay._paint_draw_item(painter, item, 1.0)
    finally:
        painter.end()

    pix = overlay.grab()
    assert not pix.isNull()
    overlay.close()
    app.processEvents()
