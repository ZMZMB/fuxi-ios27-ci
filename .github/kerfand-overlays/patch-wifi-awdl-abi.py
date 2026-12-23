#!/usr/bin/env python3
"""Use the pinned Ath12k nw_abi.h AWDL event structure in WifiProbe.

The old local compatibility declaration used ``const void *`` callback
arguments.  In C++ that is not a compatible redeclaration of the pinned
driver's ``nw_wifi_awdl_events`` callback types, so clang fails before
producing WifiProbe.o.  All callback pointers are ABI-equivalent at the C
boundary, but the source must use the exact header type.
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path

MARKER = "fuxi-awdl-native-abi"

DECL_RE = re.compile(
    r"// The pinned Ath12kWifi driver.*?"
    r'extern "C" void nw_wifi_awdl_set_events\(\s*'
    r"const fuxi_awdl_events_compat \*ev\s*\)\s*"
    r'__attribute__\(\(weak\)\);\s*',
    re.S,
)

CALL_RE = re.compile(
    r"if\s*\(\s*!r\s*&&\s*nw_wifi_awdl_set_events\s*\)\s*\{\s*"
    r"const fuxi_awdl_events_compat events\s*=\s*\{[^}]*\}\s*;\s*"
    r"nw_wifi_awdl_set_events\(\s*&events\s*\)\s*;\s*"
    r"\}",
    re.S,
)

DECL_REPLACEMENT = """// """ + MARKER + """: use the exact nw_wifi_awdl_events type from nw_abi.h.
// The pinned fuxi/Ath12k feed exports the AWDL coex callback; the previous
// void* compatibility struct was an incompatible C++ redeclaration.
"""

CALL_REPLACEMENT = """if (!r) {
        const nw_wifi_awdl_events events = {nullptr, nullptr, fuxiAwdlCoex, nullptr};
        nw_wifi_awdl_set_events(&events);
    }"""


def patch(target: Path) -> None:
    source = target.read_text(encoding="utf-8")

    if MARKER in source:
        if "fuxi_awdl_events_compat" in source:
            raise SystemExit(f"{target}: marker present but compatibility type remains")
        if "const nw_wifi_awdl_events events" not in source:
            raise SystemExit(f"{target}: marker present but native event call is missing")
        print(f"{target}: fuxi AWDL ABI patch already installed")
        return

    if '#include "nw_abi.h"' not in source:
        raise SystemExit(f"{target}: nw_abi.h include not found; refusing to patch")
    if "fuxiAwdlCoex" not in source:
        raise SystemExit(f"{target}: fuxiAwdlCoex callback not found; refusing to patch")

    decl_matches = list(DECL_RE.finditer(source))
    call_matches = list(CALL_RE.finditer(source))
    if len(decl_matches) != 1:
        raise SystemExit(
            f"{target}: expected one compatibility declaration block, found {len(decl_matches)}"
        )
    if len(call_matches) != 1:
        raise SystemExit(
            f"{target}: expected one compatibility call block, found {len(call_matches)}"
        )

    # Patch the later call first so the earlier declaration offsets stay valid.
    call_match = call_matches[0]
    source = source[: call_match.start()] + CALL_REPLACEMENT + source[call_match.end() :]
    decl_match = decl_matches[0]
    source = source[: decl_match.start()] + DECL_REPLACEMENT + source[decl_match.end() :]

    if "fuxi_awdl_events_compat" in source:
        raise SystemExit(f"{target}: compatibility type remains after replacement")
    if MARKER not in source or "const nw_wifi_awdl_events events" not in source:
        raise SystemExit(f"{target}: post-patch verification failed")

    target.write_text(source, encoding="utf-8")
    print(f"{target}: installed native nw_wifi_awdl_events call")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", required=True, type=Path)
    args = parser.parse_args()
    patch(args.target)


if __name__ == "__main__":
    main()
