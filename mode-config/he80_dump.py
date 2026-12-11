#!/usr/bin/env python3
"""Read-only memory dump of a NuPhy HE keyboard over USB (Linux hidraw).

    he80_dump.py                       find the keyboard, print firmware and mode
    he80_dump.py dump OUT.json         read key matrix, travel and macros of all 3 modes
    he80_dump.py compare EXPORT.json   read them and compare with a NuPhy IO export
    he80_dump.py diff A.json B.json    offline: what changed between two dumps

Options: --pid 0xa011 (default, HE80 by cable), --hidraw /dev/hidrawN.

It only ever sends the read commands listed in READ_CMDS. They are the ones
yoshintame/nuphyctl (src/he/protocol.rs, MIT) sends to the Air60 HE; whether the
HE80 answers them the same way is what this script is for finding out.
Standard library only. Needs read/write access to the hidraw node: run with
sudo, or install udev/70-nuphyctl.rules from this repository.
"""
import base64, glob, json, os, select, sys, time

VID, DEFAULT_PID = 0x19F5, 0xA011
CHUNK, REPORT = 56, 64
GET_INFO, GET_BASE = 3, 4
# name: (read command, bytes per mode, export field)
REGIONS = {"matrix": (8, 2048, "k"), "travel": (160, 1024, "r"), "macros": (12, 2048, "h")}
READ_CMDS = {GET_INFO, GET_BASE} | {c for c, _, _ in REGIONS.values()}


def packet(cmd, addr, length):
    if cmd not in READ_CMDS:
        raise SystemExit(f"refusing to send command {cmd}: not a known read")
    p = bytearray(REPORT)
    p[0], p[1], p[4], p[5], p[6] = 0x55, cmd, length, addr & 0xFF, addr >> 8
    p[3] = sum(p[4:]) & 0xFF
    return bytes(p)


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

    def transact(self, cmd, addr, length, timeout=1.0):
        pkt = packet(cmd, addr, length)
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
    return ok_any


def diff(a, b):
    for key in ("info", "base"):
        if a[key] != b[key]:
            print(f"{key}: {a[key]}\n   -> {b[key]}")
    for name, (_, per_mode, _) in REGIONS.items():
        x, y = bytes.fromhex(a[name]), bytes.fromhex(b[name])
        for i in (i for i, (p, q) in enumerate(zip(x, y)) if p != q):
            print(f"{name} M{i // per_mode + 1} offset {i % per_mode}: {x[i]:02x} -> {y[i]:02x}")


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
    if cmd not in ("info", "dump", "compare") or (cmd != "info" and len(args) < 2):
        raise SystemExit(__doc__)
    kb, info = open_keyboard(int(opt.get("--pid", hex(DEFAULT_PID)), 0), opt.get("--hidraw"))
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
