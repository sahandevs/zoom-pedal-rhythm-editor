"""Simple unified GUI for zoom-rhythm."""

from __future__ import annotations

import tempfile
import threading
import tkinter as tk
from dataclasses import dataclass, field
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any, Callable

from zoom_rhythm.boot import EDITOR_BOOT_LABEL, make_editor_boot
from zoom_rhythm.custom import (
    inject_custom_rhythm,
    list_safe_replace_targets,
    pick_replace_slot,
    rhythm_from_gp_bar,
    rhythm_from_gp_bars,
    slot_payload_capacity,
    suggest_replace_slot,
    with_time_signature,
)
from zoom_rhythm.pedals import DEFAULT_PEDAL_ID, FOUR_PEDAL_MODELS, SUPPORTED_PEDALS
from zoom_rhythm.firmware import (
    FirmwareBundle,
    cache_firmware,
    download_firmware_zip,
    download_help_text,
    find_updater_in_zip,
    load_firmware,
    read_cached_updater_path,
    wine_install_hint,
)
from zoom_rhythm.flash import run_updater
from zoom_rhythm.gpif import extract_drum_bar, extract_drum_bars
from zoom_rhythm.headers import find_header_by_name, iter_headers
from zoom_rhythm.pack import pack_updater
from zoom_rhythm.gui_dnd import app_tk_base, enable_file_drop
from zoom_rhythm.platform_util import needs_wine_bridge, play_wav, stop_playback, user_data_dir
from zoom_rhythm.render import render_pattern
from zoom_rhythm.sample_patch import (
    COMMON_AUDIO_SUFFIXES,
    audio_import_hint,
    catalog_samples,
    find_sample_entry,
    import_sample_for_slot,
    preview_sample_to_wav,
    replace_sample,
)
from zoom_rhythm.samples import load_sample_bank, write_wav
from zoom_rhythm.sequencer import StepPattern


@dataclass
class PendingLoop:
    replace_slot: str
    new_name: str
    source: str  # gp | beats | metro7
    time_num: int = 4
    time_den: int = 4
    bars: int = 1
    gp_path: Path | None = None
    gp_bar: int = 1
    gp_bar_end: int | None = 1
    grid: dict[str, Any] | None = None


@dataclass
class AppState:
    bundle: FirmwareBundle | None = None
    working_129: bytes | None = None
    working_136: bytes | None = None
    pending_loops: dict[str, PendingLoop] = field(default_factory=dict)
    pending_samples: dict[str, bytes] = field(default_factory=dict)
    packed_exe: Path | None = None


