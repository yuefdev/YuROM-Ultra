#!/usr/bin/env python3
"""Tests for S10 Camera Document Scanner (#14) and Video Editor (#2) integration."""

from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import s10_camera_video_features as cvf
from build_artisan_control import dex_classes, signing_block
from s10_models import ROOT, digest

CANDIDATE_R31 = ROOT / "out/candidates/yurom-sm-g973f-v35-family-r31-pde1"
CANDIDATE_R32 = ROOT / "out/candidates/yurom-sm-g973f-v35-camera16-enforcing-r32-pde"
STOCK_SYSTEM = ROOT / "out/inputs/sm-g975f-hwc2/tree/system"
SWARM_TMP_BASE = Path("/tmp/swarm_camvid")

EXPECTED_VE_COMPAT_EXPORTS = {
    "_ZN7android19GraphicBufferMapper4lockEPK13native_handlejRKNS_4RectEPPvPiS9_",
    "_ZN7android19GraphicBufferMapper6unlockEPK13native_handle",
    "_ZN7android18BufferItemConsumer13acquireBufferEPNS_10BufferItemElb",
    "_ZN7android18BufferItemConsumer13releaseBufferERKNS_10BufferItemERKNS_2spINS_5FenceEEE",
    "_ZN7android10MppWrapper11IsSupportedENS0_14ProcessingTypeENS_2spINS_8AMessageEEE",
    "_ZN7android10MppWrapper4initENS_2spINS_8AMessageEEENS1_INS_7SurfaceEEES3_",
    "_ZN7android10AudioTrackC1E19audio_stream_type_tj14audio_format_t20audio_channel_mask_tm20audio_output_flags_tPFviPvS5_ES5_i15audio_session_tNS0_13transfer_typeEPK20audio_offload_info_tRKNS_7content22AttributionSourceStateEPK18audio_attributes_tbfi",
}


def _copy_preserving_metadata(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["cp", "-a", str(src), str(dst)], check=True)


def _stage_candidate(candidate_root: Path, stage_root: Path) -> tuple[Path, Path]:
    """Create a fast non-destructive test copy of candidate_root under stage_root."""
    stage_root.mkdir(parents=True, exist_ok=True)
    src_system = candidate_root / "tree/system"
    src_vendor = candidate_root / "vendor"
    system = stage_root / "tree/system"
    vendor = stage_root / "vendor"

    # Symlink read-only vendor directly (tests only read vendor models & sepolicy inputs).
    vendor.symlink_to(src_vendor)

    system.mkdir(parents=True, exist_ok=True)
    for entry in src_system.iterdir():
        dst = system / entry.name
        if entry.name == "cameradata":
            _copy_preserving_metadata(entry, dst)
        elif entry.name == "app":
            dst.mkdir(parents=True, exist_ok=True)
            os.chmod(dst, 0o755)
            os.setxattr(dst, "security.selinux", cvf.SYSTEM_FILE_CONTEXT)
            for child in entry.iterdir():
                (dst / child.name).symlink_to(child)
        elif entry.name == "etc":
            dst.mkdir(parents=True, exist_ok=True)
            for child in entry.iterdir():
                c_dst = dst / child.name
                if child.name in ("floating_feature.xml", "permissions", "default-permissions") or child.name.startswith("public.libraries"):
                    _copy_preserving_metadata(child, c_dst)
                else:
                    c_dst.symlink_to(child)
        elif entry.name == "framework":
            dst.mkdir(parents=True, exist_ok=True)
            for child in entry.iterdir():
                c_dst = dst / child.name
                if child.name in ("videoeditor_sdk.jar", "videoeditor_sdk.jar.fsv_meta"):
                    _copy_preserving_metadata(child, c_dst)
                else:
                    c_dst.symlink_to(child)
        elif entry.name == "priv-app":
            dst.mkdir(parents=True, exist_ok=True)
            for child in entry.iterdir():
                c_dst = dst / child.name
                if child.name == "SamsungCamera":
                    c_dst.mkdir(parents=True, exist_ok=True)
                    for sc_child in child.iterdir():
                        if sc_child.name == "SamsungCamera.apk":
                            _copy_preserving_metadata(sc_child, c_dst / sc_child.name)
                        else:
                            (c_dst / sc_child.name).symlink_to(sc_child)
                else:
                    c_dst.symlink_to(child)
        elif entry.name == "lib64":
            dst.mkdir(parents=True, exist_ok=True)
            # Symlink heavy untouched .so libs, copy bootstrap + target camera libs cleanly.
            for child in entry.iterdir():
                c_dst = dst / child.name
                if child.name in ("libSmartScan.camera.samsung.so", "libDeepDocRectify.camera.samsung.so"):
                    _copy_preserving_metadata(child, c_dst)
                else:
                    c_dst.symlink_to(child)
        else:
            dst.symlink_to(entry)
    return system, vendor


