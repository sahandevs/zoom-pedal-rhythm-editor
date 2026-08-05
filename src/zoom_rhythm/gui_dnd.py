"""Optional drag-and-drop helpers for the tkinter GUI."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import tkinter as tk

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD

    DND_AVAILABLE = True
except ImportError:  # pragma: no cover - optional at runtime
    DND_FILES = None  # type: ignore[misc, assignment]
    TkinterDnD = None  # type: ignore[misc, assignment]
    DND_AVAILABLE = False


def app_tk_base() -> type[tk.Tk]:
    """Root window class that supports file drag-and-drop when available."""
    if DND_AVAILABLE and TkinterDnD is not None:
        return TkinterDnD.Tk  # type: ignore[return-value]
    return tk.Tk


def parse_drop_paths(data: str) -> list[Path]:
    """Parse paths from a tkinterdnd2 ``<<Drop>>`` event payload."""
    data = data.strip()
    if not data:
        return []
    out: list[Path] = []
    if data.startswith("{") and data.endswith("}"):
        # Single braced path (spaces allowed).
        return [Path(data[1:-1])]
    token = ""
    in_brace = False
    for ch in data:
        if ch == "{":
            in_brace = True
            token = ""
        elif ch == "}":
            in_brace = False
            if token:
                out.append(Path(token))
            token = ""
        elif ch.isspace() and not in_brace:
            if token:
                out.append(Path(token))
                token = ""
        else:
            token += ch
    if token:
        out.append(Path(token))
    return out


def enable_file_drop(
    widget: tk.Widget,
    callback: Callable[[Path], None],
    *,
    highlight_on: str = "#e8f4fc",
    highlight_off: str = "#f5f5f5",
) -> bool:
    """Register ``callback`` for file drops on ``widget``. Returns True if DnD works."""
    if not DND_AVAILABLE or DND_FILES is None:
        return False

    def on_enter(_event: tk.Event) -> None:
        if isinstance(widget, (tk.Frame, tk.Label, tk.Canvas)):
            try:
                widget.configure(bg=highlight_on)
            except tk.TclError:
                pass

    def on_leave(_event: tk.Event) -> None:
        if isinstance(widget, (tk.Frame, tk.Label, tk.Canvas)):
            try:
                widget.configure(bg=highlight_off)
            except tk.TclError:
                pass

    def on_drop(event: tk.Event) -> None:
        on_leave(event)
        paths = parse_drop_paths(getattr(event, "data", ""))
        if paths:
            callback(paths[0])

    widget.drop_target_register(DND_FILES)  # type: ignore[attr-defined]
    widget.dnd_bind("<<Drop>>", on_drop)  # type: ignore[attr-defined]
    widget.dnd_bind("<<DragEnter>>", on_enter)  # type: ignore[attr-defined]
    widget.dnd_bind("<<DragLeave>>", on_leave)  # type: ignore[attr-defined]
    return True
