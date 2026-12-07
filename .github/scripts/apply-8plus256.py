#!/usr/bin/env python3
"""Apply the fuxi 8+256 (8 GB RAM / 256 GB UFS) adaptations to an upstream UniXNU-fuxi tree.

This replaces the manual five-point merge that used to be done by hand every time
the upstream tree moved. It is idempotent: running it twice changes nothing, and
it fails loudly (non-zero exit, exact location) when upstream renames or drops a
needle, instead of silently producing an image that black-screens or splits the
Data partition.

Five points, in the order they bite during boot:

  1. board.toml  [payload] size_mib = 185
     The boot partition is 192 MiB; 192 MiB of payload overflows it.
  2. board.toml  [memory]  owned_memory_size = 0x13FE00000   (~5 GiB)
  3. board.toml  [userdata] first_lba = 40879099 / last_lba = 61850618  (80 GiB)
  4. dts/fuxi.dts memory@80000000 reg = <0x8 0xc0004000 0x1 0x3FFFB000>
  5. scripts/build-fuxi-adreno740-kits.py FUXI_ZAP_SHA256 pin -> the 8+256 firmware

Usage:
    python3 scripts/apply-8plus256.py [--root <tree>] [--check]

--root defaults to the repository this script lives in (../ from scripts/).
--check only reports; it never writes.
"""

import argparse
import pathlib
import re
import sys

SIZE_MIB = "185"
OWNED_MEMORY_SIZE = "0x13FE00000"
FIRST_LBA = "40879099"
LAST_LBA = "61850618"
DTS_OLD = "reg = <0x8 0xc0004000 0x2 0x00000000>;"
DTS_NEW = "reg = <0x8 0xc0004000 0x1 0x3FFFB000>;"
ZAP_SHA256 = "e940d474f755db3da655fcdd69a24c35d306e588b22121eb1505d7a5c132fe61"
ZAP_BYTES = "12088"

changes = []
problems = []


def read(path):
    if not path.is_file():
        problems.append("missing file: %s" % path)
        return None
    return path.read_text(encoding="utf-8")


def write(path, text, check):
    if check:
        return
    path.write_text(text, encoding="utf-8")


def sub_line(text, pattern, replacement, label, check, flags=0):
    """Replace the first line matching pattern; record changed/unchanged."""
    rx = re.compile(pattern, flags)
    m = rx.search(text)
    if not m:
        problems.append("%s: pattern not found (%s)" % (label, pattern))
        return text
    new_line = rx.sub(replacement, m.group(0), count=1)
    if new_line == m.group(0):
        changes.append("%s: already correct" % label)
        return text
    changes.append("%s: %s -> %s" % (label, m.group(0).strip(), new_line.strip()))
    return text[: m.start()] + new_line + text[m.end():]


