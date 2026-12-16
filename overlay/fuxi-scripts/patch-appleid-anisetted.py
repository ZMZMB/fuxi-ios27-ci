#!/usr/bin/env python3
"""Patch SadNut build-appleid-userspace.py to accept --anisetted-bin (ignored for compat).

SadNut版有完整的 fpengine stage 但没有 --anisetted-bin。Mrioosts gpu-addon.py 会传这个参数。
所以我们加一行 argparse 让它接受，忽略即可（anisette 由 fuxi-anisetted daemon 单独处理）。
"""
import sys

path = sys.argv[1]
with open(path) as f:
    src = f.read()

old = """parser.add_argument('--fp-engines-dir', type=Path, default=None, help='Optional directory containing libCoreADI.so / libstoreapi.so')"""
new = old + """
    parser.add_argument('--anisetted-bin', type=Path, default=None, help='(compat) Prebuilt arm64e fuxi-anisetted binary — ignored, handled separately by gpu-addon')"""

if old not in src:
    print("FAIL: cannot locate --fp-engines-dir argparse line")
    sys.exit(1)

src = src.replace(old, new)

with open(path, 'w') as f:
    f.write(src)

print("OK: build-appleid-userspace.py patched with --anisetted-bin compat arg")
