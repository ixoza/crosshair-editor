from __future__ import annotations

import copy
import json
import math
import queue
import os
import ctypes
from ctypes import wintypes
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from pathlib import Path

from crosshair_format import (
    CrosshairDocument, PALETTE, WIDTH, HEIGHT,
    empty_document, load_file, save_file, encode_file,
)
from gigabyte_upload_protocol import (
    upload_document, build_upload_packets, derive_buffer_color_indexes
)
from windows_hid import enumerate_gigabyte_devices, GigabyteHIDDevice, VID, PID


APP_VERSION = "0.3.2"
CELL = 8

LIGHT_THEME = {
    "bg": "#F3F6FA",
    "bg_secondary": "#EEF2F7",
    "bg_card": "#FFFFFF",
    "fg": "#172033",
    "fg_secondary": "#64748B",
    "fg_muted": "#94A3B8",
    "accent": "#2563EB",
    "accent_hover": "#1D4ED8",
    "accent_light": "#DBEAFE",
    "success": "#059669",
    "warning": "#D97706",
    "danger": "#DC2626",
    "border": "#E2E8F0",
    "border_strong": "#CBD5E1",
    "canvas_bg": "#E9EEF5",
    "off_color": "#FFFFFF",
    "grid_color": "#E5EAF0",
    "square_guide_color": "#9AA8BA",
    "center_guide_color": "#F59E0B",
}

DARK_THEME = {
    **LIGHT_THEME,
    "bg": "#0B1120",
    "bg_secondary": "#182235",
    "bg_card": "#111A2C",
    "fg": "#E6EDF7",
    "fg_secondary": "#A7B4C8",
    "fg_muted": "#718198",
    "accent": "#3B82F6",
    "accent_hover": "#2563EB",
    "accent_light": "#172F52",
    "success": "#34D399",
    "warning": "#FBBF24",
    "danger": "#F87171",
    "border": "#26344A",
    "border_strong": "#3B4B64",
    "canvas_bg": "#0D1626",
    "off_color": "#151F31",
    "grid_color": "#2A3850",
    "square_guide_color": "#62728A",
    "center_guide_color": "#FBBF24",
}

# The active palette is mutated in place so existing helpers retain one reference.
THEME = dict(DARK_THEME)
ZOOM_LEVELS = (25, 50, 75, 100, 125, 150, 200, 300, 400)
PRESET_NAMES = ("Classic cross", "Cross + dot", "Center dot", "Circle", "Circle + dot")


def build_preset(name: str) -> list[list[bool]]:
    """Build a centered, symmetrical 72 × 72 preset bitmap."""
    if name not in PRESET_NAMES:
        raise ValueError(f"Unknown crosshair preset: {name}")
    pixels = [[False for _ in range(WIDTH)] for _ in range(HEIGHT)]
    center = WIDTH // 2

    def add_center_dot():
        pixels[center - 1][center - 1] = True
        pixels[center - 1][center] = True
        pixels[center][center - 1] = True
        pixels[center][center] = True

    if name in ("Classic cross", "Cross + dot"):
        # Two-pixel arms with a two-pixel gap around the exact centre.
        for distance in range(3, 12):
            for offset in (center - 1, center):
                pixels[offset][center + distance] = True
                pixels[offset][center - 1 - distance] = True
                pixels[center + distance][offset] = True
                pixels[center - 1 - distance][offset] = True

    if name in ("Circle", "Circle + dot"):
        center_coordinate = (WIDTH - 1) / 2
        for y in range(HEIGHT):
            for x in range(WIDTH):
                distance = math.hypot(x - center_coordinate, y - center_coordinate)
                if 8.5 <= distance <= 10.5:
                    pixels[y][x] = True

    if name in ("Cross + dot", "Center dot", "Circle + dot"):
        add_center_dot()
    return pixels


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


class _MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", _RECT),
        ("rcWork", _RECT),
        ("dwFlags", wintypes.DWORD),
        ("szDevice", wintypes.WCHAR * 32),
    ]


def enumerate_windows_monitors():
    """Return monitor bounds, resolution and primary flag from Windows."""
    if os.name != "nt":
        return []
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    callback_type = ctypes.WINFUNCTYPE(
        wintypes.BOOL, wintypes.HANDLE, wintypes.HANDLE,
        ctypes.POINTER(_RECT), wintypes.LPARAM
    )
    user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_MONITORINFOEXW)]
    user32.GetMonitorInfoW.restype = wintypes.BOOL
    user32.EnumDisplayMonitors.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(_RECT), callback_type, wintypes.LPARAM
    ]
    user32.EnumDisplayMonitors.restype = wintypes.BOOL

    monitors = []

    @callback_type
    def collect(handle, _hdc, _rect, _data):
        info = _MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(_MONITORINFOEXW)
        if user32.GetMonitorInfoW(handle, ctypes.byref(info)):
            left = int(info.rcMonitor.left)
            top = int(info.rcMonitor.top)
            width = int(info.rcMonitor.right - info.rcMonitor.left)
            height = int(info.rcMonitor.bottom - info.rcMonitor.top)
            monitors.append({
                "device": str(info.szDevice),
                "left": left,
                "top": top,
                "width": width,
                "height": height,
                "center_x": left + width // 2,
                "center_y": top + height // 2,
                "primary": bool(info.dwFlags & 1),
            })
        return True

    if not user32.EnumDisplayMonitors(None, None, collect, 0):
        raise ctypes.WinError(ctypes.get_last_error())
    return monitors


