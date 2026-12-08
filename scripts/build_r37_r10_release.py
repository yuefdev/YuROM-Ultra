#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Reproducible R37 r10 3-model ROM assembler, EROFS packer, mounted RO auditor, KSU-Next stager, and multipart release builder."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_artisan_control import dex_classes, signing_block
import build_r37_r7_release as r7_rel
import build_s10_r37_multipart as mp
import generate_yurom_ota_manifest as ota_manifest
import make_oneui9_s10_images as img_maker
import s10_galaxy_ai as gai
import s10_hw_and_apps as hw
import s10_photo_assist_fix as pa_fix
import s10_r8_apps as r8_apps
import s10_ui_haptics_r10 as ui_haptics
import s10_upgrade_sources as upgrade_sources
import s10_video_pause_fix as video_pause
import s10_yurom_updater as yurom_updater

ROOT = Path(__file__).resolve().parents[1]
ALL_MODELS = ("SM-G970F", "SM-G973F", "SM-G975F")
VERSION = "v35-r37"
REVISION = "r10"
VERSION_CODE = 37010
RELEASE_ID = "v35-r37-r10"

ALLOWED_EROFS_FEATURES = {"sb_csum", "mtime", "xattr_filter", "compr_cfgs", "big_pcluster"}
EXPECTED_UPDATER_SHA = "95e68622968b7bb084de94131e76095660935a23698f94638e14ede7dcad6e8e"

DEFAULT_R9_IMAGES_DIR = Path("/mnt/e/yurom-r37-r9-release/images")
DEFAULT_BASE_RELEASE_DIR = Path("/mnt/e/yurom-r37-r9-release/release")
DEFAULT_BASE_PARTS_DIR: Path | None = None
DEFAULT_UPDATER_APK = Path("/mnt/e/yurom-r37-r9-release/release/YuROM_Updater_v1.0.0.apk")
DEFAULT_AI_INPUTS = ROOT / "out/inputs/r37-r9-galaxy-ai"
DEFAULT_WORK_ROOT = Path("/var/tmp/yurom-r37-r10-work")
DEFAULT_STAGE_ROOT = Path("/mnt/c/yurom-r37-r10-release")

EXPECTED_BOOT_SHAS = {
    "SM-G970F": {
        "std": "d90f5ccf69955a3a65dbd6a37c0dac7beea17ad04a26d15c4c6d80a1cd57a681",
        "ksun": "e9e650d6b1f204ce7d81404448e3d5e0fc5c4a96832c2c3e57d055554dc27dc9",
    },
    "SM-G973F": {
        "std": "5aad17f676658da63d93c529b12f1ba2b54b4b5124f1042c251d6902a8c2ee84",
        "ksun": "dec477537a1fbd7d8a31aeb7c63a53ea56d4f33467bd64f62e89ab6379256b4a",
    },
    "SM-G975F": {
        "std": "e8f3cda8b8c25d2c7454ce93159345ff6dcd1d8733461bf76ed36c71dbc7f9bb",
        "ksun": "6c520f25eb46d99016605fd229d213fa548699ff2fcce35ed6f5979143743fd8",
    },
}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(4 * 1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def copy_verified_r9_image(src: Path, dst: Path, expected_bytes: int, expected_sha: str) -> Path:
    if not src.is_file():
        raise FileNotFoundError(f"Missing R9 baseline image: {src}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.name}.tmp")
    tmp.unlink(missing_ok=True)
    print(f"  Staging working baseline {src} -> {dst}...", flush=True)
    shutil.copyfile(src, tmp)
    actual = sha256_file(tmp)
    if tmp.stat().st_size != expected_bytes or actual != expected_sha:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"R9 baseline mismatch for {src}: size={tmp.stat().st_size}, sha={actual}")
    os.chmod(tmp, 0o444)
    os.replace(tmp, dst)
    return dst


def extract_boot_from_r9_ksu(base_release_dir: Path, model: str, kind: str, dst_path: Path) -> Path:
    """Extract and SHA-verify std or KernelSU-Next boot.img directly from immutable R9 KSU ZIPs."""
    if kind not in ("std", "ksun"):
        raise ValueError(f"Unsupported boot kind: {kind!r}")
    ksu_dir = base_release_dir / "Optional KernelSU Next 3.4.2"
    zip_name = (
        f"YuROM_Ultra_V35_R37_r9_{model}_KernelSU-Next_Revert_CleanBoot.zip"
        if kind == "std"
        else f"YuROM_Ultra_V35_R37_r9_{model}_KernelSU-Next-3.4.2_Apply.zip"
    )
    zip_path = ksu_dir / zip_name
    if not zip_path.is_file():
        raise FileNotFoundError(f"Missing R9 KSU {kind} ZIP for {model}: {zip_path}")
    expected_sha = EXPECTED_BOOT_SHAS[model][kind]
    with zipfile.ZipFile(zip_path, "r") as zf:
        boot_bytes = zf.read("artisan/boot.img")
    actual_sha = hashlib.sha256(boot_bytes).hexdigest()
    if len(boot_bytes) != 57671680 or actual_sha != expected_sha:
        raise RuntimeError(
            f"Boot SHA/size mismatch inside {zip_name}: len={len(boot_bytes)}, sha={actual_sha} != {expected_sha}"
        )
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    dst_path.write_bytes(boot_bytes)
    os.chmod(dst_path, 0o444)
    return dst_path


def _stage_file_atomic(src: Path, dst: Path, *, mode: int = 0o644) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.name}.tmp")
    tmp.unlink(missing_ok=True)
    shutil.copyfile(src, tmp)
    os.chmod(tmp, mode)
    os.replace(tmp, dst)


def pack_erofs_lz4hc9(tree_dir: Path, dst_img: Path, model: str) -> dict:
    dst_img.parent.mkdir(parents=True, exist_ok=True)
    dst_img.unlink(missing_ok=True)
    subprocess.run(
        [
            "mkfs.erofs",
            "--quiet",
            "-z",
            "lz4hc,9",
            "-C",
            "16384",
            "-E",
            "legacy-compress",
            "-b",
            "4096",
            str(dst_img),
            str(tree_dir),
        ],
        check=True,
    )
    sys_bytes = dst_img.stat().st_size
    if sys_bytes > r7_rel.SYSTEM_CAP_BYTES:
        raise RuntimeError(f"{model} system.img overflows capacity: {sys_bytes} > {r7_rel.SYSTEM_CAP_BYTES}")

    dump_out = subprocess.check_output(["dump.erofs", str(dst_img)], text=True)
    algs = None
    feats: set[str] | None = None
    for line in dump_out.splitlines():
        if line.startswith("Filesystem compr_algs:"):
            algs = line.split(":", 1)[1].strip()
        elif line.startswith("Filesystem features:"):
            feats = set(line.split(":", 1)[1].strip().split())
    if algs != "lz4":
        raise RuntimeError(f"{model} unexpected EROFS compr_algs={algs!r}")
    if feats is None or not feats.issubset(ALLOWED_EROFS_FEATURES):
        unexpected = sorted((feats or set()) - ALLOWED_EROFS_FEATURES)
        raise RuntimeError(f"{model} unsupported kernel-4.14 EROFS features: {unexpected}")

    subprocess.run(["fsck.erofs", "--extract", str(dst_img)], check=True, stdout=subprocess.DEVNULL)
    mp.assert_clean_system_image(dst_img)
    free_bytes = r7_rel.SYSTEM_CAP_BYTES - sys_bytes
    free_mib = round(free_bytes / 1048576.0, 2)
    if free_mib < 20.0:
        raise RuntimeError(f"{model} EROFS free headroom {free_mib} MiB < 20.0 MiB minimum")
    return {
        "bytes": sys_bytes,
        "capacity": r7_rel.SYSTEM_CAP_BYTES,
        "free_bytes": free_bytes,
        "free_mib": free_mib,
        "sha256": sha256_file(dst_img),
        "compr_algs": algs,
        "features": sorted(feats),
    }


