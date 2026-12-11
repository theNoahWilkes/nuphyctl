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
