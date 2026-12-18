"""Brain process launcher and v1 WebSocket client for the Windows GUI app."""

from __future__ import annotations

import asyncio
import base64
import ctypes
import hashlib
import hmac
import json
import os
import secrets
import socket
import struct
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from PIL import Image
from PySide6.QtCore import QObject, Signal

from .. import draw
from .._win32 import ensure_dpi_aware
from ..act.events import HeldState, OSEvent, plan_events
from ..act.executor import INPUT_VERBS, Executor
from ..act.interrupt import UserInputMonitor
from ..act.mapping import Mapping
from ..act.windows import WindowsBackend
from ..audio.vad import EnergyVAD
from ..capture.backends import MSSBackend
from ..capture.displays import list_displays, pick_display
from ..capture.displays_win import cursor_position
from ..capture.gate import ChangeGate, encode_jpeg
from ..clock import SessionClock
from ..commands import GUIDE_VERBS, MUTATING, parse_line
from ..config import split_spec
from ..safety.killswitch import KillSwitch
from ..types import Frame
from . import win_cred
from .prefs import SUPPORTED_KEY_ENVS, WindowsAppPrefs, brain_log_path, data_root, provider_key_env
from .win_open import execute_open

HEADER = struct.Struct(">BdI")
OWNER_APP_ROLE = b"freefall owner app\n"
OWNER_BRAIN_ROLE = b"freefall owner brain\n"


