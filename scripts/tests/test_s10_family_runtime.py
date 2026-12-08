# SPDX-License-Identifier: GPL-3.0-or-later
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import prepare_s10_family_candidate as family
from s10_models import ROOT, digest

REFERENCE = ROOT / 'out/candidates/yurom-sm-g973f-v35-forum-r1'


class FamilyRuntimeTests(unittest.TestCase):
    def test_cli_pde_preflight_rejects_unknown_native_before_output_creation(self):
        from s10_pde_storage import FEATURE, INPUT_SHA256
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            system = root / 'baseline/tree/system'
            (system / 'bin').mkdir(parents=True)
            (system / 'etc').mkdir()
            (system / 'bin/vold').write_bytes(b'unknown')
            (system / 'etc/floating_feature.xml').write_text(f'<features><{FEATURE}>FALSE</{FEATURE}></features>\n')
            metadata = {'model': 'SM-G973F', 'ce_vold_sha256': INPUT_SHA256}
            (root / 'baseline/input.json').write_text(json.dumps(metadata))
            (root / 'records').mkdir()
            args = SimpleNamespace(baseline=root / 'baseline', output=root / 'output', records=root / 'records',
                                   resume_copy=False, pde_tee=True, pde_bundle=None, kernel=root / 'absent-kernel')
            def images_only(path):
                return {'system.img': family.BASE_SYSTEM, 'vendor.img': family.BASE_VENDOR}[path.name]
            with mock.patch.object(family, 'digest', side_effect=images_only), self.assertRaisesRegex(RuntimeError, 'vold'):
                family.prepare(args)
            self.assertFalse(args.output.exists())
            self.assertEqual(json.loads((root / 'baseline/input.json').read_text()), metadata)

    def test_pde_preflight_rejects_unknown_native_before_other_runtime_repairs(self):
        from s10_pde_storage import FEATURE, INPUT_SHA256
        with tempfile.TemporaryDirectory() as temporary:
            system, vendor = self.fixture(Path(temporary))
            (system / 'bin/vold').write_bytes(b'unknown')
            (system / 'etc/floating_feature.xml').write_text(f'<features><{FEATURE}>FALSE</{FEATURE}></features>\n')
            metadata = {'ce_vold_sha256': INPUT_SHA256}
            before = {str(path.relative_to(Path(temporary))): digest(path)
                      for path in Path(temporary).rglob('*') if path.is_file()}
            with self.assertRaises(RuntimeError):
                family.configure_runtime_compatibility(ROOT, system, vendor, metadata, pde_tee=True)
            self.assertEqual(metadata, {'ce_vold_sha256': INPUT_SHA256})
            self.assertEqual(before, {str(path.relative_to(Path(temporary))): digest(path)
                                     for path in Path(temporary).rglob('*') if path.is_file()})

    def test_pde_storage_is_opt_in_for_each_model_and_records_the_exact_native_contract(self):
        from s10_pde_storage import FEATURE, INPUT_SHA256, OUTPUT_SHA256
        for model in ('SM-G970F', 'SM-G973F', 'SM-G975F'):
            with self.subTest(model=model), tempfile.TemporaryDirectory() as temporary:
                system, vendor = self.fixture(Path(temporary), model)
                shutil.copy2(ROOT / 'out/inputs/oneui9-donor/tree/system/bin/vold', system / 'bin/vold')
                floating = system / 'etc/floating_feature.xml'
                floating.write_text(f'<features><{FEATURE}>FALSE</{FEATURE}></features>\n')
                metadata = {'ce_vold_sha256': INPUT_SHA256,
                            's10_personal_data_compatibility': {'files': {'etc/floating_feature.xml': digest(floating)}}}
                family.configure_runtime_compatibility(ROOT, system, vendor, metadata)
                self.assertNotIn('s10_pde_storage', metadata)
                self.assertEqual(digest(system / 'bin/vold'), INPUT_SHA256)
                family.configure_runtime_compatibility(ROOT, system, vendor, metadata, pde_tee=True)
                self.assertEqual(metadata['ce_vold_sha256'], OUTPUT_SHA256)
                self.assertEqual(metadata['s10_pde_storage']['files']['bin/vold'], OUTPUT_SHA256)
                self.assertEqual(metadata['s10_personal_data_compatibility']['files']['etc/floating_feature.xml'], digest(floating))
                self.assertIn(f'<{FEATURE}>TRUE</{FEATURE}>', floating.read_text())
                before = json.dumps(metadata, sort_keys=True)
                family.configure_runtime_compatibility(ROOT, system, vendor, metadata, pde_tee=True)
                self.assertEqual(json.dumps(metadata, sort_keys=True), before)

    def fixture(self, root, model='SM-G973F'):
        system, vendor = root / 'system', root / 'vendor'
        for name in ('bin/init', 'build.prop', 'lib64/libsnap_aidl.snap.samsung.so',
                'etc/selinux/plat_file_contexts', 'etc/selinux/plat_property_contexts',
                'etc/selinux/plat_seapp_contexts', 'system_ext/etc/selinux/system_ext_property_contexts',
                'system_ext/etc/selinux/system_ext_sepolicy.cil',
                'system_ext/etc/selinux/system_ext_sepolicy_and_mapping.sha256',
                'etc/task_profiles.json', 'etc/init/surfaceflinger.rc', 'framework/telephony-common.jar',
                'etc/sysconfig/allowed-system-preload-apps.xml',
                'priv-app/NetworkStackGoogle/NetworkStackGoogle.apk', 'etc/permissions/GoogleNetworkStack_permissions.xml'):
            target = system / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(REFERENCE / 'tree/system' / name, target)
        (system / 'system_ext/etc/selinux/mapping').mkdir(exist_ok=True)
        vendor.mkdir()
        (vendor / 'build.prop').write_text('ro.board.platform=universal9820\nro.product.vendor.model=' + model + '\n')
        for name in ('etc/selinux/vendor_sepolicy.cil', 'etc/selinux/plat_pub_versioned.cil', 'etc/vintf/manifest.xml'):
            target = vendor / name
            target.parent.mkdir(parents=True, exist_ok=True)
            stock = REFERENCE if model == 'SM-G973F' else ROOT / 'out/inputs' / (model.lower() + '-hwc2')
            shutil.copy2(stock / 'vendor' / name, target)
        return system, vendor

    def test_shared_runtime_repairs_reach_each_family_model_and_repeat_without_repatching(self):
        self.assertTrue(callable(getattr(family, 'configure_runtime_compatibility', None)),
                        'Family preparation omits the accepted enforcing, tethering and RIL repairs')
        for model in ('SM-G970F', 'SM-G973F', 'SM-G975F'):
            with self.subTest(model=model), tempfile.TemporaryDirectory() as temporary:
                system, vendor = self.fixture(Path(temporary), model)
                metadata = {}
                family.configure_runtime_compatibility(ROOT, system, vendor, metadata)
                self.assertEqual(digest(system / 'bin/init'),
                    '78d3644ddc9021364864e5dcdb41e400f28071c0da74b8a6da47171ede4bbb1b')
                self.assertEqual(digest(system / 'lib64/libsnap_aidl.snap.samsung.so'),
                    '05ee0d01b391b78e79a52d3ac9ad8bde0b984a3dd859708cb26df3a7c7d879c4')
                self.assertEqual(set(metadata), {'init_enforcement_restoration', 's10_enforcing_contexts', 's10_tethering_provider', 's10_ril_profiles',
                    's10_ims_mapping', 's10_secure_storage_mapping', 's10_multiclientd_policy', 's10_surfaceflinger_cpuset',
                    's10_mainline_media_storage', 's10_snap_bounded_lookup'})
                self.assertEqual(digest(system / 'priv-app/TetheringGoogle/TetheringGoogle.apk'),
                    '0f44994a1f6ec21e005bf6cdab68c6f50430020a49d4c7a2ac86ead14ca5bcde')
                self.assertEqual(digest(system / 'framework/telephony-common.jar'),
                    '9a3686db5f3e3fc7607760afc68ec9adb2323015bf1c6c843927e70cea6c593a')
                self.assertIn('/dev/cpuset/sf', (system / 'etc/init/surfaceflinger.rc').read_text())
                self.assertIn('(typeattributeset secure_storage_device_31_0 (secure_storage_device))',
                    (system / 'system_ext/etc/selinux/mapping/31.0.cil').read_text())
                self.assertEqual(metadata['s10_ims_mapping']['files'], metadata['s10_secure_storage_mapping']['files'])
                files = {name: checksum for value in metadata.values() for name, checksum in value.get('files', {}).items()}
                self.assertTrue(all(digest(system / name) == checksum for name, checksum in files.items()))
                before = json.dumps(metadata, sort_keys=True)
                family.configure_runtime_compatibility(ROOT, system, vendor, metadata)
                self.assertEqual(json.dumps(metadata, sort_keys=True), before)
                self.assertTrue(all(digest(system / name) == checksum for name, checksum in files.items()))
                init = system / 'bin/init'
                accepted = init.read_bytes()
                init.write_bytes(accepted + b'unreviewed')
                with self.assertRaisesRegex(RuntimeError, 'Unexpected donor init'):
                    family.configure_runtime_compatibility(ROOT, system, vendor, metadata)
                self.assertEqual(json.dumps(metadata, sort_keys=True), before)
                init.write_bytes(accepted)
                (system / 'etc/init/surfaceflinger.rc').write_text('unexpected')
                with self.assertRaisesRegex(RuntimeError, 'surfaceflinger.rc'):
                    family.configure_runtime_compatibility(ROOT, system, vendor, metadata)


if __name__ == '__main__':
    unittest.main()