def _find_dex_for_owners(archive_path: Path, owners: tuple[str, ...]) -> dict[str, list[str]]:
    by_entry: dict[str, list[str]] = {}
    with zipfile.ZipFile(archive_path) as zf:
        dex_entries = [n for n in sorted(zf.namelist()) if n.startswith("classes") and n.endswith(".dex") and "/" not in n]
        dex_classes_map = {n: set(dex_classes(zf.read(n))) for n in dex_entries}
    for owner in owners:
        hits = [n for n, clss in dex_classes_map.items() if owner in clss]
        if len(hits) != 1:
            raise AssertionError(f"Expected 1 DEX entry for {owner} in {archive_path.name}, found {hits}")
        by_entry.setdefault(hits[0], []).append(owner)
    return by_entry


def _baksmali_entries(archive_path: Path, entries: set[str], out_root: Path) -> None:
    for entry in sorted(entries):
        subprocess.run(
            ["baksmali", "d", "--debug-info", "false", "-l", "-j", "8", "-o", str(out_root / entry), f"{archive_path}/{entry}"],
            check=True,
            capture_output=True,
            text=True,
        )


def audit_packed_model(
    *,
    model: str,
    r9_sys_img: Path,
    r10_sys_img: Path,
    ven_img: Path,
    ai_inputs: Path,
    updater_apk: Path,
) -> dict:
    """Mount R10 system.img + R9 baseline images RO and verify every R9 + R10 invariant."""
    apksigner_cmd, aapt2_cmd = r8_apps.resolve_host_tools(ROOT)
    zipalign_bin = ROOT / gai.ZIPALIGN_REL
    secilc = hw._secilc_tool(ROOT)
    ai_manifest = json.loads((ai_inputs / "input.json").read_text(encoding="utf-8"))

    with tempfile.TemporaryDirectory(prefix=f"audit-r10-{model}-") as td:
        t = Path(td)
        mnt_r10 = t / "r10_sys"
        mnt_r9 = t / "r9_sys"
        mnt_ven = t / "ven"
        local = t / "work"
        for d in (mnt_r10, mnt_r9, mnt_ven, local):
            d.mkdir()
        subprocess.run(["mount", "-t", "erofs", "-o", "loop,ro", str(r10_sys_img), str(mnt_r10)], check=True)
        subprocess.run(["mount", "-t", "erofs", "-o", "loop,ro", str(r9_sys_img), str(mnt_r9)], check=True)
        subprocess.run(["mount", "-t", "ext4", "-o", "loop,ro,noload", str(ven_img), str(mnt_ven)], check=True)
        try:
            root_lbl = os.getxattr(mnt_r10, "security.selinux")
            assert root_lbl == b"u:object_r:rootfs:s0\x00", f"{model} root xattr: {root_lbl!r}"
            ven_lbl = os.getxattr(mnt_ven, "security.selinux")
            assert ven_lbl == b"u:object_r:vendor_file:s0\x00", f"{model} vendor xattr: {ven_lbl!r}"
            img_maker.check_no_forbidden_vendor_adb_files(mnt_ven)
            for forbidden in (mnt_r10 / "adb_keys", mnt_r10 / "system/etc/security/adb_keys"):
                assert not forbidden.exists() and not forbidden.is_symlink(), f"Forbidden adb key: {forbidden}"

            sys10 = mnt_r10 / "system"
            sys9 = mnt_r9 / "system"

            # SELinux neverallows & secilc -N vs R9 baseline
            r9_inputs = hw._sepolicy_inputs(sys9, mnt_ven)
            r10_inputs = hw._sepolicy_inputs(sys10, mnt_ven)
            na_r9 = {b.replace(str(mnt_r9), "<SYS>") for b in hw._strict_neverallow_blocks(secilc, r9_inputs)}
            na_r10 = {b.replace(str(mnt_r10), "<SYS>") for b in hw._strict_neverallow_blocks(secilc, r10_inputs)}
            new_na = na_r10 - na_r9
            faced_na = {b for b in na_r10 if "faced" in b}
            assert not new_na, f"{model} new neverallows: {len(new_na)}"
            assert not faced_na, f"{model} faced neverallows: {len(faced_na)}"

            compiled = local / "precompiled_sepolicy"
            cmd = [secilc, "-m", "-M", "true", "-G", "-c", "31", "-f", "/dev/null", "-N", "-o", str(compiled)]
            cmd.extend(str(p) for p in r10_inputs)
            res = subprocess.run(cmd, capture_output=True, text=True)
            assert res.returncode == 0, f"{model} secilc -N failed: {res.stderr}"

            # Identity & configs
            bp = (sys10 / "build.prop").read_text(encoding="utf-8")
            assert "ro.yurom.revision=r10" in bp
            assert "ro.yurom.version_code=37010" in bp
            assert "ro.yurom.release_id=v35-r37-r10" in bp
            assert "persist.sys.yurom.galaxy_ai_profile" not in bp
            ppc = (sys10 / "etc/selinux/plat_property_contexts").read_text(encoding="utf-8")
            assert "persist.sys.yurom.galaxy_ai_profile" not in ppc

            brand = json.loads((sys10 / "etc/yurom-brand.json").read_text(encoding="utf-8"))
            assert brand["revision"] == "r10" and brand["version_code"] == 37010 and brand["release_id"] == "v35-r37-r10" and brand["model"] == model

            ff = (sys10 / "etc/floating_feature.xml").read_text(encoding="utf-8")
            expected_brand = ui_haptics.MODEL_BRAND_NAMES[model]
            for required in (
                "<SEC_FLOATING_FEATURE_COMMON_SUPPORT_BIXBY>TRUE</SEC_FLOATING_FEATURE_COMMON_SUPPORT_BIXBY>",
                "<SEC_FLOATING_FEATURE_GENAI_SUPPORT_C2PA>TRUE</SEC_FLOATING_FEATURE_GENAI_SUPPORT_C2PA>",
                "<SEC_FLOATING_FEATURE_GALLERY_CONFIG_PBE>TRUE</SEC_FLOATING_FEATURE_GALLERY_CONFIG_PBE>",
                "<SEC_FLOATING_FEATURE_GALLERY_CONFIG_BEST_FACE_MODE>GENIMAGE</SEC_FLOATING_FEATURE_GALLERY_CONFIG_BEST_FACE_MODE>",
                "<SEC_FLOATING_FEATURE_BIXBY_SUPPORT_LONG_KEY_SERVICE>FALSE</SEC_FLOATING_FEATURE_BIXBY_SUPPORT_LONG_KEY_SERVICE>",
                "<SEC_FLOATING_FEATURE_COMMON_SUPPORT_ULTRA_POWER_SAVING>FALSE</SEC_FLOATING_FEATURE_COMMON_SUPPORT_ULTRA_POWER_SAVING>",
                "<SEC_FLOATING_FEATURE_GENAI_SUPPORT_OFFLINE_LANGUAGEMODEL>FALSE</SEC_FLOATING_FEATURE_GENAI_SUPPORT_OFFLINE_LANGUAGEMODEL>",
                "<SEC_FLOATING_FEATURE_AUDIO_SUPPORT_DC_MOTOR_HAPTIC_FEEDBACK>FALSE</SEC_FLOATING_FEATURE_AUDIO_SUPPORT_DC_MOTOR_HAPTIC_FEEDBACK>",
                f"<SEC_FLOATING_FEATURE_SETTINGS_CONFIG_BRAND_NAME>{expected_brand}</SEC_FLOATING_FEATURE_SETTINGS_CONFIG_BRAND_NAME>",
            ):
                assert required in ff, f"{model} missing floating_feature: {required}"
            if model == "SM-G970F":
                assert not re.findall(r"<SEC_FLOATING_FEATURE_[^>]*(?:HRM|SPO2)[^>]*>", ff), "SM-G970F must not enable HRM/SpO2"

            # Photo Assist fix (Bug #1 ailasso bundle + SRIB SNAP ABI + Bug #2 PhotoRemasterService bind fix)
            pa_status = pa_fix.inspect_system_status(sys10)
            assert pa_status["status"] == "patched", f"{model} photo assist status: {pa_status}"
            assert pa_status["ailasso_info_matches"] and pa_status["ailasso_model_matches"]
            assert pa_status["srib_cnn_snap_patched"] is True
            for rel_pa in (pa_fix.AILASSO_INFO_REL, pa_fix.AILASSO_MODEL_REL):
                pa_p = sys10 / rel_pa
                assert stat.S_IMODE(pa_p.stat().st_mode) == 0o644
                assert os.getxattr(pa_p, "security.selinux") == b"u:object_r:system_file:s0\x00"
            srib_p = sys10 / pa_fix.SRIB_CNN_INTERFACE_REL
            assert stat.S_IMODE(srib_p.stat().st_mode) == 0o644
            assert os.getxattr(srib_p, "security.selinux") == pa_fix.SYSTEM_LIB_SELINUX

            # framework.jar GalaxyAiHooks check (essi + languagemodel + bind hooks)
            fw_copy = local / "framework.jar"
            fw_copy.write_bytes((sys10 / "framework/framework.jar").read_bytes())
            subprocess.run([str(zipalign_bin), "-c", "-p", "4", str(fw_copy)], check=True)
            bak_dir = local / "fw_bak"
            _baksmali_entries(fw_copy, {"classes10.dex", "classes3.dex"}, bak_dir)
            hooks_txt = (bak_dir / "classes10.dex/io/mesalabs/unica/GalaxyAiHooks.smali").read_text(encoding="utf-8")
            assert '"essi"' in hooks_txt
            assert "com.samsung.android.offline.languagemodel" in hooks_txt
            assert "com.samsung.android.visual.cloudcore" in hooks_txt
            assert "com.samsung.android.app.sketchbook" in hooks_txt
            knox_txt = (bak_dir / "classes10.dex/io/mesalabs/unica/KnoxPatchHooks.smali").read_text(encoding="utf-8")
            assert "Lio/mesalabs/unica/GalaxyAiHooks;->init(Landroid/content/Context;)V" in knox_txt
            sp_txt = (bak_dir / "classes3.dex/android/os/SystemProperties.smali").read_text(encoding="utf-8")
            assert "Lio/mesalabs/unica/GalaxyAiHooks;->onSystemPropertiesGetInt(Ljava/lang/String;)Ljava/lang/Integer;" in sp_txt

            # libenn_user_lib.so + public library lists + services.jar SystemConfig + Vibrator patches
            enn_so = sys10 / gai.ENN_COMPAT_LIB_REL
            assert enn_so.is_file()
            assert stat.S_IMODE(enn_so.stat().st_mode) == 0o644
            assert os.getxattr(enn_so, "security.selinux") == gai.SYSTEM_LIB_SELINUX
            assert sha256_file(enn_so) == hashlib.sha256(gai.build_enn_compat_so()).hexdigest()
            assert gai.ENN_COMPAT_PUBLIC_ENTRY in (sys10 / gai.S10_NATIVE_SHARED_LIBS_REL).read_text(encoding="utf-8").splitlines()
            assert gai.ENN_COMPAT_PUBLIC_ENTRY in (sys10 / gai.PUBLIC_LIBRARIES_REL).read_text(encoding="utf-8").splitlines()

            svc_copy = local / "services.jar"
            svc_copy.write_bytes((sys10 / "framework/services.jar").read_bytes())
            subprocess.run([str(zipalign_bin), "-c", "-p", "4", str(svc_copy)], check=True)
            svc_owners = (
                gai.SYSCONFIG_OWNER,
                ui_haptics.OWNER_VIB_WRAPPER,
                ui_haptics.OWNER_VIB_CONTROLLER,
                ui_haptics.OWNER_VIB_SETTINGS,
            )
            svc_map = _find_dex_for_owners(svc_copy, svc_owners)
            svc_bak = local / "svc_bak"
            _baksmali_entries(svc_copy, set(svc_map.keys()), svc_bak)
            owner_to_entry = {own: ent for ent, owns in svc_map.items() for own in owns}
            sysconf_txt = (svc_bak / owner_to_entry[gai.SYSCONFIG_OWNER] / (gai.SYSCONFIG_OWNER[1:-1] + ".smali")).read_text(encoding="utf-8")
            assert gai.patch_system_config_smali(sysconf_txt)[1] is False
            vib_wrap_txt = (svc_bak / owner_to_entry[ui_haptics.OWNER_VIB_WRAPPER] / (ui_haptics.OWNER_VIB_WRAPPER[1:-1] + ".smali")).read_text(encoding="utf-8")
            assert ui_haptics.patch_vibrator_native_wrapper_smali(vib_wrap_txt)[1] is False
            vib_ctrl_txt = (svc_bak / owner_to_entry[ui_haptics.OWNER_VIB_CONTROLLER] / (ui_haptics.OWNER_VIB_CONTROLLER[1:-1] + ".smali")).read_text(encoding="utf-8")
            assert ui_haptics.patch_vibrator_controller_soft_amplitude_smali(vib_ctrl_txt)[1] is False
            vib_set_txt = (svc_bak / owner_to_entry[ui_haptics.OWNER_VIB_SETTINGS] / (ui_haptics.OWNER_VIB_SETTINGS[1:-1] + ".smali")).read_text(encoding="utf-8")
            assert ui_haptics.patch_vibration_settings_smali(vib_set_txt)[1] is False

            # libstagefright.so video pause/resume patch
            stf_src = sys10 / video_pause.LIB_STAGEFRIGHT_REL
            assert stf_src.is_file()
            assert stat.S_IMODE(stf_src.stat().st_mode) == 0o644
            assert os.getxattr(stf_src, "security.selinux") == b"u:object_r:system_lib_file:s0\x00"
            stf_copy = local / "libstagefright.so"
            stf_copy.write_bytes(stf_src.read_bytes())
            stf_report = video_pause.apply_to_so(stf_copy, verify_asm=True, dry_run=True)
            assert stf_report["status"] == "patched", f"{model} libstagefright status: {stf_report}"

            # S10UiR10Overlay RRO & allowlist
            rro_src = sys10 / ui_haptics.OVERLAY_APK_REL
            assert rro_src.is_file()
            assert stat.S_IMODE(rro_src.stat().st_mode) == 0o644
            assert os.getxattr(rro_src, "security.selinux") == b"u:object_r:system_file:s0\x00"
            rro_copy = local / "S10UiR10Overlay.apk"
            rro_copy.write_bytes(rro_src.read_bytes())
            subprocess.run([str(zipalign_bin), "-c", "-p", "4", str(rro_copy)], check=True)
            subprocess.run([apksigner_cmd, "verify", str(rro_copy)], check=True, capture_output=True)

            # SystemUI.apk OEM sig, no oat, cutout top margin & S10 insets
            assert not (sys10 / ui_haptics.SYSTEMUI_OAT_REL).exists()
            sysui9 = (sys9 / ui_haptics.SYSTEMUI_REL).read_bytes()
            sysui10 = (sys10 / ui_haptics.SYSTEMUI_REL).read_bytes()
            sb_ui9 = signing_block(sysui9)
            sb_ui10 = signing_block(sysui10)
            assert sb_ui9 and sb_ui9 == sb_ui10, f"{model} SystemUI OEM signing block mismatch"
            sysui_copy = local / "SystemUI.apk"
            sysui_copy.write_bytes(sysui10)
            subprocess.run([str(zipalign_bin), "-c", "-p", "4", str(sysui_copy)], check=True)
            ui_map = _find_dex_for_owners(sysui_copy, (ui_haptics.OWNER_NO_CUTOUT,))
            ui_bak = local / "ui_bak"
            _baksmali_entries(sysui_copy, set(ui_map.keys()), ui_bak)
            ui_ent = next(iter(ui_map.keys()))
            nc_txt = (ui_bak / ui_ent / (ui_haptics.OWNER_NO_CUTOUT[1:-1] + ".smali")).read_text(encoding="utf-8")
            assert ui_haptics.patch_no_cutout_camera_top_margin_smali(nc_txt)[1] is False
            assert "S10IndicatorInsets" in nc_txt or "calculateRightPadding()I" in nc_txt

            # SecSettings.apk OEM sig, ArtisanControl, DeviceInfoHeader
            sec9_copy = local / "SecSettings_r9.apk"
            sec10_copy = local / "SecSettings_r10.apk"
            sec9_copy.write_bytes((sys9 / "priv-app/SecSettings/SecSettings.apk").read_bytes())
            sec10_copy.write_bytes((sys10 / "priv-app/SecSettings/SecSettings.apk").read_bytes())
            sb9 = signing_block(sec9_copy.read_bytes())
            sb10 = signing_block(sec10_copy.read_bytes())
            assert sb9 and sb9 == sb10, f"{model} SecSettings OEM signing block mismatch"
            assert not (sys10 / "priv-app/SecSettings/oat").exists()
            subprocess.run([str(zipalign_bin), "-c", "-p", "4", str(sec10_copy)], check=True)
            with zipfile.ZipFile(sec10_copy) as zf:
                feats = json.loads(zf.read("assets/artisan/features.json").decode("utf-8"))
                assert len(feats) == 83
                assert all(f.get("key") != "persist.sys.yurom.galaxy_ai_profile" for f in feats)
                assert all(f.get("label_pl") for f in feats)
                assert "Lcom/android/settings/artisan/ArtisanI18n;" in dex_classes(zf.read("classes5.dex"))
            sec_map = _find_dex_for_owners(
                sec10_copy,
                (ui_haptics.OWNER_DEVICE_INFO_HEADER, ui_haptics.OWNER_SEC_DEVICE_INFO_UTILS),
            )
            sec_bak = local / "sec_bak"
            _baksmali_entries(sec10_copy, set(sec_map.keys()), sec_bak)
            sec_owner_to_ent = {own: ent for ent, owns in sec_map.items() for own in owns}
            dih_txt = (
                sec_bak
                / sec_owner_to_ent[ui_haptics.OWNER_DEVICE_INFO_HEADER]
                / (ui_haptics.OWNER_DEVICE_INFO_HEADER[1:-1] + ".smali")
            ).read_text(encoding="utf-8")
            assert ui_haptics.patch_device_info_header_smali(dih_txt)[1] is False
            sdiu_txt = (
                sec_bak
                / sec_owner_to_ent[ui_haptics.OWNER_SEC_DEVICE_INFO_UTILS]
                / (ui_haptics.OWNER_SEC_DEVICE_INFO_UTILS[1:-1] + ".smali")
            ).read_text(encoding="utf-8")
            assert ui_haptics.patch_sec_device_info_utils_smali(sdiu_txt)[1] is False

            # YuROMUpdater.apk
            upd_copy = local / "YuROMUpdater.apk"
            upd_copy.write_bytes((sys10 / "priv-app/YuROMUpdater/YuROMUpdater.apk").read_bytes())
            assert sha256_file(upd_copy) == EXPECTED_UPDATER_SHA
            assert sha256_file(updater_apk) == EXPECTED_UPDATER_SHA
            assert not (sys10 / "priv-app/YuROMUpdater/oat").exists()
            badging = subprocess.check_output([aapt2_cmd, "dump", "badging", str(upd_copy)], text=True)
            assert "locales: '--_--' 'pl' 'tr'" in badging

            # 5 Galaxy AI priv-apps + allowlist
            preload_xml = ET.parse(sys10 / "etc/sysconfig/allowed-system-preload-apps.xml").getroot()
            allowed_pkgs = {el.attrib.get("package") for el in preload_xml.findall("allowed-system-preload")}
            assert ui_haptics.OVERLAY_PACKAGE in allowed_pkgs, f"{model} missing overlay allowlist entry"
            allow = r8_apps.parse_privapp_allowlist(sys10 / "etc/permissions")
            fw_res = local / "framework-res.apk"
            fw_res.write_bytes((sys10 / "framework/framework-res.apk").read_bytes())
            priv_perms = r8_apps.load_framework_privileged_permissions(fw_res, aapt2_cmd)

            for key, rel, perms_rel, min_arm64_libs in (
                ("SCPMClient", "priv-app/SCPMClient/SCPMClient.apk", "etc/permissions/privapp-permissions-com.samsung.android.scpm.xml", 0),
                ("SamsungCoreServices", "priv-app/SamsungCoreServices/SamsungCoreServices.apk", "etc/permissions/privapp-permissions-com.samsung.android.scs.xml", 0),
                ("PhotoEditor_Full", "priv-app/PhotoEditor_Full/PhotoEditor_Full.apk", "etc/permissions/privapp-permissions-com.sec.android.mimage.photoretouching.xml", 69),
                ("VisualCloudCore", "priv-app/VisualCloudCore/VisualCloudCore.apk", "etc/permissions/privapp-permissions-com.samsung.android.visual.cloudcore.xml", 4),
                ("SketchBook", "priv-app/SketchBook/SketchBook.apk", "etc/permissions/privapp-permissions-com.samsung.android.app.sketchbook.xml", 40),
            ):
                p = sys10 / rel
                assert p.is_file(), f"{model} missing {rel}"
                assert stat.S_IMODE(p.stat().st_mode) == 0o644
                assert os.getxattr(p, "security.selinux") == b"u:object_r:system_file:s0\x00"
                assert not (p.parent / "oat").exists()
                apk_copy = local / f"{key}.apk"
                apk_copy.write_bytes(p.read_bytes())
                assert sha256_file(apk_copy) == ai_manifest["apks"][key]["sha256"]
                r8_apps.verify_apk_signature(apk_copy, {r8_apps.SAMSUNG_PLATFORM_CERT_SHA256}, apksigner_cmd)
                ET.parse(sys10 / perms_rel)
                pkg = ai_manifest["apks"][key]["package"]
                assert pkg in allowed_pkgs, f"{pkg} not in allowed-system-preload-apps.xml"
                meta = r8_apps.parse_aapt2_metadata(apk_copy, aapt2_cmd)
                missing_priv = [perm for perm in meta["requested_permissions"] if perm in priv_perms and perm not in allow.get(pkg, set())]
                assert not missing_priv, f"{model} {pkg} missing privapp perms: {missing_priv}"
                arm64_dir = p.parent / "lib/arm64"
                if min_arm64_libs > 0:
                    assert arm64_dir.is_dir() and stat.S_IMODE(arm64_dir.stat().st_mode) == 0o755
                    assert os.getxattr(arm64_dir, "security.selinux") == b"u:object_r:system_file:s0\x00"
                    so_files = sorted(arm64_dir.glob("*.so"))
                    assert len(so_files) >= min_arm64_libs, f"{key}: {len(so_files)} < {min_arm64_libs}"
                    for so in so_files:
                        assert stat.S_IMODE(so.stat().st_mode) == 0o644
                        assert os.getxattr(so, "security.selinux") == b"u:object_r:system_file:s0\x00"
                    if key in ("PhotoEditor_Full", "SketchBook", "VisualCloudCore"):
                        pet_so = arm64_dir / gai.PET_DETECTOR_LIB_NAME
                        assert pet_so.is_file()
                        with zipfile.ZipFile(apk_copy) as apz:
                            raw_pet = apz.read(f"lib/arm64-v8a/{gai.PET_DETECTOR_LIB_NAME}")
                        expected_patched = gai.patch_pet_detector_so(raw_pet)
                        assert expected_patched != raw_pet
                        assert sha256_file(pet_so) == hashlib.sha256(expected_patched).hexdigest()

            return {
                "secilc_n_rc": 0,
                "baseline_neverallow_count": len(na_r9),
                "strict_new_neverallow_count": 0,
                "faced_neverallow_count": 0,
            }
        finally:
            subprocess.run(["sync"], check=False)
            subprocess.run(["umount", "-l", str(mnt_r10)], check=False)
            subprocess.run(["umount", "-l", str(mnt_r9)], check=False)
            subprocess.run(["umount", "-l", str(mnt_ven)], check=False)


