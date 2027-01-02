#!/usr/bin/env python3
"""Install the proven QcomBaseband@V2 (COACHZ) cellular bridge and thermal/swap fixes
into a pinned Mrioosts/UniXNU-fuxi tree for the 8+256 fuxi port.

Three deterministic, anchor-asserted edits:
  1. overlay package/baseband/* (40 files) + 5 backwards-compatible superset
     package headers/sources (FatVolume.h/.c, QcomMdt.h/.c, QcomScm.h), stored
     as a base64 tar.gz in this CI repo
     and replace the pinned GNSS-only compile loop in
     scripts/build-fuxi-touch-hid-27.py with the proven Stage-7 modem compile
     block (FuxiModemProbe + Rmtfs + Tftp + ModemGlink + modem_qrtr +
     fuxi_modem + fuxi_ipa + coachz_baseband + ...).
  2. lite_jobs[] in package/BootWatchdogPolicy.c: drop com.apple.CommCenter
     (lite=1 writes disabled.plist at boot; upstream disabled CommCenter, which
     killed cellular from v103 on), keep com.apple.PosterBoard ENABLED so the
     wallpaper renders, and disable only the Astronomy extension
     (com.apple.NanoUniverse.AegirProxyApp.AegirPoster), whose Metal
     tile/imageblock render pass the GPU runtime refuses (SIGABRT loop, 82 C).
  3. create /private/var/vm in the early Data seed: XNU's swapfile init runs
     before the real Data volume mounts and failed with "Failed to open swap
     file 30" because that directory did not exist in scratch-data.img.
  4. add [adt.baseband.*] to board.toml so the built ADT carries /baseband with
     the Apple config blob (libTelephonyBaseband/ABM only opens a baseband node
     that has "config"; without it CommCenter fails 1:19 and there is no SIM).
  5. add the six cellular text_fixups (2x libTelephonyCapabilities in
     dyld_shared_cache_arm64e.19 + 4x CommCenter) to board.toml's
     payload.text_fixups. v114's pinned board.toml only had the QuartzCore /
     audio fixups, so although ABM opened the baseband ("took 6 properties
     (config present)") there was no abm-helper: COACHZ ran its boot handshake
     unassisted, dropped to low power and answered every signal query with
     error 74. v102 (old line, same hardware, same SIM card_state=2
     inserted=0) registered 460-11 in ~49 s with these fixups applied.
  6. AdspProbe.cpp shared-IPCC dual-mode (fixes battery + sensors regression):
     the baseband overlay's FuxiModemProbe attaches SPI 229 first and forwards
     the ids via fuxi_adsp_ipcc_id, but the pinned AdspProbe fails its
     attachIrqs() hard on kIOReturnExclusiveAccess ("[fuxi-adsp] st -5 err
     -536870203 irq 0": -536870203 = 0xe00002c5) and never defines the strong
     fuxi_adsp_ipcc_id that receives the forwarded ids (FuxiModemProbe only
     has a weak no-op stub). Result: zero IPCC interrupts -> no ADSP firmware
     handshake -> [fuxi-battery] valid 0 0 0 and [sensors] found=0. Restore
     the old line's two pieces: tolerate ExclusiveAccess in attachIrqs, and
     export the strong fuxi_adsp_ipcc_id event mapper (v102: st 13 irq 301,
     battery valid 0x3fffffff).
  7. AdrenoMetal bridge: stop refusing render passes that set the
     tile/imageblock fields (v116, the desktop freeze driver). AegirPoster
     (Astronomy wallpaper) sets tileWidth/tileHeight/imageblockSampleLength/
     threadgroupMemoryLength on its render pass descriptors;
     nmb_render_encoder_new in bridge/NativeMetalObjects.rs answered with
     Err("upstream runtime does not implement tile/imageblock render-pass
     fields") -> [fuxi-metal-refuse] -> SIGABRT -> PosterBoard re-launches the
     extension -> "Too many corpses" -> SBRestartManager respring -> the
     screen pipeline freezes (v114). The pass descriptor never used the
     fields (Metal's defaults are 0), so ignore them (log once) instead of
     refusing; tile SHADER draws still refuse separately if the app uses
     them.

Idempotent; fails loudly if an upstream anchor moves.
"""
import argparse
import base64
import io
import pathlib
import re
import sys
import tarfile

CI_REPO = pathlib.Path(__file__).resolve().parent.parent.parent

