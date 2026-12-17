"""Safe target resolution for ``open "..."`` commands on Windows."""

from __future__ import annotations

import os
import shutil
import subprocess
import webbrowser
from pathlib import Path

from ..open_links import instant_link, link_error

KNOWN_FOLDERS: dict[str, Path] = {
    "desktop": Path.home() / "Desktop",
    "documents": Path.home() / "Documents",
    "downloads": Path.home() / "Downloads",
    "music": Path.home() / "Music",
    "pictures": Path.home() / "Pictures",
    "videos": Path.home() / "Videos",
    "home": Path.home(),
}

COMMON_APPS: dict[str, str] = {
    "notepad": "notepad.exe",
    "calculator": "calc.exe",
    "calc": "calc.exe",
    "paint": "mspaint.exe",
    "mspaint": "mspaint.exe",
    "explorer": "explorer.exe",
    "file explorer": "explorer.exe",
    "files": "explorer.exe",
    "settings": "ms-settings:",
    "task manager": "taskmgr.exe",
    "cmd": "cmd.exe",
    "command prompt": "cmd.exe",
    "powershell": "powershell.exe",
    "terminal": "wt.exe",
    "windows terminal": "wt.exe",
    "snipping tool": "snippingtool.exe",
    "chrome": "chrome.exe",
    "google chrome": "chrome.exe",
    "brave": "brave.exe",
    "brave browser": "brave.exe",
    "edge": "msedge.exe",
    "microsoft edge": "msedge.exe",
    "firefox": "firefox.exe",
    "vscode": "code.exe",
    "vs code": "code.exe",
    "visual studio code": "code.exe",
}


def _find_app_paths_exe(exe_name: str) -> str | None:
    """Check Windows Registry App Paths for ``exe_name`` (e.g. chrome.exe)."""
    import sys

    if sys.platform != "win32":
        return None
    try:
        import winreg
    except ImportError:
        return None
    subkey = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe_name}"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, subkey) as key:
                val, _ = winreg.QueryValueEx(key, None)
                if isinstance(val, str):
                    cleaned = val.strip().strip('"')
                    if cleaned and Path(cleaned).exists():
                        return cleaned
        except OSError:
            continue
    return None


def _shortcut_dirs() -> list[Path]:
    dirs: list[Path] = []
    for env_var in ("ProgramData", "APPDATA"):
        base = os.environ.get(env_var)
        if base:
            p = Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
            if p.is_dir():
                dirs.append(p)
    return dirs


def _find_start_menu_shortcut(name: str) -> Path | None:
    needle = name.strip().lower()
    if not needle:
        return None
    exact: Path | None = None
    partial: Path | None = None
    for root in _shortcut_dirs():
        for lnk in root.rglob("*.lnk"):
            stem = lnk.stem.lower()
            if stem == needle:
                exact = lnk
                break
            if needle in stem and partial is None:
                partial = lnk
        if exact is not None:
            break
    return exact or partial


def resolve_open_target(target: str) -> tuple[str, str | None]:
    """Return ``(kind, value)`` or raise ``ValueError`` with a protocol error code."""
    name = target.strip()
    if not name:
        raise ValueError("open_not_found: empty target")

    url = instant_link(name)
    if url is not None:
        err = link_error(url)
        if err:
            raise ValueError(err)
        return "url", url

    err = link_error(name)
    if err:
        raise ValueError(err)

    low = name.lower()
    if low in KNOWN_FOLDERS and KNOWN_FOLDERS[low].exists():
        return "path", str(KNOWN_FOLDERS[low])

    expanded = Path(os.path.expandvars(os.path.expanduser(name)))
    if expanded.exists():
        return "path", str(expanded)

    if low in COMMON_APPS:
        cmd = COMMON_APPS[low]
        if cmd == "ms-settings:":
            return "uri", cmd
        found = shutil.which(cmd) or _find_app_paths_exe(cmd)
        if found:
            return "exe", found

    exe_candidate = name if low.endswith(".exe") else f"{name}.exe"
    found = shutil.which(exe_candidate) or shutil.which(name) or _find_app_paths_exe(exe_candidate)
    if found:
        return "exe", found

    lnk = _find_start_menu_shortcut(name)
    if lnk is not None:
        return "path", str(lnk)

    raise ValueError(f"open_not_found: {name}")


def execute_open(target: str, *, dry_run: bool) -> str:
    """Resolve and (unless ``dry_run``) launch ``target``. Returns description."""
    kind, resolved = resolve_open_target(target)
    if dry_run:
        return f"would open {kind}: {resolved}"
    if kind in {"url", "uri"}:
        webbrowser.open(resolved)
    elif kind == "path":
        os.startfile(resolved)  # type: ignore[attr-defined]
    else:
        subprocess.Popen([resolved], close_fds=True)
    return resolved or target
