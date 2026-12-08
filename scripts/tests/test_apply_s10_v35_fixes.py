#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Integration and contract tests for scripts/apply_s10_v35_fixes.py and prepare_s10_family_candidate hook."""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import apply_s10_v35_fixes as integ
from build_artisan_control import signing_block
from prepare_oneui9_s10_candidate import properties
import prepare_s10_family_candidate as family
import s10_audio_effects
import s10_camera_video_features
import s10_display_defaults
import s10_face_unlock
import s10_hw_and_apps
from s10_models import ROOT as MODELS_ROOT, digest, layout_for
import s10_pde_storage
import s10_security_applock
import s10_services_display_frp
import s10_systemui_fixes

BASE_R31 = ROOT / "out/candidates/yurom-sm-g973f-v35-family-r31-pde1"
BASE_R32 = ROOT / "out/candidates/yurom-sm-g973f-v35-camera16-enforcing-r32-pde"
BUILT_R36 = ROOT / "out/candidates/yurom-sm-g973f-v35-r36-fixed"
SWARM_TMP = Path("/tmp/swarm_integ")


def _copy_meta(src: Path, dst: Path) -> None:
    st = src.lstat()
    if not src.is_symlink():
        os.chmod(dst, stat.S_IMODE(st.st_mode))
        if os.geteuid() == 0:
            os.chown(dst, st.st_uid, st.st_gid)
        try:
            ctx = os.getxattr(src, "security.selinux", follow_symlinks=False)
        except OSError as exc:
            if exc.errno not in (errno.ENODATA, errno.EOPNOTSUPP):
                raise
        else:
            os.setxattr(dst, "security.selinux", ctx, follow_symlinks=False)


def _copy_path_preserv(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["cp", "-a", str(src), str(dst)], check=True)


