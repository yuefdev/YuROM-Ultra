#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for SDK 37 TetheringGoogle provider and native R37 r7 tethering integration."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import s10_tethering as teth
from s10_tethering import (
    CIL_LINES,
    CIL_MARKER,
    DONOR_SOFTAP_OVERLAYS,
    PROP_LINES,
    PROP_MARKER,
    VENDOR_LEGACY_TETHERING_RC,
    VENDOR_TETHERING_OVERLAY,
    configure,
    configure_native,
    patch_vendor_property_contexts,
    patch_vendor_sepolicy_cil,
    verify_native,
)

APK = "priv-app/TetheringGoogle/TetheringGoogle.apk"
PERMISSIONS = "etc/permissions/privapp-permissions-com.google.android.networkstack.tethering.xml"
HASH = "0f44994a1f6ec21e005bf6cdab68c6f50430020a49d4c7a2ac86ead14ca5bcde"
R37_CAND = ROOT / "out/candidates/yurom-sm-g973f-v35-r37-face"


class TetheringProviderTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.system = Path(self.temporary.name) / "system"
        reference = ROOT / "out/candidates/yurom-sm-g973f-v35-camera16-enforcing-r21/tree/system"
        if not reference.is_dir():
            reference = R37_CAND / "tree/system"
        for relative in ("priv-app/NetworkStackGoogle/NetworkStackGoogle.apk", "build.prop",
                         "etc/sysconfig/allowed-system-preload-apps.xml", "etc/permissions/GoogleNetworkStack_permissions.xml"):
            destination = self.system / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            os.link(reference / relative, destination)
        self.original = {path: path.read_bytes() for path in self.system.rglob("*") if path.is_file()}

    def test_stages_real_provider_without_changing_existing_files(self):
        result = configure(ROOT, self.system)
        self.assertTrue((self.system / APK).is_file(), "USB settings has no ITetheringConnector provider")
        self.assertEqual(hashlib.sha256((self.system / APK).read_bytes()).hexdigest(), HASH)
        permissions = ET.parse(self.system / PERMISSIONS).getroot().findall("privapp-permissions")
        self.assertEqual(len(permissions), 1)
        self.assertEqual(permissions[0].get("package"), "com.google.android.networkstack.tethering")
        self.assertEqual({node.get("name") for node in permissions[0]}, {
            "android.permission.BLUETOOTH_PRIVILEGED", "android.permission.INTERACT_ACROSS_USERS",
            "android.permission.MANAGE_USB", "android.permission.MANAGE_USERS",
            "android.permission.MODIFY_PHONE_STATE", "android.permission.READ_NETWORK_USAGE_HISTORY",
            "android.permission.TETHER_PRIVILEGED", "android.permission.UPDATE_APP_OPS_STATS",
            "android.permission.UPDATE_DEVICE_STATS"})
        self.assertTrue(result["apk_unmodified"])
        for path, before in self.original.items():
            self.assertEqual(path.read_bytes(), before, str(path))
        reference = self.system / "priv-app/NetworkStackGoogle/NetworkStackGoogle.apk"
        self.assertEqual((self.system / APK).stat().st_mode, reference.stat().st_mode)
        if "security.selinux" in os.listxattr(reference):
            self.assertEqual(os.getxattr(self.system / APK, "security.selinux"), os.getxattr(reference, "security.selinux"))

    def test_untrusted_input_is_refused_before_any_output(self):
        checkout = Path(self.temporary.name) / "checkout"
        source = checkout / "out/inputs/tethering-google-seventeen-v1/TetheringGoogle.apk"
        source.parent.mkdir(parents=True)
        source.write_bytes(b"untrusted")
        with self.assertRaisesRegex(RuntimeError, "pinned"):
            configure(checkout, self.system)
        self.assertFalse((self.system / APK).parent.exists())
        self.assertFalse((self.system / PERMISSIONS).exists())

    def test_existing_provider_is_never_overwritten(self):
        target = self.system / APK
        target.parent.mkdir()
        target.write_bytes(b"existing provider")
        with self.assertRaisesRegex(RuntimeError, "existing"):
            configure(ROOT, self.system)
        self.assertEqual(target.read_bytes(), b"existing provider")
        self.assertFalse((self.system / PERMISSIONS).exists())


class NativeTetheringIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="s10-teth-native-")
        self.addCleanup(self.temporary.cleanup)
        self.tmp = Path(self.temporary.name)
        self.system = self.tmp / "system"
        self.vendor = self.tmp / "vendor"

    def _stage_minimal_trees(self):
        if not (R37_CAND / "tree/system/framework/framework-res.apk").is_file():
            self.skipTest("R37 reference candidate unavailable")
        sys_ref = R37_CAND / "tree/system"
        vnd_ref = R37_CAND / "vendor"

        sys_files = [
            "build.prop",
            "framework/framework-res.apk",
            "priv-app/NetworkStackGoogle/NetworkStackGoogle.apk",
            "etc/permissions/GoogleNetworkStack_permissions.xml",
            "etc/sysconfig/allowed-system-preload-apps.xml",
            "etc/selinux/plat_sepolicy.cil",
            "etc/selinux/mapping/31.0.cil",
            "etc/selinux/plat_sepolicy_and_mapping.sha256",
            "system_ext/etc/selinux/system_ext_sepolicy.cil",
            "system_ext/etc/selinux/mapping/31.0.cil",
            "system_ext/etc/selinux/system_ext_sepolicy_and_mapping.sha256",
            "product/etc/selinux/product_sepolicy.cil",
            "product/etc/selinux/product_sepolicy_and_mapping.sha256",
        ]
        for optional in (
            "etc/selinux/mapping/31.0.compat.cil",
            "system_ext/etc/selinux/mapping/31.0.compat.cil",
            "product/etc/selinux/mapping/31.0.cil",
            "product/etc/selinux/mapping/31.0.compat.cil",
        ):
            if (sys_ref / optional).is_file():
                sys_files.append(optional)
        for rel in sys_files:
            src = sys_ref / rel
            dst = self.system / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)

        # Stage donor S26 SoftAp overlays to verify native removal.
        for rel in DONOR_SOFTAP_OVERLAYS:
            d = self.system / rel
            d.mkdir(parents=True, exist_ok=True)
            (d / f"{d.name}.apk").write_bytes(b"donor-softap")

        vnd_files = [
            "overlay/SoftapOverlay/SoftapOverlay.apk",
            "etc/selinux/vendor_property_contexts",
            "etc/selinux/vendor_sepolicy.cil",
            "etc/selinux/plat_pub_versioned.cil",
            "etc/selinux/precompiled_sepolicy",
        ]
        for rel in vnd_files:
            src = vnd_ref / rel
            dst = self.vendor / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            try:
                ctx = os.getxattr(src, "security.selinux")
                os.setxattr(dst, "security.selinux", ctx)
            except OSError:
                pass
        # Stage a legacy bind-mount RC to verify cleanup.
        rc = self.vendor / VENDOR_LEGACY_TETHERING_RC
        rc.parent.mkdir(parents=True, exist_ok=True)
        rc.write_text("on post-fs\n    mount none /vendor/overlay/SoftapOverlay/SoftapOverlay.apk /system/product/overlay/SoftapOverlay/SoftapOverlay.apk bind\n")

    def test_text_patchers_are_idempotent_and_reject_partial_state(self):
        prop_in = "ro.vendor.foo u:object_r:vendor_default_prop:s0"
        prop_out, changed = patch_vendor_property_contexts(prop_in)
        self.assertTrue(changed)
        self.assertEqual(patch_vendor_property_contexts(prop_out), (prop_out, False))
        with self.assertRaises(ValueError):
            patch_vendor_property_contexts(f"{prop_in}\n{PROP_MARKER}\n{PROP_LINES[0]}\n")

        cil_in = "(allow foo bar (file (read)))\n"
        cil_out, changed = patch_vendor_sepolicy_cil(cil_in)
        self.assertTrue(changed)
        self.assertEqual(patch_vendor_sepolicy_cil(cil_out), (cil_out, False))
        with self.assertRaises(ValueError):
            patch_vendor_sepolicy_cil(f"{cil_in}{CIL_MARKER}\n{CIL_LINES[0]}\n")

    def test_configure_native_end_to_end_zero_neverallows_and_idempotent(self):
        self._stage_minimal_trees()
        first = configure_native(ROOT, self.system, self.vendor, recompile_sepolicy=True)
        self.assertEqual(first["sepolicy"]["secilc_n_rc"], 0)
        self.assertEqual(first["sepolicy"]["strict_new_neverallow_count"], 0)
        self.assertIn("product/overlay/SoftapOverlay", first["removed"])
        self.assertIn("product/overlay/SoftapOverlayQC", first["removed"])
        self.assertIn(VENDOR_LEGACY_TETHERING_RC, first["removed"])
        self.assertTrue((self.vendor / VENDOR_TETHERING_OVERLAY).is_file())
        self.assertFalse((self.vendor / VENDOR_LEGACY_TETHERING_RC).exists())

        # Verify sidecars synced.
        self.assertEqual(
            (self.vendor / "etc/selinux/precompiled_sepolicy.plat_sepolicy_and_mapping.sha256").read_bytes(),
            (self.system / "etc/selinux/plat_sepolicy_and_mapping.sha256").read_bytes(),
        )
        # Verify xattr copied on overlay APK and dir if supported on temp filesystem.
        softap = self.vendor / "overlay/SoftapOverlay/SoftapOverlay.apk"
        overlay = self.vendor / VENDOR_TETHERING_OVERLAY
        if "security.selinux" in os.listxattr(softap):
            self.assertEqual(os.getxattr(overlay, "security.selinux"), os.getxattr(softap, "security.selinux"))
            self.assertEqual(os.getxattr(overlay.parent, "security.selinux"), os.getxattr(softap, "security.selinux"))

        # Second invocation must be completely idempotent (0 changes, 0 removals).
        second = configure_native(ROOT, self.system, self.vendor, recompile_sepolicy=True)
        self.assertEqual(second["changed"], [])
        self.assertEqual(second["removed"], [])
        self.assertIsNone(second["sepolicy"])
        self.assertEqual(second["verification"]["overlay_sha256"], first["verification"]["overlay_sha256"])

        # Explicit verification helper passes.
        v = verify_native(self.system, self.vendor)
        self.assertTrue(v["donor_softap_removed"])
        self.assertTrue(v["selinux_rules_present"])

    def test_refuses_when_stock_vendor_softap_missing(self):
        self._stage_minimal_trees()
        (self.vendor / "overlay/SoftapOverlay/SoftapOverlay.apk").unlink()
        with self.assertRaisesRegex(RuntimeError, "Stock Samsung vendor SoftAp"):
            configure_native(ROOT, self.system, self.vendor, recompile_sepolicy=False)
        # Donor overlays must remain untouched on failure.
        for rel in DONOR_SOFTAP_OVERLAYS:
            self.assertTrue((self.system / rel).is_dir())

    def test_refuses_read_only_reference(self):
        ro_sys = ROOT / teth.READ_ONLY_REL / "tree/system"
        with self.assertRaisesRegex(ValueError, "read-only"):
            configure_native(ROOT, ro_sys, self.vendor, recompile_sepolicy=False)


if __name__ == "__main__":
    unittest.main()
