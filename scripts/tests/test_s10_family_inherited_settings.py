# SPDX-License-Identifier: GPL-3.0-or-later
import copy
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import prepare_s10_family_candidate as family
from s10_models import ROOT, digest

BASE = ROOT / 'out/candidates/yurom-sm-g973f-v35-forum-r1'
BUNDLE = ROOT / 'out/host-tools/yurom-settings-camera16-version-r13'


class FamilyInheritedSettingsTests(unittest.TestCase):
    def fixture(self, root):
        metadata = json.loads((BASE / 'input.json').read_text())
        bundle = json.loads((BUNDLE / 'manifest.json').read_text())
        from s10_display_defaults import FILES
        paths = set(FILES.values()) | set(metadata['s10_camera_icon']['files']) | {
            'etc/artisan-telemetry.json', 'etc/yurom-brand.json', 'etc/floating_feature.xml',
            'build.prop', 'product/etc/build.prop', 'system_ext/etc/build.prop',
            'system_ext/overlay/S10SettingsSignature.apk'}
        for relative in paths:
            target = root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(BASE / 'tree/system' / relative, target)
        for name, relative in (('framework.jar', 'framework/framework.jar'),
                               ('systemui.apk', 'system_ext/priv-app/SystemUI/SystemUI.apk')):
            target = root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(BUNDLE / name, target)
        return metadata, bundle

    def test_inherited_settings_preserve_payloads_and_select_each_models_geometry(self):
        self.assertTrue(callable(getattr(family, 'configure_inherited_settings', None)),
                        'Family preparation must migrate the already-staged v35 settings')
        for model, padding, density in (('SM-G970F', 56, 480), ('SM-G973F', 64, 420), ('SM-G975F', 100, 420)):
            with self.subTest(model=model), tempfile.TemporaryDirectory() as temporary:
                system = Path(temporary)
                metadata, bundle = self.fixture(system)
                protected = {name: digest(system / name) for name in
                    metadata['s10_camera_icon']['files']}
                with zipfile.ZipFile(system / 'framework/s10-display-defaults.jar') as archive:
                    display_dex = archive.read('classes.dex')
                family.configure_inherited_settings(ROOT, system, metadata, model, 'v35-family-r31-test3', bundle)
                self.assertTrue(all(digest(system / name) == sha for name, sha in protected.items()))
                telemetry = json.loads((system / 'etc/artisan-telemetry.json').read_text())
                self.assertEqual(telemetry, {'schema': 1, 'endpoint': 'https://artisanrom-telemetry.ergyusuf34.workers.dev',
                                             'build': 'v35-family-r31-test3'})
                self.assertTrue(metadata['telemetry']['opt_in_required'])
                if model == 'SM-G973F':
                    features = ET.parse(system / 'etc/floating_feature.xml').getroot()
                    self.assertEqual(features.findtext('SEC_FLOATING_FEATURE_LCD_CONFIG_HFR_MODE'), '0')
                    self.assertEqual(features.findtext('SEC_FLOATING_FEATURE_LCD_CONFIG_HFR_DEFAULT_REFRESH_RATE'), '60')
                    self.assertEqual(features.findtext('SEC_FLOATING_FEATURE_LCD_CONFIG_HFR_SUPPORTED_REFRESH_RATE'), '60')
                display = metadata['s10_display_defaults']
                self.assertEqual((display['model'], display['camera_inset_portrait_dp'], display['default_density']),
                                 (model, padding, density))
                from s10_display_defaults import FILES
                self.assertTrue(all(digest(system / relative) == display['outputs'][name] for name, relative in FILES.items()))
                self.assertEqual(digest(system / 'etc/s10-display-defaults.sh'),
                                 'eb66a7a207ff58312380aba34ba05f951d8720fb85fbcdb78e7400c7666b3aac')
                with zipfile.ZipFile(system / 'framework/s10-display-defaults.jar') as archive:
                    self.assertEqual(archive.read('classes.dex'), display_dex)
                brand = json.loads((system / 'etc/yurom-brand.json').read_text())
                self.assertEqual(brand['model'], model)
                self.assertEqual(brand['version'], 'v35-family-r31-test3')
                self.assertIn('ro.yurom.version=v35-family-r31-test3', (system / 'build.prop').read_text())
                self.assertEqual(digest(system / 'system_ext/overlay/S10SettingsSignature.apk'),
                                 '10f38279f1685e0cb4eee785d1474254b4f6a47d91806e237db318012eb9af13')

    def test_changed_inherited_files_are_rejected_before_any_migration(self):
        self.assertTrue(callable(getattr(family, 'configure_inherited_settings', None)))
        for relative in ('etc/artisan-telemetry.json', 'etc/yurom-brand.json', 'etc/s10-display-defaults.json',
                         'system_ext/overlay/S10SettingsSignature.apk', 'system_ext/overlay/S10CameraIcon.apk',
                         'system_ext/overlay/config/config.xml', 'etc/sysconfig/allowed-system-preload-apps.xml'):
            with self.subTest(path=relative), tempfile.TemporaryDirectory() as temporary:
                system = Path(temporary)
                metadata, bundle = self.fixture(system)
                target = system / relative
                target.write_bytes(target.read_bytes() + b'\nchanged')
                before = {str(p.relative_to(system)): digest(p) for p in system.rglob('*') if p.is_file()}
                saved = copy.deepcopy(metadata)
                with self.assertRaises((RuntimeError, ValueError)):
                    family.configure_inherited_settings(ROOT, system, metadata, 'SM-G973F', 'v35-family-r31-test3', bundle)
                self.assertEqual(metadata, saved)
                self.assertEqual(before, {str(p.relative_to(system)): digest(p) for p in system.rglob('*') if p.is_file()})

    def test_unknown_panel_mode_and_invalid_endpoint_leave_the_candidate_unchanged(self):
        for invalid in ('panel', 'endpoint'):
            with self.subTest(input=invalid), tempfile.TemporaryDirectory() as temporary:
                system = Path(temporary)
                metadata, bundle = self.fixture(system)
                if invalid == 'panel':
                    path = system / 'etc/floating_feature.xml'
                    path.write_text(path.read_text().replace('<SEC_FLOATING_FEATURE_LCD_CONFIG_HFR_MODE>4<',
                                                             '<SEC_FLOATING_FEATURE_LCD_CONFIG_HFR_MODE>8<'))
                before = {str(p.relative_to(system)): digest(p) for p in system.rglob('*') if p.is_file()}
                with self.assertRaisesRegex(ValueError, 'panel feature|HTTPS'):
                    family.configure_inherited_settings(ROOT, system, metadata, 'SM-G973F', 'v35-family-r31-test4',
                                                        bundle, 'http://invalid.example' if invalid == 'endpoint' else None)
                self.assertEqual(before, {str(p.relative_to(system)): digest(p) for p in system.rglob('*') if p.is_file()})


if __name__ == '__main__':
    unittest.main()
