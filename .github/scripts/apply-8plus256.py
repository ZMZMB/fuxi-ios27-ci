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
  2. board.toml  [memory]  owned_memory_size = 0x13E000000   (5 GiB - 32 MiB)
     DarwinBoot places the window at align32MB(bank start) + (kernel virtual
     base & 32MiB mask); the iOS 27 kernel base 0xfffffff007004000 yields a
     0x1004000 offset, so the window must end 0x8C1004000 + size <=
     0xA00000000 (the capped bank 1 end). 0x13FE00000 overflowed by ~14 MiB
     and failed with EFI_OUT_OF_RESOURCES ("NO WINDOW" diag).
  3. board.toml  [userdata] first_lba = 40879099 / last_lba = 61850618  (80 GiB)
  4. dts/fuxi.dts memory@80000000 reg = <0x8 0xc0004000 0x1 0x3FFFB000>
  5. scripts/build-fuxi-adreno740-kits.py FUXI_ZAP_SHA256 pin -> the 8+256 firmware

Usage:
    python3 scripts/apply-8plus256.py [--root <tree>] [--check]

--root defaults to the repository this script lives in (../ from scripts/).
--check only reports; it never writes.
"""

import argparse
import os
import pathlib
import re
import sys

# Net cost of the workflow's "enable usb debug serial mode" step: "usb=1" (5 B)
# becomes "qcom-usb-debug=1" + "qcom-usb-ctl=1" (31 B). The step runs AFTER this
# script, so the budget below must already account for it when the workflow sets
# FUXI_USB_DEBUG=1.
USB_DEBUG_DELTA = 11
# The dsr1 image appends " data-reset=1" to unixnu.toml args at assembly time.
DSR1_DELTA = 13

SIZE_MIB = "185"
OWNED_MEMORY_SIZE = "0x13E000000"
FIRST_LBA = "40879099"
LAST_LBA = "61850618"
DTS_OLD = "reg = <0x8 0xc0004000 0x2 0x00000000>;"
DTS_NEW = "reg = <0x8 0xc0004000 0x1 0x3FFFB000>;"
ZAP_SHA256 = "e940d474f755db3da655fcdd69a24c35d306e588b22121eb1505d7a5c132fe61"
ZAP_BYTES = "12088"

WATCHDOG_PANIC = ('\tif (policy_error) panic("sheng watchdog launch policy failed: %d", '
                  'policy_error);')
WATCHDOG_PRINTF = ('\tif (policy_error) printf("fuxi launch policy failed: %d '
                   '(continuing)\\n", policy_error);')


def hunk_body_counts(patch_text):
    """(old, new) line counts actually present in each hunk body, in order."""
    out = []
    lines = patch_text.split("\n")
    cur = None
    for line in lines:
        if line.startswith("@@"):
            if cur is not None:
                out.append(tuple(cur))
            cur = [0, 0]
            continue
        if line.startswith("diff --git"):
            if cur is not None:
                out.append(tuple(cur))
                cur = None
            continue
        if cur is None:
            continue
        ch = line[:1]
        if ch == " ":
            cur[0] += 1
            cur[1] += 1
        elif ch == "-":
            cur[0] += 1
        elif ch == "+":
            cur[1] += 1
    if cur is not None:
        out.append(tuple(cur))
    return out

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

        # NOTE: we do NOT fail on cmdline over-budget here. The baseband stage
        # below may add fuxi-modem=1 and, if needed, drop interrupt-masked-debug-
        # mode=0 to bring the final cmdline back under 1000 B. The authoritative
        # check happens at the end of the baseband stage.
        cmdline = kernel_cmdline(board)
        if cmdline is not None:
            if len(cmdline.encode()) > 1000:
                changes.append("kernel cmdline: %d B intermediate (baseband stage may trim)"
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

    # ---- watchdog: a failed launch policy must not panic --------------------
    # Upstream panics in kern_exec.c (that is v30's black screen at 9374);
    # V14 printed and continued. Same one-line change, applied to the XNU patch.
    wd_path = root / "patches" / "xnu" / "fuxi-watchdog-policy.patch"
    if not wd_path.is_file():
        problems.append("missing file: %s" % wd_path)
    else:
        # byte-faithful: this file is CRLF and must stay CRLF for patch(1)
        wd = wd_path.read_bytes().decode("utf-8")
        nl = "\r\n" if "\r\n" in wd else "\n"
        if "fuxi launch policy failed" in wd:
            changes.append("watchdog patch: already non-fatal")
        elif (" " + WATCHDOG_PANIC) in wd:
            wd2 = wd.replace(" " + WATCHDOG_PANIC,
                             "-" + WATCHDOG_PANIC + nl + "+" + WATCHDOG_PRINTF, 1)
            if hunk_body_counts(wd2) != hunk_body_counts(wd):
                problems.append("watchdog patch rewrite changed hunk geometry: %s -> %s"
                                % (hunk_body_counts(wd), hunk_body_counts(wd2)))
            else:
                changes.append("watchdog patch: panic -> printf (continuing), geometry %s unchanged"
                               % (hunk_body_counts(wd2),))
                if not args.check:
                    wd_path.write_bytes(wd2.encode("utf-8"))
        else:
            problems.append("watchdog patch: the policy panic line is not where it was")

    # ---- baseband: mount Mav25 bbfw over /usr/local when fuxi-modem=1 --------
    # yige baseband-step2-fw-mount.patch ported into the CI tree. Three atomic
    # actions: drop the kernel patch into patches/xnu/, register it in series,
    # and add the fuxi-modem=1 boot arg. fuxi-modem=1 is 13 B; the 1000 B
    # cmdline check above trips if the budget is blown, and when it does we
    # drop the 29 B "interrupt-masked-debug-mode=0" knob (V60 recipe) as the
    # sanctioned escape hatch.
    ci_repo = pathlib.Path(__file__).resolve().parent.parent.parent
    src_patch = ci_repo / "patches" / "fuxi-baseband-fw-mount.patch"
    dst_patch = root / "patches" / "xnu" / "fuxi-baseband-fw-mount.patch"
    series_path = root / "patches" / "xnu" / "series"

    if not src_patch.is_file():
        problems.append("missing file: %s (CI repo patch not found)" % src_patch)
    elif not dst_patch.parent.is_dir():
        problems.append("missing dir: %s (upstream patches/xnu layout changed)" % dst_patch.parent)
    else:
        want_bytes = src_patch.read_bytes()
        if dst_patch.is_file() and dst_patch.read_bytes() == want_bytes:
            changes.append("baseband patch: already in place")
        else:
            changes.append("baseband patch: copied %d B -> %s" % (len(want_bytes), dst_patch))
            if not args.check:
                dst_patch.write_bytes(want_bytes)

        series = read(series_path)
        if series is not None:
            line = "fuxi-baseband-fw-mount.patch"
            if line in series.splitlines():
                changes.append("series: %s already registered" % line)
            else:
                stripped = series.rstrip("\n").rstrip("\r")
                changes.append("series: append %s" % line)
                write(series_path, stripped + "\n" + line + "\n", args.check)

        board2 = read(board_path)
        if board2 is not None:
            # Full QcomBaseband@V2 bring-up (proven yige Stage 7 / 460-11 on this
            # exact 8+256 handset): mode 15 plus the seven IPA/CC knobs. The
            # COACHZ IOKit bridge is linked by .github/scripts/install-baseband-v2.py.
            BASEBAND_ARGS = (
                "fuxi-modem=15", "fuxi-cc=1", "sheng-ipa-fw=1", "fuxi-ipa-hs=1",
                "fuxi-ipa-smp2p=1", "sheng-ipa-hw=1", "fuxi-ipa-data=1",
                "fuxi-ipa-txstatus=0",
            )
            # Idempotence guard on the 7 core knobs only: fuxi-ipa-txstatus=0 is
            # in the trim list below, so a second run must not treat its absence
            # as "not injected yet" and append the whole block twice.
            if all('"%s"' % a in board2 for a in BASEBAND_ARGS[:7]):
                changes.append("kernel_args: QcomBaseband@V2 bring-up args already present")
            else:
                # Remove the survey-mode knob before choosing the insertion
                # anchor, so the anchor can never be the line we just deleted.
                old = '  "fuxi-modem=1",\n'
                if old in board2:
                    board2 = board2.replace(old, "", 1)
                anchor = '  "smp=1",\n'
                if anchor in board2:
                    board2 = board2.replace(
                        anchor,
                        anchor + "".join('  "%s",\n' % a for a in BASEBAND_ARGS), 1)
                    changes.append("kernel_args: + QcomBaseband@V2 (%d args, fuxi-modem=15)" % len(BASEBAND_ARGS))
                else:
                    problems.append('board.toml: kernel_args baseband anchor "smp=1" not found')
                write(board_path, board2, args.check)

            # The 1000 B kernel command line limit is enforced by
            # scripts/unixnu/payload.py (the DarwinBoot UEFI loader copies the
            # command line into a 1024 B buffer and refuses a longer one). It is
            # authoritative and cannot be relaxed. Reserve both the +26 B usb
            # debug step delta and the +13 B dsr1 data-reset=1 delta so both
            # delivered images fit. Trim order, cheapest semantics first.
            # Two knobs are load-bearing and must never be trimmed:
            #   use_contiguous_hint=0 : arm_vm_init.c:1109 asserts
            #     (ptte & ARM_PTE_HINT) == (ptmp & ARM_PTE_HINT) once the L3
            #     entries are live; 067_native-4k-block-split strips HINT on
            #     some 2 MB blocks, so without it early VM init panics.
            #   owner-staged-apps=1 : fuxi-staged-apps-union.patch mounts the OS
            #     volume's /private/var/staged_system_apps (Weather, Calendar,
            #     Notes, Maps, Safari, Camera, Photos, ...) as a read-only
            #     bindfs union over /Applications. Without it the home screen
            #     only has the OS root's Settings + Phone (v110 regression).
            final_cmdline = kernel_cmdline(board2)
            extra = USB_DEBUG_DELTA if os.environ.get("FUXI_USB_DEBUG") == "1" else 0
            trims = [
                ("cpufreq-boost-max-c=65", '  "cpufreq-boost-max-c=65",\n',
                 "kernel_args: dropped cpufreq-boost-max-c=65 (-23 B, driver default 75)"),
                ("interrupt-masked-debug-mode=0", '  "interrupt-masked-debug-mode=0",\n',
                 "kernel_args: dropped interrupt-masked-debug-mode=0 (-30 B, V60 recipe)"),
                ("sched_preemption_disable_debug_mode=0", '  "sched_preemption_disable_debug_mode=0",\n',
                 "kernel_args: dropped sched_preemption_disable_debug_mode=0 (-39 B, debug only)"),
                ("kt_fixed_zones=120", '  "kt_fixed_zones=120",\n',
                 "kernel_args: dropped kt_fixed_zones=120 (-19 B, VM zone tuning default)"),
                ("fuxi-ipa-txstatus=0", '  "fuxi-ipa-txstatus=0",\n',
                 "kernel_args: dropped fuxi-ipa-txstatus=0 (-20 B, driver treats unset as 0)"),
                ("-no_slto_panic", '  "-no_slto_panic",\n',
                 "kernel_args: dropped -no_slto_panic (-14 B, superseded by use_contiguous_hint=0; v110/v110b booted without it)"),
            ]
            #   owner-dataprotect=1 : native_dataprotect_emulated() in the
            #     fuxi-ios27 patch (102_fuxi-ios27-bringup.patch). Without
            #     it PosterBoard's poster store (created with NSFileProtectionNone)
            #     reads back no class, judges the store not viable, and the
            #     device has no wallpaper at all -- v110/v110b black screen.
            REQUIRED_ARGS = ("use_contiguous_hint=0", "owner-staged-apps=1",
                             "owner-dataprotect=1")
            over = final_cmdline is not None and len(final_cmdline.encode()) + extra + DSR1_DELTA > 1000
            for label, needle, msg in trims:
                if not over:
                    break
                if needle in board2:
                    board2 = board2.replace(needle, "", 1)
                    write(board_path, board2, args.check)
                    final_cmdline = kernel_cmdline(board2)
                    over = final_cmdline is not None and len(final_cmdline.encode()) + extra + DSR1_DELTA > 1000
                    changes.append("kernel_args: %s" % msg)
                else:
                    # Earlier upstream versions already dropped this knob; skip
                    # to the next trim candidate.
                    changes.append("kernel_args: trim candidate not present (skipped): %s" % label)
                    continue
            if final_cmdline is not None:
                if over:
                    problems.append("kernel cmdline still %d B (+%d usb_debug +%d dsr1) after all trims "
                                    "(limit 1000 B)" % (len(final_cmdline.encode()), extra, DSR1_DELTA))
                else:
                    changes.append("kernel cmdline %d B (+%d usb_debug +%d dsr1) (<= 1000 B)"
                                   % (len(final_cmdline.encode()), extra, DSR1_DELTA))
                for keep in REQUIRED_ARGS:
                    if keep not in final_cmdline.split():
                        problems.append("kernel cmdline lost required arg %s" % keep)

    # ---- adhoc appbundles: AMFI CS_SIGNED fallback for third-party apps ----
    # Kerfand/UniXNU-fuxi commit 1bc98e6e (2026-12-11): when mac_vnode_check_
    # signature rejects a binary under /private/var/containers/Bundle/Application/,
    # mark it CS_VALID|CS_SIGNED|CS_PLATFORM_BINARY and clear CS_REQUIRE_LV so
    # App Store / sideloaded apps stop crashing on launch. Also falls back to
    # csblob_get_entitlements when the OS-entitlements blob is missing.
    src_adhoc = ci_repo / "patches" / "fuxi-adhoc-appbundles.patch"
    dst_adhoc = root / "patches" / "xnu" / "fuxi-adhoc-appbundles.patch"

    if not src_adhoc.is_file():
        problems.append("missing file: %s (CI repo patch not found)" % src_adhoc)
    elif not dst_adhoc.parent.is_dir():
        problems.append("missing dir: %s (upstream patches/xnu layout changed)" % dst_adhoc.parent)
    else:
        want_bytes = src_adhoc.read_bytes()
        if dst_adhoc.is_file() and dst_adhoc.read_bytes() == want_bytes:
            changes.append("adhoc-appbundles patch: already in place")
        else:
            changes.append("adhoc-appbundles patch: copied %d B -> %s" % (len(want_bytes), dst_adhoc))
            if not args.check:
                dst_adhoc.write_bytes(want_bytes)

        series = read(series_path)
        if series is not None:
            line = "fuxi-adhoc-appbundles.patch"
            if line in series.splitlines():
                changes.append("series: %s already registered" % line)
            else:
                stripped = series.rstrip("\n").rstrip("\r")
                changes.append("series: append %s" % line)
                write(series_path, stripped + "\n" + line + "\n", args.check)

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
