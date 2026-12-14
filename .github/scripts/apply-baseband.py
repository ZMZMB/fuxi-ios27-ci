#!/usr/bin/env python3
"""Fold the 2026-12-14 baseband porting bundle into the V72 build tree.

Runs in the CI checkout after every stock adaptation step and immediately
before scripts/package.sh. Everything it changes is local to the runner.
"""
import pathlib
import tomllib

ROOT = pathlib.Path(__file__).resolve().parents[2]   # ci-baseband checkout
WORK = ROOT.parent                                  # GITHUB_WORKSPACE
TREE = WORK / 'UniXNU-fuxi'
XNU = WORK / 'UniXNU'
BUNDLE = ROOT / '.github' / 'baseband'

# The cmdline budget is 994 B for the data partition used by this device.
# Shorten the IPA knob names the way the bundle's README suggests; the C
# sources are rewritten with the same map below.
RENAMES = {
    'sheng-ipa-fw': 'sif',
    'fuxi-ipa-hs': 'fih',
    'fuxi-ipa-smp2p': 'fis',
    'sheng-ipa-hw': 'sih',
    'fuxi-ipa-data': 'fid',
    'fuxi-ipa-txstatus': 'fit',
}
BB_ARGS = ['fuxi-modem=15', 'fuxi-cc=1', 'sif=1', 'fih=1', 'fis=1', 'sih=1', 'fid=1', 'fit=0']
DROP_FIRST = ['sched_preemption_disable_debug_mode=0', '-no_slto_panic']
DROP_MORE = ['kt_fixed_zones=120', 'jetsam-min-mb=128', 'vm_compressor=2',
             'bluetooth=1', 'appsync=1', 'lite=1']
PATCHES = ['fuxi-baseband-fw-mount.patch', 'fuxi-vmm-present-proc-filter.patch']
FIXUPS = [
    'CommCenter,8e1dc,68040034,1f2003d5',
    'CommCenter,c8c63c,20040054,1f2003d5',
    'CommCenter,93504,80000034,04000014',
    'CommCenter,96390,80000034,04000014',
]


def section(text, header):
    start = text.index(header)
    end = text.index('\n]', start)
    return start, end, text[start:end]


def write(path, text):
    path.write_text(text, encoding='utf-8')


