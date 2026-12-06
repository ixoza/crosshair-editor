# Sidekick protocol notes (0.3.2)

All details below come from decompiling the user-provided
`Install_1457019806/Gigabyte/OSDSidekick.exe` and inspecting
`RtHIDlib.dll`. The `AORUS` subfolder is a separate build; this app ports the
`Gigabyte` branch used by the supplied Sidekick package.

## Sidekick file

The exported crosshair file is exactly 5,192 bytes:

- bytes 0–5: ASCII `@JIMMY`
- byte 6: custom slot index (`0`, `1`, or `2`)
- byte 7: Sidekick colour index (`0`–`15`)
- bytes 8–5,191: 72 × 72 row-major bytes (`00` off, `01` on)

`Import_file` reads the signature and 5,184 pixel bytes. `Export_file` writes
one byte for each cell in `btnList`. The original supplied `Custom2.bin` is
included under `samples/` and round-trips byte-for-byte.

Sidekick colour indices:

0 Black; 1 Gray; 2 Maroon; 3 Purple; 4 Green; 5 Olive; 6 Navy; 7 Teal;
8 Silver; 9 White; 10 Red; 11 Magenta; 12 Lime; 13 Yellow; 14 Blue; 15 Aqua.

## Bitmap remapping

`GOSD.Crosshair.Preview()` creates 24 `BitArray` objects, each 216 bits long.
The original grid is remapped into 12 × 18 tiles using:

```text
buffer_index = (y // 18) * 6 + (x // 12)
bit_index    = (y % 18) * 12 + (x % 12)
```

This follows the `loc2`, `loc3`, `loc4`, and `loc5` state transitions in the
method's IL. There are 24 buffers, covering 72 × 72 = 5,184 pixels.

## 216-bit buffer packing

`bmp_ary2bytes_RT()` converts each `BitArray` to 54 nibbles. A nibble from
four consecutive bits is computed with weights 8, 4, 2, 1. For each six-nibble
group `[a,b,c,d,e,f]`, Sidekick writes:

```text
byte 0 = (e << 4) | f
byte 1 = (c << 4) | d
byte 2 = (a << 4) | b
```

Each buffer becomes exactly 27 bytes.

## Upload packet

`preview_crosshair()` on the Realtek branch creates a 40-byte payload:

```text
51 A2 03 E0 36 <slot> 18 <buffer-index> <colour-index>
<27 packed bitmap bytes>
00 00 00 00
```

The 24 buffers are sent in index order, with a 300 ms pause after each one.
The bitmap routine also pauses 300 ms before the first buffer.

## Mode selection

`Crosshair_ON_OFF(mode)` builds a 32-byte payload. The first eight bytes are:

```text
51 85 03 E0 37 00 <mode> <xor checksum of bytes 0..6>
```

The rest of the 32-byte payload is zero-filled. `DoCVWork()` sends mode 0
before bitmap upload and then sends `StyleNum + 2` after all 24 buffers:

- style 0 -> mode 2
- style 1 -> mode 3
- style 2 -> mode 4

`SetOSDCross()` pauses 300 ms after the command. The implementation therefore
waits 300 ms after mode-off, a further 300 ms before the first buffer, 300 ms
after every buffer, and 300 ms after final slot selection.

## Native HID/I²C framing

`RtHIDlib.dll!HID_i2cwrite`:

- rejects payload lengths above `0x80`
- clears its 321-byte working buffer
- writes `40 C6` at report offsets 1–2
- writes payload length at offset 7
- writes address `0x6E` at offset 9
- writes `flags | 0x80` at offset 11 (flags are zero for this path)
- copies the command payload starting at offset 65
- calls `HidD_SetOutputReport` using the output-report byte length stored from
  `HIDP_CAPS.OutputReportByteLength`
- returns zero on success and `-1` if the Windows HID output call fails

The Python implementation uses the same offsets and gets output-report length
from `HidP_GetCaps`. It reopens the same HID path and retries once when the
output call fails, matching Sidekick's `preview_crosshair()` behavior.

## Device matching and limitation

The supplied machine enumeration showed Realtek HID `VID_0BDA`, `PID_1100`.
The uploader filters that VID/PID pair. A live upload to the M27Q X must still
be confirmed on the physical monitor; this project can be tested for packet
correctness here, but the display hardware was not attached to the development
environment.


## Multi-colour editor (0.3.2)

The Sidekick `.bin` export is monochrome in the sense that it has one global
colour-index header byte. The USB upload packet, however, has a colour-index
byte at offset 8 in each of its 24 packets. The bitmap remapping divides the
72 × 72 artwork into 24 independent 12 × 18 tiles. The editor therefore keeps
per-pixel palette indices and resolves one colour per tile for hardware upload.
A tile containing active pixels in more than one colour is rejected before any
USB command is sent; silently flattening it would change the user's artwork.
The Studio JSON project stores the full per-pixel colour map. Standard `.bin`
export explicitly asks before flattening a multi-colour design to one colour.

The packet structure allows the app to send different colour-index bytes for
different tiles. Per-pixel multi-colour inside a single tile is not represented
by the recovered packet format. Whether the M27Q X firmware renders differently
coloured tiles independently still needs physical confirmation.