class ZoomRhythmApp(app_tk_base()):
    def __init__(self) -> None:
        super().__init__()
        self.title("Zoom Pedal Rhythm Editor")
        self.geometry("720x620")
        self.minsize(560, 480)
        self.state = AppState()
        self._worker: threading.Thread | None = None
        self._loop_rows: dict[str, ttk.Frame] = {}

        self.status_var = tk.StringVar(value="Choose your official Zoom updater file to begin.")
        self.updater_var = tk.StringVar(value="")

        self._build_ui()
        self._try_restore_cached_updater()

    def _build_ui(self) -> None:
        pad = {"padx": 10, "pady": 6}

        step1 = ttk.LabelFrame(self, text="1. Official Zoom firmware file", padding=10)
        step1.pack(fill=tk.X, **pad)

        ttk.Label(
            step1,
            text=f"For {SUPPORTED_PEDALS}. Download the Windows updater from Zoom, then select it here.",
            wraplength=640,
        ).pack(anchor=tk.W)

        row = ttk.Frame(step1)
        row.pack(fill=tk.X, pady=(8, 0))
        ttk.Entry(row, textvariable=self.updater_var).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        ttk.Button(row, text="Browse…", command=self._browse_updater).pack(side=tk.LEFT)
        ttk.Button(row, text="Download help", command=self._download_help).pack(side=tk.LEFT, padx=(6, 0))

        self.load_status = ttk.Label(step1, text="", foreground="#555")
        self.load_status.pack(anchor=tk.W, pady=(6, 0))

        step2 = ttk.LabelFrame(self, text="2. Drum loops on your pedal", padding=10)
        step2.pack(fill=tk.BOTH, expand=True, **pad)

        ttk.Label(
            step2,
            text="Pick a stock loop and replace it with your own groove.",
            wraplength=640,
        ).pack(anchor=tk.W)

        canvas = tk.Canvas(step2, highlightthickness=0, height=220)
        scroll = ttk.Scrollbar(step2, orient=tk.VERTICAL, command=canvas.yview)
        self.loops_frame = ttk.Frame(canvas)
        self.loops_frame.bind(
            "<Configure>",
            lambda _e: canvas.configure(scrollregion=canvas.bbox("all")),
        )
        canvas.create_window((0, 0), window=self.loops_frame, anchor=tk.NW)
        canvas.configure(yscrollcommand=scroll.set)
        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, pady=(8, 0))
        scroll.pack(side=tk.RIGHT, fill=tk.Y, pady=(8, 0))

        step3 = ttk.LabelFrame(self, text="3. Drum sounds (optional)", padding=10)
        step3.pack(fill=tk.X, **pad)
        ttk.Button(step3, text="Change drum sounds — drop your own audio files", command=self._sounds_dialog).pack(
            anchor=tk.W
        )

        step4 = ttk.Frame(self, padding=10)
        step4.pack(fill=tk.X, **pad)
        ttk.Button(step4, text="Build & save updater", command=self._build).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(step4, text="Flash to pedal", command=self._flash).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(step4, text="Restore stock firmware", command=self._recover).pack(side=tk.LEFT)

        ttk.Label(self, textvariable=self.status_var, padding=(10, 4)).pack(fill=tk.X, anchor=tk.W)
        self.log_frame = ttk.Frame(self)
        self.log_visible = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            self,
            text="Show technical details",
            variable=self.log_visible,
            command=self._toggle_log,
        ).pack(anchor=tk.W, padx=10)
        self.log_text = tk.Text(self.log_frame, height=6, wrap=tk.WORD, state=tk.DISABLED)
        self.log_text.pack(fill=tk.BOTH, expand=False, padx=10, pady=(0, 10))

    def _toggle_log(self) -> None:
        if self.log_visible.get():
            self.log_frame.pack(fill=tk.BOTH, expand=False)
        else:
            self.log_frame.pack_forget()

    def _try_restore_cached_updater(self) -> None:
        cached = read_cached_updater_path()
        if cached:
            self.updater_var.set(str(cached))
            self._load_updater_async(cached)

    def _browse_updater(self) -> None:
        path = filedialog.askopenfilename(
            title="Select Zoom updater",
            filetypes=[
                ("Zoom updater", "*.exe"),
                ("Firmware zip", "*.zip"),
                ("All files", "*.*"),
            ],
        )
        if not path:
            return
        self.updater_var.set(path)
        self._load_updater_async(Path(path))

    def _download_help(self) -> None:
        msg = download_help_text(include_wine_hint=wine_install_hint())
        messagebox.showinfo("Download firmware", msg)
        if messagebox.askyesno("Auto-download", "Try downloading a firmware zip for you now?"):
            pedal_id = self._pick_pedal_for_download()
            if pedal_id:
                self._run_async(lambda pid=pedal_id: self._download_zip_worker(pid))

    def _pick_pedal_for_download(self) -> str | None:
        dlg = tk.Toplevel(self)
        dlg.title("Which pedal?")
        dlg.transient(self)
        dlg.grab_set()
        choice = tk.StringVar(value=DEFAULT_PEDAL_ID)
        ttk.Label(
            dlg,
            text="Pick your model so we download the matching stock updater:",
            padding=10,
            wraplength=360,
        ).pack()
        for model in FOUR_PEDAL_MODELS:
            ttk.Radiobutton(
                dlg,
                text=model.name,
                value=model.id,
                variable=choice,
            ).pack(anchor=tk.W, padx=20)
        picked: list[str | None] = [None]

        def ok() -> None:
            picked[0] = choice.get()
            dlg.destroy()

        def cancel() -> None:
            dlg.destroy()

        row = ttk.Frame(dlg, padding=10)
        row.pack()
        ttk.Button(row, text="Download", command=ok).pack(side=tk.LEFT, padx=4)
        ttk.Button(row, text="Cancel", command=cancel).pack(side=tk.LEFT)
        dlg.wait_window()
        return picked[0]

    def _download_zip_worker(self, pedal_id: str) -> None:
        self._log(f"Downloading firmware zip for {pedal_id}…")
        zpath = download_firmware_zip(pedal_id=pedal_id)
        exe = find_updater_in_zip(zpath)
        self.after(0, lambda: self.updater_var.set(str(exe)))
        self._load_updater(exe)

    def _load_updater_async(self, path: Path) -> None:
        self._run_async(lambda: self._load_updater(path))

    def _load_updater(self, path: Path) -> None:
        path = Path(path)
        if path.suffix.lower() == ".zip":
            path = find_updater_in_zip(path)
        self._log(f"Loading {path.name}…")
        bundle = load_firmware(path)
        cache_firmware(bundle)
        self.state.bundle = bundle
        self.state.working_129 = bytes(bundle.bin129)
        self.state.working_136 = bytes(bundle.bin136)
        self.state.pending_loops.clear()
        self.state.pending_samples.clear()
        self.state.packed_exe = None
        self.after(0, self._populate_loops)
        n = len(list(iter_headers(bundle.bin129)))
        pedal_label = bundle.pedal.name if bundle.pedal else "Zoom Four"
        self.after(
            0,
            lambda pl=pedal_label, count=n: self.load_status.configure(
                text=f"✓ Loaded for {pl} — {count} drum loops ready",
                foreground="green",
            ),
        )
        self.after(0, lambda: self.status_var.set("Choose a loop to replace, then Build & Flash."))

    def _populate_loops(self) -> None:
        for w in self.loops_frame.winfo_children():
            w.destroy()
        self._loop_rows.clear()
        if not self.state.working_129:
            return
        headers = iter_headers(self.state.working_129)
        safe = set(list_safe_replace_targets(self.state.working_129))
        for h in headers:
            if not h.name.strip() or h.name == "Dummy":
                continue
            row = ttk.Frame(self.loops_frame)
            row.pack(fill=tk.X, pady=2)
            label = f"{h.name:12s}  {h.time_sig:>5s}  ({h.bars} bar{'s' if h.bars != 1 else ''})"
            if h.name not in safe:
                label += "  — not recommended"
            ttk.Label(row, text=label, width=42).pack(side=tk.LEFT)
            ttk.Button(
                row,
                text="▶ Preview",
                width=10,
                command=lambda n=h.name: self._preview_loop(n),
            ).pack(side=tk.LEFT, padx=2)
            ttk.Button(
                row,
                text="Replace…",
                width=10,
                command=lambda n=h.name: self._replace_loop_dialog(n),
            ).pack(side=tk.LEFT, padx=2)
            status = ttk.Label(row, text="", width=18)
            status.pack(side=tk.LEFT, padx=4)
            self._loop_rows[h.name] = row
            if h.name in self.state.pending_loops:
                pending = self.state.pending_loops[h.name]
                status.configure(text=f"→ {pending.new_name}", foreground="#0066cc")

    def _set_loop_pending(self, slot: str, text: str) -> None:
        row = self._loop_rows.get(slot)
        if not row:
            return
        for w in row.winfo_children():
            if isinstance(w, ttk.Label) and w.cget("width") == 18:
                w.configure(text=text, foreground="#0066cc")

    def _replace_loop_dialog(self, replace_slot: str) -> None:
        if not self.state.working_129:
            messagebox.showinfo("Not ready", "Load the official updater first.")
            return
        ReplaceLoopDialog(
            self,
            replace_slot,
            find_header_by_name(iter_headers(self.state.working_129), replace_slot),
            on_done=self._on_loop_pending,
        )

    def _on_loop_pending(self, pending: PendingLoop) -> None:
        self.state.pending_loops[pending.replace_slot] = pending
        self._set_loop_pending(pending.replace_slot, f"→ {pending.new_name}")
        self.status_var.set(f"Will replace {pending.replace_slot} with {pending.new_name}. Click Build when ready.")

    def _preview_loop(self, name: str) -> None:
        if not self.state.working_129 or not self.state.working_136:
            return
        self._run_async(lambda: self._preview_loop_worker(name))

    def _preview_loop_worker(self, name: str) -> None:
        data129 = self.state.working_129
        assert data129 is not None
        bank = load_sample_bank(self.state.working_136)  # type: ignore[arg-type]
        header = next(h for h in iter_headers(data129) if h.name == name)
        pcm, _hits = render_pattern(header, data129, bank, 120.0)
        tmp = Path(tempfile.gettempdir()) / f"zoom_loop_{name}.wav"
        write_wav(tmp, pcm)
        self.after(0, lambda p=tmp: self._play_preview_file(p))
        self._log(f"Previewing {name}")

    def _play_preview_file(self, path: Path) -> None:
        try:
            play_wav(path)
        except RuntimeError as exc:
            messagebox.showinfo(
                "Preview",
                f"Could not play audio.\nSaved to:\n{path}\n\n{exc}",
            )

    def _sounds_dialog(self) -> None:
        if not self.state.working_136:
            messagebox.showinfo("Not ready", "Load the official updater first.")
            return
        SoundsDialog(self, self.state, on_change=self._on_sample_pending)

    def _on_sample_pending(self, name: str) -> None:
        self.status_var.set(f"Sound {name} will be updated when you Build.")
        self._log(f"Pending sound swap: {name}")

    def _build(self) -> None:
        self._run_async(self._build_worker)

    def _build_worker(self) -> None:
        if not self.state.bundle or not self.state.working_129:
            raise RuntimeError("Load the official updater first.")
        if not self.state.pending_loops and not self.state.pending_samples:
            raise RuntimeError("Replace at least one loop or sound first.")
        data129 = bytearray(self.state.working_129)
        data136 = bytearray(self.state.working_136 or self.state.bundle.bin136)
        bank_names = set(load_sample_bank(bytes(data136)).keys())

        for slot, pending in self.state.pending_loops.items():
            self._log(f"Applying {pending.new_name} → {slot}…")
            if pending.source == "gp":
                assert pending.gp_path
                if pending.gp_bar_end is not None and pending.gp_bar_end >= pending.gp_bar:
                    gp_bars = extract_drum_bars(
                        pending.gp_path, list(range(pending.gp_bar, pending.gp_bar_end + 1))
                    )
                    rhythm = rhythm_from_gp_bars(gp_bars, name=pending.new_name, ambients=False)
                else:
                    rhythm = rhythm_from_gp_bar(
                        extract_drum_bar(pending.gp_path, pending.gp_bar),
                        name=pending.new_name,
                        ambients=False,
                    )
                rhythm = with_time_signature(
                    rhythm,
                    time_num=pending.time_num,
                    time_den=pending.time_den,
                    bars=pending.bars,
                )
                rhythm.name = pending.new_name
                enc_len = len(rhythm.encode())
                replace = slot
                try:
                    if slot_payload_capacity(bytes(data129), slot) < enc_len:
                        replace = pick_replace_slot(bytes(data129), enc_len, prefer=slot)
                except ValueError:
                    replace = pick_replace_slot(bytes(data129), enc_len, prefer=slot)
                data129, _ = inject_custom_rhythm(
                    bytes(data129),
                    rhythm,
                    replace=replace,
                    sample_bank_names=bank_names,
                )
            elif pending.source == "beats" and pending.grid:
                pattern = StepPattern.from_dict(pending.grid)
                pattern.name = pending.new_name
                rhythm = pattern.to_custom_rhythm()
                data129, _ = inject_custom_rhythm(
                    bytes(data129),
                    rhythm,
                    replace=slot,
                    sample_bank_names=bank_names,
                )
            elif pending.source == "metro7":
                from zoom_rhythm.patch import patch_metro5_to_metro7

                data129, _ = patch_metro5_to_metro7(bytes(data129), patch_events=True)

        for name, pcm in self.state.pending_samples.items():
            data136, rep = replace_sample(bytes(data136), name, pcm)
            if not rep.ok:
                raise RuntimeError(f"Sound {name}: " + "; ".join(rep.errors))

        out_dir = user_data_dir() / "output"
        out_dir.mkdir(parents=True, exist_ok=True)
        out129 = out_dir / "129.custom"
        out136 = out_dir / "136.custom"
        out139 = out_dir / "139.custom"
        out139.write_bytes(make_editor_boot(self.state.bundle.bin139, EDITOR_BOOT_LABEL))
        out129.write_bytes(data129)
        out136.write_bytes(data136)
        packed = out_dir / "ZoomRhythm_updater.exe"
        repl: dict[str, Path] = {"129": out129, "139": out139}
        if self.state.pending_samples:
            repl["136"] = out136
        pack_updater(self.state.bundle.updater_exe, packed, repl)
        self.state.working_129 = bytes(data129)
        self.state.working_136 = bytes(data136)
        self.state.packed_exe = packed
        self.after(0, lambda: self.status_var.set(f"Saved: {packed} (boot label {EDITOR_BOOT_LABEL})"))
        self._log(f"Built {packed} with boot label {EDITOR_BOOT_LABEL}")

    def _flash(self) -> None:
        if not self.state.packed_exe or not self.state.packed_exe.is_file():
            messagebox.showinfo(
                "Build first",
                "Click “Build & save updater” after choosing your loops, then flash.",
            )
            return
        hint = wine_install_hint()
        steps = (
            "Before flashing:\n"
            "1. Hold BOTH footswitches on the pedal, then plug in USB\n"
            "2. Wait for FIRMWARE UPDATE on the screen\n"
            "3. Close Guitar Lab / other Zoom apps\n"
            "4. Run the updater and pick your Zoom MIDI port\n"
            "5. Wait until it says Complete — do not unplug early!\n\n"
        )
        if needs_wine_bridge():
            steps += "On Linux: in the updater, pick MIDI port 'zoom-rhythm Bridge'.\n\n"
        if hint:
            steps += hint + "\n\n"
        if not messagebox.askokcancel("Flash to pedal", steps + "Start the updater now?"):
            return
        self._run_async(self._flash_worker)

    def _flash_worker(self) -> None:
        assert self.state.packed_exe
        pedal = self.state.bundle.pedal if self.state.bundle else None
        code = run_updater(
            self.state.packed_exe,
            use_bridge=needs_wine_bridge(),
            pedal=pedal,
        )
        self._log(f"Updater finished (code {code})")

    def _recover(self) -> None:
        if not self.state.bundle:
            messagebox.showinfo("Not ready", "Load the official updater first.")
            return
        if not messagebox.askokcancel(
            "Restore stock",
            "This runs the ORIGINAL Zoom updater (no custom loops).\n"
            "Use if something went wrong.\n\nContinue?",
        ):
            return
        bundle = self.state.bundle
        self._run_async(
            lambda: run_updater(
                bundle.updater_exe,
                use_bridge=needs_wine_bridge(),
                pedal=bundle.pedal,
            )
        )

    def _run_async(self, fn: Callable[[], None]) -> None:
        if self._worker and self._worker.is_alive():
            messagebox.showwarning("Busy", "Please wait for the current task.")
            return

        def wrap() -> None:
            try:
                self.status_var.set("Working…")
                fn()
            except Exception as exc:  # noqa: BLE001
                # Bind the text now: `exc` is unbound once this block exits,
                # so a deferred callback could not read it.
                message = str(exc)
                self.after(0, lambda: messagebox.showerror("Error", message))
                self._log(f"Error: {message}")
                self.after(0, lambda: self.status_var.set("Something went wrong — see details."))
            else:
                self.after(0, lambda: self.status_var.set("Done."))

        self._worker = threading.Thread(target=wrap, daemon=True)
        self._worker.start()

    def _log(self, msg: str) -> None:
        def append() -> None:
            self.log_text.configure(state=tk.NORMAL)
            self.log_text.insert(tk.END, msg + "\n")
            self.log_text.see(tk.END)
            self.log_text.configure(state=tk.DISABLED)

        self.after(0, append)


