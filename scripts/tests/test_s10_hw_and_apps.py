#!/usr/bin/env python3
"""Tests for S10 hardware HAL, app integration, AI feature cleanup, and assessments."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import s10_hw_and_apps as hw

CHECKOUT = Path("/opt/oneui9-s10-port")
CANDIDATE_R31 = CHECKOUT / "out/candidates/yurom-sm-g973f-v35-family-r31-pde1"
CANDIDATE_R32 = CHECKOUT / "out/candidates/yurom-sm-g973f-v35-camera16-enforcing-r32-pde"
G970_SYSTEM = CHECKOUT / "out/inputs/sm-g970f-hwc2/tree/system"
R34_APK_DIR = Path("/mnt/e/YuROM-r33-work/r34/apk")
KERNEL_DIR = Path("/opt/s10-kernel-ksun")
PATCH_VENDOR = CHECKOUT / "platform/exynos9820/patches/vendor/vendor"


def _copy_preserving_metadata(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["cp", "-a", str(src), str(dst)], check=True)


def _copy_dir_metadata(src_dir: Path, dst_dir: Path) -> None:
    dst_dir.mkdir(parents=True, exist_ok=True)
    if src_dir.is_dir():
        st = src_dir.stat()
        hw._copy_metadata(dst_dir, stat.S_IMODE(st.st_mode), st.st_uid, st.st_gid, hw._selinux_context(src_dir))


def _stage_tree_with_writable_paths(src_root: Path, dst_root: Path, writable_names: set[str]) -> None:
    """Populate dst_root by copying writable_names with cp -a and symlinking all other entries."""
    _copy_dir_metadata(src_root, dst_root)
    for entry in src_root.iterdir():
        dst = dst_root / entry.name
        if entry.name in writable_names:
            _copy_preserving_metadata(entry, dst)
        else:
            dst.symlink_to(entry)


def _stage_candidate(candidate_root: Path, stage_root: Path) -> tuple[Path, Path]:
    """Create a fast non-destructive copy of a candidate under stage_root (never mutating source)."""
    staged_system = stage_root / "tree/system"
    staged_vendor = stage_root / "vendor"
    src_system = candidate_root / "tree/system"
    src_vendor = candidate_root / "vendor"

    # Stage vendor: copy only writable/mutated trees, symlink heavy read-only firmware/saiv/eden/lib*/soundfx.
    staged_vendor.mkdir(parents=True, exist_ok=True)
    _stage_tree_with_writable_paths(src_vendor, staged_vendor, {"build.prop"})
    (staged_vendor / "bin").unlink()
    _stage_tree_with_writable_paths(src_vendor / "bin", staged_vendor / "bin", set())
    if (src_vendor / "bin/hw").is_dir():
        (staged_vendor / "bin/hw").unlink()
        _stage_tree_with_writable_paths(src_vendor / "bin/hw", staged_vendor / "bin/hw", {"rild"})
    # Within vendor/etc, keep heavy unrelated subdirs symlinked and copy init/vintf/selinux/mtu-conf.xml.
    (staged_vendor / "etc").unlink()
    _stage_tree_with_writable_paths(
        src_vendor / "etc", staged_vendor / "etc", {"init", "vintf", "selinux", "mtu-conf.xml"}
    )
    # Stage vendor/lib and vendor/lib64 as real dirs with symlinks for untouched files,
    # while copying small metadata reference files so replace/install never writes into source.
    for libdir, ref_name in (("lib", "libsec_semRil.so"), ("lib64", "libril_sem.so")):
        if (staged_vendor / libdir).is_symlink():
            (staged_vendor / libdir).unlink()
        (staged_vendor / libdir).mkdir(exist_ok=True)
        for child in (src_vendor / libdir).iterdir():
            dst_child = staged_vendor / libdir / child.name
            if child.name in {ref_name, "liblog.so"}:
                _copy_preserving_metadata(child, dst_child)
            else:
                dst_child.symlink_to(child)

    # Stage system: copy only small mutable subtrees, symlink heavy TFLite/framework/APEX/read-only dirs.
    _copy_dir_metadata(src_system, staged_system)
    app_mutated = {
        "app": {"SmartCapture", "GameHome", "GamingHub"},
        "priv-app": {
            "BioFaceService", "GameOptimizingService", "GameTools_Dream",
            "GameHome", "DigitalWellbeing", "PhotoEditor_Full", "Routines",
        },
    }
    for entry in src_system.iterdir():
        dst = staged_system / entry.name
        if entry.name == "build.prop":
            _copy_preserving_metadata(entry, dst)
        elif entry.name == "saiv":
            _stage_tree_with_writable_paths(entry, dst, set())
            for sub in ("face", "facerestoration"):
                if (dst / sub).is_symlink():
                    (dst / sub).unlink()
                    _stage_tree_with_writable_paths(entry / sub, dst / sub, {"fr", "cluster_pb"})
        elif entry.name == "etc":
            _stage_tree_with_writable_paths(
                entry, dst, {"floating_feature.xml", "init", "permissions", "selinux", "default-permissions"}
            )
        elif entry.name == "framework":
            _stage_tree_with_writable_paths(entry, dst, {"framework.jar"})
        elif entry.name == "system_ext":
            _stage_tree_with_writable_paths(entry, dst, set())
            (dst / "etc").unlink()
            _stage_tree_with_writable_paths(entry / "etc", dst / "etc", {"selinux"})
        elif entry.name in {"bin", "lib", "lib64"}:
            _copy_dir_metadata(entry, dst)
            ref_keep = {"cameraserver", "sh"} if entry.name == "bin" else {"liblog.so"}
            for child in entry.iterdir():
                if child.name in ref_keep:
                    _copy_preserving_metadata(child, dst / child.name)
                else:
                    (dst / child.name).symlink_to(child)
            if (entry / "hw").is_dir():
                (dst / "hw").unlink()
                _copy_dir_metadata(entry / "hw", dst / "hw")
                for child in (entry / "hw").iterdir():
                    (dst / "hw" / child.name).symlink_to(child)
        elif entry.name in app_mutated:
            _copy_dir_metadata(entry, dst)
            mutated_names = app_mutated[entry.name]
            for child in entry.iterdir():
                child_dst = dst / child.name
                if child.name in mutated_names:
                    _copy_dir_metadata(child, child_dst)
                else:
                    child_dst.symlink_to(child)
        else:
            dst.symlink_to(entry)
    return staged_system, staged_vendor


class HwAndAppsUnitTests(unittest.TestCase):
    def test_clean_patch_elf_recovery_from_corrupted_working_tree(self):
        if not PATCH_VENDOR.is_dir():
            self.skipTest("requires Exynos 9820 vendor patch tree")
        for rel in ("lib64/android.hardware.radio@1.1.so", "lib64/android.hardware.radio@1.6.so"):
            clean = hw._read_clean_patch_elf(CHECKOUT, PATCH_VENDOR, rel)
            needed = hw._validate_elf_bytes(clean, label=rel)
            self.assertIn("android.hardware.radio@1.0.so", needed)

        with tempfile.TemporaryDirectory(prefix="swarm_hwapps_elf_") as tmp:
            bad_vendor = Path(tmp) / "vendor"
            (bad_vendor / "lib64").mkdir(parents=True)
            (bad_vendor / "lib64/not_in_git.so").write_bytes(b"NOT_AN_ELF")
            with self.assertRaisesRegex(RuntimeError, "Invalid ELF magic"):
                hw._validate_elf_bytes(b"NOT_AN_ELF", label="bad")
            with self.assertRaisesRegex(RuntimeError, "corrupt"):
                hw._read_clean_patch_elf(CHECKOUT, bad_vendor, "lib64/not_in_git.so")

    def test_vintf_strip_sim_slots_prop_context_and_radio_props_are_idempotent(self):
        with tempfile.TemporaryDirectory(prefix="swarm_hwapps_unit_") as tmp:
            root = Path(tmp)
            system = root / "system"
            vendor = root / "vendor"
            (system / "system_ext/etc/selinux").mkdir(parents=True)
            (vendor / "etc/vintf").mkdir(parents=True)

            manifest = vendor / "etc/vintf/manifest.xml"
            manifest.write_text(
                '<?xml version="1.0" encoding="utf-8"?>\n'
                '<manifest version="1.0" type="device">\n'
                '  <hal format="hidl"><name>android.hardware.radio</name></hal>\n'
                '  <hal format="hidl"><name>vendor.samsung.hardware.radio</name></hal>\n'
                '  <hal format="hidl"><name>android.hardware.audio</name></hal>\n'
                '</manifest>\n'
            )
            ctx = system / "system_ext/etc/selinux/system_ext_property_contexts"
            ctx.write_text(
                "ro.multisim. u:object_r:radio_prop:s0\n"
                f"{hw.SIM_SLOTS_PROP_LINE}\n"
            )
            vendor_prop = vendor / "build.prop"
            vendor_prop.write_text(
                "ro.vendor.sec.radio.def_network=9\n"
                "ro.vendor.sec.radio.def_network=9\n"
                "vendor.sec.rild.libpath=/vendor/lib64/libsec-ril.so\n"
            )
            os.chmod(vendor_prop, 0o600)
            hardlink_ref = vendor / "build.prop.hardlink"
            os.link(vendor_prop, hardlink_ref)
            (system / "build.prop").write_text("ro.build.display.id=test\n")

            hw._reconcile_vintf_manifest(manifest)
            names = [h.findtext("name") for h in ET.parse(manifest).findall("hal")]
            self.assertEqual(names, ["android.hardware.audio"])

            self.assertTrue(hw._reconcile_ril_sim_slots_property_context(system))
            self.assertFalse(hw._reconcile_ril_sim_slots_property_context(system))
            self.assertIn(hw.SIM_SLOTS_COMMENTED_LINE, ctx.read_text())

            r1 = hw._reconcile_vendor_radio_props(system, vendor)
            r2 = hw._reconcile_vendor_radio_props(system, vendor)
            self.assertEqual(r1, r2)
            self.assertEqual(vendor_prop.stat().st_nlink, 1)
            self.assertEqual(stat.S_IMODE(vendor_prop.stat().st_mode), 0o600)
            self.assertEqual(hw.properties(system / "build.prop")["ro.telephony.iwlan_operation_mode"], ["legacy"])
            self.assertEqual(hw.properties(vendor / "build.prop")["ro.vendor.radio.first_api_level"], ["28"])

    def test_floating_feature_cleanup_disables_s26_ai_and_keeps_camera_video_keys(self):
        with tempfile.TemporaryDirectory(prefix="swarm_hwapps_ff_") as tmp:
            system = Path(tmp) / "system"
            (system / "etc/objectremoval/db").mkdir(parents=True)
            (system / "etc/objectremoval/db/model.tflite").write_bytes(b"tflite")
            # Intentionally omit etc/shadowremoval to verify dynamic local-model check sets FALSE.
            (system / "etc/floating_feature.xml").write_text(
                "<SecFloatingFeatureSet>\n"
                "  <SEC_FLOATING_FEATURE_CAMERA_CONFIG_VENDOR>camera_keep</SEC_FLOATING_FEATURE_CAMERA_CONFIG_VENDOR>\n"
                "  <SEC_FLOATING_FEATURE_VIDEO_CONFIG_VIDEO_CLIPPING_MODE>NPU_LSI,unifiedclipper,foundational_segmentation</SEC_FLOATING_FEATURE_VIDEO_CONFIG_VIDEO_CLIPPING_MODE>\n"
                "  <SEC_FLOATING_FEATURE_VIDEO_SUPPORT_HDR>video_keep</SEC_FLOATING_FEATURE_VIDEO_SUPPORT_HDR>\n"
                "  <SEC_FLOATING_FEATURE_GENAI_CONFIG_FOUNDATION_MODEL>3B</SEC_FLOATING_FEATURE_GENAI_CONFIG_FOUNDATION_MODEL>\n"
                "  <SEC_FLOATING_FEATURE_GENAI_CONFIG_LLM_VERSION>0.81</SEC_FLOATING_FEATURE_GENAI_CONFIG_LLM_VERSION>\n"
                "  <SEC_FLOATING_FEATURE_GENAI_SUPPORT_OFFLINE_LANGUAGEMODEL>TRUE</SEC_FLOATING_FEATURE_GENAI_SUPPORT_OFFLINE_LANGUAGEMODEL>\n"
                "  <SEC_FLOATING_FEATURE_COMMON_CONFIG_AI_VERSION>20261</SEC_FLOATING_FEATURE_COMMON_CONFIG_AI_VERSION>\n"
                "  <SEC_FLOATING_FEATURE_GENAI_SUPPORT_OBJECT_ERASER>TRUE</SEC_FLOATING_FEATURE_GENAI_SUPPORT_OBJECT_ERASER>\n"
                "  <SEC_FLOATING_FEATURE_GENAI_SUPPORT_SHADOW_ERASER>TRUE</SEC_FLOATING_FEATURE_GENAI_SUPPORT_SHADOW_ERASER>\n"
                "  <SEC_FLOATING_FEATURE_GRAPHICS_CONFIG_GAME_DEFAULT_FRAMERATE>120</SEC_FLOATING_FEATURE_GRAPHICS_CONFIG_GAME_DEFAULT_FRAMERATE>\n"
                "  <SEC_FLOATING_FEATURE_FRAMEWORK_CONFIG_FRAME_SPLIT_COUNT>13</SEC_FLOATING_FEATURE_FRAMEWORK_CONFIG_FRAME_SPLIT_COUNT>\n"
                "  <SEC_FLOATING_FEATURE_GRAPHICS_SUPPORT_DPU_READBACK>TRUE</SEC_FLOATING_FEATURE_GRAPHICS_SUPPORT_DPU_READBACK>\n"
                "</SecFloatingFeatureSet>\n"
            )
            res = hw.cleanup_floating_feature_ai_and_game(system)
            root = ET.parse(system / "etc/floating_feature.xml").getroot()
            self.assertEqual(root.findtext("SEC_FLOATING_FEATURE_CAMERA_CONFIG_VENDOR"), "camera_keep")
            self.assertIsNone(root.find("SEC_FLOATING_FEATURE_VIDEO_CONFIG_VIDEO_CLIPPING_MODE"))
            self.assertEqual(root.findtext("SEC_FLOATING_FEATURE_VIDEO_SUPPORT_HDR"), "video_keep")
            self.assertEqual(root.findtext("SEC_FLOATING_FEATURE_COMMON_CONFIG_AI_VERSION"), "20261")
            self.assertIsNone(root.find("SEC_FLOATING_FEATURE_GENAI_CONFIG_FOUNDATION_MODEL"))
            self.assertIsNone(root.find("SEC_FLOATING_FEATURE_GENAI_CONFIG_LLM_VERSION"))
            self.assertEqual(root.findtext("SEC_FLOATING_FEATURE_GENAI_SUPPORT_OFFLINE_LANGUAGEMODEL"), "FALSE")
            self.assertEqual(root.findtext("SEC_FLOATING_FEATURE_MMFW_SUPPORT_AI_UPSCALER"), "TRUE")
            self.assertEqual(root.findtext("SEC_FLOATING_FEATURE_GRAPHICS_CONFIG_GAME_DEFAULT_FRAMERATE"), "60")
            self.assertEqual(root.findtext("SEC_FLOATING_FEATURE_FRAMEWORK_CONFIG_FRAME_SPLIT_COUNT"), "0")
            self.assertIsNone(root.find("SEC_FLOATING_FEATURE_GRAPHICS_SUPPORT_DPU_READBACK"))
            self.assertEqual(res["local_photoeditor_ai_flags"]["SEC_FLOATING_FEATURE_GENAI_SUPPORT_OBJECT_ERASER"], "TRUE")
            self.assertEqual(res["local_photoeditor_ai_flags"]["SEC_FLOATING_FEATURE_GENAI_SUPPORT_SHADOW_ERASER"], "FALSE")

    def test_xda_curation_rejects_stray_root_or_font_apk_in_system(self):
        with tempfile.TemporaryDirectory(prefix="swarm_hwapps_xda_") as tmp:
            system = Path(tmp) / "system"
            (system / "app/ValidApp").mkdir(parents=True)
            (system / "app/ValidApp/ValidApp.apk").write_bytes(b"PK")
            report = hw.assess_xda_apks(system)
            self.assertTrue(all(not v["present_in_system"] for v in report.values()))

            (system / "app/Iconify").mkdir()
            (system / "app/Iconify/Iconify.apk").write_bytes(b"PK")
            with self.assertRaisesRegex(RuntimeError, "Iconify"):
                hw.assess_xda_apks(system)

    def test_gamehome_fallback_selection_with_g970(self):
        apk, rel, needs_priv = hw._select_gamehome_apk(G970_SYSTEM, None)
        self.assertTrue(needs_priv)
        self.assertEqual(rel, "priv-app/GameHome/GameHome.apk")
        self.assertEqual(apk, G970_SYSTEM / "priv-app/GameHome/GameHome.apk")

    def test_smartcapture_pinned_selection_fallback_and_tamper_rejection(self):
        apk, is_official = hw._select_smartcapture_apk(CHECKOUT, G970_SYSTEM)
        self.assertTrue(is_official)
        self.assertEqual(apk, CHECKOUT / hw.OFFICIAL_SMARTCAPTURE_REL)
        self.assertEqual(hw.digest(apk), hw.OFFICIAL_SMARTCAPTURE_SHA256)

        with tempfile.TemporaryDirectory(prefix="swarm_hwapps_sc_") as tmp:
            fake_checkout = Path(tmp) / "checkout"
            fake_checkout.mkdir()
            fb_apk, fb_official = hw._select_smartcapture_apk(fake_checkout, G970_SYSTEM)
            self.assertFalse(fb_official)
            self.assertEqual(fb_apk, G970_SYSTEM / "app/SmartCapture/SmartCapture.apk")

            tampered = fake_checkout / hw.OFFICIAL_SMARTCAPTURE_REL
            tampered.parent.mkdir(parents=True)
            tampered.write_bytes(b"tampered-smartcapture")
            with self.assertRaisesRegex(RuntimeError, "SHA-256 mismatch"):
                hw._select_smartcapture_apk(fake_checkout, G970_SYSTEM)


class RealCandidateIntegrationTests(unittest.TestCase):
    def _verify_candidate(self, cand_root: Path, use_r34_gamehome: bool) -> None:
        if not cand_root.is_dir() or not G970_SYSTEM.is_dir():
            self.skipTest(f"requires staged candidate {cand_root.name} and sm-g970f-hwc2")

        os.makedirs("/tmp/swarm_hwapps", exist_ok=True)
        with tempfile.TemporaryDirectory(dir="/tmp/swarm_hwapps", prefix=f"{cand_root.name}-") as tmp:
            stage = Path(tmp)
            system, vendor = _stage_candidate(cand_root, stage)
            gaming_hub_duplicate = system / "app/GamingHub"
            gaming_hub_duplicate.mkdir(exist_ok=True)
            (gaming_hub_duplicate / "GamingHub.apk").touch()

            cam_before = {
                el.tag: el.text
                for el in ET.parse(system / "etc/floating_feature.xml").getroot()
                if (
                    el.tag.startswith("SEC_FLOATING_FEATURE_CAMERA_")
                    or el.tag.startswith("SEC_FLOATING_FEATURE_VIDEO_")
                )
                and el.tag != "SEC_FLOATING_FEATURE_VIDEO_CONFIG_VIDEO_CLIPPING_MODE"
            }

            r34_dir = R34_APK_DIR if (use_r34_gamehome and R34_APK_DIR.is_dir()) else None
            first = hw.configure_s10_hw_and_apps(
                CHECKOUT, system, vendor,
                g970_system=G970_SYSTEM,
                r34_apk_dir=r34_dir,
                kernel_dir=KERNEL_DIR,
            )
            second = hw.configure_s10_hw_and_apps(
                CHECKOUT, system, vendor,
                g970_system=G970_SYSTEM,
                r34_apk_dir=r34_dir,
                kernel_dir=KERNEL_DIR,
            )

            self.assertFalse(gaming_hub_duplicate.exists())

            # Verify idempotency across second pass.
            self.assertEqual(second["face_unlock"]["added_attributes"], [])
            self.assertEqual(first["ril"]["vintf_manifest_sha256"], second["ril"]["vintf_manifest_sha256"])
            self.assertEqual(first["face_unlock"]["precompiled_sepolicy_sha256"], second["face_unlock"]["precompiled_sepolicy_sha256"])
            self.assertEqual(first["floating_feature_cleanup"]["floating_feature_sha256"], second["floating_feature_cleanup"]["floating_feature_sha256"])

            # Verify #1 RIL binaries, corruption recovery, metadata, VINTF, and SELinux prop context.
            self.assertIn("lib64/android.hardware.radio@1.1.so", first["ril"]["recovered_corrupt_sources"])
            self.assertIn("lib64/android.hardware.radio@1.6.so", first["ril"]["recovered_corrupt_sources"])
            rild_path = vendor / "bin/hw/rild"
            self.assertEqual(stat.S_IMODE(rild_path.stat().st_mode), 0o755)
            self.assertEqual(rild_path.stat().st_gid, 2000)
            self.assertIn("u:object_r:rild_exec:s0", (hw._selinux_context(rild_path) or b"").decode())
            for rel in ("lib64/android.hardware.radio@1.1.so", "lib64/android.hardware.radio@1.6.so", "lib64/libril_sem.so", "lib64/libsec-ril.so"):
                hw._validate_elf_file(vendor / rel)
            manifest_root = ET.parse(vendor / "etc/vintf/manifest.xml").getroot()
            self.assertEqual([h.findtext("name") for h in manifest_root.findall("hal") if h.findtext("name", "") in hw.RIL_MANIFEST_STRIP_HALS], [])
            self.assertIn("@1.6::IRadio/slot2", (vendor / "etc/vintf/manifest/vendor.samsung.hardware.radio_manifest_2_31.xml").read_text())
            self.assertIn(hw.SIM_SLOTS_COMMENTED_LINE, (system / "system_ext/etc/selinux/system_ext_property_contexts").read_text())

            # Verify #8 Face Unlock complete stack, SELinux mapping, precompiled sepolicy, and sidecars.
            faced_path = system / "bin/faced"
            self.assertEqual(stat.S_IMODE(faced_path.stat().st_mode), 0o755)
            self.assertEqual(faced_path.stat().st_uid, 0)
            self.assertEqual(faced_path.stat().st_gid, 2000)
            self.assertEqual(hw._selinux_context(faced_path), b"u:object_r:faced_exec:s0\x00")
            for dir_rel in ("saiv/face", "saiv/face/fr", "saiv/face/cluster_pb", "saiv/facerestoration", "priv-app/BioFaceService"):
                d = system / dir_rel
                self.assertTrue(d.is_dir(), f"Missing dir {d}")
                self.assertEqual(stat.S_IMODE(d.stat().st_mode), 0o755)
                self.assertEqual(d.stat().st_uid, 0)
                self.assertEqual(d.stat().st_gid, 0)
                self.assertEqual(hw._selinux_context(d), b"u:object_r:system_file:s0\x00")
            self.assertTrue((system / "saiv/face/fr/MobileFace.bin").is_file())
            self.assertTrue((system / "saiv/face/fr/MobileFace.param").is_file())
            self.assertTrue((system / "lib64/libsecfr_engine.so").is_file())
            self.assertTrue((system / "lib/libexif.so").is_file())
            self.assertEqual(first["face_unlock"]["added_attributes"], ["faced_31_0", "faced_exec_31_0", "faced_service_31_0"])
            self.assertEqual(first["face_unlock"]["secilc_n_rc"], 0)
            self.assertEqual(first["face_unlock"]["strict_new_neverallow_count"], 0)
            self.assertTrue(first["face_unlock"]["requires_services_jar_face_bridge"])
            ext_sha = (system / "system_ext/etc/selinux/system_ext_sepolicy_and_mapping.sha256").read_bytes()
            pre_ext_sha = (vendor / "etc/selinux/precompiled_sepolicy.system_ext_sepolicy_and_mapping.sha256").read_bytes()
            self.assertEqual(ext_sha, pre_ext_sha)
            expected_ext_sha = hashlib.sha256(
                (system / "system_ext/etc/selinux/system_ext_sepolicy.cil").read_bytes()
                + (system / "system_ext/etc/selinux/mapping/31.0.cil").read_bytes()
            ).hexdigest().encode() + b"\n"
            self.assertEqual(ext_sha, expected_ext_sha)

            # Verify #11/#15/#18/#13/#9 APKs, dir labels, Forest privapp XML, GoodLock, AI cleanup, XDA curation, and Nexmon.
            for app_info in first["apps"]["apps"].values():
                apk_path = system / app_info["target"]
                self.assertTrue(apk_path.is_file())
                self.assertEqual(hw._selinux_context(apk_path.parent), b"u:object_r:system_file:s0\x00")
                hw._verify_apk(CHECKOUT, apk_path)
            forest_xml = (system / "etc/permissions/privapp-permissions-com.samsung.android.forest.xml").read_text()
            self.assertIn("android.permission.SUBSTITUTE_NOTIFICATION_APP_NAME", forest_xml)
            self.assertIn("android.permission.GET_APP_OPS_STATS", forest_xml)
            sc_info = first["apps"]["apps"]["smartcapture"]
            self.assertEqual(sc_info["version_name"], hw.OFFICIAL_SMARTCAPTURE_VERSION)
            self.assertEqual(sc_info["sha256"], hw.OFFICIAL_SMARTCAPTURE_SHA256)
            self.assertEqual(sc_info["source"], "official_sdk37")
            self.assertTrue(first["apps"]["goodlock_present"])
            self.assertFalse(first["apps"]["niceshot_present_in_system"])
            ff_root = ET.parse(system / "etc/floating_feature.xml").getroot()
            self.assertEqual(ff_root.findtext("SEC_FLOATING_FEATURE_COMMON_CONFIG_AI_VERSION"), "20261")
            self.assertEqual(ff_root.findtext("SEC_FLOATING_FEATURE_FRAMEWORK_CONFIG_FRAME_SPLIT_COUNT"), "0")
            self.assertIsNone(ff_root.find("SEC_FLOATING_FEATURE_GRAPHICS_SUPPORT_DPU_READBACK"))
            self.assertIsNone(ff_root.find("SEC_FLOATING_FEATURE_VIDEO_CONFIG_VIDEO_CLIPPING_MODE"))

            cam_after = {
                el.tag: el.text
                for el in ET.parse(system / "etc/floating_feature.xml").getroot()
                if (
                    el.tag.startswith("SEC_FLOATING_FEATURE_CAMERA_")
                    or el.tag.startswith("SEC_FLOATING_FEATURE_VIDEO_")
                )
                and el.tag != "SEC_FLOATING_FEATURE_VIDEO_CONFIG_VIDEO_CLIPPING_MODE"
            }
            self.assertEqual(cam_before, cam_after)
            local_flags = first["floating_feature_cleanup"]["local_photoeditor_ai_flags"]
            self.assertEqual(local_flags["SEC_FLOATING_FEATURE_GENAI_SUPPORT_OBJECT_ERASER"], "TRUE")
            self.assertEqual(local_flags["SEC_FLOATING_FEATURE_GENAI_SUPPORT_REFLECTION_ERASER"], "TRUE")
            self.assertEqual(local_flags["SEC_FLOATING_FEATURE_GENAI_SUPPORT_STYLE_TRANSFER"], "TRUE")

            self.assertTrue(all(not v["present_in_system"] for v in first["xda_curation"].values()))
            if KERNEL_DIR.is_dir():
                self.assertFalse(first["nexmon"]["supported_out_of_box"])
                self.assertTrue(first["nexmon"]["vendor_mon_firmware_present"])
                self.assertTrue(first["nexmon"]["kernel_flags"]["CONFIG_BCM4375"])
                self.assertTrue(first["nexmon"]["kernel_flags"]["CONFIG_CFG80211_WEXT_disabled"])
                self.assertTrue(first["nexmon"]["kernel_flags"]["CONFIG_MAC80211_disabled"])

    def test_r31_end_to_end_with_sdk37_gamehome(self):
        self._verify_candidate(CANDIDATE_R31, use_r34_gamehome=True)

    def test_r32_end_to_end_with_g970_gamehome_fallback(self):
        self._verify_candidate(CANDIDATE_R32, use_r34_gamehome=False)


if __name__ == "__main__":
    unittest.main()
