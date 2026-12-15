from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Callable

from PIL import Image, ImageTk

from image_worldcup.scanner import (
    ANIMATED_IMAGE_EXTENSIONS,
    EXTERNAL_MEDIA_EXTENSIONS,
    ImageEntry,
    ScanCancelledError,
    ScanResult,
    ValidationSnapshot,
    load_animation_for_display,
    load_image_for_display,
    scan_images,
)
from image_worldcup.resources import configure_fonts, set_window_icon
from image_worldcup.tournament import Tournament, allowed_round_sizes
from image_worldcup.theme import COLORS, configure_theme, fit_filename, loading_row, section


@dataclass(frozen=True, slots=True)
class MediaPreview:
    frames: tuple[Image.Image, ...] = ()
    durations: tuple[int, ...] = ()

    @property
    def is_animated(self) -> bool:
        return len(self.frames) > 1


@dataclass(frozen=True, slots=True)
class _ScanRequest:
    token: int
    folder: Path
    extensions: frozenset[str]
    validation_snapshot: ValidationSnapshot


class WorldCupApp:
    EXTENSION_OPTIONS = ("jpg", "jpeg", "png", "webp", "gif", "mp4", "wav")

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self._font_family = configure_fonts(root)
        configure_theme(root, self._font_family)
        set_window_icon(root)
        self.root.title("로컬 이미지 이상형 월드컵")
        self.root.geometry("1400x800")
        self.root.minsize(1050, 650)

        self._selected_folder: Path | None = None
        self._scan_result: ScanResult | None = None
        self._scan_token = 0
        self._scan_queue: queue.Queue[tuple[int, ScanResult | None, Exception | None]] = (
            queue.Queue()
        )
        self._image_token = 0
        self._image_queue: queue.Queue[
            tuple[int, tuple[MediaPreview, ...] | None, Exception | None]
        ] = queue.Queue()
        self._tournament: Tournament | None = None
        self._current_entries: tuple[ImageEntry, ...] = ()
        self._current_media: tuple[MediaPreview, ...] = ()
        self._photo_images: list[ImageTk.PhotoImage | None] = [None, None]
        self._canvases: list[tk.Canvas] = []
        self._animation_jobs: list[str | None] = []
        self._animation_playing: list[bool] = []
        self._animation_frame_indices: list[int] = []
        self._resize_job: str | None = None
        self._selection_locked = False
        self._debounce_job: str | None = None
        self._debounce_request: _ScanRequest | None = None
        self._pending_scan_request: _ScanRequest | None = None
        self._active_scan_request: _ScanRequest | None = None
        self._active_cancel_event: threading.Event | None = None
        self._last_validation_snapshot: ValidationSnapshot = {}
        self._snapshot_folder: Path | None = None
        self._round_memory_size: int | None = None
        self._round_memory_folder: Path | None = None
        self._preview_ready = False
        self._is_champion_screen = False
        self._playback_buttons: list[ttk.Button | None] = []
        self._filename_labels: list[ttk.Label] = []
        self._choice_buttons: list[ttk.Button] = []
        self._loading_bar: ttk.Progressbar | None = None
        self._extension_values = {
            extension: True for extension in self.EXTENSION_OPTIONS
        }
        self._extension_vars: dict[str, tk.BooleanVar] = {}

        self._show_start_screen()
        self.root.after(100, self._poll_scan_queue)

    def _clear_root(self) -> None:
        self._image_token += 1
        for job in self._animation_jobs:
            if job is not None:
                self.root.after_cancel(job)
        if self._resize_job is not None:
            self.root.after_cancel(self._resize_job)
            self._resize_job = None
        for child in self.root.winfo_children():
            child.destroy()
        self._canvases = []
        self._current_entries = ()
        self._current_media = ()
        self._photo_images = [None, None]
        self._animation_jobs = []
        self._animation_playing = []
        self._animation_frame_indices = []
        self._choice_buttons = []
        self._playback_buttons = []
        self._filename_labels = []
        self._preview_ready = False
        self._is_champion_screen = False
        self._loading_bar = None

    def _show_start_screen(self) -> None:
        self._clear_root()
        self._tournament = None
        self._selection_locked = False

        container = ttk.Frame(self.root, padding=(32, 24))
        container.pack(fill="both", expand=True)
        ttk.Label(container, text="로컬 이미지 이상형 월드컵", style="Heading.TLabel").pack(anchor="w")
        ttk.Label(container, text="파일 형식과 폴더를 선택하고 나만의 월드컵을 시작하세요.",
                  style="Muted.TLabel").pack(anchor="w", pady=(4, 18))

        extension_group = section(container, "1  파일 형식", "월드컵에 포함할 파일 형식을 선택하세요.")
        extension_group.pack(fill="x", pady=(0, 12))
        choices = ttk.Frame(extension_group, style="Card.TFrame", padding=0)
        choices.configure(relief="flat", borderwidth=0)
        choices.pack(fill="x")
        self._extension_vars = {}
        for column, extension in enumerate(self.EXTENSION_OPTIONS):
            variable = tk.BooleanVar(value=self._extension_values[extension])
            self._extension_vars[extension] = variable
            ttk.Checkbutton(choices, text=extension.upper(), variable=variable,
                            command=self._extensions_changed, style="Card.TCheckbutton").grid(
                                row=0, column=column, sticky="w", padx=(0, 12))
            choices.columnconfigure(column, weight=1)
        ttk.Label(extension_group, text="GIF·애니메이션 WebP는 화면에서, MP4·WAV는 기본 플레이어에서 재생됩니다.",
                  style="CardMuted.TLabel").pack(anchor="w", pady=(10, 0))

        folder_group = section(container, "2  미디어 폴더", "후보 파일이 저장된 폴더를 선택하세요.")
        folder_group.pack(fill="x", pady=(0, 12))
        folder_row = ttk.Frame(folder_group, style="Card.TFrame")
        folder_row.configure(relief="flat", borderwidth=0)
        folder_row.pack(fill="x")
        self._folder_var = tk.StringVar(value=str(self._selected_folder) if self._selected_folder else "")
        ttk.Entry(folder_row, textvariable=self._folder_var, state="readonly").pack(side="left", fill="x", expand=True, padx=(0, 8))
        ttk.Button(folder_row, text="폴더 선택", command=self._choose_folder).pack(side="right")

        self._status_var = tk.StringVar(value="폴더를 선택해 주세요.")
        ttk.Label(container, textvariable=self._status_var, style="Status.TLabel").pack(anchor="w", pady=(4, 8))
        self._scan_progress = ttk.Progressbar(container, mode="indeterminate", length=320)
        round_row = ttk.Frame(container)
        self._round_row = round_row
        round_row.pack(fill="x", pady=(8, 0))
        ttk.Label(round_row, text="시작 라운드", style="Section.TLabel").pack(side="left", padx=(0, 12))
        self._round_var = tk.StringVar()
        self._round_combo = ttk.Combobox(round_row, textvariable=self._round_var, state="disabled", width=12)
        self._round_combo.pack(side="left")
        self._round_combo.bind("<<ComboboxSelected>>", self._on_round_selected)
        self._start_button = ttk.Button(round_row, text="월드컵 시작", command=self._start_tournament,
                                        state="disabled", style="Primary.TButton")
        self._start_button.pack(side="right")

        if self._scan_result is not None:
            self._apply_scan_result(self._scan_result)

    def _choose_folder(self) -> None:
        if not self._selected_extensions():
            messagebox.showwarning("확장자 선택 필요", "확장자를 하나 이상 선택해 주세요.")
            return
        selected = filedialog.askdirectory(title="미디어 폴더 선택")
        if not selected:
            return
        canonical = Path(selected).resolve(strict=False)
        previous_folder = self._snapshot_folder or self._selected_folder
        if previous_folder is None or canonical != previous_folder:
            self._last_validation_snapshot = {}
            self._round_memory_size = None
            self._round_memory_folder = None
            self._round_var.set("")
        self._selected_folder = canonical
        self._folder_var.set(str(self._selected_folder))
        self._begin_scan(self._selected_folder)

    def _selected_extensions(self) -> frozenset[str]:
        return frozenset(
            f".{extension}"
            for extension, variable in self._extension_vars.items()
            if variable.get()
        )

    @staticmethod
    def _parse_round(value: str) -> int | None:
        try:
            return int(value.removesuffix("강"))
        except (TypeError, ValueError):
            return None

    def _capture_current_round(self, folder: Path | None = None) -> None:
        # Only explicit choices are captured: ComboboxSelected or tournament start.
        size = self._parse_round(self._round_var.get())
        if size is None:
            return
        self._round_memory_size = size
        self._round_memory_folder = folder or self._snapshot_folder or self._selected_folder

    def _on_round_selected(self, _event=None) -> None:
        self._capture_current_round(self._selected_folder or self._snapshot_folder)

    @staticmethod
    def _default_round_size(sizes: tuple[int, ...]) -> int:
        return min(16, sizes[-1])

    def _invalidate_scan_output(self, status: str | None = None) -> None:
        self._scan_result = None
        self._stop_scan_progress()
        self._status_var.set(status or "미디어 파일을 검사하고 있습니다...")
        self._round_var.set("")
        self._round_combo.configure(values=(), state="disabled")
        self._start_button.configure(state="disabled")

    def _cancel_active_scan(self) -> None:
        if self._active_cancel_event is not None:
            self._active_cancel_event.set()

    def _cancel_debounce(self) -> None:
        if self._debounce_job is not None:
            self.root.after_cancel(self._debounce_job)
            self._debounce_job = None
        self._debounce_request = None

    def _make_scan_request(self, folder: Path) -> _ScanRequest:
        # Folder arguments come from the already-canonical selection; do not re-resolve.
        if self._snapshot_folder is None:
            self._snapshot_folder = folder
        elif self._snapshot_folder != folder:
            self._last_validation_snapshot = {}
            self._round_memory_size = None
            self._round_memory_folder = None
            self._snapshot_folder = folder
        self._scan_token += 1
        return _ScanRequest(
            token=self._scan_token,
            folder=folder,
            extensions=self._selected_extensions(),
            validation_snapshot=self._last_validation_snapshot,
        )

    def _submit_scan_request(self, request: _ScanRequest) -> None:
        self._invalidate_scan_output()
        if self._active_scan_request is None:
            self._launch_scan_request(request)
        else:
            self._pending_scan_request = request
            self._cancel_active_scan()

    def _launch_scan_request(self, request: _ScanRequest) -> None:
        self._pending_scan_request = None
        self._active_scan_request = request
        cancel_event = threading.Event()
        self._active_cancel_event = cancel_event
        self._status_var.set("미디어 파일을 검사하고 있습니다...")
        self._scan_progress.pack(pady=(0, 16), before=self._round_row)
        self._scan_progress.start(12)
        folder, extensions = request.folder, request.extensions
        snapshot, token = request.validation_snapshot, request.token

        def worker() -> None:
            try:
                result = scan_images(
                    folder, extensions,
                    cancel_event=cancel_event,
                    prior_validation_snapshot=snapshot,
                )
                self._scan_queue.put((token, result, None))
            except Exception as error:
                self._scan_queue.put((token, None, error))

        threading.Thread(target=worker, daemon=True).start()

    def _launch_pending_scan(self) -> None:
        pending = self._pending_scan_request
        if (
            pending is not None
            and self._active_scan_request is None
            and pending.token == self._scan_token
        ):
            self._launch_scan_request(pending)

    def _schedule_scan_debounced(self, folder: Path) -> None:
        self._cancel_debounce()
        self._pending_scan_request = None
        request = self._make_scan_request(folder)
        self._debounce_request = request
        self._invalidate_scan_output()
        self._cancel_active_scan()
        self._debounce_job = self.root.after(250, self._fire_debounced_scan)

    def _fire_debounced_scan(self) -> None:
        self._debounce_job = None
        request, self._debounce_request = self._debounce_request, None
        if request is None:
            return
        if self._active_scan_request is None:
            self._launch_scan_request(request)
        else:
            self._pending_scan_request = request
            self._cancel_active_scan()

    def _extensions_changed(self) -> None:
        self._extension_values = {
            extension: variable.get()
            for extension, variable in self._extension_vars.items()
        }
        extensions = self._selected_extensions()
        if not extensions:
            self._cancel_debounce()
            self._pending_scan_request = None
            self._cancel_active_scan()
            self._scan_token += 1
            self._invalidate_scan_output("확장자를 하나 이상 선택해 주세요.")
            return
        if self._selected_folder is not None:
            self._schedule_scan_debounced(self._selected_folder)

    def _begin_scan(self, folder: Path) -> None:
        self._cancel_debounce()
        request = self._make_scan_request(folder)
        self._submit_scan_request(request)

    def _poll_scan_queue(self) -> None:
        try:
            while True:
                token, result, error = self._scan_queue.get_nowait()
                matched = None
                if (
                    self._active_scan_request is not None
                    and token == self._active_scan_request.token
                ):
                    matched = self._active_scan_request
                    self._active_scan_request = None
                    self._active_cancel_event = None
                if token == self._scan_token and matched is not None:
                    if isinstance(error, ScanCancelledError):
                        pass
                    elif error is not None:
                        self._stop_scan_progress()
                        self._status_var.set("폴더를 검사하지 못했습니다.")
                        messagebox.showerror("폴더 검사 실패", str(error))
                    elif result is not None:
                        self._scan_result = result
                        self._last_validation_snapshot = dict(result.validation_snapshot)
                        self._snapshot_folder = matched.folder
                        self._apply_scan_result(result)
                if matched is not None:
                    self._launch_pending_scan()
        except queue.Empty:
            pass
        self.root.after(100, self._poll_scan_queue)

        try:
            while True:
                token, images, error = self._image_queue.get_nowait()
                if token != self._image_token:
                    continue
                if error is not None:
                    self._abort_for_missing_image(error)
                elif images is not None:
                    self._finish_image_load(images)
        except queue.Empty:
            pass

    def _stop_scan_progress(self) -> None:
        self._scan_progress.stop()
        self._scan_progress.pack_forget()

    def _apply_scan_result(self, result: ScanResult) -> None:
        self._stop_scan_progress()
        self._status_var.set(
            f"사용 가능한 미디어 {result.valid_count}개 · 제외된 파일 {result.invalid_count}개"
        )
        sizes = allowed_round_sizes(result.valid_count)
        if not sizes:
            self._status_var.set(
                f"사용 가능한 미디어 {result.valid_count}개 · 제외된 파일 {result.invalid_count}개"
                " · 월드컵을 시작하려면 유효한 미디어가 2개 이상 필요합니다."
            )
            self._round_var.set("")
            self._round_combo.configure(values=(), state="disabled")
            self._start_button.configure(state="disabled")
            return

        values = tuple(f"{size}강" for size in sizes)
        self._round_combo.configure(values=values, state="readonly")
        folder = self._selected_folder or self._snapshot_folder
        if (
            self._round_memory_size in sizes
            and folder is not None
            and self._round_memory_folder == folder
        ):
            chosen = self._round_memory_size
        else:
            chosen = self._default_round_size(sizes)
        self._round_var.set(f"{chosen}강")
        self._start_button.configure(state="normal")

    def _start_tournament(self) -> None:
        if self._scan_result is None:
            return
        self._capture_current_round(self._selected_folder or self._snapshot_folder)
        try:
            size = int(self._round_var.get().removesuffix("강"))
            self._tournament = Tournament(self._scan_result.images, size)
        except (ValueError, RuntimeError) as error:
            messagebox.showerror("시작할 수 없음", str(error))
            return
        self._show_match_screen()

    def _show_match_screen(self) -> None:
        tournament = self._tournament
        if tournament is None or tournament.current_match is None:
            return

        self._clear_root()
        self._is_champion_screen = False
        self._preview_ready = False
        self._selection_locked = True

        outer = ttk.Frame(self.root, padding=20)
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(0, weight=1)
        outer.columnconfigure(1, weight=0, minsize=370)
        outer.rowconfigure(0, weight=1)

        game_area = ttk.Frame(outer)
        game_area.grid(row=0, column=0, sticky="nsew", padx=(0, 16))
        ttk.Label(
            game_area,
            text=(
                f"{tournament.round_label}  "
                f"{tournament.match_number}/{tournament.round_match_count} 경기"
            ),
            font=(self._font_family, 18, "bold"),
        ).pack(pady=(0, 16))
        ttk.Label(
            game_area,
            text="정적 이미지는 선택, 재생 미디어는 재생하세요.",
            wraplength=640,
        ).pack(pady=(0, 10))

        self._loading_bar = loading_row(game_area, "미디어를 불러오는 중입니다...")

        match_frame = ttk.Frame(game_area)
        match_frame.pack(fill="both", expand=True)
        match_frame.columnconfigure(0, weight=1, uniform="match")
        match_frame.columnconfigure(1, weight=1, uniform="match")
        match_frame.rowconfigure(0, weight=1)

        match = tournament.current_match
        for index, entry in enumerate(match.participants):
            card = ttk.Frame(match_frame, padding=8, style="Card.TFrame")
            card.grid(row=0, column=index, sticky="nsew", padx=8)
            card.rowconfigure(0, weight=1)
            card.columnconfigure(0, weight=1)

            canvas = tk.Canvas(
                card,
                background=COLORS.preview,
                highlightthickness=0,
                cursor="hand2",
            )
            canvas.grid(row=0, column=0, sticky="nsew")
            canvas.bind("<Button-1>", self._preview_click_handler(index, entry))
            canvas.bind("<Configure>", self._schedule_image_render)
            loading_text = (
                "재생 준비 중..." if entry.is_playable else "불러오는 중..."
            )
            canvas.create_text(
                20, 20, text=loading_text, fill=COLORS.surface, anchor="nw",
                font=(self._font_family, 12),
            )
            self._canvases.append(canvas)

            filename_label = ttk.Label(card, text=entry.name, anchor="center")
            filename_label.grid(row=1, column=0, sticky="ew", pady=(8, 0))
            fit_filename(filename_label, entry.name, (self._font_family, 10))
            self._filename_labels.append(filename_label)

            button = ttk.Button(
                card,
                text="선택",
                style="Primary.TButton",
                command=lambda selected=entry: self._select_winner(selected),
                state="disabled",
            )
            button.grid(row=2, column=0, sticky="ew", pady=(4, 0), ipady=6)
            self._choice_buttons.append(button)

            playback_button = None
            if entry.extension in ANIMATED_IMAGE_EXTENSIONS | EXTERNAL_MEDIA_EXTENSIONS:
                provisional = (
                    "기본 플레이어에서 열기"
                    if entry.opens_in_external_player
                    else "재생"
                )
                playback_button = ttk.Button(
                    card,
                    text=provisional,
                    command=lambda i=index, e=entry: self._toggle_playback(i, e),
                    state="disabled",
                )
                playback_button.grid(row=3, column=0, sticky="ew", pady=(4, 0))
            self._playback_buttons.append(playback_button)

        self._create_history_panel(outer).grid(row=0, column=1, sticky="nsew")
        self._begin_image_load(tournament.current_match.participants)

    def _begin_image_load(self, entries: tuple[ImageEntry, ...]) -> None:
        self._image_token += 1
        token = self._image_token
        self._current_entries = entries

        def worker() -> None:
            try:
                previews: list[MediaPreview] = []
                for entry in entries:
                    if entry.extension in EXTERNAL_MEDIA_EXTENSIONS:
                        previews.append(MediaPreview())
                    elif entry.extension in ANIMATED_IMAGE_EXTENSIONS:
                        frames, durations = load_animation_for_display(entry.path)
                        previews.append(MediaPreview(frames, durations))
                    else:
                        previews.append(
                            MediaPreview((load_image_for_display(entry.path),), (100,))
                        )
                self._image_queue.put((token, tuple(previews), None))
            except Exception as error:
                self._image_queue.put((token, None, error))

        threading.Thread(target=worker, daemon=True).start()

    def _finish_image_load(self, previews: tuple[MediaPreview, ...]) -> None:
        self._current_media = previews
        self._animation_jobs = [None] * len(previews)
        self._animation_playing = [False] * len(previews)
        self._animation_frame_indices = [0] * len(previews)
        if self._loading_bar is not None:
            loading_row = self._loading_bar.master
            self._loading_bar.stop()
            loading_row.destroy()
            self._loading_bar = None
        # Draw synchronously in this same callback before enabling any action,
        # so clicks can only land after the initial render has run.
        self._render_images()
        for button in self._choice_buttons:
            button.configure(state="normal")
        self._update_playback_buttons()
        self._preview_ready = True
        if not self._is_champion_screen:
            self._selection_locked = False

    def _update_playback_buttons(self) -> None:
        for index, button in enumerate(self._playback_buttons):
            if button is None or index >= len(self._current_media):
                continue
            if index >= len(self._current_entries):
                continue
            entry = self._current_entries[index]
            preview = self._current_media[index]
            if entry.opens_in_external_player:
                button.configure(text="기본 플레이어에서 열기", state="normal")
            elif preview.is_animated:
                button.configure(text="재생", state="normal")
            else:
                button.destroy()
                self._playback_buttons[index] = None
                if self._is_champion_screen and self._canvases:
                    self._canvases[0].configure(cursor="")

    def _create_history_panel(self, parent: ttk.Frame) -> ttk.Frame:
        panel = ttk.LabelFrame(parent, text="대진 히스토리", padding=10)
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(1, weight=1)

        tournament = self._tournament
        completed = len(tournament.history) if tournament is not None else 0
        ttk.Label(panel, text=f"완료된 경기 {completed}개").grid(
            row=0, column=0, sticky="w", pady=(0, 8)
        )

        tree = ttk.Treeview(
            panel,
            columns=("matchup", "winner"),
            show="tree headings",
            selectmode="none",
        )
        tree.heading("#0", text="경기")
        tree.heading("matchup", text="대진")
        tree.heading("winner", text="선택")
        tree.column("#0", width=58, minwidth=52, stretch=False)
        tree.column("matchup", width=175, minwidth=120, stretch=True)
        tree.column("winner", width=105, minwidth=80, stretch=True)

        scroll = ttk.Scrollbar(panel, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        tree.grid(row=1, column=0, sticky="nsew")
        scroll.grid(row=1, column=1, sticky="ns")

        if tournament is None:
            return panel

        groups: dict[str, str] = {}

        def round_group(label: str) -> str:
            if label not in groups:
                groups[label] = tree.insert("", "end", text=label, open=True)
            return groups[label]

        for result in tournament.history:
            matchup = f"{result.match.left.name}  vs  {result.match.right.name}"
            tree.insert(
                round_group(result.round_label),
                "end",
                text=f"{result.match_number}경기",
                values=(matchup, f"✓ {result.winner.name}"),
            )

        current = tournament.current_match
        if current is not None:
            tree.insert(
                round_group(tournament.round_label),
                "end",
                text=f"{tournament.match_number}경기",
                values=(f"{current.left.name}  vs  {current.right.name}", "선택 대기"),
                tags=("current",),
            )
            tree.tag_configure("current", background=COLORS.secondary_soft)
        return panel

    def _preview_click_handler(
        self, index: int, entry: ImageEntry
    ) -> Callable[[tk.Event], None]:
        return lambda _event: self._handle_preview_click(index, entry)

    def _entry_is_current(self, index: int, entry: ImageEntry) -> bool:
        return (
            0 <= index < len(self._current_entries)
            and index < len(self._current_media)
            and self._current_entries[index].key == entry.key
        )

    def _handle_preview_click(self, index: int, entry: ImageEntry) -> None:
        if not self._preview_ready:
            return
        if not self._entry_is_current(index, entry):
            return
        preview = self._current_media[index]
        if entry.opens_in_external_player or preview.is_animated:
            self._toggle_playback(index, entry)
        elif not self._is_champion_screen:
            self._select_winner(entry)

    def _toggle_playback(self, index: int, entry: ImageEntry) -> None:
        if not self._preview_ready:
            return
        if not self._entry_is_current(index, entry):
            return
        if entry.opens_in_external_player:
            self._open_in_default_player(entry.path)
            return
        preview = self._current_media[index]
        if not preview.is_animated:
            return
        self._animation_playing[index] = not self._animation_playing[index]
        if index < len(self._playback_buttons) and self._playback_buttons[index] is not None:
            self._playback_buttons[index].configure(
                text="일시정지" if self._animation_playing[index] else "재생"
            )
        if self._animation_playing[index]:
            self._schedule_next_frame(index)
        else:
            job = self._animation_jobs[index]
            if job is not None:
                self.root.after_cancel(job)
                self._animation_jobs[index] = None
        self._render_media(index)

    def _open_in_default_player(self, path: Path) -> None:
        try:
            if sys.platform == "win32":
                os.startfile(path)  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(path)])
            else:
                subprocess.Popen(["xdg-open", str(path)])
        except (OSError, subprocess.SubprocessError) as error:
            messagebox.showerror("재생 실패", f"기본 플레이어를 열 수 없습니다.\n\n{error}")

    def _schedule_next_frame(self, index: int) -> None:
        if index >= len(self._current_media) or not self._animation_playing[index]:
            return
        preview = self._current_media[index]
        frame_index = self._animation_frame_indices[index]
        duration = preview.durations[frame_index]
        self._animation_jobs[index] = self.root.after(
            duration, lambda: self._advance_animation(index)
        )

    def _advance_animation(self, index: int) -> None:
        if index >= len(self._current_media) or not self._animation_playing[index]:
            return
        preview = self._current_media[index]
        self._animation_frame_indices[index] = (
            self._animation_frame_indices[index] + 1
        ) % len(preview.frames)
        self._animation_jobs[index] = None
        self._render_media(index)
        self._schedule_next_frame(index)

    def _schedule_image_render(self, _event: tk.Event | None = None) -> None:
        if self._resize_job is not None:
            self.root.after_cancel(self._resize_job)
        self._resize_job = self.root.after(120, self._render_images)

    def _render_images(self) -> None:
        self._resize_job = None
        if len(self._canvases) != len(self._current_media):
            return
        for index in range(len(self._current_media)):
            self._render_media(index)

    def _render_media(self, index: int) -> None:
        if index >= len(self._canvases) or index >= len(self._current_media):
            return
        canvas = self._canvases[index]
        preview = self._current_media[index]
        entry = self._current_entries[index]
        canvas.delete("all")

        if not preview.frames:
            media_name = "동영상" if entry.extension == ".mp4" else "오디오"
            canvas.create_text(
                canvas.winfo_width() // 2,
                canvas.winfo_height() // 2,
                text=f"▶ {media_name}\n\n클릭하면 기본 플레이어에서 재생됩니다.",
                fill=COLORS.surface,
                justify="center",
                font=(self._font_family, 16, "bold"),
                anchor="center",
            )
            return

        frame_index = self._animation_frame_indices[index]
        source = preview.frames[frame_index]
        width = max(100, canvas.winfo_width() - 20)
        height = max(100, canvas.winfo_height() - 20)
        rendered = source.copy()
        rendered.thumbnail((width, height), Image.Resampling.LANCZOS)
        photo = ImageTk.PhotoImage(rendered)
        self._photo_images[index] = photo
        canvas.create_image(
            canvas.winfo_width() // 2,
            canvas.winfo_height() // 2,
            image=photo,
            anchor="center",
        )
        if preview.is_animated:
            state = "Ⅱ 일시정지" if self._animation_playing[index] else "▶ 재생"
            canvas.create_text(
                16,
                16,
                text=state,
                fill=COLORS.surface,
                anchor="nw",
                font=(self._font_family, 11, "bold"),
            )

    def _select_winner(self, winner: ImageEntry) -> None:
        if self._selection_locked or self._tournament is None:
            return
        if self._is_champion_screen:
            return
        if not self._preview_ready:
            return
        if not any(entry.key == winner.key for entry in self._current_entries):
            return
        match = self._tournament.current_match
        if match is None or winner.key not in {p.key for p in match.participants}:
            return
        self._selection_locked = True
        try:
            self._tournament.select(winner)
        except (ValueError, RuntimeError) as error:
            self._selection_locked = False
            messagebox.showerror("선택 오류", str(error))
            return

        if self._tournament.is_finished:
            self._show_champion_screen()
        else:
            self._show_match_screen()

    def _abort_for_missing_image(self, error: Exception) -> None:
        messagebox.showerror(
            "미디어를 읽을 수 없음",
            "대회 진행 중 미디어가 삭제되었거나 읽을 수 없게 되었습니다.\n"
            "폴더를 다시 검사합니다.\n\n"
            f"{error}",
        )
        folder = self._selected_folder
        self._scan_result = None
        self._last_validation_snapshot = {}
        self._show_start_screen()
        if folder is not None:
            self._begin_scan(folder)

    def _show_champion_screen(self) -> None:
        if self._tournament is None or self._tournament.champion is None:
            return
        champion = self._tournament.champion

        self._clear_root()
        self._is_champion_screen = True
        self._preview_ready = False
        self._photo_images = [None, None]

        outer = ttk.Frame(self.root, padding=24)
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(0, weight=1)
        outer.columnconfigure(1, weight=0, minsize=370)
        outer.rowconfigure(0, weight=1)

        winner_area = ttk.Frame(outer)
        winner_area.grid(row=0, column=0, sticky="nsew", padx=(0, 16))
        ttk.Label(
            winner_area,
            text="우승",
            style="Heading.TLabel",
        ).pack(pady=(0, 12))
        champion_label = ttk.Label(
            winner_area,
            text=champion.name,
            font=(self._font_family, 16, "bold"),
            anchor="center",
        )
        champion_label.pack(fill="x", pady=(0, 10))
        fit_filename(champion_label, champion.name, (self._font_family, 16, "bold"))
        self._filename_labels.append(champion_label)

        self._loading_bar = loading_row(winner_area, "우승 미디어를 불러오는 중입니다...")

        canvas = tk.Canvas(
            winner_area,
            background=COLORS.preview,
            highlightthickness=0,
            height=420,
            cursor="hand2" if champion.is_playable else "",
        )
        canvas.pack(fill="both", expand=True)
        canvas.bind("<Configure>", self._schedule_image_render)
        canvas.bind("<Button-1>", self._preview_click_handler(0, champion))
        self._canvases = [canvas]

        playback_button = None
        if champion.extension in ANIMATED_IMAGE_EXTENSIONS | EXTERNAL_MEDIA_EXTENSIONS:
            provisional = (
                "기본 플레이어에서 열기"
                if champion.opens_in_external_player
                else "재생"
            )
            playback_button = ttk.Button(
                winner_area,
                text=provisional,
                command=lambda e=champion: self._toggle_playback(0, e),
                state="disabled",
            )
            playback_button.pack(fill="x", pady=(8, 0))
        self._playback_buttons = [playback_button]

        path_var = tk.StringVar(value=str(champion.path))
        ttk.Entry(winner_area, textvariable=path_var, state="readonly").pack(
            fill="x", pady=(12, 12)
        )

        buttons = ttk.Frame(winner_area)
        buttons.pack()
        ttk.Button(
            buttons,
            text="같은 폴더에서 다시 시작",
            style="Primary.TButton",
            command=self._restart_same_folder,
        ).pack(side="left", padx=6, ipadx=8, ipady=5)
        ttk.Button(
            buttons,
            text="새 폴더 선택",
            command=self._choose_new_folder,
        ).pack(side="left", padx=6, ipadx=8, ipady=5)
        self._create_history_panel(outer).grid(row=0, column=1, sticky="nsew")
        self._begin_image_load((champion,))

    def _restart_same_folder(self) -> None:
        folder = self._selected_folder
        self._scan_result = None
        self._show_start_screen()
        if folder is not None:
            self._begin_scan(folder)

    def _choose_new_folder(self) -> None:
        self._selected_folder = None
        self._scan_result = None
        self._show_start_screen()
        self.root.after_idle(self._choose_folder)


def run_app() -> None:
    root = tk.Tk()
    WorldCupApp(root)
    root.mainloop()
