# GIGABYTE Crosshair Studio 0.3.2

A standalone Windows editor and hardware uploader for the custom crosshair slots
on GIGABYTE monitors using the Realtek HID interface `VID_0BDA / PID_1100`.

This build ports the custom-crosshair upload sequence recovered from the
Sidekick executable and `RtHIDlib.dll` in the archive you supplied. It does not
draw a Windows overlay: it sends crosshair data to the monitor's USB HID
interface.

## Run

1. Extract the ZIP to a normal folder.
2. Close GIGABYTE OSD Sidekick before starting an upload.
3. Double-click `Run_Crosshair_Studio.bat`.
4. The reference crosshair exported from your Sidekick is preloaded from
   `samples/Custom2.bin`. It is the green ring with a centre dot.
5. Edit the 72 × 72 artwork, choose Custom 1 / 2 / 3 and a colour, then click
   **UPLOAD TO MONITOR**.

No pip packages are needed. Python 3.10+ for Windows with Tcl/Tk is required.
The app uses Windows SetupAPI and HID.DLL directly; it does not use `hidapi`.

## Editor

- 72 × 72 pixel artwork, paint, erase, drag-to-draw, undo, redo and clear.
- Built-in **Presets** menu: Classic cross, Cross + dot, Center dot, Circle, and Circle + dot. Presets use the selected brush colour and can be undone.
- Dark mode is enabled by default; use the header toggle to switch between dark and light themes.
- Zoom from 25% to 400%, fit the artwork to the window, or use **Ctrl + mouse wheel**. **Ctrl + 0** restores 100% zoom. Scrollbars appear when needed.
- A smooth gold centre ring and dashed guides mark the exact canvas centre at grid coordinate (36, 36), between the four central pixels (35,35), (36,35), (35,36), and (36,36). Toggle them with **Center guide**.
- The optional **Square guides** overlay is a visual 6 × 6 grid of 12 × 12 pixel squares. It is display-only and does not alter upload remapping.
- The centre and square guides are not stored in exports and are never sent to the monitor.
- Draw with all 16 palette colours; each pixel retains its own brush colour.
- Hardware uploads still use the monitor's 24 interleaved buffers (6 columns × 4 rows, each 12 × 18 pixels), independently of the square visual overlay.
- Each upload packet has one colour-index byte for its 12 × 18 hardware tile. The editor can encode different colours across tiles; it blocks a tile that contains multiple colours. Whether the M27Q X firmware visibly renders independently coloured tiles still needs confirmation on the physical monitor.
- Import and export Sidekick `.bin` files. The Sidekick file itself stores one colour for the whole design, so multi-colour drawings must be exported as a Studio JSON project to preserve all colours.
- Open and save editable Studio projects as JSON, including per-pixel palette indices.
- Choose a connected Windows display and view its resolution and desktop centre.
- Detect the Realtek HID interface and display its output report length.

## Upload behavior

The uploader mirrors the Sidekick Realtek path:

1. Send `E0 37 00` to disable the active crosshair (32-byte Sidekick payload).
2. Wait 300 ms, then wait the additional 300 ms used at the beginning of
   Sidekick's bitmap upload routine.
3. Re-map the 72 × 72 pixel grid into Sidekick's 24 interleaved buffers.
4. Send 24 40-byte upload packets, each separated by 300 ms.
5. Send `E0 37 (slot + 2)` to activate the selected custom slot, then wait
   300 ms.

The command buffers are wrapped in the `RtHIDlib.dll` HID/I²C output-report
format and sent using `HidD_SetOutputReport`. The HID output-report length is
read from the device capabilities rather than assumed. On an output-report
failure, the app reopens the interface and retries once, matching Sidekick's
retry behavior.

The three editor slots map as follows:

| Editor slot | File style byte | Final `E0 37` mode |
|---|---:|---:|
| Custom 1 | 0 | 2 |
| Custom 2 | 1 | 3 |
| Custom 3 | 2 | 4 |

## Important test note

The byte layout, bitmap remapping, packet contents, upload order, timing,
mode-selection command, and HID report framing were recovered from the
Sidekick executable and native DLLs in the archive you provided. The included
automated tests check those structures and the original `Custom2.bin`
round-trip. **This environment does not have your physical M27Q X connected,
so the first live hardware upload has not been verified here.**

A successful Windows HID write means Windows accepted the output report; it
does not by itself prove that the monitor displayed the new crosshair. The app
states this after upload. If the monitor does not change, the upload log and
the first Windows error (if any) will help isolate device selection or a
firmware-specific difference.

## Tests

From this folder, run:

```bat
run_tests.bat
```

or:

```bat
py -3 -m unittest discover -s tests -v
```

All eleven protocol and codec tests pass in the development environment.

## License

This project is released under the **0BSD license**. You may use, copy,
modify, distribute, sublicense, and sell copies of the project for any
purpose, with or without fee, without an attribution or notice requirement.
The software is provided without warranty; see [`LICENSE`](LICENSE).
