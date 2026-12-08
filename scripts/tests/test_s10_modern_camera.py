#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Check the real signed Camera upgrade and hardlinked-baseline preservation."""
import copy
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from s10_models import digest

BASELINE = ROOT / "out/candidates/yurom-sm-g973f-v35-samsung-hdr-r1"
INPUT = ROOT / "out/inputs/samsung-camera-extremerom-sixteen-v1/SamsungCamera.apk"
FRAMEWORK = ROOT / "out/host-tools/yurom-settings-camera16-version-r13/framework.jar"
MODULE = ROOT / "scripts/s10_modern_camera.py"
CAMERA = "priv-app/SamsungCamera/SamsungCamera.apk"


@unittest.skipUnless(sys.platform == "linux" and os.geteuid() == 0 and INPUT.is_file() and BASELINE.is_dir(),
                     "requires the verified Linux S10 candidate and signed modern Camera input")
class ModernCameraTest(unittest.TestCase):
    def load(self):
        self.assertTrue(MODULE.is_file(), "The coherent modern Camera staging layer is missing")
        spec = importlib.util.spec_from_file_location("s10_modern_camera", MODULE)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def fixture(self, folder, baseline=BASELINE):
        system, vendor = folder / "system", folder / "vendor"
        system.mkdir()
        vendor.mkdir()
        manifest = json.loads((baseline / "input.json").read_text())
        original = baseline / "tree/system"
        app = system / "priv-app/SamsungCamera"
        app.parent.mkdir()
        subprocess.run(["cp", "-al", str(original / "priv-app/SamsungCamera"), str(app)], check=True)
        paths = ["build.prop", "framework/framework-res.apk", "framework/semextendedformat.jar", "framework/secimaging.jar",
                 "etc/floating_feature.xml", "etc/permissions/privapp-permissions-com.sec.android.app.camera.xml",
                 "etc/sysconfig/allowed-system-preload-apps.xml", "system_ext/overlay/config/config.xml",
                 "system_ext/overlay/S10CameraIcon.apk", "cameradata/camera-feature.xml"]
        paths += [str(path.relative_to(original)) for path in (original / "etc").glob("public.libraries*.txt")]
        paths += ["lib64/" + name for name in ("libMyFilterPlugin.camera.samsung.so", "libagifencoder.quram.so",
                  "libexifa.camera.samsung.so", "libjpega.camera.samsung.so", "libsecimaging_pdk.camera.samsung.so",
                  "libsimba.media.samsung.so")]
        for relative in paths:
            target = system / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            os.link(original / relative, target)
        if not FRAMEWORK.is_file():
            self.skipTest("requires the verified Camera version compatibility bundle")
        os.link(FRAMEWORK, system / "framework/framework.jar")
        for relative in ("build.prop", "etc/public.libraries.txt", "lib64/egl/libGLES_mali.so"):
            target = vendor / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            os.link(baseline / "vendor" / relative, target)
        (vendor / "lib64/libOpenCL.so").symlink_to("/vendor/lib64/egl/libGLES_mali.so")
        return system, vendor, manifest

    def test_upgrade_keeps_signed_payloads_and_does_not_modify_hardlinked_baseline(self):
        module = self.load()
        with tempfile.TemporaryDirectory(prefix="s10-modern-camera-test-") as temporary:
            system, vendor, manifest = self.fixture(Path(temporary))
            old_apk = digest(system / CAMERA)
            old_native = digest(system / "priv-app/SamsungCamera/lib/arm64/libnode-jni.so")
            features = digest(system / "cameradata/camera-feature.xml")
            floating_before = (system / "etc/floating_feature.xml").read_text()
            result = module.configure(ROOT, system, vendor, manifest)
            self.assertEqual(digest(system / CAMERA), module.APK_SHA256)
            self.assertEqual(digest(BASELINE / "tree/system" / CAMERA), old_apk)
            self.assertEqual(digest(BASELINE / "tree/system/priv-app/SamsungCamera/lib/arm64/libnode-jni.so"), old_native)
            self.assertEqual(digest(system / "cameradata/camera-feature.xml"), features)
            floating_after = (system / "etc/floating_feature.xml").read_text()
            key = "SEC_FLOATING_FEATURE_CAMERA_CONFIG_QRCODE_INTERVAL"
            before_values = {node.tag: node.text for node in ET.fromstring(floating_before)}
            after_values = {node.tag: node.text for node in ET.fromstring(floating_after)}
            self.assertEqual(after_values.pop(key, None), "250", "Camera16 requires a non-negative QR interval")
            codec_key = "SEC_FLOATING_FEATURE_CAMERA_CONFIG_VENDOR_LIB_INFO"
            self.assertEqual(after_values.pop(codec_key), before_values.pop(codec_key) + ",image_codec.samsung.v2",
                             "The installed software codec must resolve to a real node instead of ImageCodecDummyNode")
            self.assertEqual(after_values, before_values)
            self.assertEqual(module.configure_features(floating_after), floating_after)
            self.assertEqual((BASELINE / "tree/system/etc/floating_feature.xml").read_text(), floating_before)
            with zipfile.ZipFile(INPUT) as archive:
                for name in archive.namelist():
                    if name.startswith("lib/arm64-v8a/") and name.endswith(".so"):
                        self.assertEqual((system / "priv-app/SamsungCamera/lib/arm64" / Path(name).name).read_bytes(), archive.read(name))
            self.assertFalse((system / "priv-app/SamsungCamera/SamsungCamera.apk.prof").exists())
            self.assertFalse((system / "system_ext/overlay/S10CameraIcon.apk").exists())
            self.assertNotIn("com.artisanrom.s10.camera.icon", (system / "system_ext/overlay/config/config.xml").read_text())
            self.assertNotIn("com.artisanrom.s10.camera.icon", (system / "etc/sysconfig/allowed-system-preload-apps.xml").read_text())
            self.assertEqual(manifest["samsung_camera_integration"]["version_name"], "16.0.00.66")
            self.assertFalse(result["device_camera_tested"])
            for relative, expected in result["files"].items():
                self.assertEqual(digest(system / relative), expected)

    def test_changed_legacy_library_is_rejected_before_apk_or_metadata_changes(self):
        module = self.load()
        with tempfile.TemporaryDirectory(prefix="s10-modern-camera-reject-") as temporary:
            system, vendor, manifest = self.fixture(Path(temporary))
            library = system / "priv-app/SamsungCamera/lib/arm64/libnode-jni.so"
            library.unlink()
            library.write_bytes(b"unexpected native library")
            original = digest(system / CAMERA)
            before = copy.deepcopy(manifest)
            with self.assertRaisesRegex(RuntimeError, "native|Camera"):
                module.configure(ROOT, system, vendor, manifest)
            self.assertEqual(digest(system / CAMERA), original)
            self.assertEqual(manifest, before)

    def test_qr_interval_preserves_configured_values_and_rejects_ambiguous_xml(self):
        module = self.load()
        key = "SEC_FLOATING_FEATURE_CAMERA_CONFIG_QRCODE_INTERVAL"
        codec = "<SEC_FLOATING_FEATURE_CAMERA_CONFIG_VENDOR_LIB_INFO>image_codec.samsung.v2</SEC_FLOATING_FEATURE_CAMERA_CONFIG_VENDOR_LIB_INFO>"
        for value in ("0", "500"):
            text = f"<SecFloatingFeatureSet>{codec}<{key}>{value}</{key}></SecFloatingFeatureSet>"
            self.assertEqual(module.configure_features(text), text)
        for text in (f"<SecFloatingFeatureSet><{key}>-1</{key}></SecFloatingFeatureSet>",
                     f"<SecFloatingFeatureSet><{key}>250</{key}><{key}>500</{key}></SecFloatingFeatureSet>",
                     "<unexpected/>"):
            with self.assertRaises((RuntimeError, ValueError)):
                module.configure_features(text)

    def test_software_codec_rejects_conflicting_or_missing_processing_inventory(self):
        module = self.load()
        key = "SEC_FLOATING_FEATURE_CAMERA_CONFIG_VENDOR_LIB_INFO"
        for inventory in ("image_codec.samsung.v1", "image_codec.samsung.v2,image_codec.samsung.v2",
                          "image_codec.other.v2", ""):
            text = f"<SecFloatingFeatureSet><{key}>{inventory}</{key}></SecFloatingFeatureSet>"
            with self.subTest(inventory=inventory), self.assertRaises(RuntimeError):
                module.configure_features(text)
        with self.assertRaises(RuntimeError):
            module.configure_features("<SecFloatingFeatureSet></SecFloatingFeatureSet>")

    def test_changed_software_codec_is_rejected_before_apk_features_or_metadata_changes(self):
        module = self.load()
        with tempfile.TemporaryDirectory(prefix="s10-modern-codec-reject-") as temporary:
            system, vendor, manifest = self.fixture(Path(temporary))
            library = system / "lib64/libsimba.media.samsung.so"
            library.unlink()
            library.write_bytes(b"unexpected software codec")
            before = copy.deepcopy(manifest)
            original_apk = digest(system / CAMERA)
            original_features = digest(system / "etc/floating_feature.xml")
            with self.assertRaisesRegex(RuntimeError, "codec|Codec"):
                module.configure(ROOT, system, vendor, manifest)
            self.assertEqual(digest(system / CAMERA), original_apk)
            self.assertEqual(digest(system / "etc/floating_feature.xml"), original_features)
            self.assertEqual(manifest, before)

    def test_missing_oneui_version_adapter_refuses_before_camera_changes(self):
        module = self.load()
        with tempfile.TemporaryDirectory(prefix="s10-modern-camera-version-reject-") as temporary:
            system, vendor, manifest = self.fixture(Path(temporary))
            framework = system / "framework/framework.jar"
            if framework.exists():
                framework.unlink()
            os.link(BASELINE / "tree/system/framework/framework.jar", framework)
            original = digest(system / CAMERA)
            before = copy.deepcopy(manifest)
            with self.assertRaisesRegex(RuntimeError, "version.*framework|framework.*version"):
                module.configure(ROOT, system, vendor, manifest)
            self.assertEqual(digest(system / CAMERA), original)
            self.assertEqual(manifest, before)

    def test_s10e_uses_its_own_verified_stock_apk_envelope(self):
        module = self.load()
        baseline = ROOT / "out/candidates/yurom-sm-g970f-v35-samsung-hdr-r1-retry1"
        if not baseline.is_dir():
            self.skipTest("requires the verified S10e baseline")
        with tempfile.TemporaryDirectory(prefix="s10e-modern-camera-test-") as temporary:
            system, vendor, manifest = self.fixture(Path(temporary), baseline)
            framework = system / "framework/framework.jar"
            framework.unlink()
            side_bundle = ROOT / "out/host-tools/yurom-settings-camera16-version-r13-s10e"
            os.link(side_bundle / "framework.jar", framework)
            self.assertEqual(digest(system / CAMERA), "f9513dda69e0e43477b71c4ecbf711ea149030fa334ceb71968af844b79d947a")
            result = module.configure(ROOT, system, vendor, manifest)
            self.assertEqual(digest(system / CAMERA), module.APK_SHA256)
            self.assertEqual(result["files"]["framework/framework.jar"],
                             "73c5785cce444e393bbe8e793c41da128e2013cd3840a1911b507864c52f2988")

    def test_s10e_side_sensor_framework_is_rejected_on_the_in_display_sensor_model(self):
        module = self.load()
        with tempfile.TemporaryDirectory(prefix="s10-camera-sensor-reject-") as temporary:
            system, vendor, manifest = self.fixture(Path(temporary))
            framework = system / "framework/framework.jar"
            framework.unlink()
            os.link(ROOT / "out/host-tools/yurom-settings-camera16-version-r13-s10e/framework.jar", framework)
            before = digest(system / CAMERA)
            with self.assertRaisesRegex(RuntimeError, "version.*framework|framework.*version"):
                module.configure(ROOT, system, vendor, manifest)
            self.assertEqual(digest(system / CAMERA), before)


if __name__ == "__main__":
    unittest.main()
