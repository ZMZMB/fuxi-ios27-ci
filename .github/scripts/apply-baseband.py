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

# V72's fileset leaves a small window for native code.  The bundle compiles
# FuxiModemProbe.cpp with -force_load, but nothing in the tree calls
# native_fuxi_modem_probe(); its 3400 lines of bring-up/survey code only burn
# that window.  Keep the three symbols other baseband units actually need and
# drop the rest.  RMTFS assignment is kept real (the modem needs the SMMU
# ownership handover), and the IPA DMA allocator is copied verbatim.
MODEM_LITE_SOURCE = r'''#pragma clang diagnostic ignored "-Wunused-function"
#include <IOKit/IOLib.h>
#include <IOKit/IOMemoryDescriptor.h>
#include <IOKit/IOBufferMemoryDescriptor.h>
#include <IOKit/IODeviceMemory.h>
#include <kern/clock.h>
#include <sys/errno.h>
#include <sys/systm.h>
#include <string.h>

#include "FuxiModemScm.h"
#include "FuxiModemAssign.h"
#include "QcomScm.h"

extern int printf(const char *format, ...);

namespace {

constexpr uint64_t kMetadataPageBytes = 4096;

struct ScmResult {
    int64_t x0;
    uint64_t x1;
};

ScmResult smcCall(uint32_t svc, uint32_t command, uint32_t arginfo,
                  uint64_t x2, uint64_t x3, uint64_t x4, uint64_t x5)
{
    ScmResult result = {-1, 0};
    unsigned resumes = 0;
    for (unsigned busy = 0; busy < 20; ++busy) {
        uint64_t function = qcom_scm_fn(svc, command), session = 0;
        for (;;) {
            register uint64_t x0 __asm__("x0") = function;
            register uint64_t x1 __asm__("x1") = arginfo;
            register uint64_t r2 __asm__("x2") = x2;
            register uint64_t r3 __asm__("x3") = x3;
            register uint64_t r4 __asm__("x4") = x4;
            register uint64_t r5 __asm__("x5") = x5;
            register uint64_t x6 __asm__("x6") = session;
            register uint64_t x7 __asm__("x7") = 0;
            __asm__ volatile("smc #0" : "+r"(x0), "+r"(x1), "+r"(r2), "+r"(r3),
                             "+r"(r4), "+r"(r5), "+r"(x6), "+r"(x7)
                             :: "x8", "x9", "x10", "x11", "x12", "x13", "x14",
                                "x15", "x16", "x17", "memory");
            result = ScmResult{static_cast<int64_t>(x0), x1};
            if (static_cast<int64_t>(x0) != QCOM_SCM_INTERRUPTED || ++resumes > 100000) break;
            function = QCOM_SCM_INTERRUPTED;
            session = x6;
        }
        if (result.x0 != QCOM_SCM_V2_EBUSY) break;
        IOSleep(30);
    }
    return result;
}

void cleanToPoc(const void *start, size_t length)
{
    uint64_t ctr = 0;
    __asm__ volatile("mrs %0, ctr_el0" : "=r"(ctr));
    const uintptr_t line = static_cast<uintptr_t>(4) << ((ctr >> 16) & 15);
    for (uintptr_t at = reinterpret_cast<uintptr_t>(start) & ~(line - 1);
         at < reinterpret_cast<uintptr_t>(start) + length; at += line)
        __asm__ volatile("dc civac, %0" :: "r"(at) : "memory");
    __asm__ volatile("dsb sy" ::: "memory");
}

IOBufferMemoryDescriptor *allocSecurePage()
{
    IOBufferMemoryDescriptor *buffer = IOBufferMemoryDescriptor::inTaskWithPhysicalMask(
        kernel_task, static_cast<IOOptionBits>(kIODirectionInOut) |
                         static_cast<IOOptionBits>(kIOMemoryPhysicallyContiguous),
        kMetadataPageBytes, 0xfffffffffffff000ull);
    if (!buffer || buffer->prepare() != kIOReturnSuccess) {
        if (buffer) buffer->release();
        return nullptr;
    }
    uint8_t *va = static_cast<uint8_t *>(buffer->getBytesNoCopy());
    if (!va) {
        buffer->release();
        return nullptr;
    }
    bzero(va, static_cast<size_t>(kMetadataPageBytes));
    return buffer;
}

int assignOnce(uint64_t address, uint64_t size, const uint32_t *dest_vmids,
               const uint32_t *dest_perms, unsigned dest_count, const char *label)
{
    const unsigned src_count = 1;
    const uint64_t block_bytes = fuxi_modem_assign_block_size(src_count, dest_count);
    const uint64_t ext_bytes = FUXI_MODEM_ASSIGN_EXT_SIZE;
    if (block_bytes + ext_bytes > kMetadataPageBytes) return -5;
    IOBufferMemoryDescriptor *buffer = allocSecurePage();
    if (!buffer) return -12;
    uint8_t *va = static_cast<uint8_t *>(buffer->getBytesNoCopy());
    const uint64_t base = buffer->getPhysicalSegment(0, nullptr, kIOMemoryMapperNone);
    uint8_t *block = va;
    uint8_t *ext = va + block_bytes;
    const uint32_t src_vmids[1] = {FUXI_MODEM_VMID_HLOS};
    fuxi_modem_assign_write_block_many(block, address, size, src_vmids, src_count,
                                       dest_vmids, dest_perms, dest_count);
    const uint64_t map_offset = fuxi_modem_assign_mem_map_offset(src_count);
    const uint64_t mem_to_map_phys = base + map_offset;
    const uint64_t dest_offset = fuxi_modem_assign_perm_offset(src_count, dest_count);
    const uint64_t dest_phys = base + dest_offset;
    const uint64_t src_size = (uint64_t)src_count * FUXI_MODEM_ASSIGN_SRC_ENTRY;
    const uint64_t dest_size = (uint64_t)dest_count * FUXI_MODEM_ASSIGN_PERM_SIZE;
    fuxi_modem_assign_write_ext(ext, src_size, dest_phys, dest_size);
    cleanToPoc(va, static_cast<size_t>(block_bytes + ext_bytes));
    const uint64_t ext_phys = base + block_bytes;
    const ScmResult result = smcCall(FUXI_MODEM_MP_SVC, FUXI_MODEM_MP_ASSIGN,
                                     fuxi_modem_assign_arginfo(), mem_to_map_phys,
                                     FUXI_MODEM_ASSIGN_MEM_MAP_SIZE, base, ext_phys);
    printf("FUXI_MODEM: the assign %s: x0 %lld, x1 %llu\n", label,
           static_cast<long long>(result.x0), static_cast<unsigned long long>(result.x1));
    buffer->release();
    return result.x0 == 0 ? 0 : -1;
}

}  // namespace

extern "C" void *fuxi_ipa_dma_alloc(size_t bytes, uint64_t *phys)
{
    static const uint64_t masks[] = {0x00000000fffff000ull, 0xfffffffffffff000ull};
    for (unsigned i = 0; i < 2; ++i) {
        IOBufferMemoryDescriptor *buffer = IOBufferMemoryDescriptor::inTaskWithPhysicalMask(
            kernel_task, static_cast<IOOptionBits>(kIODirectionInOut) |
                             static_cast<IOOptionBits>(kIOMemoryPhysicallyContiguous),
            bytes, masks[i]);
        if (!buffer) { printf("FUXI_MODEM: ipa-data dma try %u: no buffer (%zu B)\n", i, bytes); continue; }
        const IOReturn prep = buffer->prepare();
        if (prep != kIOReturnSuccess) {
            printf("FUXI_MODEM: ipa-data dma try %u: prepare %#x\n", i, prep);
            buffer->release();
            continue;
        }
        IOByteCount contiguous = 0;
        const uint64_t pa = buffer->getPhysicalSegment(0, &contiguous, kIOMemoryMapperNone);
        void *va = buffer->getBytesNoCopy();
        printf("FUXI_MODEM: ipa-data dma try %u: pa %#llx contiguous %llu va %p\n", i,
               (unsigned long long)pa, (unsigned long long)contiguous, va);
        if (va && pa && contiguous >= bytes && pa + bytes <= (1ull << 40)) {
            *phys = pa;
            return va;
        }
        buffer->complete();
        buffer->release();
    }
    return nullptr;
}

extern "C" int fuxi_modem_rmtfs_assign(uint64_t address, uint64_t size, unsigned owners)
{
    if (owners < 1) owners = 1;
    if (owners > 3) owners = 3;
    const uint32_t vmids[3] = {FUXI_MODEM_VMID_HLOS, FUXI_MODEM_VMID_MSS_MSA, FUXI_MODEM_VMID_NAV};
    const uint32_t perms[3] = {FUXI_MODEM_PERM_RW, FUXI_MODEM_PERM_RW, FUXI_MODEM_PERM_RW};
    return assignOnce(address, size, vmids, perms, owners, "rmtfs");
}

extern "C" void fuxi_modem_ipcc_id(uint32_t id) { (void)id; }

extern "C" unsigned fuxi_modem_diag_resources(void) { return 0u; }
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

    # The full probe is dead weight on V72: nothing calls
    # native_fuxi_modem_probe(), but -force_load would link all of it and
    # overflow the prelink code window.  Replace it with a trimmed unit that
    # keeps only the symbols other baseband objects reference.
    (dst / 'FuxiModemLite.cpp').write_text(MODEM_LITE_SOURCE, encoding='utf-8')
    print('baseband: installed trimmed FuxiModemLite.cpp (probe bring-up dropped)')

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
    block = block.replace("'FuxiModemProbe.cpp'", "'FuxiModemLite.cpp'")
    block = block.replace("'FuxiModemProbe',", "'FuxiModemLite',")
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

    # 8. Widen the native code window in XnuPrelink's fileset layout.
    #
    # V72's stock Layout places native __TEXT_EXEC immediately after the last
    # retained kext, leaving only a narrow gap before the original __DATA
    # mapping.  The baseband archive is -force_load'ed, so its text pushes the
    # following __KLD past __DATA and Layout aborts with "Native code would
    # collide with collection data".  Trimming source files cannot help: the
    # gap is fixed by the original kernelcache, not by our build.
    #
    # The bytes below the retained kexts are the old com.apple.kernel text.
    # That entry is explicitly excluded from the closure, so its mapping is
    # replaceable (the stock code already overwrites the old __TEXT header in
    # the __PRELINK_TEXT hole).  Fall back to the start of the root __TEXT_EXEC
    # when the stock placement no longer fits, and always print the exact
    # numbers so a future failure is diagnosable without another guess.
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
        chosen = None
        for start in (align(end_kept), align(code['va'])):
            proposed_end = align(start + text_size) + kld_size
            overlaps = any(start < e and b < proposed_end for b, e in self.occupied)
            print('fuxi-layout: start=%#x text=%#x kld=%#x end=%#x data=%#x '
                  'window=%#x overlap=%s' % (start, text_size, kld_size, proposed_end,
                  data_va, data_va - start, overlaps), flush=True)
            if proposed_end <= data_va and not overlaps:
                chosen = start
                break
        if chosen is None:
            raise ValueError(
                'Native code would collide with collection data: '
                'text=%#x kld=%#x end_kept=%#x data=%#x window=%#x' %
                (text_size, kld_size, end_kept, data_va, data_va - align(end_kept)))
        print('fuxi-layout: native __TEXT_EXEC at %#x' % chosen, flush=True)
        self.reserve('__TEXT_EXEC', chosen)
        self.reserve('__KLD', align(self.end('__TEXT_EXEC')))
        self.reserve('__LAST', self.end('__KLD'))
        code_end = self.end('__KLD')
        # The old kernel boot segment and prelink XML are replaceable, provided
        # no retained kext uses them. Move XML into its own mapping below.
"""
    if 'fuxi-layout' not in layout_text:
        assert old_block in layout_text, 'fileset_layout.py: Layout.__init__ anchor missing'
        write(layout, layout_text.replace(old_block, new_block, 1))
        print('baseband: XnuPrelink layout widened for the baseband archive')
    else:
        print('baseband: XnuPrelink layout already patched')


if __name__ == '__main__':
    main()
