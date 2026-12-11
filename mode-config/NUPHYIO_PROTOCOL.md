# NuPhy IO (drive.nuphy.io) HE protocol: static analysis

Source: https://drive.nuphy.io/ main.89ffadd0.js plus its 31 lazy chunks, fetched 2026-12-11.
The code is obfuscated with javascript-obfuscator (rotated, base64-encoded string arrays); the
string obfuscation was undone offline in pure Python, no JavaScript was run. Offsets below are
character offsets in the deobfuscated main script, unless a chunk file is named.
Nothing was sent to the keyboard while doing this. Items marked "confirmed" elsewhere in
FORMAT.md were additionally checked on an HE80 (firmware 1.23).

## a. Command table (module 99726, `EG` enum, @1989218)

| cmd | name | notes |
|---|---|---|
| 1 | QuickCommStart | sent at connect and at start of import/reset |
| 2 | QuickCommEnd | end of import/reset |
| 3 | GetInfo | |
| 4 | GetBase | also read at addr 128 len 128 = per-key calibration count |
| 5 / 6 | GetFunc / SetFunc | 64-byte settings block per mode ("f") |
| 7 | GetDefaultKeyMatrix | factory keymap |
| 8 / 9 | GetUseKeyMatrix / SetUseKeyMatrix | 512 B per layer, 4 layers per mode |
| 10 / 11 | GetLedDefine / SetLedDefine | per-key colours ("a"), 512 B per mode |
| 12 / 13 | GetMacro / SetMacro | 2048 B per mode |
| 16 / 17 | GetGamepad / SetGamepad | 256 B |
| 160 / 161 | GetKeyRTInfo / SetKeyRTInfo | travel, 1024 B per mode (128 x 8) |
| 162 / 163 | GetDKSInfo / SetDKSInfo | 768 B per mode, 24 B entries |
| 164 / 165 | GetMtKeyInfo / SetMtKeyInfo | 256 B per mode, 6 B entries |
| 166 / 167 | GetTglKeyInfo / SetTglKeyInfo | 128 B per mode, 3 B entries |
| 168 / 169 | StartCalibration / EndCalibration | |
| 170 | GetCalibrationInfo | 512 B = 128 float32 |
| 221 / 222 | LedSyncDownload / LedSyncUpload | 222 reads live colours, 3 x (96 + 48) B |
| 238 | RestoreFactorySettings | |
| 241 / 242 | GetAppDefine / SetAppDefine | mode names etc. |

Size constants (module 70688, @1988452): header 8, chunk 56, layer 512, Mod-Tap 256, Toggle 128,
DKS 768, func 64, RT 1024, macro 2048, LED 512, modes 3, layers 12, mode name 56, reminder
offset 168, auto-select-RT offset 224. Virtual-device sizes (chunk 276.d95728df.chunk.js) match:
LED 1536, macro 6144, RT 3072 (default record `a2 00 95 00 ...`), DKS 3072, Mod-Tap 768,
Toggle 384, calibration 1536, app define 1536, gamepad 256.

## b. Region addressing (all absolute; `addr = mode*size + offset`)

- **Settings f**: GetFunc len 54 at mode*64. The export's `f` is that whole 64-byte reply packet.
  Import writes `f.subarray(16)` to `mode*64 + 8` (so func offsets 0-7 are never written by import).
  Field layout (`dataToConfig`, @1728498): +4 = tickRate<<4 | reportRate, +5 = sleepEnable<<7 | sleepTime,
  +6 = disable Win/AltTab/AltF4/App bits, +7 = speedMode / gameOpt / smartDynCal / debug bits 0-3,
  stabilisation bits 5-7.
  Lights (@1743797): main at +8 (9 B: effect, brightness, |speed-4|, direction, isRGB, palette, R, G, B),
  side/front at +24 (8 B), third light at +35 (8 B). +32 = battery (read), +39-41 extra flags,
  +42 = dongle report rate (1 = 8K, 4 = 1K). Partial edits write only the changed bytes at
  mode*64 + offset.
- **LED a**: SetLedDefine at mode*512 + address of each changed RGB triple.
- **DKS d**: 768*mode + 24*n. **Mod-Tap m**: 256*mode + 6*n. **Toggle t**: 128*mode + 3*n.
  Here "mode" is `floor(layer/4)`.
- **Name n**: SetAppDefine at mode*56, 56 B. Also in the same 241/242 space: 168 = reminder time,
  224 = auto-select-RT (1 B).
- **Key matrix**: 4*mode*512, all 4 layers. On import, entries `f0 ff x` (layer switch) are
  rewritten to `x%4 + 4*mode` (`transformFnKey`, @1784716).
