#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for scripts/s10_r8_apps.py."""
from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

_PARENT = Path(__file__).resolve().parent.parent
if (_PARENT / "s10_r8_apps.py").is_file() and str(_PARENT) not in sys.path:
    sys.path.insert(0, str(_PARENT))

import s10_r8_apps as mod

SAMPLE_PRIVAPP_XML = """<?xml version="1.0" encoding="utf-8"?>
<permissions>
    <privapp-permissions package="com.google.android.projection.gearhead">
        <permission name="android.permission.ACTIVITY_EMBEDDING"/>
    </privapp-permissions>
    <privapp-permissions package="com.google.android.googlequicksearchbox">
        <permission name="android.permission.BIND_APPWIDGET"/>
    </privapp-permissions>
</permissions>
"""

SAMPLE_PRELOAD_XML = """<?xml version="1.0" encoding="utf-8"?>
<config>
    <allowed-system-preload package="com.google.android.projection.gearhead"/>
</config>
"""


class R8AppsTests(unittest.TestCase):
    def test_configure_installs_and_updates_xmls_idempotently(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            inp = root / "inputs"
            sys_dir = root / "system"
            inp.mkdir(parents=True)
            (sys_dir / "product/etc/permissions").mkdir(parents=True)
            (sys_dir / "etc/sysconfig").mkdir(parents=True)

            priv_xml = sys_dir / mod.PRIVAPP_GOOGLE_PRODUCT_REL
            preload_xml = sys_dir / mod.ALLOWED_PRELOAD_REL
            priv_xml.write_text(SAMPLE_PRIVAPP_XML, encoding="utf-8")
            preload_xml.write_text(SAMPLE_PRELOAD_XML, encoding="utf-8")

            apk1 = inp / "AndroidAutoStubPrebuilt.apk"
            apk2 = inp / "SLocation.apk"
            apk1.write_bytes(b"fake-aa-apk")
            apk2.write_bytes(b"fake-sloc-apk")

            manifest = {
                "schema": 1,
                "apps": [
                    {
                        "package": "com.google.android.projection.gearhead",
                        "file": "AndroidAutoStubPrebuilt.apk",
                        "target_rel": "product/priv-app/AndroidAutoStubPrebuilt/AndroidAutoStubPrebuilt.apk",
                        "bytes": apk1.stat().st_size,
                        "sha256": hashlib.sha256(apk1.read_bytes()).hexdigest(),
                        "allowed_signers_sha256": [mod.GOOGLE_GEARHEAD_LEGACY_CERT_SHA256],
                    },
                    {
                        "package": "com.samsung.android.location",
                        "file": "SLocation.apk",
                        "target_rel": "app/SLocation/SLocation.apk",
                        "bytes": apk2.stat().st_size,
                        "sha256": hashlib.sha256(apk2.read_bytes()).hexdigest(),
                        "allowed_signers_sha256": [mod.SAMSUNG_PLATFORM_CERT_SHA256],
                    },
                ],
            }
            (inp / "input.json").write_text(json.dumps(manifest), encoding="utf-8")

            rep1 = mod.configure(root, sys_dir, inputs_dir=inp, verify_tools=False)
            self.assertFalse(rep1["velvet_apk_included"])
            self.assertEqual(len(rep1["apps"]), 2)
            self.assertTrue(all(a["changed"] for a in rep1["apps"]))
            self.assertIn("com.samsung.android.location", rep1["allowed_preload_added"])

            # Verify required privapp permissions were added cleanly
            grants = mod.parse_privapp_allowlist(sys_dir / "product/etc/permissions")
            self.assertIn(
                "android.permission.GET_ROLE_HOLDERS",
                grants["com.google.android.projection.gearhead"],
            )
            self.assertIn(
                "com.google.android.finsky.permission.GEARHEAD_SERVICE",
                grants["com.google.android.projection.gearhead"],
            )
            self.assertIn(
                "android.permission.OBSERVE_ROLE_HOLDERS",
                grants["com.google.android.googlequicksearchbox"],
            )
            self.assertIn(
                "com.google.android.googlequicksearchbox.permission.PAUSE_HOTWORD",
                grants["com.google.android.googlequicksearchbox"],
            )

            # Second pass is completely idempotent
            rep2 = mod.configure(root, sys_dir, inputs_dir=inp, verify_tools=False)
            self.assertFalse(any(a["changed"] for a in rep2["apps"]))
            self.assertEqual(rep2["allowed_preload_added"], [])
            self.assertEqual(
                rep2["privapp_permissions_added"]["com.google.android.projection.gearhead"], []
            )
            # Ensure XML stays parseable
            ET.fromstring(priv_xml.read_text(encoding="utf-8"))
            ET.fromstring(preload_xml.read_text(encoding="utf-8"))

    def test_rejects_sha_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            inp = root / "inputs"
            sys_dir = root / "system"
            inp.mkdir(parents=True)
            sys_dir.mkdir(parents=True)
            apk = inp / "SLocation.apk"
            apk.write_bytes(b"tampered")
            (inp / "input.json").write_text(
                json.dumps(
                    {
                        "schema": 1,
                        "apps": [
                            {
                                "package": "com.samsung.android.location",
                                "file": "SLocation.apk",
                                "target_rel": "app/SLocation/SLocation.apk",
                                "bytes": len(b"tampered"),
                                "sha256": "0" * 64,
                                "allowed_signers_sha256": [mod.SAMSUNG_PLATFORM_CERT_SHA256],
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaises(RuntimeError):
                mod.configure(root, sys_dir, inputs_dir=inp, verify_tools=False)

    def test_inject_umwrapper_smali_and_oat_cleanup(self) -> None:
        sample = ".class public Lcom/samsung/android/da/daagent/fwwrapper/UmWrapper;\n.super Ljava/lang/Object;\n"
        out1, changed1 = mod.inject_umwrapper_send_broadcast_smali(sample)
        self.assertTrue(changed1)
        self.assertIn("sendBroadcastProfileAddedIntent(Landroid/content/Context;I)V", out1)
        out2, changed2 = mod.inject_umwrapper_send_broadcast_smali(out1)
        self.assertFalse(changed2)
        self.assertEqual(out1, out2)

        with tempfile.TemporaryDirectory() as td:
            sys_dir = Path(td) / "system"
            oat64 = sys_dir / "framework/oat/arm64"
            oat64.mkdir(parents=True)
            for name in (
                "com.samsung.bbc.odex",
                "com.samsung.bbc.odex.fsv_meta",
                "com.samsung.bbc.vdex",
                "services.odex",
            ):
                (oat64 / name).write_bytes(b"oat")
            removed = mod._remove_com_samsung_bbc_oat(sys_dir)
            self.assertEqual(
                sorted(removed),
                [
                    "framework/oat/arm64/com.samsung.bbc.odex",
                    "framework/oat/arm64/com.samsung.bbc.odex.fsv_meta",
                    "framework/oat/arm64/com.samsung.bbc.vdex",
                ],
            )
            self.assertTrue((oat64 / "services.odex").is_file())

    def test_daagent_install_creates_preinstall_xml_when_missing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            inp = root / "inputs"
            sys_dir = root / "system"
            inp.mkdir(parents=True)
            (sys_dir / "product/etc/permissions").mkdir(parents=True)
            (sys_dir / mod.PRIVAPP_GOOGLE_PRODUCT_REL).write_text(
                SAMPLE_PRIVAPP_XML, encoding="utf-8"
            )
            apk = inp / "DAAgent.apk"
            apk.write_bytes(b"fake-daagent")
            (inp / "input.json").write_text(
                json.dumps(
                    {
                        "schema": 1,
                        "apps": [
                            {
                                "package": "com.samsung.android.da.daagent",
                                "file": "DAAgent.apk",
                                "target_rel": "app/DAAgent/DAAgent.apk",
                                "bytes": apk.stat().st_size,
                                "sha256": hashlib.sha256(apk.read_bytes()).hexdigest(),
                                "allowed_signers_sha256": [mod.SAMSUNG_PLATFORM_CERT_SHA256],
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            rep1 = mod.configure(root, sys_dir, inputs_dir=inp, verify_tools=False)
            self.assertTrue(rep1["daagent_preinstall_created"])
            self.assertTrue((sys_dir / mod.DAAGENT_PREINSTALL_REL).is_file())
            rep2 = mod.configure(root, sys_dir, inputs_dir=inp, verify_tools=False)
            self.assertFalse(rep2["daagent_preinstall_created"])

    def test_parse_aapt2_metadata_sdk36_output(self) -> None:
        badging = (
            "package: name='com.google.android.projection.gearhead' versionCode='12566220' "
            "versionName='1.2.566220-stub'\n"
            "minSdkVersion:'28'\n"
            "targetSdkVersion:'37'\n"
            "uses-library:'com.samsung.bbc'\n"
        )
        perms = "package: com.google.android.projection.gearhead\nuses-permission: name='android.permission.GET_ROLE_HOLDERS'\n"
        with mock.patch.object(mod.subprocess, "check_output", side_effect=[badging, perms]):
            meta = mod.parse_aapt2_metadata(Path("/tmp/fake.apk"), "aapt2")
        self.assertEqual(meta["min_sdk"], 28)
        self.assertEqual(meta["target_sdk"], 37)
        self.assertEqual(meta["required_java_libs"], ["com.samsung.bbc"])
        self.assertEqual(meta["requested_permissions"], ["android.permission.GET_ROLE_HOLDERS"])


    def test_real_r8_apps_manifest_omits_slocation_and_cleans_stale_dir(self) -> None:
        real_manifest = json.loads(
            (_PARENT.parent / mod.DEFAULT_INPUT_REL / "input.json").read_text(encoding="utf-8")
        )
        pkgs = [a["package"] for a in real_manifest["apps"]]
        self.assertIs(real_manifest["slocation_included"], False)
        self.assertNotIn("com.samsung.android.location", pkgs)
        self.assertEqual(
            pkgs,
            [
                "com.google.android.projection.gearhead",
                "com.sec.android.app.quicktool",
                "com.samsung.android.da.daagent",
            ],
        )

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            inp = root / "inputs"
            sys_dir = root / "system"
            inp.mkdir(parents=True)
            (sys_dir / "product/etc/permissions").mkdir(parents=True)
            (sys_dir / mod.PRIVAPP_GOOGLE_PRODUCT_REL).write_text(
                SAMPLE_PRIVAPP_XML, encoding="utf-8"
            )
            (sys_dir / "app/SLocation").mkdir(parents=True)
            (sys_dir / "app/SLocation/SLocation.apk").write_bytes(b"stale")
            (inp / "input.json").write_text(json.dumps({"schema": 1, "apps": []}), encoding="utf-8")

            rep = mod.configure(root, sys_dir, inputs_dir=inp, verify_tools=False)
            self.assertIs(rep["slocation_included"], False)
            self.assertTrue(rep["slocation_removed"])
            self.assertFalse((sys_dir / "app/SLocation").exists())


if __name__ == "__main__":
    unittest.main()
