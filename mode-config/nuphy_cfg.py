#!/usr/bin/env python3
"""Decode / encode NuPhy IO "Mode Config" exports (HE boards, tested on HE80/WH80).

    nuphy_cfg.py decode  export.json  > mode.toml
    nuphy_cfg.py encode  mode.toml    > export.json
    nuphy_cfg.py verify  export.json          # check the hash manifest
    nuphy_cfg.py roundtrip export.json        # decode -> encode must be byte-identical

File format (see ../FORMAT.md): a JSON object whose values are base64 blobs.
  c  manifest: base64(JSON {field: sha256(base64 text of that field)})
  n  mode name, 56 bytes NUL padded        p  plain string (meaning unknown)
  v  3 bytes "123" (meaning unknown)       f  64 bytes mode settings / lighting
  k  4 layers x 512 bytes of key actions   r  128 x 8-byte travel records
  a  per-key RGB, 3 bytes per matrix slot  m  6-byte entries used by 0x9x keys
  d  DKS entries, 24 bytes each   t  Toggle entries   h  2048-byte macro region
Understood parts become readable TOML; the rest is kept as hex so nothing is lost.
"""
import base64, hashlib, json, sys, tomllib
from collections import Counter

ORDER = list("cfkrdmtnhpva")
SLOTS, LAYER_BYTES = 128, 512

# ---- names -----------------------------------------------------------------
USAGE = {0x28: "ENT", 0x29: "ESC", 0x2A: "BSPC", 0x2B: "TAB", 0x2C: "SPC", 0x2D: "MINS",
         0x2E: "EQL", 0x2F: "LBRC", 0x30: "RBRC", 0x31: "BSLS", 0x33: "SCLN", 0x34: "QUOT",
         0x35: "GRV", 0x36: "COMM", 0x37: "DOT", 0x38: "SLSH", 0x39: "CAPS", 0x46: "PSCR",
         0x47: "SCRL", 0x48: "PAUS", 0x49: "INS", 0x4A: "HOME", 0x4B: "PGUP", 0x4C: "DEL",
         0x4D: "END", 0x4E: "PGDN", 0x4F: "RGHT", 0x50: "LEFT", 0x51: "DOWN", 0x52: "UP",
         0x65: "MENU"}
USAGE.update({4 + i: c for i, c in enumerate("ABCDEFGHIJKLMNOPQRSTUVWXYZ")})
USAGE.update({0x1E + i: c for i, c in enumerate("1234567890")})
USAGE.update({0x3A + i: f"F{i+1}" for i in range(12)})
USAGE.update({0x68 + i: f"F{i+13}" for i in range(12)})
MODS = ["LCTL", "LSFT", "LALT", "LGUI", "RCTL", "RSFT", "RALT", "RGUI"]
CONSUMER = {0xCD: "MPLY", 0xB5: "MNXT", 0xB6: "MPRV", 0xB7: "MSTP", 0xE2: "MUTE", 0xE9: "VOLU",
            0xEA: "VOLD", 0x6F: "BRIU", 0x70: "BRID", 0x192: "CALC", 0x18A: "MAIL"}
# f0 <code> 00 keyboard functions (names from yoshintame/nuphyctl, checked on an Air60 HE)
FUNC = {0x01: "KBD_LOCK", 0x02: "WIN_LOCK", 0x04: "WIN_MODE", 0x05: "MAC_MODE", 0x06: "WIN_MAC",
        0x07: "FIRMWARE_LOADER", 0x08: "FACTORY_RESET", 0x10: "SIDE_BRIGHTER", 0x11: "SIDE_DIMMER",
        0x12: "SIDE_SLOWER", 0x13: "SIDE_FASTER", 0x15: "SIDE_COLOR", 0x16: "SIDE_EFFECT",
        0x2E: "LIGHT_NEXT", 0x2F: "LIGHT_PREV", 0x30: "LIGHT_TOGGLE", 0x32: "LIGHT_BRIGHTER",
        0x33: "LIGHT_DIMMER", 0x34: "LIGHT_LOOP", 0x35: "LIGHT_OFF", 0x36: "LIGHT_FASTER",
        0x37: "LIGHT_SLOWER", 0x39: "LIGHT_LEFT", 0x3A: "LIGHT_RIGHT", 0x3C: "COLOR_NEXT",
        0x3D: "COLOR_PREV", 0x3E: "COLOR_LOOP", 0x51: "MAC_SEARCH", 0x52: "SLEEP",
        0x53: "SCREENSHOT_AREA", 0x54: "SCREENSHOT", 0xFA: "MODE1", 0xFB: "MODE2", 0xFC: "MODE3",
        0xFE: "LAYER_SWITCH"}
