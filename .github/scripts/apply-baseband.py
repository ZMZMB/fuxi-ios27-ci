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

# V72's fileset leaves only 0xba8000 bytes between the last retained kext and
# the original __DATA mapping for native __TEXT_EXEC + __KLD.  The baseband
# archive is -force_load'ed and overfills it.  Trimming sources cannot help
# (the gap is fixed by the original kernelcache) and moving __DATA collides
# with the retained kext data that follows it.  emit_images computes the
# dependency closure before rebase_collection, so drop the highest-addressed
# retained kexts there until the window fits; --allow-missing binds any pairing
# into a dropped kext to the panic stub.  Injected into fileset_emit.py.
WINDOW_FIX = r'''    roots = list(roots)
    code_seg = next(s for s in cache.segments if s['name'] == '__TEXT_EXEC')
    data_va = next(s for s in cache.segments if s['name'] == '__DATA')['va']
    native_text = next(s for s in native.segments if s['name'] == '__TEXT_EXEC')['size']
    native_kld = next(s for s in native.segments if s['name'] == '__KLD')['size']
    need = ((native_text + PAGE - 1) // PAGE) * PAGE + native_kld
    dropped_roots = []
    prev_end = None
    for _ in range(64):
        closure = dependency_closure(cache, roots)
        tops = []
        for name, (_, offset) in cache.entries.items():
            if name == 'com.apple.kernel' or name not in closure:
                continue
            for segment in Image(cache.data, offset).segments:
                if not segment['size'] or segment['name'] == '__LINKEDIT':
                    continue
                if code_seg['va'] <= segment['va'] < code_seg['va'] + code_seg['size']:
                    tops.append((segment['va'] + segment['size'], name))
        end_kept = max([code_seg['va']] + [e for e, _ in tops])
        avail = data_va - ((end_kept + PAGE - 1) // PAGE) * PAGE
        print('fuxi-window: need=%#x avail=%#x end_kept=%#x dropped=%d'
              % (need, avail, end_kept, len(dropped_roots)), flush=True)
        if need <= avail:
            break
        if prev_end is not None and end_kept >= prev_end:
            raise ValueError('fuxi: dropping a trailing kext did not widen the window')
        prev_end = end_kept
        if not tops:
            raise ValueError('fuxi: no retained kext left to drop')
        victim = max(tops)[1]
        if victim in roots:
            roots.remove(victim)
        roots.append('!' + victim)
        dropped_roots.append(victim)
    else:
        raise ValueError('fuxi: could not widen the native code window')
    print('fuxi-window: final window %#x, dropped roots: %s'
          % (avail, ', '.join(dropped_roots) or 'none'), flush=True)
'''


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
    # fuxi_modem_diag_resources(). FuxiModemLite.cpp supplies the implementation the
    # USB channel reads, so make the stock one weak to avoid a duplicate-symbol
    # error; the strong definition in the touch-hid archive wins.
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

    # 8. Print the exact layout numbers.  The window itself is widened in step 9;
    # this patch keeps the stock placement and just makes every run diagnosable.
    layout = XNU / 'kits' / 'XnuPrelink' / 'fileset_layout.py'
    assert layout.is_file(), f'XnuPrelink layout missing: {layout}'
    layout_text = layout.read_text(encoding='utf-8')
    old_block = """        code = self.roots['__TEXT_EXEC']
        end_kept = max([code['va']] + [end for begin, end in self.occupied
                                      if code['va'] <= begin < code['va'] + code['size']])
        self.reserve('__TEXT_EXEC', align(end_kept))
        self.reserve('__KLD', align(self.end('__TEXT_EXEC')))
        self.reserve('__LAST', self.end('__KLD'))
        code_end = self.end('__KLD')
        # The old kernel boot segment and prelink XML are replaceable, provided
        # no retained kext uses them. Move XML into its own mapping below.
        if code_end > self.roots['__DATA']['va']:
            raise ValueError('Native code would collide with collection data')
"""
    new_block = """        code = self.roots['__TEXT_EXEC']
        end_kept = max([code['va']] + [end for begin, end in self.occupied
                                      if code['va'] <= begin < code['va'] + code['size']])
        text_size = self.segment('__TEXT_EXEC')['size']
        kld_size = self.segment('__KLD')['size']
        data_va = self.roots['__DATA']['va']
        start = align(end_kept)
        print('fuxi-layout: start=%#x text=%#x kld=%#x end=%#x data=%#x window=%#x'
              % (start, text_size, kld_size, align(start + text_size) + kld_size,
                 data_va, data_va - start), flush=True)
        self.reserve('__TEXT_EXEC', start)
        self.reserve('__KLD', align(self.end('__TEXT_EXEC')))
        self.reserve('__LAST', self.end('__KLD'))
        code_end = self.end('__KLD')
        # The old kernel boot segment and prelink XML are replaceable, provided
        # no retained kext uses them. Move XML into its own mapping below.
        if code_end > self.roots['__DATA']['va']:
            raise ValueError('Native code would collide with collection data')
"""
    if 'fuxi-layout' not in layout_text:
        assert old_block in layout_text, 'fileset_layout.py: Layout.__init__ anchor missing'
        write(layout, layout_text.replace(old_block, new_block, 1))
        print('baseband: XnuPrelink layout diagnostics installed')
    else:
        print('baseband: XnuPrelink layout already patched')

    # 9. Widen the window itself, before the collection metadata is rebased.
    emit = XNU / 'kits' / 'XnuPrelink' / 'fileset_emit.py'
    assert emit.is_file(), f'XnuPrelink emitter missing: {emit}'
    emit_text = emit.read_text(encoding='utf-8')
    anchor = "    closure = dependency_closure(cache, roots)\n"
    assert anchor in emit_text, 'fileset_emit.py: closure anchor missing'
    if 'fuxi-window' not in emit_text:
        write(emit, emit_text.replace(anchor, anchor + WINDOW_FIX, 1))
        print('baseband: XnuPrelink closure widened for the baseband archive')
    else:
        print('baseband: XnuPrelink closure already patched')


if __name__ == '__main__':
    main()