- **No separate commit/save command.** Import (`buildImportSteps`, @1779260) runs:
  QuickCommStart(1) -> LED(11) -> light state(6) -> Mod-Tap(165), Toggle(167), DKS(163) ->
  keymap(9) -> RT(161) -> name(242) -> settings(6) -> macros(13) -> QuickCommEnd(2).
  Whether QuickCommEnd is needed for writes to survive a replug is untested.

## c. Risky commands

- **SetFunc (6) len 1 at addr 0, data `[1]` = enter IAP (the bootloader / firmware loader).**
  This is `enterIap`, @1832236: `createCommand(EG.SetFunc, 1, 0, [1])`, then the app closes the
  device. So byte 0 of the settings block is a command register: never write it. The dongle's
  `bind` (pairing) writes the same command with `[81]`.
- 238 RestoreFactorySettings: sent when all 3 modes are reset.
- 168 / 169 calibration start/end.
- 242 SetAppDefine: harmless in itself (names), but it shares an address space with other settings.
- In bootloader mode the keyboard comes back with a different product id (WH80 upgrader 0x8A04,
  dongle loader 0xFE00).

## d. Travel byte 0 (the "active" bits)

- Decoder `ye` (@1748367 area): `switchType = 31 & b[0]`. Encoder `de`: `b[0] = switchType`
  (bits 5-7 = 0).
- UI per-key edits go through `prepareRTDataWithCheck` (@1802930): `n[0] |= rtCheckFlag << 5`.
  `rtCheckFlag` comes from the device table's `protocol.rtDataCheckFlag`, which defaults to **5**.
  Some boards use 0 on old firmware, e.g. `{max:"205", flag:0}`. The WH80 entry has no override, so 5.
- Import uses `mergeRtData` (@1784902): it keeps the keyboard's switch type unless "switch type"
  is ticked, converts RT precision, caps travel, then writes with plain `de()`, so **bits 5-7
  become 0 and imported per-key travel is ignored by the firmware**.
- Switch types (low 5 bits): 0 White15, 1 White20, 2 MagnetiteJade, 3 JadePro, 4 MagneticCoral,
  5 TTC Magneto, 6 MagnetoPro, 7 MagnetoRGB, 8 Jade Max, 9 Jade Gaming, **10 MagneticJadeDragon**
  (this keyboard), 11 MagneticSilver, 12 XING_LAN, 13 MagnetiteJadeUltra.

## e. Export `p`, `v`, `c` (`buildConfig`, @1775343)

`p` = keyboardType enum as a string: WH80 = 11 (cable), WH80ByDongle = 18. `v` = btoa(firmware
version string) ("123" -> "MTIz"). `c` = btoa(JSON of a SHA-256 for each other field). Import
checks that `p` matches, the checksums, and the firmware version.

## f. WH80 specifics

- USB ids (@194223): keyboard 0x19F5:0xA011, dongle 0x8F01, upgrader 0x8A04, dongle loader 0xFE00.
- Feature block (@200093): mode names Gaming / Windows / Mac, 96 key LEDs + 48 side LEDs, Toggle
  yes, tap-dance no, default matrix layer 0, no protocol override (so `rtCheckFlag` is 5).
- There is no static slot->key table. The app builds it at connect from the **factory key matrix**
  (`createDefaultKeyMatrixPositionMap`, @1822566): each slot's default keycode in
  GetDefaultKeyMatrix layer 0 *is* that slot's identity.

## g. Key actions, tables, colours, settings bits, travel units, macros

"Inference" marks what is not read directly from the app's code.

### g1. Matrix entries [type, code0, code1]

Types: 0x00 NULL, 0x10 Keyboard, 0x20 MouseKey, 0x21 MouseWheel, 0x22 MouseMove, 0x23 MouseXY,
0x30 Consumer, 0x40 System, 0x50 Exe, 0x60 Web, 0x70 Macro, 0x80 KeyboardWheel, 0x90 DKS,
0x91 TGL, 0x92 MT, 0x93 RS, 0x94 SOCD, 0x95 HT, 0xE0 GKey, 0xF0 Function, 0xF1 Gamepad.

- **0x90 DKS**: `[0x90, dksIndex, 0]`. **0x91 Toggle**: `[0x91, tglIndex, 0]`.
- **0x92 Mod-Tap**: `[0x92, mtIndex, holdMs/10]`, hold time 10..1000 ms, default 200
  (`setMTKey` @1856351). So `92 04 04` = entry 4, 40 ms.
- **0x93 Rapid Shift / 0x94 SOCD (Snap Tap)**: `[type, mtIndex, partnerSlot]`; each of the two
  keys has its own entry pointing at the other. They keep their pair in the Mod-Tap table.
