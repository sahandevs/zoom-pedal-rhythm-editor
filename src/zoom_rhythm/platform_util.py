"""Cross-platform helpers (Windows / Linux / macOS)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

_playback_proc: subprocess.Popen[bytes] | None = None
_playback_lock = threading.Lock()


def is_windows() -> bool:
    return sys.platform == "win32"


def is_linux() -> bool:
    return sys.platform.startswith("linux")


def is_macos() -> bool:
    return sys.platform == "darwin"


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def app_root() -> Path:
    """Directory containing the app (project root or exe folder)."""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path.cwd()


def user_data_dir() -> Path:
    """Writable config/output directory."""
    if is_windows():
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        path = base / "zoom-rhythm"
    elif is_macos():
        path = Path.home() / "Library" / "Application Support" / "zoom-rhythm"
    else:
        path = Path.home() / ".local" / "share" / "zoom-rhythm"
    path.mkdir(parents=True, exist_ok=True)
    return path


def default_fw_dir() -> Path:
    env = os.environ.get("ZOOM_RHYTHM_FW")
    if env:
        return Path(env)
    return app_root() / "fw"


def default_out_dir() -> Path:
    env = os.environ.get("ZOOM_RHYTHM_OUT")
    if env:
        return Path(env)
    return app_root() / "out"


def flash_backend() -> str:
    """How ``run_updater`` launches the stock/packed updater."""
    if is_windows():
        return "native"
    return "wine"


def needs_wine_bridge() -> bool:
    """Linux+Wine needs the paced MIDI bridge; Windows runs the updater natively."""
    return flash_backend() == "wine"


def find_wine() -> str | None:
    if is_windows():
        return None
    for name in ("wine64", "wine"):
        path = shutil.which(name)
        if path:
            return path
    return None


def stop_playback() -> None:
    """Stop any preview audio started by ``play_wav``."""
    global _playback_proc
    with _playback_lock:
        proc = _playback_proc
        _playback_proc = None
    if proc is None:
        return
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=0.5)


def _play_wav_windows(path: Path) -> bool:
    try:
        import winsound

        stop_playback()
        winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_SYNC)
        return True
    except Exception:
        return False


def _play_wav_subprocess(path: Path) -> bool:
    global _playback_proc
    candidates: list[list[str]] = []
    if is_macos():
        candidates.append(["afplay", str(path)])
    elif is_linux():
        # Prefer desktop audio servers over raw ALSA (PipeWire/Pulse).
        candidates.extend(
            [
                ["paplay", str(path)],
                ["pw-play", str(path)],
                [
                    "ffplay",
                    "-nodisp",
                    "-autoexit",
                    "-loglevel",
                    "quiet",
                    "-volume",
                    "90",
                    str(path),
                ],
                ["aplay", "-q", str(path)],
                ["play", "-q", str(path)],
            ]
        )
    else:
        candidates.append(
            [
                "ffplay",
                "-nodisp",
                "-autoexit",
                "-loglevel",
                "quiet",
                str(path),
            ]
        )

    stop_playback()
    errors: list[str] = []
    for cmd in candidates:
        if not shutil.which(cmd[0]):
            continue
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError as exc:
            errors.append(f"{cmd[0]}: {exc}")
            continue
        with _playback_lock:
            _playback_proc = proc
        code = proc.wait()
        with _playback_lock:
            if _playback_proc is proc:
                _playback_proc = None
        if code == 0:
            return True
        errors.append(f"{cmd[0]} exited {code}")
    if errors:
        raise RuntimeError(
            f"Could not play {path.name}: " + "; ".join(errors[:3])
        )
    raise RuntimeError(
        f"No audio player found for {path}. Install paplay, ffplay, or aplay."
    )


def play_wav(path: Path) -> None:
    """Play a WAV file, stopping any previous preview first."""
    path = path.expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(path)
    if is_windows() and _play_wav_windows(path):
        return
    _play_wav_subprocess(path)


def open_path(path: Path) -> None:
    """Reveal a file or folder in the system file manager."""
    path = path.resolve()
    if is_windows():
        os.startfile(path)  # type: ignore[attr-defined]
    elif is_macos():
        subprocess.run(["open", str(path)], check=False)
    else:
        subprocess.run(["xdg-open", str(path)], check=False)


def updater_midi_hint(*, use_bridge: bool) -> str:
    from zoom_rhythm.midi_bridge import BRIDGE_PORT_NAME

    if use_bridge:
        return (
            f"MIDI IN/OUT = '{BRIDGE_PORT_NAME}' "
            "(paced bridge — do NOT pick ZOOM G Series directly under Wine)"
        )
    if is_windows():
        return "MIDI IN/OUT = 'ZOOM G Series' (or your pedal's port name)"
    return "MIDI IN/OUT = 'ZOOM G Series' (direct; often times out under Wine without bridge)"
