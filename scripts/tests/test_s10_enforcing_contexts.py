#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Verify exact legacy contexts without broadening access rules."""
from pathlib import Path
import re
import shutil
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import prepare_oneui9_s10_candidate as candidate

ROOT = Path(__file__).resolve().parents[2]
SYSTEM = ROOT / "out/candidates/yurom-sm-g973f-v35-camera16-test-r1-retry1/tree/system"
FILES = ("etc/selinux/plat_file_contexts", "system_ext/etc/selinux/system_ext_property_contexts",
         "etc/selinux/plat_property_contexts")


class EnforcingContextTests(unittest.TestCase):
    def fixture(self, temporary):
        if not SYSTEM.is_dir():
            self.skipTest("requires the reviewed S10 candidate contexts")
        system = Path(temporary)
        for name in FILES:
            target = system / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(SYSTEM / name, target)
        return system

    def test_only_exact_legacy_names_get_existing_contexts(self):
        self.assertTrue(hasattr(candidate, "reconcile_s10_enforcing_contexts"), "The exact legacy context aliases are missing")
        with tempfile.TemporaryDirectory(prefix="s10-contexts-") as temporary:
            system = self.fixture(temporary)
            before = {name: (system / name).read_bytes() for name in FILES}
            result = candidate.reconcile_s10_enforcing_contexts(system)
            with zipfile.ZipFile(SYSTEM / "framework/semwifi-service.jar") as archive:
                wifi_ap_names = sorted({name for entry in archive.namelist()
                                        if re.fullmatch(r"classes\d*\.dex", entry)
                                        for name in re.findall(rb"vendor\.wifiap\.[A-Za-z0-9_.-]+(?=\x00)", archive.read(entry))})
            self.assertIn(b"vendor.wifiap.kernel.datausage", wifi_ap_names)
            self.assertIn(b"vendor.wifiap.wifisharinglite", wifi_ap_names)
            expected = {
                FILES[0]: b"/dev/ion u:object_r:ion_device:s0\n",
                FILES[1]: b"vendor.wifi.dualconcurrent.interface u:object_r:exported_wifi_prop:s0 exact string\n"
                          + b"".join(name + b" u:object_r:exported_wifi_prop:s0 exact string\n" for name in wifi_ap_names),
                FILES[2]: (b"ro.vendor.build.security_patch u:object_r:vendor_security_patch_level_prop:s0 exact string\n"
                           b"vendor.sec.rild.libpath u:object_r:vendor_default_prop:s0 exact string\n"
                           b"vendor.rild.libargs u:object_r:vendor_default_prop:s0 exact string\n"),
            }
            for name, suffix in expected.items():
                self.assertEqual((system / name).read_bytes(), before[name] + suffix)
            self.assertFalse(result["policy_allow_rules_added"])
            self.assertEqual(set(result["files"]), set(FILES))
            with self.assertRaisesRegex(RuntimeError, "context"):
                candidate.reconcile_s10_enforcing_contexts(system)

    def test_unknown_patch_context_refuses_before_any_file_is_modified(self):
        self.assertTrue(hasattr(candidate, "reconcile_s10_enforcing_contexts"), "The exact legacy context aliases are missing")
        with tempfile.TemporaryDirectory(prefix="s10-contexts-invalid-") as temporary:
            system = self.fixture(temporary)
            invalid = system / FILES[2]
            invalid.write_bytes(invalid.read_bytes() + b"# changed input\n")
            before = {name: (system / name).read_bytes() for name in FILES}
            with self.assertRaisesRegex(RuntimeError, "context"):
                candidate.reconcile_s10_enforcing_contexts(system)
            self.assertEqual({name: (system / name).read_bytes() for name in FILES}, before)

    def test_rild_can_resolve_its_library_without_exposing_other_vendor_properties(self):
        with tempfile.TemporaryDirectory(prefix="s10-rild-contexts-") as temporary:
            system = self.fixture(temporary)
            candidate.reconcile_s10_enforcing_contexts(system)
            rules = [line.split() for line in (system / FILES[2]).read_text().splitlines()
                     if line.strip() and not line.lstrip().startswith("#")]
            def context(name):
                exact = [rule for rule in rules if rule[0] == name and rule[2:3] == ["exact"]]
                if exact:
                    return exact[0][1]
                prefixes = [rule for rule in rules if rule[2:3] != ["exact"] and name.startswith(rule[0])]
                return max(prefixes, key=lambda rule: len(rule[0]))[1] if prefixes else "u:object_r:default_prop:s0"
            for name in ("vendor.sec.rild.libpath", "vendor.rild.libargs"):
                self.assertEqual(context(name), "u:object_r:vendor_default_prop:s0",
                                 "rild cannot read its library configuration under default_prop")
            self.assertEqual(context("vendor.sec.rild.unreviewed"), "u:object_r:default_prop:s0")


if __name__ == "__main__":
    unittest.main()
