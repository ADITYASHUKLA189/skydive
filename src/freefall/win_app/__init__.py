"""Freefall Windows desktop GUI application."""

from __future__ import annotations

import argparse
import sys


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="freefall-app", description="Freefall Windows desktop app")
    parser.add_argument("--onboarding", action="store_true", help="Open the setup wizard on launch")
    args = parser.parse_args(argv)

    if sys.platform != "win32":
        print("freefall-app is for Windows.", file=sys.stderr)
        return 2

    from .app import run_app

    return run_app(force_onboarding=args.onboarding)


__all__ = ["main"]
