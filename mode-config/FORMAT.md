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
| `f` | 64 | mode settings and lighting (mostly unknown, see below) |
| `k` | 2048 | key actions: 4 layers x 512 bytes |
| `r` | 1024 | per-key travel: 128 records x 8 bytes |
| `a` | 512 | per-key RGB: 3 bytes per matrix slot (slots 0..95 used) |
| `m` | 256 | 6-byte entries (two key actions) used by Snap Tap / `0x92` keys |
| `d` | 768 | all zero in samples (unknown, probably DKS table) |
| `t` | 128 | all zero in samples (unknown) |
| `h` | 2048 | all zero in samples; size matches nuphyctl's macro region |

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
| `70 n r` | macro n (0-based), r: 01 once, 00 while held, ff toggle | borrowed |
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
0      bits 0-4 switch type, bits 5-7 a mark
1      bits 0-3 trigger (0 normal, 1 rapid, 2 continuous), bits 4-7 Snap Tap priority
2-3    bits 0-8 actuation (value+1)*0.01 mm; bits 9-10 / 11-12 press / release step (0: 10um, 1: 5um, 2: 1um)
4-5    bits 0-8 press sensitivity (value+1)*step, bits 9-15 upper dead zone
6-7    bits 0-8 release sensitivity (value+1)*step, bits 9-15 lower dead zone
```

## `f` settings (unknown, 64 bytes)

Bytes that differ between the samples: 3-5, 9, 18, 22-25, 35, 37-39. Bytes 37-39 look
like an RGB colour (`0095ff` vs `ff002f`), 22-24 too (`22caff` vs `00fffe`).

## Open questions

- `f` field layout; `p`, `v`; `d`, `t`, `h` when non-empty; third byte of Mod-Tap keys.
- Knob slot order. (Slot 3 is Caps Lock, slot 62 the bottom-left key of the 2x3 nav block: confirmed by N.)
- Whether NuPhy IO accepts an import we generated (the manifest suggests it checks hashes).