def _port_open(host: str, port: int, timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _parse_ws_host_port(url: str) -> tuple[str, int]:
    parsed = urlparse(url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme == "wss" else 8765)
    return host, port


def _foreground_window_title() -> str | None:
    if sys.platform != "win32":
        return None
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return None
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return None
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        return title[:120] if title else None
    except Exception:
        return None


def _owner_proof(token: str, role: bytes, nonce: str) -> str:
    return hmac.new(token.encode(), role + nonce.encode(), hashlib.sha256).hexdigest()


@dataclass
class TaskStep:
    cmd_id: str
    line: str
    status: str = "pending"  # pending | running | done | denied | error
    detail: str = ""
    clocks: dict[str, float | None] = field(default_factory=dict)


@dataclass
class TaskItem:
    task_id: int | str
    title: str
    state: str
    notes: list[str] = field(default_factory=list)
    origin: str = "user"
    mode: str = "dry-run"
    started_at: float = field(default_factory=time.time)
    ended_at: float | None = None
    steps: list[TaskStep] = field(default_factory=list)


class BrainLauncher:
    """Starts and stops the local ``freefall serve`` subprocess when needed."""

    def __init__(self) -> None:
        self.process: subprocess.Popen | None = None
        self.owner_token: str | None = None
        self._log_file = None

    def is_running(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def _build_env(self, prefs: WindowsAppPrefs) -> tuple[dict[str, str], str]:
        env = dict(os.environ)
        supplied: list[str] = []
        for var in SUPPORTED_KEY_ENVS:
            secret = win_cred.read_key(var)
            if secret:
                env[var] = secret
                supplied.append(var)
            elif env.get(var):
                supplied.append(var)
        req_var = provider_key_env(prefs.provider)
        if req_var and req_var not in supplied:
            secret = win_cred.read_key(req_var)
            if secret:
                env[req_var] = secret
                supplied.append(req_var)
        token = secrets.token_hex(32)
        env["FREEFALL_OWNER_TOKEN"] = token
        env["FREEFALL_APP_KEYS"] = ",".join(supplied)
        env["FREEFALL_DATA_DIR"] = str(data_root())
        env["FREEFALL_EXIT_WITH_APP"] = "1"
        env["FREEFALL_LIVE_PROVIDER"] = prefs.live_provider
        env.setdefault("FREEFALL_MAX_TURNS", str(prefs.max_turns))
        env.setdefault("FREEFALL_MAX_SECONDS", str(float(prefs.max_seconds)))
        if prefs.provider.startswith(("gemini:", "google:")) and not env.get("FREEFALL_GROUNDER"):
            env["FREEFALL_GROUNDER"] = "gemini:gemini-2.5-flash"
        return env, token

    def ensure_running(self, prefs: WindowsAppPrefs) -> tuple[bool, str | None, str | None]:
        """Ensure a brain is listening at ``prefs.brain_url``.

        Returns ``(started_by_us, owner_token, note)``.
        """
        host, port = _parse_ws_host_port(prefs.brain_url)
        if _port_open(host, port):
            if self.is_running():
                return True, self.owner_token, None
            return False, None, None

        if not prefs.auto_start_brain:
            return False, None, f"Brain is not listening on {host}:{port}."

        if host not in {"127.0.0.1", "localhost", "::1"}:
            return False, None, f"Remote brain {prefs.brain_url} is unreachable."

        self.stop()
        log_path = brain_log_path()
        log_path.parent.mkdir(parents=True, exist_ok=True)
        runs_dir = data_root() / "runs"
        runs_dir.mkdir(parents=True, exist_ok=True)

        env, token = self._build_env(prefs)
        cmd = [
            sys.executable,
            "-m",
            "freefall.cli",
            "serve",
            "--host",
            host,
            "--port",
            str(port),
            "--provider",
            prefs.provider,
            "--decider",
            prefs.effective_decider(),
            "--stt",
            prefs.stt,
            "--runs-dir",
            str(runs_dir),
        ]
        if prefs.stt_language:
            cmd += ["--stt-language", prefs.stt_language]

        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self._log_file = open(log_path, "a", encoding="utf-8", errors="replace")
        self.process = subprocess.Popen(
            cmd,
            env=env,
            stdin=subprocess.PIPE,
            stdout=self._log_file,
            stderr=subprocess.STDOUT,
            creationflags=creation_flags,
        )
        self.owner_token = token

        deadline = time.monotonic() + 12.0
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                return False, None, f"Brain exited early (see {log_path})."
            if _port_open(host, port, timeout=0.2):
                return True, token, None
            time.sleep(0.15)
        self.stop()
        return False, None, f"Brain did not answer on {host}:{port} in time."

    def stop(self) -> None:
        proc = self.process
        self.process = None
        self.owner_token = None
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                proc.kill()
        if self._log_file is not None:
            try:
                self._log_file.close()
            except Exception:
                pass
            self._log_file = None


class BrainClient(QObject):
    """Background WebSocket session, screen streamer, and Windows executor."""

    status_changed = Signal(str, str)  # connection_state ("off"|"connecting"|"connected"|"unreachable"), note
    label_changed = Signal(str)  # "Ready", "Thinking", "Working", "Waiting for you", "Paused", "Listening"
    session_info = Signal(dict)  # provider, decider, voice_local
    task_updated = Signal(dict)
    step_started = Signal(str, str, str)  # cmd_id, line, mode
    step_finished = Signal(str, str, str)  # cmd_id, status, detail
    clock_reported = Signal(dict)
    say_received = Signal(str)
    answer_received = Signal(str)
    error_received = Signal(str, str)  # code, message
    confirm_requested = Signal(str, str, float)  # confirm_id, summary, countdown_s
    safety_target = Signal(str, dict, bool)  # cmd_id, target_dict, withdrawn
    draw_command = Signal(dict)  # {verb, args, frame_w, frame_h}
    ink_draw = Signal(dict)  # raw ink.draw payload
    copy_image_requested = Signal(str)  # base64 PNG
    esc_cleared_drawings = Signal()
    voice_level = Signal(float)
    recording_changed = Signal(bool)
    continuous_changed = Signal(bool)
    live_state_changed = Signal(bool, str, str)  # on, provider, error
    live_transcript = Signal(str, str, bool)  # role, text, final
    frame_size_changed = Signal(int, int)

    def __init__(self, prefs: WindowsAppPrefs, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.prefs = prefs
        self.launcher = BrainLauncher()
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._ws = None
        self._stop_flag = threading.Event()
        self._reconnect_event: asyncio.Event | None = None
        self._clock = SessionClock()
        self._killswitch = KillSwitch()
        self._monitor: UserInputMonitor | None = None
        self._win_backend: WindowsBackend | None = None
        self._executor: Executor | None = None
        self._last_frame: Frame | None = None
        self._last_display = None
        self._frame_lock = threading.Lock()
        self._active_task = False
        self._executing_commands = False
        self._awaiting_confirm = False
        self._audio_recording = False
        self._continuous_voice = False
        self._live_on = False
        self._for_live = False
        self._vad: EnergyVAD | None = None
        self._vad_in_speech = False
        self._audio_stream = None
        self._out_stream = None
        self._audio_seq = 0
        self._last_esc_t = 0.0

    def _set_status(self, state: str, note: str) -> None:
        self.status_changed.emit(state, note)

    def start(self) -> None:
        if not self.prefs.disclosure_accepted:
            self._set_status("off", "Accept the data disclosure in onboarding to connect.")
            return
        if self._thread is not None and self._thread.is_alive():
            self.reconnect()
            return
        self._stop_flag.clear()
        self._thread = threading.Thread(target=self._run_thread, name="freefall-client", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_flag.set()
        self._live_on = False
        self._continuous_voice = False
        self.stop_voice_capture(send_end=False)
        self._close_output_audio()
        if self._loop is not None and self._ws is not None:
            asyncio.run_coroutine_threadsafe(self._close_ws(), self._loop)
        if self._loop is not None and self._reconnect_event is not None:
            self._loop.call_soon_threadsafe(self._reconnect_event.set)
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None
        self.launcher.stop()
        self._set_status("off", "Disconnected")

    def restart_brain_and_reconnect(self) -> None:
        self.launcher.stop()
        if not self.prefs.disclosure_accepted:
            self._set_status("off", "Accept the data disclosure first.")
            return
        if self._thread is None or not self._thread.is_alive():
            self.start()
        else:
            self.reconnect()

    def reconnect(self) -> None:
        if not self.prefs.disclosure_accepted:
            return
        if self._thread is None or not self._thread.is_alive():
            self.start()
            return
        if self._loop is not None:
            asyncio.run_coroutine_threadsafe(self._close_ws(), self._loop)
            if self._reconnect_event is not None:
                self._loop.call_soon_threadsafe(self._reconnect_event.set)

    def update_prefs(self, prefs: WindowsAppPrefs, *, restart_brain: bool = False, reconnect: bool = True) -> None:
        self.prefs = prefs
        if restart_brain:
            self.restart_brain_and_reconnect()
        elif reconnect:
            self.reconnect()

    # -------------------------------------------------------- UI -> Brain actions
    def send_task(self, text: str, *, replay: bool = False) -> None:
        clean = text.strip()
        if not clean:
            return
        if not replay:
            self.prefs.remember_prompt(clean)
        payload: dict[str, Any] = {"text": clean}
        if replay:
            payload["replay"] = True
        self._send_json("input.text.append", payload)

    def stop_task(self) -> None:
        self._killswitch.trigger("stopped by user")
        if self._executor is not None:
            try:
                self._executor.release_all()
            except Exception:
                pass
        self._send_json("computer.input.nack", {"scope": "escape", "cmd_ids": [], "released": []})

    def send_confirm_reply(self, confirm_id: str, approved: bool) -> None:
        self._awaiting_confirm = False
        self._send_json("confirm.reply", {"confirm_id": confirm_id, "approved": bool(approved)})

    def send_answer_insert(self, text: str) -> None:
        if text.strip():
            self._send_json("answer.insert", {"text": text})

    def send_draw_event(self, kind: str, ids: list[str] | None = None, by: str = "user") -> None:
        if "draw" not in self._capabilities():
            return
        data: dict[str, Any] = {"kind": kind, "by": by}
        if ids:
            data["ids"] = ids
        self._send_json("draw.event", data)

    def send_task_action(self, action: str, task_id: int | str) -> None:
        if action in {"task.activate", "task.dismiss", "task.finish"}:
            self._send_json(action, {"task_id": task_id})

    def send_memory(self) -> None:
        text = self.prefs.memory_text.strip() if self.prefs.memory_enabled else ""
        self._send_json("memory.set", {"text": text[:2000]})

    # ------------------------------------------------------------ Voice & Live
    @staticmethod
    def voice_available() -> bool:
        try:
            import sounddevice  # noqa: F401

            return True
        except Exception:
            return False

    def _send_audio_pcm(self, pcm: bytes) -> None:
        if self._loop is None or self._ws is None or not pcm:
            return
        self._audio_seq += 1
        packet = HEADER.pack(2, self._clock.now(), self._audio_seq) + pcm
        asyncio.run_coroutine_threadsafe(self._send_bytes(packet), self._loop)

    def _play_voice_out(self, pcm: bytes) -> None:
        if not self.prefs.speak_replies or not pcm:
            return
        try:
            import sounddevice as sd

            if self._out_stream is None:
                self._out_stream = sd.RawOutputStream(samplerate=24000, channels=1, dtype="int16")
                self._out_stream.start()
            self._out_stream.write(pcm)
        except Exception:
            self._close_output_audio()

    def _close_output_audio(self) -> None:
        stream = self._out_stream
        self._out_stream = None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass

    def start_live(self) -> tuple[bool, str | None]:
        if not self._ws:
            return False, "Not connected to brain."
        if self._live_on:
            return True, None
        self.stop_voice_capture(send_end=False)
        ok, err = self.start_voice_capture(continuous=False, for_live=True)
        if not ok:
            return False, err
        self._send_json(
            "live.start",
            {"provider": self.prefs.live_provider, "speak": bool(self.prefs.speak_replies)},
        )
        return True, None

    def stop_live(self) -> None:
        was_live = self._live_on
        self._live_on = False
        self._send_json("live.stop", {})
        self.stop_voice_capture(send_end=False)
        self._close_output_audio()
        if was_live:
            self.live_state_changed.emit(False, self.prefs.live_provider, "")

    def start_continuous_voice(self) -> tuple[bool, str | None]:
        if self._continuous_voice and self._audio_recording:
            return True, None
        self.stop_voice_capture(send_end=False)
        ok, err = self.start_voice_capture(continuous=True, for_live=False)
        if ok:
            self._continuous_voice = True
            self.continuous_changed.emit(True)
        return ok, err

    def stop_continuous_voice(self) -> None:
        was = self._continuous_voice
        self._continuous_voice = False
        self.stop_voice_capture(send_end=False)
        if was:
            self.continuous_changed.emit(False)

    def start_voice_capture(self, *, continuous: bool = False, for_live: bool = False) -> tuple[bool, str | None]:
        if self._audio_recording:
            return True, None
        if not self._ws:
            return False, "Not connected to brain."
        try:
            import sounddevice as sd
        except Exception:
            return False, "Install voice support: pip install -e '.[voice]'"

        self._audio_recording = True
        self._for_live = bool(for_live)
        self._audio_seq = 0
        self._vad = (
            EnergyVAD(rate=24000, min_db=-38.0, margin_db=14.0, hangover_ms=500, start_ms=100)
            if (continuous and not for_live)
            else None
        )
        self._vad_in_speech = False
        self.recording_changed.emit(True)

        def callback(indata, frames, _time_info, _status) -> None:
            if not self._audio_recording or self._loop is None or self._ws is None:
                return
            pcm = bytes(indata)
            peak = 0
            for i in range(0, min(len(pcm), 400), 2):
                sample = int.from_bytes(pcm[i : i + 2], "little", signed=True)
                val = abs(sample)
                if val > peak:
                    peak = val
            self.voice_level.emit(min(1.0, peak / 22000.0))

            if self._for_live:
                if self._live_on:
                    self._send_audio_pcm(pcm)
                return

            if self._vad is not None:
                events = self._vad.feed(pcm, emit_speech=False)
                sent_full = False
                for ev in events:
                    if ev.kind == "start":
                        self._vad_in_speech = True
                        pre = self._vad.utterance()
                        if pre:
                            self._send_audio_pcm(pre)
                            sent_full = True
                    elif ev.kind == "end":
                        if not sent_full and self._vad_in_speech:
                            self._send_audio_pcm(pcm)
                        self._vad_in_speech = False
                        self._send_json("input.audio.end", {})
                        return
                if self._vad_in_speech and not sent_full:
                    self._send_audio_pcm(pcm)
                return

            self._send_audio_pcm(pcm)

        try:
            self._audio_stream = sd.RawInputStream(
                samplerate=24000,
                channels=1,
                dtype="int16",
                blocksize=2400,
                callback=callback,
            )
            self._audio_stream.start()
            return True, None
        except Exception as exc:
            self._audio_recording = False
            self._audio_stream = None
            self._vad = None
            self._vad_in_speech = False
            self.recording_changed.emit(False)
            return False, f"Microphone error: {exc}"

    def stop_voice_capture(self, *, send_end: bool = True) -> None:
        was_recording = self._audio_recording
        was_vad = self._vad is not None and self._vad_in_speech
        self._audio_recording = False
        self._continuous_voice = False
        self._for_live = False
        self._vad = None
        self._vad_in_speech = False
        stream = self._audio_stream
        self._audio_stream = None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass
        if was_recording:
            self.recording_changed.emit(False)
            self.continuous_changed.emit(False)
            self.voice_level.emit(0.0)
            if send_end or was_vad:
                self._send_json("input.audio.end", {})

    # ------------------------------------------------------------ Async internals
    def _capabilities(self) -> list[str]:
        caps = ["live"]
        if self.prefs.speak_replies:
            caps.append("voice.out")
        if self.prefs.drawing_on:
            caps.append("draw")
        return caps

    def _send_json(self, event_type: str, data: dict[str, Any]) -> None:
        if self._loop is None or self._ws is None:
            return
        msg = json.dumps({"type": event_type, "data": data}, allow_nan=False)
        asyncio.run_coroutine_threadsafe(self._send_text(msg), self._loop)

    async def _send_text(self, text: str) -> None:
        if self._ws is not None:
            try:
                await self._ws.send(text)
            except Exception:
                pass

    async def _send_bytes(self, payload: bytes) -> None:
        if self._ws is not None:
            try:
                await self._ws.send(payload)
            except Exception:
                pass

    async def _close_ws(self) -> None:
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None

    def _run_thread(self) -> None:
        ensure_dpi_aware()
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._reconnect_event = asyncio.Event()
        try:
            loop.run_until_complete(self._main_loop())
        finally:
            self._stop_input_monitor()
            loop.close()
            self._loop = None

    def _start_input_monitor(self) -> None:
        if self._monitor is not None:
            return
        loop = self._loop

        def on_user_input(kind: str, _keycode: int | None = None, _at: float | None = None) -> None:
            # Takeover stops Drive mode while commands are executing (not while
            # waiting on a confirmation pill or before execution starts).
            if self._awaiting_confirm:
                return
            if self._executing_commands and self.prefs.mode == "drive":
                if kind == "mouse_move":
                    return  # pointer jitter alone shouldn't abort; clicks/keys/scrolls or Escx2 do
                self._killswitch.trigger(f"user {kind}")
                if self._executor is not None:
                    self._executor.release_all()
                if loop is not None:
                    loop.call_soon_threadsafe(
                        lambda: self._send_json(
                            "computer.input.nack",
                            {"scope": "user-input", "cmd_ids": [], "released": []},
                        )
                    )

        def on_kill() -> None:
            if self._executor is not None:
                self._executor.release_all()
            if loop is not None:
                loop.call_soon_threadsafe(
                    lambda: self._send_json(
                        "computer.input.nack",
                        {"scope": "escape", "cmd_ids": [], "released": []},
                    )
                )

        self._monitor = UserInputMonitor(self._killswitch, on_user_input=on_user_input, on_kill=on_kill).start()

    def _stop_input_monitor(self) -> None:
        if self._monitor is not None:
            try:
                self._monitor.stop()
            except Exception:
                pass
            self._monitor = None

    async def _main_loop(self) -> None:
        import websockets

        self._win_backend = WindowsBackend()
        self._start_input_monitor()

        while not self._stop_flag.is_set():
            if not self.prefs.disclosure_accepted:
                self._set_status("off", "Accept the disclosure first.")
                await asyncio.sleep(0.5)
                continue

            self._set_status("connecting", "Starting brain...")
            started, owner_token, note = await asyncio.to_thread(self.launcher.ensure_running, self.prefs)
            if note:
                self._set_status("unreachable", note)
                await self._wait_reconnect(3.0)
                continue

            try:
                async with websockets.connect(self.prefs.brain_url, max_size=16 * 1024 * 1024) as ws:
                    self._ws = ws
                    self._clock = SessionClock()
                    self._killswitch = KillSwitch()
                    if self._monitor is not None:
                        self._monitor.killswitch = self._killswitch
                    self._executor = Executor(self._win_backend, self._clock, self._killswitch, live=True)

                    await self._handshake(ws, owner_token if started else None)
                    self._set_status("connected", "Connected")
                    if self.prefs.memory_enabled and self.prefs.memory_text.strip():
                        self.send_memory()

                    capture_task = asyncio.create_task(self._stream_frames(ws))
                    state_task = asyncio.create_task(self._stream_state(ws))
                    try:
                        await self._recv_loop(ws)
                    finally:
                        capture_task.cancel()
                        state_task.cancel()
                        await asyncio.gather(capture_task, state_task, return_exceptions=True)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                self._set_status("unreachable", f"Connection error: {exc}")
            finally:
                self._ws = None
                self._active_task = False

            if not self._stop_flag.is_set():
                await self._wait_reconnect(1.5)

    async def _wait_reconnect(self, seconds: float) -> None:
        if self._reconnect_event is None:
            await asyncio.sleep(seconds)
            return
        self._reconnect_event.clear()
        try:
            await asyncio.wait_for(self._reconnect_event.wait(), timeout=seconds)
        except TimeoutError:
            pass

    async def _handshake(self, ws, owner_token: str | None) -> None:
        displays = list_displays()
        disp_payload = [
            {
                "id": d.display_id,
                "width_pt": d.width_pt,
                "height_pt": d.height_pt,
                "scale": d.scale,
                "origin": [d.x, d.y],
            }
            for d in displays
        ]
        modes = ["dry-run", "guide"]
        if self.prefs.drive_consent:
            modes.append("drive")
        mode = self.prefs.mode if self.prefs.mode in modes else "dry-run"
        payload: dict[str, Any] = {
            "client": "Freefall-Windows/0.2",
            "platform": "windows",
            "displays": disp_payload,
            "modes": modes,
            "mode": mode,
            "capture": "screen",
            "drive_consent": bool(self.prefs.drive_consent),
            "confirmations": bool(self.prefs.confirm_risky),
            "capabilities": self._capabilities(),
        }
        nonce = None
        if owner_token:
            nonce = secrets.token_hex(24)
            payload["owner_nonce"] = nonce
            payload["owner_proof"] = _owner_proof(owner_token, OWNER_APP_ROLE, nonce)
        await ws.send(json.dumps({"type": "session.create", "data": payload}))

        raw = await asyncio.wait_for(ws.recv(), timeout=5.0)
        msg = json.loads(raw)
        if msg.get("type") != "session.created":
            raise RuntimeError(f"Expected session.created, got {msg.get('type')}")
        data = msg.get("data", {})
        if owner_token and nonce:
            expected = _owner_proof(owner_token, OWNER_BRAIN_ROLE, nonce)
            got = data.get("owner_proof", "")
            if not hmac.compare_digest(str(got), expected):
                raise RuntimeError("Brain failed owner verification.")
        self.session_info.emit(data)

    async def _stream_frames(self, ws) -> None:
        backend = MSSBackend()
        display = pick_display(0)
        self._last_display = display
        gate = ChangeGate(threshold=1.5, heartbeat_s=2.0)
        seq = 0
        while not self._stop_flag.is_set() and self._ws is ws:
            t_start = self._clock.now()
            try:
                img: Image.Image = await asyncio.to_thread(backend.grab, display, 1280)
                keep, _changed, _score = gate.check(img, t_start)
                if keep:
                    jpeg = encode_jpeg(img, quality=75)
                    seq += 1
                    ts = self._clock.now()
                    frame = Frame(
                        seq=seq,
                        t=ts,
                        width=img.width,
                        height=img.height,
                        jpeg=jpeg,
                        meta={"display": display.display_id, "scale": display.scale, "captured": t_start},
                    )
                    with self._frame_lock:
                        prev = self._last_frame
                        self._last_frame = frame
                    if prev is None or (prev.width, prev.height) != (img.width, img.height):
                        self.frame_size_changed.emit(img.width, img.height)
                    await ws.send(HEADER.pack(1, ts, seq) + jpeg)
                    await ws.send(
                        json.dumps(
                            {
                                "type": "media.frame.meta",
                                "data": {
                                    "seq": seq,
                                    "width": img.width,
                                    "height": img.height,
                                    "display": display.display_id,
                                    "scale": display.scale,
                                    "captured": t_start,
                                },
                            }
                        )
                    )
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            await asyncio.sleep(0.5 if self._active_task else 1.0)

    async def _stream_state(self, ws) -> None:
        last_sent: tuple[str | None, int, int, bool] | None = None
        while not self._stop_flag.is_set() and self._ws is ws:
            try:
                front = _foreground_window_title()
                px, py = cursor_position()
                snap = (front, round(px / 8), round(py / 8), bool(self.prefs.drive_consent))
                if snap != last_sent:
                    last_sent = snap
                    await ws.send(
                        json.dumps(
                            {
                                "type": "client.state",
                                "data": {
                                    "held": [],
                                    "frontmost_app": front,
                                    "pointer": {"x": px, "y": py},
                                    "drive_consent": bool(self.prefs.drive_consent),
                                },
                            }
                        )
                    )
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            await asyncio.sleep(0.4)

    async def _recv_loop(self, ws) -> None:
        async for raw in ws:
            if isinstance(raw, bytes):
                if len(raw) > HEADER.size:
                    kind, _ts, _seq = HEADER.unpack_from(raw)
                    if kind == 3:
                        await asyncio.to_thread(self._play_voice_out, raw[HEADER.size :])
                continue
            event = json.loads(raw)
            etype = event.get("type")
            data = event.get("data", {})
            if etype == "computer.label.updated":
                label = str(data.get("label", "Ready"))
                self._active_task = label in {"Thinking", "Working", "Waiting for you"}
                self._awaiting_confirm = label == "Waiting for you"
                if label in {"Thinking", "Ready", "Listening"}:
                    self._killswitch = KillSwitch()
                    if self._monitor is not None:
                        self._monitor.killswitch = self._killswitch
                    if self._executor is not None:
                        self._executor.killswitch = self._killswitch
                self.label_changed.emit(label)
            elif etype == "task.updated":
                self.task_updated.emit(data)
            elif etype == "clock.report":
                self.clock_reported.emit(data)
            elif etype == "say":
                self.say_received.emit(str(data.get("text", "")))
            elif etype == "error":
                self.error_received.emit(str(data.get("code", "error")), str(data.get("message", "")))
            elif etype == "confirm.request":
                self._awaiting_confirm = True
                self.confirm_requested.emit(
                    str(data.get("confirm_id", "")),
                    str(data.get("summary", "Allow action?")),
                    float(data.get("countdown_s", self.prefs.countdown_s)),
                )
            elif etype == "computer.safety.started":
                if "target" in data:
                    self.safety_target.emit(str(data.get("cmd_id", "")), dict(data["target"]), False)
            elif etype == "computer.safety.finished":
                if data.get("withdrawn"):
                    self.safety_target.emit(str(data.get("cmd_id", "")), {}, True)
            elif etype == "ink.draw":
                self.ink_draw.emit(data)
            elif etype == "live.state":
                on = bool(data.get("on"))
                prov = str(data.get("provider") or "")
                err = str(data.get("error") or "")
                self._live_on = on
                if not on:
                    self.stop_voice_capture(send_end=False)
                    self._close_output_audio()
                self.live_state_changed.emit(on, prov, err)
            elif etype == "live.transcript":
                self.live_transcript.emit(
                    str(data.get("role", "agent")),
                    str(data.get("text", "")),
                    bool(data.get("final", False)),
                )
            elif etype == "live.activity":
                who = data.get("who")
                active = bool(data.get("active"))
                if active and who in {"agent", "user"}:
                    next_label = "Working" if who == "agent" else "Listening"
                    self.label_changed.emit(next_label)
            elif etype == "computer.commands":
                await self._handle_commands(ws, data.get("cmds", []))

    async def _handle_commands(self, ws, cmds: list[dict[str, Any]]) -> None:
        results: list[dict[str, Any]] = []
        with self._frame_lock:
            frame = self._last_frame
        display = self._last_display or pick_display(0)

        self._executing_commands = True
        try:
            for item in cmds:
                cmd_id = str(item.get("cmd_id", ""))
                line = str(item.get("line", ""))
                mode = str(item.get("mode") or self.prefs.mode)
                target = item.get("target")
                self.step_started.emit(cmd_id, line, mode)

                res = await self._execute_one(item, line, mode, frame, display)
                results.append(res)
                status = "done" if res["ok"] else "error"
                detail = res.get("error") or (res.get("observed", {}) or {}).get("via", "")
                self.step_finished.emit(cmd_id, status, str(detail))
        finally:
            self._executing_commands = False

        await ws.send(json.dumps({"type": "computer.command.results", "data": {"results": results}}))

    async def _execute_one(
        self,
        item: dict[str, Any],
        line: str,
        mode: str,
        frame: Frame | None,
        display,
    ) -> dict[str, Any]:
        cmd_id = str(item.get("cmd_id", ""))
        at = self._clock.now()
        fw = frame.width if frame is not None else int(display.width_pt)
        fh = frame.height if frame is not None else int(display.height_pt)

        try:
            cmd = parse_line(line, width=fw, height=fh)
        except Exception as exc:
            return {"cmd_id": cmd_id, "ok": False, "at": at, "error": f"bad_command: {exc}"}

        if cmd is None:
            return {"cmd_id": cmd_id, "ok": True, "at": at, "observed": {"via": "noop"}}

        # Drawing & guide commands (never inject OS input)
        if cmd.verb in draw.ALL_DRAW_VERBS or cmd.verb == "point_at":
            if cmd.verb == "answer":
                text = str(cmd.args.get("text", "")).strip()
                if text:
                    self.answer_received.emit(text)
            self.draw_command.emit({"verb": cmd.verb, "args": dict(cmd.args), "frame_w": fw, "frame_h": fh})
            return {"cmd_id": cmd_id, "ok": True, "at": self._clock.now(), "observed": {"via": "overlay"}}

        if cmd.verb in {"say", "done", "note", "task", "inspect"}:
            return {"cmd_id": cmd_id, "ok": True, "at": self._clock.now(), "observed": {"via": "noop"}}

        # Guide mode never acts
        if mode == "guide" and cmd.verb not in GUIDE_VERBS:
            return {"cmd_id": cmd_id, "ok": False, "at": at, "error": "guide_mode: Guide never acts"}

        if cmd.verb == "open":
            try:
                target_text = cmd.args["text"].strip()
                msg = await asyncio.to_thread(execute_open, target_text, dry_run=(mode != "drive"))
                via = "hid-events" if mode == "drive" else "dry-run"
                if mode == "drive":
                    is_url = target_text.lower().startswith(("http://", "https://", "mailto:", "ms-settings:"))
                    opened_label = target_text if is_url else (Path(target_text).stem or target_text)
                else:
                    opened_label = msg
                return {
                    "cmd_id": cmd_id,
                    "ok": True,
                    "at": self._clock.now(),
                    "observed": {"via": via, "opened_app": opened_label},
                }
            except ValueError as exc:
                return {"cmd_id": cmd_id, "ok": False, "at": at, "error": str(exc)}
            except Exception as exc:
                return {"cmd_id": cmd_id, "ok": False, "at": at, "error": f"open_not_found: {exc}"}

        if cmd.verb == "copy":
            img_info = item.get("image") or {}
            png_b64 = img_info.get("png")
            if mode == "drive" and png_b64:
                self.copy_image_requested.emit(str(png_b64))
            via = "hid-events" if mode == "drive" else "dry-run"
            return {"cmd_id": cmd_id, "ok": True, "at": self._clock.now(), "observed": {"via": via}}

        if cmd.verb not in INPUT_VERBS:
            return {"cmd_id": cmd_id, "ok": True, "at": self._clock.now(), "observed": {"via": "noop"}}

        map_frame = Frame(
            seq=frame.seq if frame else 0,
            t=frame.t if frame else 0.0,
            width=fw,
            height=fh,
            jpeg=b"",
            display=display,
        )

        if mode != "drive":
            # Dry-run: plan events without posting OS input
            mapping = Mapping.for_frame(map_frame)
            try:
                events = plan_events(cmd, mapping, HeldState())
            except Exception as exc:
                return {"cmd_id": cmd_id, "ok": False, "at": at, "error": f"bad_command: {exc}"}
            return {
                "cmd_id": cmd_id,
                "ok": True,
                "at": self._clock.now(),
                "observed": {"via": "dry-run", "planned": [ev.kind for ev in events]},
            }

        # Drive mode: real Windows SendInput
        if not self.prefs.drive_consent:
            return {"cmd_id": cmd_id, "ok": False, "at": at, "error": "drive_consent required"}
        if self._executor is None:
            return {"cmd_id": cmd_id, "ok": False, "at": at, "error": "no executor"}
        res = await self._executor.execute(cmd, map_frame)
        if res.error:
            return {"cmd_id": cmd_id, "ok": False, "at": self._clock.now(), "error": res.error}
        return {"cmd_id": cmd_id, "ok": True, "at": self._clock.now(), "observed": {"via": "hid-events"}}
