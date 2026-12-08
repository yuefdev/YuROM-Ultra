#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""End-to-end tests for multi-source no-format-data upgrades, OTA manifest generation, and R37 r7+ updater integration."""
from contextlib import redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import xml.etree.ElementTree as ET
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_s10_twrp as twrp_builder
from build_s10_twrp_bootstrap import build as bootstrap_build
import generate_yurom_ota_manifest as ota_manifest
from s10_boot_performance import ALLOWED_BOOT_SHAS_BY_MODEL
from s10_models import MODELS, layout_for, render_installer
import s10_upgrade_sources as upgrade_sources
import s10_yurom_updater as yurom_updater
from test_s10_unified_packaging import fixture as twrp_fixture

ROOT = Path(__file__).resolve().parents[2]
ORDER = ('vbmeta', 'system', 'vendor', 'dtb', 'dtbo', 'boot')
WORKSPACE_WIN = Path('/mnt/d/WSL/S10Port-Ubuntu24.04')
RELEASES_R37 = WORKSPACE_WIN / 'releases/r37'
HOTFIX_ZIP = RELEASES_R37 / 'YuROM_Ultra_V35_R37_Hotspot_USB_Tether_Fix_r1.zip'
SAMPLE_MANIFEST = RELEASES_R37 / 'yurom-ota-manifest.sample.json'
R37_SYSTEM_TREE = ROOT / 'out/candidates/yurom-sm-g973f-v35-r37-face/tree/system'
R37_VENDOR_IMG = Path('/var/tmp/yurom-r37-r6-native/SM-G973F/vendor.img')
STAGED_UPDATER_APK = Path('/var/tmp/yurom-updater-build/YuROMUpdater.apk')


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read_head(path: Path, n: int) -> bytes:
    with path.open('rb') as stream:
        return stream.read(n)


def _make_signed_aligned_apk(dest: Path) -> Path:
    """Compile, 4-byte zipalign, and sign a minimal valid test APK using host SDK tools."""
    tools = ROOT / 'out/host-tools/android-sdk-36/build-tools/android-16'
    android_jar = ROOT / 'out/host-tools/android-sdk-36/platform/android-36-ext19/android.jar'
    key = ROOT / 'security/aosp_testkey.pk8'
    cert = ROOT / 'security/aosp_testkey.x509.pem'
    with tempfile.TemporaryDirectory(prefix='yurom-test-apk-') as td:
        tdir = Path(td)
        manifest = tdir / 'AndroidManifest.xml'
        manifest.write_text(
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<manifest xmlns:android="http://schemas.android.com/apk/res/android"\n'
            '    package="com.yurom.updater"\n'
            '    android:versionCode="1"\n'
            '    android:versionName="1.0">\n'
            '    <uses-sdk android:minSdkVersion="31" android:targetSdkVersion="36" />\n'
            '    <application android:label="YuROM Updater" />\n'
            '</manifest>\n',
            encoding='utf-8',
        )
        unaligned = tdir / 'unaligned.apk'
        aligned = tdir / 'aligned.apk'
        subprocess.run([
            str(tools / 'aapt2'), 'link',
            '-I', str(android_jar),
            '--manifest', str(manifest),
            '-o', str(unaligned),
        ], check=True, capture_output=True)
        subprocess.run([str(tools / 'zipalign'), '-f', '-p', '4', str(unaligned), str(aligned)],
                       check=True, capture_output=True)
        subprocess.run([
            'java', '-jar', str(tools / 'lib/apksigner.jar'), 'sign',
            '--key', str(key), '--cert', str(cert),
            '--v4-signing-enabled', 'false',
            '--out', str(dest),
            str(aligned),
        ], check=True, capture_output=True)
    return dest