R_USAGE = {v: k for k, v in USAGE.items()}
R_CONS = {v: k for k, v in CONSUMER.items()}
R_FUNC = {v: k for k, v in FUNC.items()}
MACRO_MODE = {1: "", 0: ", hold", 0xFF: ", toggle"}

# HE80 matrix slot -> physical key. Derived from the base layer of the exports;
# entries marked ? are guesses until confirmed on the keyboard.
POS = {0: "M", 1: "LSFT", 2: "K", 3: "CAPS", 4: "I", 5: "TAB", 6: "8", 7: "GRV", 8: "F8", 9: "ESC",
       10: "LCTL", 12: "COMM", 14: "L", 15: "A", 16: "O", 17: "Q", 18: "9", 19: "1", 20: "F9",
       21: "F1", 22: "LGUI", 24: "DOT", 25: "Z", 26: "SCLN", 27: "S", 28: "P", 29: "W", 30: "0",
       31: "2", 32: "F10", 33: "F2", 34: "LALT", 36: "SLSH", 37: "X", 38: "QUOT", 39: "D",
       40: "LBRC", 41: "E", 42: "MINS", 43: "3", 44: "F11", 45: "F3", 46: "SPC", 48: "RSFT",
       49: "C", 50: "ENT", 51: "F", 52: "RBRC", 53: "R", 54: "EQL", 55: "4", 56: "F12", 57: "F4",
       58: "RALT", 60: "UP", 61: "V", 62: "PSCR", 63: "G", 64: "BSLS", 65: "T", 66: "BSPC",
       67: "5", 69: "F5", 70: "FN", 72: "DOWN", 73: "B", 74: "DEL", 75: "H", 76: "END", 77: "Y",
       78: "HOME", 79: "6", 81: "F6", 82: "RCTL", 84: "RGHT", 85: "N", 87: "J", 88: "PGDN",
       89: "U", 90: "PGUP", 91: "7", 93: "F7", 94: "LEFT", 96: "KNOB_PRESS?", 97: "KNOB_CCW?",
       98: "KNOB_CW?"}
def pos(slot): return POS.get(slot, f"slot{slot}")
R_POS = {v: k for k, v in POS.items()}
def slot_of(name): return R_POS[name] if name in R_POS else int(name.removeprefix("slot"))

# ---- key actions: 3 bytes [kind, a, b] --------------------------------------
def action_name(e: bytes) -> str:
    kind, a, b = e
    if e == b"\0\0\0": return "NO"
    if kind == 0x10 and (a or b) and (b == 0 or b in USAGE):
        return "+".join([MODS[i] for i in range(8) if a >> i & 1] + ([USAGE[b]] if b else []))
    if kind == 0x30 and (a | b << 8) in CONSUMER: return CONSUMER[a | b << 8]
    if kind == 0x70 and b in MACRO_MODE: return f"MACRO({a + 1}{MACRO_MODE[b]})"
    if kind == 0xF0 and a == 0xFF: return f"FN({b})"          # momentary layer, absolute number
    if kind == 0xF0 and b == 0 and a in FUNC: return FUNC[a]
    if kind == 0x93: return f"RAPIDSHIFT(entry={a}, partner={pos(b)})"   # NuPhy IO "Rapid Shift"; see [linked]
    if kind == 0x94: return f"SOCD(entry={a}, partner={pos(b)})"         # Snap Tap; [linked] entry is [this, partner]
    if kind == 0x90: return f"DKS(entry={a})" if not b else f"DKS(entry={a}, arg={b})"         # see [dks]
    if kind == 0x91: return f"TOGGLE(entry={a})" if not b else f"TOGGLE(entry={a}, arg={b})"   # see [toggle]
    if kind == 0x92: return f"MODTAP(entry={a}, hold_ms={b * 10})"       # [linked] entry is [tap, hold]
    return "0x" + e.hex()

