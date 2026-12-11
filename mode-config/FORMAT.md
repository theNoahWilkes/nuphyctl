# NuPhy IO "Mode Config" export format (HE80 / WH80)

Status: working notes. "Confirmed" means it follows from the two sample exports
(decode then encode reproduces both files byte for byte). "Borrowed" means it comes
from [yoshintame/nuphyctl](https://github.com/yoshintame/nuphyctl) (`src/he/`), which
reversed the same on-keyboard memory layout on an Air60 HE over USB HID; it matches
our data but is not yet tested on the HE80. "Unknown" needs a test export.

## Container (confirmed)

A JSON object, keys in this order: `c f k r d m t n h p v a`. Every value except `p`
is base64. One file holds ONE mode (M1, M2 or M3), not the whole keyboard.

| key | bytes | content |
| --- | --- | --- |
| `c` | - | manifest: base64 of compact JSON `{field: sha256hex(field's base64 TEXT)}` for every other field, `p` included |
| `n` | 56 | mode name, NUL padded |
| `p` | - | plain string, `"18"` in both samples (unknown: product id? firmware?) |
| `v` | 3 | ASCII `123` in both samples (unknown) |
| `f` | 64 | mode settings and lighting (partly known, see below) |
| `k` | 2048 | key actions: 4 layers x 512 bytes |
| `r` | 1024 | per-key travel: 128 records x 8 bytes |
| `a` | 512 | per-key RGB: 3 bytes per matrix slot (slots 0..95 used) |
| `m` | 256 | 6-byte entries (two key actions) used by Snap Tap / `0x92` keys |
| `d` | 768 | Dynamic Keystroke entries, 32 x 24 bytes (see below) |
| `t` | 128 | Toggle key entries: the latched 3-byte action, read as 4-byte entries (entry size is a guess from one sample) |
| `h` | 2048 | macros (see below) |

## `k` key actions

Layer = 128 slots x 3 bytes `[kind, a, b]`, then 128 more bytes (nuphyctl: unused
bytes, then 16 "G keys" from byte 464). Unused trailing slots and the tail are padded
with the byte `0xF0 | absolute layer number`. Layers are numbered across modes
(M1 = 0..3, M2 = 4..7, M3 = 8..11), which is how you can tell which mode a file came
from: the unnamed sample is M2, VALORANT is M1.

| bytes | meaning | source |
| --- | --- | --- |
| `00 00 00` | nothing | confirmed |
| `10 mods usage` | keyboard key; mods bitmask LCtrl=01 LShift=02 LAlt=04 LGui=08 RCtrl=10 RShift=20 RAlt=40 RGui=80; usage = USB HID keyboard usage | confirmed |
| `30 lo hi` | consumer-control usage (media keys) | confirmed |
| `70 n r` | macro n (0-based), r: 01 once, 00 while held, ff toggle | confirmed for once; other modes borrowed |
| `91 e x` | Toggle key: `t` entry e; x = 0 in sample | confirmed |
| `90 e x` | Dynamic Keystroke: `d` entry e; x = 0 in sample | confirmed |
| `f0 ff n` | momentary layer n (absolute) | confirmed |
| `f0 code 00` | keyboard function (lighting, mode switch, ...) | borrowed names |
| `93 e s` | Rapid Shift (Snap Tap): `m` entry e = [this key, partner], s = matrix slot of the partner key | confirmed |
| `92 e x` | Mod-Tap: `m` entry e = [tap action, hold action]; x unknown (04 in sample) | confirmed, x unknown |
| `90`..`95` | DKS / Toggle / Mod-Tap / Snap Tap families | borrowed |

Matrix slot order on the HE80 is the electrical matrix, not the visual layout; the
slot-to-key table is `POS` in `nuphy_cfg.py`. Slots 96..98 hold Mute, Vol-,
Vol+ (knob, order guessed).

## `r` travel record (8 bytes per slot; borrowed, values look right)

```
0      bits 0-4 switch type, bits 5-7 "active" mark (5 = firmware uses this record, 0 = ignored)
1      bits 0-3 trigger (0 normal, 1 rapid, 2 continuous), bits 4-7 Snap Tap priority
2-3    bits 0-8 actuation (value+1)*0.01 mm; bits 9-10 / 11-12 press / release step (0: 10um, 1: 5um, 2: 1um)
4-5    bits 0-8 press sensitivity (value+1)*step, bits 9-15 upper dead zone
6-7    bits 0-8 release sensitivity (value+1)*step, bits 9-15 lower dead zone
```

## `f` settings (64 bytes, partly known)

| byte | meaning | source |
| --- | --- | --- |
| 3 | checksum: sum of bytes 4..61, mod 256 | confirmed on all 8 samples |
| 12 | bits 4-5 = Tick Rate: 0 none, 1 = 30, 2 = 60 (0x01, 0x11, 0x21) | confirmed |
| 14 | key lockouts: bit 0 disable Win, bit 1 disable Alt+Tab, bit 2 disable Alt+F4 | confirmed (cumulative exports 01, 05, 07) |
| 15 | bits 5-7 = Anti-Wobbliness: 0 low, 3 intermediate, 7 high (0x04, 0x64, 0xe4). Bit 1 is set only in `m2_60tick` and `m2_midstabilization`, clear in every other sample. A generated copy of the 60 tick export with the bit cleared imported and re-exported byte-identical, and switching tick rate back to none afterwards changed only byte 12, so NuPhy IO keeps the bit in either state (meaning unknown) | confirmed; bit 1 unknown |
| 16-24 | backlight block: effect, brightness (0..100), speed, direction, colour mode (1 = custom colour), palette, R, G, B. Effect 0 = per-key colours, 9 = Galaxy. Turning Tachyon Mode on set brightness to 0 and changed nothing else in the file | field order borrowed from nuphyctl; effect, brightness and colour confirmed |
| 32-39 | front light block: effect (5 = Comet; UI order Time, Neon, Static, Breathe, Light Spin, Comet), brightness (40 = 40%), speed, colour mode (0 = custom colour, the reverse of the backlight), palette, R, G, B | brightness and colour confirmed against the UI; rest borrowed |
| 40 | 0x28, 0x25, 0x24 across one evening, then 0x64 (100) in a later batch: battery percent | likely |
| 62-63 | 0x0058 in the export made right after recording a macro (= end offset of macro data), 0 otherwise | observed once |

Everything else is unknown; the tool keeps the block as hex and patches only the bytes named above as confirmed or borrowed.

## `h` macros (layout borrowed, confirmed on one macro)

32 little-endian u16 offsets, then 4-byte steps `delay_lo delay_hi flags code`. flags: low
6 bits kind (1 modifier bitmask, 2 HID key usage, 3 mouse button), bit 6 = key down, bit 7 =
last step of the macro. Delay is milliseconds after the step. NuPhy IO packs macros from
byte 64 and points unused macros just past the last step. Sample: macro 1 on Fn+Z typing "foo".

## `d` Dynamic Keystroke (confirmed on one key)

24 bytes per entry: 4 travel points in 0.1 mm (`0a 1e 1e 0a` = 1.0, 3.0, 3.0, 1.0: press,
bottom, release from bottom, release), then 4 x `[3-byte key action, u16 mask]`. In the sample
the four actions A, B, C, D carry masks 0x0001, 0x0008, 0x0040, 0x0200: three bits per travel
point, lowest bit = "tap at this point". The other two bits of each group (presumably hold
across to later points) are not tested yet.

## `r` byte 0 mark: the "active" flag (confirmed on hardware, 2026-12-10)

Bits 5-7 of a record's first byte are 5 (`0xa0`) or 0. The firmware uses a key's
record only when they are 5. Tested on an HE80 (firmware 1.23) by writing records
over USB and pressing the key, all storing 3.00 mm:

| record | result |
|---|---|
| `0a 01 2b 01 ...` (mark 0) | ignored, key actuates at the stock 1.5 mm |
| `aa 01 2b 0b ...` (written by NuPhy IO) | 3 mm |
| `aa 01 2b 01 ...` (mark 5, step bits 0, on a key NuPhy IO had touched) | 3 mm |
| `aa 01 2b 01 ...` (same, on a fresh key NuPhy IO never touched) | 3 mm |

So the step bits do not gate anything, and no NuPhy IO "refresh" is needed. The TOML
shows the mark as `active`; a per-key travel row is active unless it says
`active = false`. Not known: what exactly an inactive key falls back to (only the
actuation point was felt), and why whole exports differ (the first M2 export has all
128 records active with stock values; M2 exports made after importing a file we
generated have none; and in the M1 "VALORANT" export only the Rapid Shift / Mod-Tap
keys and R are active, while other keys hold custom values that are inactive).

## Open questions

- Most earlier open questions are answered by `NUPHYIO_PROTOCOL.md` (from the NuPhy IO web app's code): `f` is a GetFunc reply packet, byte 15 bit 1 is game optimisation and bit 3 key status upload, `p` is the app's keyboard type (11 cable, 18 dongle), `v` the firmware version, Toggle entries are 3 bytes, a Mod-Tap key's third byte is hold time / 10 ms, DKS masks have select / continuous / selectNext bits per segment.
- Still open: whether travel values are `raw` or `raw + 1` units; settings +35..38 and +43..53; main light effect names past 10 on the HE80.
- Knob slot order (slots 96..98).