class UpgradeSourcesContractTests(unittest.TestCase):
    def test_legacy_default_contract_matches_v35_beta_exact(self):
        for model in MODELS:
            contract = upgrade_sources.source_contract(model)
            rows = [line.split('\t') for line in contract.decode('ascii').splitlines()]
            self.assertEqual(len(rows), 6)
            self.assertEqual([r[0] for r in rows], ['v35-beta'] * 6)
            self.assertEqual([r[1] for r in rows], list(ORDER))
            self.assertEqual(rows[1][3], upgrade_sources.IMAGES[model]['system'][1])

    def test_multi_source_and_allowed_boots_contract(self):
        for model in MODELS:
            contract = upgrade_sources.source_contract(model, sources='all', include_allowed_boots=True)
            rows = [line.split('\t') for line in contract.decode('ascii').splitlines()]
            seen_sources = list(dict.fromkeys(r[0] for r in rows))
            self.assertEqual(seen_sources, ['v35-beta', 'v35-r37-r1', 'v35-r37-r3', 'v35-r37-r4', 'v35-r37-r5', 'v35-r37-r6', 'v35-r37-r7', 'v35-r37-r8', 'v35-r37-r9'])
            for sid in seen_sources:
                srows = [r for r in rows if r[0] == sid]
                non_boot = [r[1] for r in srows if r[1] != 'boot']
                self.assertEqual(non_boot, ['vbmeta', 'system', 'vendor', 'dtb', 'dtbo'])
                boot_shas = [r[3] for r in srows if r[1] == 'boot']
                self.assertEqual(len(boot_shas), len(set(boot_shas)))
                for allowed_sha in ALLOWED_BOOT_SHAS_BY_MODEL[model]:
                    self.assertIn(allowed_sha, boot_shas)

    def test_register_source_from_package_json(self):
        with tempfile.TemporaryDirectory(prefix='s10-register-pkg-') as td:
            root = Path(td)
            pkg = {
                'schema': 1,
                'version': 'v35-r37',
                'packaging_revision': 'r9',
                'model': 'SM-G973F',
                'images': {
                    part: {'bytes': 4096 * (i + 1), 'sha256': f'{i:064x}'}
                    for i, part in enumerate(ORDER, start=1)
                },
            }
            pkg_path = root / 'PACKAGE.json'
            pkg_path.write_text(json.dumps(pkg), encoding='utf-8')
            reg = {k: dict(v) for k, v in upgrade_sources.SOURCES.items()}
            sid, models_map = upgrade_sources.register_source_from_package_json(pkg_path, registry=reg)
            self.assertEqual(sid, 'v35-r37-r9')
            self.assertIn('SM-G973F', models_map)
            contract = upgrade_sources.source_contract('SM-G973F', sources=('v35-r37-r9',), registry=reg)
            self.assertIn(b'v35-r37-r9\tboot\t28672\t', contract)

        r1_dir = Path('/mnt/d/YuROM-R37-family-release')
        if r1_dir.is_dir():
            reg = {}
            sid, models_map = upgrade_sources.register_source_from_package_json(r1_dir, registry=reg)
            self.assertEqual(sid, 'v35-r37-r1')
            self.assertEqual(models_map, upgrade_sources.R37_R1_IMAGES)

    def test_twrp_builder_and_bootstrap_multi_source_and_legacy_compat(self):
        with tempfile.TemporaryDirectory(prefix='s10-multi-pkg-') as td:
            root = Path(td)
            arguments, init_sha = twrp_fixture(root, 'SM-G973F')
            with mock.patch.object(twrp_builder, 'INIT_ENFORCING_SHA256', init_sha), redirect_stdout(io.StringIO()):
                twrp_builder.build(
                    *arguments,
                    unified=True,
                    upgrade_sources='v35-beta,v35-r37-r1,v35-r37-r3,v35-r37-r4,v35-r37-r5,v35-r37-r6,v35-r37-r7,v35-r37-r8,v35-r37-r9',
                    include_allowed_boots=True,
                )
            payload, records = arguments[4], arguments[6]
            with zipfile.ZipFile(payload) as archive:
                manifest = json.loads(archive.read('artisan/manifest.json'))
                contract = archive.read('artisan/upgrade-sources.tsv')
                install_md = archive.read('INSTALL.md').decode('utf-8')
            expected_all = ['v35-beta', 'v35-r37-r1', 'v35-r37-r3', 'v35-r37-r4', 'v35-r37-r5', 'v35-r37-r6', 'v35-r37-r7', 'v35-r37-r8', 'v35-r37-r9']
            self.assertEqual(manifest['upgrade_sources'], expected_all)
            self.assertNotIn('upgrade_source', manifest)
            self.assertTrue(manifest['upgrade_include_allowed_boots'])
            self.assertIn('v35-r37-r6', install_md)
            self.assertIn('v35-r37-r7', install_md)
            self.assertEqual(
                contract,
                upgrade_sources.source_contract('SM-G973F', sources='all', include_allowed_boots=True),
            )

            wrapper = root / 'INSTALLER.zip'
            with redirect_stdout(io.StringIO()):
                bootstrap_build(payload, wrapper, records)
            with zipfile.ZipFile(wrapper) as archive:
                meta = json.loads(archive.read('artisan/bootstrap.json'))
            self.assertEqual(meta['upgrade_sources'], expected_all)
            self.assertTrue(meta['upgrade_include_allowed_boots'])
            self.assertNotIn('upgrade_source', meta)

            # Legacy single-source manifest (upgrade_source only, without upgrade_sources) still accepted by bootstrap!
            legacy_payload = root / 'legacy-payload.zip'
            legacy_contract = upgrade_sources.source_contract('SM-G973F', sources=('v35-beta',))
            legacy_manifest = dict(manifest)
            del legacy_manifest['upgrade_sources']
            del legacy_manifest['upgrade_include_allowed_boots']
            legacy_manifest['upgrade_source'] = 'v35-beta'
            legacy_manifest['upgrade_source_contract_sha256'] = _sha256_bytes(legacy_contract)
            with zipfile.ZipFile(legacy_payload, 'w') as archive:
                archive.writestr('artisan/manifest.json', json.dumps(legacy_manifest))
                archive.writestr('META-INF/com/google/android/update-binary', render_installer('SM-G973F', unified=True).encode())
                archive.writestr('artisan/upgrade-sources.tsv', legacy_contract)
            legacy_records = root / 'legacy-records'
            legacy_records.mkdir()
            legacy_wrapper = root / 'LEGACY_INSTALLER.zip'
            with redirect_stdout(io.StringIO()):
                bootstrap_build(legacy_payload, legacy_wrapper, legacy_records)
            with zipfile.ZipFile(legacy_wrapper) as archive:
                lmeta = json.loads(archive.read('artisan/bootstrap.json'))
            self.assertEqual(lmeta['upgrade_source'], 'v35-beta')
            self.assertEqual(lmeta['upgrade_sources'], ['v35-beta'])


