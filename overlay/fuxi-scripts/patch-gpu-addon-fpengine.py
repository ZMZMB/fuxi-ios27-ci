#!/usr/bin/env python3
"""Patch Mrioosts build-fuxi-gpu-addon.py to add fpengine support.

Injects two argparse arguments + two appleid_cmd lines.
"""
import sys

path = sys.argv[1]
with open(path) as f:
    src = f.read()

# 1. 加 argparse 参数 (在 --anisetted-bin 后面)
old_arg = """parser.add_argument('--anisetted-bin', type=Path, default=None, help='Prebuilt arm64e fuxi-anisetted binary (Redwood pure C++20 apple-auth)')"""
new_arg = old_arg + """
    parser.add_argument('--fpengine-bin', type=Path, default=None, help='Optional prebuilt arm64 fuxi-fpengine binary (FairPlay/CoreADI signing engine)')
    parser.add_argument('--fp-engines-dir', type=Path, default=None, help='Optional directory containing libCoreADI.so / libstoreapi.so / libCoreFP.so / libCoreLSKD.so')"""

if old_arg not in src:
    print("FAIL: cannot locate anisetted-bin argparse")
    sys.exit(1)
src = src.replace(old_arg, new_arg)

# 2. 加 appleid_cmd 传参 (在 anisetted_bin 后面)
old_cmd = """if args.anisetted_bin is not None:
                appleid_cmd += ['--anisetted-bin', str(args.anisetted_bin)]
            subprocess.run(appleid_cmd, cwd=device, check=True)"""
new_cmd = """if args.anisetted_bin is not None:
                appleid_cmd += ['--anisetted-bin', str(args.anisetted_bin)]
            if args.fpengine_bin is not None:
                appleid_cmd += ['--fpengine-bin', str(args.fpengine_bin)]
            if args.fp_engines_dir is not None:
                appleid_cmd += ['--fp-engines-dir', str(args.fp_engines_dir)]
            subprocess.run(appleid_cmd, cwd=device, check=True)"""

if old_cmd not in src:
    print("FAIL: cannot locate appleid_cmd anisetted_bin block")
    sys.exit(1)
src = src.replace(old_cmd, new_cmd)

with open(path, 'w') as f:
    f.write(src)

print("OK: build-fuxi-gpu-addon.py patched with fpengine support")