def _resolve_base_partitions(
    *,
    model: str,
    base_release_dir: Path,
    base_parts_dir: Path | None,
    tmp_dir: Path,
) -> dict[str, Path]:
    """Use pre-extracted dtb/dtbo/vbmeta if provided & SHA-verified, else extract from R9 multipart release."""
    r9_spec = upgrade_sources.R37_R9_IMAGES[model]
    for candidate_root in (base_parts_dir, base_release_dir):
        if candidate_root is None:
            continue
        model_dir = candidate_root / model
        if all((model_dir / f"{part}.img").is_file() for part in ("dtb", "dtbo", "vbmeta")):
            resolved: dict[str, Path] = {}
            for part in ("dtb", "dtbo", "vbmeta"):
                p = model_dir / f"{part}.img"
                exp_bytes, exp_sha = r9_spec[part]
                if p.stat().st_size != exp_bytes or sha256_file(p) != exp_sha:
                    raise RuntimeError(f"Pre-extracted {model} {part}.img failed size/SHA check: {p}")
                resolved[part] = p
            return resolved
    return mp.extract_base_partitions_from_release(base_release_dir, model, tmp_dir)


def build_model(
    *,
    model: str,
    r9_images_dir: Path,
    base_release_dir: Path,
    base_parts_dir: Path | None = None,
    updater_apk: Path,
    ai_inputs: Path,
    work_root: Path,
    stage_root: Path,
    build_date_utc: int,
) -> dict:
    print(f"\n==================== ASSEMBLING R37 r10 {model} ====================", flush=True)
    r9_spec = upgrade_sources.R37_R9_IMAGES[model]
    work_dir = work_root / model
    if work_dir.exists():
        shutil.rmtree(work_dir)
    r9_base_dir = work_dir / "r9-base"
    orig_sys = work_dir / "sys-ro"
    upper_sys = work_dir / "sys-upper"
    ov_work = work_dir / "sys-ovwork"
    tree_dir = work_dir / "tree"
    vendor_dir = work_dir / "vendor"
    for d in (r9_base_dir, orig_sys, upper_sys, ov_work, tree_dir):
        d.mkdir(parents=True)

    images_dir = stage_root / "images" / model
    release_dir = stage_root / "release" / model
    images_dir.mkdir(parents=True, exist_ok=True)
    if release_dir.exists():
        shutil.rmtree(release_dir)

    r9_sys = copy_verified_r9_image(
        r9_images_dir / model / "system.img",
        r9_base_dir / "system.img",
        *r9_spec["system"],
    )
    r9_ven = copy_verified_r9_image(
        r9_images_dir / model / "vendor.img",
        r9_base_dir / "vendor.img",
        *r9_spec["vendor"],
    )
    std_boot_path = extract_boot_from_r9_ksu(base_release_dir, model, "std", r9_base_dir / f"{model}-std-boot.img")

    print(f"[{model}] 1/5 Mounting RO R9 system.img + extracting RO vendor.img for audit...", flush=True)
    ven_lbl = r7_rel.extract_ro_image(r9_ven, "ext4", vendor_dir)
    assert ven_lbl == "u:object_r:vendor_file:s0", f"{model} vendor root label: {ven_lbl}"

    sys_mounted = False
    ov_mounted = False
    local_sys_img = work_dir / "r10-system.img"
    dst_sys = images_dir / "system.img"
    dst_ven = images_dir / "vendor.img"
    try:
        subprocess.run(["mount", "-t", "erofs", "-o", "loop,ro", str(r9_sys), str(orig_sys)], check=True)
        sys_mounted = True
        orig_root_lbl = os.getxattr(orig_sys, "security.selinux")
        assert orig_root_lbl == b"u:object_r:rootfs:s0\x00", f"{model} root label: {orig_root_lbl!r}"
        subprocess.run(
            [
                "mount",
                "-t",
                "overlay",
                "overlay",
                "-o",
                f"lowerdir={orig_sys},upperdir={upper_sys},workdir={ov_work},index=off,metacopy=off",
                str(tree_dir),
            ],
            check=True,
        )
        ov_mounted = True
        system_dir = tree_dir / "system"

        print(f"[{model}] 2/5 Applying R37 r10 patches cleanly...", flush=True)
        gai.configure(ROOT, system_dir, inputs_dir=ai_inputs, install_apks=True)
        video_pause.configure(ROOT, system_dir)
        ui_haptics.configure(ROOT, system_dir, vendor=vendor_dir, model=model)
        yurom_updater.stamp_yurom_identity(
            system_dir,
            model=model,
            version=VERSION,
            revision=REVISION,
            version_code=VERSION_CODE,
            release_id=RELEASE_ID,
            build_date_utc=build_date_utc,
        )
        for oat_rel in (
            "priv-app/YuROMUpdater/oat",
            "priv-app/SecSettings/oat",
            "system_ext/priv-app/SystemUI/oat",
        ):
            oat_p = system_dir / oat_rel
            if oat_p.exists():
                shutil.rmtree(oat_p)

        img_maker.check_no_forbidden_vendor_adb_files(vendor_dir)
        for forbidden in (tree_dir / "adb_keys", tree_dir / "system/etc/security/adb_keys"):
            assert not forbidden.exists() and not forbidden.is_symlink()
        os.setxattr(tree_dir, "security.selinux", orig_root_lbl)
        subprocess.run(["sync"], check=True)

        print(f"[{model}] 3/5 Packing EROFS system.img (-z lz4hc,9) & staging outputs...", flush=True)
        packed_sys = pack_erofs_lz4hc9(tree_dir, local_sys_img, model)
        _stage_file_atomic(local_sys_img, dst_sys, mode=0o644)
        assert dst_sys.stat().st_size == packed_sys["bytes"]
        assert sha256_file(dst_sys) == packed_sys["sha256"]
        local_sys_img.unlink(missing_ok=True)
    finally:
        subprocess.run(["sync"], check=False)
        if ov_mounted:
            subprocess.run(["umount", "-l", str(tree_dir)], check=False)
        if sys_mounted:
            subprocess.run(["umount", "-l", str(orig_sys)], check=False)

    _stage_file_atomic(r9_ven, dst_ven, mode=0o644)
    assert dst_ven.stat().st_size == r9_spec["vendor"][0]
    assert sha256_file(dst_ven) == r9_spec["vendor"][1]
    subprocess.run(["e2fsck", "-fn", str(dst_ven)], check=True, stdout=subprocess.DEVNULL)
    mp.assert_clean_vendor_image(dst_ven)
    ven_free = r7_rel.measure_ext4_free(dst_ven)
    packed_ven = {
        "bytes": dst_ven.stat().st_size,
        "sha256": r9_spec["vendor"][1],
        **ven_free,
    }

    print(
        f"[{model}] Packed system: {packed_sys['bytes']} B ({packed_sys['free_mib']} MiB free, sha256={packed_sys['sha256'][:12]}...) | "
        f"vendor: {packed_ven['free_mib']} MiB free ({packed_ven['free_inodes']} inodes)",
        flush=True,
    )

    print(f"[{model}] 4/5 Auditing mounted R10 system.img + R9 vendor.img...", flush=True)
    se = audit_packed_model(
        model=model,
        r9_sys_img=r9_sys,
        r10_sys_img=dst_sys,
        ven_img=dst_ven,
        ai_inputs=ai_inputs,
        updater_apk=updater_apk,
    )
    print(
        f"[{model}] Audit PASS: secilc -N rc=0, baseline_na={se['baseline_neverallow_count']}, new_na=0",
        flush=True,
    )

    print(f"[{model}] 5/5 Packaging classic non-ZIP64 UNIFIED=1 6-part release...", flush=True)
    with tempfile.TemporaryDirectory(prefix=f"yurom-r10-base-{model}-") as td:
        base_parts = _resolve_base_partitions(
            model=model,
            base_release_dir=base_release_dir,
            base_parts_dir=base_parts_dir,
            tmp_dir=Path(td),
        )
        all_images = {
            "system": dst_sys,
            "vendor": dst_ven,
            "boot": std_boot_path,
            "dtb": base_parts["dtb"],
            "dtbo": base_parts["dtbo"],
            "vbmeta": base_parts["vbmeta"],
        }
        pkg = mp.package_multipart_release(
            model=model,
            images=all_images,
            out_dir=release_dir,
            version=VERSION,
            revision=REVISION,
            unified=True,
            upgrade_sources="all",
            include_allowed_boots=True,
            physical_verified=(model == "SM-G973F"),
        )
    assert "v35-r37-r9" in pkg["upgrade_sources"], f"{model} missing v35-r37-r9 upgrade source: {pkg['upgrade_sources']}"
    subprocess.run(["sha256sum", "-c", "SHA256SUMS.txt"], cwd=release_dir, check=True, capture_output=True)

    shutil.rmtree(work_dir, ignore_errors=True)
    return {
        "model": model,
        "packed": {
            "system_bytes": packed_sys["bytes"],
            "system_free_bytes": packed_sys["free_bytes"],
            "system_free_mib": packed_sys["free_mib"],
            "system_sha256": packed_sys["sha256"],
            "vendor_bytes": packed_ven["bytes"],
            "vendor_free_bytes": packed_ven["free_bytes"],
            "vendor_free_mib": packed_ven["free_mib"],
            "vendor_free_inodes": packed_ven["free_inodes"],
            "vendor_sha256": packed_ven["sha256"],
        },
        "sepolicy": se,
        "installer": pkg["installer"],
        "parts_count": len(pkg["parts"]),
        "upgrade_sources": pkg["upgrade_sources"],
    }