def kernel_cmdline(board_text):
    """Reassemble kernel_args the way package.sh does, for the length budget."""
    m = re.search(r"(?ms)^kernel_args\s*=\s*\[(.*?)^\]", board_text)
    if not m:
        return None
    items = [v.strip().strip('"') for v in re.findall(r'"(?:[^"\\]|\\.)*"', m.group(1))]
    return " ".join(items)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=None)
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()

    root = pathlib.Path(args.root) if args.root else pathlib.Path(__file__).resolve().parent.parent
    if not (root / "board.toml").is_file():
        sys.exit("apply-8plus256: %s does not look like a UniXNU-fuxi tree" % root)

    # ---- board.toml: size_mib, owned_memory_size, userdata bounds -------------
    board_path = root / "board.toml"
    board = read(board_path)
    if board is not None:
        board = sub_line(board, r"(?m)^\s*size_mib\s*=\s*\d+\s*$",
                         "size_mib = " + SIZE_MIB, "board.toml size_mib", args.check)
        board = sub_line(board, r"(?m)^\s*owned_memory_size\s*=\s*0x[0-9A-Fa-f]+\s*$",
                         "owned_memory_size = " + OWNED_MEMORY_SIZE,
                         "board.toml owned_memory_size", args.check)
        board = sub_line(board, r"(?m)^\s*first_lba\s*=\s*\d+\s*$",
                         "first_lba = " + FIRST_LBA, "board.toml first_lba", args.check)
        board = sub_line(board, r"(?m)^\s*last_lba\s*=\s*\d+\s*$",
                         "last_lba = " + LAST_LBA, "board.toml last_lba", args.check)

        # ---- kernel_args: cpufreq boost ceiling, 22 B of the 33 B left ---------
        # Driver default is 75 (cpufreq-boost-max-c); 65 trades a little peak
        # performance for a cooler shell in the hand. thermal-ms=200 must NOT be
        # added: ThermalProbe samples every 200 ms by default once thermal=1.
        cmdline_before = kernel_cmdline(board)
        if cmdline_before is None:
            problems.append("board.toml: kernel_args block not found")
        elif "cpufreq-boost-max-c=" in cmdline_before:
            changes.append("kernel_args cpufreq-boost-max-c: already present")
        else:
            anchor = '  "cpufreq-boost=1",\n'
            if anchor not in board:
                problems.append('board.toml: kernel_args anchor "cpufreq-boost=1" not found')
            else:
                board = board.replace(anchor, anchor + '  "cpufreq-boost-max-c=65",\n', 1)
                changes.append("kernel_args: + cpufreq-boost-max-c=65")

        cmdline = kernel_cmdline(board)
        if cmdline is not None:
            if len(cmdline.encode()) > 1000:
                problems.append("kernel cmdline is %d B, over the 1000 B limit"
                                % len(cmdline.encode()))
            else:
                changes.append("kernel cmdline: %d B (<= 1000 B)" % len(cmdline.encode()))

        write(board_path, board, args.check)

    # ---- dts: XNU handoff window --------------------------------------------
    dts_path = root / "dts" / "fuxi.dts"
    dts = read(dts_path)
    if dts is not None:
        if DTS_NEW in dts:
            changes.append("dts/fuxi.dts: already correct")
        elif DTS_OLD in dts:
            changes.append("dts/fuxi.dts: %s -> %s" % (DTS_OLD, DTS_NEW))
            write(dts_path, dts.replace(DTS_OLD, DTS_NEW), args.check)
        else:
            problems.append("dts/fuxi.dts: memory@80000000 reg line not found "
                            "(expected %s)" % DTS_OLD)

    # ---- adreno740 kit script: ZAP pin for the 8+256 firmware ----------------
    kits_path = root / "scripts" / "build-fuxi-adreno740-kits.py"
    kits = read(kits_path)
    if kits is not None:
        kits = sub_line(kits, r"""FUXI_ZAP_SHA256\s*=\s*['"][0-9a-fA-F]{64}['"]""",
                        "FUXI_ZAP_SHA256 = '%s'" % ZAP_SHA256,
                        "adreno740 FUXI_ZAP_SHA256", args.check)
        kits = sub_line(kits, r"FUXI_ZAP_BYTES\s*=\s*\d+",
                        "FUXI_ZAP_BYTES = " + ZAP_BYTES,
                        "adreno740 FUXI_ZAP_BYTES", args.check)
        write(kits_path, kits, args.check)

    # ---- report -------------------------------------------------------------
    for line in changes:
        print("[8plus256] " + line)
    if problems:
        print("")
        for line in problems:
            print("[8plus256] FAIL " + line, file=sys.stderr)
        print("apply-8plus256: upstream layout changed; fix the script before building",
              file=sys.stderr)
        return 2

    if args.check:
        print("[8plus256] check only, nothing written")

    # ---- hard verification ---------------------------------------------------
    final = (root / "board.toml").read_text(encoding="utf-8")
    for needle, label in (
        ("size_mib = " + SIZE_MIB, "size_mib"),
        ("owned_memory_size = " + OWNED_MEMORY_SIZE, "owned_memory_size"),
        ("first_lba = " + FIRST_LBA, "first_lba"),
        ("last_lba = " + LAST_LBA, "last_lba"),
    ):
        if needle not in final:
            print("[8plus256] FAIL board.toml missing %s" % label, file=sys.stderr)
            return 2
    if DTS_NEW not in (root / "dts" / "fuxi.dts").read_text(encoding="utf-8"):
        print("[8plus256] FAIL dts window not applied", file=sys.stderr)
        return 2
    if ZAP_SHA256 not in (root / "scripts" / "build-fuxi-adreno740-kits.py").read_text(encoding="utf-8"):
        print("[8plus256] FAIL zap pin not applied", file=sys.stderr)
        return 2

    print("[8plus256] OK: 8+256 adaptations verified in %s" % root)
    return 0


if __name__ == "__main__":
    sys.exit(main())
