#!/usr/bin/env python3
"""Talk to a NuPhy HE80 over USB (Linux hidraw): dump its memory, apply a mode file.

    he80_dump.py                       find the keyboard, print firmware and mode
    he80_dump.py dump OUT.json         read everything, all 3 modes
    he80_dump.py compare EXPORT.json   read everything and compare with a NuPhy IO export
    he80_dump.py diff A.json B.json    offline: what changed between two dumps
    he80_dump.py pull m2 OUT           read one mode (m1, m2 or m3) off the keyboard into a
                                       mode file: OUT.json (NuPhy IO format) or OUT.toml
    he80_dump.py apply MODE            show what would change to make the keyboard hold
                                       this mode file (dry run); MODE is a NuPhy IO export
                                       or a nuphy_cfg.py TOML
    he80_dump.py apply MODE --write    ... and write it
    he80_dump.py restore BACKUP.json [--write]   put a dump or backup back (all 3 modes)

Options: --pid 0xa011 (default, HE80 by cable), --hidraw /dev/hidrawN,
         --only a,b  limit apply/restore to these regions (names as in REGIONS).

Regions: key matrix, travel, macros, per-key colours, DKS, Mod-Tap, Toggle, mode
name and the settings block (tick rate, lockouts, lights). Command numbers and
layouts are those of the NuPhy IO web app (see NUPHYIO_PROTOCOL.md); the write
rules follow yoshintame/nuphyctl (src/he/, MIT). Before any write the whole state
is saved to he80-backup-<time>.json; only entries that differ are sent; afterwards
everything is read back and compared.

Never sent, whatever asks: factory reset (238), calibration (168/169), and any
settings write that touches bytes 0-3 of a mode's block: one byte written at
offset 0 is how the app enters the firmware loader.
Standard library only. Needs read/write access to the hidraw node.
"""
import base64, glob, json, os, select, sys, time

VID, DEFAULT_PID = 0x19F5, 0xA011
CHUNK, REPORT = 56, 64
GET_INFO, GET_BASE, GET_FACTORY = 3, 4, 7
SET_FUNC, SET_APP = 6, 242


def R(get, set, size, field, unit, writable=None, step=None, skip=0, seg=None):
    """size: bytes kept per mode; step: address stride per mode; field/skip: where the bytes
    sit in an export; unit: entry size; writable: byte ranges of a segment that may be
    written; seg: entries and packets never cross a multiple of this."""
    return dict(get=get, set=set, size=size, field=field, unit=unit, step=step or size, skip=skip,
                seg=seg or size, writable=writable or [(0, seg or size)])


# In the order they are written (the app's import order, lights and tables before keys).
REGIONS = {
    "colors":   R(10, 11, 512, "a", 3, [(0, 510)]),
    "modtap":   R(164, 165, 256, "m", 6, [(0, 252)]),
    "toggle":   R(166, 167, 128, "t", 3, [(0, 126)]),
    "dks":      R(162, 163, 768, "d", 24),
    "matrix":   R(8, 9, 2048, "k", 3, [(0, 384)], seg=512),      # 128 key slots per layer
    "travel":   R(160, 161, 1024, "r", 8),
    "name":     R(241, SET_APP, 56, "n", 56),
    # The export's `f` is a whole reply packet: 8 header bytes, then 54 bytes of the block.
    # Offsets 0-3 are never written (0 is a command register), 32 is the battery level.
    "settings": R(5, SET_FUNC, 54, "f", 1, [(4, 32), (33, 54)], step=64, skip=8),
    "macros":   R(12, 13, 2048, "h", 4),
}
READ_CMDS = {GET_INFO, GET_BASE, GET_FACTORY} | {r["get"] for r in REGIONS.values()}
WRITE_CMDS = {r["set"] for r in REGIONS.values()}
WRITE_PID = 0xA011
WRITE_FIRMWARE = range(110, 140)        # the range nuphyctl checked its writes against