def _stage_combined_r31_slice(candidate: Path, stage_root: Path) -> tuple[Path, Path, dict[str, Path]]:
    """Stage a fast lightweight copy of r31 copying all mutable files/dirs and symlinking read-only heavy blobs."""
    src_sys = candidate / "tree/system"
    src_vnd = candidate / "vendor"
    dst_tree = stage_root / "tree"
    dst_sys = dst_tree / "system"
    dst_vnd = stage_root / "vendor"

    dst_tree.mkdir(parents=True, exist_ok=True)
    _copy_meta(candidate / "tree", dst_tree)
    dst_sys.mkdir(parents=True, exist_ok=True)
    _copy_meta(src_sys, dst_sys)
    dst_vnd.mkdir(parents=True, exist_ok=True)
    _copy_meta(src_vnd, dst_vnd)

    # Copy vendor mutable paths and symlink heavy unrelated dirs.
    vnd_copy = {"build.prop", "etc", "bin", "lib", "lib64"}
    for entry in src_vnd.iterdir():
        target = dst_vnd / entry.name
        if entry.name == "build.prop":
            _copy_path_preserv(entry, target)
        elif entry.name == "etc":
            target.mkdir()
            _copy_meta(entry, target)
            for child in entry.iterdir():
                c_dst = target / child.name
                if child.name in ("init", "vintf", "selinux", "mtu-conf.xml") or child.name.startswith("audio_effects"):
                    _copy_path_preserv(child, c_dst)
                else:
                    c_dst.symlink_to(child)
        elif entry.name == "bin":
            target.mkdir()
            _copy_meta(entry, target)
            for child in entry.iterdir():
                c_dst = target / child.name
                if child.name == "hw":
                    _copy_path_preserv(child, c_dst)
                else:
                    c_dst.symlink_to(child)
        elif entry.name in ("lib", "lib64"):
            target.mkdir()
            _copy_meta(entry, target)
            for child in entry.iterdir():
                c_dst = target / child.name
                if child.name in ("soundfx", "libril_sem.so", "libsec_semRil.so", "liblog.so"):
                    _copy_path_preserv(child, c_dst)
                else:
                    c_dst.symlink_to(child)
        elif entry.name not in vnd_copy:
            target.symlink_to(entry)

    # Copy system mutable paths and symlink untouched heavy subtrees (apex, fonts, media, etc.).
    anchors: dict[str, Path] = {}
    anchor_dir = stage_root / "hardlink_anchors"
    anchor_dir.mkdir(parents=True, exist_ok=True)

    def copy_and_anchor(rel: str) -> None:
        s = src_sys / rel
        d = dst_sys / rel
        _copy_path_preserv(s, d)
        a = anchor_dir / rel
        a.parent.mkdir(parents=True, exist_ok=True)
        os.link(d, a)
        anchors[rel] = a

    for entry in src_sys.iterdir():
        d = dst_sys / entry.name
        if entry.name == "build.prop":
            copy_and_anchor("build.prop")
        elif entry.name == "cameradata":
            _copy_path_preserv(entry, d)
        elif entry.name == "saiv":
            d.mkdir()
            _copy_meta(entry, d)
            for child in entry.iterdir():
                if child.name in ("face", "facerestoration"):
                    _copy_path_preserv(child, d / child.name)
                else:
                    (d / child.name).symlink_to(child)
        elif entry.name == "bin":
            d.mkdir()
            _copy_meta(entry, d)
            for child in entry.iterdir():
                if child.name in ("cameraserver", "sh", "vold"):
                    _copy_path_preserv(child, d / child.name)
                else:
                    (d / child.name).symlink_to(child)
        elif entry.name in ("lib", "lib64"):
            d.mkdir()
            _copy_meta(entry, d)
            keep = {
                "liblog.so",
                "libSmartScan.camera.samsung.so",
                "libDeepDocRectify.camera.samsung.so",
                "libhal.wsm.samsung.so",
                "vendor.samsung.hardware.security.wsm.service-V1-ndk.so",
            }
            for child in entry.iterdir():
                if child.name in keep:
                    _copy_path_preserv(child, d / child.name)
                else:
                    (d / child.name).symlink_to(child)
        elif entry.name == "framework":
            d.mkdir()
            _copy_meta(entry, d)
            copy_fw = {
                "framework.jar",
                "services.jar",
                "knoxsdk.jar",
                "samsungkeystoreutils.jar",
                "framework-res.apk",
                "videoeditor_sdk.jar",
                "videoeditor_sdk.jar.fsv_meta",
                "s10-display-defaults.jar",
                "oat",
            }
            for child in entry.iterdir():
                if child.name in ("framework.jar", "services.jar"):
                    copy_and_anchor(f"framework/{child.name}")
                elif child.name in copy_fw:
                    _copy_path_preserv(child, d / child.name)
                else:
                    (d / child.name).symlink_to(child)
        elif entry.name == "etc":
            d.mkdir()
            _copy_meta(entry, d)
            copy_etc = {
                "floating_feature.xml",
                "audio_effects.xml",
                "vpl_apks_count_list.txt",
                "public.libraries.txt",
                "public.libraries-wsm.samsung.txt",
                "public.libraries-camera.samsung.txt",
                "public.libraries-videoeditor.samsung.txt",
                "public.libraries-media.samsung.txt",
                "public.libraries-audio.samsung.txt",
                "selinux",
                "sysconfig",
                "permissions",
                "default-permissions",
                "init",
                "s10-display-defaults.sh",
                "s10-display-defaults.json",
            }
            for child in entry.iterdir():
                if child.name in copy_etc:
                    _copy_path_preserv(child, d / child.name)
                else:
                    (d / child.name).symlink_to(child)
        elif entry.name == "vendor_overlay":
            _copy_path_preserv(entry, d)
        elif entry.name == "product":
            d.mkdir()
            _copy_meta(entry, d)
            for child in entry.iterdir():
                if child.name in ("etc", "vendor_overlay"):
                    _copy_path_preserv(child, d / child.name)
                elif child.name == "app":
                    (d / "app").mkdir()
                    _copy_meta(child, d / "app")
                    for sub in child.iterdir():
                        if sub.name == "WebViewGoogle64":
                            _copy_path_preserv(sub, d / "app/WebViewGoogle64")
                        else:
                            (d / "app" / sub.name).symlink_to(sub)
                else:
                    (d / child.name).symlink_to(child)
        elif entry.name == "system_ext":
            d.mkdir()
            _copy_meta(entry, d)
            for child in entry.iterdir():
                if child.name == "etc":
                    _copy_path_preserv(child, d / "etc")
                elif child.name == "priv-app":
                    (d / "priv-app").mkdir()
                    _copy_meta(child, d / "priv-app")
                    for sub in child.iterdir():
                        if sub.name == "SystemUI":
                            _copy_path_preserv(sub, d / "priv-app/SystemUI")
                            ui_apk = dst_sys / "system_ext/priv-app/SystemUI/SystemUI.apk"
                            a = anchor_dir / "system_ext/priv-app/SystemUI/SystemUI.apk"
                            a.parent.mkdir(parents=True, exist_ok=True)
                            os.link(ui_apk, a)
                            anchors["system_ext/priv-app/SystemUI/SystemUI.apk"] = a
                        else:
                            (d / "priv-app" / sub.name).symlink_to(sub)
                else:
                    (d / child.name).symlink_to(child)
        elif entry.name == "priv-app":
            d.mkdir()
            _copy_meta(entry, d)
            copy_priv = {
                "SecSettings",
                "SamsungCamera",
                "SmartManager_v5",
                "KmxService",
                "BiometricSetting",
                "SamsungGallery",
            }
            for child in entry.iterdir():
                if child.name in copy_priv:
                    _copy_path_preserv(child, d / child.name)
                    if child.name == "SecSettings":
                        a = anchor_dir / "priv-app/SecSettings/SecSettings.apk"
                        a.parent.mkdir(parents=True, exist_ok=True)
                        os.link(d / "SecSettings/SecSettings.apk", a)
                        anchors["priv-app/SecSettings/SecSettings.apk"] = a
                else:
                    (d / child.name).symlink_to(child)
        elif entry.name == "app":
            d.mkdir()
            _copy_meta(entry, d)
            for child in entry.iterdir():
                if child.name in ("GoodLock",):
                    _copy_path_preserv(child, d / child.name)
                else:
                    (d / child.name).symlink_to(child)
        else:
            d.symlink_to(entry)

    shutil.copy2(candidate / "input.json", stage_root / "input.json")
    return dst_sys, dst_vnd, anchors