def build_ksun_zips_from_packed_vendors(
    *,
    stage_root: Path,
    base_release_dir: Path,
) -> tuple[Path, list[str]]:
    release_root = stage_root / "release"
    ksu_dst = release_root / "Optional KernelSU Next 3.4.2"
    if ksu_dst.exists():
        shutil.rmtree(ksu_dst)
    ksu_dst.mkdir(parents=True)

    source_zip = base_release_dir / "Optional KernelSU Next 3.4.2/YuROM_Ultra_R37_r9_KernelSU-Next-3.4.2_Source.zip"
    if not source_zip.is_file():
        raise FileNotFoundError(f"Missing R9 KernelSU-Next source archive: {source_zip}")

    ksun_script = ROOT / "scripts/build_s10_ksun_zip.py"
    generated: list[str] = []
    with tempfile.TemporaryDirectory(prefix="yurom-r10-ksu-boots-") as td:
        boots_tmp = Path(td)
        for model in ALL_MODELS:
            vendor_img = stage_root / "images" / model / "vendor.img"
            if not vendor_img.is_file():
                raise FileNotFoundError(f"Missing vendor.img for {model}: {vendor_img}")
            ksun_boot = extract_boot_from_r9_ksu(base_release_dir, model, "ksun", boots_tmp / f"{model}-ksun-boot.img")
            std_boot = extract_boot_from_r9_ksu(base_release_dir, model, "std", boots_tmp / f"{model}-std-boot.img")
            apply_name = f"YuROM_Ultra_V35_R37_r10_{model}_KernelSU-Next-3.4.2_Apply.zip"
            revert_name = f"YuROM_Ultra_V35_R37_r10_{model}_KernelSU-Next_Revert_CleanBoot.zip"
            for mode, boot_path, out_name in (
                ("apply", ksun_boot, apply_name),
                ("revert", std_boot, revert_name),
            ):
                out_zip = ksu_dst / out_name
                subprocess.run(
                    [
                        sys.executable,
                        str(ksun_script),
                        "--model",
                        model,
                        "--mode",
                        mode,
                        "--boot",
                        str(boot_path),
                        "--vendor",
                        str(vendor_img),
                        "--output",
                        str(out_zip),
                        "--version",
                        RELEASE_ID,
                    ],
                    check=True,
                )
                generated.append(out_name)

    r10_source_name = "YuROM_Ultra_R37_r10_KernelSU-Next-3.4.2_Source.zip"
    shutil.copy2(source_zip, ksu_dst / r10_source_name)
    src_sha = sha256_file(ksu_dst / r10_source_name)
    (ksu_dst / f"{r10_source_name}.sha256").write_text(
        f"{src_sha}  {r10_source_name}\n", encoding="utf-8", newline="\n"
    )
    generated.append(r10_source_name)

    ksu_install_md = (
        "# YuROM Ultra V35 R37 r10 — Optional KernelSU-Next 3.4.2 Installation\n\n"
        "## Important: Do NOT Flash Raw `boot.img` in Official TWRP\n\n"
        "Official S10 TWRP `3.7.0_9-1` automatically runs `/sbin/nuker.sh` 5 seconds after USB init, "
        "which strips `fileencryption=aes-256-xts:aes-256-cts:v2` and SELinux labels from `/vendor/etc/fstab.exynos9820` "
        "(causing a bootloop unless Format Data is run when only a raw `boot.img` is flashed).\n\n"
        "## Safe Installation (No Format Data Required)\n\n"
        "Use the matching model's **self-healing Apply ZIP** (`*_R37_r10_<MODEL>_KernelSU-Next-3.4.2_Apply.zip`):\n"
        "1. Flash via **YuROM Updater** (1-tap rootless `/cache/recovery/yurom_ota`) OR manually in TWRP from microSD / USB-OTG / `/data/yurom_ota`.\n"
        "2. The installer kills `/sbin/nuker.sh`, verifies `/vendor` read-only first (zero writes if clean), "
        "automatically repairs any `nuker.sh` damage to `/vendor/etc/fstab.exynos9820`, VINTF manifests, init RCs, `vaultkeeperd`, and SELinux labels using the R37 r10 `/vendor` baselines, "
        "and flashes the verified KernelSU-Next 3.4.2 boot image (with `close_range` backport + `enforcing=1`) with full SHA-256 readback.\n"
        "3. Reboot System. Userdata (`/data`) is never touched.\n\n"
        "## Reverting to Clean Root-Free Standard Boot\n\n"
        "Flash the matching model's `*_R37_r10_<MODEL>_KernelSU-Next_Revert_CleanBoot.zip` the same way.\n"
    )
    mp.assert_clean_metadata_text(ksu_install_md, "KernelSU_R37_r10_INSTALLATION.md")
    (ksu_dst / "KernelSU_R37_r10_INSTALLATION.md").write_text(ksu_install_md, encoding="utf-8", newline="\n")

    ksu_sum_files = sorted(f.name for f in ksu_dst.iterdir() if f.is_file() and f.name != "SHA256SUMS.txt")
    (ksu_dst / "SHA256SUMS.txt").write_text(
        "".join(f"{sha256_file(ksu_dst / fn)}  {fn}\n" for fn in ksu_sum_files),
        encoding="utf-8",
        newline="\n",
    )
    subprocess.run(["sha256sum", "-c", "SHA256SUMS.txt"], cwd=ksu_dst, check=True, capture_output=True)
    return ksu_dst, generated