MODEM_BLOCK = '''    # Cellular bridge (proven QcomBaseband@V2 / yige Stage 7): full FuxiModem +
    # IPA + COACHZ AppleBaseband facade over QRTR/QMI. Dormant unless
    # fuxi-modem=15 is set; COACHZ is on by default and publishes the IOKit
    # baseband classes CommCenter/ABM expect.
    FUXI_MODEM_CONST_TO_DATA = {
        'FuxiModemProbe', 'FuxiModemRmtfs', 'FuxiModemTftp', 'ModemGlink', 'modem_qrtr',
        'fuxi_modem', 'fuxi_ipa', 'FuxiModemFirmware', 'FuxiRpmhCorner', 'FuxiModemStubsUfs', 'coachz_baseband',
    }
    def modem_const_to_data(stem, obj):
        if stem in FUXI_MODEM_CONST_TO_DATA:
            tmp = Path(str(obj) + '.r.o')
            run(['xcrun', 'ld', '-r', '-arch', 'arm64e',
                 '-rename_section', '__DATA', '__const', '__DATA', '__data', str(obj), '-o', str(tmp)])
            tmp.replace(obj)
    pkg_bb = pkg / 'baseband'
    modem_inc = ['-I', pkg, '-I', pkg_bb, '-I', ROOT / 'kits/Sm8550Platform',
                 '-I', ROOT / 'kits/ArmSmmu4K', '-Oz', '-Wno-error', '-w']
    modem_objects = []
    for src_name in ('FuxiModemProbe.cpp', 'FuxiModemRmtfs.cpp', 'FuxiModemTftp.cpp', 'coachz_baseband.cpp'):
        src_p = pkg_bb / src_name
        dst = OUT / ('bb_' + src_p.stem + '.o')
        compile_from_record(cxx_rec, src_p, dst, extra=modem_inc, is_cpp=True)
        modem_const_to_data(src_p.stem, dst)
        if src_p.stem == 'coachz_baseband':
            late = OUT / 'coachz_baseband.late.o'
            run([llvm / 'llvm-objcopy', '--remove-section=__DATA,__mod_init_func',
                 '--globalize-symbol=__GLOBAL__sub_I_coachz_baseband.cpp', dst, late])
            dst = late
        modem_objects.append(dst)
    # coachz_bb_pdp.cpp is #included by coachz_baseband.cpp (line 2494).
    # FuxiModemStubsUfs.c is the old-line FuxiModemStubs.c: it provides
    # native_ufs_part_ready() (firmware partition readiness) plus the GNSS
    # compatibility symbols (fuxi_gnss_display_power / fuxi_gnss_start)
    # that pinned FuxiBacklight.cpp / AdspProbe.cpp still call.
    for src_name in ('ModemGlink.c', 'modem_qrtr.c', 'fuxi_modem.c', 'fuxi_ipa.c',
                     'FuxiModemFirmware.c', 'FuxiRpmhCorner.c', 'FuxiModemStubsUfs.c'):
        src_p = pkg_bb / src_name
        dst = OUT / ('bb_' + src_p.stem + '.o')
        rec = bsd_rec if src_name in ('fuxi_modem.c', 'fuxi_ipa.c', 'FuxiModemFirmware.c') else c_rec
        compile_from_record(rec, src_p, dst, extra=modem_inc, is_cpp=False)
        modem_const_to_data(src_p.stem, dst)
        modem_objects.append(dst)
'''