class CrosshairStudio:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.title(f"GIGABYTE Crosshair Studio {APP_VERSION}")
        root.geometry("1180x840")
        root.minsize(1040, 800)

        self.doc = empty_document(style=1, color_index=12)
        self.file_path: Path | None = None
        self.undo_stack: list[tuple[list[list[bool]], list[list[int | None]]]] = []
        self.redo_stack: list[tuple[list[list[bool]], list[list[int | None]]]] = []
        self.stroke_before = None
        self.stroke_changed = False
        # Per-pixel palette indices for the editor. None means transparent/off.
        self.pixel_colors: list[list[int | None]] = [
            [None for _ in range(WIDTH)] for _ in range(HEIGHT)
        ]
        self.paint_mode = tk.StringVar(value="paint")
        self.slot_var = tk.StringVar(value="Custom 2")
        self.color_var = tk.StringVar(value=PALETTE[12][0])
        self.status_var = tk.StringVar(value="Ready")
        self.device_var = tk.StringVar(value="Monitor not checked")
        self.display_var = tk.StringVar()
        self.display_records = {}
        self.progress_var = tk.IntVar(value=0)
        self.ui_queue: queue.Queue = queue.Queue()
        self.busy = False
        self.cell_items: dict[tuple[int, int], int] = {}
        self.cell_size = CELL
        self._canvas_resize_job: str | None = None
        # The 72x72 canvas has an even number of cells, so its geometric
        # centre is the intersection between columns 35/36 and rows 35/36.
        self.show_center_guide = tk.BooleanVar(value=True)
        self.show_square_guides = tk.BooleanVar(value=True)
        self.dark_mode = tk.BooleanVar(value=True)
        self.fit_to_window = True
        self.zoom_var = tk.StringVar(value="100%")

        # Helper methods for modern UI
        def _card_frame(parent, title):
            return ttk.LabelFrame(
                parent, text=f" {title} ", padding=14,
                style="Card.TLabelframe",
            )

        def _card_button(parent, text, command):
            btn = ttk.Button(parent, text=text, command=command)
            return btn

        def _make_tool_button(parent, text, var, value):
            return ttk.Radiobutton(
                parent, text=text, variable=var, value=value,
                style="Toolbutton", width=9,
            )

        def _make_toolbar_button(parent, text, command):
            return ttk.Button(
                parent, text=text, command=command,
                style="Toolbar.TButton", width=8,
            )

        self._card_frame = _card_frame
        self._card_button = _card_button
        self._make_tool_button = _make_tool_button
        self._make_toolbar_button = _make_toolbar_button

        self._build_ui()
        self._apply_theme()
        self._load_initial_document()
        self._update_display_center()
        self.root.after(60, self._drain_queue)

    def _apply_theme(self):
        """Apply modern theme styling to ttk widgets."""
        style = ttk.Style(self.root)
        if "clam" in style.theme_names():
            style.theme_use("clam")

        base_font = ("Segoe UI", 9)
        style.configure("TFrame", background=THEME["bg"])
        style.configure("Card.TFrame", background=THEME["bg_card"])
        style.configure(
            "Panel.TFrame", background=THEME["bg_card"],
            bordercolor=THEME["border"], relief="solid", borderwidth=1,
        )
        style.configure("TLabel", background=THEME["bg"], foreground=THEME["fg"], font=base_font)
        style.configure("Title.TLabel", background=THEME["bg"], foreground=THEME["fg"], font=("Segoe UI", 19, "bold"))
        style.configure("Subtitle.TLabel", background=THEME["bg"], foreground=THEME["fg_secondary"], font=base_font)
        style.configure("Muted.TLabel", background=THEME["bg"], foreground=THEME["fg_muted"], font=("Segoe UI", 8))
        style.configure("Card.TLabel", background=THEME["bg_card"], foreground=THEME["fg"], font=base_font)
        style.configure("CardTitle.TLabel", background=THEME["bg_card"], foreground=THEME["fg"], font=("Segoe UI", 10, "bold"))
        style.configure("CardMuted.TLabel", background=THEME["bg_card"], foreground=THEME["fg_secondary"], font=("Segoe UI", 8))
        style.configure("CardHint.TLabel", background=THEME["bg_card"], foreground=THEME["fg_muted"], font=("Segoe UI", 8))
        style.configure(
            "Card.TLabelframe", background=THEME["bg_card"],
            bordercolor=THEME["border"], relief="solid", borderwidth=1,
        )
        style.configure(
            "Card.TLabelframe.Label", background=THEME["bg_card"],
            foreground=THEME["fg"], font=("Segoe UI", 10, "bold"),
        )

        style.configure(
            "TButton", font=base_font, padding=(11, 7),
            background=THEME["bg_card"], foreground=THEME["fg"],
            bordercolor=THEME["border_strong"], focuscolor=THEME["accent"],
        )
        style.map(
            "TButton",
            background=[("pressed", THEME["accent_light"]), ("active", THEME["bg_secondary"])],
            foreground=[("pressed", THEME["accent"]), ("active", THEME["accent"])],
            bordercolor=[("active", THEME["accent"])],
        )
        style.configure("Toolbar.TButton", padding=(9, 6), font=base_font)
        style.configure("Toolbar.TMenubutton", padding=(9, 6), font=base_font)
        style.configure(
            "Toolbutton", font=base_font, padding=(10, 6), width=9,
            background=THEME["bg_card"], foreground=THEME["fg_secondary"],
            bordercolor=THEME["border"],
        )
        style.map(
            "Toolbutton",
            background=[
                ("selected", THEME["accent_light"]),
                ("active", THEME["bg_secondary"]),
            ],
            foreground=[("selected", THEME["accent"]), ("active", THEME["accent"])],
            bordercolor=[("selected", THEME["accent"])],
        )
        style.configure(
            "Accent.TButton", font=("Segoe UI", 9, "bold"), padding=(14, 10),
            background=THEME["accent"], foreground="#FFFFFF",
            bordercolor=THEME["accent"], focuscolor=THEME["accent_hover"],
        )
        style.map(
            "Accent.TButton",
            background=[
                ("disabled", THEME["border"]),
                ("pressed", THEME["accent_hover"]),
                ("active", THEME["accent_hover"]),
            ],
            foreground=[("disabled", THEME["fg_muted"]), ("active", "#FFFFFF")],
            bordercolor=[("active", THEME["accent_hover"])],
        )
        style.configure(
            "TMenubutton", font=base_font, padding=(11, 7),
            background=THEME["bg_card"], foreground=THEME["fg"],
            bordercolor=THEME["border_strong"],
        )
        style.map(
            "TMenubutton",
            background=[("active", THEME["bg_secondary"])],
            foreground=[("active", THEME["accent"])],
        )
        style.configure(
            "Card.TCheckbutton", background=THEME["bg_card"],
            foreground=THEME["fg_secondary"], font=base_font,
        )
        style.map(
            "Card.TCheckbutton",
            background=[("active", THEME["bg_card"])],
            foreground=[("active", THEME["accent"])],
        )
        style.configure(
            "Header.TCheckbutton", background=THEME["bg"],
            foreground=THEME["fg_secondary"], font=base_font,
        )
        style.map(
            "Header.TCheckbutton",
            background=[("active", THEME["bg"])],
            foreground=[("active", THEME["accent"])],
        )
        style.configure(
            "TCombobox", font=base_font, padding=6,
            fieldbackground=THEME["bg_card"], background=THEME["bg_card"],
            foreground=THEME["fg"], bordercolor=THEME["border_strong"],
            arrowcolor=THEME["fg_secondary"], selectbackground=THEME["accent_light"],
            selectforeground=THEME["fg"],
        )
        style.map(
            "TCombobox",
            fieldbackground=[("readonly", THEME["bg_card"])],
            foreground=[("readonly", THEME["fg"])],
            bordercolor=[("focus", THEME["accent"]), ("active", THEME["accent"])],
            arrowcolor=[("active", THEME["accent"])],
        )
        style.configure("TSeparator", background=THEME["border"])
        style.configure(
            "TProgressbar", background=THEME["accent"],
            troughcolor=THEME["bg_secondary"], bordercolor=THEME["bg_secondary"],
            lightcolor=THEME["accent"], darkcolor=THEME["accent"],
            borderwidth=0, thickness=6,
        )

        style.configure(
            "TScrollbar", background=THEME["bg_secondary"],
            troughcolor=THEME["canvas_bg"], arrowcolor=THEME["fg_secondary"],
            bordercolor=THEME["canvas_bg"],
        )
        style.map(
            "TScrollbar",
            background=[("active", THEME["border_strong"]), ("pressed", THEME["accent"])],
            arrowcolor=[("active", THEME["fg"])],
        )

        # Combobox popups are regular Tk listboxes, so they need their own palette.
        self.root.option_add("*TCombobox*Listbox.background", THEME["bg_card"])
        self.root.option_add("*TCombobox*Listbox.foreground", THEME["fg"])
        self.root.option_add("*TCombobox*Listbox.selectBackground", THEME["accent"])
        self.root.option_add("*TCombobox*Listbox.selectForeground", "#FFFFFF")
        self.root.configure(bg=THEME["bg"])
        self.brand_badge.configure(background=THEME["accent"])
        self.canvas_wrap.configure(
            background=THEME["canvas_bg"],
            highlightbackground=THEME["border"], highlightcolor=THEME["border"],
        )
        self.canvas.configure(background=THEME["canvas_bg"])
        self.color_swatch.configure(
            highlightbackground=THEME["border_strong"],
            highlightcolor=THEME["border_strong"],
        )
        self.log.configure(
            bg=THEME["bg_secondary"], fg=THEME["fg"],
            insertbackground=THEME["fg"], selectbackground=THEME["accent"],
            selectforeground="#FFFFFF",
        )
        for menu in (self.project_menu, self.preset_menu):
            menu.configure(
                background=THEME["bg_card"], foreground=THEME["fg"],
                activebackground=THEME["accent"], activeforeground="#FFFFFF",
                selectcolor=THEME["fg"],
            )
        self._refresh_palette_buttons()

    def _toggle_theme(self):
        THEME.clear()
        THEME.update(DARK_THEME if self.dark_mode.get() else LIGHT_THEME)
        self._apply_theme()
        self._draw_grid()
        self.status_var.set("Dark mode enabled" if self.dark_mode.get() else "Light mode enabled")

    def _load_initial_document(self):
        reference_file = Path(__file__).resolve().parent / "samples" / "Custom2.bin"
        if reference_file.exists():
            try:
                self.doc = load_file(reference_file)
                self.file_label.configure(text="Reference loaded: Custom2.bin")
            except Exception:
                self.doc = empty_document(style=1, color_index=12)
        self.pixel_colors = [
            [self.doc.color_index if self.doc.pixels[y][x] else None for x in range(WIDTH)]
            for y in range(HEIGHT)
        ]
        self._sync_settings_from_document()
        self.color_swatch.configure(background=PALETTE[self._color_index()][1])
        self._draw_grid()

    def _build_ui(self):
        self.root.configure(bg=THEME["bg"])
        outer = ttk.Frame(self.root, padding=(20, 16, 20, 12))
        outer.pack(fill="both", expand=True)

        header = ttk.Frame(outer)
        header.pack(fill="x", pady=(0, 16))

        brand = ttk.Frame(header)
        brand.pack(side="left")
        self.brand_badge = tk.Label(
            brand, text="+", width=2, height=1,
            background=THEME["accent"], foreground="#FFFFFF",
            font=("Segoe UI", 17, "bold"), relief="flat",
        )
        self.brand_badge.pack(side="left", padx=(0, 11))
        brand_text = ttk.Frame(brand)
        brand_text.pack(side="left")
        ttk.Label(brand_text, text="Crosshair Studio", style="Title.TLabel").pack(anchor="w")
        ttk.Label(
            brand_text, text="GIGABYTE  ·  Sidekick-compatible editor",
            style="Subtitle.TLabel",
        ).pack(anchor="w")

        actions = ttk.Frame(header)
        actions.pack(side="right", pady=4)
        self._card_button(actions, "Open .bin", self.open_file).pack(side="left")
        self._card_button(actions, "Save .bin", self.save_file).pack(side="left", padx=(6, 0))
        project_actions = ttk.Menubutton(actions, text="Project  ▾")
        self.project_menu = tk.Menu(project_actions, tearoff=False, font=("Segoe UI", 9))
        self.project_menu.add_command(label="Open project (.json)", command=self.open_project)
        self.project_menu.add_command(label="Save project (.json)", command=self.save_project)
        project_actions.configure(menu=self.project_menu)
        project_actions.pack(side="left", padx=(6, 0))
        ttk.Checkbutton(
            actions, text="Dark mode", variable=self.dark_mode,
            command=self._toggle_theme, style="Header.TCheckbutton",
        ).pack(side="left", padx=(12, 0))

        body = ttk.Frame(outer)
        body.pack(fill="both", expand=True)

        side = ttk.Frame(body, width=340)
        side.pack(side="right", fill="y")
        side.pack_propagate(False)

        editor = ttk.Frame(body, style="Panel.TFrame", padding=16)
        editor.pack(side="left", fill="both", expand=True, padx=(0, 14))

        editor_header = ttk.Frame(editor, style="Card.TFrame")
        editor_header.pack(fill="x", pady=(0, 12))
        ttk.Label(editor_header, text="Crosshair artwork", style="CardTitle.TLabel").pack(side="left")
        ttk.Label(
            editor_header, text="72 × 72 px", style="CardMuted.TLabel",
        ).pack(side="left", padx=(10, 0), pady=(2, 0))
        self.file_label = ttk.Label(
            editor_header, text="New crosshair", style="CardMuted.TLabel",
        )
        self.file_label.pack(side="right", pady=(2, 0))

        toolbar = ttk.Frame(editor, style="Card.TFrame")
        toolbar.pack(fill="x", pady=(0, 12))
        self._make_tool_button(toolbar, "Paint", self.paint_mode, "paint").pack(side="left")
        self._make_tool_button(toolbar, "Erase", self.paint_mode, "erase").pack(side="left", padx=(5, 10))
        ttk.Separator(toolbar, orient="vertical").pack(side="left", fill="y", padx=(0, 10), pady=3)
        self._make_toolbar_button(toolbar, "↶ Undo", self.undo).pack(side="left")
        self._make_toolbar_button(toolbar, "↷ Redo", self.redo).pack(side="left", padx=4)
        self._make_toolbar_button(toolbar, "Clear", self.clear).pack(side="left", padx=4)
        preset_actions = ttk.Menubutton(
            toolbar, text="Presets  ▾", style="Toolbar.TMenubutton",
        )
        self.preset_menu = tk.Menu(preset_actions, tearoff=False, font=("Segoe UI", 9))
        for name in PRESET_NAMES:
            self.preset_menu.add_command(
                label=name, command=lambda preset=name: self.apply_preset(preset),
            )
        preset_actions.configure(menu=self.preset_menu)
        preset_actions.pack(side="left", padx=(8, 0))

        view_bar = ttk.Frame(editor, style="Card.TFrame")
        view_bar.pack(fill="x", pady=(0, 10))
        ttk.Checkbutton(
            view_bar, text="Center guide", variable=self.show_center_guide,
            command=self._draw_center_guide, style="Card.TCheckbutton",
        ).pack(side="left")
        ttk.Checkbutton(
            view_bar, text="Square guides (12 × 12)", variable=self.show_square_guides,
            command=self._draw_square_guides, style="Card.TCheckbutton",
        ).pack(side="left", padx=(10, 0))

        zoom_controls = ttk.Frame(view_bar, style="Card.TFrame")
        zoom_controls.pack(side="right")
        ttk.Button(
            zoom_controls, text="Fit", command=self.fit_zoom,
            style="Toolbar.TButton", width=5,
        ).pack(side="left", padx=(0, 4))
        ttk.Button(
            zoom_controls, text="−", command=self.zoom_out,
            style="Toolbar.TButton", width=3,
        ).pack(side="left")
        ttk.Label(
            zoom_controls, textvariable=self.zoom_var, width=6,
            anchor="center", style="Card.TLabel",
        ).pack(side="left", padx=3)
        ttk.Button(
            zoom_controls, text="+", command=self.zoom_in,
            style="Toolbar.TButton", width=3,
        ).pack(side="left")

        self.canvas_wrap = tk.Frame(
            editor, background=THEME["canvas_bg"],
            highlightbackground=THEME["border"], highlightthickness=1,
            borderwidth=0,
        )
        self.canvas_wrap.pack(fill="both", expand=True)
        self.canvas_wrap.rowconfigure(0, weight=1)
        self.canvas_wrap.columnconfigure(0, weight=1)
        self.canvas = tk.Canvas(
            self.canvas_wrap,
            width=WIDTH * CELL,
            height=HEIGHT * CELL,
            background=THEME["canvas_bg"],
            highlightthickness=0,
            scrollregion=(0, 0, WIDTH * CELL, HEIGHT * CELL),
            borderwidth=0,
            cursor="crosshair",
        )
        self.canvas.grid(row=0, column=0, sticky="nsew", padx=1, pady=1)
        self.canvas_vscroll = ttk.Scrollbar(
            self.canvas_wrap, orient="vertical", command=self.canvas.yview,
        )
        self.canvas_hscroll = ttk.Scrollbar(
            self.canvas_wrap, orient="horizontal", command=self.canvas.xview,
        )
        self.canvas.configure(
            xscrollcommand=self.canvas_hscroll.set,
            yscrollcommand=self.canvas_vscroll.set,
        )
        self.canvas.bind("<Button-1>", self._stroke_start)
        self.canvas.bind("<B1-Motion>", self._stroke_motion)
        self.canvas.bind("<ButtonRelease-1>", self._stroke_end)
        self.canvas.bind("<Button-3>", self._erase_click)
        self.canvas.bind("<B3-Motion>", self._erase_motion)
        self.canvas.bind("<ButtonRelease-3>", self._stroke_end)
        self.canvas.bind("<Configure>", self._canvas_resized)
        self.canvas.bind("<Control-MouseWheel>", self._mouse_zoom)
        self.canvas.bind("<MouseWheel>", self._scroll_canvas)
        self.canvas.bind("<Shift-MouseWheel>", self._scroll_canvas_horizontal)
        self.root.bind("<Control-equal>", self.zoom_in)
        self.root.bind("<Control-plus>", self.zoom_in)
        self.root.bind("<Control-minus>", self.zoom_out)
        self.root.bind("<Control-0>", self.reset_zoom)

        canvas_hint = ttk.Frame(editor, style="Card.TFrame")
        canvas_hint.pack(fill="x", pady=(10, 0))
        ttk.Label(
            canvas_hint, text="Center: X=36, Y=36", style="CardMuted.TLabel",
        ).pack(side="left")
        ttk.Label(
            canvas_hint, text="Ctrl + mouse wheel: zoom",
            style="CardHint.TLabel",
        ).pack(side="right")
        ttk.Label(
            editor,
            text=(
                "Left click paints; right click erases. Square guides show a visual "
                "6 × 6 grid (12 × 12 px each)."
            ),
            style="CardHint.TLabel", wraplength=680, justify="left",
        ).pack(anchor="w", pady=(5, 0))

        settings = self._card_frame(side, "Crosshair settings")
        settings.pack(fill="x", pady=(0, 12))
        settings.columnconfigure(0, weight=1)
        settings.columnconfigure(1, weight=1)

        ttk.Label(settings, text="Hardware slot", style="Card.TLabel").grid(
            row=0, column=0, sticky="w", pady=(0, 5),
        )
        ttk.Label(settings, text="Brush colour", style="Card.TLabel").grid(
            row=0, column=1, columnspan=2, sticky="w", padx=(6, 0), pady=(0, 5),
        )
        self.slot_combo = ttk.Combobox(
            settings, textvariable=self.slot_var, width=10,
            values=("Custom 1", "Custom 2", "Custom 3"), state="readonly",
        )
        self.slot_combo.grid(row=1, column=0, sticky="ew", padx=(0, 6))
        self.slot_combo.bind("<<ComboboxSelected>>", self._slot_changed)

        self.color_combo = ttk.Combobox(
            settings, textvariable=self.color_var, width=8,
            values=tuple(name for name, _ in PALETTE), state="readonly",
        )
        self.color_combo.grid(row=1, column=1, sticky="ew", padx=(0, 5))
        self.color_combo.bind("<<ComboboxSelected>>", self._color_changed)
        self.color_swatch = tk.Label(
            settings, text="", width=3, height=1,
            background=PALETTE[12][1], relief="flat", borderwidth=0,
            highlightbackground=THEME["border_strong"], highlightthickness=1,
        )
        self.color_swatch.grid(row=1, column=2, sticky="nsew")

        ttk.Label(settings, text="Palette", style="Card.TLabel").grid(
            row=2, column=0, columnspan=3, sticky="w", pady=(12, 3),
        )
        palette_grid = ttk.Frame(settings, style="Card.TFrame")
        palette_grid.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(0, 8))
        self.palette_buttons = []
        for palette_index, (palette_name, palette_hex) in enumerate(PALETTE):
            button = tk.Button(
                palette_grid, text="", background=palette_hex,
                activebackground=palette_hex, width=3, height=1,
                relief="flat", borderwidth=0, cursor="hand2", takefocus=False,
                command=lambda name=palette_name: self._choose_brush_colour(name),
            )
            button.grid(
                row=palette_index // 8, column=palette_index % 8,
                padx=2, pady=2, sticky="nsew",
            )
            self.palette_buttons.append(button)
        for column in range(8):
            palette_grid.grid_columnconfigure(column, weight=1)
        self._refresh_palette_buttons()
        ttk.Label(
            settings,
            text="Pixels keep their colours. Each hardware region supports one colour during upload.",
            style="CardMuted.TLabel", wraplength=290, justify="left",
        ).grid(row=4, column=0, columnspan=3, sticky="w", pady=(3, 0))

        hardware = self._card_frame(side, "Monitor & display")
        hardware.pack(fill="x", pady=(0, 12))
        self._card_button(hardware, "Detect monitor", self.detect_monitor).pack(fill="x")
        ttk.Label(
            hardware, textvariable=self.device_var, wraplength=290,
            style="CardMuted.TLabel",
        ).pack(anchor="w", pady=(7, 6))

        self.upload_button = ttk.Button(
            hardware, text="Upload to monitor", command=self.upload,
            style="Accent.TButton",
        )
        self.upload_button.pack(fill="x", pady=(2, 8))
        self.progress = ttk.Progressbar(
            hardware, maximum=24, variable=self.progress_var, mode="determinate",
        )
        self.progress.pack(fill="x", pady=(0, 5))
        ttk.Label(
            hardware, text="24 buffers  ·  300 ms timing  ·  native HID",
            style="CardHint.TLabel", wraplength=290,
        ).pack(anchor="w")

        ttk.Separator(hardware).pack(fill="x", pady=10)
        ttk.Label(hardware, text="Display reference", style="Card.TLabel").pack(anchor="w", pady=(0, 5))
        self.display_combo = ttk.Combobox(
            hardware, textvariable=self.display_var, state="readonly",
        )
        self.display_combo.pack(fill="x", pady=(0, 6))
        self.display_combo.bind("<<ComboboxSelected>>", self._display_changed)
        self.display_label = ttk.Label(
            hardware, text="Display information unavailable",
            style="CardMuted.TLabel", wraplength=290,
        )
        self.display_label.pack(anchor="w")

        log_frame = self._card_frame(side, "Activity log")
        log_frame.pack(fill="both", expand=True)
        self.log = tk.Text(
            log_frame, height=5, wrap="word", state="disabled",
            font=("Consolas", 8), bg=THEME["bg_secondary"], fg=THEME["fg"],
            relief="flat", borderwidth=0, highlightthickness=0,
            padx=8, pady=6, cursor="arrow",
        )
        self.log.pack(fill="both", expand=True)

        footer = ttk.Frame(outer)
        footer.pack(fill="x", pady=(10, 0))
        ttk.Label(footer, textvariable=self.status_var, style="Subtitle.TLabel").pack(side="left")
        ttk.Label(
            footer, text=f"USB 0BDA:1100  ·  Version {APP_VERSION}",
            style="Muted.TLabel",
        ).pack(side="right")

    def _draw_grid(self):
        self.canvas.delete("all")
        self.cell_items.clear()
        cell = self.cell_size
        art_width = WIDTH * cell
        art_height = HEIGHT * cell
        for y in range(HEIGHT):
            for x in range(WIDTH):
                fill = self._pixel_color(x, y)
                item = self.canvas.create_rectangle(
                    x * cell, y * cell, (x + 1) * cell, (y + 1) * cell,
                    fill=fill, outline=THEME["grid_color"], width=1,
                )
                self.cell_items[(x, y)] = item

        self.canvas.create_rectangle(
            0, 0, art_width, art_height,
            outline=THEME["border_strong"], width=2, tags=("artwork_border",),
        )
        self._draw_square_guides()
        self._draw_center_guide()
        self.canvas.tag_raise("artwork_border")
        self._update_zoom_label()
        self._center_artwork()

    def _draw_square_guides(self):
        """Show square display-only guides; upload remapping is unaffected."""
        self.canvas.delete("square_guide")
        if not self.show_square_guides.get():
            return
        cell = self.cell_size
        art_width = WIDTH * cell
        art_height = HEIGHT * cell
        # Six rows and columns of 12 × 12 artwork pixels make perfect squares.
        for coordinate in range(12, WIDTH, 12):
            self.canvas.create_line(
                coordinate * cell, 0, coordinate * cell, art_height,
                fill=THEME["square_guide_color"], width=2, tags=("square_guide",),
            )
            self.canvas.create_line(
                0, coordinate * cell, art_width, coordinate * cell,
                fill=THEME["square_guide_color"], width=2, tags=("square_guide",),
            )
        self.canvas.tag_raise("square_guide")
        self.canvas.tag_raise("center_guide")
        self.canvas.tag_raise("artwork_border")

    def _canvas_resized(self, event):
        """Debounce resize events so redraws stay responsive."""
        if self._canvas_resize_job is not None:
            self.root.after_cancel(self._canvas_resize_job)
        self._canvas_resize_job = self.root.after(
            50, lambda w=event.width, h=event.height: self._resize_artwork(w, h),
        )

    def _resize_artwork(self, width: int, height: int):
        self._canvas_resize_job = None
        if width <= 1 or height <= 1:
            return
        fitted_cell = self.cell_size
        if self.fit_to_window:
            # Fit mode keeps the entire drawing visible and never exceeds
            # the original crisp 8 px cells. Manual zoom can go much larger.
            fitted_cell = max(2, min(CELL, (width - 32) // WIDTH, (height - 32) // HEIGHT))
        if fitted_cell != self.cell_size:
            self.cell_size = fitted_cell
            self._draw_grid()
        else:
            self._update_zoom_label()
            self._center_artwork()

    def _update_zoom_label(self):
        self.zoom_var.set(f"{round(self.cell_size * 100 / CELL)}%")

    def _set_zoom(self, percent: int):
        self.fit_to_window = False
        self.cell_size = max(2, min(32, round(CELL * percent / 100)))
        self._draw_grid()
        self.status_var.set(f"Zoom: {self.zoom_var.get()}")

    def zoom_in(self, _event=None):
        current = self.cell_size * 100 / CELL
        percent = next((level for level in ZOOM_LEVELS if level > current), ZOOM_LEVELS[-1])
        self._set_zoom(percent)
        return "break"

    def zoom_out(self, _event=None):
        current = self.cell_size * 100 / CELL
        percent = next((level for level in reversed(ZOOM_LEVELS) if level < current), ZOOM_LEVELS[0])
        self._set_zoom(percent)
        return "break"

    def reset_zoom(self, _event=None):
        self._set_zoom(100)
        return "break"

    def fit_zoom(self):
        self.fit_to_window = True
        self._resize_artwork(self.canvas.winfo_width(), self.canvas.winfo_height())
        self.status_var.set("Zoom: fit to window")

    def _mouse_zoom(self, event):
        if event.delta > 0:
            self.zoom_in()
        else:
            self.zoom_out()
        return "break"

    def _scroll_canvas(self, event):
        self.canvas.yview_scroll(int(-event.delta / 120), "units")
        return "break"

    def _scroll_canvas_horizontal(self, event):
        self.canvas.xview_scroll(int(-event.delta / 120), "units")
        return "break"

    def _center_artwork(self):
        """Center the artwork or its visible region inside the canvas."""
        canvas_width = max(1, self.canvas.winfo_width())
        canvas_height = max(1, self.canvas.winfo_height())
        art_width = WIDTH * self.cell_size
        art_height = HEIGHT * self.cell_size
        pad_x = max(16, (canvas_width - art_width) // 2)
        pad_y = max(16, (canvas_height - art_height) // 2)
        region_width = art_width + 2 * pad_x
        region_height = art_height + 2 * pad_y
        self.canvas.configure(
            scrollregion=(-pad_x, -pad_y, art_width + pad_x, art_height + pad_y),
        )
        self.canvas.xview_moveto(0.5 - canvas_width / (2 * region_width))
        self.canvas.yview_moveto(0.5 - canvas_height / (2 * region_height))
        self._update_scrollbars(art_width, art_height)

    def _update_scrollbars(self, art_width: int, art_height: int):
        if art_width > self.canvas.winfo_width() + 1:
            self.canvas_hscroll.grid(row=1, column=0, sticky="ew", padx=(1, 0), pady=(0, 1))
        else:
            self.canvas_hscroll.grid_remove()
        if art_height > self.canvas.winfo_height() + 1:
            self.canvas_vscroll.grid(row=0, column=1, sticky="ns", padx=(0, 1), pady=(1, 0))
        else:
            self.canvas_vscroll.grid_remove()

    def _draw_center_guide(self):
        """Draw a non-artwork guide at the exact geometric centre of the grid."""
        self.canvas.delete("center_guide")
        if not self.show_center_guide.get():
            return

        # WIDTH and HEIGHT are both even (72), so the centre is a cell
        # boundary at grid coordinate (36, 36), not the centre of one pixel.
        center_x = (WIDTH // 2) * self.cell_size
        center_y = (HEIGHT // 2) * self.cell_size
        canvas_width = WIDTH * self.cell_size
        canvas_height = HEIGHT * self.cell_size

        # Thin dashed lines stay crisp at every zoom level.
        self.canvas.create_line(
            center_x, 0, center_x, canvas_height,
            fill=THEME["center_guide_color"], width=1, dash=(4, 4),
            tags=("center_guide",),
        )
        self.canvas.create_line(
            0, center_y, canvas_width, center_y,
            fill=THEME["center_guide_color"], width=1, dash=(4, 4),
            tags=("center_guide",),
        )
        # A smoothed circular spline avoids the wobbly tiny-oval appearance.
        radius = max(7, self.cell_size)
        ring_points = []
        for step in range(32):
            angle = 2 * math.pi * step / 32
            ring_points.extend((
                center_x + radius * math.cos(angle),
                center_y + radius * math.sin(angle),
            ))
        self.canvas.create_polygon(
            *ring_points, smooth=True, splinesteps=32,
            outline=THEME["center_guide_color"], width=1, fill="",
            tags=("center_guide",),
        )

    def _pixel_color(self, x: int, y: int) -> str:
        if not self.doc.pixels[y][x]:
            return THEME["off_color"]
        color_index = self.pixel_colors[y][x]
        if color_index is None:
            color_index = self.doc.color_index
        return PALETTE[color_index][1]

    def _color_index(self) -> int:
        names = [name for name, _ in PALETTE]
        try:
            return names.index(self.color_var.get())
        except ValueError:
            return self.doc.color_index

    def _update_cell(self, x: int, y: int):
        item = self.cell_items.get((x, y))
        if item is not None:
            self.canvas.itemconfigure(item, fill=self._pixel_color(x, y))

    def _cell_from_event(self, event):
        x = int(self.canvas.canvasx(event.x) // self.cell_size)
        y = int(self.canvas.canvasy(event.y) // self.cell_size)
        if 0 <= x < WIDTH and 0 <= y < HEIGHT:
            return x, y
        return None

    def _snapshot(self):
        return (copy.deepcopy(self.doc.pixels), copy.deepcopy(self.pixel_colors))

    def _restore_snapshot(self, snapshot):
        self.doc.pixels, self.pixel_colors = copy.deepcopy(snapshot)
        self._draw_grid()

    def _apply_pixel(self, x: int, y: int, value: bool):
        new_color = self._color_index() if value else None
        if self.doc.pixels[y][x] == value and (not value or self.pixel_colors[y][x] == new_color):
            return
        self.doc.pixels[y][x] = value
        self.pixel_colors[y][x] = new_color
        self.stroke_changed = True
        self._update_cell(x, y)

    def _stroke_start(self, event):
        if self.busy:
            return
        self.stroke_before = self._snapshot()
        self.stroke_changed = False
        self._paint_event(event)

    def _stroke_motion(self, event):
        if self.stroke_before is None or self.busy:
            return
        self._paint_event(event)

    def _paint_event(self, event):
        cell = self._cell_from_event(event)
        if cell is None:
            return
        x, y = cell
        value = self.paint_mode.get() == "paint"
        self._apply_pixel(x, y, value)

    def _stroke_end(self, _event=None):
        if self.stroke_before is not None and self.stroke_changed:
            self.undo_stack.append(self.stroke_before)
            if len(self.undo_stack) > 100:
                self.undo_stack.pop(0)
            self.redo_stack.clear()
        self.stroke_before = None
        self.stroke_changed = False

    def _erase_click(self, event):
        if self.busy:
            return
        self.stroke_before = self._snapshot()
        self.stroke_changed = False
        cell = self._cell_from_event(event)
        if cell:
            self._apply_pixel(*cell, False)
        
    def _erase_motion(self, event):
        if self.busy or self.stroke_before is None:
            return
        cell = self._cell_from_event(event)
        if cell:
            self._apply_pixel(*cell, False)

    def undo(self):
        if self.busy or not self.undo_stack:
            return
        self.redo_stack.append(self._snapshot())
        self._restore_snapshot(self.undo_stack.pop())

    def redo(self):
        if self.busy or not self.redo_stack:
            return
        self.undo_stack.append(self._snapshot())
        self._restore_snapshot(self.redo_stack.pop())

    def clear(self):
        if self.busy:
            return
        self.undo_stack.append(self._snapshot())
        self.redo_stack.clear()
        self.doc.pixels = [[False for _ in range(WIDTH)] for _ in range(HEIGHT)]
        self.pixel_colors = [[None for _ in range(WIDTH)] for _ in range(HEIGHT)]
        self._draw_grid()

    def apply_preset(self, name: str):
        """Replace the artwork with a preset, using the current brush colour."""
        if self.busy:
            return
        pixels = build_preset(name)
        color_index = self._color_index()
        pixel_colors = [
            [color_index if pixels[y][x] else None for x in range(WIDTH)]
            for y in range(HEIGHT)
        ]
        if pixels == self.doc.pixels and pixel_colors == self.pixel_colors:
            self.status_var.set(f"Preset already applied: {name}")
            return
        self.undo_stack.append(self._snapshot())
        if len(self.undo_stack) > 100:
            self.undo_stack.pop(0)
        self.redo_stack.clear()
        self.doc.pixels = pixels
        self.pixel_colors = pixel_colors
        self._draw_grid()
        self.status_var.set(f"Preset applied: {name} · Undo available")
        self._append_log(f"Applied {name} preset with {PALETTE[color_index][0]} brush.")

    def _sync_settings_from_document(self):
        # Sidekick uses the exported file's style byte as its custom-slot index.
        self.doc.style = max(0, min(2, int(self.doc.style)))
        self.doc.color_index = max(0, min(15, int(self.doc.color_index)))
        self.slot_var.set(("Custom 1", "Custom 2", "Custom 3")[self.doc.style])
        self.color_var.set(PALETTE[self.doc.color_index][0])
        self.color_swatch.configure(background=PALETTE[self.doc.color_index][1])
        if hasattr(self, "palette_buttons"):
            self._refresh_palette_buttons()

    def _slot_changed(self, _event=None):
        mapping = {"Custom 1": 0, "Custom 2": 1, "Custom 3": 2}
        self.doc.style = mapping.get(self.slot_var.get(), 1)

    def _choose_brush_colour(self, name: str):
        self.color_var.set(name)
        self._color_changed()
        self._refresh_palette_buttons()

    def _refresh_palette_buttons(self):
        selected = self._color_index()
        for index, button in enumerate(self.palette_buttons):
            button.configure(
                relief="sunken" if index == selected else "flat",
                borderwidth=3 if index == selected else 0,
                highlightbackground=THEME["accent"] if index == selected else THEME["border"],
                highlightthickness=2 if index == selected else 1,
                highlightcolor=THEME["accent"] if index == selected else THEME["border"],
            )

    def _color_changed(self, _event=None):
        # This is the brush for future strokes; existing pixels retain their colours.
        self.color_swatch.configure(background=PALETTE[self._color_index()][1])
        self.status_var.set(f"Brush colour: {PALETTE[self._color_index()][0]}")
        if hasattr(self, "palette_buttons"):
            self._refresh_palette_buttons()

    def open_file(self):
        if self.busy:
            return
        path = filedialog.askopenfilename(
            title="Open GIGABYTE Sidekick crosshair",
            filetypes=(("Sidekick crosshair", "*.bin;*.dat;*.*"), ("All files", "*.*")),
        )
        if not path:
            return
        try:
            doc = load_file(path)
            self.doc = doc
            self.pixel_colors = [
                [doc.color_index if doc.pixels[y][x] else None for x in range(WIDTH)]
                for y in range(HEIGHT)
            ]
            self.file_path = Path(path)
            self.undo_stack.clear()
            self.redo_stack.clear()
            self._sync_settings_from_document()
            self._draw_grid()
            self.file_label.configure(text=self.file_path.name)
            count = sum(sum(row) for row in doc.pixels)
            self._append_log(
                f"Loaded {self.file_path.name}: 72x72, {count} active pixels, "
                f"slot {doc.style}, colour {doc.color_index}."
            )
            self.status_var.set("Sidekick crosshair loaded")
        except Exception as exc:
            messagebox.showerror("Could not open crosshair", str(exc))

    def save_file(self):
        if self.busy:
            return
        path = filedialog.asksaveasfilename(
            title="Save GIGABYTE Sidekick crosshair",
            defaultextension=".bin",
            initialfile=self.file_path.name if self.file_path else "Custom_Crosshair.bin",
            filetypes=(("Sidekick crosshair", "*.bin"), ("All files", "*.*")),
        )
        if not path:
            return
        try:
            self.doc.style = {"Custom 1": 0, "Custom 2": 1, "Custom 3": 2}.get(self.slot_var.get(), 1)
            used_colors = {
                self.pixel_colors[y][x]
                for y in range(HEIGHT) for x in range(WIDTH)
                if self.doc.pixels[y][x] and self.pixel_colors[y][x] is not None
            }
            if len(used_colors) > 1:
                flatten_color = self._color_index()
                if not messagebox.askyesno(
                    "Sidekick file is single-colour",
                    "The standard Sidekick .bin file stores one colour for the entire crosshair.\n\n"
                    f"Your drawing uses {len(used_colors)} colours. Exporting .bin will keep the shape "
                    f"but convert every active pixel to {PALETTE[flatten_color][0]}.\n\n"
                    "Save the full multi-colour version as a Studio project (.json) instead, "
                    "or continue with this single-colour export?"
                ):
                    return
                self.doc.color_index = flatten_color
            elif used_colors:
                self.doc.color_index = next(iter(used_colors))
            else:
                self.doc.color_index = self._color_index()
            save_file(path, self.doc)
            self.file_path = Path(path)
            self.file_label.configure(text=self.file_path.name)
            self.status_var.set("Sidekick-compatible file saved")
            self._append_log(f"Saved Sidekick file: {path}")
        except Exception as exc:
            messagebox.showerror("Could not save crosshair", str(exc))

    def open_project(self):
        if self.busy:
            return
        path = filedialog.askopenfilename(
            title="Open Crosshair Studio project",
            filetypes=(("Crosshair Studio project", "*.json"), ("All files", "*.*")),
        )
        if not path:
            return
        try:
            payload = json.loads(Path(path).read_text(encoding="utf-8"))
            if payload.get("format") != "gigabyte-crosshair-studio-project":
                raise ValueError("This is not a GIGABYTE Crosshair Studio project.")
            pixels = payload.get("pixels")
            if not isinstance(pixels, list) or len(pixels) != HEIGHT or any(
                not isinstance(row, list) or len(row) != WIDTH for row in pixels
            ):
                raise ValueError("Project bitmap must be 72 × 72 pixels.")
            bool_pixels = [[bool(v) for v in row] for row in pixels]
            color_rows = payload.get("pixel_colors")
            if color_rows is None:
                fallback = int(payload.get("color_index", 12))
                color_rows = [
                    [fallback if bool_pixels[y][x] else None for x in range(WIDTH)]
                    for y in range(HEIGHT)
                ]
            if not isinstance(color_rows, list) or len(color_rows) != HEIGHT or any(
                not isinstance(row, list) or len(row) != WIDTH for row in color_rows
            ):
                raise ValueError("Project colour map must be 72 × 72 cells.")
            validated_colors = []
            for y, row in enumerate(color_rows):
                validated_row = []
                for x, value in enumerate(row):
                    if not bool_pixels[y][x]:
                        validated_row.append(None)
                    elif value is None:
                        validated_row.append(int(payload.get("color_index", 12)))
                    else:
                        value = int(value)
                        if not 0 <= value < len(PALETTE):
                            raise ValueError(f"Invalid palette index at X={x}, Y={y}.")
                        validated_row.append(value)
                validated_colors.append(validated_row)
            style = int(payload.get("style", 1))
            color_index = int(payload.get("color_index", 12))
            if style not in (0, 1, 2) or not 0 <= color_index < len(PALETTE):
                raise ValueError("Project slot or brush colour is out of range.")
            self.doc.pixels = bool_pixels
            self.doc.style = style
            self.doc.color_index = color_index
            self.pixel_colors = validated_colors
            self.file_path = Path(path)
            self.undo_stack.clear()
            self.redo_stack.clear()
            self._sync_settings_from_document()
            self.color_swatch.configure(background=PALETTE[self._color_index()][1])
            self._draw_grid()
            count = sum(sum(row) for row in self.doc.pixels)
            used = {c for row in self.pixel_colors for c in row if c is not None}
            self.file_label.configure(text=self.file_path.name)
            self._append_log(f"Opened project {self.file_path.name}: {count} pixels, {len(used)} colours.")
            self.status_var.set("Multi-colour project opened")
        except Exception as exc:
            messagebox.showerror("Could not open project", str(exc))

    def save_project(self):
        if self.busy:
            return
        path = filedialog.asksaveasfilename(
            title="Save editable project",
            defaultextension=".json",
            initialfile="Crosshair_Project.json",
            filetypes=(("Crosshair project", "*.json"),),
        )
        if not path:
            return
        try:
            payload = {
                "format": "gigabyte-crosshair-studio-project",
                "version": APP_VERSION,
                "width": WIDTH,
                "height": HEIGHT,
                "style": self.doc.style,
                "color_index": self._color_index(),
                "pixels": [[1 if p else 0 for p in row] for row in self.doc.pixels],
                "pixel_colors": self.pixel_colors,
            }
            Path(path).write_text(json.dumps(payload, indent=2), encoding="utf-8")
            self._append_log(f"Saved editable project: {path}")
            self.status_var.set("Project saved")
        except Exception as exc:
            messagebox.showerror("Could not save project", str(exc))

    def detect_monitor(self):
        try:
            devices = enumerate_gigabyte_devices()
            if not devices:
                self.device_var.set("No matching Realtek HID interface found.")
                self.status_var.set("Monitor not detected")
                return
            lines = [
                f"Realtek HID {d.vendor_id:04X}:{d.product_id:04X} | "
                f"output report {d.output_report_length} bytes"
                for d in devices
            ]
            self.device_var.set("\n".join(lines))
            self.status_var.set(f"Found {len(devices)} matching HID interface(s)")
            for line in lines:
                self._append_log("Detected " + line)
        except Exception as exc:
            self.device_var.set("Detection failed: " + str(exc))
            self.status_var.set("HID detection failed")

    def upload(self):
        if self.busy:
            return
        self.doc.style = {"Custom 1": 0, "Custom 2": 1, "Custom 3": 2}.get(self.slot_var.get(), 1)
        self.doc.color_index = self._color_index()
        try:
            buffer_color_indexes = derive_buffer_color_indexes(
                self.doc, self.pixel_colors, fallback_color_index=self._color_index()
            )
            packets = build_upload_packets(self.doc, buffer_color_indexes=buffer_color_indexes)
        except Exception as exc:
            messagebox.showerror("Multi-colour layout cannot be uploaded", str(exc))
            return
        if len(packets) != 24 or any(len(p) != 40 for p in packets):
            messagebox.showerror("Upload blocked", "Internal packet validation failed.")
            return

        slot = self.slot_var.get()
        color_names = sorted({PALETTE[index][0] for index in buffer_color_indexes})
        color_summary = ", ".join(color_names) if color_names else PALETTE[self._color_index()][0]
        msg = (
            f"Upload this crosshair to {slot} using these tile colours: {color_summary}?\n\n"
            "The app will disable the current crosshair, send 24 Sidekick buffers "
            "to USB device 0BDA:1100 using the Sidekick HID framing, then select "
            "the matching custom slot."
        )
        msg += (
            f"\n\nAfter upload it will activate {slot} "
            f"(E0 37 {self.doc.style + 2:02X})."
        )
        msg += "\n\nClose OSD Sidekick before continuing."
        if not messagebox.askyesno("Confirm monitor upload", msg):
            return

        self.busy = True
        self.upload_button.configure(state="disabled")
        self.progress_var.set(0)
        self.status_var.set("Uploading crosshair…")
        self._append_log(
            f"Starting upload: slot {self.doc.style}, tile colours {color_summary}, "
            "24 Sidekick buffers; mode-off → upload → slot activation."
        )
        document_snapshot = copy.deepcopy(self.doc)
        buffer_color_snapshot = list(buffer_color_indexes)
        def worker():
            try:
                with GigabyteHIDDevice.open_first() as device:
                    self.ui_queue.put(("log", (
                        f"Opened 0BDA:1100 HID interface; "
                        f"output report length {device.info.output_report_length}."
                    )))
                    result = upload_document(
                        device,
                        document_snapshot,
                        select_user_mode=True,
                        delay_seconds=0.300,
                        buffer_color_indexes=buffer_color_snapshot,
                        progress=lambda n, text: self.ui_queue.put(("progress", (n, text))),
                    )
                self.ui_queue.put(("done", result))
            except Exception as exc:
                self.ui_queue.put(("error", str(exc)))

        threading.Thread(target=worker, daemon=True).start()

    def _drain_queue(self):
        try:
            while True:
                kind, value = self.ui_queue.get_nowait()
                if kind == "progress":
                    self.progress_var.set(value[0])
                    self.status_var.set(value[1])
                elif kind == "log":
                    self._append_log(value)
                elif kind == "done":
                    self.busy = False
                    self.upload_button.configure(state="normal")
                    self.progress_var.set(24)
                    self.status_var.set("Upload sequence sent — check the monitor")
                    self._append_log(
                        f"Windows HID accepted all {value.rows_sent} upload-buffer reports "
                        f"in {value.elapsed_seconds:.1f}s."
                    )
                    if value.mode_command_sent:
                        self._append_log(
                            f"Custom slot activation command sent (E0 37 {value.selected_mode:02X})."
                        )
                    messagebox.showinfo(
                        "Upload sequence sent",
                        "Windows accepted the mode-off command, all 24 crosshair "
                        "buffers, and the final slot-selection command.\n\n"
                        "Check the monitor crosshair. A successful HID write does "
                        "not independently confirm that the panel displayed the artwork."
                    )
                elif kind == "error":
                    self.busy = False
                    self.upload_button.configure(state="normal")
                    self.status_var.set("Upload stopped")
                    self._append_log("ERROR: " + value)
                    messagebox.showerror(
                        "Upload stopped",
                        value + "\n\nThe app stopped at the first failed HID operation."
                    )
        except queue.Empty:
            pass
        self.root.after(60, self._drain_queue)

    def _append_log(self, text: str):
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _update_display_center(self):
        try:
            monitors = enumerate_windows_monitors()
            if not monitors:
                self.display_label.configure(
                    text="No Windows display information is available."
                )
                return
            self.display_records.clear()
            labels = []
            for item in monitors:
                suffix = " (Primary)" if item["primary"] else ""
                label = (
                    f'{item["device"]} — {item["width"]} × {item["height"]}{suffix}'
                )
                self.display_records[label] = item
                labels.append(label)
            self.display_combo.configure(values=labels)
            selected = next(
                (label for label in labels if self.display_records[label]["primary"]),
                labels[0],
            )
            self.display_var.set(selected)
            self._display_changed()
        except Exception as exc:
            self.display_label.configure(text=f"Display information unavailable: {exc}")

    def _display_changed(self, _event=None):
        item = self.display_records.get(self.display_var.get())
        if not item:
            return
        self.display_label.configure(
            text=(
                f'Resolution: {item["width"]} × {item["height"]}\n'
                f'Centre: ({item["center_x"]}, {item["center_y"]})\n'
                f'Position: ({item["left"]}, {item["top"]})'
            )
        )

def main():
    root = tk.Tk()
    try:
        # Keep the application usable without depending on a third-party theme.
        style = ttk.Style(root)
        if "clam" in style.theme_names():
            style.theme_use("clam")
    except Exception:
        pass
    CrosshairStudio(root)
    root.mainloop()


if __name__ == "__main__":
    main()