def stage_extras_and_manifest(
    *,
    stage_root: Path,
    base_release_dir: Path,
    updater_apk: Path,
    model_summaries: dict[str, dict],
    build_date_utc: int,
) -> dict:
    release_root = stage_root / "release"
    _, copied_ksu = build_ksun_zips_from_packed_vendors(
        stage_root=stage_root,
        base_release_dir=base_release_dir,
    )

    apk_dst = release_root / "YuROM_Updater_v1.0.0.apk"
    shutil.copy2(updater_apk, apk_dst)
    apk_sha = sha256_file(apk_dst)
    assert apk_sha == EXPECTED_UPDATER_SHA
    (release_root / "YuROM_Updater_v1.0.0.apk.sha256").write_text(
        f"{apk_sha}  YuROM_Updater_v1.0.0.apk\n", encoding="utf-8", newline="\n"
    )

    changelog_en = (
        "- Photo Assist AI Eraser: bundled CPU `ailasso.info` and TFLite v3 `ailasso.tflite` from the ROM's matting model and patched `lib64/libsrib_CNNInterface.camera.samsung.so` SNAP OpenV5->OpenV3 vtable compatibility so AI Eraser runs on S10 SNAP HIDL\n"
        "- Photo Assist Create Save/Keep Editing Fix: fixed the `PhotoRemasterServiceClient` and `ProgressUpdateClient` `bindService()` deadlock in `framework.jar` that froze Save as copy and Keep editing\n"
        "- Language Packs & Galaxy S26 (`essi`) Hooks: added freestanding 78-export `lib64/libenn_user_lib.so` plus `services.jar` `SystemConfig` loading to resolve Galaxy Store `-9` (`INSTALL_FAILED_MISSING_SHARED_LIBRARY`), and updated `GalaxyAiHooks` to `essi` while excluding Settings, Camera, SystemUI, Updater, and GMS\n"
        "- Camera Video Pause/Resume Fix: patched `lib64/libstagefright.so` to pass `-1LL` across video recording pauses, keeping video timestamps continuous after resume (with zero `/vendor` modifications)\n"
        "- Per-Model Cutout & Status Bar Alignment: added priority-100 static `S10UiR10Overlay` (`beyond0lte`/`beyond1lte`/`beyond2lte` `dp` cutout paths and `status_bar_scale_garden_fixed_ratio=0`) plus `SystemUI` `IndicatorGardenAlgorithmNoCutout` camera top margin alignment\n"
        "- Softer Exynos Linear Haptics: switched off DC-motor fallback, unstubbed `VibratorController$NativeWrapper` linear HAL methods, softened `setAmplitude` and haptic magnitude curves, and exposed all vibration intensity sliders in Settings\n"
        "- About Phone Polish & S10e Hardware Accuracy: restored per-model brand names (`Galaxy S10e`/`Galaxy S10`/`Galaxy S10+` including dirty upgrades via `SecDeviceInfoUtils`) and `320x320` offline device artwork (`SM-G970F` physically lacks rear HRM/SpO2 sensor hardware, so none is spoofed)\n"
        "- No-Format Dirty Upgrade: supported directly from `v35-beta` and `R37 r1–r9`, preserving `/vendor`, KernelSU-Next 3.4.2 boot compatibility, `/data` FBE v2, and installed apps"
    )
    changelog_tr = (
        "- Photo Assist AI Silgisi: Exynos 9820 uzerinde AI silgisinin calismasi icin CPU `ailasso.info` / TFLite v3 `ailasso.tflite` modeli eklendi ve `lib64/libsrib_CNNInterface.camera.samsung.so` S10 SNAP HIDL v3 uyumlulugu duzeltildi\n"
        "- Photo Assist Olustur Kaydet / Duzenlemeyi Surdur Donma Duzeltmesi: `framework.jar` icindeki `PhotoRemasterServiceClient` ve `ProgressUpdateClient` `bindService()` kilitlenmesi giderildi\n"
        "- Dil Paketleri `-9` ve Galaxy S26 (`essi`) Kancalari: Galaxy Store `-9` (`INSTALL_FAILED_MISSING_SHARED_LIBRARY`) hatasini cozmek icin `lib64/libenn_user_lib.so` ve `services.jar` `SystemConfig` yuklemesi eklendi; `GalaxyAiHooks` `essi` kimligine guncellendi\n"
        "- Kamera Video Duraklatma / Devam Etme Duzeltmesi: `/vendor` degisikligi olmadan `lib64/libstagefright.so` uzerinden video zaman damgasi surekliligi saglandi\n"
        "- Modele Ozel Kesik ve Durum Cubugu Hizasi: statik `S10UiR10Overlay` (`priority=100`) ve `SystemUI` ust bosluk duzeltmesiyle `beyond0lte`/`beyond1lte`/`beyond2lte` pil ve simge hizasi duzeltildi\n"
        "- Daha Yumusak Dogrusal Titresim: DC motor bayragi kapatildi, `VibrationSettings` / `VibratorController` yumusatildi ve Ayarlar'daki titresim yogunlugu surguleri acildi\n"
        "- Telefon Hakkinda Gorseli ve S10e Donanim Gercegi: modele ozel urun adlari (`Galaxy S10e`/`Galaxy S10`/`Galaxy S10+`, eski surumden guncelleme dahil) ve `320x320` cihaz gorselleri eklendi (`SM-G970F` S10e cihazinda fiziksel arka HRM/SpO2 sensoru bulunmaz)\n"
        "- Veri Silmeden Guncelleme: `v35-beta` ve `R37 r1–r9` surumlerinden `/data` FBE v2 ve uygulamalar korunarak dogrudan guncelleme destegi"
    )

    compat_sources = tuple(upgrade_sources.SOURCES.keys())
    assert "v35-r37-r9" in compat_sources
    devices_releases = {}
    for model in ALL_MODELS:
        pkg_json = release_root / model / "PACKAGE.json"
        m, rel = ota_manifest.build_release_from_package_json(
            pkg_json,
            release_id=RELEASE_ID,
            version_code=VERSION_CODE,
            channel="stable",
            build_date_utc=build_date_utc,
            security_patch="2026-08-05",
            min_installed_versions=compat_sources,
            compatible_upgrade_sources=compat_sources,
            url_templates=(f"https://github.com/yuefdev/YuROM-Ultra/releases/download/{RELEASE_ID}/{{name}}",),
            changelog_en=changelog_en,
            changelog_tr=changelog_tr,
        )
        devices_releases[m] = [rel]

    manifest_doc = ota_manifest.assemble_manifest(devices_releases, generated_utc=build_date_utc)
    manifest_path = release_root / "yurom-ota-manifest.json"
    m_sha, _ = ota_manifest.write_manifest(manifest_doc, manifest_path)

    budget_rows = "\n".join(
        f"| `{m}` | {model_summaries[m]['packed']['system_bytes']:,} B ({model_summaries[m]['packed']['system_free_mib']} MiB free) "
        f"| {model_summaries[m]['packed']['vendor_free_mib']} MiB free ({model_summaries[m]['packed']['vendor_free_inodes']} inodes) |"
        for m in ALL_MODELS
    )
    release_notes = (
        "# YuROM Ultra V35 R37 r10 — Release Notes\n\n"
        "## Highlights\n\n"
        + changelog_en
        + "\n\n## Validation Status & Notes\n\n"
        "- **Validation status**: All 3 models (`SM-G970F`, `SM-G973F`, `SM-G975F`) passed full host verification "
        "(EROFS `fsck.erofs --extract` + kernel-4.14 `dump.erofs`, EXT4 `e2fsck -fn`, combined `secilc -N` with 0 new neverallows, "
        "6-partition multipart readback, `libstagefright.so` disassembly check, `zipalign` / `apksigner` / `privapp-permissions`, "
        "`S10UiR10Overlay` + `SystemUI` + `services.jar` + `SecSettings` OEM certificate retention checks). "
        "`SM-G973F` was physically flashed and live-verified on device across all 7 R10 fixes; "
        "`SM-G970F` and `SM-G975F` remain host-verified and await physical device testing.\n"
        "- **S10e (`SM-G970F`) hardware note**: Galaxy S10e physically lacks the rear optical HRM/SpO2 sensor present on `SM-G973F` and `SM-G975F`, so no HRM/SpO2 software spoofing is included.\n"
        "- **Partition continuity**: `/vendor`, standard and KernelSU-Next 3.4.2 boot images (`close_range()` backport + `enforcing=1`), `dtb`, `dtbo`, and `vbmeta` carry over byte-for-byte from `R37 r9`.\n"
        "- **KernelSU-Next 3.4.2**: Shipped as self-healing `Apply` and `Revert` TWRP/OTA ZIPs under `Optional KernelSU Next 3.4.2/`. Never flash raw `boot.img` via official TWRP.\n\n"
        "## Partition Free Space Budgets (Stock Exynos S10 Layout, No Repartition)\n\n"
        "| Model | `system.img` (EROFS `-z lz4hc,9`, cap 5,976,883,200 B) | `vendor.img` (EXT4, 1,153,433,600 B) |\n"
        "| --- | --- | --- |\n"
        + budget_rows
        + "\n"
    )
    install_top = (
        "# YuROM Ultra V35 R37 r10 — Installation & No-Format Upgrade Guide\n\n"
        "- **No-Format Dirty Upgrade (from v35-beta or R37 r1–r9)**:\n"
        "  1. Copy your model's `_r10_INSTALLER.zip` and all 6 `_r10_DATA_Xof6.zip` files into `/data/yurom_ota`, microSD, or USB-OTG (never `/sdcard`, which TWRP 3.7.0_9-1 cannot decrypt under FBE v2).\n"
        "  2. Flash `INSTALLER.zip` in TWRP (or use `YuROM Updater`). Userdata, apps, accounts, and FBE v2 stay intact.\n"
        "- **Clean Install**: Format Data in TWRP first if coming from stock or another ROM, mount `/data`, then flash `INSTALLER.zip`.\n"
        "- **Optional Root**: Flash the matching `Optional KernelSU Next 3.4.2/*_R37_r10_<MODEL>_KernelSU-Next-3.4.2_Apply.zip` (never raw `boot.img`).\n"
    )
    mp.assert_clean_metadata_text(release_notes, "RELEASE_NOTES.md")
    mp.assert_clean_metadata_text(install_top, "INSTALLATION_R37_r10.md")
    mp.assert_clean_metadata_text(manifest_path.read_text(encoding="utf-8"), "yurom-ota-manifest.json")

    (release_root / "RELEASE_NOTES.md").write_text(release_notes, encoding="utf-8", newline="\n")
    (release_root / "INSTALLATION_R37_r10.md").write_text(install_top, encoding="utf-8", newline="\n")

    top_files = sorted(
        f.relative_to(release_root).as_posix()
        for f in release_root.rglob("*")
        if f.is_file() and f.name != "SHA256SUMS.txt" and not f.name.endswith(".sha256")
    )
    (release_root / "SHA256SUMS.txt").write_text(
        "".join(f"{sha256_file(release_root / rel)}  {rel}\n" for rel in top_files),
        encoding="utf-8",
        newline="\n",
    )
    subprocess.run(["sha256sum", "-c", "SHA256SUMS.txt"], cwd=release_root, check=True, capture_output=True)

    return {
        "manifest_sha256": m_sha,
        "updater_apk_sha256": apk_sha,
        "ksu_files": copied_ksu,
        "top_sha256sums_count": len(top_files),
    }