class ReplaceLoopDialog(tk.Toplevel):
    def __init__(
        self,
        parent: ZoomRhythmApp,
        replace_slot: str,
        header: Any,
        *,
        on_done: Callable[[PendingLoop], None],
    ) -> None:
        super().__init__(parent)
        self.parent_app = parent
        self.title(f"Replace {replace_slot}")
        self.transient(parent)
        self.grab_set()
        self.on_done = on_done
        self.replace_slot = replace_slot
        self._initial_slot = replace_slot
        self.source_header = header

        ttk.Label(self, text=f"Replace stock loop “{replace_slot}” with:", padding=10).pack(
            anchor=tk.W
        )

        self.source = tk.StringVar(value="gp")
        ttk.Radiobutton(self, text="Guitar Pro file (.gp)", variable=self.source, value="gp").pack(
            anchor=tk.W, padx=20
        )
        ttk.Radiobutton(
            self,
            text="Simple beat editor (click grid)",
            variable=self.source,
            value="beats",
        ).pack(anchor=tk.W, padx=20)
        if replace_slot == "Metro5" or header.time_num == 5:
            ttk.Radiobutton(
                self,
                text="7/4 metronome (Metro7)",
                variable=self.source,
                value="metro7",
            ).pack(anchor=tk.W, padx=20)

        ts = ttk.LabelFrame(self, text="Time signature on pedal", padding=8)
        ts.pack(fill=tk.X, padx=12, pady=6)
        row = ttk.Frame(ts)
        row.pack(anchor=tk.W)
        ttk.Label(row, text="Beats:").pack(side=tk.LEFT)
        self.time_num = tk.IntVar(value=header.time_num)
        ttk.Spinbox(
            row,
            from_=1,
            to=12,
            width=4,
            textvariable=self.time_num,
            command=self._update_slot_hint,
        ).pack(side=tk.LEFT, padx=4)
        ttk.Label(row, text="/").pack(side=tk.LEFT)
        self.time_den = tk.StringVar(
            value=str(header.time_den if header.time_den in (4, 8) else 4)
        )
        cb = ttk.Combobox(
            row,
            values=["4", "8"],
            width=3,
            textvariable=self.time_den,
            state="readonly",
        )
        cb.pack(side=tk.LEFT, padx=4)
        cb.bind("<<ComboboxSelected>>", lambda _e: self._update_slot_hint())
        ttk.Label(row, text="Bars:").pack(side=tk.LEFT, padx=(12, 0))
        self.bars = tk.IntVar(value=max(1, min(4, header.bars)))
        ttk.Spinbox(
            row,
            from_=1,
            to=4,
            width=4,
            textvariable=self.bars,
            command=self._update_slot_hint,
        ).pack(side=tk.LEFT, padx=4)

        hint_frame = ttk.Frame(self, padding=(12, 4))
        hint_frame.pack(fill=tk.X)
        self.slot_hint = ttk.Label(hint_frame, text="", wraplength=460, foreground="#004080")
        self.slot_hint.pack(anchor=tk.W, side=tk.LEFT, fill=tk.X, expand=True)
        self.use_suggested_btn = ttk.Button(
            hint_frame,
            text="Use suggested slot",
            command=self._apply_suggested_slot,
        )
        self.use_suggested_btn.pack(side=tk.RIGHT, padx=(8, 0))

        self.gp_frame = ttk.LabelFrame(self, text="Guitar Pro bars (GP only)", padding=8)
        self.gp_frame.pack(fill=tk.X, padx=12, pady=4)
        gp_row = ttk.Frame(self.gp_frame)
        gp_row.pack(anchor=tk.W)
        ttk.Label(gp_row, text="From bar").pack(side=tk.LEFT)
        self.gp_bar = tk.IntVar(value=1)
        ttk.Spinbox(gp_row, from_=1, to=999, width=5, textvariable=self.gp_bar).pack(
            side=tk.LEFT, padx=4
        )
        ttk.Label(gp_row, text="to").pack(side=tk.LEFT)
        self.gp_bar_end = tk.IntVar(value=1)
        ttk.Spinbox(gp_row, from_=1, to=999, width=5, textvariable=self.gp_bar_end).pack(
            side=tk.LEFT, padx=4
        )

        ttk.Label(self, text="New name on pedal (max 8 letters):", padding=(10, 4)).pack(anchor=tk.W)
        self.name_var = tk.StringVar(value="MyLoop")
        ttk.Entry(self, textvariable=self.name_var, width=20).pack(padx=20, anchor=tk.W)

        self._suggestion: dict[str, Any] = {}
        self.source.trace_add("write", lambda *_: self._sync_source_fields())
        self.time_num.trace_add("write", lambda *_: self._update_slot_hint())
        self.bars.trace_add("write", lambda *_: self._update_slot_hint())
        self._sync_source_fields()
        self._update_slot_hint()

        btns = ttk.Frame(self, padding=10)
        btns.pack(fill=tk.X)
        ttk.Button(btns, text="Next", command=self._next).pack(side=tk.LEFT, padx=4)
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side=tk.LEFT)

    def _firmware_data(self) -> bytes | None:
        return self.parent_app.state.working_129

    def _read_time_fields(self) -> tuple[int, int, int]:
        time_num = max(1, min(12, int(self.time_num.get())))
        try:
            time_den = int(self.time_den.get())
        except ValueError:
            time_den = 4
        if time_den not in (4, 8):
            time_den = 4
        bars = max(1, min(4, int(self.bars.get())))
        return time_num, time_den, bars

    def _update_slot_hint(self) -> None:
        data = self._firmware_data()
        if not data:
            return
        time_num, time_den, bars = self._read_time_fields()
        self._suggestion = suggest_replace_slot(
            data,
            time_num=time_num,
            time_den=time_den,
            bars=bars,
            current=self.replace_slot,
            for_metro=self.source.get() == "metro7",
        )
        msg = self._suggestion.get("message", "")
        suggested = self._suggestion.get("suggested")
        if self.replace_slot != self._initial_slot:
            msg = f"Target slot: {self.replace_slot}. " + msg
        self.slot_hint.configure(text=msg)
        show_btn = bool(
            suggested
            and suggested != self.replace_slot
            and self.source.get() != "metro7"
        )
        if show_btn:
            self.use_suggested_btn.configure(
                text=f"Use {suggested}",
                state=tk.NORMAL,
            )
        else:
            self.use_suggested_btn.configure(state=tk.DISABLED)

    def _apply_suggested_slot(self) -> None:
        suggested = self._suggestion.get("suggested")
        if not suggested:
            return
        self.replace_slot = suggested
        self.title(f"Replace {self.replace_slot}")
        self._update_slot_hint()

    def _sync_source_fields(self) -> None:
        src = self.source.get()
        if src == "gp":
            self.gp_frame.state(["!disabled"])
            for w in self.gp_frame.winfo_children():
                try:
                    w.state(["!disabled"])
                except tk.TclError:
                    pass
        else:
            for w in self.gp_frame.winfo_children():
                try:
                    w.state(["disabled"])
                except tk.TclError:
                    pass
        if src == "metro7":
            self.time_num.set(7)
            self.time_den.set("4")
            self.bars.set(1)
        self._update_slot_hint()

    def _next(self) -> None:
        name = self.name_var.get().strip()[:8]
        if not name:
            messagebox.showwarning("Name", "Enter a short name.", parent=self)
            return
        time_num, time_den, bars = self._read_time_fields()
        src = self.source.get()
        if src == "metro7":
            self.on_done(
                PendingLoop(
                    replace_slot="Metro5",
                    new_name="Metro7",
                    source="metro7",
                    time_num=7,
                    time_den=4,
                    bars=1,
                )
            )
            self.destroy()
            return
        if src == "gp":
            gp = filedialog.askopenfilename(
                parent=self,
                filetypes=[("Guitar Pro", "*.gp"), ("All", "*.*")],
            )
            if not gp:
                return
            gp_start = max(1, int(self.gp_bar.get()))
            gp_end = max(gp_start, int(self.gp_bar_end.get()))
            self.on_done(
                PendingLoop(
                    replace_slot=self.replace_slot,
                    new_name=name,
                    source="gp",
                    time_num=time_num,
                    time_den=time_den,
                    bars=bars,
                    gp_path=Path(gp),
                    gp_bar=gp_start,
                    gp_bar_end=gp_end,
                )
            )
            self.destroy()
            return
        SimpleBeatDialog(
            self.parent_app,
            name,
            self.replace_slot,
            time_num=time_num,
            time_den=time_den,
            bars=bars,
            bin136=self.parent_app.state.working_136,
            source_header=self.source_header,
            data129=self._firmware_data(),
            pending_grid=self._pending_beat_grid(),
            on_done=self.on_done,
        )
        self.destroy()

    def _pending_beat_grid(self) -> dict[str, Any] | None:
        pending = self.parent_app.state.pending_loops.get(self.replace_slot)
        if pending and pending.source == "beats" and pending.grid:
            return pending.grid
        return None


