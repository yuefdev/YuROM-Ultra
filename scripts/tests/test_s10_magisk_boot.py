# SPDX-License-Identifier: GPL-3.0-or-later
import copy
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from s10_boot_performance import boot_sha_for, configure_boot_performance
from build_s10_twrp import build as build_package
from test_s10_boot_performance import Fixture, SHA

ROOTED_SHA = 'cd8e07515f8e8a364ca64be9e0c5bfbe4b1058542ed763aa487adee983993cf4'


def kernel():
    return {'model': 'SM-G973F', 'images': {'boot.img': {'size': 57671680, 'sha256': ROOTED_SHA}},
            'magisk': {'version': '30.7',
                       'apk_sha256': 'e0d32d2123532860f97123d927b1bb86c4e08e6fd8a48bfc6b5bee0afae9ebd5',
                       'unrooted_boot_sha256': SHA, 'kernel_bytes_unchanged': True,
                       'boot_header_unchanged': True, 'fstab_unchanged': True,
                       'encryption_preserved': True}}


class MagiskBootTests(unittest.TestCase):
    def test_magisk31_accepts_only_the_verified_r37_derivation(self):
        item = kernel()
        rooted = 'c400ec8fc406fc22992b434d8b5da3ab1ec732a8daa4b6491f2e57d38cd17f10'
        item['images']['boot.img']['sha256'] = rooted
        item['magisk'].update({
            'version': '31.1',
            'apk_sha256': '89cefac0a318afa39fb3880c45c87b036c05bc1ebf02a7a715b7f8d7c26ac6e7',
            'unrooted_boot_sha256': '2979c0efe7ad7c2c63c792e6a4e7ca1676387a78588f8bdf12a90c723d1b5fcc',
        })
        self.assertEqual(boot_sha_for('SM-G973F', item), rooted)
        for field, value in (('version', '31.0'), ('apk_sha256', '0' * 64),
                             ('unrooted_boot_sha256', SHA), ('encryption_preserved', False),
                             ('kernel_bytes_unchanged', False), ('boot_header_unchanged', False),
                             ('fstab_unchanged', False)):
            invalid = copy.deepcopy(item)
            invalid['magisk'][field] = value
            with self.subTest(field=field), self.assertRaises(RuntimeError):
                boot_sha_for('SM-G973F', invalid)
        for model in ('SM-G970F', 'SM-G975F'):
            invalid = copy.deepcopy(item)
            invalid['model'] = model
            with self.subTest(model=model), self.assertRaises(RuntimeError):
                boot_sha_for(model, invalid)
        item['images']['boot.img']['sha256'] = ROOTED_SHA
        with self.assertRaises(RuntimeError):
            boot_sha_for('SM-G973F', item)

    def test_package_rejects_unknown_magisk_derivation_before_reading_payload_images(self):
        for field, value in (('version', 'unknown'), ('unrooted_boot_sha256', '0' * 64)):
            with self.subTest(field=field), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                candidate, kernel_dir, avb, records = (root / name for name in ('candidate', 'kernel', 'avb', 'records'))
                for directory in (candidate, kernel_dir, avb, records):
                    directory.mkdir()
                init = candidate / 'tree/system/bin/init'
                init.parent.mkdir(parents=True)
                init.write_bytes(b'isolated Enforcing init fixture')
                init_sha = hashlib.sha256(init.read_bytes()).hexdigest()
                shutil.copy2(Path(__file__).resolve().parents[2] / 'out/inputs/oneui9-donor/tree/system/bin/vold', init.parent / 'vold')
                floating = candidate / 'tree/system/etc/floating_feature.xml'
                floating.parent.mkdir()
                floating.write_text('<features><SEC_FLOATING_FEATURE_FRAMEWORK_SUPPORT_PERSONALIZED_DATA_CORE>FALSE</SEC_FLOATING_FEATURE_FRAMEWORK_SUPPORT_PERSONALIZED_DATA_CORE></features>\n')
                source = {'model': 'SM-G973F', 'donor_build': 'S942BXXU4ZZH6', 'stock_build': 'G973FXXSGHWC1',
                          'init_enforcement_restoration': {'sha256': init_sha},
                          'repartition': False, 'artisan_control': {'surface': 'native-settings-fragment'},
                          's10_hdmi_audio_compatibility': True, 's10_native_zygote_compatibility': True,
                          's10_legacy_scheduler_compatibility': True, 's10_boot_performance': {'kernel_sha256': ROOTED_SHA},
                          'ce_vold_sha256': '1856ffbd5dfd3922c0987fced54031e40ebad03bc84c6b0f540995946dbc7009'}
                invalid = kernel()
                invalid['magisk'][field] = value
                (candidate / 'input.json').write_text(json.dumps(source))
                (candidate / 'images.json').write_text('{}')
                (kernel_dir / 'input.json').write_text(json.dumps(invalid))
                (avb / 'input.json').write_text(json.dumps({'model': 'SM-G973F', 'flags': 3,
                                                          'algorithm': 'NONE', 'stock_descriptors_retained': True}))
                output = root / 'output.zip'
                with mock.patch('build_s10_twrp.INIT_ENFORCING_SHA256', init_sha), self.assertRaisesRegex(RuntimeError, 'verified model-specific Magisk boot'):
                    build_package(candidate, kernel_dir, root / 'absent-boot.img', avb, output, 'test', records)
                self.assertFalse(output.exists())

    def vendor(self, root):
        vendor = root / 'vendor'
        init = vendor / 'etc/init/init.exynos9820.rc'
        init.parent.mkdir(parents=True)
        init.write_text('# Original vendor init\n')
        os.setxattr(init, 'security.selinux', b'u:object_r:vendor_configs_file:s0')
        return vendor

    def test_rooted_boot_passes_the_real_guard_but_another_image_does_not(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            vendor = self.vendor(root)
            metadata = configure_boot_performance(vendor, model='SM-G973F', kernel=kernel())
            profile = json.loads((vendor / 'etc/s10-performance-control.json').read_text())
            self.assertEqual(profile['boot_sha256'], ROOTED_SHA)
            self.assertEqual(metadata['kernel_sha256'], ROOTED_SHA)
            runtime = root / 'runtime-fixture'
            runtime.mkdir()
            fixture = Fixture(runtime, source=vendor / 'etc/s10-performance-profile.sh')
            fixture.env['FAKE_KERNEL'] = ROOTED_SHA
            fixture.run('boot')
            self.assertEqual(fixture.property(), 'applied')
            fixture.env['FAKE_KERNEL'] = SHA
            fixture.run('boot')
            self.assertEqual(fixture.property(), 'skipped-kernel')

    def test_unknown_or_mismatched_root_derivation_rejects_before_staging(self):
        invalid = []
        for field, value in (('kernel_bytes_unchanged', False), ('fstab_unchanged', False),
                             ('unrooted_boot_sha256', '0' * 64), ('apk_sha256', '0' * 64)):
            item = kernel()
            item['magisk'][field] = value
            invalid.append(item)
        item = kernel()
        item['images']['boot.img']['sha256'] = '0' * 64
        invalid.append(item)
        item = kernel()
        item['model'] = 'SM-G970F'
        invalid.append(item)
        for index, item in enumerate(invalid):
            with self.subTest(case=index), tempfile.TemporaryDirectory() as temporary:
                vendor = self.vendor(Path(temporary))
                with self.assertRaises(RuntimeError):
                    configure_boot_performance(vendor, model='SM-G973F', kernel=copy.deepcopy(item))
                self.assertFalse((vendor / 'etc/s10-performance-profile.sh').exists())
                self.assertFalse((vendor / 'etc/s10-performance-control.json').exists())

    def test_sparse_vendor_bundle_uses_the_reference_security_label(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            reference = self.vendor(root)
            output = root / 'bundle'
            output.mkdir()
            configure_boot_performance(output, reference_vendor=reference, kernel=kernel())
            path = output / 'etc/s10-performance-control.json'
            self.assertEqual(os.getxattr(path, 'security.selinux'), b'u:object_r:vendor_configs_file:s0')
            self.assertEqual(json.loads(path.read_text())['boot_sha256'], ROOTED_SHA)


if __name__ == '__main__':
    unittest.main()
