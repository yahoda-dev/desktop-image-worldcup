"""Headless UI logic tests using fakes; never constructs Tk widgets."""
from __future__ import annotations

import queue
import threading
import time
from pathlib import Path

from PIL import Image

from image_worldcup import ui
from image_worldcup.scanner import (
    ImageEntry,
    ScanCancelledError,
    ScanResult,
)
from image_worldcup.ui import MediaPreview, WorldCupApp


class FakeVar:
    def __init__(self, value=""):
        self._value = value

    def get(self):
        return self._value

    def set(self, value):
        self._value = value


class FakeWidget:
    def __init__(self):
        self.attrs = {}
        self.state = None
        self.destroyed = False
        self.master = None

    def destroy(self):
        self.destroyed = True

    def configure(self, **kw):
        self.attrs.update(kw)
        if "state" in kw:
            self.state = kw["state"]

    def pack(self, *a, **kw):
        pass

    def pack_forget(self):
        pass

    def start(self, *a):
        pass

    def stop(self):
        pass

    def bind(self, *a, **kw):
        pass


class FakeRoot:
    def __init__(self):
        self.jobs = {}
        self._next = 0
        self.cancelled = []

    def after(self, delay, cb):
        self._next += 1
        job = str(self._next)
        self.jobs[job] = (delay, cb)
        return job

    def after_cancel(self, job):
        self.cancelled.append(job)
        self.jobs.pop(job, None)

    def after_idle(self, cb):
        return self.after(0, cb)

    def fire(self, job):
        _, cb = self.jobs.pop(job)
        cb()


def make_app() -> WorldCupApp:
    app = WorldCupApp.__new__(WorldCupApp)
    app.root = FakeRoot()
    app._font_family = "Sans"
    app._selected_folder = None
    app._scan_result = None
    app._scan_token = 0
    app._scan_queue = queue.Queue()
    app._image_token = 0
    app._image_queue = queue.Queue()
    app._tournament = None
    app._current_entries = ()
    app._current_media = ()
    app._photo_images = [None, None]
    app._canvases = []
    app._animation_jobs = []
    app._animation_playing = []
    app._animation_frame_indices = []
    app._resize_job = None
    app._selection_locked = False
    app._debounce_job = None
    app._debounce_request = None
    app._pending_scan_request = None
    app._active_scan_request = None
    app._active_cancel_event = None
    app._last_validation_snapshot = {}
    app._snapshot_folder = None
    app._round_memory_size = None
    app._round_memory_folder = None
    app._preview_ready = False
    app._is_champion_screen = False
    app._playback_buttons = []
    app._filename_labels = []
    app._choice_buttons = []
    app._loading_bar = None
    app._extension_values = {e: True for e in WorldCupApp.EXTENSION_OPTIONS}
    app._extension_vars = {e: FakeVar(True) for e in WorldCupApp.EXTENSION_OPTIONS}
    app._status_var = FakeVar("")
    app._folder_var = FakeVar("")
    app._round_var = FakeVar("")
    app._round_combo = FakeWidget()
    app._start_button = FakeWidget()
    app._scan_progress = FakeWidget()
    app._round_row = FakeWidget()
    return app


