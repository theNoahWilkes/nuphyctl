# NuPhy IO mode-config files (HE80)

Work in progress: reverse engineering the JSON "Mode Config" files that
[NuPhy IO](https://drive.nuphy.io) exports and imports, so a keyboard mode can be kept
as readable, diffable TOML under version control. Tested on a NuPhy HE80 only.

```sh
python3 nuphy_cfg.py decode samples/m1_valorant.json > decoded/valorant.toml
# edit the TOML, then
python3 nuphy_cfg.py encode decoded/valorant.toml > valorant.json   # import in NuPhy IO
python3 nuphy_cfg.py roundtrip samples/m1_valorant.json             # decode -> encode is byte-identical
```

Python 3.11+, standard library only. `FORMAT.md` documents the file format and marks
what is confirmed, borrowed and still unknown.

Things the file format allows that NuPhy IO's UI does not offer, confirmed on the
keyboard: a key that sends several modifiers and no key, e.g. a hyper key
(`"CAPS" = "LCTL+LSFT+LALT+LGUI"`, see `samples/m2_unnamed_hyper_caps.json`).

Do not put secrets (passwords in macros, for instance) in a config kept here: this
repository is public.

## Credits

This directory is new work, but it stands on the rest of this repository:

- [fldc/nuphyctl](https://github.com/fldc/nuphyctl) by Fredrik Storm: the original
  `nuphyctl` (MIT), for NuPhy's mechanical boards.
- [yoshintame/nuphyctl](https://github.com/yoshintame/nuphyctl) by yoshintame: the fork
  this repository is forked from, which added Hall-effect support (`src/he/`). The
  meaning of the 3-byte key actions, the keyboard-function codes, the 8-byte travel
  record and the macro region described in `FORMAT.md` come from that work, done on an
  Air60 HE over USB HID. The exported files turn out to carry the same structures.

## Talking to the keyboard directly (experimental)

`he80_dump.py` reads the key matrix, travel table and macros straight off an
HE80 over USB on Linux, and can write them back, using the commands and write
rules that yoshintame/nuphyctl uses on the Air60 HE. Reads are confirmed on an
HE80 with firmware 1.23.

```sh
sudo python3 he80_dump.py                      # firmware and current mode
sudo python3 he80_dump.py compare EXPORT.json  # does the keyboard match an export?
sudo python3 he80_dump.py dump before.json     # save a dump
python3 he80_dump.py diff before.json after.json
sudo python3 he80_dump.py apply MODE.json            # dry run: what would change
sudo python3 he80_dump.py apply MODE.json --write    # back up, write, read back
sudo python3 he80_dump.py restore he80-backup-....json --write
```

`apply` takes a mode file (a NuPhy IO export, or one made by `nuphy_cfg.py
encode`) and touches only that file's mode. It covers keys, travel, macros,
per-key colours, DKS, Mod-Tap, Toggle, the mode name and the settings block
(tick rate, lockouts, lights); `--only settings,colors` limits it. The command
set comes from the NuPhy IO web app, see `NUPHYIO_PROTOCOL.md`. Factory reset,
calibration and the first four bytes of a settings block (byte 0 enters the
firmware loader) are never written.