def _kit_row_label(sample: str, slot: int) -> str:
    if sample:
        return sample.replace(".raw", "")[:12]
    return f"slot {slot}"


def _normalize_time_den(time_den: int) -> int:
    return time_den if time_den in (4, 8) else 4


def _same_time_signature(
    time_num: int,
    time_den: int,
    *,
    other_num: int,
    other_den: int,
) -> bool:
    return time_num == other_num and _normalize_time_den(time_den) == _normalize_time_den(other_den)


def _initial_beat_pattern(
    *,
    name: str,
    replace_slot: str,
    time_num: int,
    time_den: int,
    bars: int,
    source_header: Any | None,
    data129: bytes | None,
    pending_grid: dict[str, Any] | None,
) -> tuple[StepPattern, str | None]:
    """Return pattern for the beat editor and optional status hint."""
    blank = StepPattern(
        name=name,
        time_num=time_num,
        time_den=time_den,
        bars=bars,
        steps_per_beat=4,
    )

    if pending_grid and _same_time_signature(
        time_num,
        time_den,
        other_num=int(pending_grid.get("time_num", time_num)),
        other_den=int(pending_grid.get("time_den", time_den)),
    ):
        pattern = StepPattern.from_dict(pending_grid)
        pattern.name = name
        pattern.time_num = time_num
        pattern.time_den = time_den
        pattern.bars = bars
        return pattern, "Resumed your previous beat edit."

    if (
        source_header
        and data129
        and _same_time_signature(
            time_num,
            time_den,
            other_num=source_header.time_num,
            other_den=source_header.time_den,
        )
    ):
        loaded = StepPattern.from_firmware_header(
            data129,
            source_header,
            time_num=time_num,
            time_den=time_den,
            bars=bars,
        )
        if loaded:
            loaded.name = name
            return loaded, f"Loaded “{source_header.name.strip()}” into the grid."

    return blank, None


