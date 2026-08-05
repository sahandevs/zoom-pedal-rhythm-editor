"""Zoom Four-series rhythm pedals (shared BIN/129 drum format, v2.00)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

ZOOM_BASE = "https://zoomcorp.com/documents"

GUITAR_FOUR_SUPPORT = (
    "https://zoomcorp.com/en/us/multi-effects/guitar-effects/"
    "g1-four-g1x-four/g1g1x-four/"
)
BASS_FOUR_SUPPORT = (
    "https://zoomcorp.com/en/us/multi-effects/bass-effects/"
    "b1-four-b1x-four/b1b1x-four-support/"
)

SUPPORTED_PEDALS = "Zoom G1 / G1X / B1 / B1X Four (v2.00 Windows updater)"


@dataclass(frozen=True)
class FourPedalModel:
    id: str
    name: str
    midi_prefix: str
    download_url: str
    support_url: str
    exe_markers: tuple[bytes, ...]


# Order matters for detection: match longer / more specific names first.
FOUR_PEDAL_MODELS: tuple[FourPedalModel, ...] = (
    FourPedalModel(
        id="g1x-four",
        name="G1X Four",
        midi_prefix="ZOOM G1X FOUR",
        download_url=f"{ZOOM_BASE}/50/G1X_FOUR_v2.00_Win_E.zip",
        support_url=GUITAR_FOUR_SUPPORT,
        exe_markers=(b"G1X FOUR", b"G1X_FOUR", b"ZOOM_G1X_FOUR"),
    ),
    FourPedalModel(
        id="g1-four",
        name="G1 Four",
        midi_prefix="ZOOM G1 FOUR",
        download_url=f"{ZOOM_BASE}/51/G1_FOUR_v2.00_Win_E.zip",
        support_url=GUITAR_FOUR_SUPPORT,
        exe_markers=(b"G1 FOUR", b"G1_FOUR", b"ZOOM_G1_FOUR"),
    ),
    FourPedalModel(
        id="b1x-four",
        name="B1X Four",
        midi_prefix="ZOOM B1X FOUR",
        download_url=f"{ZOOM_BASE}/137/B1X_FOUR_v2.00_Win_E.zip",
        support_url=BASS_FOUR_SUPPORT,
        exe_markers=(b"B1X FOUR", b"B1X_FOUR", b"ZOOM_B1X_FOUR"),
    ),
    FourPedalModel(
        id="b1-four",
        name="B1 Four",
        midi_prefix="ZOOM B1 FOUR",
        download_url=f"{ZOOM_BASE}/135/B1_FOUR_v2.00_Win_E.zip",
        support_url=BASS_FOUR_SUPPORT,
        exe_markers=(b"B1 FOUR", b"B1_FOUR", b"ZOOM_B1_FOUR"),
    ),
)

FOUR_PEDAL_BY_ID = {m.id: m for m in FOUR_PEDAL_MODELS}

# Backward-compatible defaults (B1X was the original target pedal).
DEFAULT_PEDAL_ID = "b1x-four"
DEFAULT_DOWNLOAD_URL = FOUR_PEDAL_BY_ID[DEFAULT_PEDAL_ID].download_url
DOWNLOAD_PAGE = BASS_FOUR_SUPPORT


def validate_four_firmware(b129: bytes, b136: bytes, b139: bytes) -> None:
    """Raise ``ValueError`` if blobs do not look like Four-series rhythm firmware."""
    markers = (b"Metro5", b"8Beats1", b"GUIDE", b"Dummy")
    if not any(m in b129 for m in markers):
        raise ValueError(
            "BIN/129 does not look like Zoom Four-series rhythm firmware "
            f"(expected one of {[m.decode() for m in markers]})"
        )
    if b"Kik1.raw" not in b136:
        raise ValueError("BIN/136 missing drum samples — use your pedal's stock updater")
    if len(b139) < 4096:
        raise ValueError("BIN/139 missing or too small — use your pedal's stock updater")


def detect_pedal_model(path: Path, *, pe_blob: bytes | None = None) -> FourPedalModel | None:
    """Best-effort model ID from updater path and/or PE contents."""
    tokens = " ".join(
        [
            path.name,
            path.stem,
            path.parent.name,
            *path.parts[-3:],
        ]
    ).upper()
    for model in FOUR_PEDAL_MODELS:
        token = model.id.replace("-", "_").upper()
        if token in tokens:
            return model
        short = model.name.upper().replace(" ", "_")
        if short in tokens:
            return model

    blob = pe_blob
    if blob is None and path.is_file():
        blob = path.read_bytes()
    if not blob:
        return None

    for model in FOUR_PEDAL_MODELS:
        if any(marker in blob for marker in model.exe_markers):
            return model
    return None


def pedal_by_id(pedal_id: str) -> FourPedalModel:
    try:
        return FOUR_PEDAL_BY_ID[pedal_id]
    except KeyError as exc:
        known = ", ".join(sorted(FOUR_PEDAL_BY_ID))
        raise ValueError(f"unknown pedal id {pedal_id!r} (expected one of: {known})") from exc


def download_help_text(*, include_wine_hint: str = "") -> str:
    lines = [
        "Download the official Windows firmware for YOUR pedal model (v2.00):",
        "",
        "Guitar: G1 Four, G1X Four",
        f"  {GUITAR_FOUR_SUPPORT}",
        "",
        "Bass: B1 Four, B1X Four",
        f"  {BASS_FOUR_SUPPORT}",
        "",
        "Unzip the download, or select the .zip here — we read it directly.",
        "",
        "Direct links (Windows .zip, may change):",
    ]
    for model in FOUR_PEDAL_MODELS:
        lines.append(f"  {model.name}: {model.download_url}")
    if include_wine_hint:
        lines.extend(["", include_wine_hint])
    return "\n".join(lines)
