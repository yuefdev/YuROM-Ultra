#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Build real small-image packages and pin the exact dual-path launcher contract."""
from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import shutil
import struct
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build_s10_twrp as builder
from build_s10_twrp_bootstrap import build as launcher
from s10_models import MODELS, render_installer

SYSTEM_PINS = {
    'SM-G970F': '3b9fa4d213a4a7c09afc2c5c3ff9a56a0565cc44b5e4d56112bf1d3b1bf6e5d1',
    'SM-G973F': '691cfa2f74d20546385259e6020e38659e7766f56ccadda00d7780517b448654',
    'SM-G975F': '19e404f0a6366d02e5470411664e86379d15c39542b0eec4f5f7e1bed1f0914a',
}


def fixture(root, model):
    candidate, kernel, avb, records = [root / name for name in ('candidate', 'kernel', 'avb', 'records')]
    for folder in (candidate, kernel, avb, records):
        folder.mkdir()
    init = candidate / 'tree/system/bin/init'
    init.parent.mkdir(parents=True)
    init.write_bytes(b'isolated Enforcing init fixture')
    init_sha = builder.digest(init)
    shutil.copy2(builder.ROOT / 'out/inputs/oneui9-donor/tree/system/bin/vold', init.parent / 'vold')
    floating = candidate / 'tree/system/etc/floating_feature.xml'
    floating.parent.mkdir()
    floating.write_text('<features><SEC_FLOATING_FEATURE_FRAMEWORK_SUPPORT_PERSONALIZED_DATA_CORE>FALSE</SEC_FLOATING_FEATURE_FRAMEWORK_SUPPORT_PERSONALIZED_DATA_CORE></features>\n')
    paths = {'system': candidate / 'system.img', 'vendor': candidate / 'vendor.img',
             'boot': kernel / 'boot.img', 'dtb': kernel / 'dtb.img', 'dtbo': kernel / 'dtbo.img', 'vbmeta': avb / 'vbmeta.img'}
    magic = {'system': (1024, b'\xe2\xe1\xf5\xe0'), 'vendor': (1080, b'\x53\xef'),
             'boot': (0, b'ANDROID!'), 'dtb': (0, b'\xd7\xb7\xab\x1e'),
             'dtbo': (0, b'\xd7\xb7\xab\x1e'), 'vbmeta': (0, b'AVB0')}
    inventory = {}
    for name, path in paths.items():
        with path.open('wb') as stream:
            stream.truncate(57671680 if name == 'boot' else 4096)
            stream.seek(magic[name][0])
            stream.write(magic[name][1])
            if name == 'vbmeta':
                stream.seek(120)
                stream.write(struct.pack('>I', 3))
        inventory[name + '.img'] = {'size': path.stat().st_size, 'sha256': builder.digest(path)}
    source = {'model': model, 'donor_build': 'S942BXXU4ZZH6', 'stock_build': MODELS[model]['build'],
              'repartition': False, 'init_enforcement_restoration': {'sha256': init_sha},
              'artisan_control': {'surface': 'native-settings-fragment', 'outputs': {}},
              's10_hdmi_audio_compatibility': True, 's10_native_zygote_compatibility': True,
              's10_legacy_scheduler_compatibility': True, 'kernel': {'model': model},
              's10_boot_performance': {'kernel_sha256': inventory['boot.img']['sha256']},
              'ce_vold_sha256': '1856ffbd5dfd3922c0987fced54031e40ebad03bc84c6b0f540995946dbc7009'}
    (candidate / 'input.json').write_text(json.dumps(source))
    (candidate / 'images.json').write_text(json.dumps({'model': model, 'images': inventory}))
    (kernel / 'input.json').write_text(json.dumps({'model': model, 'images': inventory}))
    (avb / 'input.json').write_text(json.dumps({'model': model, 'flags': 3, 'algorithm': 'NONE',
                                              'stock_descriptors_retained': True, 'images': inventory}))
    return (candidate, kernel, paths['boot'], avb, root / 'ROM.zip', 'unified-test', records), init_sha


