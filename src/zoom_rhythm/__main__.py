"""Entry point: ``python -m zoom_rhythm`` or PyInstaller one-file exe."""

from __future__ import annotations

import sys


def _widen_console_encoding() -> None:
    """Stop the Windows cp1252 console from crashing on arrows and box drawing."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="backslashreplace")
        except (ValueError, OSError):
            pass


def main(argv: list[str] | None = None) -> None:
    _widen_console_encoding()
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("gui", "--gui"):
        from zoom_rhythm.gui import run_gui

        run_gui()
        return
    from zoom_rhythm.cli import main as cli_main

    cli_main(argv)


if __name__ == "__main__":
    main()
