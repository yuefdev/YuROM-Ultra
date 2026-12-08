#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests for R37 r7 Camera fixes: Night, Document Scan, Food, SlowMo, per-model XML, and framework compat."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build_s10_camera_version_compat as cvc
import s10_camera_video_features as cvf
from build_artisan_control import dex_classes
from s10_models import ROOT, digest

STOCK_SYSTEM = ROOT / "out/inputs/sm-g975f-hwc2/tree/system"
R6_BASE = Path("/var/tmp/yurom-r37-r6-native")
TMP_BASE = Path("/tmp/swarm_cam_r37_r7")


def _copy_file_meta(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(src.read_bytes())
    st = src.lstat()
    os.chmod(dst, st.st_mode & 0o7777)
    if os.geteuid() == 0:
        os.chown(dst, st.st_uid, st.st_gid)
    try:
        ctx = os.getxattr(src, "security.selinux", follow_symlinks=False)
        os.setxattr(dst, "security.selinux", ctx, follow_symlinks=False)
    except OSError:
        pass


def _copy_tree_meta(src: Path, dst: Path) -> None:
    if src.is_symlink():
        dst.symlink_to(os.readlink(src))
        return
    if src.is_file():
        _copy_file_meta(src, dst)
        return
    dst.mkdir(parents=True, exist_ok=True)
    st = src.lstat()
    os.chmod(dst, st.st_mode & 0o7777)
    try:
        ctx = os.getxattr(src, "security.selinux", follow_symlinks=False)
        os.setxattr(dst, "security.selinux", ctx, follow_symlinks=False)
    except OSError:
        pass
    for child in src.iterdir():
        _copy_tree_meta(child, dst / child.name)


def _stage_r6_model(model: str, stage_root: Path) -> tuple[Path, Path, Path]:
    """Mount true R37 r6 system.img read-only and copy only mutable camera/framework slices to stage_root."""
    r6_sys_img = R6_BASE / model / "system.img"
    r6_ven_img = R6_BASE / model / "vendor.img"
    mnt_sys = stage_root / "mnt_sys"
    mnt_ven = stage_root / "mnt_ven"
    mnt_sys.mkdir(parents=True, exist_ok=True)
    mnt_ven.mkdir(parents=True, exist_ok=True)
    subprocess.run(["mount", "-t", "erofs", "-o", "ro,loop", str(r6_sys_img), str(mnt_sys)], check=True)
    subprocess.run(["mount", "-t", "ext4", "-o", "ro,loop,noload", str(r6_ven_img), str(mnt_ven)], check=True)

    system = stage_root / "tree/system"
    vendor = stage_root / "vendor"
    system.mkdir(parents=True, exist_ok=True)
    vendor.symlink_to(mnt_ven)

    src_sys = mnt_sys / "system"
    for entry in src_sys.iterdir():
        dst = system / entry.name
        if entry.name == "cameradata":
            dst.mkdir(parents=True, exist_ok=True)
            os.chmod(dst, 0o755)
            os.setxattr(dst, "security.selinux", cvf.SYSTEM_FILE_CONTEXT)
            for child in entry.iterdir():
                if child.name == "camera-feature.xml":
                    _copy_file_meta(child, dst / child.name)
                else:
                    (dst / child.name).symlink_to(child)
        elif entry.name == "etc":
            dst.mkdir(parents=True, exist_ok=True)
            for child in entry.iterdir():
                c_dst = dst / child.name
                if child.name in ("floating_feature.xml", "permissions", "default-permissions") or child.name.startswith("public.libraries"):
                    _copy_tree_meta(child, c_dst)
                else:
                    c_dst.symlink_to(child)
        elif entry.name == "framework":
            dst.mkdir(parents=True, exist_ok=True)
            for child in entry.iterdir():
                c_dst = dst / child.name
                if child.name in ("framework.jar", "videoeditor_sdk.jar", "videoeditor_sdk.jar.fsv_meta"):
                    _copy_file_meta(child, c_dst)
                else:
                    c_dst.symlink_to(child)
        elif entry.name == "priv-app":
            dst.mkdir(parents=True, exist_ok=True)
            for child in entry.iterdir():
                c_dst = dst / child.name
                if child.name == "SamsungCamera":
                    c_dst.mkdir(parents=True, exist_ok=True)
                    for sc in child.iterdir():
                        if sc.name == "SamsungCamera.apk":
                            _copy_file_meta(sc, c_dst / sc.name)
                        else:
                            (c_dst / sc.name).symlink_to(sc)
                else:
                    c_dst.symlink_to(child)
        elif entry.name == "app":
            dst.mkdir(parents=True, exist_ok=True)
            os.chmod(dst, 0o755)
            os.setxattr(dst, "security.selinux", cvf.SYSTEM_FILE_CONTEXT)
            for child in entry.iterdir():
                if child.name in ("VideoEditorLite_Dream_N", "VideoTrimmer"):
                    _copy_tree_meta(child, dst / child.name)
                else:
                    (dst / child.name).symlink_to(child)
        elif entry.name == "lib64":
            dst.mkdir(parents=True, exist_ok=True)
            for child in entry.iterdir():
                c_dst = dst / child.name
                if child.name in ("libSmartScan.camera.samsung.so", "libDeepDocRectify.camera.samsung.so", "libEventDetector.camera.samsung.so"):
                    _copy_file_meta(child, c_dst)
                else:
                    c_dst.symlink_to(child)
        else:
            dst.symlink_to(entry)
    return system, vendor, stage_root


def _unmount_stage(stage_root: Path) -> None:
    for name in ("mnt_sys", "mnt_ven"):
        mp = stage_root / name
        if mp.exists():
            subprocess.run(["umount", str(mp)], check=False, capture_output=True)


class CameraR37R7Tests(unittest.TestCase):
    def setUp(self) -> None:
        TMP_BASE.mkdir(parents=True, exist_ok=True)

    def test_camera_compat_dex_compile_and_fail_closed_framework_patch(self) -> None:
        dex_bytes, meta = cvc.compile_camera_compat_dex(ROOT)
        self.assertEqual(frozenset(dex_classes(dex_bytes)), cvc.HELPER_CLASSES)
        self.assertEqual(meta["vendor_devices"], ["beyond0", "beyond1", "beyond2"])

        with tempfile.TemporaryDirectory(prefix="neg-fw-", dir=str(TMP_BASE)) as td:
            bad_jar = Path(td) / "empty.jar"
            with zipfile.ZipFile(bad_jar, "w") as zf:
                zf.writestr("META-INF/MANIFEST.MF", b"Manifest-Version: 1.0\n")
            with self.assertRaisesRegex(RuntimeError, "Expected exactly 1 Camera compat helper DEX"):
                cvc.patch_framework_camera_compat(bad_jar, checkout=ROOT)

    def test_per_model_camera_feature_xml_and_documentscan_solutions(self) -> None:
        for model, expected_present, expected_absent in (
            ("SM-G970F", ('display-cutout-0-left="304"', 'SUPPORT_SCENE_OPTIMIZER'), ('BACK_TELE_CAMERA_ID',)),
            ("SM-G975F", ('front="LIVE_FOCUS"', 'display-cutout-0-type="1"', 'SUPPORT_FRONT_DUAL_PORTRAIT', 'SUPPORT_SCENE_OPTIMIZER'), ('SUPPORT_SINGLE_BOKEH_EFFECT',)),
        ):
            with self.subTest(model=model), tempfile.TemporaryDirectory(prefix=f"xml-{model}-", dir=str(TMP_BASE)) as td:
                sys_dir = Path(td)
                (sys_dir / "cameradata").mkdir(parents=True)
                (sys_dir / "cameradata/camera-feature.xml").write_text("<resources></resources>\n", encoding="utf-8")
                changed1 = cvf._patch_camera_feature_xml(sys_dir, checkout=ROOT, model=model)
                self.assertTrue(changed1)
                xml_text = (sys_dir / "cameradata/camera-feature.xml").read_text(encoding="utf-8")
                ET.fromstring(xml_text)
                for needle in expected_present:
                    self.assertIn(needle, xml_text)
                for needle in expected_absent:
                    self.assertNotIn(needle, xml_text)
                changed2 = cvf._patch_camera_feature_xml(sys_dir, checkout=ROOT, model=model)
                self.assertFalse(changed2)

        with tempfile.TemporaryDirectory(prefix="ff-doc-", dir=str(TMP_BASE)) as td:
            sys_dir = Path(td)
            (sys_dir / "etc").mkdir(parents=True)
            ff = sys_dir / "etc/floating_feature.xml"
            ff.write_text(
                "<SecFloatingFeatureSet>\n"
                "    <SEC_FLOATING_FEATURE_CAMERA_CONFIG_VENDOR_LIB_INFO>super_night.mpi.v2,food.samsung.v1</SEC_FLOATING_FEATURE_CAMERA_CONFIG_VENDOR_LIB_INFO>\n"
                "</SecFloatingFeatureSet>\n",
                encoding="utf-8",
            )
            self.assertTrue(cvf._ensure_floating_feature_smart_scan(sys_dir))
            root = ET.fromstring(ff.read_text(encoding="utf-8"))
            self.assertIn("smart_scan.samsung.v2", root.findtext("SEC_FLOATING_FEATURE_CAMERA_CONFIG_VENDOR_LIB_INFO"))
            self.assertEqual(root.findtext("SEC_FLOATING_FEATURE_CAMERA_DOCUMENTSCAN_SOLUTIONS"), cvf.DOCUMENTSCAN_SOLUTIONS)
            self.assertFalse(cvf._ensure_floating_feature_smart_scan(sys_dir))

    def test_true_r6_all_three_models_end_to_end_and_idempotent(self) -> None:
        if os.geteuid() != 0:
            self.skipTest("Requires root for read-only loop mount of R37 r6 images")
        if not (R6_BASE / "SM-G973F/system.img").is_file():
            self.skipTest("True R37 r6 baseline images not present")

        for model in ("SM-G970F", "SM-G973F", "SM-G975F"):
            with self.subTest(model=model), tempfile.TemporaryDirectory(prefix=f"r6-{model}-", dir=str(TMP_BASE)) as td:
                stage_root = Path(td)
                try:
                    system, vendor, _ = _stage_r6_model(model, stage_root)
                    rep1 = cvf.configure(
                        ROOT,
                        system,
                        vendor,
                        stock_system=STOCK_SYSTEM,
                        patch_framework_compat=True,
                    )
                    self.assertTrue(rep1["changed"])
                    self.assertEqual(rep1["model"], model)
                    self.assertEqual(rep1["elf_closure"]["missing_libs"], {})
                    self.assertEqual(rep1["elf_closure"]["missing_syms"], {})
                    self.assertTrue(rep1["framework_camera_compat"]["changed"])
                    self.assertEqual(rep1["framework_camera_compat"]["dex_entry"], "classes9.dex")

                    # Verify legacy ION isolation on libMultiFrameProcessing30
                    ion_path = system / "lib64" / cvf.LEGACY_ION_NAME
                    self.assertEqual(cvf._read_soname(ion_path), cvf.LEGACY_ION_NAME)
                    mfp30_needed = cvf._read_dt_needed(system / "lib64/libMultiFrameProcessing30.camera.samsung.so")
                    self.assertIn(cvf.LEGACY_ION_NAME, mfp30_needed)
                    self.assertNotIn("libion.so", mfp30_needed)

                    # Verify all 19 camera libs + legacy ION installed with proper mode/context
                    for lib in (cvf.LEGACY_ION_NAME, *cvf.CAMERA_RESTORE_LIBS):
                        lp = system / "lib64" / lib
                        st = lp.lstat()
                        self.assertEqual((st.st_uid, st.st_gid, st.st_mode & 0o7777), (0, 0, 0o644))
                        self.assertEqual(os.getxattr(lp, "security.selinux", follow_symlinks=False), cvf.SYSTEM_LIB_CONTEXT)

                    # Verify public.libraries namespace compliance
                    pub_cam = set((system / "etc/public.libraries-camera.samsung.txt").read_text().splitlines())
                    self.assertTrue(set(cvf.CAMERA_PUBLIC_CAMERA_LIBS).issubset(pub_cam))
                    pub_snap = set((system / "etc/public.libraries-snap.samsung.txt").read_text().splitlines())
                    self.assertTrue(set(cvf.CAMERA_PUBLIC_SNAP_LIBS).issubset(pub_snap))
                    for cfg in (system / "etc").glob("public.libraries-*.txt"):
                        company = cfg.name[len("public.libraries-"):-len(".txt")]
                        for line in cfg.read_text().splitlines():
                            tok = line.strip().split()[0] if line.strip() and not line.lstrip().startswith("#") else ""
                            if tok:
                                self.assertTrue(tok.startswith("lib") and tok.endswith(f".{company}.so"), f"{tok} in {cfg.name}")

                    # Verify floating_feature DOCUMENTSCAN_SOLUTIONS + model-specific camera-feature.xml
                    ff = ET.fromstring((system / "etc/floating_feature.xml").read_text(encoding="utf-8"))
                    self.assertEqual(ff.findtext("SEC_FLOATING_FEATURE_CAMERA_DOCUMENTSCAN_SOLUTIONS"), cvf.DOCUMENTSCAN_SOLUTIONS)
                    cf_txt = (system / "cameradata/camera-feature.xml").read_text(encoding="utf-8")
                    if model == "SM-G970F":
                        self.assertNotIn("BACK_TELE_CAMERA_ID", cf_txt)
                        self.assertIn('display-cutout-0-left="304"', cf_txt)
                    elif model == "SM-G975F":
                        self.assertIn('front="LIVE_FOCUS"', cf_txt)
                        self.assertIn('display-cutout-0-type="1"', cf_txt)
                        self.assertNotIn("SUPPORT_SINGLE_BOKEH_EFFECT", cf_txt)
                    else:
                        self.assertIn("BACK_TELE_CAMERA_ID", cf_txt)
                        self.assertIn('display-cutout-0-left="303"', cf_txt)

                    # Strict idempotency on second run
                    rep2 = cvf.configure(
                        ROOT,
                        system,
                        vendor,
                        stock_system=STOCK_SYSTEM,
                        patch_framework_compat=True,
                    )
                    self.assertFalse(rep2["changed"])
                    self.assertEqual(rep2["changed_files"], [])
                    self.assertFalse(rep2["framework_camera_compat"]["changed"])
                finally:
                    _unmount_stage(stage_root)


if __name__ == "__main__":
    unittest.main()
