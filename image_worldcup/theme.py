"""Shared visual tokens and ttk styles for the desktop interface."""
from dataclasses import dataclass
import tkinter as tk
from tkinter import font as tkfont, ttk
from typing import Callable


@dataclass(frozen=True)
class Palette:
    primary: str = "#2563EB"
    primary_hover: str = "#1D4ED8"
    secondary: str = "#0F766E"
    secondary_soft: str = "#E2F3F0"
    background: str = "#F3F3F3"
    surface: str = "#FFFFFF"
    border: str = "#E5E7EB"
    text: str = "#111827"
    muted: str = "#4B5563"
    disabled: str = "#E5E7EB"
    preview: str = "#202124"


COLORS = Palette()


def configure_theme(root: tk.Tk, family: str) -> None:
    """Install consistent control styles, including active and disabled states."""
    c = COLORS
    style = ttk.Style(root)
    # clam supports predictable colors on Windows and macOS, unlike native themes.
    if "clam" in style.theme_names():
        style.theme_use("clam")
    root.configure(background=c.background)
    style.configure(".", font=(family, 10), foreground=c.text, background=c.background)
    style.configure("TFrame", background=c.background)
    style.configure("TLabel", background=c.background, foreground=c.text)
    style.configure("Muted.TLabel", foreground=c.muted)
    style.configure("Heading.TLabel", font=(family, 20, "bold"))
    style.configure("Section.TLabel", font=(family, 12, "bold"))
    style.configure("Status.TLabel", foreground=c.secondary)
    style.configure("Card.TFrame", background=c.surface, relief="solid", borderwidth=1, bordercolor=c.border)
    style.configure("Card.TLabel", background=c.surface, foreground=c.text)
    style.configure("CardSection.TLabel", background=c.surface, foreground=c.text, font=(family, 12, "bold"))
    style.configure("CardMuted.TLabel", background=c.surface, foreground=c.muted)
    style.configure("Card.TCheckbutton", background=c.surface, foreground=c.text, padding=4)
    style.map("Card.TCheckbutton", background=[("active", c.surface)])
    style.configure("TLabelframe", background=c.background, bordercolor=c.border, padding=12)
    style.configure("TLabelframe.Label", background=c.background, foreground=c.text, font=(family, 11, "bold"))
    style.configure("TButton", padding=(14, 8), background=c.surface, foreground=c.text, bordercolor=c.border)
    style.map("TButton", background=[("disabled", c.disabled), ("pressed", c.border), ("active", c.background)], foreground=[("disabled", c.muted)], bordercolor=[("focus", c.primary)])
    style.configure("Primary.TButton", padding=(18, 10), background=c.primary, foreground=c.surface, bordercolor=c.primary)
    style.map("Primary.TButton", background=[("disabled", c.disabled), ("pressed", c.primary_hover), ("active", c.primary_hover)], foreground=[("disabled", c.muted), ("!disabled", c.surface)], bordercolor=[("disabled", c.border), ("focus", c.primary_hover)])
    style.configure("TEntry", fieldbackground=c.surface, bordercolor=c.border, padding=6)
    style.map("TEntry", fieldbackground=[("readonly", c.surface)], bordercolor=[("focus", c.primary)])
    style.configure("TCombobox", fieldbackground=c.surface, bordercolor=c.border, padding=5)
    style.map("TCombobox", fieldbackground=[("readonly", c.surface), ("disabled", c.background)], bordercolor=[("focus", c.primary)])
    style.configure("Horizontal.TProgressbar", background=c.secondary, troughcolor=c.border, borderwidth=0)
    style.configure("Treeview", background=c.surface, fieldbackground=c.surface, foreground=c.text, rowheight=30, bordercolor=c.border)
    style.configure("Treeview.Heading", background=c.background, foreground=c.muted, padding=6, font=(family, 9, "bold"))


def section(parent: tk.Misc, title: str, description: str = "") -> ttk.Frame:
    """A reusable titled content section with a consistent surface and spacing."""
    frame = ttk.Frame(parent, style="Card.TFrame", padding=18)
    ttk.Label(frame, text=title, style="CardSection.TLabel").pack(anchor="w")
    if description:
        ttk.Label(frame, text=description, style="CardMuted.TLabel").pack(anchor="w", pady=(4, 12))
    return frame


def loading_row(parent: tk.Misc, message: str) -> ttk.Progressbar:
    """Create the shared loading indicator used by media previews."""
    row = ttk.Frame(parent)
    row.pack(fill="x", pady=(0, 10))
    ttk.Label(row, text=message, style="Muted.TLabel").pack(side="left")
    progress = ttk.Progressbar(row, mode="indeterminate")
    progress.pack(side="left", fill="x", expand=True, padx=(12, 0))
    progress.start(10)
    return progress


def ellipsize_filename(filename: str, available: int, measure: Callable[[str], int]) -> str:
    """Fit a filename into a width while keeping its beginning and end."""
    if measure(filename) <= available:
        return filename
    if measure("…") > available:
        return ""
    left, right = 0, len(filename)
    while left < right:
        count = (left + right + 1) // 2
        prefix = (count + 1) // 2
        suffix = count // 2
        candidate = filename[:prefix] + "…" + (filename[-suffix:] if suffix else "")
        if measure(candidate) <= available:
            left = count
        else:
            right = count - 1
    prefix = (left + 1) // 2
    suffix = left // 2
    return filename[:prefix] + "…" + (filename[-suffix:] if suffix else "")


def fit_filename(widget: ttk.Widget, filename: str, font: tuple, padding: int = 40) -> None:
    """Keep both ends of long filenames visible when a control is resized."""
    measure = tkfont.Font(root=widget, font=font).measure

    def resize(event: tk.Event) -> None:
        available = max(0, event.width - padding)
        text = ellipsize_filename(filename, available, measure)
        if widget.cget("text") != text:
            widget.configure(text=text)

    widget.bind("<Configure>", resize, add="+")
