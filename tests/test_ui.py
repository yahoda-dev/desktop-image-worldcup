"""Smoke-test the desktop flow when a graphical display is available."""
from __future__ import annotations

import os
import sys
import time
import tkinter as tk
from tkinter import ttk

import pytest
from PIL import Image

from image_worldcup.theme import COLORS
from image_worldcup.ui import WorldCupApp


def _wait_for(root: tk.Tk, condition, timeout: float = 10) -> None:
    deadline = time.monotonic() + timeout
    while not condition() and time.monotonic() < deadline:
        root.update()
        time.sleep(0.01)
    assert condition(), "GUI operation did not finish in time"
    root.update()


def test_setup_match_and_champion_at_minimum_window_size(tmp_path):
    try:
        root = tk.Tk()
    except tk.TclError as error:
        if sys.platform == "win32" and os.environ.get("CI"):
            pytest.fail(f"Windows CI could not start the GUI: {error}")
        pytest.skip(f"GUI display is unavailable: {error}")

    try:
        for name, color in (("short.png", "red"), ("long-" + "a" * 120 + ".png", "blue")):
            Image.new("RGB", (32, 24), color).save(tmp_path / name)

        app = WorldCupApp(root)
        root.geometry("1050x650")
        root.update()
        style = ttk.Style(root)
        assert style.lookup("Primary.TButton", "background") == COLORS.primary
        assert style.lookup("Primary.TButton", "bordercolor", ("disabled",)) == COLORS.border
        assert style.lookup("TCombobox", "bordercolor", ("focus",)) == COLORS.primary
        assert str(app._start_button["state"]) == "disabled"

        app._selected_folder = tmp_path
        app._folder_var.set(str(tmp_path))
        app._begin_scan(tmp_path)
        _wait_for(root, lambda: app._scan_result is not None)
        assert str(app._start_button["state"]) == "normal"
        app._start_button.invoke()
        _wait_for(root, lambda: not app._selection_locked)
        assert len(app._canvases) == len(app._choice_buttons) == 2
        assert len(app._filename_labels) == 2
        labels = [label.cget("text") for label in app._filename_labels]
        assert "short.png" in labels
        assert any(label.startswith("long-") and "…" in label and label.endswith(".png") for label in labels)
        assert [button.cget("text") for button in app._choice_buttons] == ["선택", "선택"]
        app._choice_buttons[labels.index("short.png")].invoke()
        _wait_for(root, lambda: bool(app._current_media))
        assert app._tournament is not None and app._tournament.is_finished
        assert len(app._canvases) == 1

        app._restart_same_folder()
        _wait_for(root, lambda: app._scan_result is not None)
        assert str(app._start_button["state"]) == "normal"
    finally:
        root.destroy()