def _load_verified_existing_models(stage_root: Path) -> dict[str, dict]:
    summary_path = stage_root / "r37-r10-build-summary.json"
    if not summary_path.is_file():
        return {}
    existing = json.loads(summary_path.read_text(encoding="utf-8"))
    verified: dict[str, dict] = {}
    for m, m_sum in existing.get("models", {}).items():
        if m not in ALL_MODELS:
            continue
        sys_p = stage_root / "images" / m / "system.img"
        ven_p = stage_root / "images" / m / "vendor.img"
        pkg_p = stage_root / "release" / m / "PACKAGE.json"
        packed = m_sum.get("packed", {})
        if not (sys_p.is_file() and ven_p.is_file() and pkg_p.is_file()):
            continue
        if sys_p.stat().st_size != packed.get("system_bytes") or sha256_file(sys_p) != packed.get("system_sha256"):
            continue
        if ven_p.stat().st_size != packed.get("vendor_bytes") or sha256_file(ven_p) != packed.get("vendor_sha256"):
            continue
        verified[m] = m_sum
    return verified


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--r9-images-dir", type=Path, default=DEFAULT_R9_IMAGES_DIR)
    parser.add_argument("--base-release-dir", type=Path, default=DEFAULT_BASE_RELEASE_DIR)
    parser.add_argument("--base-parts-dir", type=Path, default=DEFAULT_BASE_PARTS_DIR)
    parser.add_argument("--updater-apk", type=Path, default=DEFAULT_UPDATER_APK)
    parser.add_argument("--ai-inputs", type=Path, default=DEFAULT_AI_INPUTS)
    parser.add_argument("--work-root", type=Path, default=DEFAULT_WORK_ROOT)
    parser.add_argument("--stage-root", type=Path, default=DEFAULT_STAGE_ROOT)
    parser.add_argument("--models", nargs="+", choices=ALL_MODELS, default=list(ALL_MODELS))
    parser.add_argument("--finalize-extras", action="store_true")
    parser.add_argument("--build-date-utc", type=int, default=int(time.time()))
    args = parser.parse_args(argv)

    if os.geteuid() != 0:
        parser.error("Linux root is required for read-only loop mounts and xattr preservation")
    if args.stage_root.resolve().is_relative_to(ROOT.resolve()):
        parser.error("--stage-root must be outside the source checkout")
    if args.work_root.resolve().is_relative_to(ROOT.resolve()):
        parser.error("--work-root must be outside the source checkout")

    args.stage_root.mkdir(parents=True, exist_ok=True)
    model_summaries = _load_verified_existing_models(args.stage_root)
    for model in args.models:
        model_summaries[model] = build_model(
            model=model,
            r9_images_dir=args.r9_images_dir,
            base_release_dir=args.base_release_dir,
            base_parts_dir=args.base_parts_dir,
            updater_apk=args.updater_apk,
            ai_inputs=args.ai_inputs,
            work_root=args.work_root,
            stage_root=args.stage_root,
            build_date_utc=args.build_date_utc,
        )

    if args.work_root.exists() and not any(args.work_root.iterdir()):
        args.work_root.rmdir()

    ordered_summaries = {m: model_summaries[m] for m in ALL_MODELS if m in model_summaries}
    extras = {}
    if args.finalize_extras or set(ordered_summaries.keys()) == set(ALL_MODELS):
        if set(ordered_summaries.keys()) != set(ALL_MODELS):
            missing = sorted(set(ALL_MODELS) - set(ordered_summaries.keys()))
            raise RuntimeError(f"Cannot finalize extras before all 3 models are built; missing {missing}")
        extras = stage_extras_and_manifest(
            stage_root=args.stage_root,
            base_release_dir=args.base_release_dir,
            updater_apk=args.updater_apk,
            model_summaries=ordered_summaries,
            build_date_utc=args.build_date_utc,
        )

    summary = {
        "schema": 1,
        "version": VERSION,
        "revision": REVISION,
        "version_code": VERSION_CODE,
        "release_id": RELEASE_ID,
        "build_date_utc": args.build_date_utc,
        "models": ordered_summaries,
        "extras": extras,
    }
    summary_path = args.stage_root / "r37-r10-build-summary.json"
    summary_text = json.dumps(summary, indent=2) + "\n"
    mp.assert_clean_metadata_text(summary_text, "r37-r10-build-summary.json")
    summary_path.write_text(summary_text, encoding="utf-8", newline="\n")
    print("\nR37 r10 BUILD STAGE COMPLETED CLEANLY!", flush=True)
    print(summary_text, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
