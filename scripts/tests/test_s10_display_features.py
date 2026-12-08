#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Keep the original 60 Hz display contract when preparing the donor system."""
from pathlib import Path
import os
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from prepare_oneui9_s10_candidate import reconcile_s10_display_features
import prepare_oneui9_s10_candidate as prepare


class DisplayFeaturesTests(unittest.TestCase):
    def test_legacy_panel_keeps_blue_filter_without_unavailable_night_dim_tables(self):
        configure = getattr(prepare, "reconcile_s10_eye_comfort_features", None)
        self.assertIsNotNone(configure, "Donor enhanced-comfort indices exceed the legacy panel's 102 night levels")
        source = Path(__file__).resolve().parents[2] / "out/inputs/oneui9-donor/tree/system/etc/floating_feature.xml"
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            (base / "system/etc").mkdir(parents=True)
            (base / "vendor").mkdir()
            parent = base / "parent.xml"
            parent.write_bytes(source.read_bytes())
            parent.chmod(0o640)
            os.setxattr(parent, "user.s10-test", b"preserved")
            target = base / "system/etc/floating_feature.xml"
            os.link(parent, target)
            original = parent.read_bytes()
            before = {node.tag: node.text for node in ET.parse(target).getroot()}
            (base / "vendor/build.prop").write_text("ro.board.platform=universal9820\nro.product.vendor.model=SM-G973F\n")
            record = configure(base / "system", base / "vendor")
            after = {node.tag: node.text for node in ET.parse(target).getroot()}
            expected = {"SEC_FLOATING_FEATURE_LCD_SUPPORT_BLUE_FILTER_ADAPTIVE_MODE": "2",
                        "SEC_FLOATING_FEATURE_LCD_CONFIG_NIGHT_DIM": "0"}
            self.assertEqual({key: after[key] for key in expected}, expected)
            self.assertEqual({key: value for key, value in before.items() if key not in expected},
                             {key: value for key, value in after.items() if key not in expected})
            self.assertEqual(parent.read_bytes(), original)
            self.assertNotEqual(parent.stat().st_ino, target.stat().st_ino)
            self.assertEqual(parent.stat().st_mode, target.stat().st_mode)
            self.assertEqual(os.getxattr(target, "user.s10-test"), b"preserved")
            self.assertEqual(record["files"]["etc/floating_feature.xml"], prepare.digest(target))
            configure(base / "system", base / "vendor")
            final = target.read_bytes()
            (base / "vendor/build.prop").write_text("ro.board.platform=exynos2400\nro.product.vendor.model=SM-S942B\n")
            with self.assertRaises(RuntimeError):
                configure(base / "system", base / "vendor")
            self.assertEqual(target.read_bytes(), final)

    def test_donor_hfr_does_not_enable_motion_smoothness_on_s10(self):
        source = Path(__file__).resolve().parents[2] / "out/inputs/oneui9-donor/tree/system/etc/floating_feature.xml"
        with tempfile.TemporaryDirectory() as temporary:
            system = Path(temporary)
            (system / "etc").mkdir()
            target = system / "etc/floating_feature.xml"
            target.write_bytes(source.read_bytes())
            original = {node.tag: node.text for node in ET.parse(target).getroot()}
            record = reconcile_s10_display_features(system)
            after = {node.tag: node.text for node in ET.parse(target).getroot()}
            for suffix, expected in (("DEFAULT_REFRESH_RATE", "60"), ("MODE", "0"), ("SUPPORTED_REFRESH_RATE", "60")):
                self.assertEqual(after["SEC_FLOATING_FEATURE_LCD_CONFIG_HFR_" + suffix], expected)
            self.assertEqual({key: value for key, value in original.items() if key not in record["features"]},
                             {key: value for key, value in after.items() if key not in record["features"]})
            before_invalid = target.read_bytes()
            with self.assertRaises(RuntimeError):
                reconcile_s10_display_features(system)
            self.assertEqual(target.read_bytes(), before_invalid)


if __name__ == "__main__":
    unittest.main()
