#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Verify hardware preservation, model DTBO, native bundle and FBE contracts before packing."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from prepare_s10_family_candidate import signature
from s10_models import MODELS, ROOT, digest, layout_for


def main(args):
    manifest = json.loads((args.candidate / "input.json").read_text())
    model = manifest["model"]
    assert model in MODELS and manifest["stock_build"] == MODELS[model]["build"]
    system, vendor = args.candidate / "tree/system", args.candidate / "vendor"
    from prepare_oneui9_s10_candidate import INIT_ENFORCING_SHA256
    enforcement = manifest["init_enforcement_restoration"]
    assert digest(system / "bin/init") == enforcement["sha256"] == INIT_ENFORCING_SHA256
    assert enforcement["policy_allow_rules_added"] is False
    for name in ("s10_enforcing_contexts", "s10_tethering_provider", "s10_ril_profiles"):
        if manifest.get(name):
            for relative, expected in manifest[name]["files"].items():
                assert digest(system / relative) == expected
    if manifest.get("s10_ims_mapping"):
        for name, expected in manifest["s10_ims_mapping"]["files"].items():
            assert digest(system / name) == expected
    if manifest.get("s10_secure_storage_mapping"):
        secure_storage = manifest["s10_secure_storage_mapping"]
        assert not secure_storage["policy_allow_rules_added"] and secure_storage["tee_storage_data_unchanged"]
        for name, expected in secure_storage["files"].items():
            assert digest(system / name) == expected
    if manifest.get("s10_multiclientd_policy"):
        for name, expected in manifest["s10_multiclientd_policy"]["vendor_files"].items():
            assert digest(vendor / name) == expected
    if manifest.get("s10_surfaceflinger_cpuset"):
        cpuset = manifest["s10_surfaceflinger_cpuset"]
        assert cpuset["cpuset"] == "/sf" and cpuset["root_mask_unchanged"] and cpuset["masks_inherited_from_kernel"]
        assert cpuset["task_profiles_unchanged"] and not cpuset["policy_allow_rules_added"]
        for name, expected in cpuset["files"].items():
            assert digest(system / name) == expected
    if manifest.get("s10_modern_camera"):
        from s10_modern_camera import APK_SHA256, CAMERA, CODEC_LIBRARY_SHA256, SIDE_VERSION_FRAMEWORK_SHA256, VERSION_FRAMEWORK_SHA256
        camera = manifest["s10_modern_camera"]
        assert digest(system / CAMERA) == camera["apk_sha256"] == APK_SHA256
        assert manifest["samsung_camera_integration"]["apk_sha256"] == APK_SHA256
        framework_sha = digest(system / "framework/framework.jar")
        assert (model == "SM-G970F" and framework_sha == SIDE_VERSION_FRAMEWORK_SHA256) or framework_sha in (
            VERSION_FRAMEWORK_SHA256, "f3d6f1ae239d986771fa1291c8f437510c51f65469de7ac3083a003b0cfff45c",
            "946dce957764a56341e8b5f5f6a4821b30dc6d87607a1c34456738f405d8ff30")
        features = ET.parse(system / "etc/floating_feature.xml").getroot()
        intervals = features.findall("SEC_FLOATING_FEATURE_CAMERA_CONFIG_QRCODE_INTERVAL")
        assert len(intervals) == 1 and intervals[0].text.strip().isdigit() and int(intervals[0].text) >= 0
        inventories = features.findall("SEC_FLOATING_FEATURE_CAMERA_CONFIG_VENDOR_LIB_INFO")
        assert len(inventories) == 1
        assert [value for value in inventories[0].text.split(",") if value.split(".")[0] == "image_codec"] == ["image_codec.samsung.v2"]
        assert digest(system / "lib64/libsimba.media.samsung.so") == CODEC_LIBRARY_SHA256
        for name, expected in camera["files"].items():
            assert digest(system / name) == expected
        for name in camera["removed_files"]:
            assert not (system / name).exists()
    if manifest.get("s10_hdr_compatibility"):
        features = ET.parse(system / "etc/floating_feature.xml").getroot()
        assert [node.text for node in features.findall("SEC_FLOATING_FEATURE_LCD_CONFIG_HW_MDNIE")] == ["DDI"]
        for name, expected in manifest["s10_hdr_compatibility"]["files"].items():
            assert digest(system / name) == expected
    if manifest.get("s10_hfr_compatibility"):
        hfr = manifest["s10_hfr_compatibility"]
        assert hfr["inlined_main_display_hfr_mode"] == 0 and hfr["inlined_main_display_refresh_rates"] == [60]
        assert hfr["nfc_antenna_validation_retained"]
        for name, expected in hfr["files"].items():
            assert digest(system / name) == expected
    if manifest.get("s10_eye_comfort_features"):
        features = ET.parse(system / "etc/floating_feature.xml").getroot()
        assert [node.text for node in features.findall("SEC_FLOATING_FEATURE_LCD_SUPPORT_BLUE_FILTER_ADAPTIVE_MODE")] == ["2"]
        assert [node.text for node in features.findall("SEC_FLOATING_FEATURE_LCD_CONFIG_NIGHT_DIM")] == ["0"]
        for name, expected in manifest["s10_eye_comfort_features"]["files"].items():
            assert digest(system / name) == expected
    if manifest.get("s10_samsung_apps"):
        from s10_samsung_apps import APPS
        apps = manifest["s10_samsung_apps"]
        expected_apps = {row[0] for row in APPS}
        if not manifest.get("s10_media_retriever_compatibility"):
            expected_apps.discard("com.samsung.android.video")
        assert {app["package"] for app in apps["apps"]} == expected_apps
        for name, expected in apps["files"].items():
            assert digest(system / name) == expected
        for name in apps["removed_files"]:
            assert not (system / name).exists()
    if manifest.get("s10_bluetooth_audio"):
        from s10_bluetooth_audio import FRAGMENT, FRAGMENT_BYTES, INCLUDE, INPUTS, OVERLAY_INPUT_SHA256, POLICY
        bluetooth_audio = manifest["s10_bluetooth_audio"]
        assert not bluetooth_audio["policy_allow_rules_added"] and not bluetooth_audio["paired_audio_or_disconnect_tested"]
        assert set(bluetooth_audio["vendor_files"]) == set(INPUTS) | {POLICY, FRAGMENT}
        assert (vendor / FRAGMENT).read_bytes() == FRAGMENT_BYTES
        for name, expected in bluetooth_audio["vendor_files"].items():
            assert digest(vendor / name) == expected
            if name in INPUTS:
                assert expected == INPUTS[name]
        assert len(bluetooth_audio["files"]) == 14
        for name, expected in bluetooth_audio["files"].items():
            data = (system / name).read_bytes()
            assert digest(system / name) == expected and data.count(INCLUDE) == 1
            assert hashlib.sha256(data.replace(INCLUDE, b"", 1)).hexdigest() == OVERLAY_INPUT_SHA256
    if manifest.get("s10_media_retriever_compatibility"):
        retriever = manifest["s10_media_retriever_compatibility"]
        assert retriever["colour_formats"] == ["RGB_565", "ARGB_8888"]
        assert retriever["validation_and_original_decoder_errors_preserved"]
        for name, expected in retriever["files"].items():
            assert digest(system / name) == expected
    assert not (args.candidate / "tree/adb_keys").exists() and not (system / "etc/security/adb_keys").exists()
    from prepare_oneui9_s10_candidate import properties
    build_properties = properties(system / "build.prop")
    assert build_properties.get("ro.debuggable") == ["0"]
    assert build_properties.get("ro.adb.secure") == build_properties.get("ro.secure") == ["1"]
    assert build_properties.get("ro.sys.sdcardfs") == ["0"]
    assert build_properties.get("external_storage.sdcardfs.enabled") == ["false"]
    for name, expected in manifest["s10_mainline_media_storage"]["files"].items():
        assert digest(system / name) == expected
    from s10_snap import LIBRARY as SNAP_LIBRARY, OUTPUT_SHA256 as SNAP_SHA256
    snap = manifest["s10_snap_bounded_lookup"]
    assert digest(system / SNAP_LIBRARY) == snap["files"][SNAP_LIBRARY] == SNAP_SHA256
    assert snap["original_errors_preserved"] and snap["vendor_transport_unchanged"]
    assert snap["inference_functionality_claimed"] is False and snap["policy_allow_rules_added"] is False
    from s10_pde_storage import verify_configuration
    verify_configuration(system, manifest)
    bundle = json.loads((args.bundle / "manifest.json").read_text())
    for label, spec in bundle["inputs"].items():
        target = system / spec["path"]
        expected = bundle["outputs"][label + target.suffix]
        if label == "settings" and manifest.get("s10_nfc_compatibility"):
            nfc = manifest["s10_nfc_compatibility"]
            assert nfc["original_sha256"] == expected
            assert nfc["stock_antenna_position"] == 1 and nfc["validation_and_error_paths_retained"]
            expected = nfc["files"][spec["path"]]
        assert digest(target) == expected
    assert digest(system / "framework/artisan-control-broker.jar") == bundle["outputs"]["ArtisanControlBroker.jar"]
    if manifest.get("s10_personal_data_compatibility"):
        from s10_personal_data import FEATURE
        features = {node.tag: node.text for node in ET.parse(system / "etc/floating_feature.xml").getroot()}
        assert features[FEATURE] == ("TRUE" if "s10_pde_storage" in manifest else "FALSE")
        for name, expected in manifest["s10_personal_data_compatibility"]["files"].items():
            assert digest(system / name) == expected
    if manifest.get("s10_webview"):
        from s10_webview import OUTPUT_SHA, PATH
        webview = manifest["s10_webview"]
        assert webview["files"] == {PATH: OUTPUT_SHA} and digest(system / PATH) == OUTPUT_SHA
        assert webview["abis"] == ["arm64-v8a", "armeabi-v7a"] and webview["apk_unmodified"]
        for name in webview["removed_files"]:
            assert not (system / name).exists() and not (system / name).is_symlink()
    if manifest.get("telemetry"):
        telemetry = json.loads((system / "etc/artisan-telemetry.json").read_text())
        assert telemetry["schema"] == 1 and telemetry["build"] == manifest["distribution"]["version"]
        assert telemetry["endpoint"] == manifest["telemetry"].get("endpoint", "")
        assert not (args.candidate / "tree/data/system/artisan-control/telemetry.json").exists()
        assert manifest["telemetry"]["opt_in_required"]
    if manifest.get("s10_display_defaults"):
        from s10_display_defaults import FILES
        display = manifest["s10_display_defaults"]
        assert model == display["model"]
        profile = display["models"][model]
        assert display["default_native_mode"] == [1080, 2280, 60.000004]
        assert display["camera_inset_portrait_dp"] == profile["portrait_indicator_padding_dp"] and display["preserves_subsequent_user_preferences"]
        assert display["default_density"] == profile["default_density"]
        assert set(display["files"]) == set(FILES.values())
        for name, relative in FILES.items():
            assert digest(system / relative) == display["outputs"][name]
    profile = json.loads((vendor / "etc/s10-performance-control.json").read_text())
    assert profile["model"] == model and profile["boot_sha256"] == digest(args.boot) == manifest["s10_boot_performance"]["kernel_sha256"]
    assert args.boot.stat().st_size == layout_for(model)["partitions"]["boot"]["bytes"]
    for name, spec in manifest["s10_boot_performance"]["files"].items():
        assert digest(vendor / name) == spec["sha256"]
    if manifest.get("s10_vibrator_compatibility"):
        vibrator = manifest["s10_vibrator_compatibility"]
        assert vibrator["transport"] == "aidl" and vibrator["version"] == 2
        assert not vibrator["policy_allow_rules_added"]
        for name, checksum in vibrator["files"].items():
            assert digest(vendor / name) == checksum
        for name in vibrator["removed_files"]:
            assert not (vendor / name).exists() and not (vendor / name).is_symlink()
    untouched = 0
    if model != "SM-G973F":
        assert (args.stock / "vendor/build.prop").is_file(), "The extracted model vendor reference is required"
        exceptions = set(manifest["model_vendor_patch_files"])
        for path in (args.stock / "vendor").rglob("*"):
            relative = path.relative_to(args.stock / "vendor")
            if str(relative) in exceptions:
                continue
            packed = vendor / relative
            assert signature(path) == signature(packed), "Model hardware input changed: " + str(relative)
            before, after = path.lstat(), packed.lstat()
            assert (before.st_uid, before.st_gid, before.st_mode) == (after.st_uid, after.st_gid, after.st_mode)
            if not path.is_symlink():
                assert os.getxattr(path, "security.selinux") == os.getxattr(packed, "security.selinux")
            untouched += 1
        if not manifest.get("s10_modern_camera"):
            assert digest(system / "priv-app/SamsungCamera/SamsungCamera.apk") == digest(args.stock / "tree/system/priv-app/SamsungCamera/SamsungCamera.apk")
        features = {node.tag: node.text for node in ET.parse(system / "etc/floating_feature.xml").getroot()}
        assert features["SEC_FLOATING_FEATURE_LCD_CONFIG_HFR_DEFAULT_REFRESH_RATE"] == "60"
        assert features["SEC_FLOATING_FEATURE_LCD_CONFIG_HFR_MODE"] == "0"
        assert features["SEC_FLOATING_FEATURE_BIOAUTH_CONFIG_FINGERPRINT_FEATURES"] == ("capacitive_side" if model == "SM-G970F" else "ultrasonic_display_phone")
        kernel = json.loads((args.kernel / "input.json").read_text())
        assert kernel["model"] == model
        if kernel.get("magisk"):
            from s10_boot_performance import boot_sha_for
            assert digest(args.boot) == boot_sha_for(model, kernel)
            with tempfile.TemporaryDirectory(prefix="s10-rooted-kernel-check-") as temporary:
                tool = ROOT / "out/host-tools/magisk-v30.7/magiskboot"
                subprocess.run([str(tool), "unpack", str(args.boot.resolve())], cwd=temporary,
                               capture_output=True, check=True)
                data = (Path(temporary) / "kernel").read_bytes()
                offset = data.find(b"IKCFG_ST")
                assert offset >= 0, "The original kernel configuration must be embedded"
                config_bytes = zlib.decompress(data[offset + 8:], 31)
                assert hashlib.sha256(config_bytes).hexdigest() == kernel["kernel_config_sha256"]
                config = config_bytes.decode().splitlines()
                subprocess.run([str(tool), "cpio", "ramdisk.cpio", "extract fstab.exynos9820 fstab"],
                               cwd=temporary, capture_output=True, check=True)
                fstab = (Path(temporary) / "fstab").read_text()
        else:
            config = (args.kernel / "obj/.config").read_text().splitlines()
        for required in (("CONFIG_SENSORS_ET5XX=y", "# CONFIG_SENSORS_QBT2000 is not set", "CONFIG_EXYNOS_DECON_LCD_S6E3FA7=y") if model == "SM-G970F" else ("CONFIG_CAMERA_CIS_4HA_OBJ=y", "CONFIG_CAMERA_BSS_V02=y")):
            assert required in config
        data = (args.kernel / "dtbo.img").read_bytes()
        magic, size, header_size, entry_size, count, offset, page, version = struct.unpack_from(">8I", data)
        assert magic == 0xd7b7ab1e and header_size == 32 and entry_size == 32 and size == len(data)
        source = args.kernel_source / "build/dtconfigs" / (MODELS[model]["device"] + ".cfg")
        expected = []
        for line in source.read_text().splitlines():
            if "custom0=" in line:
                expected.append([int(line.split("=")[1], 0)])
            if "custom1=" in line:
                expected[-1].append(int(line.split("=")[1], 0))
        assert count == len(expected)
        for i, revisions in enumerate(expected):
            entry = struct.unpack_from(">8I", data, offset + i * entry_size)
            assert list(entry[4:6]) == revisions
            assert data[entry[1]:entry[1] + 4] == b"\xd0\x0d\xfe\xed"
        if not kernel.get("magisk"):
            with tempfile.TemporaryDirectory(prefix="s10-fbe-check-") as temporary:
                archive = subprocess.run(["gzip", "-dc", str(args.kernel / "ramdisk.cpio.gz")], check=True, capture_output=True).stdout
                subprocess.run(["cpio", "-i", "--quiet", "fstab.exynos9820"], cwd=temporary, input=archive, check=True)
                fstab = (Path(temporary) / "fstab.exynos9820").read_text()
        userdata = next(line for line in fstab.splitlines() if line.split()[1:2] == ["/data"])
        assert "fileencryption=aes-256-xts:aes-256-cts:v2" in userdata and "fileencryption=ice" not in userdata
        cache = next(line for line in fstab.splitlines() if line.split()[1:2] == ["/cache"])
        assert "first_stage_mount" in cache
    print(json.dumps({"model": model, "untouched_model_vendor_entries": untouched,
                      "native_bundle": "passed", "boot_profile": "passed", "model_dtbo_fbe": "passed" if model != "SM-G973F" else "retained working reference"}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("candidate", "stock", "kernel", "boot", "bundle"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--kernel-source", type=Path, default=ROOT / "out/kernels/s10-family-source-v11")
    main(parser.parse_args())
