#!/usr/bin/env python3
"""Talk to a NuPhy HE80 over USB (Linux hidraw): dump its memory, apply a mode file.

    he80_dump.py                       find the keyboard, print firmware and mode
    he80_dump.py dump OUT.json         read all 3 modes: key matrix, travel, macros, and
                                       (read-only) settings, colours, DKS, Mod-Tap, Toggle, name
    he80_dump.py compare EXPORT.json   read them and compare with a NuPhy IO export
    he80_dump.py diff A.json B.json    offline: what changed between two dumps
    he80_dump.py apply MODE            show what would change to make the keyboard hold
                                       this mode file's keys, travel and macros (dry run);
                                       MODE is a NuPhy IO export or a nuphy_cfg.py TOML
    he80_dump.py apply MODE --write    ... and write it
    he80_dump.py restore BACKUP.json [--write]   put a dump or backup back (all 3 modes)

Options: --pid 0xa011 (default, HE80 by cable), --hidraw /dev/hidrawN.

Reads use only the commands in READ_CMDS, writes only those in WRITE_CMDS, with
the packet format and the write rules of yoshintame/nuphyctl (src/he/, MIT),
which was checked on the Air60 HE. Reads are confirmed on an HE80 (firmware
1.23). Before any write the whole state is saved to he80-backup-<time>.json;
only entries that differ are sent; afterwards everything is read back and
compared. Lighting, settings, DKS, Toggle and Mod-Tap tables are not reachable
this way: a key that uses them is left alone.
Standard library only. Needs read/write access to the hidraw node: run with
sudo, or install udev/70-nuphyctl.rules from this repository.
"""
import base64, glob, json, os, select, sys, time

VID, DEFAULT_PID = 0x19F5, 0xA011
CHUNK, REPORT = 56, 64
GET_INFO, GET_BASE = 3, 4
# name: (read command, bytes per mode, export field)
REGIONS = {"matrix": (8, 2048, "k"), "travel": (160, 1024, "r"), "macros": (12, 2048, "h")}
# Read-only so far. Command numbers and layouts are the NuPhy IO web app's own (its names:
# GetFunc, GetLedDefine, GetDKSInfo, GetMtKeyInfo, GetTglKeyInfo, GetAppDefine).
# name: (read command, bytes read per mode, address step per mode, export field, offset in field)
# The export's `f` is a whole reply packet: 8 header bytes, then 54 bytes of the settings block.
EXTRA = {"settings": (5, 54, 64, "f", 8), "colors": (10, 512, 512, "a", 0),
         "dks": (162, 768, 768, "d", 0), "modtap": (164, 256, 256, "m", 0),
         "toggle": (166, 128, 128, "t", 0), "name": (241, 56, 56, "n", 0)}
READ_CMDS = {GET_INFO, GET_BASE} | {c for c, _, _ in REGIONS.values()} | {e[0] for e in EXTRA.values()}
# Never sent, whatever asks: 6 SetFunc (1 byte at address 0 enters the firmware loader),
# 168/169 calibration, 238 factory reset, 242 SetAppDefine, 1/2 QuickComm, 221/222 LED sync.
# name: (write command, entry size, writable bytes per segment, segment size)
WRITES = {"matrix": (9, 3, 384, 512), "travel": (161, 8, 1024, 1024), "macros": (13, 4, 2048, 2048)}
WRITE_CMDS = {w[0] for w in WRITES.values()}
WRITE_PID = 0xA011
WRITE_FIRMWARE = range(110, 140)        # the range nuphyctl checked its writes against
PLAIN_KINDS = (0x00, 0x10, 0x30, 0x70, 0xF0)   # actions that need no table we cannot write


def packet(cmd, addr, length, data=b""):
    if not (cmd in READ_CMDS and not data) and not (cmd in WRITE_CMDS and data):
        raise SystemExit(f"refusing to send command {cmd}: not a known read or write")
    if length > CHUNK or len(data) > CHUNK or (data and len(data) != length):
        raise SystemExit("bad packet length")
    p = bytearray(REPORT)
    p[0], p[1], p[4], p[5], p[6] = 0x55, cmd, length, addr & 0xFF, addr >> 8
    p[8:8 + len(data)] = data
    p[3] = sum(p[4:]) & 0xFF
    return bytes(p)


def frozen(action):
    """Firmware loader and factory reset keys: never written, never replaced."""
    return action[0] == 0xF0 and action[1] in (0x07, 0x08)