def main():
    # 1. Baseband sources, with the shortened boot-arg names baked in.
    src = BUNDLE / 'package'
    dst = TREE / 'package'
    files = sorted(src.iterdir())
    for f in files:
        data = f.read_bytes()
        if f.suffix in ('.c', '.h', '.cpp', '.m', '.mm'):
            for old, new in RENAMES.items():
                data = data.replace(old.encode(), new.encode())
        (dst / f.name).write_bytes(data)
    print(f'baseband: staged {len(files)} source files into package/')

    # 2. XNU patches and their series entries.
    patch_dir = TREE / 'patches' / 'xnu'
    series_path = patch_dir / 'series'
    series = series_path.read_text(encoding='utf-8')
    for name in PATCHES:
        (patch_dir / name).write_bytes((BUNDLE / 'patches' / 'xnu' / name).read_bytes())
        if name not in series.splitlines():
            series = series.rstrip('\r\n') + '\n' + name + '\n'
            print(f'baseband: series += {name}')
        else:
            print(f'baseband: series already has {name}')
    write(series_path, series)

    # 3. touch-hid archive: compile the baseband objects and link them in.
    script = TREE / 'scripts' / 'build-fuxi-touch-hid-27.py'
    s = script.read_text(encoding='utf-8')
    block = (BUNDLE / 'build-block.txt').read_text(encoding='utf-8')
    if 'FUXI_MODEM_CONST_TO_DATA' not in s:
        anchor = '    c_objects = []\n'
        assert anchor in s, 'touch-hid script: c_objects anchor missing'
        s = s.replace(anchor, block + anchor, 1)
        print('baseband: touch-hid compile block inserted')
    if '*modem_objects,' not in s:
        anchor = '        *bt_objects,\n    ]\n'
        assert anchor in s, 'touch-hid script: objects anchor missing'
        s = s.replace(anchor, '        *bt_objects,\n        *modem_objects,\n    ]\n', 1)
        print('baseband: modem_objects added to archive')
    write(script, s)

    # 4. board.toml: CommCenter text fixups and the /baseband DT node.
    board = TREE / 'board.toml'
    text = board.read_text(encoding='utf-8')
    start, end, seg = section(text, 'text_fixups = [')
    for fix in FIXUPS:
        line = f'  "{fix}",'
        if line not in seg:
            seg += '\n' + line
            print(f'baseband: text_fixups += {fix}')
    text = text[:start] + seg + text[end:]
    if '[adt.baseband.string]' not in text:
        adt = (BUNDLE / 'board-baseband.txt').read_text(encoding='utf-8')
        anchor = '[adt.buttons.string]'
        assert anchor in text, 'board.toml: adt.buttons anchor missing'
        text = text.replace(anchor, adt + anchor, 1)
        print('baseband: /baseband device-tree node added')
    if 'udid-version' not in text:
        anchor = '[adt.product.u32]'
        assert anchor in text, 'board.toml: adt.product.u32 anchor missing'
        text = text.replace(anchor, anchor + '\n"udid-version" = 2', 1)
        print('baseband: /product udid-version=2 added')

    # 5. Kernel args: replace the stage-2 fuxi-modem=1 knob and add the IPA knobs.
    start, end, seg = section(text, 'kernel_args = [')
    lines = seg.splitlines()
    keep = []
    for line in lines:
        val = line.strip().strip('",')
        if val.split('=', 1)[0] in {
            'fuxi-modem', 'fuxi-cc', 'sif', 'fih', 'fis', 'sih', 'fid', 'fit',
        } or val in DROP_FIRST:
            continue
        keep.append(line)
    anchor = None
    for candidate in ('  "sheng-video=0",', '  "qcom-usb-debug=1",', '  "usb=1",'):
        if candidate in keep:
            anchor = candidate
            break
    assert anchor is not None, 'kernel_args: no anchor for baseband args'
    i = keep.index(anchor) + 1
    keep[i:i] = [f'  "{a}",' for a in BB_ARGS]
    seg = '\n'.join(keep)
    text = text[:start] + seg + text[end:]
    write(board, text)

    def cmdline():
        return ' '.join(tomllib.loads(text)['payload']['kernel_args'])

    for drop in DROP_MORE:
        if len(cmdline()) <= 994:
            break
        needle = f'  "{drop}",\n'
        if needle in text:
            text = text.replace(needle, '', 1)
            print(f'baseband: dropped {drop} to fit cmdline')
    write(board, text)
    cmd = cmdline()
    print(f'baseband: kernel_args={len(cmd)}/994 B')
    assert len(cmd) <= 994, f'kernel_args still too long: {len(cmd)} B'
    assert 'disable-watchdogd=1' in cmd and 'use_contiguous_hint=0' in cmd

    # 6. Resolve the diag_resources symbol clash with the stock usb-debug glue.
    # BootUsbDebugGlue.c (compiled into libQcomXnuUsbDebug.a) supplies a placeholder
    # fuxi_modem_diag_resources() that just returns 0. The baseband probe now supplies
    # the real one, so two strong definitions collide at the final kernel link.
    # Make the stock one weak so the baseband implementation overrides it.
    glue = TREE / 'package' / 'BootUsbDebugGlue.c'
    g = glue.read_text(encoding='utf-8')
    weak_decl = 'unsigned int __attribute__((weak))\nfuxi_modem_diag_resources(void)\n{'
    strong_decl = 'unsigned int\nfuxi_modem_diag_resources(void)\n{'
    if strong_decl in g:
        g = g.replace(strong_decl, weak_decl, 1)
        write(glue, g)
        print('baseband: weakened BootUsbDebugGlue fuxi_modem_diag_resources stub')
    elif weak_decl not in g:
        raise AssertionError('BootUsbDebugGlue.c: diag_resources definition not found')

    # 7. The ADT builder in the base UniXNU checkout only emits four nodes.
    dt = XNU / 'scripts' / 'unixnu' / 'devicetree.py'
    d = dt.read_text(encoding='utf-8')
    old = "('defaults', 'options', 'product', 'buttons')"
    new = "('defaults', 'options', 'product', 'buttons', 'baseband')"
    if old in d:
        dt.write_text(d.replace(old, new, 1), encoding='utf-8')
        print('baseband: devicetree.py emits /baseband')


if __name__ == '__main__':
    main()