- **0x95 HT**: `[0x95, mtIndex, partnerSlot]`.
- **0x70 Macro**: `[0x70, macroId 0..31, loop 0..255]`.
- Index choice: reuse the key's own index, else the first index not used by any of the mode's
  4 layers. Tables are per mode and shared by its 4 layers.
- Keyboard entries: modifier -> `[0x10, mask, 0]` (1 LCTL 2 LSFT 4 LALT 8 LWIN 16 RCTL 32 RSFT
  64 RALT 128 RWIN); otherwise `[(kc>>16)||0x10, kc>>8&255, kc&255]`.

### g2. Table entries

- **Mod-Tap / RS / SOCD / HT**: 32 x 6 B per mode (bytes 192-255 unused): [first key 3 B]
  [second key 3 B]. MT: tap, hold (inference from UI names). RS/SOCD: this key, partner.
  HT: `[own 3 B, HTRt (default 50), partner.code0, partner.code1]`.
- **SOCD priority**: travel byte 1 high nibble: LastWin 0x00, OwnWin 0x10, BondWin 0x20,
  Nature 0x30. Setting one key OwnWin sets its partner BondWin.
- **Toggle**: 32 x 3 B per mode (bytes 96-127 unused): the latched key's entry.
- **DKS**: 32 x 24 B per mode: 4 trigger points in 0.1 mm (Press1, Press2 = bottom, Release1,
  Release2; defaults 1, 3, 3, 1), then per key 3 B entry + 2 B mask. Mask for segment n = 0..3:
  bit 3n "select" (fires at point n+1), bit 3n+1 "continuous" (held to the next point),
  bit 3n+2 "selectNext"; only 10 bits are kept. An empty key is written as 3 zero bytes with
  **no** mask bytes, so a gap shifts the following keys; entries are padded to 24.

### g3. Per-key colours (cmd 10/11)

Indexed by matrix slot: RGB at 3*slot, 384 B used, bytes 384-511 unused. The 48 side LEDs are
not in this table; they follow the front-light effect in the settings block.

### g4. Settings block (offsets from mode*64)

- +0 command register (IAP), +1 mode bits (01/04/08), +2..3 `aa bb`: never written.
- +4 `tickRate<<4 | reportRate` (tick 0 none, 1 = 30, 2 = 60; report rate 1..4, dongle 1 = 8 kHz,
  4 = 1 kHz).
- +5 `sleepEnable<<7 | sleepTime`.
- +6 bit0 disable Win, bit1 Alt-Tab, bit2 Alt-F4, bit3 App key.
- +7 bit0 speedMode, bit1 gameOptimization, bit2 smartDynamicCalibration, bit3 debugMode,
  bits 5-7 stabilisation (0 low, 3 intermediate, 7 high).
  **debugMode is "key status upload"**: the app sets it in all three modes while a page shows
  live key travel (trigger settings, macro recording) and clears it on leaving. Closing the tab
  on such a page leaves it set (seen on this keyboard: +7 went 04 -> 0c).
- Main light +8..16: effect, brightness 0-100, `|speed-4|`, direction, isRGB, palette, R, G, B.
  Effects: 0 Custom (per-key), 1 Spectrum, 2 Staircase, 3 Static, 4 Breathing, 5 Flowers, 6 Wave,
  7 Up-down wave, 8 Fountain, 9 Galaxy, 10 Rotation, then a board-dependent list.
- Front light +24..31: effect, brightness, `|speed-4|`, isRGB, palette, R, G, B.
- +32 battery (read only). +35..38 unknown on the WH80 (`0f 00 01 3c`).
- +39 sleep disabled flag, +40 sleepTime, +41 deepSleepTime. +42 dongle report rate.
  +43..53 `10` filler.

### g5. Travel record

b0 switchType | rtCheckFlag<<5; b1 priority<<4 | triggerType (0 normal, 1 RT, 2 continuous RT);
b2-3 travel (9 bits), b3 bits 1-2 press precision, bits 3-4 release precision
({0: 0.01, 1: 0.005, 2: 0.001, 3: 0.01} mm per unit); b4-5 pressRT (9 bits) | deadZone<<9;
b6-7 releaseRT | deadZone<<9. The app converts with `raw * precision` (no +1); our tools use
`(raw + 1)`. Which the firmware means is not settled (0x95 is 1.49 or 1.50 mm).

### g6. Macros

64 bytes of 32 LE u16 offsets, then 4-byte steps: delay lo, delay hi, flags (low 6 bits kind:
1 modifier with mask, 2 key with HID usage; bit 6 down; bit 7 last), code. Mouse steps are not
supported on the WH80.
