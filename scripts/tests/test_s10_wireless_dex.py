#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for s10_wireless_dex."""
from pathlib import Path
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import s10_wireless_dex as wdex


def _make_tree(root: Path) -> tuple[Path, Path]:
    sys_dir = root / "system"
    ven_dir = root / "vendor"
    (sys_dir / "etc/init").mkdir(parents=True)
    (sys_dir / "etc/permissions").mkdir(parents=True)
    (sys_dir / "bin").mkdir(parents=True)
    (sys_dir / "app/SmartMirroring").mkdir(parents=True)
    (ven_dir / "etc/selinux").mkdir(parents=True)

    (sys_dir / "etc/floating_feature.xml").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<SecFloatingFeatureSet>\n"
        "    <SEC_FLOATING_FEATURE_ALLSHARE_CONFIG_VERSION>DMC_ONLY</SEC_FLOATING_FEATURE_ALLSHARE_CONFIG_VERSION>\n"
        "    <SEC_FLOATING_FEATURE_COMMON_SUPPORT_KNOX_DESKTOP>FALSE</SEC_FLOATING_FEATURE_COMMON_SUPPORT_KNOX_DESKTOP>\n"
        "</SecFloatingFeatureSet>\n",
        encoding="utf-8",
    )
    (sys_dir / "build.prop").write_text("ro.build.version.release=17\n", encoding="utf-8")
    (sys_dir / "etc/init/remotedisplay.rc").write_text("service remotedisplay /system/bin/remotedisplay\n", encoding="utf-8")
    (sys_dir / "etc/permissions/com.android.media.remotedisplay.xml").write_text("<permissions/>\n", encoding="utf-8")
    (sys_dir / "bin/remotedisplay").write_bytes(b"")
    (sys_dir / "app/SmartMirroring/SmartMirroring.apk").write_bytes(b"")

    (ven_dir / "etc/selinux/vendor_sepolicy.cil").write_text(
        "(allow platform_app_31_0 remotedisplay_service_31_0 (service_manager (find)))\n"
        "(allow remotedisplay_31_0 tsmux_device (chr_file (read write open)))\n"
        "(allow remotedisplay_31_0 media_rw_data_file_31_0 (file (read write)))\n"
        "(allow remotedisplay_31_0 media_rw_data_file_31_0 (dir (ioctl read write add_name remove_name search)))\n"
        "(allow remotedisplay_31_0 tsmux_device (chr_file (read write open)))\n",
        encoding="utf-8",
    )
    return sys_dir, ven_dir


class WirelessDexTests(unittest.TestCase):
    def test_updates_floating_features_rules_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as td:
            sys_dir, ven_dir = _make_tree(Path(td))
            res1 = wdex.configure(Path(td), sys_dir, ven_dir)
            self.assertTrue(res1["system_floating_feature_updated"])
            self.assertIn("SEC_FLOATING_FEATURE_COMMON_SUPPORT_KNOX_DESKTOP", res1["system_ff_keys_updated"])
            self.assertIn("SEC_FLOATING_FEATURE_COMMON_CONFIG_DEX_MODE", res1["system_ff_keys_inserted"])
            self.assertIn("SEC_FLOATING_FEATURE_MMFW_CONFIG_SMART_MIRRORING_PACKAGE_NAME", res1["system_ff_keys_inserted"])
            self.assertIn("SEC_FLOATING_FEATURE_WIFI_SUPPORT_ADPS", res1["system_ff_keys_inserted"])
            self.assertEqual(res1["wfd_hdcp_prop_status"], "updated")
            self.assertTrue(res1["vendor_sepolicy_updated"])
            self.assertEqual(res1["remotedisplay_rules_added"], 3)
            self.assertEqual(res1["remotedisplay_rules_dropped"], 1)

            ff_root = ET.parse(sys_dir / "etc/floating_feature.xml").getroot()
            for key, expected in wdex.DEX_FLOATING_FEATURES.items():
                self.assertEqual(ff_root.findtext(key), expected)

            cil = (ven_dir / "etc/selinux/vendor_sepolicy.cil").read_text(encoding="utf-8")
            self.assertIn("(allow platform_app_31_0 remotedisplay_service (service_manager (find)))", cil)
            self.assertIn("(allow remotedisplay tsmux_device (chr_file (read write open)))", cil)
            self.assertIn("(allow remotedisplay media_rw_data_file_31_0 (file (read write)))", cil)
            self.assertNotIn("\n(allow remotedisplay media_rw_data_file_31_0 (dir ", cil)
            self.assertIn("; dropped vold.te:416 conflict:", cil)
            self.assertIn("wlan.wfd.hdcp=disable\n", (sys_dir / "build.prop").read_text(encoding="utf-8"))

            res2 = wdex.configure(Path(td), sys_dir, ven_dir)
            self.assertFalse(res2["system_floating_feature_updated"])
            self.assertFalse(res2["vendor_sepolicy_updated"])
            self.assertEqual(res2["wfd_hdcp_prop_status"], "unchanged")

    def test_adds_hal_allocator_client_when_declared(self):
        with tempfile.TemporaryDirectory() as td:
            sys_dir, ven_dir = _make_tree(Path(td))
            (sys_dir / "etc/selinux").mkdir(parents=True)
            (sys_dir / "etc/selinux/plat_sepolicy.cil").write_text(
                "(typeattribute hal_allocator_client)\n", encoding="utf-8"
            )
            wdex.configure(Path(td), sys_dir, ven_dir)
            cil = (ven_dir / "etc/selinux/vendor_sepolicy.cil").read_text(encoding="utf-8")
            self.assertIn("(typeattributeset hal_allocator_client (remotedisplay))", cil)

    def test_rejects_duplicate_floating_feature_keys(self):
        with tempfile.TemporaryDirectory() as td:
            sys_dir, ven_dir = _make_tree(Path(td))
            ff = sys_dir / "etc/floating_feature.xml"
            ff.write_text(
                "<SecFloatingFeatureSet>\n"
                "    <SEC_FLOATING_FEATURE_WIFI_SUPPORT_ADPS>TRUE</SEC_FLOATING_FEATURE_WIFI_SUPPORT_ADPS>\n"
                "    <SEC_FLOATING_FEATURE_WIFI_SUPPORT_ADPS>FALSE</SEC_FLOATING_FEATURE_WIFI_SUPPORT_ADPS>\n"
                "</SecFloatingFeatureSet>\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                wdex.configure(Path(td), sys_dir, ven_dir)


if __name__ == "__main__":
    unittest.main()
