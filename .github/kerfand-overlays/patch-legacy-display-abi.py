#!/usr/bin/env python3
"""Close the iOS 27 ABI pure-virtual slots for the fuxi legacy display driver.

The pinned Kerfand GopFramebuffer 53f49cd keeps the full swap-info implementation
behind NATIVE_LEGACY_MACOS.  The iOS package build still generates the three
corresponding pure virtual slots from legacy-display-24A446-v57ap.json, and the
fuxi timing rewrite references latchClock.period.

For the diagnostic package, provide minimal iOS overrides and zeroed clock
storage.  This intentionally does not backport the macOS request-offset based
notification path or touch baseband/USB code.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

MARKER = "fuxi-ios27-legacy-abi-stubs-24a446"
CLASS_RE = re.compile(
    r"(class\s+NativeLegacyDisplay\s*:\s*public\s+IOMobileFramebufferLegacy\s*\{)"
)
LATCH_RE = re.compile(r"\blatchClock\b")


def patch_source(path: Path) -> bool:
    with path.open("r", encoding="utf-8", newline="") as f:
        source = f.read()

    if MARKER in source:
        print(f"already patched: {path}")
        return False

    match = CLASS_RE.search(source)
    if not match:
        raise SystemExit(f"NativeLegacyDisplay class opening not found: {path}")
    if len(CLASS_RE.findall(source)) != 1:
        raise SystemExit(f"expected exactly one NativeLegacyDisplay class: {path}")

    clock_block = ""
    if not LATCH_RE.search(source):
        clock_block = """
    // Zero-allocated IOKit storage; the fuxi timing rewrite only reads period.
    // The full clock-learning implementation is not part of this ABI closure.
    struct FuxiLegacyLatchClock { uint64_t period; };
    FuxiLegacyLatchClock latchClock;
"""

    block = f"""
#if !(defined(NATIVE_LEGACY_MACOS) && NATIVE_LEGACY_MACOS)
    // {MARKER}
{clock_block}
    // Minimal iOS 27 vtable closure. Returning unsupported keeps the display
    // object concrete without enabling the macOS-only request layout path.
    IOReturn setNotifyTagMaskGated(uint32_t, void *, uint32_t) override {{
        return kIOReturnUnsupported;
    }}
    IOReturn setFrameInfoNotificationState(void *, bool) override {{
        return kIOReturnUnsupported;
    }}
    IOReturn doSwapInfoNotify(void *, const void *) override {{
        return kIOReturnUnsupported;
    }}
#endif
"""

    patched = source[: match.end()] + block + source[match.end():]
    with path.open("w", encoding="utf-8", newline="") as f:
        f.write(patched)
    print(f"patched: {path}")
    return True


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", required=True, type=Path,
                        help="NativeLegacyDisplay.cpp in the UniXNU/GopFramebuffer tree")
    args = parser.parse_args()
    if not args.target.is_file():
        raise SystemExit(f"target file missing: {args.target}")
    patch_source(args.target)
    return 0


if __name__ == "__main__":
    sys.exit(main())