class KitCustomizeDialog(tk.Toplevel):
    """Pick which firmware drum samples fill the 9 kit slots."""

    def __init__(
        self,
        parent: tk.Toplevel,
        kit: list[str],
        sample_names: list[str],
        *,
        on_apply: Callable[[list[str]], None],
    ) -> None:
        super().__init__(parent)
        self.title("Customize drum sounds")
        self.transient(parent)
        self.grab_set()
        self.on_apply = on_apply
        self._vars: list[tk.StringVar] = []

        ttk.Label(
            self,
            text="Each row in the beat grid uses one kit slot (1–9).\n"
            "Pick any stock sample from your firmware, or leave a slot empty.",
            padding=10,
            wraplength=420,
        ).pack()

        choices = [""] + sample_names
        grid = ttk.Frame(self, padding=10)
        grid.pack()
        padded = list(kit) + [""] * (9 - len(kit))
        for i in range(9):
            ttk.Label(grid, text=f"{i + 1}:", width=3).grid(row=i, column=0, sticky=tk.E)
            var = tk.StringVar(value=padded[i])
            self._vars.append(var)
            ttk.Combobox(
                grid,
                textvariable=var,
                values=choices,
                width=18,
            ).grid(row=i, column=1, sticky=tk.W, pady=1)

        bf = ttk.Frame(self, padding=10)
        bf.pack()
        ttk.Button(bf, text="OK", command=self._ok).pack(side=tk.LEFT, padx=4)
        ttk.Button(bf, text="Cancel", command=self.destroy).pack(side=tk.LEFT)

    def _ok(self) -> None:
        kit = [v.get().strip() for v in self._vars]
        while len(kit) < 9:
            kit.append("")
        self.on_apply(kit[:9])
        self.destroy()