def wait_until(cond, poll_app=None, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if poll_app is not None:
            poll_app._poll_scan_queue()
        if cond():
            return
        time.sleep(0.005)
    raise AssertionError("condition not met in time")


def entries(folder: Path, n: int):
    return tuple(ImageEntry(folder / f"{i}.png") for i in range(n))


class BlockingScanner:
    """First call blocks until cancelled; later calls return a result."""

    def __init__(self, result):
        self.result = result
        self.calls = []
        self.concurrent = 0
        self.max_concurrent = 0
        self.priors = []

    def __call__(self, folder, extensions, cancel_event=None, prior_validation_snapshot=None):
        self.calls.append((Path(folder), frozenset(extensions)))
        self.priors.append(prior_validation_snapshot)
        self.concurrent += 1
        self.max_concurrent = max(self.max_concurrent, self.concurrent)
        try:
            if len(self.calls) == 1:
                deadline = time.monotonic() + 5
                while not cancel_event.is_set() and time.monotonic() < deadline:
                    time.sleep(0.005)
                raise ScanCancelledError("cancelled")
            return self.result
        finally:
            self.concurrent -= 1


def test_debounce_latest_wins_single_active_superseded(tmp_path, monkeypatch):
    app = make_app()
    app._selected_folder = tmp_path
    result = ScanResult(entries(tmp_path, 2), 0, {})
    scanner = BlockingScanner(result)
    monkeypatch.setattr(ui, "scan_images", scanner)
    app._begin_scan(tmp_path)
    wait_until(lambda: len(scanner.calls) == 1)

    app._extension_vars["jpg"].set(True)
    app._extensions_changed()
    app._extension_vars["webp"].set(True)
    app._extensions_changed()
    assert len(app.root.jobs) == 1  # only newest debounce remains
    assert app._active_cancel_event.is_set()
    assert app._scan_result is None
    assert app._start_button.state == "disabled"

    app.root.fire(app._debounce_job)
    assert len(scanner.calls) == 1  # pending, not launched while active
    assert app._pending_scan_request is not None

    wait_until(lambda: app._scan_result is not None, poll_app=app)
    assert scanner.max_concurrent == 1
    assert len(scanner.calls) == 2
    assert {".jpg", ".webp"} <= scanner.calls[1][1]
    assert app._active_scan_request is None


def test_folder_choice_immediate_when_idle_and_pending_when_active(tmp_path, monkeypatch):
    app = make_app()
    other = tmp_path / "other"
    other.mkdir()
    result = ScanResult(entries(other, 2), 0, {})
    scanner = BlockingScanner(result)
    monkeypatch.setattr(ui, "scan_images", scanner)
    monkeypatch.setattr(ui.filedialog, "askdirectory", lambda title=None: str(other))
    app._choose_folder()  # idle -> immediate
    wait_until(lambda: len(scanner.calls) == 1)
    assert app._snapshot_folder == other.resolve()

    monkeypatch.setattr(ui.filedialog, "askdirectory", lambda title=None: str(tmp_path))
    app._choose_folder()  # active -> pending replacement
    assert len(scanner.calls) == 1
    assert app._active_cancel_event.is_set()
    wait_until(lambda: app._scan_result is not None, poll_app=app)
    assert scanner.calls[1][0] == tmp_path.resolve()
    assert scanner.max_concurrent == 1


def test_all_unchecked_cancels_debounce_pending_and_active(tmp_path, monkeypatch):
    app = make_app()
    app._selected_folder = tmp_path
    scanner = BlockingScanner(ScanResult(entries(tmp_path, 2), 0, {}))
    monkeypatch.setattr(ui, "scan_images", scanner)
    app._begin_scan(tmp_path)
    wait_until(lambda: len(scanner.calls) == 1)
    app._extensions_changed()
    app.root.fire(app._debounce_job)  # now pending behind active
    assert app._pending_scan_request is not None

    for var in app._extension_vars.values():
        var.set(False)
    app._extensions_changed()
    assert app._pending_scan_request is None
    assert app._debounce_request is None
    assert app._debounce_job is None
    assert app._active_cancel_event.is_set()
    assert app._start_button.state == "disabled"
    assert "하나 이상" in app._status_var.get()
    wait_until(lambda: app._active_scan_request is None, poll_app=app)
    time.sleep(0.05)
    assert len(scanner.calls) == 1
    assert app._scan_result is None


def test_round_default_memory_restore_and_insufficient(tmp_path, monkeypatch):
    app = make_app()
    folder = tmp_path / "a"
    folder.mkdir()
    app._selected_folder = folder.resolve()
    app._snapshot_folder = folder.resolve()
    app._apply_scan_result(ScanResult(entries(folder, 20), 0, {}))
    assert app._round_var.get() == "16강"  # min(16, largest allowed)
    app._round_var.set("4강")
    app._on_round_selected()
    app._apply_scan_result(ScanResult(entries(folder, 20), 0, {}))
    assert app._round_var.get() == "4강"
    # Auto-fallback from a narrower filter must not overwrite explicit memory.
    app._apply_scan_result(ScanResult(entries(folder, 3), 0, {}))
    assert app._round_var.get() == "2강"
    app._apply_scan_result(ScanResult(entries(folder, 20), 0, {}))
    assert app._round_var.get() == "4강"
    # Memory unavailable for this count -> default largest allowed.
    app._apply_scan_result(ScanResult(entries(folder, 5), 0, {}))
    assert app._round_var.get() == "4강"
    app._round_memory_size = 6
    app._apply_scan_result(ScanResult(entries(folder, 5), 0, {}))
    assert app._round_var.get() == "4강"
    assert app._round_combo.attrs["values"] == ("2강", "4강")

    warnings = []
    monkeypatch.setattr(ui.messagebox, "showwarning", lambda *a: warnings.append(a))
    app._apply_scan_result(ScanResult(entries(folder, 1), 1, {}))
    assert warnings == []
    assert "2개 이상" in app._status_var.get()
    assert app._round_combo.state == "disabled"
    assert app._start_button.state == "disabled"


def _img():
    return Image.new("RGB", (8, 8), "red")


class StubTournament:
    def __init__(self, participants):
        self.participants = participants
        self.selected = []
        self.is_finished = False
        self.current_match = type("M", (), {"participants": participants})()
        self.champion = None

    def select(self, winner):
        self.selected.append(winner)


def make_match_app(entry_list, previews, champion=False):
    app = make_app()
    app._current_entries = tuple(entry_list)
    app._current_media = tuple(previews)
    app._preview_ready = True
    app._is_champion_screen = champion
    app._selection_locked = False
    app._animation_playing = [False] * len(entry_list)
    app._animation_jobs = [None] * len(entry_list)
    app._animation_frame_indices = [0] * len(entry_list)
    app._playback_buttons = [FakeWidget() for _ in entry_list]
    app._tournament = StubTournament(tuple(entry_list))
    app._render_media = lambda index: None
    opened = []
    shown = []
    app._open_in_default_player = opened.append
    app._show_match_screen = lambda: shown.append("match")
    app._show_champion_screen = lambda: shown.append("champion")
    return app, opened, shown


def test_static_and_one_frame_click_selects_but_playback_never_does():
    static = ImageEntry(Path("/x/a.png"))
    one_frame_webp = ImageEntry(Path("/x/b.webp"))
    one_frame_gif = ImageEntry(Path("/x/c.gif"))
    previews = [MediaPreview((_img(),), (100,))] * 3
    app, opened, _ = make_match_app([static, one_frame_webp, one_frame_gif], previews)
    buttons = list(app._playback_buttons)
    app._update_playback_buttons()
    assert buttons[1].destroyed and app._playback_buttons[1] is None
    assert buttons[2].destroyed and app._playback_buttons[2] is None
    app._handle_preview_click(1, one_frame_webp)
    assert app._tournament.selected == [one_frame_webp]
    assert opened == []


def test_animated_and_external_click_play_without_selecting():
    animated = ImageEntry(Path("/x/a.gif"))
    external = ImageEntry(Path("/x/b.mp4"))
    previews = [
        MediaPreview((_img(), _img()), (50, 50)),
        MediaPreview(),
    ]
    app, opened, _ = make_match_app([animated, external], previews)
    app._handle_preview_click(0, animated)
    assert app._tournament.selected == []
    assert app._animation_playing[0] is True
    assert app._playback_buttons[0].attrs["text"] == "일시정지"
    app._handle_preview_click(0, animated)
    assert app._playback_buttons[0].attrs["text"] == "재생"
    app._update_playback_buttons()
    assert app._playback_buttons[1].attrs["text"] == "기본 플레이어에서 열기"
    app._handle_preview_click(1, external)
    assert opened == [external.path]
    assert app._tournament.selected == []


def test_champion_static_inert_and_playback_guards_and_duplicate():
    champion_static = ImageEntry(Path("/x/champ.webp"))
    app, opened, _ = make_match_app(
        [champion_static], [MediaPreview((_img(),), (100,))], champion=True
    )
    app._handle_preview_click(0, champion_static)
    assert app._tournament.selected == []
    app._select_winner(champion_static)
    assert app._tournament.selected == []

    animated = ImageEntry(Path("/x/champ.gif"))
    app2, _, _ = make_match_app(
        [animated], [MediaPreview((_img(), _img()), (50, 50))], champion=True
    )
    app2._handle_preview_click(0, animated)
    assert app2._tournament.selected == []
    assert app2._animation_playing[0] is True

    # Before ready and stale entries are inert; duplicate winner blocked.
    entry = ImageEntry(Path("/x/a.png"))
    app3, _, _ = make_match_app([entry], [MediaPreview((_img(),), (100,))])
    app3._preview_ready = False
    app3._handle_preview_click(0, entry)
    assert app3._tournament.selected == []
    app3._preview_ready = True
    app3._handle_preview_click(0, ImageEntry(Path("/x/other.png")))
    assert app3._tournament.selected == []
    app3._handle_preview_click(0, entry)
    app3._handle_preview_click(0, entry)
    assert app3._tournament.selected == [entry]


def test_ui_snapshot_ownership_reuse_folder_change_and_abort(tmp_path, monkeypatch):
    app = make_app()
    folder = tmp_path / "a"
    folder.mkdir()
    other = tmp_path / "b"
    other.mkdir()
    snapshot = {(str(folder.resolve() / "0.png"), ".png"): (1, 2, 3)}
    priors = []

    def fake_scan(folder_arg, extensions, cancel_event=None, prior_validation_snapshot=None):
        priors.append(prior_validation_snapshot)
        return ScanResult(entries(Path(folder_arg), 2), 0, dict(snapshot))

    monkeypatch.setattr(ui, "scan_images", fake_scan)
    app._selected_folder = folder
    app._begin_scan(folder)
    wait_until(lambda: app._scan_result is not None, poll_app=app)
    assert app._last_validation_snapshot == snapshot
    # Snapshot retained while scan_result is cleared for a same-folder rescan.
    app._begin_scan(folder)
    assert app._last_validation_snapshot == snapshot
    wait_until(lambda: app._scan_result is not None, poll_app=app)
    assert priors[-1] == snapshot

    # Folder change invalidates snapshot and round memory.
    app._round_memory_size = 4
    monkeypatch.setattr(ui.filedialog, "askdirectory", lambda title=None: str(other))
    app._choose_folder()
    assert priors[-1] == {}
    wait_until(lambda: app._scan_result is not None, poll_app=app)

    # Preview-read abort forces revalidation for the same folder.
    app._selected_folder = other
    app._snapshot_folder = other.resolve()
    app._last_validation_snapshot = dict(snapshot)
    app._show_start_screen = lambda: None
    monkeypatch.setattr(ui.messagebox, "showerror", lambda *a, **k: None)
    app._abort_for_missing_image(RuntimeError("gone"))
    assert priors[-1] == {}


def test_round_preserved_same_folder_reselect_cleared_new_folder(tmp_path, monkeypatch):
    app = make_app()
    folder = tmp_path / "a"
    folder.mkdir()
    other = tmp_path / "b"
    other.mkdir()

    def fake_scan(folder_arg, extensions, cancel_event=None, prior_validation_snapshot=None):
        return ScanResult(entries(Path(folder_arg), 20), 0, {})

    monkeypatch.setattr(ui, "scan_images", fake_scan)
    app._selected_folder = folder.resolve()
    app._snapshot_folder = folder.resolve()
    app._apply_scan_result(ScanResult(entries(folder, 20), 0, {}))
    app._round_var.set("4강")
    app._on_round_selected()

    monkeypatch.setattr(ui.filedialog, "askdirectory", lambda title=None: str(folder))
    app._choose_folder()
    wait_until(lambda: app._scan_result is not None, poll_app=app)
    assert app._round_var.get() == "4강"

    monkeypatch.setattr(ui.filedialog, "askdirectory", lambda title=None: str(other))
    app._choose_folder()
    wait_until(lambda: app._scan_result is not None, poll_app=app)
    assert app._round_var.get() == "16강"


def test_stale_result_snapshot_never_published(tmp_path, monkeypatch):
    app = make_app()
    app._selected_folder = tmp_path
    initial = {(str(tmp_path / "0.png"), ".png"): (1, 2, 3)}
    stale = {(str(tmp_path / "9.png"), ".png"): (9, 9, 9)}
    app._last_validation_snapshot = dict(initial)
    app._snapshot_folder = tmp_path.resolve()

    def fake_scan(folder_arg, extensions, cancel_event=None, prior_validation_snapshot=None):
        deadline = time.monotonic() + 5
        while not cancel_event.is_set() and time.monotonic() < deadline:
            time.sleep(0.005)
        return ScanResult(entries(tmp_path, 1), 0, dict(stale))

    monkeypatch.setattr(ui, "scan_images", fake_scan)
    app._begin_scan(tmp_path)
    wait_until(lambda: app._active_scan_request is not None)
    for var in app._extension_vars.values():
        var.set(False)
    app._extensions_changed()
    wait_until(lambda: app._active_scan_request is None, poll_app=app)
    assert app._last_validation_snapshot == initial
    assert app._scan_result is None


def test_pending_b_cleared_when_c_debounces_before_a_completes(tmp_path, monkeypatch):
    app = make_app()
    app._selected_folder = tmp_path
    result = ScanResult(entries(tmp_path, 2), 0, {})
    scanner = BlockingScanner(result)
    monkeypatch.setattr(ui, "scan_images", scanner)
    app._begin_scan(tmp_path)  # A active (blocking)
    wait_until(lambda: len(scanner.calls) == 1)

    app._extensions_changed()  # B debounce
    app.root.fire(app._debounce_job)  # B becomes pending behind A
    assert app._pending_scan_request is not None

    app._extension_vars["jpg"].set(True)
    app._extensions_changed()  # C starts debouncing
    assert app._pending_scan_request is None  # B cleared immediately
    debounce_c = app._debounce_job

    # A now completes (cancelled); poll must not launch stale B.
    wait_until(lambda: app._active_scan_request is None, poll_app=app)
    time.sleep(0.05)
    assert len(scanner.calls) == 1

    app.root.fire(debounce_c)  # C timer expires -> launches
    wait_until(lambda: app._scan_result is not None, poll_app=app)
    assert len(scanner.calls) == 2
    assert ".jpg" in scanner.calls[1][1]
    assert scanner.max_concurrent == 1


def test_finish_draws_before_enabling_and_champion_static_cursor():
    webp = ImageEntry(Path("/x/a.webp"))
    app, _, _ = make_match_app([webp], [MediaPreview((_img(),), (100,))])
    app._canvases = [FakeWidget()]
    app._choice_buttons = [FakeWidget()]
    capture = list(app._playback_buttons)
    ready_at_render = []
    app._render_images = lambda: ready_at_render.append(app._preview_ready)
    app._preview_ready = False
    app._selection_locked = True
    app._finish_image_load((MediaPreview((_img(),), (100,)),))
    assert ready_at_render == [False]  # initial draw ran before enabling
    assert app._preview_ready is True
    assert app._choice_buttons[0].state == "normal"
    assert app._selection_locked is False
    assert capture[0].destroyed

    champ = ImageEntry(Path("/x/champ.gif"))
    app2, _, _ = make_match_app(
        [champ], [MediaPreview((_img(),), (100,))], champion=True
    )
    canvas = FakeWidget()
    app2._canvases = [canvas]
    buttons2 = list(app2._playback_buttons)
    app2._render_images = lambda: None
    app2._finish_image_load((MediaPreview((_img(),), (100,)),))
    assert buttons2[0].destroyed
    assert canvas.attrs.get("cursor") == ""