class MultiSourceUpdateBinaryTests(unittest.TestCase):
    def _build_ext4_vendor(self, loop_dev: str, model: str | None, incremental: str | None, cil_bytes: bytes):
        with tempfile.TemporaryDirectory(prefix='s10-vendor-fs-') as fs_tmp:
            fs_root = Path(fs_tmp)
            prop_lines = []
            if model is not None:
                prop_lines.append(f'ro.product.vendor.model={model}\n')
            if incremental is not None:
                prop_lines.append(f'ro.vendor.build.version.incremental={incremental}\n')
            (fs_root / 'build.prop').write_text(''.join(prop_lines), encoding='utf-8')
            sel = fs_root / 'etc/selinux'
            sel.mkdir(parents=True)
            (sel / 'vendor_sepolicy.cil').write_bytes(cil_bytes)
            subprocess.run(
                ['mke2fs', '-t', 'ext4', '-b', '4096', '-F', '-q', '-d', str(fs_root), loop_dev, '4096'],
                check=True,
                capture_output=True,
            )

    def test_multi_source_upgrade_allowed_boots_hotfix_vendor_and_rejections(self):
        if os.geteuid() != 0:
            self.skipTest('Linux root is required for loop-device update-binary tests')
        model = 'SM-G973F'
        layout = layout_for(model)
        template = render_installer(model, unified=True)
        subprocess.run(['sh', '-n', str(ROOT / 'target/beyond1lte/oneui9/installer/update-binary')], check=True)

        # Extract the real tethering hotfix CIL payload (exact pinned SHA-256 8a4d1af2...).
        with zipfile.ZipFile(HOTFIX_ZIP) as hzf:
            hotfix_cil_bytes = hzf.read('artisan/vendor_sepolicy.cil')
        self.assertEqual(
            _sha256_bytes(hotfix_cil_bytes),
            '8a4d1af2ec5ed436d6fc39f9b37de04d730776c5a15af174f4bddeb41c6af153',
        )

        loops = []
        with tempfile.TemporaryDirectory(prefix='s10-multi-ub-') as temporary:
            root = Path(temporary)
            blocks, data, bin_path = root / 'blocks', root / 'data', root / 'bin'
            for directory in (blocks, data, bin_path):
                directory.mkdir()
            try:
                files = {}
                for name in ORDER:
                    img = root / f'{name}.block'
                    with img.open('wb') as stream:
                        stream.truncate(layout['partitions'][name]['bytes'])
                    loop = subprocess.check_output(['losetup', '--find', '--show', str(img)], text=True).strip()
                    loops.append(loop)
                    (blocks / name).symlink_to(loop)
                    files[name] = img

                getprop = bin_path / 'getprop'
                getprop.write_text(
                    '#!/bin/sh\n'
                    'case "$1" in\n'
                    'ro.twrp.version) echo 3.7.0_9-1 ;;\n'
                    'ro.product.device) echo beyond1lte ;;\n'
                    'ro.bootloader) echo G973FXXSGHWC1 ;;\n'
                    'ro.boot.vbmeta.device_state) echo unlocked ;;\n'
                    'ro.boot.flash.locked) echo 0 ;;\n'
                    'esac\n',
                    encoding='utf-8',
                )
                getprop.chmod(0o755)
                mounts = root / 'mounts'
                mounts.write_text(f'/dev/fixture-userdata {data} ext4 rw 0 0\n', encoding='utf-8')
                script = root / 'update-binary'
                script.write_text(
                    template.replace('BLOCK_ROOT=/dev/block/by-name', 'BLOCK_ROOT=' + str(blocks))
                    .replace('DATA=/data\n', 'DATA=' + str(data) + '\n')
                    .replace('MOUNTS=/proc/mounts', 'MOUNTS=' + str(mounts)),
                    encoding='utf-8',
                )
                env = dict(os.environ, PATH=str(bin_path) + ':' + os.environ['PATH'])
                payloads = {name: bytes([40 + i]) * (8192 + i * 512) for i, name in enumerate(ORDER)}

                # Construct two synthetic complete 6-partition source profiles (v35-beta & v35-r37-r6)
                # with distinct sizes for system + multiple allowed boots for v35-r37-r6.
                beta_src = {
                    'vbmeta': b'\x11' * 4096,
                    'system': b'\x12' * 4096,
                    'vendor': b'\x13' * 4096,
                    'dtb': b'\x14' * 4096,
                    'dtbo': b'\x15' * 4096,
                    'boot': b'\x16' * 4096,
                }
                r6_src = {
                    'vbmeta': b'\x11' * 4096,
                    'system': b'\x22' * 8192,
                    'vendor': b'\x23' * 4096,
                    'dtb': b'\x24' * 8192,
                    'dtbo': b'\x25' * 8192,
                    'boot': b'\x26' * 4096,
                }
                r6_magisk_boot = b'\x27' * 4096
                r6_ksu_boot = b'\x28' * 4096

                def make_contract(extra_rows=()):
                    rows = []
                    for name in ORDER:
                        rows.append(f'v35-beta\t{name}\t{len(beta_src[name])}\t{_sha256_bytes(beta_src[name])}\n')
                    for name in ORDER:
                        rows.append(f'v35-r37-r6\t{name}\t{len(r6_src[name])}\t{_sha256_bytes(r6_src[name])}\n')
                    rows.append(f'v35-r37-r6\tboot\t{len(r6_magisk_boot)}\t{_sha256_bytes(r6_magisk_boot)}\n')
                    rows.append(f'v35-r37-r6\tboot\t{len(r6_ksu_boot)}\t{_sha256_bytes(r6_ksu_boot)}\n')
                    rows.extend(extra_rows)
                    return ''.join(rows)

                def make_zip(tag, contract_text):
                    zpath = root / f'{tag}.zip'
                    parts_tsv, chunks_tsv = [], []
                    with zipfile.ZipFile(zpath, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
                        for name in ORDER:
                            sectors = layout['partitions'][name]['bytes'] // 512
                            entry = f'images/{name}/0000.part'
                            p = payloads[name]
                            parts_tsv.append(f'{name}\t{len(p)}\t{sectors}\n')
                            chunks_tsv.append(f'{name}\t0\t{len(p)}\t{_sha256_bytes(p)}\t{entry}\n')
                            zf.writestr(entry, p)
                        zf.writestr('artisan/partitions.tsv', ''.join(parts_tsv))
                        zf.writestr('artisan/chunks.tsv', ''.join(chunks_tsv))
                        zf.writestr('artisan/upgrade-sources.tsv', contract_text)
                    return zpath

                def seed_blocks(source_map):
                    for name, blob in source_map.items():
                        with files[name].open('r+b') as stream:
                            stream.seek(0)
                            stream.write(blob)

                def set_userdata(existing: bool):
                    ud = data / 'system'
                    if existing:
                        ud.mkdir(exist_ok=True)
                        (ud / 'keep.txt').write_text('keep-me', encoding='utf-8')
                    elif ud.exists():
                        shutil.rmtree(ud)

                def run_case(tag, contract_text):
                    zp = make_zip(tag, contract_text)
                    return subprocess.run(['sh', str(script), '3', '1', str(zp)], env=env, capture_output=True, text=True, timeout=60)

                # 1. Clean install with multi-source contract
                set_userdata(False)
                seed_blocks(beta_src)
                res = run_case('clean', make_contract())
                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
                self.assertIn('Fresh userdata detected', res.stdout)

                # 2. v35-beta upgrade (1st profile)
                set_userdata(True)
                seed_blocks(beta_src)
                res = run_case('beta-upgrade', make_contract())
                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
                self.assertIn('Verified source: v35-beta.', res.stdout)
                self.assertEqual((data / 'system/keep.txt').read_text(), 'keep-me')

                # 3. v35-r37-r6 upgrade with stock boot (2nd profile)
                seed_blocks(r6_src)
                res = run_case('r6-stock', make_contract())
                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
                self.assertIn('Verified source: v35-r37-r6.', res.stdout)

                # 4. v35-r37-r6 upgrade with Magisk & KernelSU allowed boots
                for boot_label, boot_blob in (('magisk', r6_magisk_boot), ('ksu', r6_ksu_boot)):
                    seed_blocks({**r6_src, 'boot': boot_blob})
                    res = run_case(f'r6-{boot_label}', make_contract())
                    self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
                    self.assertIn('Verified source: v35-r37-r6.', res.stdout)

                # 5. Hotfixed /vendor read-only fallback (immutable partitions match r6; vendor is valid ext4 with hotfix CIL)
                seed_blocks({k: v for k, v in r6_src.items() if k != 'vendor'})
                self._build_ext4_vendor(loops[2], 'SM-G973F', 'G973FXXSGHWC1', hotfix_cil_bytes)
                res = run_case('r6-hotfix-vendor', make_contract())
                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
                self.assertIn('Verified source: v35-r37-r6 (read-only /vendor hotfix verified).', res.stdout)

                # 6. Hotfixed /vendor fallback MUST REJECT wrong model, missing incremental, or wrong incremental
                seed_blocks({k: v for k, v in r6_src.items() if k != 'vendor'})
                self._build_ext4_vendor(loops[2], 'SM-G970F', 'G970FXXSGHWC2', hotfix_cil_bytes)
                before_sys = _read_head(files['system'], 4096)
                res = run_case('r6-hotfix-wrong-model', make_contract())
                self.assertNotEqual(res.returncode, 0)
                self.assertEqual(_read_head(files['system'], 4096), before_sys)

                seed_blocks({k: v for k, v in r6_src.items() if k != 'vendor'})
                self._build_ext4_vendor(loops[2], 'SM-G973F', None, hotfix_cil_bytes)
                res = run_case('r6-hotfix-missing-inc', make_contract())
                self.assertNotEqual(res.returncode, 0)
                self.assertEqual(_read_head(files['system'], 4096), before_sys)

                seed_blocks({k: v for k, v in r6_src.items() if k != 'vendor'})
                self._build_ext4_vendor(loops[2], 'SM-G973F', 'G970FXXSGHWC2', hotfix_cil_bytes)
                res = run_case('r6-hotfix-wrong-inc', make_contract())
                self.assertNotEqual(res.returncode, 0)
                self.assertEqual(_read_head(files['system'], 4096), before_sys)

                # 7. Hotfixed /vendor fallback MUST REJECT tampered vendor_sepolicy.cil
                seed_blocks({k: v for k, v in r6_src.items() if k != 'vendor'})
                self._build_ext4_vendor(loops[2], 'SM-G973F', 'G973FXXSGHWC1', hotfix_cil_bytes + b'; tamper\n')
                res = run_case('r6-hotfix-tampered-cil', make_contract())
                self.assertNotEqual(res.returncode, 0)

                # 8. Hotfixed /vendor fallback MUST NOT trigger if immutable system partition is mismatched
                seed_blocks({**{k: v for k, v in r6_src.items() if k != 'vendor'}, 'system': b'\x99' * 8192})
                self._build_ext4_vendor(loops[2], 'SM-G973F', 'G973FXXSGHWC1', hotfix_cil_bytes)
                res = run_case('r6-hotfix-bad-system', make_contract())
                self.assertNotEqual(res.returncode, 0)
                self.assertIn('Source image mismatch: system', res.stdout)

                # 9. Runtime mixed device (v35-beta system + v35-r37-r6 vendor) MUST REJECT and write nothing
                seed_blocks({**beta_src, 'vendor': r6_src['vendor']})
                before_vbmeta = _read_head(files['vbmeta'], 4096)
                res = run_case('mixed-runtime', make_contract())
                self.assertNotEqual(res.returncode, 0)
                self.assertEqual(_read_head(files['vbmeta'], 4096), before_vbmeta)

                # 10. Contract validation rejections: partial 3rd source, duplicate boot hash, duplicate system row
                seed_blocks(r6_src)
                res = run_case('partial-3rd', make_contract((f'partial-src\tvbmeta\t4096\t{"a" * 64}\n',)))
                self.assertNotEqual(res.returncode, 0)
                self.assertIn('Invalid upgrade source contract', res.stdout)

                res = run_case('dup-boot', make_contract((f'v35-r37-r6\tboot\t{len(r6_magisk_boot)}\t{_sha256_bytes(r6_magisk_boot)}\n',)))
                self.assertNotEqual(res.returncode, 0)
                self.assertIn('Invalid upgrade source contract', res.stdout)

                res = run_case('dup-system', make_contract((f'v35-r37-r6\tsystem\t8192\t{"b" * 64}\n',)))
                self.assertNotEqual(res.returncode, 0)
                self.assertIn('Invalid upgrade source contract', res.stdout)
            finally:
                for loop in reversed(loops):
                    subprocess.run(['losetup', '-d', loop], check=True)


class OtaManifestGeneratorTests(unittest.TestCase):
    def test_generated_sample_manifest_matches_real_hotfix_and_schema(self):
        self.assertTrue(SAMPLE_MANIFEST.is_file(), f'Missing sample manifest: {SAMPLE_MANIFEST}')
        sidecar = SAMPLE_MANIFEST.with_name(SAMPLE_MANIFEST.name + '.sha256')
        self.assertTrue(sidecar.is_file(), f'Missing sidecar: {sidecar}')
        raw = SAMPLE_MANIFEST.read_bytes()
        expected_line = f'{_sha256_bytes(raw)}  {SAMPLE_MANIFEST.name}\n'
        self.assertEqual(sidecar.read_text(encoding='utf-8'), expected_line)

        manifest = json.loads(raw.decode('utf-8'))
        ota_manifest.validate_manifest(manifest)
        self.assertEqual(manifest['schema'], 1)
        self.assertEqual(sorted(manifest['devices'].keys()), ['SM-G970F', 'SM-G973F', 'SM-G975F'])
        for model, dev in manifest['devices'].items():
            self.assertEqual(dev['codename'], MODELS[model]['device'])
            self.assertEqual(len(dev['releases']), 1)
            rel = dev['releases'][0]
            self.assertEqual(rel['kind'], 'hotfix-single')
            self.assertEqual(rel['recommended_staging'], 'cache')
            self.assertIs(rel['format_data_required'], False)
            self.assertIs(rel['ors_post_wipe_cache'], False)
            self.assertEqual(rel['installer_file'], HOTFIX_ZIP.name)
            self.assertEqual(len(rel['files']), 1)
            f0 = rel['files'][0]
            self.assertEqual(f0['bytes'], 3223095)
            self.assertEqual(f0['sha256'], '8af9e8ae182eeda4e710563b86911337e7a845cbd07abd84c2fb162e917f7236')
            self.assertIn('applied_check', rel)

    def test_all_three_release_kinds_and_staging_threshold(self):
        with tempfile.TemporaryDirectory(prefix='s10-ota-manifest-') as td:
            root = Path(td)
            # 1. hotfix-single via explicit files
            hf = root / 'fix.zip'
            hf.write_bytes(b'PK\x03\x04hotfix-data')

            # 2. full-multipart via PACKAGE.json
            mp_dir = root / 'mp'
            mp_dir.mkdir()
            inst = mp_dir / 'YuROM_SM-G973F_r7_INSTALLER.zip'
            inst.write_bytes(b'installer-bytes')
            parts_meta = []
            for i in range(1, 7):
                p = mp_dir / f'YuROM_SM-G973F_r7_DATA_{i}of6.zip'
                p.write_bytes(f'part-{i}-payload'.encode())
                parts_meta.append({'name': p.name, 'bytes': p.stat().st_size, 'sha256': _sha256_bytes(p.read_bytes())})
            pkg_json = mp_dir / 'PACKAGE.json'
            pkg_json.write_text(json.dumps({
                'schema': 1,
                'rom': 'YuROM Ultra',
                'version': 'v35-r37',
                'packaging_revision': 'r7',
                'model': 'SM-G973F',
                'clean_install_required': False,
                'upgrade_sources': ['v35-beta', 'v35-r37-r1', 'v35-r37-r6'],
                'format': 'classic-multipart-no-zip64',
                'installer': {'name': inst.name, 'bytes': inst.stat().st_size, 'sha256': _sha256_bytes(inst.read_bytes())},
                'parts': parts_meta,
            }), encoding='utf-8')
            m_mp, rel_mp = ota_manifest.build_release_from_package_json(pkg_json, version_code=37007)
            self.assertEqual(m_mp, 'SM-G973F')
            self.assertEqual(rel_mp['kind'], 'full-multipart')
            self.assertIs(rel_mp['format_data_required'], False)
            self.assertEqual(len(rel_mp['files']), 7)
            self.assertEqual(rel_mp['recommended_staging'], 'cache')

            # 3. full-zip64-bootstrap via bootstrap-package.json
            bs_dir = root / 'bs'
            bs_dir.mkdir()
            bs_launcher = bs_dir / 'YuROM_SM-G970F_r7_INSTALLER.zip'
            bs_payload = bs_dir / 'YuROM_SM-G970F_r7_TWRP.zip'
            bs_launcher.write_bytes(b'launcher-bytes')
            bs_payload.write_bytes(b'payload-bytes')
            bs_json = bs_dir / 'bootstrap-package.json'
            bs_json.write_text(json.dumps({
                'schema': 1,
                'kind': 'twrp-zip64-compatibility-launcher',
                'model': 'SM-G970F',
                'version': 'v35-r37-r7',
                'installation_modes': ['clean', 'verified-upgrade'],
                'upgrade_sources': ['v35-r37-r6'],
                'launcher_file': bs_launcher.name,
                'launcher_bytes': bs_launcher.stat().st_size,
                'launcher_sha256': _sha256_bytes(bs_launcher.read_bytes()),
                'payload_file': bs_payload.name,
                'payload_bytes': bs_payload.stat().st_size,
                'payload_sha256': _sha256_bytes(bs_payload.read_bytes()),
            }), encoding='utf-8')
            m_bs, rel_bs = ota_manifest.build_release_from_package_json(bs_json, version_code=37007)
            self.assertEqual(m_bs, 'SM-G970F')
            self.assertEqual(rel_bs['kind'], 'full-zip64-bootstrap')
            self.assertEqual([f['role'] for f in rel_bs['files']], ['installer', 'payload'])

            # 4. Large >400 MiB staging check via validate_release
            large_rel = json.loads(json.dumps(rel_bs))
            large_rel['files'][1]['bytes'] = 500 * 1024 * 1024
            large_rel['recommended_staging'] = 'cache'
            with self.assertRaisesRegex(ValueError, 'recommended_staging'):
                ota_manifest.validate_release(large_rel)
            large_rel['recommended_staging'] = 'external_or_unencrypted_data'
            ota_manifest.validate_release(large_rel)

            # 5. Negative validations
            bad_sha = json.loads(json.dumps(rel_bs))
            bad_sha['files'][0]['sha256'] = 'Z' * 64
            with self.assertRaisesRegex(ValueError, '64-char'):
                ota_manifest.validate_release(bad_sha)

            bad_inst = json.loads(json.dumps(rel_bs))
            bad_inst['installer_file'] = 'not-listed.zip'
            with self.assertRaisesRegex(ValueError, 'installer_file'):
                ota_manifest.validate_release(bad_inst)

            bad_http = json.loads(json.dumps(rel_bs))
            bad_http['files'][0]['urls'] = ['http://example.com/a.zip']
            with self.assertRaisesRegex(ValueError, 'https://'):
                ota_manifest.validate_release(bad_http)
            ota_manifest.validate_release(bad_http, allow_http=True)

            # 6. applied_check schema alignment with OtaManifest.java
            for valid_check in (
                {'path': '/vendor/overlay/A.apk', 'sha256': 'a' * 64},
                {'path': '/vendor/overlay/A.apk', 'sha256_any': ['a' * 64, 'b' * 64]},
                {'prop': 'ro.yurom.revision', 'prop_equals': 'r7'},
                {'prop': 'ro.yurom.revision', 'equals': 'r7'},
                {'prop': 'ro.yurom.revision', 'value': 'r7'},
                {'prop': 'ro.yurom.version_code', 'prop_min_int': 37007},
            ):
                cand = json.loads(json.dumps(rel_bs))
                cand['applied_check'] = valid_check
                ota_manifest.validate_release(cand)

            for invalid_check in (
                {'path': '/vendor/overlay/A.apk'},
                {'path': '/vendor/overlay/A.apk', 'sha256_any': []},
                {'path': '/vendor/overlay/A.apk', 'sha256_any': ['not-hex']},
                {'prop': 'ro.yurom.revision'},
                {'prop': 'ro.yurom.revision', 'prop_equals': ''},
                {'prop': 'ro.yurom.version_code', 'prop_min_int': True},
                {'prop': 'ro.yurom.version_code', 'prop_min_int': '37007'},
            ):
                cand = json.loads(json.dumps(rel_bs))
                cand['applied_check'] = invalid_check
                with self.assertRaises(ValueError):
                    ota_manifest.validate_release(cand)


class YuromUpdaterRomIntegrationTests(unittest.TestCase):
    def test_end_to_end_integration_with_real_secilc_neverallow_diff(self):
        if not R37_SYSTEM_TREE.is_dir() or not R37_VENDOR_IMG.is_file():
            self.skipTest('R37 system/vendor SELinux baseline artifacts not present')

        with tempfile.TemporaryDirectory(prefix='s10-updater-e2e-') as td:
            root = Path(td)
            sys_dir = root / 'system'
            ven_dir = root / 'vendor'

            # Stage minimal realistic R37 system tree with REAL SELinux CIL inputs.
            for rel in (
                'etc/selinux/plat_sepolicy.cil',
                'etc/selinux/mapping/31.0.cil',
                'etc/selinux/mapping/31.0.compat.cil',
                'etc/selinux/plat_sepolicy_and_mapping.sha256',
                'system_ext/etc/selinux/system_ext_sepolicy.cil',
                'system_ext/etc/selinux/mapping/31.0.cil',
                'system_ext/etc/selinux/mapping/31.0.compat.cil',
                'system_ext/etc/selinux/system_ext_sepolicy_and_mapping.sha256',
                'product/etc/selinux/product_sepolicy.cil',
                'product/etc/selinux/mapping/31.0.cil',
                'product/etc/selinux/mapping/31.0.compat.cil',
                'product/etc/selinux/product_sepolicy_and_mapping.sha256',
                'etc/sysconfig/allowed-system-preload-apps.xml',
                'etc/yurom-brand.json',
                'etc/init/artisan-control.rc',
                'build.prop',
            ):
                src = R37_SYSTEM_TREE / rel
                if src.is_file():
                    dst = sys_dir / rel
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dst)

            # Confirm the SM-G973F fixture starts with the real stale v35-family-r31-test5 tag!
            self.assertIn('ro.yurom.version=v35-family-r31-test5', (sys_dir / 'build.prop').read_text(encoding='utf-8'))

            # Extract REAL R37 r6 vendor SELinux inputs via read-only debugfs.
            vsel = ven_dir / 'etc/selinux'
            vsel.mkdir(parents=True)
            for name in ('plat_pub_versioned.cil', 'vendor_sepolicy.cil', 'vendor_file_contexts', 'precompiled_sepolicy'):
                data = subprocess.check_output(['debugfs', '-R', f'cat /etc/selinux/{name}', str(R37_VENDOR_IMG)], stderr=subprocess.DEVNULL)
                (vsel / name).write_bytes(data)

            apk = STAGED_UPDATER_APK if STAGED_UPDATER_APK.is_file() else _make_signed_aligned_apk(root / 'YuROMUpdater.apk')
            expected_apk_sha = _sha256_bytes(apk.read_bytes())

            # Reject unsigned APK before touching anything
            unsigned = root / 'unsigned.apk'
            with zipfile.ZipFile(unsigned, 'w') as zf:
                zf.writestr('AndroidManifest.xml', b'not-signed')
            with self.assertRaises(Exception):
                yurom_updater.verify_apk(ROOT, unsigned)

            # Run 1: full integration
            res1 = yurom_updater.configure(
                ROOT, sys_dir, ven_dir, apk,
                model='SM-G973F', version='v35-r37', revision='r7', version_code=37007, build_date_utc=1786200000,
            )
            self.assertEqual(res1['sepolicy']['secilc_n_rc'], 0)
            self.assertEqual(res1['sepolicy']['strict_new_neverallow_count'], 0)
            self.assertEqual(res1['sepolicy']['faced_neverallow_count'], 0)
            self.assertEqual(res1['sepolicy']['rules_added'], 9)

            # Verify installed APK matches source SHA-256 and passes zipalign & apksigner
            installed_apk = sys_dir / yurom_updater.APK_REL
            self.assertTrue(installed_apk.is_file())
            self.assertEqual(res1['apk']['apk_sha256'], expected_apk_sha)
            yurom_updater.verify_apk(ROOT, installed_apk)

            # Verify XMLs
            priv_root = ET.parse(sys_dir / yurom_updater.PRIVAPP_PERMS_REL).getroot()
            priv_names = [e.get('name') for e in priv_root.findall('./privapp-permissions/permission')]
            self.assertEqual(priv_names, [f'android.permission.{p}' for p in yurom_updater.PRIVILEGED_PERMISSIONS])

            def_root = ET.parse(sys_dir / yurom_updater.DEFAULT_PERMS_REL).getroot()
            def_names = [(e.get('name'), e.get('fixed')) for e in def_root.findall('./exception/permission')]
            self.assertEqual(def_names, [(f'android.permission.{p}', fx) for p, fx in yurom_updater.DEFAULT_PERMISSIONS])

            preload_root = ET.parse(sys_dir / yurom_updater.ALLOWED_PRELOAD_REL).getroot()
            matches = [n for n in preload_root.findall('allowed-system-preload') if n.get('package') == 'com.yurom.updater']
            self.assertEqual(len(matches), 1)

            # Verify init rc + vendor_file_contexts (/data/yurom_ota rootless staging)
            rc_text = (sys_dir / yurom_updater.INIT_RC_REL).read_text(encoding='utf-8')
            self.assertIn('mkdir /data/yurom_ota 0770 system cache encryption=None', rc_text)
            self.assertIn('restorecon /data/yurom_ota', rc_text)
            self.assertTrue(res1['sepolicy']['vendor_file_contexts_updated'])
            vfc_text = (ven_dir / 'etc/selinux/vendor_file_contexts').read_text(encoding='utf-8')
            self.assertIn('/data/yurom_ota(/.*)? u:object_r:cache_recovery_file:s0', vfc_text)
            vcil_text = (ven_dir / 'etc/selinux/vendor_sepolicy.cil').read_text(encoding='utf-8')
            self.assertIn('setattr ioctl)))', vcil_text)
            self.assertIn('unlink lock ioctl)))', vcil_text)

            # Verify build.prop + yurom-brand.json fixed stale version with zero duplicates
            bp_lines = (sys_dir / 'build.prop').read_text(encoding='utf-8').splitlines()
            self.assertNotIn('ro.yurom.version=v35-family-r31-test5', bp_lines)
            for k, v in (
                ('ro.yurom.version', 'v35-r37'),
                ('ro.yurom.revision', 'r7'),
                ('ro.yurom.version_code', '37007'),
                ('ro.yurom.release_id', 'v35-r37-r7'),
                ('ro.yurom.build_date_utc', '1786200000'),
            ):
                hits = [ln for ln in bp_lines if ln.startswith(k + '=')]
                self.assertEqual(hits, [f'{k}={v}'])
            brand = json.loads((sys_dir / yurom_updater.BRAND_JSON_REL).read_text(encoding='utf-8'))
            self.assertEqual(brand['version'], 'v35-r37')
            self.assertEqual(brand['revision'], 'r7')
            self.assertEqual(brand['version_code'], 37007)
            self.assertEqual(brand['release_id'], 'v35-r37-r7')
            self.assertEqual(brand['build_date_utc'], 1786200000)
            self.assertIn('upstream_donor', brand)

            # Run 2: idempotency check
            res2 = yurom_updater.configure(
                ROOT, sys_dir, ven_dir, apk,
                model='SM-G973F', version='v35-r37', revision='r7', version_code=37007, build_date_utc=1786200000,
            )
            self.assertEqual(res2['sepolicy']['rules_added'], 0)
            self.assertFalse(res2['permissions_and_init']['allowed_preload_added'])
            self.assertEqual(res2['sepolicy']['vendor_cil_sha256'], res1['sepolicy']['vendor_cil_sha256'])
            self.assertEqual(res2['identity']['build_prop_sha256'], res1['identity']['build_prop_sha256'])
            self.assertEqual(res2['identity']['brand_json_sha256'], res1['identity']['brand_json_sha256'])


if __name__ == '__main__':
    unittest.main()