class UnifiedPackagingTests(unittest.TestCase):
    def test_g973f_rejects_explicit_wrong_model_metadata_before_any_zip_output(self):
        for unified in (False, True):
            for owner in ('candidate', 'kernel', 'packed'):
                with self.subTest(unified=unified, owner=owner), tempfile.TemporaryDirectory(prefix='s10-model-package-') as temporary:
                    arguments, init_sha = fixture(Path(temporary), 'SM-G973F')
                    path = arguments[1] / 'input.json' if owner == 'kernel' else arguments[0] / ('images.json' if owner == 'packed' else 'input.json')
                    data = json.loads(path.read_text())
                    target = data['kernel'] if owner == 'candidate' else data
                    target['model'] = 'SM-G970F'
                    path.write_text(json.dumps(data))
                    with mock.patch.object(builder, 'INIT_ENFORCING_SHA256', init_sha), self.assertRaisesRegex(ValueError, 'same model'):
                        builder.build(*arguments, unified=unified)
                    self.assertFalse(arguments[4].exists())
                    self.assertFalse(arguments[4].with_suffix('.zip.partial').exists())

    def test_unified_g973f_requires_all_three_model_tags_before_any_zip_output(self):
        for owner in ('candidate', 'kernel', 'packed'):
            with self.subTest(owner=owner), tempfile.TemporaryDirectory(prefix='s10-model-required-') as temporary:
                arguments, init_sha = fixture(Path(temporary), 'SM-G973F')
                path = arguments[1] / 'input.json' if owner == 'kernel' else arguments[0] / ('images.json' if owner == 'packed' else 'input.json')
                data = json.loads(path.read_text())
                target = data['kernel'] if owner == 'candidate' else data
                del target['model']
                path.write_text(json.dumps(data))
                with mock.patch.object(builder, 'INIT_ENFORCING_SHA256', init_sha), self.assertRaisesRegex(ValueError, 'same model'):
                    builder.build(*arguments, unified=True)
                self.assertFalse(arguments[4].exists())
                self.assertFalse(arguments[4].with_suffix('.zip.partial').exists())

    def test_legacy_g973f_missing_model_tags_remain_compatible(self):
        with tempfile.TemporaryDirectory(prefix='s10-model-legacy-') as temporary:
            arguments, init_sha = fixture(Path(temporary), 'SM-G973F')
            for path, nested in ((arguments[0] / 'input.json', True), (arguments[0] / 'images.json', False), (arguments[1] / 'input.json', False)):
                data = json.loads(path.read_text())
                del (data['kernel'] if nested else data)['model']
                path.write_text(json.dumps(data))
            with mock.patch.object(builder, 'INIT_ENFORCING_SHA256', init_sha), redirect_stdout(io.StringIO()):
                builder.build(*arguments)
            self.assertTrue(arguments[4].is_file())

    def test_permanent_pde_requires_the_exact_native_and_scope_record_before_packaging(self):
        from s10_pde_storage import configure, OUTPUT_SHA256
        with tempfile.TemporaryDirectory(prefix='s10-pde-package-') as temporary:
            arguments, init_sha = fixture(Path(temporary), 'SM-G973F')
            candidate = arguments[0]
            source = json.loads((candidate / 'input.json').read_text())
            source['s10_pde_storage'] = configure(candidate / 'tree/system')
            source['ce_vold_sha256'] = OUTPUT_SHA256
            (candidate / 'input.json').write_text(json.dumps(source))
            with mock.patch.object(builder, 'INIT_ENFORCING_SHA256', init_sha), self.assertRaisesRegex(ValueError, 'packed PDE'):
                builder.build(*arguments, unified=True)
            self.assertFalse(arguments[4].exists())
            packed = json.loads((candidate / 'images.json').read_text())
            packed['images']['system.img']['s10_pde_storage'] = source['s10_pde_storage']
            (candidate / 'images.json').write_text(json.dumps(packed))
            with mock.patch.object(builder, 'INIT_ENFORCING_SHA256', init_sha), redirect_stdout(io.StringIO()):
                builder.build(*arguments, unified=True)
            self.assertTrue(arguments[4].is_file())
            (candidate / 'tree/system/bin/vold').write_bytes(b'unknown')
            rejected = arguments[:4] + (Path(temporary) / 'rejected.zip',) + arguments[5:]
            with mock.patch.object(builder, 'INIT_ENFORCING_SHA256', init_sha), self.assertRaisesRegex(RuntimeError, 'vold'):
                builder.build(*rejected, unified=True)
            self.assertFalse(rejected[4].exists())
            self.assertFalse(rejected[4].with_suffix('.zip.partial').exists())

    def test_each_model_package_and_launcher_use_the_exact_verified_source_contract(self):
        for model in MODELS:
            with self.subTest(model=model), tempfile.TemporaryDirectory(prefix='s10-unified-package-') as temporary:
                root = Path(temporary)
                arguments, init_sha = fixture(root, model)
                with mock.patch.object(builder, 'INIT_ENFORCING_SHA256', init_sha), redirect_stdout(io.StringIO()):
                    builder.build(*arguments, unified=True)
                payload, records = arguments[4], arguments[6]
                with zipfile.ZipFile(payload) as archive:
                    manifest = json.loads(archive.read('artisan/manifest.json'))
                    binary = archive.read('META-INF/com/google/android/update-binary')
                    contract = archive.read('artisan/upgrade-sources.tsv')
                    instructions = archive.read('INSTALL.md').decode()
                self.assertIs(manifest['clean_install_required'], False)
                self.assertEqual(manifest['installation_modes'], ['clean', 'verified-upgrade'])
                self.assertEqual(manifest['upgrade_source'], 'v35-beta')
                self.assertEqual(manifest['upgrade_source_contract_sha256'], hashlib.sha256(contract).hexdigest())
                self.assertEqual(binary, render_installer(model, unified=True).encode())
                rows = [row.split() for row in contract.decode().splitlines()]
                self.assertEqual({row[0] for row in rows}, {'v35-beta'})
                self.assertEqual([row[1] for row in rows], ['vbmeta', 'system', 'vendor', 'dtb', 'dtbo', 'boot'])
                self.assertEqual(rows[1][3], SYSTEM_PINS[model])
                self.assertNotIn('Format Data', instructions)
                self.assertIn('v35-beta', instructions)
                wrapper = root / 'INSTALLER.zip'
                with redirect_stdout(io.StringIO()):
                    launcher(payload, wrapper, records)
                with zipfile.ZipFile(wrapper) as archive:
                    metadata = json.loads(archive.read('artisan/bootstrap.json'))
                    script = archive.read('META-INF/com/google/android/update-binary').decode()
                    self.assertNotIn('Format Data', archive.read('INSTALL.md').decode())
                self.assertEqual(metadata['installation_modes'], ['clean', 'verified-upgrade'])
                self.assertEqual(metadata['original_installer_sha256'], hashlib.sha256(binary).hexdigest())
                self.assertIn(hashlib.sha256(binary).hexdigest(), script)
                variants = {
                    'clean-binary': ({}, render_installer(model).encode(), contract),
                    'missing-contract': ({}, binary, None),
                    'changed-contract': ({}, binary, contract.replace(SYSTEM_PINS[model].encode(), b'0' * 64)),
                    'contradictory-clean': ({'clean_install_required': True}, binary, contract),
                    'unknown-mode': ({'installation_modes': ['clean', 'anything']}, binary, contract),
                    'wrong-model': ({'model': 'SM-G999F'}, binary, contract),
                    'format-data': ({'automatic_data_format': True}, binary, contract),
                    'repartition': ({'repartition': True}, binary, contract),
                }
                for name, (changes, code, source) in variants.items():
                    with self.subTest(model=model, refusal=name):
                        forged, rejected = root / (name + '.zip'), root / (name + '-installer.zip')
                        with zipfile.ZipFile(forged, 'w') as archive:
                            archive.writestr('artisan/manifest.json', json.dumps({**manifest, **changes}))
                            archive.writestr('META-INF/com/google/android/update-binary', code)
                            if source is not None:
                                archive.writestr('artisan/upgrade-sources.tsv', source)
                        with self.assertRaises(ValueError):
                            launcher(forged, rejected, records)
                        self.assertFalse(rejected.exists())

    def test_default_packaging_and_launcher_remain_clean_only(self):
        with tempfile.TemporaryDirectory(prefix='s10-legacy-package-') as temporary:
            root = Path(temporary)
            arguments, init_sha = fixture(root, 'SM-G973F')
            with mock.patch.object(builder, 'INIT_ENFORCING_SHA256', init_sha), redirect_stdout(io.StringIO()):
                builder.build(*arguments)
                launcher(arguments[4], root / 'INSTALLER.zip', arguments[6])
            with zipfile.ZipFile(arguments[4]) as archive:
                self.assertIs(json.loads(archive.read('artisan/manifest.json'))['clean_install_required'], True)
                self.assertNotIn('artisan/upgrade-sources.tsv', archive.namelist())
                self.assertEqual(archive.read('META-INF/com/google/android/update-binary'), render_installer('SM-G973F').encode())


if __name__ == '__main__':
    unittest.main()
