"""GUI smoke tests — catch missing imports / UI build failures."""

from __future__ import annotations

import pytest


@pytest.mark.filterwarnings("ignore::DeprecationWarning")
def test_gui_builds_and_destroys(monkeypatch: pytest.MonkeyPatch) -> None:
    """Instantiate the main window long enough to prove _build_ui succeeds."""
    pytest.importorskip("tkinter")
    from zoom_rhythm import gui as gui_mod

    # Avoid background firmware restore racing with destroy (main-thread Tk rule).
    monkeypatch.setattr(gui_mod.ZoomRhythmApp, "_try_restore_cached_updater", lambda self: None)

    app = gui_mod.ZoomRhythmApp()
    try:
        app.update_idletasks()
        assert app.winfo_exists()
        # Subtitle uses SUPPORTED_PEDALS — regression for the NameError that
        # previously crashed before any window appeared.
        assert app.winfo_children()
    finally:
        app.destroy()
