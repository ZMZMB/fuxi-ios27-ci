#!/usr/bin/env python3
"""Enable the fuxi periodic stall diagnostic thread in LegacyDisplayProbe.cpp.

The diagnostic implementation and BootProcessProbe translation unit are already
in the device tree; the upstream branch temporarily ships the thread start
behind `if (false && ...)`. This overlay performs one exact, fail-closed source
replacement and is safe to rerun.
"""
from pathlib import Path
import sys


def main() -> int:
    if len(sys.argv) != 2:
        print(f"usage: {sys.argv[0]} <device-tree-root>", file=sys.stderr)
        return 2

    root = Path(sys.argv[1])
    display = root / "package" / "LegacyDisplayProbe.cpp"
    boot_probe = root / "package" / "BootProcessProbe.c"

    if not display.is_file():
        print(f"missing {display}", file=sys.stderr)
        return 1
    if not boot_probe.is_file():
        print(f"missing {boot_probe}", file=sys.stderr)
        return 1

    boot_text = boot_probe.read_text(encoding="utf-8", errors="replace")
    if "fuxi_stall_diag_tick" not in boot_text:
        print("BootProcessProbe.c does not define fuxi_stall_diag_tick", file=sys.stderr)
        return 1

    text = display.read_text(encoding="utf-8")
    disabled = (
        "if (false && kernel_thread_start(fuxiStallDiagThread, nullptr, &stallDiag) "
        "== KERN_SUCCESS)"
    )
    enabled = (
        "if (kernel_thread_start(fuxiStallDiagThread, nullptr, &stallDiag) "
        "== KERN_SUCCESS)"
    )

    if enabled in text and disabled not in text:
        print("fuxi stall diagnostic thread already enabled")
    elif disabled in text:
        count = text.count(disabled)
        if count != 1:
            print(f"expected one disabled stall start, found {count}", file=sys.stderr)
            return 1
        text = text.replace(disabled, enabled, 1)
        display.write_text(text, encoding="utf-8")
        print("enabled fuxi stall diagnostic thread")
    else:
        print("stall thread start anchor not found; refusing to guess", file=sys.stderr)
        return 1

    final_text = display.read_text(encoding="utf-8")
    if disabled in final_text or enabled not in final_text:
        print("post-edit stall source verification failed", file=sys.stderr)
        return 1
    if "fuxiStallDiagThread" not in final_text or "fuxi_stall_diag_tick" not in final_text:
        print("stall diagnostic symbols are missing after edit", file=sys.stderr)
        return 1

    print("fuxi stall diagnostic overlay verified")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
