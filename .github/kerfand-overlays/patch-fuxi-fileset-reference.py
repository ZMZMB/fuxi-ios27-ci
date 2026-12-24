#!/usr/bin/env python3
"""Wire the fuxi 24A446 fileset prelink to a RELEASE LTO reference kernel.

The runtime kernel remains the DEVELOPMENT build.  XnuPrelink uses the separate
symbol-bearing RELEASE comparison build only to recover original function
identities; it is never booted.  This mirrors Kerfand's own 24A446 profiles.
"""
from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path

MARKER = "fuxi-fileset-release-reference-24a446"
PROFILE_REL = Path("os-profiles/ios-27.0.1-24A446-v57ap/profile.toml")
REFERENCE_REL = Path("scripts/build-fileset-release-reference.py")
REFERENCE_ARG = "build-fileset-release-reference.py --tree . --lto"
REFERENCE_OUTPUT = "build/xnu/fileset-reference/mach.release.bcm2837.unstripped.noctf"
EXTRA_LINE = (
    '"extra_args" = ["--fileset-reference", '
    f'"{REFERENCE_OUTPUT}", "--allow-missing"] # {MARKER}'
)
OLD_STUB_TAIL = "cs_native4k_[a-z0-9_]+))"
NEW_STUB_TAIL = (
    "cs_native4k_[a-z0-9_]+|"
    "fuxi_[a-z0-9_]+|armcpu_[a-z0-9_]+"
    "))"
)


def fail(message: str) -> None:
    raise SystemExit(f"{MARKER}: {message}")


def section_range(text: str, header: str) -> tuple[int, int]:
    lines = text.splitlines(keepends=True)
    start = None
    for i, line in enumerate(lines):
        if line.strip() == header:
            start = i + 1
            break
    if start is None:
        fail(f"missing section {header}")
    end = len(lines)
    for i in range(start, len(lines)):
        if lines[i].lstrip().startswith("["):
            end = i
            break
    return start, end


def patch_board(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    if MARKER not in text:
        start, end = section_range(text, "[kernel]")
        lines = text.splitlines(keepends=True)
        archive_start = None
        archive_end = None
        for i in range(start, end):
            if re.match(r'^archives\s*=\s*\[', lines[i]):
                archive_start = i
                if "]" in lines[i].split("[", 1)[1]:
                    archive_end = i
                    break
                for j in range(i + 1, end):
                    if lines[j].lstrip().startswith("]"):
                        archive_end = j
                        break
                break
        if archive_start is None or archive_end is None:
            fail("could not locate [kernel].archives array")
        indent = "  "
        insert_at = archive_end
        block = (
            f"{indent}# {MARKER}: symbol/order comparison kernel for XnuPrelink\n"
            f'{indent}"{REFERENCE_ARG}",\n'
        )
        lines.insert(insert_at, block)
        path.write_text("".join(lines), encoding="utf-8", newline="")
        text = path.read_text(encoding="utf-8")

    data = tomllib.loads(text)
    archives = data.get("kernel", {}).get("archives", [])
    if REFERENCE_ARG not in archives:
        fail(f"{REFERENCE_ARG} not present in parsed [kernel].archives")
    if archives[-1] != REFERENCE_ARG:
        fail("RELEASE reference archive must be last in [kernel].archives")
    print(f"board.toml: {REFERENCE_ARG}")


def patch_profile(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    if "--fileset-reference" not in text:
        start, end = section_range(text, "[kernel.prelink]")
        lines = text.splitlines(keepends=True)
        replaced = False
        for i in range(start, end):
            if re.match(r'^extra_args\s*=', lines[i]):
                newline = "\r\n" if lines[i].endswith("\r\n") else "\n"
                lines[i] = EXTRA_LINE + newline
                replaced = True
                break
        if not replaced:
            # Insert immediately after regression_policy if present, otherwise
            # at the beginning of the prelink table.
            insert_at = end
            for i in range(start, end):
                if lines[i].lstrip().startswith("regression_policy"):
                    insert_at = i + 1
                    break
            newline = "\r\n" if path.read_bytes().find(b"\r\n") >= 0 else "\n"
            lines.insert(insert_at, EXTRA_LINE + newline)
        path.write_text("".join(lines), encoding="utf-8", newline="")
        text = path.read_text(encoding="utf-8")

    data = tomllib.loads(text)
    prelink = data.get("kernel", {}).get("prelink", {})
    args = prelink.get("extra_args", [])
    expected = [
        "--fileset-reference",
        REFERENCE_OUTPUT,
        "--allow-missing",
    ]
    for item in expected:
        if item not in args:
            fail(f"extra_args missing {item}: {args!r}")
    if args.index("--fileset-reference") + 1 >= len(args):
        fail("--fileset-reference lacks its path argument")
    if args[args.index("--fileset-reference") + 1] != REFERENCE_OUTPUT:
        fail(f"unexpected reference path in {args!r}")
    if prelink.get("kernel", "").endswith("mach.release.bcm2837.unstripped.noctf"):
        fail("runtime prelink kernel must stay DEVELOPMENT; reference is an extra arg")
    print(f"profile.toml: --fileset-reference {REFERENCE_OUTPUT}")


def patch_reference_builder(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    if "fuxi_[a-z0-9_]+" not in text or "armcpu_[a-z0-9_]+" not in text:
        if OLD_STUB_TAIL not in text:
            fail("stub symbol regex tail not found; Kerfand builder changed")
        text = text.replace(OLD_STUB_TAIL, NEW_STUB_TAIL, 1)
        path.write_text(text, encoding="utf-8", newline="")

    text = path.read_text(encoding="utf-8")
    if "fuxi_[a-z0-9_]+" not in text or "armcpu_[a-z0-9_]+" not in text:
        fail("comparison stub regex does not cover fuxi/armcpu diagnostic symbols")
    compile(text, str(path), "exec")
    print("build-fileset-release-reference.py: diagnostic undefined-symbol stubs covered")


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(f"usage: {argv[0]} DEVICE_REPO UNIXNU_REPO", file=sys.stderr)
        return 2
    device = Path(argv[1]).resolve()
    unixnu = Path(argv[2]).resolve()

    board = device / "board.toml"
    profile = device / PROFILE_REL
    builder = unixnu / REFERENCE_REL
    for path in (board, profile, builder):
        if not path.is_file():
            fail(f"required file missing: {path}")

    patch_reference_builder(builder)
    patch_board(board)
    patch_profile(profile)
    print(f"{MARKER}: ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
