"""Preferences and model presets for the Freefall Windows desktop app."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from ..cli import DEFAULT_PING_MODELS, KEY_ENV_FOR, _key_vendor
from ..config import split_spec

MODEL_PRESETS: list[tuple[str, str, str, str]] = [
    # (label, provider_spec, env_var, notes)
    ("Demo (Offline)", "fake:demo", "", "Scripted dry-run model. Needs no API key or network."),
    (
        "OpenRouter — Gemini 3.1 Flash Lite",
        "openrouter:google/gemini-3.1-flash-lite",
        "OPENROUTER_API_KEY",
        "Fast multimodal model via OpenRouter.",
    ),
    (
        "OpenRouter — Claude Haiku 5.5",
        "openrouter:anthropic/claude-haiku-5.5",
        "OPENROUTER_API_KEY",
        "Anthropic Claude via OpenRouter.",
    ),
    (
        "Google Gemini — 3.1 Flash Lite",
        "gemini:gemini-3.1-flash-lite",
        "GEMINI_API_KEY",
        "Direct Google Gemini API.",
    ),
    (
        "OpenAI — GPT-6 Luna",
        "openai:gpt-6-luna",
        "OPENAI_API_KEY",
        "Direct OpenAI Responses API.",
    ),
    (
        "Anthropic — Claude Haiku 5.5",
        "anthropic:claude-haiku-5-5",
        "ANTHROPIC_API_KEY",
        "Direct Anthropic Messages API.",
    ),
    (
        "DeepSeek — DeepSeek Flash",
        "deepseek:deepseek-flash",
        "DEEPSEEK_API_KEY",
        "Direct DeepSeek API.",
    ),
    (
        "Ollama (Local)",
        "ollama:qwen3-vl:8b",
        "",
        "Local model on http://localhost:11434/v1. Needs no key.",
    ),
    (
        "LM Studio (Local)",
        "lmstudio:local-model",
        "",
        "Local server on http://localhost:1234/v1. Needs no key.",
    ),
]

DECIDER_PRESETS: list[tuple[str, str]] = [
    ("Offline heuristic (local)", "local"),
    ("OpenAI Decisions (openai:gpt-6-luna)", "openai:gpt-6-luna"),
    ("TypeSafe Jev via OpenRouter", "jev:openrouter:typesafe/jev-1.14"),
    ("Structured (same as planner)", "structured"),
]

STT_PRESETS: list[tuple[str, str]] = [
    ("Gemini Speech (gemini:gemini-3.1-flash-lite)", "gemini:gemini-3.1-flash-lite"),
    ("OpenAI Whisper (openai:gpt-4o-mini-transcribe)", "openai:gpt-4o-mini-transcribe"),
    ("DeepSeek ASR (deepseek:asr)", "deepseek:asr"),
    ("Local Whisper Server (whisper-local)", "whisper-local"),
]

SUPPORTED_KEY_ENVS: tuple[str, ...] = (
    "OPENROUTER_API_KEY",
    "OPENAI_API_KEY",
    "GEMINI_API_KEY",
    "ANTHROPIC_API_KEY",
    "DEEPSEEK_API_KEY",
    "AI_GATEWAY_API_KEY",
    "TYPESAFE_API_KEY",
)


def data_root() -> Path:
    """Return the Freefall data directory, honoring FREEFALL_DATA_DIR."""
    override = os.environ.get("FREEFALL_DATA_DIR", "").strip()
    if override:
        return Path(override)
    return Path.home() / ".freefall"


def prefs_path() -> Path:
    return data_root() / "windows-app.json"


def brain_log_path() -> Path:
    return data_root() / "brain.log"


def provider_key_env(spec: str) -> str | None:
    """Return the primary environment variable name required by ``spec``."""
    vendor = _key_vendor(spec)
    if vendor is None:
        return None
    return KEY_ENV_FOR.get(vendor, f"{vendor.upper()}_API_KEY")


def provider_display_name(spec: str) -> str:
    """Friendly provider name for UI badges and disclosures."""
    vendor, _ = split_spec(spec)
    return {
        "fake": "Demo (Offline)",
        "openrouter": "OpenRouter",
        "openai": "OpenAI",
        "anthropic": "Anthropic",
        "gemini": "Google Gemini",
        "google": "Google Gemini",
        "deepseek": "DeepSeek",
        "vercel": "Vercel AI Gateway",
        "ollama": "Ollama (Local)",
        "lmstudio": "LM Studio (Local)",
        "vllm": "vLLM (Local)",
        "openai-compatible": "Local Server",
    }.get(vendor, vendor.title() or "Unknown")


def is_local_provider(spec: str) -> bool:
    vendor, _ = split_spec(spec)
    return vendor in {"fake", "ollama", "lmstudio", "vllm", "openai-compatible"}


def default_stt_for_provider(spec: str) -> str | None:
    """Return a matching STT spec when a vendor provides both planning and speech."""
    vendor, _ = split_spec(spec)
    if vendor in {"gemini", "google", "gemini-live", "gemini-computer-use"}:
        return "gemini:gemini-3.1-flash-lite"
    if vendor == "deepseek":
        return "deepseek:asr"
    if vendor in {"openai", "openai-realtime", "openai-responses"}:
        return "openai:gpt-4o-mini-transcribe"
    return None


@dataclass
class WindowsAppPrefs:
    onboarded: bool = False
    disclosure_accepted: bool = False
    disclosure_provider: str = ""
    provider: str = "fake:demo"
    decider: str = "local"
    stt: str = "openai:gpt-4o-mini-transcribe"
    stt_language: str = ""
    live_provider: str = "gemini-live:gemini-4-live"
    live_auto_start: bool = True
    continuous_voice: bool = False
    mode: str = "dry-run"
    drive_consent: bool = False
    confirm_risky: bool = True
    countdown_s: int = 10
    max_turns: int = 24
    max_seconds: int = 300
    show_buddy: bool = True
    follow_cursor: bool = True
    drawing_on: bool = True
    drawings_visible: bool = False
    auto_start_brain: bool = True
    brain_url: str = "ws://127.0.0.1:8765/v1/session"
    memory_enabled: bool = False
    memory_text: str = ""
    hotkey_toggle: str = "ctrl+shift+space"
    speak_replies: bool = False
    recent_prompts: list[str] = field(default_factory=list)

    @classmethod
    def load(cls, path: Path | None = None) -> "WindowsAppPrefs":
        target = path or prefs_path()
        if not target.exists():
            return cls()
        try:
            raw: dict[str, Any] = json.loads(target.read_text(encoding="utf-8"))
        except Exception:
            return cls()
        if not isinstance(raw, dict):
            return cls()
        known = {f.name for f in cls.__dataclass_fields__.values()}
        filtered = {k: v for k, v in raw.items() if k in known}
        prefs = cls(**filtered)
        if prefs.mode not in {"dry-run", "drive", "guide"}:
            prefs.mode = "dry-run"
        if prefs.mode == "drive" and not prefs.drive_consent:
            prefs.mode = "dry-run"
        prefs.countdown_s = max(3, min(60, int(prefs.countdown_s or 10)))
        prefs.max_turns = max(6, min(100, int(getattr(prefs, "max_turns", 24) or 24)))
        prefs.max_seconds = max(30, min(900, int(getattr(prefs, "max_seconds", 300) or 300)))
        if not isinstance(prefs.recent_prompts, list):
            prefs.recent_prompts = []
        prefs.recent_prompts = [str(p) for p in prefs.recent_prompts[:12] if isinstance(p, str)]
        return prefs

    def save(self, path: Path | None = None) -> None:
        target = path or prefs_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(asdict(self), indent=2)
        target.write_text(payload, encoding="utf-8")

    def remember_prompt(self, text: str) -> None:
        clean = text.strip()
        if not clean:
            return
        items = [p for p in self.recent_prompts if p != clean]
        items.insert(0, clean)
        self.recent_prompts = items[:10]
        self.save()

    def effective_decider(self) -> str:
        if self.decider == "structured":
            return "local" if is_local_provider(self.provider) else f"structured:{self.provider}"
        return self.decider


__all__ = [
    "DECIDER_PRESETS",
    "DEFAULT_PING_MODELS",
    "MODEL_PRESETS",
    "STT_PRESETS",
    "SUPPORTED_KEY_ENVS",
    "WindowsAppPrefs",
    "brain_log_path",
    "data_root",
    "is_local_provider",
    "prefs_path",
    "provider_display_name",
    "provider_key_env",
]