class SimpleBeatDialog(tk.Toplevel):
    def __init__(
        self,
        parent: ZoomRhythmApp,
        name: str,
        replace_slot: str,
        *,
        time_num: int,
        time_den: int,
        bars: int,
        bin136: bytes | None,
        source_header: Any | None = None,
        data129: bytes | None = None,
        pending_grid: dict[str, Any] | None = None,
        on_done: Callable[[PendingLoop], None],
    ) -> None:
        super().__init__(parent)
        self.title("Simple beat editor")
        self.transient(parent)
        self.grab_set()
        self.on_done = on_done
        self.replace_slot = replace_slot
        self.time_num = time_num
        self.time_den = time_den
        self.bars = bars
        self.bin136 = bin136
        self._sample_names = (
            [info.name for info in catalog_samples(bin136)] if bin136 else []
        )
        self.pattern, loaded_hint = _initial_beat_pattern(
            name=name,
            replace_slot=replace_slot,
            time_num=time_num,
            time_den=time_den,
            bars=bars,
            source_header=source_header,
            data129=data129,
            pending_grid=pending_grid,
        )
        self._cells: dict[tuple[int, int], tk.Canvas] = {}

        sig = f"{time_num}/{time_den}"
        steps = self.pattern.steps_total
        intro = (
            f"{sig} · {bars} bar{'s' if bars != 1 else ''} · {steps} steps (16th notes)\n"
            "Click squares: dark = off, blue = hit, gold = loud."
        )
        if loaded_hint:
            intro += f"\n{loaded_hint}"
        ttk.Label(
            self,
            text=intro,
            padding=8,
            justify=tk.CENTER,
        ).pack()

        toolbar = ttk.Frame(self, padding=(8, 0))
        toolbar.pack(fill=tk.X)
        ttk.Button(
            toolbar,
            text="Customize drum sounds…",
            command=self._customize_kit,
        ).pack(side=tk.LEFT)

        outer = ttk.Frame(self)
        outer.pack(padx=8, pady=4, fill=tk.BOTH, expand=True)
        canvas = tk.Canvas(outer, highlightthickness=0, height=280)
        vscroll = ttk.Scrollbar(outer, orient=tk.VERTICAL, command=canvas.yview)
        hscroll = ttk.Scrollbar(outer, orient=tk.HORIZONTAL, command=canvas.xview)
        self.grid_frame = ttk.Frame(canvas)
        self.grid_frame.bind(
            "<Configure>",
            lambda _e: canvas.configure(scrollregion=canvas.bbox("all")),
        )
        canvas.create_window((0, 0), window=self.grid_frame, anchor=tk.NW)
        canvas.configure(yscrollcommand=vscroll.set, xscrollcommand=hscroll.set)
        canvas.grid(row=0, column=0, sticky="nsew")
        vscroll.grid(row=0, column=1, sticky="ns")
        hscroll.grid(row=1, column=0, sticky="ew")
        outer.grid_rowconfigure(0, weight=1)
        outer.grid_columnconfigure(0, weight=1)
        self.geometry("640x420")
        self._build_grid(self.grid_frame, steps)

        bf = ttk.Frame(self, padding=8)
        bf.pack()
        ttk.Button(bf, text="Save loop", command=self._save).pack(side=tk.LEFT, padx=4)
        ttk.Button(bf, text="Cancel", command=self.destroy).pack(side=tk.LEFT)

    def _customize_kit(self) -> None:
        if not self._sample_names:
            messagebox.showinfo(
                "No samples",
                "Load the official updater first to list firmware drum sounds.",
                parent=self,
            )
            return

        def apply(kit: list[str]) -> None:
            self.pattern.kit = kit
            self._rebuild_grid()

        KitCustomizeDialog(
            self,
            list(self.pattern.kit),
            self._sample_names,
            on_apply=apply,
        )

    def _rebuild_grid(self) -> None:
        for w in self.grid_frame.winfo_children():
            w.destroy()
        self._cells.clear()
        self._build_grid(self.grid_frame, self.pattern.steps_total)

    def _build_grid(self, parent: ttk.Frame, steps: int) -> None:
        for c in range(steps):
            ttk.Label(parent, text=str(c + 1), width=2).grid(row=0, column=c + 1)
        kit = list(self.pattern.kit)
        while len(kit) < 9:
            kit.append("")
        for ri in range(9):
            slot = ri + 1
            sample = kit[ri] if ri < len(kit) else ""
            label = _kit_row_label(sample, slot)
            ttk.Label(parent, text=label, width=12).grid(row=ri + 1, column=0, sticky=tk.W)
            for step in range(steps):
                cv = tk.Canvas(parent, width=20, height=20, bg="#333", highlightthickness=1)
                cv.grid(row=ri + 1, column=step + 1, padx=1, pady=1)
                cv.bind(
                    "<Button-1>",
                    lambda _e, s=step, sl=slot: self._toggle(s, sl),
                )
                self._cells[(step, slot)] = cv
                vol = self.pattern.get_hit(step, slot)
                if vol == 0:
                    cv.configure(bg="#333")
                elif vol >= 15:
                    cv.configure(bg="#e8a030")
                else:
                    cv.configure(bg="#4a9fd8")

    def _toggle(self, step: int, slot: int) -> None:
        v = self.pattern.toggle_hit(step, slot)
        cv = self._cells[(step, slot)]
        if v == 0:
            cv.configure(bg="#333")
        elif v >= 15:
            cv.configure(bg="#e8a030")
        else:
            cv.configure(bg="#4a9fd8")

    def _save(self) -> None:
        if not self.pattern.hits:
            messagebox.showwarning("Empty", "Add at least one hit.", parent=self)
            return
        self.on_done(
            PendingLoop(
                replace_slot=self.replace_slot,
                new_name=self.pattern.name,
                source="beats",
                time_num=self.time_num,
                time_den=self.time_den,
                bars=self.bars,
                grid=self.pattern.to_dict(),
            )
        )
        self.destroy()