def action_bytes(s: str) -> bytes:
    s = s.strip()
    if s == "NO": return b"\0\0\0"
    if s.startswith("0x"): return bytes.fromhex(s[2:])
    if s.startswith("FN("): return bytes([0xF0, 0xFF, int(s[3:-1])])
    if s.startswith("MACRO("):
        n, _, mode = s[6:-1].partition(",")
        return bytes([0x70, int(n) - 1, {"": 1, "hold": 0, "toggle": 0xFF}[mode.strip()]])
    if s.startswith("RAPIDSHIFT("):
        kv = dict(p.strip().split("=") for p in s[11:-1].split(","))
        return bytes([0x93, int(kv["entry"]), slot_of(kv["partner"])])
    if s.startswith("SOCD("):
        kv = dict(p.strip().split("=") for p in s[5:-1].split(","))
        return bytes([0x94, int(kv["entry"]), slot_of(kv["partner"])])
    if s.startswith("DKS("):
        kv = dict(p.strip().split("=") for p in s[4:-1].split(","))
        return bytes([0x90, int(kv["entry"]), int(kv.get("arg", 0))])
    if s.startswith("TOGGLE("):
        kv = dict(p.strip().split("=") for p in s[7:-1].split(","))
        return bytes([0x91, int(kv["entry"]), int(kv.get("arg", 0))])
    if s.startswith("MODTAP("):
        kv = dict(p.strip().split("=") for p in s[7:-1].split(","))
        if "hold_ms" in kv:                   # 10..1000 ms in steps of 10; NuPhy IO's default is 200
            ms = int(kv["hold_ms"]); assert 10 <= ms <= 1000 and ms % 10 == 0, "hold_ms: 10..1000, multiple of 10"
            return bytes([0x92, int(kv["entry"]), ms // 10])
        return bytes([0x92, int(kv["entry"]), int(kv["arg"])])
    if s in R_CONS: return bytes([0x30, R_CONS[s] & 0xFF, R_CONS[s] >> 8])
    if s in R_FUNC: return bytes([0xF0, R_FUNC[s], 0])
    mods = usage = 0
    for part in s.split("+"):
        if part in MODS: mods |= 1 << MODS.index(part)
        else: usage = R_USAGE[part]
    return bytes([0x10, mods, usage])

# ---- travel: 8 bytes per slot -----------------------------------------------
TRIG = {0: "normal", 1: "rapid", 2: "continuous"}
STEP = {0: 10, 1: 5, 2: 1, 3: 10}          # micrometres per unit of RT sensitivity
def travel_dec(r: bytes) -> dict:
    w2, w4, w6 = (int.from_bytes(r[i:i + 2], "little") for i in (2, 4, 6))
    ps, rs = w2 >> 9 & 3, w2 >> 11 & 3
    d = {"trigger": TRIG.get(r[1] & 15, r[1] & 15),
         "actuation": ((w2 & 511) + 1) / 100,
         "press": round(((w4 & 511) + 1) * STEP[ps] / 1000, 3),
         "release": round(((w6 & 511) + 1) * STEP[rs] / 1000, 3),
         "upper_deadzone": (w4 >> 9) and ((w4 >> 9) + 1) / 100,
         "lower_deadzone": (w6 >> 9) and ((w6 >> 9) + 1) / 100,
         # active: bits 5-7 of byte 0. The firmware uses a record's values only when they
         # hold 5 (true); with 0 (false) the key behaves as stock, whatever the record says.
         # switch: bits 0-4 of byte 0. snap_prio and steps (byte 3 bits 1-7) kept verbatim.
         "active": {5: True, 0: False}.get(r[0] >> 5, r[0] >> 5), "switch": r[0] & 31,
         "snap_prio": r[1] >> 4, "steps": w2 >> 9}
    return d

def travel_b0(d: dict) -> int:
    if "b0" in d: return d["b0"]                      # files written before `active` existed
    a = d["active"]
    return d["switch"] | (5 if a is True else 0 if a is False else a) << 5

def travel_enc(d: dict) -> bytes:
    trig = {v: k for k, v in TRIG.items()}.get(d["trigger"], d["trigger"])
    ps, rs = d["steps"] & 3, d["steps"] >> 2 & 3
    dz = lambda mm: 0 if not mm else round(mm * 100) - 1
    w2 = (round(d["actuation"] * 100) - 1) | d["steps"] << 9
    w4 = (round(d["press"] * 1000 / STEP[ps]) - 1) | dz(d["upper_deadzone"]) << 9
    w6 = (round(d["release"] * 1000 / STEP[rs]) - 1) | dz(d["lower_deadzone"]) << 9
    return bytes([travel_b0(d), d["snap_prio"] << 4 | trig]) + b"".join(w.to_bytes(2, "little") for w in (w2, w4, w6))

# ---- settings block f (64 bytes): only a few bytes understood -----------------
def f_sum(f: bytes) -> int: return sum(f[4:62]) & 0xFF      # byte 3 = sum of bytes 4..61
# light blocks inside f: field -> offset; colour is 3 bytes RGB
BACK = {"effect": 16, "brightness": 17, "speed": 18, "direction": 19, "color_mode": 20, "palette": 21, "color": 22}
FRONT = {"effect": 32, "brightness": 33, "speed": 34, "color_mode": 35, "palette": 36, "color": 37}
def light_lines(f, spec):
    return [f'{k} = {q("#" + f[o:o + 3].hex())}' if k == "color" else f"{k} = {f[o]}" for k, o in spec.items()]
def light_patch(f, spec, tbl):
    for k, o in spec.items():
        if k == "color": f[o:o + 3] = bytes.fromhex(tbl[k][1:])
        else: f[o] = tbl[k]
TICK = {0: 0, 1: 30, 2: 60}                                 # byte 12 bits 4-5
STAB = {0: "low", 3: "intermediate", 7: "high"}             # byte 15 bits 5-7
DISABLE = ["win", "alt_tab", "alt_f4", "app"]               # byte 14 bits 0, 1, 2, 3
# byte 15 bits 0-3. key_status_upload is the app's "debug mode": it makes the keyboard stream
# live key travel, and NuPhy IO leaves it on if its tab is closed on the travel page.
FLAGS = ["speed_mode", "game_optimization", "smart_calibration", "key_status_upload"]

# ---- macros (h): 32 u16 offsets, then 4-byte steps [delay_lo, delay_hi, flags, code]
M_COUNT, M_HDR = 32, 64
def step_name(st: bytes) -> str:
    delay, flags, code = st[0] | st[1] << 8, st[2], st[3]
    kind = flags & 0x3F
    if kind == 2 and code in USAGE: key = USAGE[code]
    elif kind == 1 and bin(code).count("1") == 1: key = MODS[code.bit_length() - 1]
    else: key = f"CODE({kind},{code})"
    return f"{key} {'down' if flags & 0x40 else 'up'} {delay}"
def step_bytes(s: str, last: bool) -> bytes:
    key, way, delay = s.split()
    if key.startswith("CODE("): kind, code = (int(x) for x in key[5:-1].split(","))
    elif key in MODS: kind, code = 1, 1 << MODS.index(key)
    else: kind, code = 2, R_USAGE[key]
    return int(delay).to_bytes(2, "little") + bytes([kind | (0x40 if way == "down" else 0) | (0x80 if last else 0), code])
def macros_dec(h: bytes):
    """{number: [steps]} with 1-based numbers, or None when the region is not in the layout we write"""
    offs = [int.from_bytes(h[i * 2:i * 2 + 2], "little") for i in range(M_COUNT)]
    out, end = {}, max(offs)
    for i, o in enumerate(offs):
        if o == end or o < M_HDR: continue
        steps = []
        while o + 4 <= len(h):
            st = h[o:o + 4]; steps.append(step_name(st)); o += 4
            if st[2] & 0x80: break
        out[str(i + 1)] = steps
    return out if out and macros_enc(out) == h else None
def macros_enc(macros: dict) -> bytes:
    body, offs = b"", {}
    for n in sorted(macros, key=int):
        offs[int(n) - 1] = M_HDR + len(body)
        steps = macros[n]
        body += b"".join(step_bytes(st, i == len(steps) - 1) for i, st in enumerate(steps))
    end = M_HDR + len(body)                       # unused macros point just past the data
    hdr = b"".join(offs.get(i, end).to_bytes(2, "little") for i in range(M_COUNT))
    return (hdr + body).ljust(2048, b"\0")

# ---- DKS (d): 24-byte entries: 4 travel points, then 4 x [3-byte action, u16 phase mask]
DKS_LEN = 24
def dks_dec(e: bytes) -> dict:
    return {"points": list(e[:4]),
            "keys": [[action_name(e[4 + i * 5:7 + i * 5]), int.from_bytes(e[7 + i * 5:9 + i * 5], "little")] for i in range(4)]}
def dks_enc(d: dict) -> bytes:
    return bytes(d["points"]) + b"".join(action_bytes(a) + m.to_bytes(2, "little") for a, m in d["keys"])

# ---- TOML helpers -------------------------------------------------------------
def q(s): return json.dumps(s)
def tv(v): return q(v) if isinstance(v, str) else str(v).lower() if isinstance(v, bool) else v
def inline(d): return "{ " + ", ".join(f"{k} = {tv(v)}" for k, v in d.items()) + " }"
def rle_hex(b: bytes) -> str:
    """hex, with long single-byte runs as `xx*count` so zero tables stay short"""
    out, i = [], 0
    while i < len(b):
        j = i
        while j < len(b) and b[j] == b[i]: j += 1
        if j - i >= 8: out.append(f"{b[i]:02x}*{j - i}"); i = j
        else: out.append(f"{b[i]:02x}"); i += 1
    return " ".join(out)
def un_rle(s: str) -> bytes:
    out = bytearray()
    for tok in s.split():
        h, _, n = tok.partition("*")
        out += bytes.fromhex(h) * int(n or 1)
    return bytes(out)

# ---- decode ---------------------------------------------------------------------
def load(path):
    doc = json.load(open(path))
    raw = {k: (v if k == "p" else base64.b64decode(v)) for k, v in doc.items()}
    return doc, raw

def decode(path) -> str:
    doc, raw = load(path)
    assert list(doc) == ORDER, f"unexpected fields {list(doc)}"
    L = ["# NuPhy mode config, decoded by nuphy_cfg.py. Hex values are parts not understood yet.",
         f"name = {q(raw['n'].rstrip(b'\0').decode())}",
         f"p = {q(raw['p'])}", f"v = {q(raw['v'].decode())}", "",
         "# Lighting and mode settings: these override bytes of settings.raw; its checksum is recomputed",
         "[backlight]   # effect 0 = per-key colours ([colors]), 9 = Galaxy, ...",
         *light_lines(raw["f"], BACK), "",
         "[frontlight]   # effect 0 Time, 1 Neon, 2 Static, 3 Breathe, 4 Light Spin, 5 Comet",
         *light_lines(raw["f"], FRONT), "",
         "[settings]",
         f"tick_rate = {TICK.get(raw['f'][12] >> 4 & 3, raw['f'][12] >> 4 & 3)}   # 0 (none), 30 or 60",
         f"stabilization = {json.dumps(STAB.get(raw['f'][15] >> 5, raw['f'][15] >> 5))}   # anti-wobble: low, intermediate, high",
         f"disable = {json.dumps([n for i, n in enumerate(DISABLE) if raw['f'][14] >> i & 1])}   # any of {DISABLE}",
         f"flags = {json.dumps([n for i, n in enumerate(FLAGS) if raw['f'][15] >> i & 1])}   # any of {FLAGS}",
         f"raw = {q(raw['f'].hex(' '))}", "",
         "# Toggle keys, used by TOGGLE(entry=n): the action that is latched (32 entries of 3 bytes)", "[toggle]"]
    tt = raw["t"]
    L += [f"{i} = {q(action_name(tt[i * 3:i * 3 + 3]))}" for i in range(42) if any(tt[i * 3:i * 3 + 3])]
    if any(tt[126:]): L.append(f"_tail = {q(tt[126:].hex())}")
    L += ["", "[raw]"]
    assert raw["f"][3] == f_sum(raw["f"]), "settings checksum rule does not hold for this file"
    mac = macros_dec(raw["h"])
    if mac is None: L.append(f"h = {q(rle_hex(raw['h']))}")
    else:
        L += ["", "[macros]   # steps: KEY down|up delay_ms. Bind with MACRO(n)"]
        L += [f"{n} = [{', '.join(q(st) for st in steps)}]" for n, steps in mac.items()]
    d = raw["d"]
    L += ["", "# Dynamic Keystroke entries, used by DKS(entry=n) keys. points: 4 travel points in 0.1 mm",
          "# (press, bottom, release from bottom, release). keys: [action, phase mask], mask bit 0 = fires at",
          "# point 1, bit 3 = point 2, bit 6 = point 3, bit 9 = point 4 (other bits not understood yet)", "[dks]"]
    for i in range(len(d) // DKS_LEN):
        e = d[i * DKS_LEN:(i + 1) * DKS_LEN]
        if any(e): L.append(f"{i} = {{ points = {list(e[:4])}, keys = {json.dumps(dks_dec(e)['keys'])} }}")
    L += ["", "# 6-byte entries (two key actions) used by MODTAP [tap, hold] and RAPIDSHIFT [this key, partner] keys",
          "[linked]"]
    m = raw["m"]
    for i in range(len(m) // 6):
        e = m[i * 6:i * 6 + 6]
        if any(e): L.append(f"{i} = [{q(action_name(e[:3]))}, {q(action_name(e[3:]))}]")
    L.append(f"tail = {q(m[len(m) // 6 * 6:].hex())}")
    k = raw["k"]
    for layer in range(len(k) // LAYER_BYTES):
        blk = k[layer * LAYER_BYTES:(layer + 1) * LAYER_BYTES]
        ents = [blk[i * 3:i * 3 + 3] for i in range(SLOTS)]
        n = SLOTS                      # trailing slots the app pads with a filler value
        while n and ents[n - 1] == ents[-1]: n -= 1
        L += ["", f"[layer{layer}]   # 0 = base, 1 = Fn, 2..3 = further Fn layers",
              f"_fill = [{n}, {q(ents[-1].hex())}]   # slots from this one on hold this filler",
              f"_tail = {q(rle_hex(blk[SLOTS * 3:]))}"]
        for i, e in enumerate(ents[:n]):
            if e != b"\0\0\0": L.append(f"{q(pos(i))} = {q(action_name(e))}")
    recs = [raw["r"][i * 8:i * 8 + 8] for i in range(SLOTS)]
    common = Counter(recs).most_common(1)[0][0]
    base = travel_dec(common)
    L += ["", "[travel]   # millimetres; \"*\" is the default, other rows list only what differs from it.",
          "# A row for a key is active unless it says active = false: the keyboard ignores inactive rows.",
          f'"*" = {inline(base)}']
    for i, r in enumerate(recs):
        if r != common:
            d = travel_dec(r)
            row = {k: v for k, v in d.items() if v != base[k] and k != "active"}
            if d["active"] is not True: row["active"] = d["active"]
            L.append(f"{q(pos(i))} = {inline(row)}")
    a = raw["a"]
    cols = [a[i * 3:i * 3 + 3] for i in range(SLOTS)]
    ccommon = Counter(cols).most_common(1)[0][0]
    L += ["", "[colors]   # per-key RGB", f'"*" = {q("#" + ccommon.hex())}',
          f"_tail = {q(rle_hex(a[SLOTS * 3:]))}"]
    for i, c in enumerate(cols):
        if c != ccommon: L.append(f"{q(pos(i))} = {q('#' + c.hex())}")
    return "\n".join(L) + "\n"

# ---- encode ---------------------------------------------------------------------
def encode(text: str) -> str:
    t = tomllib.loads(text)
    raw = {"n": t["name"].encode().ljust(56, b"\0"), "p": t["p"], "v": t["v"].encode(),
           }
    tb = bytearray(128)
    for key, val in t.get("toggle", {}).items():
        if key == "_tail": tb[126:] = bytes.fromhex(val)
        elif isinstance(val, list): tb[int(key) * 4:int(key) * 4 + 4] = action_bytes(val[0]) + bytes([val[1]])   # old files
        else: tb[int(key) * 3:int(key) * 3 + 3] = action_bytes(val)
    raw["t"] = bytes(tb)
    f = bytearray(bytes.fromhex(t["settings"]["raw"]))
    light_patch(f, BACK, t["backlight"]); light_patch(f, FRONT, t["frontlight"])
    st = t["settings"]; inv = lambda d, v: {b: a for a, b in d.items()}.get(v, v)
    f[12] = (f[12] & ~0x30) | inv(TICK, st["tick_rate"]) << 4
    f[15] = (f[15] & 0x1F) | inv(STAB, st["stabilization"]) << 5
    f[14] = (f[14] & ~15) | sum(1 << DISABLE.index(n) for n in t["settings"]["disable"])
    if "flags" in st: f[15] = (f[15] & ~15) | sum(1 << FLAGS.index(n) for n in st["flags"])
    f[3] = f_sum(f); raw["f"] = bytes(f)
    raw["h"] = macros_enc(t["macros"]) if "macros" in t else un_rle(t["raw"]["h"])
    d = bytearray(768)
    for key, val in t.get("dks", {}).items(): d[int(key) * DKS_LEN:(int(key) + 1) * DKS_LEN] = dks_enc(val)
    raw["d"] = bytes(d)
    m = bytearray(256)
    for key, val in t["linked"].items():
        if key != "tail": m[int(key) * 6:int(key) * 6 + 6] = action_bytes(val[0]) + action_bytes(val[1])
    m[252:] = bytes.fromhex(t["linked"]["tail"])
    raw["m"] = bytes(m)
    kb = bytearray()
    for layer in range(4):
        tbl = t[f"layer{layer}"]; blk = bytearray(SLOTS * 3)
        n, fill = tbl["_fill"]; blk[n * 3:] = bytes.fromhex(fill) * (SLOTS - n)
        for key, val in tbl.items():
            if key[0] != "_": s = slot_of(key); blk[s * 3:s * 3 + 3] = action_bytes(val)
        kb += blk + un_rle(tbl["_tail"])
    raw["k"] = bytes(kb)
    tr = t["travel"]; rb = bytearray(travel_enc(tr["*"]) * SLOTS)
    for key, val in tr.items():
        if key != "*":
            row = {**tr["*"], **val}
            if "active" not in val and "b0" not in row: row["active"] = True
            s = slot_of(key); rb[s * 8:s * 8 + 8] = travel_enc(row)
    raw["r"] = bytes(rb)
    co = t["colors"]; ab = bytearray(bytes.fromhex(co["*"][1:]) * SLOTS)
    for key, val in co.items():
        if key not in ("*", "_tail"): s = slot_of(key); ab[s * 3:s * 3 + 3] = bytes.fromhex(val[1:])
    raw["a"] = bytes(ab) + un_rle(co["_tail"])
    out = {k: (raw[k] if k == "p" else base64.b64encode(raw[k]).decode()) for k in ORDER[1:]}
    manifest = {k: hashlib.sha256(v.encode()).hexdigest() for k, v in out.items()}
    c = base64.b64encode(json.dumps(manifest, separators=(",", ":")).encode()).decode()
    return json.dumps({"c": c, **out}, indent=2)

def verify(path) -> bool:
    doc, _ = load(path)
    manifest = json.loads(base64.b64decode(doc["c"]))
    bad = [k for k, h in manifest.items() if hashlib.sha256(doc[k].encode()).hexdigest() != h]
    print("manifest ok" if not bad else f"hash mismatch: {bad}")
    return not bad

def main():
    cmd, path = sys.argv[1], sys.argv[2]
    if cmd == "decode": sys.stdout.write(decode(path))
    elif cmd == "encode": sys.stdout.write(encode(open(path).read()))
    elif cmd == "verify": sys.exit(0 if verify(path) else 1)
    elif cmd == "roundtrip":
        same = json.loads(encode(decode(path))) == json.load(open(path))
        text_same = encode(decode(path)) == open(path).read()
        print(f"fields identical: {same}; file bytes identical: {text_same}")
        sys.exit(0 if same else 1)
    else: sys.exit(__doc__)

if __name__ == "__main__":
    main()
