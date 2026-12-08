#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Run the recovery installer against temporary loop devices, never a phone."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import zipfile
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from s10_models import MODELS, layout_for, render_installer

ROOT = Path(__file__).resolve().parents[2]
ORDER = ('vbmeta', 'system', 'vendor', 'dtb', 'dtbo', 'boot')


def main(recovery=None, model='SM-G973F', unified=False):
    if os.geteuid() != 0:
        raise RuntimeError('Linux root is required for isolated temporary loop-device fixtures')
    template = render_installer(model, unified=unified) if unified else render_installer(model)
    runner = ['sh']
    if recovery:
        recovery = recovery.resolve()
        runner = ['qemu-aarch64', '-L', str(recovery), str(recovery / 'sbin/busybox'), 'sh']
    subprocess.run(runner + ['-n', str(ROOT / 'target/beyond1lte/oneui9/installer/update-binary')], check=True)
    layout = layout_for(model)
    loops = []
    with tempfile.TemporaryDirectory(prefix='s10-twrp-test-') as temporary:
        root = Path(temporary)
        blocks, data, bin_path = root / 'blocks', root / 'data', root / 'bin'
        for directory in (blocks, data, bin_path):
            directory.mkdir()
        try:
            files, prefixes = {}, {}
            for index, name in enumerate(ORDER):
                image = root / (name + '.block')
                with image.open('wb') as stream:
                    stream.truncate(layout['partitions'][name]['bytes'])
                    stream.seek(0)
                    prefixes[name] = bytes([90 + index]) * 4096
                    stream.write(prefixes[name])
                loop = subprocess.check_output(['losetup', '--find', '--show', str(image)], text=True).strip()
                assert loop.startswith('/dev/loop')
                loops.append(loop)
                (blocks / name).symlink_to(loop)
                files[name] = image
            getprop = bin_path / 'getprop'
            getprop.write_text('''#!/bin/sh
case "$1" in
ro.twrp.version) echo 3.7.0_9-1 ;;
ro.product.device) echo "${FIXTURE_DEVICE:-beyond1lte}" ;;
ro.bootloader) echo "${FIXTURE_LOADER:-G973FXXSGHWC1}" ;;
ro.boot.vbmeta.device_state) echo unlocked ;;
ro.boot.flash.locked) echo 0 ;;
esac
''')
            getprop.chmod(0o755)
            if recovery:
                for tool in ('unzip', 'sha256sum', 'dd', 'head', 'readlink', 'awk', 'mktemp', 'sync', 'cat', 'rm', 'ls'):
                    wrapper = bin_path / tool
                    wrapper.write_text(f'#!/bin/sh\nexec qemu-aarch64 -L "{recovery}" "{recovery}/sbin/busybox" {tool} "$@"\n')
                    wrapper.chmod(0o755)
            mounts = root / 'mounts'
            mounts.write_text(f'/dev/fixture-userdata {data} ext4 rw 0 0\n')
            script = root / 'update-binary'
            script.write_text(template.replace('BLOCK_ROOT=/dev/block/by-name', 'BLOCK_ROOT=' + str(blocks))
                              .replace('DATA=/data\n', 'DATA=' + str(data) + '\n')
                              .replace('MOUNTS=/proc/mounts', 'MOUNTS=' + str(mounts)))
            payloads = {name: bytes([10 + index]) * (8192 + index * 512) for index, name in enumerate(ORDER)}

            def package(case):
                path = root / (case + '.zip')
                partitions, chunks = [], []
                with zipfile.ZipFile(path, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
                    for name in ORDER:
                        part = 'userdata' if case == 'forbidden-destination' and name == 'boot' else name
                        sectors = layout['partitions'][name]['bytes'] // 512
                        if case == 'wrong-capacity' and name == 'boot':
                            sectors += 1
                        entry = f'images/{part}/0000.part'
                        payload = payloads[name]
                        partitions.append(f'{part}\t{len(payload)}\t{sectors}\n')
                        chunks.append(f'{part}\t0\t{len(payload)}\t{hashlib.sha256(payload).hexdigest()}\t{entry}\n')
                        if case == 'missing-last-chunk' and name == 'boot':
                            continue
                        if case.endswith('corrupt-last-chunk') and name == 'boot':
                            payload = payload[:-1] + b'!'
                        archive.writestr(entry, payload)
                    archive.writestr('artisan/partitions.tsv', ''.join(partitions))
                    archive.writestr('artisan/chunks.tsv', ''.join(chunks))
                    if unified and case not in ('upgrade-missing-source', 'clean-missing-source'):
                        rows = []
                        for name in ORDER:
                            if case == 'upgrade-incomplete-source' and name == 'boot':
                                continue
                            rows.append(f'first-beta\t{name}\t4096\t{hashlib.sha256(prefixes[name]).hexdigest()}\n')
                        if case == 'upgrade-duplicate-source':
                            rows.append(rows[-1])
                        if case == 'upgrade-oversized-source':
                            rows[-1] = f'first-beta\tboot\t999999999999\t{"a" * 64}\n'
                        if case == 'upgrade-malformed-source':
                            rows[-1] = 'first-beta\tboot\t4096\tnot-a-sha256\n'
                        if case == 'upgrade-mixed-source':
                            rows[-1] = rows[-1].replace('first-beta', 'another-beta')
                        archive.writestr('artisan/upgrade-sources.tsv', ''.join(rows))
                return path

            checks = []
            cases = ('wrong-device', 'wrong-bootloader', 'old-bootloader', 'dirty-data', 'wrong-capacity', 'mounted-target',
                     'forbidden-destination', 'corrupt-last-chunk', 'missing-last-chunk', 'undersized-system',
                     'oversized-boot', 'expanded-corrupt-last-chunk', 'valid', 'expanded-system-vendor')
            if unified:
                cases = tuple(case for case in cases if case not in ('dirty-data', 'valid', 'expanded-system-vendor')) + (
                    'upgrade-valid', 'upgrade-corrupt-last-chunk', 'upgrade-unknown-system', 'upgrade-wrong-boot',
                    'upgrade-partial-system', 'upgrade-encrypted-names', 'upgrade-unknown-encrypted-names',
                    'upgrade-wrong-vendor', 'upgrade-wrong-dtb', 'upgrade-wrong-dtbo', 'upgrade-wrong-vbmeta',
                    'upgrade-missing-source', 'upgrade-incomplete-source', 'upgrade-duplicate-source',
                    'upgrade-oversized-source', 'upgrade-malformed-source', 'upgrade-mixed-source',
                    'clean-missing-source', 'unmounted-data', 'f2fs-data', 'valid', 'expanded-system-vendor')
            for case in cases:
                for index, name in enumerate(ORDER):
                    size = layout['partitions'][name]['bytes']
                    if case.startswith('expanded') and name in ('system', 'vendor'):
                        size = (8000 if name == 'system' else 1500) * 1024 ** 2
                    if case == 'undersized-system' and name == 'system':
                        size -= 512
                    if case == 'oversized-boot' and name == 'boot':
                        size += 512
                    with files[name].open('r+b') as stream:
                        stream.truncate(size)
                        stream.write(prefixes[name])
                    subprocess.run(['losetup', '--set-capacity', loops[index]], check=True)
                environment = dict(os.environ, PATH=str(bin_path) + ':' + os.environ['PATH'])
                environment['FIXTURE_DEVICE'] = MODELS[model]['device']
                environment['FIXTURE_LOADER'] = MODELS[model]['build']
                if case == 'wrong-device':
                    environment['FIXTURE_DEVICE'] = 'beyond1lte' if model != 'SM-G973F' else 'beyond2lte'
                if case == 'wrong-bootloader':
                    environment['FIXTURE_LOADER'] = 'G973USQU1ASD7'
                if case == 'old-bootloader':
                    environment['FIXTURE_LOADER'] = model.removeprefix('SM-') + 'XXU1ASD7'
                if case == 'dirty-data' or (case.startswith('upgrade-') and 'encrypted-names' not in case):
                    (data / 'system').mkdir()
                    (data / 'system/preserved').write_text('user data must survive rejection')
                if case in ('upgrade-unknown-system', 'upgrade-partial-system', 'upgrade-unknown-encrypted-names') or case.startswith('upgrade-wrong-'):
                    changed = case.removeprefix('upgrade-wrong-') if case.startswith('upgrade-wrong-') else 'system'
                    with files[changed].open('r+b') as stream:
                        stream.seek(2048 if case == 'upgrade-partial-system' else 0)
                        stream.write(b'changed')
                if 'encrypted-names' in case:
                    opaque = data / 'Y9pJ3uV7QqP5yY9dE5T4'
                    opaque.mkdir()
                    (opaque / 'preserved').write_bytes(b'FBE names must never imply clean userdata')
                if case == 'unmounted-data':
                    mounts.write_text('')
                if case == 'f2fs-data':
                    mounts.write_text(f'/dev/fixture-userdata {data} f2fs rw 0 0\n')
                if case == 'mounted-target':
                    mounts.write_text(f'/dev/fixture-userdata {data} ext4 rw 0 0\n{loops[2]} /vendor ext4 ro 0 0\n')
                before = {}
                for name, path in files.items():
                    with path.open('rb') as stream:
                        before[name] = stream.read(len(payloads[name]))
                result = subprocess.run(runner + [str(script), '3', '1', str(package(case))], env=environment,
                                        capture_output=True, text=True, timeout=90)
                if case in ('valid', 'expanded-system-vendor', 'upgrade-valid', 'upgrade-encrypted-names'):
                    assert result.returncode == 0, result.stdout + result.stderr
                    assert 'block-device readback passed' in result.stdout
                    if case.startswith('upgrade-'):
                        assert 'Verified source' in result.stdout
                    for name in ORDER:
                        with files[name].open('rb') as stream:
                            assert stream.read(len(payloads[name])) == payloads[name]
                else:
                    assert result.returncode != 0, case
                    if case == 'expanded-corrupt-last-chunk':
                        assert 'Corrupt image chunk:' in result.stdout, result.stdout + result.stderr
                    for name in ORDER:
                        with files[name].open('rb') as stream:
                            assert stream.read(len(payloads[name])) == before[name], f'preflight wrote {name}: {case}'
                checks.append(case)
                if case == 'dirty-data' or (case.startswith('upgrade-') and 'encrypted-names' not in case):
                    assert (data / 'system/preserved').read_text() == 'user data must survive rejection'
                    shutil.rmtree(data / 'system')
                if 'encrypted-names' in case:
                    assert (opaque / 'preserved').read_bytes() == b'FBE names must never imply clean userdata'
                    shutil.rmtree(opaque)
                if case in ('mounted-target', 'unmounted-data', 'f2fs-data'):
                    mounts.write_text(f'/dev/fixture-userdata {data} ext4 rw 0 0\n')
            print('PASS: ' + ', '.join(checks) + '; rejected cases wrote no blocks; clean installation readback matched')
        finally:
            for loop in reversed(loops):
                subprocess.run(['losetup', '-d', loop], check=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--recovery-root', type=Path, help='Execute the real ARM64 recovery shell/applets under QEMU')
    parser.add_argument('--model', choices=MODELS, default='SM-G973F')
    parser.add_argument('--unified', action='store_true')
    args = parser.parse_args()
    main(args.recovery_root, args.model, args.unified)