def _sepolicy_inputs(system: Path, vendor: Path) -> list[Path]:
    vendor_selinux = vendor / "etc/selinux"
    inputs = [
        system / "etc/selinux/plat_sepolicy.cil",
        system / "etc/selinux/mapping/31.0.cil",
    ]
    compat_plat = system / "etc/selinux/mapping/31.0.compat.cil"
    if compat_plat.is_file():
        inputs.append(compat_plat)
    for part in ("system_ext", "product"):
        for rel in (f"{part}/etc/selinux/{part}_sepolicy.cil", f"{part}/etc/selinux/mapping/31.0.cil", f"{part}/etc/selinux/mapping/31.0.compat.cil"):
            p = system / rel
            if p.is_file():
                inputs.append(p)
    inputs.extend([
        vendor_selinux / "plat_pub_versioned.cil",
        vendor_selinux / "vendor_sepolicy.cil",
    ])
    return inputs


class CameraVideoFeaturesTests(unittest.TestCase):
    def setUp(self) -> None:
        SWARM_TMP_BASE.mkdir(parents=True, exist_ok=True)

    def _public_libs(self, path: Path) -> set[str]:
        return {
            line.split()[0]
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        }

    def test_configure_r31_and_r32_end_to_end_and_idempotent(self) -> None:
        tools = ROOT / "out/host-tools/android-sdk-36/build-tools/android-16"
        secilc = ROOT / "out/selinux-tools/secilc/secilc"
        if not secilc.is_file():
            secilc = Path("/opt/selinux-tools/secilc/secilc")

        for label, candidate in (("r31", CANDIDATE_R31), ("r32", CANDIDATE_R32)):
            with self.subTest(candidate=label):
                if not candidate.is_dir():
                    self.skipTest(f"Missing candidate {candidate}")

                baseline_paths = (
                    "tree/system/cameradata/camera-feature.xml",
                    "tree/system/etc/floating_feature.xml",
                    "tree/system/priv-app/SamsungCamera/SamsungCamera.apk",
                    "tree/system/lib64/libSmartScan.camera.samsung.so",
                    "tree/system/lib64/libDeepDocRectify.camera.samsung.so",
                    "tree/system/etc/public.libraries-camera.samsung.txt",
                    "tree/system/etc/public.libraries-videoeditor.samsung.txt",
                    "tree/system/etc/public.libraries-media.samsung.txt",
                    "tree/system/etc/public.libraries-audio.samsung.txt",
                    "tree/system/etc/public.libraries.txt",
                    "tree/system/framework/videoeditor_sdk.jar",
                )
                baseline_hashes = {rel: digest(candidate / rel) for rel in baseline_paths}

                with tempfile.TemporaryDirectory(prefix=f"test-{label}-", dir=str(SWARM_TMP_BASE)) as tmp_dir:
                    tmp = Path(tmp_dir)
                    system, vendor = _stage_candidate(candidate, tmp)
                    orig_cam_apk = tmp / "orig_camera.apk"
                    shutil.copyfile(system / "priv-app/SamsungCamera/SamsungCamera.apk", orig_cam_apk)
                    orig_vesdk_sha = digest(system / "framework/videoeditor_sdk.jar")

                    report = cvf.configure(ROOT, system, vendor, stock_system=STOCK_SYSTEM)
                    self.assertTrue(report["changed"])
                    self.assertEqual(report["elf_closure"]["missing_libs"], {})
                    self.assertEqual(report["elf_closure"]["missing_syms"], {})

                    # 1. camera-feature.xml & floating_feature.xml
                    cam_feat = ET.fromstring((system / "cameradata/camera-feature.xml").read_text(encoding="utf-8"))
                    feat_map = {e.get("name"): e.get("value") for e in cam_feat.findall("local")}
                    self.assertEqual(feat_map.get("SUPPORT_SCENE_OPTIMIZER"), "true")
                    self.assertEqual(feat_map.get("SUPPORT_SMART_SCAN_MANUAL_CROP"), "true")
                    self.assertEqual(feat_map.get("SUPPORT_SMART_SCAN_EXTRACT_TEXT"), "true")

                    float_root = ET.fromstring((system / "etc/floating_feature.xml").read_text(encoding="utf-8"))
                    vendor_info = float_root.findtext("SEC_FLOATING_FEATURE_CAMERA_CONFIG_VENDOR_LIB_INFO") or ""
                    self.assertIn("smart_scan.samsung", vendor_info)
                    self.assertIsNone(float_root.find("SEC_FLOATING_FEATURE_CAMERA_CONFIG_STRIDE_OCR_VERSION"))

                    # 2. SamsungCamera.apk DEX patch, zipalign, and OEM signature block
                    cam_apk = system / "priv-app/SamsungCamera/SamsungCamera.apk"
                    subprocess.run([str(tools / "zipalign"), "-c", "4", str(cam_apk)], check=True, capture_output=True)
                    self.assertEqual(signing_block(cam_apk.read_bytes()), signing_block(orig_cam_apk.read_bytes()))
                    with zipfile.ZipFile(orig_cam_apk) as z0, zipfile.ZipFile(cam_apk) as z1:
                        self.assertEqual(set(dex_classes(z0.read("classes3.dex"))), set(dex_classes(z1.read("classes3.dex"))))
                        dex_probe = tmp / "probe_cam.dex"
                        dex_probe.write_bytes(z1.read("classes3.dex"))
                    probe_out = tmp / "probe_smali"
                    subprocess.run(
                        ["baksmali", "d", "-l", "-j", "1", "--classes", "Lx1/d;", "-o", str(probe_out), str(dex_probe)],
                        env=cvf._java_env(), check=True, capture_output=True, text=True,
                    )
                    d_smali = (probe_out / "x1/d.smali").read_text(encoding="utf-8")
                    self.assertIn(cvf.SMARTSCAN_SMALI_PATCHED, d_smali)
                    self.assertNotIn(cvf.SMARTSCAN_SMALI_ORIG, d_smali)

                    # 3. SmartScan stock + compat shim + DT_NEEDED
                    self.assertEqual(digest(system / "lib64/libSmartScan.camera.samsung.so"), cvf.STOCK_SMARTSCAN_SHA256)
                    ss_compat = system / "lib64" / cvf.SMARTSCAN_COMPAT_NAME
                    self.assertIn("MLSCDetection", cvf._read_dynsyms(ss_compat, defined=True))
                    self.assertEqual(cvf._read_soname(ss_compat), cvf.SMARTSCAN_COMPAT_NAME)
                    self.assertIn(cvf.SMARTSCAN_COMPAT_NAME, cvf._read_dt_needed(system / "lib64/libDeepDocRectify.camera.samsung.so"))

                    # 4. Video Editor & Trimmer APKs, JARs, permissions
                    for rel_apk, pkg in (
                        ("app/VideoEditorLite_Dream_N/VideoEditorLite_Dream_N.apk", "com.sec.android.app.vepreload"),
                        ("app/VideoTrimmer/VideoTrimmer.apk", "com.samsung.app.newtrim"),
                    ):
                        cvf._verify_signed_apk(tools, system / rel_apk, pkg)
                    self.assertEqual(digest(system / "framework/videoeditor_sdk.jar"), orig_vesdk_sha)
                    self.assertTrue((system / "framework/semsdrvideoconverter.jar").is_file())
                    self.assertTrue((system / "etc/permissions/semsdrvideoconverter.xml").is_file())
                    perm_newtrim = ET.fromstring(
                        (system / "etc/default-permissions/default-permissions-com.samsung.app.newtrim.xml").read_text(encoding="utf-8")
                    )
                    self.assertEqual(perm_newtrim.find("exception").get("package"), "com.samsung.app.newtrim")

                    # 5. VE compat shim & patched libvesframework / libvesgraphicframework
                    ve_compat = system / "lib64" / cvf.VE_COMPAT_NAME
                    self.assertEqual(cvf._read_soname(ve_compat), cvf.VE_COMPAT_NAME)
                    self.assertTrue(EXPECTED_VE_COMPAT_EXPORTS.issubset(cvf._read_dynsyms(ve_compat, defined=True)))
                    self.assertFalse(any("libc.so.6" in n for n in cvf._read_dt_needed(ve_compat)))

                    vesfw = system / "lib64/libvesframework.videoeditor.samsung.so"
                    vesfw_bytes = vesfw.read_bytes()
                    self.assertIn(cvf.VES_AUDIOTRACK_PATCH, vesfw_bytes)
                    self.assertNotIn(cvf.VES_AUDIOTRACK_ORIG, vesfw_bytes)
                    vesfw_needed = cvf._read_dt_needed(vesfw)
                    self.assertNotIn("libimagecodec.quram.so", vesfw_needed)
                    self.assertIn("libimagecodec.media.quram.so", vesfw_needed)
                    self.assertIn("libaudiobase.so", vesfw_needed)
                    self.assertIn(cvf.VE_COMPAT_NAME, vesfw_needed)

                    vesgfx_needed = cvf._read_dt_needed(system / "lib64/libvesgraphicframework.videoeditor.samsung.so")
                    self.assertNotIn("libimagecodec.quram.so", vesgfx_needed)
                    self.assertIn("libimagecodec.media.quram.so", vesgfx_needed)
                    self.assertIn(cvf.VE_COMPAT_NAME, cvf._read_dt_needed(system / "lib64/libsimgp.so"))
                    self.assertIn(cvf.VE_COMPAT_NAME, cvf._read_dt_needed(system / "lib64/libapex_cmn.so"))

                    # 6. Public library allowlists preserve prior entries & add required ones
                    self.assertTrue(
                        {
                            "libSmartScan.camera.samsung.so",
                            "libRectify.camera.samsung.so",
                            "libDocRectifyWrapper.camera.samsung.so",
                            "libSimpleDocRectify.camera.samsung.so",
                        }.issubset(self._public_libs(system / "etc/public.libraries-camera.samsung.txt"))
                    )
                    self.assertTrue(
                        {
                            "libveframework.videoeditor.samsung.so",
                            "libvesgraphicframework.videoeditor.samsung.so",
                            "libvesinterface.videoeditor.samsung.so",
                        }.issubset(self._public_libs(system / "etc/public.libraries-videoeditor.samsung.txt"))
                    )
                    self.assertIn(
                        "libsimgp_jni.media.samsung.so",
                        self._public_libs(system / "etc/public.libraries-media.samsung.txt"),
                    )
                    self.assertIn(
                        "libmultisourceseparator.audio.samsung.so",
                        self._public_libs(system / "etc/public.libraries-audio.samsung.txt"),
                    )
                    self.assertTrue(
                        {cvf.SMARTSCAN_COMPAT_NAME, cvf.VE_COMPAT_NAME, "libsimgp.so", *cvf.REQUIRED_R32_AUDIO_LIBS}.issubset(
                            self._public_libs(system / "etc/public.libraries.txt")
                        )
                    )
                    for cfg in (system / "etc").glob("public.libraries-*.txt"):
                        company = cfg.name[len("public.libraries-"):-len(".txt")]
                        for libname in self._public_libs(cfg):
                            self.assertTrue(
                                libname.startswith("lib") and libname.endswith(f".{company}.so"),
                                f"Invalid libnativeloader entry {libname!r} in {cfg.name}",
                            )

                    # 7. SELinux xattrs, mode, ownership, and secilc policy verification
                    for lib_name in (cvf.SMARTSCAN_COMPAT_NAME, cvf.VE_COMPAT_NAME, "libSmartScan.camera.samsung.so", *cvf.VE_RESTORE_LIBS):
                        lp = system / "lib64" / lib_name
                        st = lp.lstat()
                        self.assertEqual((st.st_uid, st.st_gid, st.st_mode & 0o7777), (0, 0, 0o644))
                        self.assertEqual(os.getxattr(lp, "security.selinux", follow_symlinks=False), cvf.SYSTEM_LIB_CONTEXT)
                    for sys_rel in (
                        "cameradata/camera-feature.xml",
                        "priv-app/SamsungCamera/SamsungCamera.apk",
                        "app/VideoEditorLite_Dream_N/VideoEditorLite_Dream_N.apk",
                        "app/VideoTrimmer/VideoTrimmer.apk",
                        "framework/semsdrvideoconverter.jar",
                        "etc/default-permissions/default-permissions-com.samsung.app.newtrim.xml",
                    ):
                        sp = system / sys_rel
                        st = sp.lstat()
                        self.assertEqual((st.st_uid, st.st_gid, st.st_mode & 0o7777), (0, 0, 0o644))
                        self.assertEqual(os.getxattr(sp, "security.selinux", follow_symlinks=False), cvf.SYSTEM_FILE_CONTEXT)

                    if secilc.is_file() and (vendor / "etc/selinux/vendor_sepolicy.cil").is_file():
                        cil_inputs = _sepolicy_inputs(system, vendor)
                        out_policy = tmp / "test_sepolicy.bin"
                        subprocess.run(
                            [str(secilc), "-m", "-M", "true", "-G", "-c", "31", "-f", "/dev/null", "-N", "-o", str(out_policy), *map(str, cil_inputs)],
                            check=True, capture_output=True, text=True,
                        )

                    # 8. Strict idempotency on second run
                    watched = (
                        "cameradata/camera-feature.xml",
                        "etc/floating_feature.xml",
                        "priv-app/SamsungCamera/SamsungCamera.apk",
                        "lib64/libSmartScan.camera.samsung.so",
                        f"lib64/{cvf.SMARTSCAN_COMPAT_NAME}",
                        f"lib64/{cvf.VE_COMPAT_NAME}",
                        "lib64/libvesframework.videoeditor.samsung.so",
                        "app/VideoEditorLite_Dream_N/VideoEditorLite_Dream_N.apk",
                        "app/VideoTrimmer/VideoTrimmer.apk",
                    )
                    before_second = {p: (digest(system / p), (system / p).lstat().st_mtime_ns) for p in watched}
                    report2 = cvf.configure(ROOT, system, vendor, stock_system=STOCK_SYSTEM)
                    self.assertFalse(report2["changed"])
                    self.assertEqual(report2["changed_files"], [])
                    after_second = {p: (digest(system / p), (system / p).lstat().st_mtime_ns) for p in watched}
                    self.assertEqual(before_second, after_second)

                # 9. Verify original candidate baseline remained completely unmodified
                for rel, expected in baseline_hashes.items():
                    self.assertEqual(digest(candidate / rel), expected, f"Candidate baseline mutated: {rel}")

    def test_rejects_corrupt_camera_feature_xml(self) -> None:
        if not CANDIDATE_R32.is_dir():
            self.skipTest("Missing R32 candidate")
        with tempfile.TemporaryDirectory(prefix="neg-xml-", dir=str(SWARM_TMP_BASE)) as tmp_dir:
            system, vendor = _stage_candidate(CANDIDATE_R32, Path(tmp_dir))
            (system / "cameradata/camera-feature.xml").write_text("<broken", encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "Invalid camera-feature.xml"):
                cvf.configure(ROOT, system, vendor, stock_system=STOCK_SYSTEM)

    def test_rejects_missing_vendor_lib_info(self) -> None:
        if not CANDIDATE_R32.is_dir():
            self.skipTest("Missing R32 candidate")
        with tempfile.TemporaryDirectory(prefix="neg-vlib-", dir=str(SWARM_TMP_BASE)) as tmp_dir:
            system, vendor = _stage_candidate(CANDIDATE_R32, Path(tmp_dir))
            (system / "etc/floating_feature.xml").write_text("<SecFloatingFeatureSet/>", encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "VENDOR_LIB_INFO"):
                cvf.configure(ROOT, system, vendor, stock_system=STOCK_SYSTEM)

    def test_rejects_corrupt_vesframework_audiotrack_bytes(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "Unexpected AudioTrack allocation sequence"):
            cvf._patch_vesframework_audiotrack_size(b"\x00" * 64)

    def test_rejects_missing_stock_apk(self) -> None:
        if not CANDIDATE_R32.is_dir():
            self.skipTest("Missing R32 candidate")
        with tempfile.TemporaryDirectory(prefix="neg-stock-", dir=str(SWARM_TMP_BASE)) as tmp_dir:
            tmp = Path(tmp_dir)
            system, vendor = _stage_candidate(CANDIDATE_R32, tmp / "cand")
            bad_stock = tmp / "empty_stock"
            bad_stock.mkdir()
            with self.assertRaisesRegex(RuntimeError, "libSmartScan"):
                cvf.configure(ROOT, system, vendor, stock_system=bad_stock)
            with self.assertRaisesRegex(RuntimeError, "Missing APK"):
                cvf._configure_video_editor(ROOT, system, bad_stock)

    def test_rejects_duplicate_scene_optimizer_feature(self) -> None:
        with tempfile.TemporaryDirectory(prefix="neg-dup-", dir=str(SWARM_TMP_BASE)) as tmp_dir:
            system = Path(tmp_dir)
            (system / "cameradata").mkdir()
            (system / "cameradata/camera-feature.xml").write_text(
                '<resources>\n'
                '  <local name="SUPPORT_SCENE_OPTIMIZER" value="false"/>\n'
                '  <local name="SUPPORT_SCENE_OPTIMIZER" value="true"/>\n'
                '</resources>\n',
                encoding="utf-8",
            )
            with self.assertRaisesRegex(RuntimeError, "Duplicate SUPPORT_SCENE_OPTIMIZER"):
                cvf._patch_camera_feature_xml(system)


if __name__ == "__main__":
    unittest.main()
