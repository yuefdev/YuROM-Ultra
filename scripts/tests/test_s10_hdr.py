# SPDX-License-Identifier: GPL-3.0-or-later
from pathlib import Path
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import prepare_oneui9_s10_candidate as candidate

KEY = 'SEC_FLOATING_FEATURE_LCD_CONFIG_HW_MDNIE'


class HdrRoutingTests(unittest.TestCase):
    def fixture(self, temporary, value='SLSI', model='SM-G973F'):
        root = Path(temporary)
        system, vendor = root / 'system', root / 'vendor'
        (system / 'etc').mkdir(parents=True)
        vendor.mkdir()
        path = system / 'etc/floating_feature.xml'
        entry = '' if value is None else f'    <{KEY}>{value}</{KEY}>\n'
        path.write_text('<?xml version="1.0"?>\n<SecFloatingFeatureSet>\n'
                        '<!-- Preserve other panel and camera settings. -->\n'
                        '<SEC_FLOATING_FEATURE_MMFW_SUPPORT_HDR2SDR>TRUE</SEC_FLOATING_FEATURE_MMFW_SUPPORT_HDR2SDR>\n'
                        + entry + '</SecFloatingFeatureSet>\n')
        (vendor / 'build.prop').write_text('ro.board.platform=universal9820\nro.product.vendor.model=' + model + '\n')
        configure = getattr(candidate, 'configure_s10_hdr', None)
        self.assertIsNotNone(configure, 'S10 HDR must select the retained DDI path instead of donor Composer3/AIQE')
        return system, vendor, path, configure

    def test_all_models_select_legacy_ddi_without_changing_other_features(self):
        for model in ('SM-G970F', 'SM-G973F', 'SM-G975F'):
            for value in ('SLSI', None, 'DDI'):
                with self.subTest(model=model, value=value), tempfile.TemporaryDirectory() as temporary:
                    system, vendor, path, configure = self.fixture(temporary, value, model)
                    before = (vendor / 'build.prop').read_bytes()
                    result = configure(system, vendor)
                    tree = ET.parse(path).getroot()
                    self.assertEqual(tree.findtext(KEY), 'DDI')
                    self.assertEqual(tree.findtext('SEC_FLOATING_FEATURE_MMFW_SUPPORT_HDR2SDR'), 'TRUE')
                    self.assertIn('<!-- Preserve other panel and camera settings. -->', path.read_text())
                    self.assertEqual((vendor / 'build.prop').read_bytes(), before)
                    self.assertFalse(result['device_playback_tested'])
                    after = path.read_bytes()
                    configure(system, vendor)
                    self.assertEqual(path.read_bytes(), after)

    def test_duplicate_or_unknown_backend_rejects_before_write(self):
        for value in ('QCT', 'SLSI</' + KEY + '><' + KEY + '>DDI'):
            with self.subTest(value=value), tempfile.TemporaryDirectory() as temporary:
                system, vendor, path, configure = self.fixture(temporary, value)
                before = path.read_bytes()
                with self.assertRaises(RuntimeError):
                    configure(system, vendor)
                self.assertEqual(path.read_bytes(), before)

    def test_non_s10_hardware_rejects_before_write(self):
        with tempfile.TemporaryDirectory() as temporary:
            system, vendor, path, configure = self.fixture(temporary, model='SM-S942B')
            before = path.read_bytes()
            with self.assertRaises(RuntimeError):
                configure(system, vendor)
            self.assertEqual(path.read_bytes(), before)


if __name__ == '__main__':
    unittest.main()