PINNED_GNSS_START = "    # SM8550 MPSS GNSS / QMI LOC transport (shares ADSP IPCC + AOP QMP; publishes FuxiGnss IOService).\n"
PINNED_GNSS_END = "    for src in (\n        pkg / 'FatVolume.c',\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True)
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    root = pathlib.Path(args.root)
    problems = []

    # ---- 1. overlay baseband sources -----------------------------------------
    b64 = CI_REPO / "vendor" / "fuxi-baseband-v2.tgz.b64"
    if not b64.is_file():
        problems.append("missing %s" % b64)
    else:
        tgz = base64.b64decode(b64.read_bytes())
        with tarfile.open(fileobj=io.BytesIO(tgz), mode="r:gz") as t:
            names = t.getnames()
            assert all(n.split("/", 1)[0] in ("baseband", "compat", "stub")
                       and "/" not in n.split("/", 1)[1] for n in names), "unsafe tar member"
            compat = [n.split("/", 1)[1] for n in names if n.startswith("compat/")]
            if not args.check:
                for member in t.getmembers():
                    head, flat = member.name.split("/", 1)
                    member.name = flat
                    dest = root / "package" / ("baseband" if head in ("baseband", "stub") else "")
                    t.extract(member, dest)
        print("[bb-v2] overlaid %d baseband files + %d superset compat files into %s/package/"
              % (len(names) - len(compat), len(compat), root))
        mdt_h = root / "package" / "QcomMdt.h"
        if not mdt_h.is_file() or "qcom_mdt_metadata_from_mdt" not in mdt_h.read_text(errors="replace"):
            problems.append("QcomMdt.h missing qcom_mdt_metadata_from_mdt (compat overlay failed)")
        stub_h = root / "package" / "baseband" / "FuxiModemStubsUfs.c"
        if stub_h.is_file():
            stub_s = stub_h.read_text(errors="replace")
            for sym in ("native_ufs_part_ready", "fuxi_gnss_display_power", "fuxi_gnss_start"):
                if sym not in stub_s:
                    problems.append("FuxiModemStubsUfs.c missing %s" % sym)
        else:
            problems.append("missing FuxiModemStubsUfs.c (stub overlay failed)")
        # Static include guard: every quoted header in the baseband sources
        # must resolve under package/ or package/baseband/ (the other -I roots
        # live in the assembled CI tree, not in the source checkout).
        bbdir, pkdir = root / "package" / "baseband", root / "package"
        incs = set()
        for p in bbdir.iterdir():
            if p.suffix in (".c", ".cpp", ".h"):
                incs |= set(re.findall(r'#include\s+"([^"]+)"', p.read_text(errors="replace")))
        missing = [h for h in sorted(incs)
                   if not (pkdir / h).is_file() and not (bbdir / h).is_file()]
        if missing:
            problems.append("baseband includes unresolved in package/: %s" % ", ".join(missing))
        else:
            print("[bb-v2] static include check: %d quoted headers resolve" % len(incs))

    # ---- 2. build script compile block ---------------------------------------
    bscript = root / "scripts" / "build-fuxi-touch-hid-27.py"
    if not bscript.is_file():
        problems.append("missing %s" % bscript)
    else:
        s = bscript.read_text(encoding="utf-8")
        if MODEM_BLOCK in s:
            print("[bb-v2] build script already has the COACHZ compile block")
        else:
            i = s.find(PINNED_GNSS_START)
            j = s.find(PINNED_GNSS_END)
            if i < 0 or j <= i:
                problems.append("build script: GNSS pinned compile loop anchors not found (%d,%d)" % (i, j))
            else:
                # Static guard: every symbol MODEM_BLOCK needs must be defined
                # before the insertion point (catches variable-order bugs that
                # would otherwise only explode minutes into a CI build).
                prefix = s[:i]
                needed = ('pkg', 'ROOT', 'OUT', 'cxx_rec', 'c_rec', 'bsd_rec',
                          'compile_from_record', 'run', 'llvm')
                undef = [sym for sym in needed
                         if not re.search(r'^\s*(?:def\s+)?%s\s*(?:=|\()' % re.escape(sym),
                                          prefix, re.M)]
                if undef:
                    problems.append("MODEM_BLOCK symbols undefined before insertion: %s" % ", ".join(undef))
                s = s[:i] + MODEM_BLOCK + "\n" + s[j:]
                anchor = "        *adsp_battery_objects,\n"
                if s.count(anchor) != 1:
                    problems.append("build script: archive objects anchor not unique (%d)" % s.count(anchor))
                else:
                    s = s.replace(anchor, anchor + "        *modem_objects,\n", 1)
                    compile(s, str(bscript), "exec")
                    if not args.check:
                        bscript.write_text(s, encoding="utf-8")
                    print("[bb-v2] build script: GNSS loop replaced by Stage-7 COACHZ modem block")

    # ---- 3. lite_jobs: re-enable CommCenter, enable PosterBoard, block Astronomy
    # lite=1 writes /private/var/db/com.apple.xpc.launchd/disabled.plist before
    # launchd starts. Upstream lite_jobs lists com.apple.CommCenter first, which
    # kills the whole cellular stack: from v103 on the daemon never ran, so no
    # QMI traffic, no 460-11 registration and no signal even though COACHZ and
    # the modem firmware were loaded. The v92 build that registered 460-11 ran
    # with CommCenter alive under lite=1. Remove it so CommCenter and
    # AppleBasebandManager can drive the COACHZ bridge.
    # PosterBoard itself must run: every iOS 26/27 wallpaper (built-in or
    # photo) is rendered by a PosterBoard extension, and owner-dataprotect=1
    # makes its poster store viable. Block only the Astronomy extension
    # (AegirPoster), whose Metal tile/imageblock passes the GPU runtime refuses
    # -- that was the SIGABRT loop. Other built-in providers (Unity, Colors,
    # Gradient, Photos) can then be selected in Settings > Wallpaper.
    wd = root / "package" / "BootWatchdogPolicy.c"
    if not wd.is_file():
        problems.append("missing %s" % wd)
    else:
        s = wd.read_text(encoding="utf-8")
        wd_changed = False
        cc_old = ' "com.apple.CommCenter,"\n'
        if cc_old in s:
            s = s.replace(cc_old, "", 1)
            wd_changed = True
            print("[bb-v2] lite_jobs -= com.apple.CommCenter (cellular stack enabled)")
        elif "com.apple.CommCenter" in s:
            problems.append("BootWatchdogPolicy.c: com.apple.CommCenter not in expected lite_jobs form")
        else:
            print("[bb-v2] CommCenter already removed from lite_jobs")
        old = ' "com.apple.lskdd,com.apple.airplayd";'
        new = (' "com.apple.lskdd,com.apple.airplayd,com.apple.NanoUniverse.AegirProxyApp,"\n'
               ' "com.apple.NanoUniverse.AegirProxyApp.AegirPoster";')
        if "com.apple.NanoUniverse.AegirProxyApp.AegirPoster" in s:
            print("[bb-v2] Astronomy appex already in lite_jobs")
        elif s.count(old) == 1:
            s = s.replace(old, new, 1)
            wd_changed = True
            print("[bb-v2] lite_jobs += Astronomy (AegirPoster) only; PosterBoard stays enabled")
        else:
            problems.append("BootWatchdogPolicy.c: lite_jobs tail anchor not unique")
        if wd_changed and not args.check:
            wd.write_text(s, encoding="utf-8")
        if "com.apple.CommCenter" in s:
            problems.append("BootWatchdogPolicy.c: com.apple.CommCenter still in lite_jobs (no cellular)")
        if "com.apple.PosterBoard" in s:
            problems.append("BootWatchdogPolicy.c: PosterBoard must NOT be disabled (wallpaper)")
        if "com.apple.NanoUniverse.AegirProxyApp.AegirPoster" not in s:
            problems.append("BootWatchdogPolicy.c: Astronomy AegirPoster not disabled in lite_jobs")

    # ---- 3b. start the modem probe from HidInputProbe (missing wire-up) -----
    # The old-line tree's native_hid_input_probe() starts a kernel thread that
    # calls native_fuxi_modem_probe() when the fuxi-modem boot-arg is nonzero.
    # The pinned Mrioosts tree dropped that thread: with the injected baseband
    # sources the driver is linked but never entered (v111 serial: zero
    # FUXI_MODEM/COACHZ lines, QRTR only the ADSP's 11 services, no modem
    # node; CommCenter starts but CoreTelephony answers "Operation not
    # supported by device"). Restore the trigger, same shape as yige Stage-7.
    hp = root / "package" / "HidInputProbe.cpp"
    if not hp.is_file():
        problems.append("missing %s" % hp)
    else:
        s = hp.read_text(encoding="utf-8")
        hp_changed = False
        ext_old = 'extern "C" void fuxi_backlight_probe(void);\n'
        ext_new = (ext_old +
                   'extern "C" void native_fuxi_modem_probe(void); // FuxiModemProbe.cpp, boot-arg fuxi-modem=N\n')
        modem_block = (
            '    sheng_audio_probe();     // Dual CS35L41 + AudioReach + ShengAudio service (default audio=1; audio=0 disables), see AudioProbe.cpp\n'
            '    {\n'
            '        unsigned modemMode = 0;\n'
            '        if (PE_parse_boot_argn("fuxi-modem", &modemMode, sizeof modemMode) && modemMode != 0) {\n'
            '            thread_t modemThread = nullptr;\n'
            '            if (kernel_thread_start([](void *, wait_result_t) { native_fuxi_modem_probe(); }, nullptr, &modemThread) == KERN_SUCCESS && modemThread) {\n'
            '                thread_deallocate(modemThread);\n'
            '            }\n'
            '        }\n'
            '    }\n')
        call_re = re.compile(r'^    sheng_audio_probe\(\);[^\n]*\n', re.M)
        if "native_fuxi_modem_probe" in s:
            print("[bb-v2] HidInputProbe already starts the modem probe")
        else:
            anchor_ok = True
            if s.count(ext_old) != 1:
                problems.append("HidInputProbe.cpp: fuxi_backlight_probe extern anchor not unique")
                anchor_ok = False
            if len(call_re.findall(s)) != 1:
                problems.append("HidInputProbe.cpp: sheng_audio_probe call anchor not unique")
                anchor_ok = False
            if anchor_ok:
                s = call_re.sub(lambda m: modem_block, s, count=1)
                s = s.replace(ext_old, ext_new, 1)
                hp_changed = True
                print("[bb-v2] HidInputProbe: starts native_fuxi_modem_probe() thread (fuxi-modem!=0)")
        if hp_changed and not args.check:
            hp.write_text(s, encoding="utf-8")
        if "native_fuxi_modem_probe()" not in s or "modemMode" not in s:
            problems.append("HidInputProbe.cpp: modem probe thread missing after patch")

    # ---- 3c. board.toml: emit the /baseband ADT node (v114) -----------------
    # The pinned Mrioosts board.toml dropped the old line's [adt.baseband.*]
    # sections, so the built ADT has NO /baseband node (v113 adt payload: zero
    # 'baseband' bytes). coachz_baseband.cpp publishes AppleBaseband by copying
    # the properties of IODeviceTree:/baseband, and libTelephonyBaseband only
    # finds/opens the controller when that node carries "config": v113 log
    # "AppleBaseband took 0 properties from IODeviceTree:/baseband (config
    # MISSING)" -> ABM never opens the baseband (no host DMS operating-mode
    # request; v102 had "host cid 5 msg 0x2d request mode -1"), CommCenter
    # stays alive but every CoreTelephony call fails 1:19 "Operation not
    # supported by device" and there is no subscription. Values are verbatim
    # from Apple's iOS 27 DeviceTree.v57ap.im4p (24A446): device_type,
    # compatible, class, default-options, config (+ implicit name = 6 props,
    # matching v102's "took 6 properties ... (config present)").
    # UniXNU's current devicetree.py emits any extra [adt.<name>] platform
    # table as a child node, so no generator patch is needed.
    bt = root / "board.toml"
    if not bt.is_file():
        problems.append("missing %s" % bt)
    else:
        s = bt.read_text(encoding="utf-8")
        bb_block = (
            '# fuxi baseband step 1: /baseband ADT node from Apple iOS 27 DeviceTree.v57ap (24A446).\n'
            '# _LimitLoadToDeviceTree baseband for the CommCenter job; AppleBaseband needs "config"\n'
            '# or ABM never opens the controller ("config MISSING" -> CoreTelephony 1:19).\n'
            '[adt.baseband.string]\n'
            'device_type = "baseband"\n'
            'compatible = "baseband,n41"\n'
            '\n'
            '[adt.baseband.u32]\n'
            'class = 3\n'
            '"default-options" = 4\n'
            '\n'
            '[adt.baseband.bytes]\n'
            'config = "fa000000f401000000000000e8030000640000006400000000000000000000000000000064000000"\n'
            '\n')
        anchor = "[adt.buttons.string]\n"
        if "[adt.baseband.string]" in s:
            print("[bb-v2] board.toml: /baseband ADT node already present")
        elif s.count(anchor) == 1:
            s = s.replace(anchor, bb_block + anchor, 1)
            if not args.check:
                bt.write_text(s, encoding="utf-8")
            print("[bb-v2] board.toml: + /baseband ADT node (config present, ABM can open AppleBaseband)")
        else:
            problems.append("board.toml: adt.buttons.string anchor not unique")
        try:
            import tomllib as _tomllib
            _doc = _tomllib.loads(bt.read_text(encoding="utf-8") if not args.check else s)
            _bb = _doc.get("adt", {}).get("baseband", {})
            if _bb.get("bytes", {}).get("config") != "fa000000f401000000000000e8030000640000006400000000000000000000000000000064000000":
                problems.append("board.toml: adt.baseband config missing after patch")
            if _bb.get("string", {}).get("compatible") != "baseband,n41":
                problems.append("board.toml: adt.baseband compatible missing after patch")
        except Exception as exc:
            problems.append("board.toml: baseband ADT node does not parse (%s)" % exc)

    # ---- 3d. board.toml: the six cellular text_fixups (v115) ----------------
    # v114 proved the /baseband ADT node works (AppleBaseband "took 6
    # properties (config present)", all 22 baseband services publish, Settings
    # shows the Cellular pane) but there is still no signal: abm-helper never
    # starts, COACHZ runs its boot operating-mode handshake unassisted and
    # parks in low power ("operating mode after the boot: 0 (error 0x4a)"),
    # every signal query answers error 74. Root cause: the pinned board.toml
    # carries only the QuartzCore/audio text_fixups; the old line's six
    # cellular ones were never ported. They are (yige-baseband-tree/board.toml,
    # proven on v102 with the same SIM card_state=2 inserted=0):
    #   - dyld_shared_cache_arm64e.19+0x4fb23f0  capabilities::abs::shouldBoot()
    #     -> "mov w0,#0; ret": BootModule::boot_sync takes Apple's "Faking
    #     bootup" path instead of blocking on a real baseband boot.
    #   - dyld_shared_cache_arm64e.19+0x4fb2448  capabilities::abs::
    #     shouldBlockResets() -> "mov w0,#1; ret": blocks kCarrierBundleChange
    #     / Crash Recovery resets (test only).
    #   - CommCenter+0x8e1dc   handleiRatChanged: nop the cbz w8 online-check
    #     (0x68040034 -> 1f2003d5) so the kDataContextBB iRat event is handled
    #     even when the baseband comes online after the event fired.
    #   - CommCenter+0xc8c63c  triggeriRatChangeEvent: nop the b.eq skip
    #     (0x20040054 -> 1f2003d5) so every appType (data included) is re-sent
    #     once the baseband is online.
    #   - CommCenter+0x93504/+0x96390  Internet PDP postponement guards:
    #     cbz -> b +0x10 (0x80000034 -> 04000014) so the context is never
    #     blocked waiting for an Apple postponement ticket we do not have.
    CELL_FIXUPS = (
        '# fuxi baseband step 2: the six cellular text_fixups (v102-proven).\n'
        '# Without them ABM opens /baseband but never starts abm-helper: COACHZ parks\n'
        '# in low power and every signal query answers error 74 (see v114 serial).\n'
        '# Claude 12-11: capabilities::abs::shouldBoot() (dyld .19+0x4fb23f0) -> 0,\n'
        '# so BootModule::boot_sync takes the "Faking bootup" path.\n'
        '  "dyld_shared_cache_arm64e.19,4fb23f0,28f60cf008211f91,00008052c0035fd6",\n'
        '# Claude 12-11: capabilities::abs::shouldBlockResets() (dyld .19+0x4fb2448)\n'
        '# -> 1, blocking carrier-bundle / crash-recovery resets (test only).\n'
        '  "dyld_shared_cache_arm64e.19,4fb2448,28f60cf008411f91,20008052c0035fd6",\n'
        '# Claude 12-12: CommCenter handleiRatChanged: nop the baseband-online\n'
        '# check (cbz w8 -> nop) so the kDataContextBB iRat event is always handled.\n'
        '  "CommCenter,8e1dc,68040034,1f2003d5",\n'
        '# Claude 12-12: CommCenter triggeriRatChangeEvent: nop the b.eq skip so\n'
        '# the transport override re-sends every appType incl. data.\n'
        '  "CommCenter,c8c63c,20040054,1f2003d5",\n'
        '# Claude 12-13: Internet PDP postponement guards -> b +0x10 (never block;\n'
        '# without an Apple postponement ticket they block the Internet context).\n'
        '  "CommCenter,93504,80000034,04000014",\n'
        '  "CommCenter,96390,80000034,04000014",\n')
    CELL_FIXUP_ENTRIES = (
        "dyld_shared_cache_arm64e.19,4fb23f0,28f60cf008211f91,00008052c0035fd6",
        "dyld_shared_cache_arm64e.19,4fb2448,28f60cf008411f91,20008052c0035fd6",
        "CommCenter,8e1dc,68040034,1f2003d5",
        "CommCenter,c8c63c,20040054,1f2003d5",
        "CommCenter,93504,80000034,04000014",
        "CommCenter,96390,80000034,04000014",
    )
    bt2 = root / "board.toml"
    if not bt2.is_file():
        problems.append("missing %s" % bt2)
    else:
        s = bt2.read_text(encoding="utf-8")
        anchor = "text_fixups = [\n"
        if '"CommCenter,8e1dc,68040034,1f2003d5"' in s:
            print("[bb-v2] board.toml: cellular text_fixups already present")
        elif s.count(anchor) == 1:
            s = s.replace(anchor, anchor + CELL_FIXUPS, 1)
            if not args.check:
                bt2.write_text(s, encoding="utf-8")
            print("[bb-v2] board.toml: + 6 cellular text_fixups (ABM/CommCenter signal path)")
        else:
            problems.append("board.toml: text_fixups anchor not unique (%d)" % s.count(anchor))
        try:
            import tomllib as _tomllib
            _doc = _tomllib.loads(bt2.read_text(encoding="utf-8") if not args.check else s)
            _tf = _doc.get("payload", {}).get("text_fixups", [])
            for entry in CELL_FIXUP_ENTRIES:
                if entry not in _tf:
                    problems.append("board.toml: text_fixup missing after patch: %s" % entry)
        except Exception as exc:
            problems.append("board.toml: text_fixups do not parse (%s)" % exc)

    # ---- 3e. AdspProbe.cpp: shared-IPCC dual mode (v115 battery fix) --------
    # The baseband overlay's FuxiModemProbe owns SPI 229 (kSpiIpcc) and
    # forwards every IPCC id to fuxi_adsp_ipcc_id; AdspProbe in turn forwards
    # to fuxi_modem_ipcc_id from its own ipccIrq when it wins the attach.
    # The pinned AdspProbe.cpp broke one half of that contract:
    #   1. attachIrqs() fails hard on any rc from armcpu_spi_attach except
    #      kIOReturnNotReady, so when FuxiModemProbe attached first the whole
    #      ADSP bring-up dies at StDoorbells with rc = kIOReturnExclusiveAccess
    #      (0xe00002c5 = -536870203; v114: "[fuxi-adsp] st -5 err -536870203
    #      irq 0 qmp 0x1f00") and battery/sensors never get data.
    #   2. it never defines the strong fuxi_adsp_ipcc_id, so the ids that
    #      FuxiModemProbe forwards land in that file's weak no-op stub.
    # Both pieces are restored verbatim from yige-baseband-tree/package/
    # AdspProbe.cpp (v102: "[fuxi-adsp] st 13 err 0 irq 301", "[fuxi-battery]
    # ... valid 0x3fffffff", "[sensors] found=6"). The new export goes at file
    # scope next to fuxi_adsp_qmp_send() (which already calls wake() from
    # there), NOT inside the anonymous namespace, so it has external linkage
    # and overrides the weak stub.
    adsp = root / "package" / "AdspProbe.cpp"
    if not adsp.is_file():
        problems.append("missing %s" % adsp)
    else:
        s = adsp.read_text(encoding="utf-8")
        adsp_changed = False
        fail_old = "    if (rc) {fail(StDoorbells, rc); return false;}\n"
        fail_new = ("    if (rc == (int)kIOReturnExclusiveAccess) rc = 0;"
                    "  // FuxiModemProbe holds SPI 229 and forwards via fuxi_adsp_ipcc_id\n"
                    + fail_old)
        if "kIOReturnExclusiveAccess) rc = 0" in s:
            print("[bb-v2] AdspProbe.cpp: ExclusiveAccess tolerance already present")
        elif s.count(fail_old) == 1:
            s = s.replace(fail_old, fail_new, 1)
            adsp_changed = True
            print("[bb-v2] AdspProbe.cpp: attachIrqs tolerates ExclusiveAccess (FuxiModemProbe owns SPI 229)")
        else:
            problems.append("AdspProbe.cpp: attachIrqs fail(StDoorbells) anchor not unique (%d)" % s.count(fail_old))
        hook = (
            '// Shared-IPCC receive hook (v115): FuxiModemProbe owns SPI 229 and forwards\n'
            '// every IPCC id here (its fuxi_adsp_ipcc_id is only a weak no-op stub).\n'
            '// Same event map as ipccIrq above; file scope so the symbol is external.\n'
            'extern "C" void fuxi_adsp_ipcc_id(uint32_t id) {\n'
            '    uint32_t bits = 0;\n'
            '    if (id == qcom_ipcc_id(QCOM_IPCC_CLIENT_LPASS, QCOM_IPCC_SIGNAL_SMP2P)) bits = kEvSmp2p;\n'
            '    else if (id == qcom_ipcc_id(QCOM_IPCC_CLIENT_LPASS, QCOM_IPCC_SIGNAL_GLINK_QMP)) bits = kEvGlink;\n'
            '    else if (id == qcom_ipcc_id(QCOM_IPCC_CLIENT_AOP, QCOM_IPCC_SIGNAL_GLINK_QMP)) bits = kEvAop;\n'
            '    else return;\n'
            '    native_adsp_stats[2] = native_adsp_stats[2] + 1;\n'
            '    wake(bits);\n'
            '}\n'
            '\n')
        qmp_anchor = 'extern "C" int fuxi_adsp_qmp_send(const char *msg) {'
        if 'extern "C" void fuxi_adsp_ipcc_id(uint32_t id) {' in s:
            print("[bb-v2] AdspProbe.cpp: fuxi_adsp_ipcc_id hook already present")
        elif s.count(qmp_anchor) == 1:
            s = s.replace(qmp_anchor, hook + qmp_anchor, 1)
            adsp_changed = True
            print("[bb-v2] AdspProbe.cpp: + strong fuxi_adsp_ipcc_id event hook (battery/sensor IRQ path)")
        else:
            problems.append("AdspProbe.cpp: fuxi_adsp_qmp_send anchor not unique (%d)" % s.count(qmp_anchor))
        if adsp_changed and not args.check:
            adsp.write_text(s, encoding="utf-8")
        if 'extern "C" void fuxi_adsp_ipcc_id(uint32_t id) {' not in s:
            problems.append("AdspProbe.cpp: fuxi_adsp_ipcc_id hook missing after patch")
        if "kIOReturnExclusiveAccess) rc = 0" not in s:
            problems.append("AdspProbe.cpp: ExclusiveAccess tolerance missing after patch")

    # ---- 3f. AdrenoMetal bridge: soft-ignore tile/imageblock pass fields ----
    # AegirPoster (the Astronomy wallpaper extension) sets tileWidth/tileHeight/
    # imageblockSampleLength/threadgroupMemoryLength on its render pass
    # descriptors. nmb_render_encoder_new in drivers/AdrenoMetal/bridge/
    # NativeMetalObjects.rs (built into the GPU addon) refused the whole encoder
    # with Err("upstream runtime does not implement tile/imageblock render-pass
    # fields") -> "[fuxi-metal-refuse] ... #1: renderCommandEncoder: upstream
    # runtime does not implement tile/imageblock render-pass fields" -> SIGABRT
    # -> PosterBoard re-spawns the extension (13 corpse storms in v114) ->
    # SBRestartManager respring -> DPU flips stop (the desktop freeze).
    # The refused fields were never copied into the runtime's pass descriptor
    # anyway (Metal's defaults are 0), so ignoring them is behavior-preserving
    # for every app that renders today; only the hard refusal goes away. Tile
    # SHADER draws keep their own "does not implement tile shaders" refusals,
    # so a real tile pipeline still fails loudly, one draw in, not once per pass.
    # The bridge wrapper is NOT covered by check-metal2vulkan-pin.py (that pin
    # guards the translated metal2vulkan runtime source, not this ABI shim).
    # This edit lives outside --root: the bridge is checked out as
    # <workspace>/UniXNU/drivers/AdrenoMetal (submodule of Mrioosts/UniXNU).
    bridge = CI_REPO / "UniXNU" / "drivers" / "AdrenoMetal" / "bridge" / "NativeMetalObjects.rs"
    if not bridge.is_file():
        problems.append("missing %s (AdrenoMetal bridge checkout)" % bridge)
    else:
        s = bridge.read_text(encoding="utf-8")
        refuse_old = (
            '        if d.tile_width != 0 || d.tile_height != 0 || d.imageblock_sample_length != 0 || d.threadgroup_memory_length != 0 {\n'
            '            return Err("upstream runtime does not implement tile/imageblock render-pass fields".into());\n'
            '        }\n')
        refuse_new = (
            '        // v116 fuxi: AegirPoster sets these; refusing the encoder SIGABRT-looped\n'
            '        // PosterBoard until the screen pipeline froze (v114 "Too many corpses").\n'
            '        // The pass descriptor never carried the fields (Metal defaults are 0), so\n'
            '        // ignore them; tile shader draws still refuse separately per draw call.\n'
            '        if d.tile_width != 0 || d.tile_height != 0 || d.imageblock_sample_length != 0 || d.threadgroup_memory_length != 0 {\n'
            '            static WARNED: std::sync::Once = std::sync::Once::new();\n'
            '            WARNED.call_once(|| {\n'
            '                eprintln!("{} render pass: ignoring tile/imageblock fields (w={} h={} ib={} tg={})",\n'
            '                          diagnostic_stamp(), d.tile_width, d.tile_height,\n'
            '                          d.imageblock_sample_length, d.threadgroup_memory_length);\n'
            '            });\n'
            '        }\n')
        marker = "ignoring tile/imageblock fields"
        if marker in s:
            print("[bb-v2] AdrenoMetal bridge: tile/imageblock fields already ignored")
        elif s.count(refuse_old) == 1:
            s = s.replace(refuse_old, refuse_new, 1)
            if not args.check:
                bridge.write_text(s, encoding="utf-8")
            print("[bb-v2] AdrenoMetal bridge: tile/imageblock pass fields -> warn-and-ignore (AegirPoster SIGABRT loop)")
        else:
            problems.append("AdrenoMetal bridge: tile/imageblock refuse anchor not unique (%d)" % s.count(refuse_old))
        if marker not in s:
            problems.append("AdrenoMetal bridge: tile/imageblock ignore missing after patch")
        if "upstream runtime does not implement tile/imageblock render-pass fields" in s:
            problems.append("AdrenoMetal bridge: hard tile/imageblock refuse still present after patch")

    # ---- 4. /private/var/vm + py3.15 plistlib fix in early Data seed --------
    # Apply both edits to the in-memory buffer and write ONCE (two write_text
    # calls would clobber each other).
    seed = root / "scripts" / "prepare-fuxi-data-seed.py"
    if not seed.is_file():
        problems.append("missing %s" % seed)
    else:
        s = seed.read_text(encoding="utf-8")
        seed_changed = False
        old = "                        'containers/Shared/SystemGroup', 'containers/Temp',\n"
        new = old + "                        'vm',\n"
        if "'vm'," in s:
            print("[bb-v2] /private/var/vm already in data seed")
        elif s.count(old) == 1:
            s = s.replace(old, new, 1)
            seed_changed = True
            print("[bb-v2] data seed: + /private/var/vm (fixes swapfile creation)")
        else:
            problems.append("prepare-fuxi-data-seed.py: mkdir list anchor not unique")

        # Python 3.15's plistlib rejects offset-aware datetimes when serializing
        # binary plists ("can't subtract offset-naive and offset-aware datetimes").
        # Apple plists have no timezone field; naive datetime is the UTC value.
        dt_old = "SetupLastExit=datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc),"
        dt_new = "SetupLastExit=datetime.datetime(2026, 1, 1),"
        if dt_new in s:
            print("[bb-v2] data seed: SetupLastExit already naive")
        elif s.count(dt_old) == 1:
            s = s.replace(dt_old, dt_new, 1)
            seed_changed = True
            print("[bb-v2] data seed: SetupLastExit naive datetime (py3.15 plistlib fix)")
        else:
            problems.append("prepare-fuxi-data-seed.py: SetupLastExit anchor not unique")

        if seed_changed and not args.check:
            seed.write_text(s, encoding="utf-8")

    # ---- 5. weak stub for fuxi_modem_diag_resources in BootUsbDebugGlue.c ----
    # The old-line FuxiModemProbe.cpp defines the real fuxi_modem_diag_resources
    # (reads native_fuxi_modem_stats). Pinned BootUsbDebugGlue.c defines a strong
    # stub returning 0; old-line BootUsbDebugGlue.c marks it __attribute__((weak))
    # so the probe's definition wins without a duplicate-symbol link error.
    glue = root / "package" / "BootUsbDebugGlue.c"
    if not glue.is_file():
        problems.append("missing %s" % glue)
    else:
        s = glue.read_text(encoding="utf-8")
        old = "unsigned int\nfuxi_modem_diag_resources(void)\n"
        new = "__attribute__((weak)) unsigned int\nfuxi_modem_diag_resources(void)\n"
        if "__attribute__((weak)) unsigned int\nfuxi_modem_diag_resources(void)" in s:
            print("[bb-v2] BootUsbDebugGlue.c: fuxi_modem_diag_resources already weak")
        elif s.count(old) == 1:
            if not args.check:
                glue.write_text(s.replace(old, new, 1), encoding="utf-8")
            print("[bb-v2] BootUsbDebugGlue.c: fuxi_modem_diag_resources -> weak (real definition in FuxiModemProbe.cpp)")
        else:
            problems.append("BootUsbDebugGlue.c: fuxi_modem_diag_resources anchor not unique")
        # Static duplicate-definition guard for the known cross-layer symbols.
        probe = root / "package" / "baseband" / "FuxiModemProbe.cpp"
        if not probe.is_file() or "fuxi_modem_diag_resources(void)" not in probe.read_text(errors="replace"):
            problems.append("FuxiModemProbe.cpp missing strong fuxi_modem_diag_resources")
        if "__attribute__((weak)) unsigned int\nfuxi_modem_diag_resources(void)" not in glue.read_text(encoding="utf-8"):
            problems.append("BootUsbDebugGlue.c fuxi_modem_diag_resources is not weak (would duplicate)")

    if problems:
        for p in problems:
            print("[bb-v2] FAIL " + p, file=sys.stderr)
        return 2
    print("[bb-v2] OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