def packet(cmd, addr, length, data=b""):
    if not (cmd in READ_CMDS and not data) and not (cmd in WRITE_CMDS and data):
        raise SystemExit(f"refusing to send command {cmd}: not a known read or write")
    if length > CHUNK or len(data) > CHUNK or (data and len(data) != length):
        raise SystemExit("bad packet length")
    # Last line of defence, independent of any planning code above it.
    if cmd == SET_FUNC and not (addr < 192 and 4 <= addr % 64 and addr % 64 + length <= 54):
        raise SystemExit(f"refusing settings write at {addr} (+{length}): outside offsets 4..53 of a mode")
    if cmd == SET_APP and addr + length > 168:
        raise SystemExit(f"refusing app-define write at {addr} (+{length}): only the mode names")
    p = bytearray(REPORT)
    p[0], p[1], p[4], p[5], p[6] = 0x55, cmd, length, addr & 0xFF, addr >> 8
    p[8:8 + len(data)] = data
    p[3] = sum(p[4:]) & 0xFF
    return bytes(p)


def frozen(action):
    """Firmware loader and factory reset keys: never written, never replaced."""
    return action[0] == 0xF0 and action[1] in (0x07, 0x08)


def is_writable(r, off):
    """off: offset inside one mode's bytes of the region."""
    within = off % r["seg"]
    return any(a <= within < b for a, b in r["writable"])


def keep_unwritable(name, want_hex, current_hex):
    """`want` with every byte this tool never writes taken from the keyboard."""
    r = REGIONS[name]
    w, c = bytearray.fromhex(want_hex), bytes.fromhex(current_hex)
    for i in range(len(w)):
        if not is_writable(r, i % r["size"]):
            w[i] = c[i]
    return w.hex()


