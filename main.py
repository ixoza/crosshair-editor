from __future__ import annotations

import copy
import json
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
OFF_COLOR = "#F5F7FA"
GRID_COLOR = "#B8C2CE"
CANVAS_BG = "#E7EDF4"
TILE_GUIDE_COLOR = "#718096"
CENTER_GUIDE_COLOR = "#D18B00"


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
        root.geometry("1080x790")
        root.minsize(940, 700)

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
        # The 72x72 canvas has an even number of cells, so its geometric
        # centre is the intersection between columns 35/36 and rows 35/36.
        self.show_center_guide = tk.BooleanVar(value=True)

        self._build_ui()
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
        self._update_display_center()
        self.root.after(60, self._drain_queue)

    def _build_ui(self):
        outer = ttk.Frame(self.root, padding=12)
        outer.pack(fill="both", expand=True)

        header = ttk.Frame(outer)
        header.pack(fill="x", pady=(0, 10))
        ttk.Label(
            header, text="GIGABYTE CROSSHAIR STUDIO",
            font=("Segoe UI", 16, "bold")
        ).pack(side="left")
        ttk.Label(
            header, text=f"Version {APP_VERSION}  |  Sidekick-compatible editor",
            foreground="#687385"
        ).pack(side="right", pady=(5, 0))

        body = ttk.Frame(outer)
        body.pack(fill="both", expand=True)

        editor = ttk.LabelFrame(body, text="72 × 72 crosshair artwork", padding=8)
        editor.pack(side="left", fill="both", expand=True, padx=(0, 10))

        toolbar = ttk.Frame(editor)
        toolbar.pack(fill="x", pady=(0, 7))
        ttk.Radiobutton(
            toolbar, text="Paint", variable=self.paint_mode, value="paint"
        ).pack(side="left")
        ttk.Radiobutton(
            toolbar, text="Erase", variable=self.paint_mode, value="erase"
        ).pack(side="left", padx=(8, 15))
        ttk.Button(toolbar, text="Undo", command=self.undo).pack(side="left")
        ttk.Button(toolbar, text="Redo", command=self.redo).pack(side="left", padx=5)
        ttk.Button(toolbar, text="Clear", command=self.clear).pack(side="left", padx=5)
        ttk.Checkbutton(
            toolbar, text="Show center guide", variable=self.show_center_guide,
            command=self._draw_center_guide
        ).pack(side="right")

        canvas_wrap = ttk.Frame(editor)
        canvas_wrap.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(
            canvas_wrap,
            width=WIDTH * CELL,
            height=HEIGHT * CELL,
            background=CANVAS_BG,
            highlightthickness=1,
            highlightbackground="#465264",
            scrollregion=(0, 0, WIDTH * CELL, HEIGHT * CELL),
        )
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Button-1>", self._stroke_start)
        self.canvas.bind("<B1-Motion>", self._stroke_motion)
        self.canvas.bind("<ButtonRelease-1>", self._stroke_end)
        self.canvas.bind("<Button-3>", self._erase_click)
        self.canvas.bind("<B3-Motion>", self._erase_motion)
        self.canvas.bind("<ButtonRelease-3>", self._stroke_end)

        ttk.Label(
            editor,
            text=(
                "CENTER: X=36, Y=36 — exact intersection between columns 35/36 "
                "and rows 35/36. The gold dashed guide is editor-only; it is not "
                "part of the crosshair file or upload.\n"
                "Choose a brush colour, then paint; existing pixels keep their own colours. "
                "The stronger grid lines divide the 24 hardware colour zones (12 × 18 pixels each). "
                "The monitor upload protocol carries one colour per zone, so a zone cannot contain two colours."
            ),
            foreground="#687385",
            wraplength=650,
            justify="left",
        ).pack(anchor="w", pady=(7, 0))

        side = ttk.Frame(body, width=340)
        side.pack(side="right", fill="y")
        side.pack_propagate(False)

        files = ttk.LabelFrame(side, text="Crosshair file", padding=10)
        files.pack(fill="x", pady=(0, 10))
        ttk.Button(files, text="Open Sidekick export (.bin)", command=self.open_file).pack(fill="x")
        ttk.Button(files, text="Save Sidekick file (.bin)", command=self.save_file).pack(fill="x", pady=5)
        ttk.Button(files, text="Open project (.json)", command=self.open_project).pack(fill="x", pady=(5, 0))
        ttk.Button(files, text="Save project (.json)", command=self.save_project).pack(fill="x", pady=(5, 0))
        self.file_label = ttk.Label(files, text="New crosshair", foreground="#687385", wraplength=295)
        self.file_label.pack(anchor="w", pady=(8, 0))

        settings = ttk.LabelFrame(side, text="Monitor crosshair settings", padding=10)
        settings.pack(fill="x", pady=(0, 10))

        ttk.Label(settings, text="Hardware slot").pack(anchor="w")
        self.slot_combo = ttk.Combobox(
            settings, textvariable=self.slot_var,
            values=("Custom 1", "Custom 2", "Custom 3"),
            state="readonly",
        )
        self.slot_combo.pack(fill="x", pady=(3, 8))
        self.slot_combo.bind("<<ComboboxSelected>>", self._slot_changed)

        ttk.Label(settings, text="Brush colour").pack(anchor="w")
        self.color_combo = ttk.Combobox(
            settings, textvariable=self.color_var,
            values=tuple(name for name, _ in PALETTE),
            state="readonly",
        )
        self.color_combo.pack(fill="x", pady=(3, 5))
        self.color_combo.bind("<<ComboboxSelected>>", self._color_changed)
        self.color_swatch = tk.Label(
            settings, text=" ", height=1, background=PALETTE[12][1],
            relief="sunken", borderwidth=1
        )
        self.color_swatch.pack(fill="x", pady=(0, 8))
        palette_grid = ttk.Frame(settings)
        palette_grid.pack(fill="x", pady=(0, 8))
        self.palette_buttons = []
        for palette_index, (palette_name, palette_hex) in enumerate(PALETTE):
            button = tk.Button(
                palette_grid,
                text="",
                background=palette_hex,
                activebackground=palette_hex,
                width=2,
                height=1,
                relief="solid",
                borderwidth=2,
                command=lambda name=palette_name: self._choose_brush_colour(name),
            )
            button.grid(row=palette_index // 8, column=palette_index % 8,
                        padx=2, pady=2, sticky="nsew")
            self.palette_buttons.append(button)
        for column in range(8):
            palette_grid.grid_columnconfigure(column, weight=1)
        self._refresh_palette_buttons()
        ttk.Label(
            settings,
            text="Each painted pixel keeps its colour. The monitor protocol assigns one colour per 12 × 18 tile.",
            foreground="#687385", wraplength=295, justify="left"
        ).pack(anchor="w", pady=(0, 3))
        hardware = ttk.LabelFrame(side, text="Hardware upload", padding=10)
        hardware.pack(fill="x", pady=(0, 10))
        ttk.Button(
            hardware, text="Detect Realtek monitor", command=self.detect_monitor
        ).pack(fill="x")
        ttk.Label(
            hardware, textvariable=self.device_var, wraplength=295,
            foreground="#687385",
        ).pack(anchor="w", pady=(7, 8))
        self.upload_button = ttk.Button(
            hardware, text="UPLOAD TO MONITOR", command=self.upload
        )
        self.upload_button.pack(fill="x", ipady=5)
        self.progress = ttk.Progressbar(
            hardware, maximum=24, variable=self.progress_var, mode="determinate"
        )
        self.progress.pack(fill="x", pady=(9, 3))
        ttk.Label(
            hardware, text="24 interleaved buffers • 300 ms timing • native HID",
            foreground="#687385", wraplength=295
        ).pack(anchor="w")

        display = ttk.LabelFrame(side, text="Display selection", padding=10)
        display.pack(fill="x", pady=(0, 10))
        self.display_combo = ttk.Combobox(
            display, textvariable=self.display_var, state="readonly"
        )
        self.display_combo.pack(fill="x", pady=(0, 6))
        self.display_combo.bind("<<ComboboxSelected>>", self._display_changed)
        self.display_label = ttk.Label(
            display, text="Display information unavailable", wraplength=295
        )
        self.display_label.pack(anchor="w")

        log_frame = ttk.LabelFrame(side, text="Upload log", padding=8)
        log_frame.pack(fill="both", expand=True)
        self.log = tk.Text(log_frame, height=9, wrap="word", state="disabled", font=("Consolas", 8))
        self.log.pack(fill="both", expand=True)

        footer = ttk.Frame(outer)
        footer.pack(fill="x", pady=(9, 0))
        ttk.Label(footer, textvariable=self.status_var, foreground="#526174").pack(side="left")
        ttk.Label(
            footer,
            text="USB ID filter: 0BDA:1100",
            foreground="#687385"
        ).pack(side="right")

    def _draw_grid(self):
        self.canvas.delete("all")
        self.cell_items.clear()
        for y in range(HEIGHT):
            for x in range(WIDTH):
                fill = self._pixel_color(x, y)
                item = self.canvas.create_rectangle(
                    x * CELL, y * CELL, (x + 1) * CELL, (y + 1) * CELL,
                    fill=fill, outline=GRID_COLOR, width=1
                )
                self.cell_items[(x, y)] = item
        # 24 independent 12x18 buffers in Sidekick's Realtek upload protocol.
        for x in range(12, WIDTH, 12):
            self.canvas.create_line(
                x * CELL, 0, x * CELL, HEIGHT * CELL,
                fill=TILE_GUIDE_COLOR, width=2, tags=("tile_guide",),
            )
        for y in range(18, HEIGHT, 18):
            self.canvas.create_line(
                0, y * CELL, WIDTH * CELL, y * CELL,
                fill=TILE_GUIDE_COLOR, width=2, tags=("tile_guide",),
            )
        self.canvas.tag_raise("tile_guide")
        self._draw_center_guide()

    def _draw_center_guide(self):
        """Draw a non-artwork guide at the exact geometric centre of the grid."""
        self.canvas.delete("center_guide")
        if not self.show_center_guide.get():
            return

        # WIDTH and HEIGHT are both even (72), so the centre is a cell
        # boundary at grid coordinate (36, 36), not the centre of one pixel.
        center_x = (WIDTH // 2) * CELL
        center_y = (HEIGHT // 2) * CELL
        canvas_width = WIDTH * CELL
        canvas_height = HEIGHT * CELL

        # Dashed lines make the exact centre visible without becoming pixels.
        self.canvas.create_line(
            center_x, 0, center_x, canvas_height,
            fill=CENTER_GUIDE_COLOR, width=2, dash=(3, 5),
            tags=("center_guide",),
        )
        self.canvas.create_line(
            0, center_y, canvas_width, center_y,
            fill=CENTER_GUIDE_COLOR, width=2, dash=(3, 5),
            tags=("center_guide",),
        )
        # A small unfilled ring marks the intersection; it does not cover
        # the central four artwork cells.
        radius = max(3, CELL // 2)
        self.canvas.create_oval(
            center_x - radius, center_y - radius,
            center_x + radius, center_y + radius,
            outline=CENTER_GUIDE_COLOR, width=2, fill="",
            tags=("center_guide",),
        )

    def _pixel_color(self, x: int, y: int) -> str:
        if not self.doc.pixels[y][x]:
            return OFF_COLOR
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
        x = int(self.canvas.canvasx(event.x) // CELL)
        y = int(self.canvas.canvasy(event.y) // CELL)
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
                relief="sunken" if index == selected else "solid",
                borderwidth=3 if index == selected else 1,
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
        if "vista" in style.theme_names():
            style.theme_use("vista")
    except Exception:
        pass
    CrosshairStudio(root)
    root.mainloop()


if __name__ == "__main__":
    main()
