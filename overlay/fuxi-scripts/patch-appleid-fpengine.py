#!/usr/bin/env python3
"""Patch Mrioosts build-appleid-userspace.py to add fpengine support.

Mrioosts 版有 anisette stage（必须保留！）但没有 fpengine。
我们在 anisette block 后面注入完整的 fpengine codesign + launchd plist + 引擎库 stage。
"""
import sys

path = sys.argv[1]
with open(path) as f:
    src = f.read()

# 1. argparse 加两个参数 (在 --anisetted-bin 后面)
old_arg = """parser.add_argument('--anisetted-bin', type=Path, default=None, help='Prebuilt arm64e fuxi-anisetted executable (Redwood pure C++20 apple-auth)')"""
new_arg = old_arg + """
    parser.add_argument('--fpengine-bin', type=Path, default=None, help='Optional prebuilt arm64 fuxi-fpengine executable (FairPlay/CoreADI signing engine)')
    parser.add_argument('--fp-engines-dir', type=Path, default=None, help='Optional directory containing libCoreADI.so / libstoreapi.so / libCoreFP.so / libCoreLSKD.so')"""

if old_arg not in src:
    # Be resilient to line-ending / whitespace drift: match the argparse line by prefix.
    import re
    m = re.search(r"^[ \t]*parser\.add_argument\(['\"]--anisetted-bin['\"].*?\)\s*$", src, re.M)
    if m:
        actual = m.group(0).strip()
        print("WARN: exact --anisetted-bin anchor missed; using tolerant match: " + actual[:120])
        old_arg = actual
        new_arg = old_arg + """
    parser.add_argument('--fpengine-bin', type=Path, default=None, help='Optional prebuilt arm64 fuxi-fpengine executable (FairPlay/CoreADI signing engine)')
    parser.add_argument('--fp-engines-dir', type=Path, default=None, help='Optional directory containing libCoreADI.so / libstoreapi.so / libCoreFP.so / libCoreLSKD.so')"""
    else:
        print("FAIL: cannot locate --anisetted-bin argparse; actual anisetted lines:")
        for _ln in src.splitlines():
            if 'anisetted' in _ln: print("   ", _ln[:160])
        sys.exit(1)
src = src.replace(old_arg, new_arg, 1)

# 2. 在 anisette stage 结束后 + report 生成前，注入 fpengine stage
old_block = """        job_path = daemons_dir / 'org.unixnu.fuxi.anisetted.plist'
        job_path.write_bytes(plistlib.dumps(job))
        directories['daemons'] = 'daemons'
        files['daemons/org.unixnu.fuxi.anisetted.plist'] = hashlib.sha256(job_path.read_bytes()).hexdigest()

    report = {"""

new_block = """        # fpengine owns 127.0.0.1:6969 (unicorn anisette JSON). anisetted binds the
        # same port; both KeepAlive -> bind EADDRINUSE -> crash-loop ("Too many
        # corpses") -> system collapse. Skip anisetted job whenever fpengine is staged.
        if args.fpengine_bin is None:
            job_path = daemons_dir / 'org.unixnu.fuxi.anisetted.plist'
            job_path.write_bytes(plistlib.dumps(job))
            directories['daemons'] = 'daemons'
            files['daemons/org.unixnu.fuxi.anisetted.plist'] = hashlib.sha256(job_path.read_bytes()).hexdigest()
        else:
            print('skip anisetted launchd job: fpengine owns :6969')

    # FairPlay / CoreADI fpengine stage (injected from SadNut/Kerfand)
    if args.fpengine_bin is not None:
        fp_src = args.fpengine_bin.expanduser().resolve()
        if not fp_src.is_file():
            raise SystemExit(f'Missing fuxi-fpengine binary: {fp_src}')
        bin_dir = out / 'bin'
        bin_dir.mkdir(parents=True, exist_ok=True)
        fp_dst = bin_dir / 'fuxi-fpengine'
        shutil.copy2(fp_src, fp_dst)
        fp_dst.chmod(0o755)
        fp_ent = out / 'fpengine-entitlements.plist'
        fp_ent.write_bytes(plistlib.dumps({
            'com.apple.private.security.no-container': True,
            'dynamic-codesigning': True,
            'com.apple.security.cs.allow-jit': True,
            'com.apple.security.cs.allow-unsigned-executable-memory': True,
        }))
        subprocess.run([
            'codesign', '--force', '--sign', '-', '--pagesize', '4096',
            '--identifier', 'org.unixnu.fuxi.fpengine',
            '--entitlements', str(fp_ent),
            str(fp_dst),
        ], check=True)
        subprocess.run(['codesign', '--verify', '--strict', str(fp_dst)], check=True)
        cdhashes['fuxi-fpengine'] = cdhash_of(fp_dst)
        directories['wifi-bin'] = 'bin'
        files['bin/fuxi-fpengine'] = hashlib.sha256(fp_dst.read_bytes()).hexdigest()

        daemons_dir = out / 'daemons'
        daemons_dir.mkdir(parents=True, exist_ok=True)
        fp_job = {
            'Label': 'org.unixnu.fuxi.fpengine',
            'ProgramArguments': [
                '/usr/libexec/fuxi-fpengine',
                '--lib-dir', '/private/var/ngpu/fp-engines',
                '--adi-dir', '/private/var/db/fuxi-adi',
            ],
            'RunAtLoad': True,
            'KeepAlive': True,
            'ThrottleInterval': 5,
            'UserName': 'root',
        }
        fp_job_path = daemons_dir / 'org.unixnu.fuxi.fpengine.plist'
        fp_job_path.write_bytes(plistlib.dumps(fp_job))
        directories['daemons'] = 'daemons'
        files['daemons/org.unixnu.fuxi.fpengine.plist'] = hashlib.sha256(fp_job_path.read_bytes()).hexdigest()

    if args.fp_engines_dir is not None:
        eng_src = args.fp_engines_dir.expanduser().resolve()
        if not eng_src.is_dir():
            raise SystemExit(f'Missing fp-engines directory: {eng_src}')
        eng_dst = out / 'fp-engines'
        shutil.copytree(eng_src, eng_dst)
        directories['fp-engines'] = 'fp-engines'
        for p in sorted(x for x in eng_dst.rglob('*') if x.is_file()):
            files[f'fp-engines/{p.relative_to(eng_dst).as_posix()}'] = hashlib.sha256(p.read_bytes()).hexdigest()

    report = {"""

if old_block not in src:
    print("FAIL: cannot locate anisette block end + report anchor")
    sys.exit(1)
src = src.replace(old_block, new_block)

with open(path, 'w') as f:
    f.write(src)

print("OK: build-appleid-userspace.py patched — fpengine owns :6969 (anisetted job skipped when fpengine present)")