def plan_writes(current, want, only=None):
    """(problems, notes, writes). writes = [(region, address, bytes)], entries that differ only."""
    problems, notes, writes = [], [], []
    for name, r in REGIONS.items():
        if name not in want or name not in current or (only and name not in only):
            continue
        cur, new = bytes.fromhex(current[name]), bytes.fromhex(want[name])
        assert len(cur) == len(new) == r["size"] * 3, name
        unit, limit = r["unit"], CHUNK // r["unit"] * r["unit"]
        for mode in range(3):
            base, count, last = mode * r["size"], 0, None
            # Entries are aligned to their segment (a 512-byte layer is not a multiple of 3);
            # bytes left over at a segment's end are compared one by one and never written.
            offsets = [(o, unit) for s0 in range(0, r["size"], r["seg"])
                       for o in range(s0, s0 + r["seg"] - unit + 1, unit)]
            offsets += [(o, 1) for s0 in range(0, r["size"], r["seg"])
                        for o in range(s0 + r["seg"] // unit * unit, s0 + r["seg"])]
            for off, n in sorted(offsets):
                a, b = cur[base + off:base + off + n], new[base + off:base + off + n]
                if a == b:
                    continue
                if n != unit or not all(is_writable(r, off + i) for i in range(unit)):
                    problems.append(f"{name} M{mode + 1} offset {off}: {a.hex(' ')} -> {b.hex(' ')}"
                                    " is outside what this tool writes")
                    continue
                if name == "matrix":
                    where = f"M{mode + 1} layer {off // 512} slot {off % 512 // 3}"
                    if frozen(a) or frozen(b):
                        problems.append(f"{where}: {a.hex(' ')} -> {b.hex(' ')} touches a firmware-loader or reset key")
                        continue
                    notes.append(f"{where}: {a.hex(' ')} -> {b.hex(' ')}")
                elif name == "travel":
                    notes.append(f"travel M{mode + 1} slot {off // 8}: {a.hex(' ')} -> {b.hex(' ')}")
                elif name == "settings":
                    notes.append(f"settings M{mode + 1} offset {off}: {a.hex()} -> {b.hex()}")
                count += unit
                addr = mode * r["step"] + off
                if (last and last[1] + len(last[2]) == addr and len(last[2]) + unit <= limit
                        and (last[1] - mode * r["step"]) // r["seg"] == off // r["seg"]):
                    last[2].extend(b)
                else:
                    last = [name, addr, bytearray(b)]
                    writes.append(last)
            if count and name not in ("matrix", "travel", "settings"):
                notes.append(f"{name} M{mode + 1}: {count} bytes rewritten")
    writes = [(n, a, bytes(d)) for n, a, d in writes]
    for chunk in writes:
        check_chunk(*chunk)                  # before anything is sent, not half way through
    return problems, notes, writes


def check_chunk(name, addr, data):
    """The rules every write must pass, whoever planned it (nuphyctl's Region::check_write)."""
    r = REGIONS[name]
    mode, off = divmod(addr, r["step"])
    ok = (0 < len(data) <= CHUNK and mode < 3 and off % r["seg"] % r["unit"] == 0
          and len(data) % r["unit"] == 0 and off + len(data) <= r["size"]
          and off // r["seg"] == (off + len(data) - 1) // r["seg"]
          and is_writable(r, off) and is_writable(r, off + len(data) - 1)
          and all(is_writable(r, off + i) for i in range(len(data))))
    if name == "matrix" and ok:
        ok = not any(frozen(data[i:i + 3]) for i in range(0, len(data), 3))
    if not ok:
        raise SystemExit(f"internal error: refusing {name} write at {addr} ({len(data)} bytes)")


def first_usage(desc):
    """(usage page, usage) of the first collection in a HID report descriptor."""
    page = usage = None
    i = 0
    while i < len(desc):
        b = desc[i]
        size = (0, 1, 2, 4)[b & 3]
        val = int.from_bytes(desc[i + 1:i + 1 + size], "little")
        tag = b & 0xFC
        if tag == 0x04 and page is None: page = val
        elif tag == 0x08 and usage is None: usage = val
        elif tag == 0xA0: break
        i += 1 + size
    return page, usage


def candidates(pid):
    """hidraw nodes of the keyboard that look like the vendor control interface."""
    want = f"{VID:08X}:{pid:08X}"
    out = []
    for sysdir in sorted(glob.glob("/sys/class/hidraw/hidraw*")):
        try:
            uevent = open(f"{sysdir}/device/uevent").read().upper()
            desc = open(f"{sysdir}/device/report_descriptor", "rb").read()
        except OSError:
            continue
        if want not in uevent:
            continue
        page, usage = first_usage(desc)
        node = "/dev/" + os.path.basename(sysdir)
        # Keyboard, mouse, consumer and system-control interfaces are never the control one.
        boring = (page == 0x0C) or (page == 0x01 and usage in (0x02, 0x06, 0x80))
        print(f"  {node}: usage page 0x{page or 0:04x} usage 0x{usage or 0:04x}"
              + (" (skipped)" if boring else ""), file=sys.stderr)
        if not boring:
            out.append(node)
    return out


class Keyboard:
    def __init__(self, fd):
        self.fd = fd

    def transact(self, cmd, addr, length, data=b"", timeout=1.0):
        pkt = packet(cmd, addr, length, data)
        for _ in range(3):
            os.write(self.fd, b"\0" + pkt)          # report id 0
            end = time.monotonic() + timeout
            while (left := end - time.monotonic()) > 0:
                if not select.select([self.fd], [], [], left)[0]:
                    break
                r = os.read(self.fd, REPORT + 1)
                if len(r) == REPORT + 1: r = r[1:]
                if (len(r) == REPORT and r[0] == 0xAA and r[1] == cmd
                        and r[5] | r[6] << 8 == addr and r[3] == sum(r[4:]) & 0xFF):
                    return bytes(b ^ r[2] for b in r[8:8 + CHUNK])
        raise TimeoutError(f"no valid reply to command {cmd} at address {addr}")

    def read(self, cmd, addr, size):
        out = bytearray()
        while len(out) < size:
            n = min(CHUNK, size - len(out))
            out += self.transact(cmd, addr + len(out), n)[:n]
        return bytes(out)


    def write(self, name, addr, data):
        check_chunk(name, addr, data)
        self.transact(REGIONS[name]["set"], addr, len(data), data)


def firmware_number(info):
    digits = f"{info[1]:02x}{info[0]:02x}"
    return int(digits) if digits.isdigit() else None


def mode_of(doc):
    """Which mode a NuPhy IO mode file was exported from, by its layer padding bytes."""
    k = base64.b64decode(doc["k"])
    layers = [k[i * 512 + 511] for i in range(4)]
    first = layers[0] & 0x0F
    if (len(k) != 2048 or first not in (0, 4, 8)
            or layers != [0xF0 | (first + i) for i in range(4)]):
        raise SystemExit(f"cannot tell which mode this file is for (padding {bytes(layers).hex(' ')})")
    return first // 4


def load_mode_file(path):
    if path.endswith(".toml"):               # a nuphy_cfg.py TOML: encode it first
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import nuphy_cfg
        return json.loads(nuphy_cfg.encode(open(path).read()))
    return json.load(open(path))


def want_from_mode_file(current, path):
    doc = load_mode_file(path)
    mode = mode_of(doc)
    want = dict(current)
    for name, r in REGIONS.items():
        new = base64.b64decode(doc[r["field"]])[r["skip"]:r["skip"] + r["size"]]
        if len(new) != r["size"]:
            raise SystemExit(f"field {r['field']} is too short for {name}")
        cur = bytearray.fromhex(current[name])
        cur[mode * r["size"]:(mode + 1) * r["size"]] = new
        want[name] = cur.hex()
    # Padding past the key slots, the settings command register and the battery byte are the
    # keyboard's own business; so are the unused tail bytes of the small tables.
    for name in ("matrix", "settings", "modtap", "toggle", "colors"):
        want[name] = keep_unwritable(name, want[name], current[name])
    return want, f"M{mode + 1}"


def want_from_backup(current, path):
    saved = json.load(open(path))
    want = dict(current)
    for name in REGIONS:
        if name in saved:                    # older backups hold fewer regions
            want[name] = keep_unwritable(name, saved[name], current[name])
    return want, "all modes, from " + path


def same(name, a_hex, b_hex):
    """Equal in every byte this tool writes (the rest can change under us, e.g. battery)."""
    return keep_unwritable(name, a_hex, b_hex) == b_hex


def apply(kb, info, pid, want_of, do_write, only=None):
    current = take_dump(kb, info)
    want, label = want_of(current)
    problems, notes, writes = plan_writes(current, want, only)
    print(f"target: {label}" + (f" (only {', '.join(sorted(only))})" if only else ""))
    for kind in ("travel", "settings"):
        rows = [n for n in notes if n.startswith(kind)]
        if len(rows) > 16:
            notes = [n for n in notes if n not in rows] + rows[:4] + [f"... and {len(rows) - 4} more {kind} changes"]
    for line in notes: print("  " + line)
    for line in problems[:20]: print("  PROBLEM " + line)
    if problems:
        raise SystemExit(f"nothing written: {len(problems)} problem(s) above")
    if not writes:
        print("the keyboard already holds this; nothing to write")
        return
    total = sum(len(d) for _, _, d in writes)
    print(f"{len(writes)} packets, {total} bytes to write")
    if not do_write:
        print("dry run: nothing written. Add --write to send it.")
        return
    number = firmware_number(info)
    if pid != WRITE_PID or number not in WRITE_FIRMWARE:
        raise SystemExit(f"refusing to write: only {VID:04x}:{WRITE_PID:04x} with firmware "
                         f"{WRITE_FIRMWARE.start}..{WRITE_FIRMWARE.stop - 1} (this one: {pid:04x}, {number})")
    backup = time.strftime("he80-backup-%Y%m%d-%H%M%S.json")
    with open(backup, "x") as f:
        json.dump(current, f, indent=1)
        f.flush(); os.fsync(f.fileno())
    undo = f"to undo: {sys.argv[0]} restore {backup} --write"
    print(f"backup: {backup}")
    try:
        for name, addr, data in writes:
            kb.write(name, addr, data)
        after = take_dump(kb, info)
    except (TimeoutError, OSError) as e:
        raise SystemExit(f"write stopped part way ({e}); {undo}")
    touched = {n for n, _, _ in writes}
    bad = [n for n in REGIONS if not same(n, want[n], after[n])
           and (n in touched or not same(n, current[n], after[n]))]
    if bad:
        raise SystemExit(f"verification FAILED: {', '.join(bad)} read back different from what was written; {undo}")
    print(f"written and verified by reading back. {undo}")


def open_keyboard(pid, node=None):
    nodes = [node] if node else candidates(pid)
    if not nodes:
        raise SystemExit(f"no hidraw node for {VID:04x}:{pid:04x}. Is the keyboard plugged in by cable?")
    for n in nodes:
        try:
            fd = os.open(n, os.O_RDWR)
        except PermissionError:
            raise SystemExit(f"no permission for {n}: run with sudo, or install udev/70-nuphyctl.rules")
        kb = Keyboard(fd)
        try:
            info = kb.transact(GET_INFO, 0, 0)
        except (TimeoutError, OSError) as e:
            print(f"  {n}: {e}", file=sys.stderr)
            os.close(fd)
            continue
        print(f"  {n}: answers", file=sys.stderr)
        return kb, info
    raise SystemExit("the keyboard did not answer GetInfo on any interface; this protocol may not apply")


def take_dump(kb, info):
    d = {"info": info.hex(" "), "base": kb.read(GET_BASE, 0, 16).hex(" ")}
    for name, r in REGIONS.items():
        print(f"  reading {name}...", file=sys.stderr)
        d[name] = b"".join(kb.read(r["get"], m * r["step"], r["size"]) for m in range(3)).hex()
    return d


def describe(info, base):
    text = info[2:].split(b"\0")[0].decode("ascii", "replace")
    print(f"GetInfo: {info[:2].hex(' ')} {text!r}   (Air60 HE reading: firmware {info[1]:x}{info[0]:02x})")
    print(f"GetBase: {base.hex(' ')}   (Air60 HE reading: current mode M{base[0] + 1}, {base[1]} layers per mode)")


def pull(dump, info, mode, out):
    """One mode of a dump as a NuPhy IO mode file, or as nuphy_cfg.py TOML."""
    import hashlib
    raw = {}
    for name, r in REGIONS.items():
        raw[r["field"]] = bytes.fromhex(dump[name])[mode * r["size"]:(mode + 1) * r["size"]]
    # `f` is the whole GetFunc reply packet as the app stores it: header, 54 bytes, 2 spare.
    addr = mode * REGIONS["settings"]["step"]
    f = bytearray([0xAA, 5, 0, 0, 54, addr & 0xFF, addr >> 8, 0]) + raw["f"] + b"\0\0"
    f[3] = sum(f[4:]) & 0xFF
    raw["f"] = bytes(f)
    raw["v"] = f"{info[1]:x}{info[0]:02x}".encode()
    fields = {k: ("11" if k == "p" else base64.b64encode(raw[k]).decode()) for k in "fkrdmtnhpva"}
    manifest = {k: hashlib.sha256(v.encode()).hexdigest() for k, v in fields.items()}
    c = base64.b64encode(json.dumps(manifest, separators=(",", ":")).encode()).decode()
    text = json.dumps({"c": c, **fields}, indent=2)
    if out.endswith(".toml"):
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import nuphy_cfg, tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tmp:
            tmp.write(text)
        try:
            text = nuphy_cfg.decode(tmp.name)
            assert json.loads(nuphy_cfg.encode(text)) == json.load(open(tmp.name)), "TOML does not round-trip"
        finally:
            os.unlink(tmp.name)
    with open(out, "w") as fh:
        fh.write(text)
    print(f"wrote {out} (M{mode + 1})")


def compare(dump, export_path):
    doc = json.load(open(export_path))
    ok_any = False
    for name, r in REGIONS.items():
        size = r["size"]
        want = base64.b64decode(doc[r["field"]])[r["skip"]:r["skip"] + size]
        got = bytes.fromhex(dump[name])
        hits = [m for m in range(3) if got[m * size:(m + 1) * size] == want]
        label = f"{name:8} ({r['field']})"
        if hits:
            ok_any = True
            print(f"{label}: identical to the keyboard's " + " and ".join(f"M{m + 1}" for m in hits))
            continue
        best = min(range(3), key=lambda m: sum(a != b for a, b in zip(got[m * size:(m + 1) * size], want)))
        g = got[best * size:(best + 1) * size]
        diffs = [f"{i}: kb {a:02x} file {b:02x}" for i, (a, b) in enumerate(zip(g, want)) if a != b]
        print(f"{label}: closest is M{best + 1} with {len(diffs)} of {size} bytes different: "
              + "; ".join(diffs[:10]) + (" ..." if len(diffs) > 10 else ""))
    return ok_any


def diff(a, b):
    for key in ("info", "base", "factory"):
        if a.get(key) != b.get(key):
            print(f"{key}: {a.get(key)}\n   -> {b.get(key)}")
    for name, r in REGIONS.items():
        if name not in a or name not in b:
            continue
        x, y = bytes.fromhex(a[name]), bytes.fromhex(b[name])
        for i in (i for i, (p, q) in enumerate(zip(x, y)) if p != q):
            print(f"{name} M{i // r['size'] + 1} offset {i % r['size']}: {x[i]:02x} -> {y[i]:02x}")


def main():
    args = sys.argv[1:]
    opt = {}
    for flag in ("--pid", "--hidraw", "--only"):
        if flag in args:
            i = args.index(flag)
            opt[flag] = args[i + 1]
            del args[i:i + 2]
    cmd = args[0] if args else "info"
    if cmd == "diff":
        return diff(json.load(open(args[1])), json.load(open(args[2])))
    do_write = "--write" in args
    if do_write: args.remove("--write")
    if (cmd not in ("info", "dump", "compare", "apply", "restore", "pull")
            or (cmd != "info" and len(args) != (3 if cmd == "pull" else 2))
            or (cmd == "pull" and args[1].lower() not in ("m1", "m2", "m3"))):
        raise SystemExit(__doc__)
    only = set(opt["--only"].split(",")) if "--only" in opt else None
    if only and only - set(REGIONS):
        raise SystemExit(f"unknown region in --only; choose from {', '.join(REGIONS)}")
    pid = int(opt.get("--pid", hex(DEFAULT_PID)), 0)
    kb, info = open_keyboard(pid, opt.get("--hidraw"))
    if cmd == "apply":
        return apply(kb, info, pid, lambda cur: want_from_mode_file(cur, args[1]), do_write, only)
    if cmd == "restore":
        return apply(kb, info, pid, lambda cur: want_from_backup(cur, args[1]), do_write, only)
    if cmd == "info":
        return describe(info, kb.read(GET_BASE, 0, 16))
    dump = take_dump(kb, info)
    describe(info, bytes.fromhex(dump["base"]))
    if cmd == "pull":
        return pull(dump, info, int(args[1][1]) - 1, args[2])
    if cmd == "dump":
        print("  reading factory key matrix (layer 0)...", file=sys.stderr)
        dump["factory"] = kb.read(GET_FACTORY, 0, 512).hex()
        json.dump(dump, open(args[1], "w"), indent=1)
        print(f"wrote {args[1]}")
    else:
        sys.exit(0 if compare(dump, args[1]) else 1)


if __name__ == "__main__":
    main()
