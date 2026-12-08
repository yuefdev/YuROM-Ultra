# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise the pinned Samsung AIDL upgrade against the actual HWC1 inputs."""
import importlib.util
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from s10_models import ROOT, digest

REFERENCE = ROOT / "out/candidates/yurom-sm-g973f-v35-camera16-enforcing-r25"
OLD_SERVICE = "bin/hw/vendor.samsung.hardware.vibrator@2.2-service"
OLD_RC = "etc/init/vendor.samsung.hardware.vibrator@2.2-service.rc"


class VibratorTests(unittest.TestCase):
    def fixture(self, temporary):
        self.assertIsNotNone(importlib.util.find_spec("s10_vibrator"), "SDK 37 needs the declared AIDL vibrator")
        from s10_vibrator import configure
        system, vendor = Path(temporary) / "system", Path(temporary) / "vendor"
        (system / "lib64").mkdir(parents=True)
        for relative in ("build.prop", "lib64/libvibratorservice.so"):
            os.link(REFERENCE / "tree/system" / relative, system / relative)
        for relative in ("build.prop", "etc/vintf/manifest.xml", "etc/selinux/vendor_file_contexts", OLD_SERVICE, OLD_RC):
            target = vendor / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            os.link(REFERENCE / "vendor" / relative, target)
        (vendor / "lib64").mkdir()
        (vendor / "etc/vintf/manifest").mkdir()
        return configure, system, vendor

    def test_declared_aidl_service_replaces_only_legacy_vibrator_contract(self):
        with tempfile.TemporaryDirectory() as temporary:
            configure, system, vendor = self.fixture(temporary)
            before = ET.parse(vendor / "etc/vintf/manifest.xml").getroot()
            expected = [ET.tostring(hal) for hal in before if "vibrator" not in (hal.findtext("name") or "")]
            original = digest(REFERENCE / "vendor/etc/vintf/manifest.xml")
            result = configure(ROOT, system, vendor)
            self.assertFalse((vendor / OLD_SERVICE).exists())
            self.assertFalse((vendor / OLD_RC).exists())
            actual = ET.parse(vendor / "etc/vintf/manifest.xml").getroot()
            self.assertEqual([ET.tostring(hal) for hal in actual], expected)
            declaration = ET.parse(vendor / "etc/vintf/manifest/vendor.samsung.hardware.vibrator-default.xml").getroot()
            hal, = declaration.findall("hal")
            self.assertEqual((hal.get("format"), hal.findtext("version"), hal.findtext("fqname")),
                             ("aidl", "2", "IVibrator/default"))
            for name, checksum in result["files"].items():
                self.assertEqual(digest(vendor / name), checksum)
            binary = vendor / "bin/hw/vendor.samsung.hardware.vibrator-service"
            self.assertEqual(os.getxattr(binary, "security.selinux"), b"u:object_r:hal_vibrator_default_exec:s0\0")
            self.assertEqual(binary.stat().st_mode & 0o777, 0o755)
            self.assertEqual(digest(REFERENCE / "vendor/etc/vintf/manifest.xml"), original)
            self.assertFalse(result["policy_allow_rules_added"])

    def test_conflicting_destination_rejects_before_manifest_or_service_changes(self):
        with tempfile.TemporaryDirectory() as temporary:
            configure, system, vendor = self.fixture(temporary)
            destination = vendor / "bin/hw/vendor.samsung.hardware.vibrator-service"
            destination.symlink_to(vendor / OLD_SERVICE)
            before = (vendor / "etc/vintf/manifest.xml").read_bytes()
            with self.assertRaises(RuntimeError):
                configure(ROOT, system, vendor)
            self.assertEqual((vendor / "etc/vintf/manifest.xml").read_bytes(), before)
            self.assertTrue((vendor / OLD_SERVICE).is_file())
            self.assertTrue((vendor / OLD_RC).is_file())


if __name__ == "__main__":
    unittest.main()