def plan_writes(current, want, restoring=False):
    """(problems, notes, writes). writes = [(region, addr, bytes)], entries that differ only."""
    problems, notes, writes = [], [], []
    for name, (_, unit, writable, segment) in WRITES.items():
        cur, new = bytes.fromhex(current[name]), bytes.fromhex(want[name])
        assert len(cur) == len(new) == REGIONS[name][1] * 3
        limit = CHUNK // unit * unit
        for at in range(0, len(cur), unit if name != "matrix" else 1):
            seg, within = divmod(at, segment)
            if name == "matrix" and (within >= writable or within % unit):
                if within >= writable and cur[at] != new[at]:
                    problems.append(f"matrix layer {seg} byte {within} differs outside the 128 key slots"
                                    f" ({cur[at]:02x} -> {new[at]:02x}); this tool never writes there")
                continue
            a, b = cur[at:at + unit], new[at:at + unit]
            if a == b:
                continue
            if name == "matrix":
                where = f"M{seg // 4 + 1} layer {seg % 4} slot {within // 3}"
                if frozen(a) or frozen(b):
                    problems.append(f"{where}: {a.hex(' ')} -> {b.hex(' ')} touches a firmware-loader or reset key")
                    continue
                if not restoring and (a[0] not in PLAIN_KINDS or b[0] not in PLAIN_KINDS):
                    problems.append(f"{where}: {a.hex(' ')} -> {b.hex(' ')} involves a DKS, Toggle, Mod-Tap or"
                                    " Rapid Shift key, whose table cannot be written over USB; change it in NuPhy IO")
                    continue
                notes.append(f"{where}: {a.hex(' ')} -> {b.hex(' ')}")
            elif name == "travel":
                notes.append(f"travel M{seg + 1} slot {within // 8}: {a.hex(' ')} -> {b.hex(' ')}")
            last = writes[-1] if writes else None
            if (last and last[0] == name and last[1] + len(last[2]) == at
                    and len(last[2]) + unit <= limit and last[1] // segment == seg):
                last[2].extend(b)
            else:
                writes.append([name, at, bytearray(b)])
        if name == "macros":
            for m in range(3):
                n = sum(len(w[2]) for w in writes if w[0] == name and w[1] // segment == m)
                if n:
                    notes.append(f"macros M{m + 1}: {n} bytes rewritten")
    return problems, notes, [(n, a, bytes(d)) for n, a, d in writes]


def check_chunk(name, addr, data):
    """The rules every write must pass, whoever planned it (nuphyctl's Region::check_write)."""
    _, unit, writable, segment = WRITES[name]
    within = addr % segment
    ok = (0 < len(data) <= CHUNK and within % unit == 0 and len(data) % unit == 0
          and addr + len(data) <= REGIONS[name][1] * 3 and within + len(data) <= writable)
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
        self.transact(WRITES[name][0], addr, len(data), data)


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


def want_from_mode_file(current, path):
    if path.endswith(".toml"):               # a nuphy_cfg.py TOML: encode it first
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import nuphy_cfg
        doc = json.loads(nuphy_cfg.encode(open(path).read()))
    else:
        doc = json.load(open(path))
    mode = mode_of(doc)
    want = dict(current)
    for name, (_, per_mode, field) in REGIONS.items():
        new = base64.b64decode(doc[field])
        if len(new) != per_mode:
            raise SystemExit(f"field {field} is {len(new)} bytes, expected {per_mode}")
        cur = bytearray.fromhex(current[name])
        cur[mode * per_mode:(mode + 1) * per_mode] = new
        want[name] = cur.hex()
    return want, f"M{mode + 1}"


def apply(kb, info, pid, want_of, do_write, restoring=False):
    current = take_dump(kb, info)
    want, label = want_of(current)
    problems, notes, writes = plan_writes(current, want, restoring)
    print(f"target: {label}")
    travel = [n for n in notes if n.startswith("travel")]
    if len(travel) > 16:
        notes = [n for n in notes if n not in travel] + travel[:4] + [f"... and {len(travel) - 4} more travel records"]
    for line in notes: print("  " + line)
    for line in problems: print("  PROBLEM " + line)
    if problems:
        raise SystemExit("nothing written: resolve the problems above first")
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
    bad = [n for n in REGIONS if after[n] != want[n]]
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
    for name, (cmd, per_mode, _) in REGIONS.items():
        print(f"  reading {name}...", file=sys.stderr)
        d[name] = kb.read(cmd, 0, per_mode * 3).hex()
    for name, (cmd, size, step, _, _) in EXTRA.items():
        print(f"  reading {name}...", file=sys.stderr)
        d[name] = b"".join(kb.read(cmd, m * step, size) for m in range(3)).hex()
    return d


def describe(info, base):
    text = info[2:].split(b"\0")[0].decode("ascii", "replace")
    print(f"GetInfo: {info[:2].hex(' ')} {text!r}   (Air60 HE reading: firmware {info[1]:x}{info[0]:02x})")
    print(f"GetBase: {base.hex(' ')}   (Air60 HE reading: current mode M{base[0] + 1}, {base[1]} layers per mode)")


def compare(dump, export_path):
    doc = json.load(open(export_path))
    ok_any = False
    for name, (_, per_mode, field) in REGIONS.items():
        want = base64.b64decode(doc[field])
        got = bytes.fromhex(dump[name])
        hits = [m for m in range(3) if got[m * per_mode:(m + 1) * per_mode] == want]
        if hits:
            ok_any = True
            print(f"{name:7} ({field}): identical to the keyboard's " + " and ".join(f"M{m + 1}" for m in hits))
            continue
        best = min(range(3), key=lambda m: sum(a != b for a, b in zip(got[m * per_mode:], want)))
        diffs = [i for i, (a, b) in enumerate(zip(got[best * per_mode:], want)) if a != b]
        print(f"{name:7} ({field}): closest is M{best + 1} with {len(diffs)} of {per_mode} bytes different,"
              f" first at {diffs[:8]}")
    for name, (_, size, _, field, skip) in EXTRA.items():
        want = base64.b64decode(doc[field])[skip:skip + size]
        got = bytes.fromhex(dump[name])
        hits = [m for m in range(3) if got[m * size:(m + 1) * size] == want]
        if hits:
            print(f"{name:8} ({field}): identical to the keyboard's " + " and ".join(f"M{m + 1}" for m in hits))
            continue
        best = min(range(3), key=lambda m: sum(a != b for a, b in zip(got[m * size:(m + 1) * size], want)))
        g = got[best * size:(best + 1) * size]
        diffs = [f"{i}: kb {a:02x} file {b:02x}" for i, (a, b) in enumerate(zip(g, want)) if a != b]
        print(f"{name:8} ({field}): closest is M{best + 1} with {len(diffs)} of {size} bytes different: "
              + "; ".join(diffs[:12]) + (" ..." if len(diffs) > 12 else ""))
    return ok_any


def diff(a, b):
    for key in ("info", "base"):
        if a[key] != b[key]:
            print(f"{key}: {a[key]}\n   -> {b[key]}")
    for name, (_, per_mode, _) in REGIONS.items():
        x, y = bytes.fromhex(a[name]), bytes.fromhex(b[name])
        for i in (i for i, (p, q) in enumerate(zip(x, y)) if p != q):
            print(f"{name} M{i // per_mode + 1} offset {i % per_mode}: {x[i]:02x} -> {y[i]:02x}")
    for name, (_, size, _, _, _) in EXTRA.items():
        if name not in a or name not in b:
            continue
        x, y = bytes.fromhex(a[name]), bytes.fromhex(b[name])
        for i in (i for i, (p, q) in enumerate(zip(x, y)) if p != q):
            print(f"{name} M{i // size + 1} offset {i % size}: {x[i]:02x} -> {y[i]:02x}")


def main():
    args = sys.argv[1:]
    opt = {}
    for flag in ("--pid", "--hidraw"):
        if flag in args:
            i = args.index(flag)
            opt[flag] = args[i + 1]
            del args[i:i + 2]
    cmd = args[0] if args else "info"
    if cmd == "diff":
        return diff(json.load(open(args[1])), json.load(open(args[2])))
    do_write = "--write" in args
    if do_write: args.remove("--write")
    if cmd not in ("info", "dump", "compare", "apply", "restore") or (cmd != "info" and len(args) != 2):
        raise SystemExit(__doc__)
    pid = int(opt.get("--pid", hex(DEFAULT_PID)), 0)
    kb, info = open_keyboard(pid, opt.get("--hidraw"))
    if cmd == "apply":
        return apply(kb, info, pid, lambda cur: want_from_mode_file(cur, args[1]), do_write)
    if cmd == "restore":
        saved = json.load(open(args[1]))
        def want(cur):
            w = {**cur, **{n: saved[n] for n in REGIONS}}
            m, c = bytearray.fromhex(w["matrix"]), bytes.fromhex(cur["matrix"])
            for layer in range(12):             # bytes past the key slots are never written
                m[layer * 512 + 384:(layer + 1) * 512] = c[layer * 512 + 384:(layer + 1) * 512]
            return {**w, "matrix": m.hex()}, "all modes, from " + args[1]
        return apply(kb, info, pid, want, do_write, restoring=True)
    if cmd == "info":
        return describe(info, kb.read(GET_BASE, 0, 16))
    dump = take_dump(kb, info)
    describe(info, bytes.fromhex(dump["base"]))
    if cmd == "dump":
        json.dump(dump, open(args[1], "w"), indent=1)
        print(f"wrote {args[1]}")
    else:
        sys.exit(0 if compare(dump, args[1]) else 1)


if __name__ == "__main__":
    main()