class SoundsDialog(tk.Toplevel):
    _DROP_BG = "#f5f5f5"
    _DROP_BORDER = "#8aa8c8"

    def __init__(
        self,
        parent: ZoomRhythmApp,
        state: AppState,
        *,
        on_change: Callable[[str], None],
    ) -> None:
        super().__init__(parent)
        self.title("Drum sounds")
        self.transient(parent)
        self.state = state
        self.on_change = on_change
        assert state.working_136

        ttk.Label(
            self,
            text="Pick a drum sound, then drop any audio file on the box below.\n"
            "We convert to mono 44.1 kHz and fit it to the pedal slot automatically.",
            padding=10,
            wraplength=460,
        ).pack()

        self.tree = ttk.Treeview(self, columns=("name", "ms"), show="headings", height=10)
        self.tree.heading("name", text="Sound")
        self.tree.heading("ms", text="Length")
        self.tree.column("name", width=140)
        self.tree.column("ms", width=80)
        self.tree.pack(padx=10, pady=4, fill=tk.BOTH, expand=True)
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._update_drop_hint())

        for info in catalog_samples(state.working_136):
            self.tree.insert("", tk.END, iid=info.name, values=(info.name, f"{info.duration_ms:.0f} ms"))

        self.drop_frame = tk.Frame(
            self,
            bg=self._DROP_BG,
            highlightbackground=self._DROP_BORDER,
            highlightthickness=2,
            bd=0,
            cursor="hand2",
        )
        self.drop_frame.pack(fill=tk.X, padx=10, pady=(8, 4), ipady=18)
        self.drop_label = tk.Label(
            self.drop_frame,
            bg=self._DROP_BG,
            fg="#333",
            font=("", 10),
            justify=tk.CENTER,
        )
        self.drop_label.pack(expand=True)
        self.drop_frame.bind("<Button-1>", lambda _e: self._browse_file())
        self.drop_label.bind("<Button-1>", lambda _e: self._browse_file())
        self._dnd_ok = enable_file_drop(self.drop_frame, self._import_file, highlight_off=self._DROP_BG)
        if self._dnd_ok:
            enable_file_drop(self.drop_label, self._import_file, highlight_off=self._DROP_BG)

        hint = audio_import_hint()
        if hint:
            ttk.Label(self, text=hint, foreground="#666", wraplength=460, padding=(10, 0)).pack(anchor=tk.W)

        self.status_var = tk.StringVar(value="")
        ttk.Label(self, textvariable=self.status_var, padding=(10, 4)).pack(anchor=tk.W)

        bf = ttk.Frame(self, padding=10)
        bf.pack()
        ttk.Button(bf, text="▶ Preview stock sound", command=self._preview).pack(side=tk.LEFT, padx=4)
        ttk.Button(bf, text="Close", command=self.destroy).pack(side=tk.LEFT, padx=4)
        self._update_drop_hint()

    def _update_drop_hint(self) -> None:
        name = self._selected()
        if name:
            text = (
                f"Drop audio here to replace {name}\n"
                f"(WAV, MP3, FLAC, OGG, M4A… — or click to browse)"
            )
        else:
            text = "Select a sound above, then drop your audio file here\n(or click to browse)"
        self.drop_label.configure(text=text)

    def _selected(self) -> str | None:
        sel = self.tree.selection()
        return sel[0] if sel else None

    def _browse_file(self) -> None:
        if not self._selected():
            messagebox.showinfo("Pick a sound", "Select which drum sound to replace first.", parent=self)
            return
        exts = " ".join(f"*{s}" for s in sorted(COMMON_AUDIO_SUFFIXES))
        path = filedialog.askopenfilename(
            parent=self,
            title="Choose audio file",
            filetypes=[
                ("Audio files", exts),
                ("All files", "*.*"),
            ],
        )
        if path:
            self._import_file(Path(path))

    def _import_file(self, path: Path) -> None:
        name = self._selected()
        if not name:
            messagebox.showinfo("Pick a sound", "Select which drum sound to replace first.", parent=self)
            return
        try:
            slot = find_sample_entry(self.state.working_136, name)  # type: ignore[arg-type]
            pcm, report = import_sample_for_slot(slot, path, auto_fit=True)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("Cannot use this file", str(exc), parent=self)
            return
        if not report.ok:
            messagebox.showerror("Cannot use this file", "\n".join(report.errors), parent=self)
            return
        msg = f"Replace {name} with {path.name}?"
        if report.warnings:
            msg = "\n".join(report.warnings) + "\n\n" + msg
        if not messagebox.askyesno("Replace drum sound", msg, parent=self):
            return
        self.state.pending_samples[name] = pcm
        patched, _ = replace_sample(self.state.working_136, name, pcm, source=str(path))  # type: ignore[arg-type]
        self.state.working_136 = patched
        self.on_change(name)
        ms = 1000.0 * (len(pcm) // 2) / 44100
        self.status_var.set(f"✓ {name} ← {path.name} ({ms:.0f} ms). Build to save.")
        self._update_drop_hint()

    def _preview(self) -> None:
        name = self._selected()
        if not name:
            messagebox.showinfo("Pick a sound", "Select a sound to preview.", parent=self)
            return
        stop_playback()
        tmp = Path(tempfile.gettempdir()) / f"zoom_{name.replace('.raw', '')}.wav"
        preview_sample_to_wav(self.state.working_136, name, tmp)  # type: ignore[arg-type]
        try:
            play_wav(tmp)
        except RuntimeError as exc:
            messagebox.showinfo("Preview", f"Saved to:\n{tmp}\n\n{exc}", parent=self)


def run_gui() -> None:
    app = ZoomRhythmApp()
    app.mainloop()


if __name__ == "__main__":
    run_gui()
