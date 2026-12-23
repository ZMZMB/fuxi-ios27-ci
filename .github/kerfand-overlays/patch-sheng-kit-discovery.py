#!/usr/bin/env python3
"""Make Kerfand's Sheng storage builder find the fuxi device package.

Kerfand's tree assembler links a non-main package module to
``kits/<board.kit>``.  fuxi keeps ``kit = "fuxi"`` because its GPU helper
scripts include headers from ``kits/fuxi``; the generic storage builder only
adds ``kits/sheng``.  Scan kit directories that actually contain BootLog.c
instead of renaming the board kit and breaking the fuxi GPU scripts.
"""

from __future__ import annotations

import argparse
import ast
from pathlib import Path

MARKER = "fuxi kit package discovery"
ANCHOR = "    def device_source(relative, *extra):\n"

INSERT = '''    # ''' + MARKER + ''': fuxi is linked as kits/fuxi, not kits/sheng.
    # Accept any kit containing the storage boot sources while preserving
    # the historical kits/sheng search order.
    for _kit_base in (device, tree):
        _kit_root = _kit_base / "kits"
        if not _kit_root.is_dir():
            continue
        for _kit_dir in sorted(_kit_root.iterdir()):
            if not _kit_dir.is_dir() or _kit_dir in package_dirs:
                continue
            if (_kit_dir / "BootLog.c").is_file():
                package_dirs.append(_kit_dir)

'''


def patch(target: Path) -> None:
    source = target.read_text(encoding="utf-8")

    if MARKER in source:
        ast.parse(source)
        print(f"{target}: fuxi kit discovery already installed")
        return

    if ANCHOR not in source:
        raise SystemExit(f"{target}: device_source anchor not found; refusing to patch")
    if source.count(ANCHOR) != 1:
        raise SystemExit(f"{target}: device_source anchor is not unique; refusing to patch")
    if "package_dirs = [device / 'package']" not in source:
        raise SystemExit(f"{target}: package_dirs initialization not found; refusing to patch")

    patched = source.replace(ANCHOR, INSERT + ANCHOR, 1)
    ast.parse(patched)
    target.write_text(patched, encoding="utf-8")
    print(f"{target}: installed fuxi kit package discovery")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", required=True, type=Path)
    args = parser.parse_args()
    patch(args.target)


if __name__ == "__main__":
    main()