class ApplyS10V35FixesUnitTests(unittest.TestCase):
    def test_cli_help_and_fail_closed_validation(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "apply_s10_v35_fixes.py"), "--help"],
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertIn("--candidate", proc.stdout)
        self.assertIn("--keep-stale-oat", proc.stdout)
        self.assertIn("--report", proc.stdout)

        with tempfile.TemporaryDirectory(prefix="s10-integ-neg-") as td:
            root = Path(td)
            cand = root / "cand"
            (cand / "tree/system").mkdir(parents=True)
            (cand / "vendor").mkdir(parents=True)

            with self.assertRaises(ValueError):
                integ.resolve_targets(candidate=cand, system=cand / "tree/system")

            # Symlinked system/build.prop must fail closed before mutating anything.
            real_bp = root / "real.prop"
            real_bp.write_text("ro.build.version.sdk=37\n", encoding="utf-8")
            (cand / "tree/system/build.prop").symlink_to(real_bp)
            (cand / "vendor/build.prop").write_text("ro.board.platform=universal9820\nro.product.vendor.model=SM-G973F\n")
            with self.assertRaisesRegex(RuntimeError, "Symlink not allowed"):
                integ.apply_v35_fixes(ROOT, cand / "tree/system", cand / "vendor")

            # Wrong SDK / platform must fail closed.
            (cand / "tree/system/build.prop").unlink()
            (cand / "tree/system/build.prop").write_text("ro.build.version.sdk=35\n", encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "SDK 37 Exynos 9820"):
                integ.apply_v35_fixes(ROOT, cand / "tree/system", cand / "vendor")

    def test_clean_stale_oat_caches_is_safe_idempotent_and_refuses_symlinks(self) -> None:
        with tempfile.TemporaryDirectory(prefix="s10-integ-oat-") as td:
            system = Path(td) / "system"
            for rel_dir, stem in (
                ("system_ext/priv-app/SystemUI", "SystemUI"),
                ("priv-app/SecSettings", "SecSettings"),
            ):
                oat_arm64 = system / rel_dir / "oat/arm64"
                oat_arm64.mkdir(parents=True)
                (oat_arm64 / f"{stem}.odex").write_bytes(b"odex")
                (oat_arm64 / f"{stem}.vdex").write_bytes(b"vdex")

            removed1 = integ.clean_stale_oat_caches(system)
            self.assertEqual(
                sorted(removed1),
                [
                    "priv-app/SecSettings/oat/arm64/SecSettings.odex",
                    "priv-app/SecSettings/oat/arm64/SecSettings.vdex",
                    "system_ext/priv-app/SystemUI/oat/arm64/SystemUI.odex",
                    "system_ext/priv-app/SystemUI/oat/arm64/SystemUI.vdex",
                ],
            )
            self.assertFalse((system / "system_ext/priv-app/SystemUI/oat").exists())
            self.assertFalse((system / "priv-app/SecSettings/oat").exists())
            self.assertEqual(integ.clean_stale_oat_caches(system), [])

            # Symlink inside oat cache must fail closed without touching target.
            victim = Path(td) / "victim.odex"
            victim.write_bytes(b"keep")
            bad_oat = system / "priv-app/SamsungCamera/oat/arm64"
            bad_oat.mkdir(parents=True)
            (bad_oat / "SamsungCamera.odex").symlink_to(victim)
            with self.assertRaisesRegex(RuntimeError, "symlink"):
                integ.clean_stale_oat_caches(system)
            self.assertEqual(victim.read_bytes(), b"keep")

    def test_prepare_s10_family_candidate_hook_defaults_false_and_preserves_namespace_callers(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "prepare_s10_family_candidate.py"), "--help"],
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertIn("--apply-v35-fixes", proc.stdout)
        self.assertIn("--v4a-apk", proc.stdout)

        src = (SCRIPTS_DIR / "prepare_s10_family_candidate.py").read_text(encoding="utf-8")
        self.assertIn('getattr(args, "apply_v35_fixes", False)', src)
        self.assertIn('"--apply-v35-fixes", action="store_true"', src)

        # Ensure existing SimpleNamespace caller contract in test_s10_family_runtime still passes cleanly.
        from types import SimpleNamespace
        from unittest import mock

        with tempfile.TemporaryDirectory(prefix="s10-fam-hook-") as td:
            root = Path(td)
            system = root / "baseline/tree/system"
            (system / "bin").mkdir(parents=True)
            (system / "etc").mkdir()
            (system / "bin/vold").write_bytes(b"unknown")
            (system / "etc/floating_feature.xml").write_text(
                f"<features><{s10_pde_storage.FEATURE}>FALSE</{s10_pde_storage.FEATURE}></features>\n"
            )
            (root / "baseline/input.json").write_text(
                json.dumps({"model": "SM-G973F", "ce_vold_sha256": s10_pde_storage.INPUT_SHA256})
            )
            (root / "records").mkdir()
            args = SimpleNamespace(
                baseline=root / "baseline",
                output=root / "output",
                records=root / "records",
                resume_copy=False,
                pde_tee=True,
                pde_bundle=None,
                kernel=root / "absent-kernel",
            )
            with mock.patch.object(
                family,
                "digest",
                side_effect=lambda p: {"system.img": family.BASE_SYSTEM, "vendor.img": family.BASE_VENDOR}[p.name],
            ), self.assertRaisesRegex(RuntimeError, "vold"):
                family.prepare(args)


class CombinedCandidateIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        SWARM_TMP.mkdir(parents=True, exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=str(SWARM_TMP), prefix="integ-")
        self.addCleanup(self.tmp.cleanup)

    def test_end_to_end_staged_combined_pipeline_and_idempotency(self) -> None:
        if not BASE_R31.is_dir():
            self.skipTest("requires r31 candidate")

        r31_manifest_before = digest(BASE_R31 / "input.json")
        r31_sysui_oat = BASE_R31 / "tree/system/system_ext/priv-app/SystemUI/oat/arm64/SystemUI.odex"
        self.assertTrue(r31_sysui_oat.is_file())

        stage = Path(self.tmp.name)
        system, vendor, anchors = _stage_combined_r31_slice(BASE_R31, stage)
        orig_anchor_hashes = {rel: digest(p) for rel, p in anchors.items()}

        # Pass 1: apply all seven fix modules + stale OAT cleanup + full verification
        report1 = integ.apply_v35_fixes(ROOT, system, vendor)
        self.assertEqual(report1["model"], "SM-G973F")
        self.assertEqual(report1["stage_order"], list(integ.STAGE_ORDER))
        self.assertTrue(report1["clean_stale_oat"])
        self.assertEqual(
            sorted(report1["stale_oat_removed"]),
            [
                "priv-app/SecSettings/oat/arm64/SecSettings.odex",
                "priv-app/SecSettings/oat/arm64/SecSettings.vdex",
                "system_ext/priv-app/SystemUI/oat/arm64/SystemUI.odex",
                "system_ext/priv-app/SystemUI/oat/arm64/SystemUI.vdex",
            ],
        )
        self.assertFalse((system / "system_ext/priv-app/SystemUI/oat").exists())
        self.assertFalse((system / "priv-app/SecSettings/oat").exists())
        self.assertFalse((system / "priv-app/KmxService/oat").exists())

        # Hardlink CoW isolation: sibling anchors on original inodes must be untouched!
        for rel, anchor in anchors.items():
            self.assertEqual(anchor.stat().st_nlink, 1, f"Hardlink was not broken for {rel}")
            self.assertEqual(digest(anchor), orig_anchor_hashes[rel], f"Anchor mutated for {rel}")

        # Verification block assertions
        ver = report1["verification"]
        self.assertTrue(ver["dex_links"]["framework_unica_classes_verified"])
        self.assertTrue(ver["dex_links"]["services_atms_pif_link_verified"])
        self.assertTrue(ver["dex_links"]["services_ce_storage_sentinel_verified"])
        self.assertEqual(ver["sepolicy"]["secilc_n_rc"], 0)
        self.assertEqual(ver["sepolicy"]["checkpolicy_rc"], 0)
        self.assertEqual(ver["zipalign_and_oem_sigs_verified"], 5)
        self.assertEqual(ver["added_apks_zipalign_verified"], 12)
        self.assertTrue(ver["face_unlock"]["bridge_verified"])
        self.assertEqual(ver["face_unlock"]["services_hooks_verified"], 3)
        self.assertTrue(report1["modules"]["face_unlock"]["bridge_installed"])
        self.assertFalse(report1["modules"]["face_unlock"]["device_runtime_verified"])
        self.assertFalse(report1["modules"]["hw_and_apps"]["face_unlock"]["requires_services_jar_face_bridge"])

        # Manifest update & PDE storage contract verification (required by make_oneui9_s10_images.py)
        metadata = json.loads((stage / "input.json").read_text(encoding="utf-8"))
        integ.update_candidate_manifest(
            system,
            vendor,
            metadata,
            report1,
            parent_candidate=BASE_R31.name,
        )
        s10_pde_storage.verify_configuration(system, metadata)
        self.assertEqual(metadata["parent_candidate"], BASE_R31.name)
        self.assertIn("s10_v35_fixes", metadata)
        self.assertFalse(metadata["s10_v35_fixes"]["face_unlock_requires_services_bridge"])
        self.assertTrue(metadata["s10_face_unlock"]["bridge_installed"])
        self.assertEqual(metadata["s10_face_unlock"]["files"][s10_face_unlock.APK_REL], digest(system / s10_face_unlock.APK_REL))
        self.assertEqual(metadata["s10_v35_fixes"]["stale_oat_removed"], report1["stale_oat_removed"])

        # Watch inodes/digests across Pass 2 to prove true combined idempotency
        watched = (
            "build.prop",
            "etc/floating_feature.xml",
            "etc/sysconfig/allowed-system-preload-apps.xml",
            "framework/framework.jar",
            "framework/services.jar",
            s10_face_unlock.APK_REL,
            s10_face_unlock.DEFAULT_PERMISSIONS_REL,
            "bin/faced",
            "lib64/hw/face.default.so",
            s10_face_unlock.native.PRIVATE,
            "priv-app/SecSettings/SecSettings.apk",
            "priv-app/SamsungCamera/SamsungCamera.apk",
            "priv-app/SmartManager_v5/SmartManager_v5.apk",
            "priv-app/KmxService/KmxService.apk",
            "system_ext/priv-app/SystemUI/SystemUI.apk",
        )
        snap1 = {rel: ((system / rel).stat().st_ino, digest(system / rel)) for rel in watched}

        # Pass 2: rerun full orchestrator
        report2 = integ.apply_v35_fixes(ROOT, system, vendor)
        self.assertEqual(report2["stale_oat_removed"], [])
        self.assertEqual(report2["modules"]["audio_effects"]["changed_files"], [])
        self.assertEqual(report2["modules"]["security_applock"]["removed_files"], [])
        self.assertFalse(report2["modules"]["camera_video_features"]["changed"])
        self.assertEqual(report2["modules"]["hw_and_apps"]["face_unlock"]["added_attributes"], [])
        self.assertTrue(report2["modules"]["hw_and_apps"]["face_unlock"]["adapted_apk_preserved"])
        self.assertTrue(report2["modules"]["hw_and_apps"]["face_unlock"]["adapted_native_preserved"])
        self.assertEqual(report2["modules"]["face_unlock"]["changed_files"], [])
        self.assertEqual(
            report2["modules"]["hw_and_apps"]["floating_feature_cleanup"]["floating_feature_sha256"],
            report1["modules"]["hw_and_apps"]["floating_feature_cleanup"]["floating_feature_sha256"],
        )
        self.assertEqual(report2["modules"]["services_display_frp"]["changed_files"], [])
        self.assertFalse(report2["modules"]["systemui_fixes"]["changed"])
        self.assertTrue(report2["modules"]["systemui_fixes"]["already_configured"])

        snap2 = {rel: ((system / rel).stat().st_ino, digest(system / rel)) for rel in watched}
        self.assertEqual(snap1, snap2)

        # Baseline r31 must stay untouched
        self.assertEqual(digest(BASE_R31 / "input.json"), r31_manifest_before)
        self.assertTrue(r31_sysui_oat.is_file())

    def test_built_r36_candidate_and_images_ready(self) -> None:
        if not BUILT_R36.is_dir():
            self.fail(f"Built integrated candidate missing: {BUILT_R36}")

        system = BUILT_R36 / "tree/system"
        vendor = BUILT_R36 / "vendor"
        manifest_path = BUILT_R36 / "input.json"
        report_path = BUILT_R36 / "v35-fixes-report.json"

        self.assertTrue(manifest_path.is_file())
        self.assertTrue(report_path.is_file())

        metadata = json.loads(manifest_path.read_text(encoding="utf-8"))
        report = json.loads(report_path.read_text(encoding="utf-8"))

        self.assertEqual(metadata.get("model"), "SM-G973F")
        self.assertEqual(metadata.get("parent_candidate"), BASE_R31.name)
        self.assertIn("s10_v35_fixes", metadata)
        # r36 is a historical six-stage reference, not an output of the new
        # adapter. Its files and manifest must never be rewritten by this test.
        self.assertEqual(report.get("stage_order"), [s for s in integ.STAGE_ORDER if s != "face_unlock"])

        # PDE storage & Enforcing init gate (both required by make_oneui9_s10_images.py & build_s10_twrp.py)
        s10_pde_storage.verify_configuration(system, metadata)
        from prepare_oneui9_s10_candidate import INIT_ENFORCING_SHA256
        self.assertEqual(digest(system / "bin/init"), INIT_ENFORCING_SHA256)

        # Re-run combined state verifier directly on the built candidate
        ver = integ.verify_combined_state(
            ROOT,
            system,
            vendor,
            v4a_apk_staged=bool(report["modules"]["audio_effects"]["v4a_apk_staged"]),
            require_face_unlock=False,
        )
        self.assertEqual(ver["sepolicy"]["secilc_n_rc"], 0)
        self.assertEqual(ver["sepolicy"]["checkpolicy_rc"], 0)
        self.assertTrue(ver["dex_links"]["framework_unica_classes_verified"])
        self.assertTrue(ver["dex_links"]["services_atms_pif_link_verified"])
        self.assertTrue(ver["dex_links"]["services_ce_storage_sentinel_verified"])
        self.assertFalse((system / "system_ext/priv-app/SystemUI/oat").exists())
        self.assertFalse((system / "priv-app/SecSettings/oat").exists())

        # Verify every manifest tracked file still exists (system or vendor) and matches digest (make_oneui9_s10_images.py contract)
        for key, integration in metadata.items():
            if not isinstance(integration, dict):
                continue
            files = integration.get("files")
            if isinstance(files, dict):
                for rel, expected in files.items():
                    target = system / rel
                    if not target.is_file():
                        target = vendor / rel
                    expected_sha = expected["sha256"] if isinstance(expected, dict) else expected
                    self.assertTrue(target.is_file(), f"Missing tracked candidate file {rel} in {key}")
                    self.assertEqual(digest(target), expected_sha, f"Stale manifest digest for {key}:{rel}")

        # Verify built images (if packed) fit S10 limits and match images.json
        images_json = BUILT_R36 / "images.json"
        if images_json.is_file():
            img_meta = json.loads(images_json.read_text(encoding="utf-8"))
            layout = layout_for("SM-G973F")["partitions"]
            for img_name, part in (("system.img", "system"), ("vendor.img", "vendor")):
                img_path = BUILT_R36 / img_name
                self.assertTrue(img_path.is_file(), f"Missing packed image: {img_path}")
                sz = img_path.stat().st_size
                self.assertLessEqual(sz, layout[part]["bytes"], f"{img_name} exceeds S10 {part} limit")
                self.assertEqual(sz, img_meta["images"][img_name]["size"])
                self.assertEqual(digest(img_path), img_meta["images"][img_name]["sha256"])


if __name__ == "__main__":
    unittest.main()
