#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Reproducible R37 r9 3-model ROM assembler, EROFS packer, mounted RO auditor, KSU-Next stager, and multipart release builder."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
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
import s10_pif_runtime as pif_rt
import s10_power_upsm as power_upsm
import s10_r8_apps as r8_apps
import s10_upgrade_sources as upgrade_sources
import s10_yurom_updater as yurom_updater

ROOT = Path(__file__).resolve().parents[1]
ALL_MODELS = ("SM-G970F", "SM-G973F", "SM-G975F")
VERSION = "v35-r37"
REVISION = "r9"
VERSION_CODE = 37009
RELEASE_ID = "v35-r37-r9"

ALLOWED_EROFS_FEATURES = {"sb_csum", "mtime", "xattr_filter", "compr_cfgs", "big_pcluster"}
EXPECTED_UPDATER_SHA = "95e68622968b7bb084de94131e76095660935a23698f94638e14ede7dcad6e8e"

DEFAULT_R8_IMAGES_DIR = Path("/mnt/c/yurom-r37-r8-release/images")
DEFAULT_R8_CACHE_DIR = Path("/var/tmp/yurom-r37-r8-cache")
DEFAULT_BASE_RELEASE_DIR = Path("/mnt/c/yurom-r37-r8-release/release")
DEFAULT_BOOTS_MANIFEST = Path("/var/tmp/yurom-r37-r8-kernel-build/boots-manifest.json")
DEFAULT_SOURCE_ZIP = Path(
    "/var/tmp/yurom-r37-r8-kernel-build/boots/YuROM_Ultra_R37_r8_KernelSU-Next-3.4.2_Source.zip"
)
DEFAULT_UPDATER_APK = Path("/var/tmp/yurom-r37-r9-build/YuROMUpdater.apk")
DEFAULT_AI_INPUTS = ROOT / "out/inputs/r37-r9-galaxy-ai"
DEFAULT_WORK_ROOT = Path("/var/tmp/yurom-r37-r9-work-all")
DEFAULT_STAGE_ROOT = Path("/var/tmp/yurom-r37-r9-release")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(4 * 1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def ensure_cached_r8_image(src: Path, dst: Path, expected_bytes: int, expected_sha: str) -> Path:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.is_file() and dst.stat().st_size == expected_bytes:
        actual = sha256_file(dst)
        if actual == expected_sha:
            print(f"  Using verified cached R8 {dst.name}: {dst} ({expected_bytes} B)", flush=True)
            return dst
        print(f"  Cached {dst} SHA mismatch ({actual[:12]}), re-copying...", flush=True)
        dst.unlink()
    if not src.is_file():
        raise FileNotFoundError(f"Missing R8 baseline image: {src}")
    tmp = dst.with_name(f".{dst.name}.tmp")
    tmp.unlink(missing_ok=True)
    print(f"  Caching {src} -> {dst}...", flush=True)
    shutil.copyfile(src, tmp)
    actual = sha256_file(tmp)
    if tmp.stat().st_size != expected_bytes or actual != expected_sha:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"R8 baseline mismatch for {src}: size={tmp.stat().st_size}, sha={actual}")
    os.chmod(tmp, 0o444)
    os.replace(tmp, dst)
    return dst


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
        "path": str(dst_img),
        "bytes": sys_bytes,
        "capacity": r7_rel.SYSTEM_CAP_BYTES,
        "free_bytes": free_bytes,
        "free_mib": free_mib,
        "sha256": sha256_file(dst_img),
        "compr_algs": algs,
        "features": sorted(feats),
    }


def audit_packed_model(
    *,
    model: str,
    r8_sys_img: Path,
    r9_sys_img: Path,
    ven_img: Path,
    ai_inputs: Path,
    updater_apk: Path,
) -> dict:
    """Mount R9 system.img + R8 baseline images RO and verify every invariant."""
    apksigner_cmd, aapt2_cmd = r8_apps.resolve_host_tools(ROOT)
    secilc = hw._secilc_tool(ROOT)
    ai_manifest = json.loads((ai_inputs / "input.json").read_text(encoding="utf-8"))

    with tempfile.TemporaryDirectory(prefix=f"audit-r9-{model}-") as td:
        t = Path(td)
        mnt_r9 = t / "r9_sys"
        mnt_r8 = t / "r8_sys"
        mnt_ven = t / "ven"
        local = t / "work"
        for d in (mnt_r9, mnt_r8, mnt_ven, local):
            d.mkdir()
        subprocess.run(["mount", "-t", "erofs", "-o", "loop,ro", str(r9_sys_img), str(mnt_r9)], check=True)
        subprocess.run(["mount", "-t", "erofs", "-o", "loop,ro", str(r8_sys_img), str(mnt_r8)], check=True)
        subprocess.run(["mount", "-t", "ext4", "-o", "loop,ro,noload", str(ven_img), str(mnt_ven)], check=True)
        try:
            root_lbl = os.getxattr(mnt_r9, "security.selinux")
            assert root_lbl == b"u:object_r:rootfs:s0\x00", f"{model} root xattr: {root_lbl!r}"
            ven_lbl = os.getxattr(mnt_ven, "security.selinux")
            assert ven_lbl == b"u:object_r:vendor_file:s0\x00", f"{model} vendor xattr: {ven_lbl!r}"
            img_maker.check_no_forbidden_vendor_adb_files(mnt_ven)
            for forbidden in (mnt_r9 / "adb_keys", mnt_r9 / "system/etc/security/adb_keys"):
                assert not forbidden.exists() and not forbidden.is_symlink(), f"Forbidden adb key: {forbidden}"

            sys9 = mnt_r9 / "system"
            sys8 = mnt_r8 / "system"

            # SELinux neverallows & secilc -N
            r8_inputs = hw._sepolicy_inputs(sys8, mnt_ven)
            r9_inputs = hw._sepolicy_inputs(sys9, mnt_ven)
            na_r8 = {b.replace(str(mnt_r8), "<SYS>") for b in hw._strict_neverallow_blocks(secilc, r8_inputs)}
            na_r9 = {b.replace(str(mnt_r9), "<SYS>") for b in hw._strict_neverallow_blocks(secilc, r9_inputs)}
            new_na = na_r9 - na_r8
            faced_na = {b for b in na_r9 if "faced" in b}
            assert not new_na, f"{model} new neverallows: {len(new_na)}"
            assert not faced_na, f"{model} faced neverallows: {len(faced_na)}"

            compiled = local / "precompiled_sepolicy"
            cmd = [secilc, "-m", "-M", "true", "-G", "-c", "31", "-f", "/dev/null", "-N", "-o", str(compiled)]
            cmd.extend(str(p) for p in r9_inputs)
            res = subprocess.run(cmd, capture_output=True, text=True)
            assert res.returncode == 0, f"{model} secilc -N failed: {res.stderr}"

            # Identity & configs
            bp = (sys9 / "build.prop").read_text(encoding="utf-8")
            assert "ro.yurom.revision=r9" in bp
            assert "ro.yurom.version_code=37009" in bp
            assert "ro.yurom.release_id=v35-r37-r9" in bp
            assert "persist.sys.yurom.galaxy_ai_profile" not in bp
            ppc = (sys9 / "etc/selinux/plat_property_contexts").read_text(encoding="utf-8")
            assert "persist.sys.yurom.galaxy_ai_profile" not in ppc

            brand = json.loads((sys9 / "etc/yurom-brand.json").read_text(encoding="utf-8"))
            assert brand["revision"] == "r9" and brand["version_code"] == 37009 and brand["model"] == model

            ff = (sys9 / "etc/floating_feature.xml").read_text(encoding="utf-8")
            for required in (
                "<SEC_FLOATING_FEATURE_COMMON_SUPPORT_BIXBY>TRUE</SEC_FLOATING_FEATURE_COMMON_SUPPORT_BIXBY>",
                "<SEC_FLOATING_FEATURE_GENAI_SUPPORT_C2PA>TRUE</SEC_FLOATING_FEATURE_GENAI_SUPPORT_C2PA>",
                "<SEC_FLOATING_FEATURE_GALLERY_CONFIG_PBE>TRUE</SEC_FLOATING_FEATURE_GALLERY_CONFIG_PBE>",
                "<SEC_FLOATING_FEATURE_GALLERY_CONFIG_BEST_FACE_MODE>GENIMAGE</SEC_FLOATING_FEATURE_GALLERY_CONFIG_BEST_FACE_MODE>",
                "<SEC_FLOATING_FEATURE_BIXBY_SUPPORT_LONG_KEY_SERVICE>FALSE</SEC_FLOATING_FEATURE_BIXBY_SUPPORT_LONG_KEY_SERVICE>",
                "<SEC_FLOATING_FEATURE_COMMON_SUPPORT_ULTRA_POWER_SAVING>FALSE</SEC_FLOATING_FEATURE_COMMON_SUPPORT_ULTRA_POWER_SAVING>",
                "<SEC_FLOATING_FEATURE_GENAI_SUPPORT_OFFLINE_LANGUAGEMODEL>FALSE</SEC_FLOATING_FEATURE_GENAI_SUPPORT_OFFLINE_LANGUAGEMODEL>",
            ):
                assert required in ff, f"{model} missing floating_feature: {required}"

            # framework.jar GalaxyAiHooks check
            fw_copy = local / "framework.jar"
            fw_copy.write_bytes((sys9 / "framework/framework.jar").read_bytes())
            bak_dir = local / "fw_bak"
            for dex in ("classes10.dex", "classes3.dex"):
                subprocess.run(
                    ["baksmali", "d", "--debug-info", "false", "-l", "-j", "8", "-o", str(bak_dir / dex), f"{fw_copy}/{dex}"],
                    check=True,
                    capture_output=True,
                    text=True,
                )
            hooks_txt = (bak_dir / "classes10.dex/io/mesalabs/unica/GalaxyAiHooks.smali").read_text(encoding="utf-8")
            assert "com.samsung.android.visual.cloudcore" in hooks_txt
            assert "com.samsung.android.app.sketchbook" in hooks_txt
            knox_txt = (bak_dir / "classes10.dex/io/mesalabs/unica/KnoxPatchHooks.smali").read_text(encoding="utf-8")
            assert "Lio/mesalabs/unica/GalaxyAiHooks;->init(Landroid/content/Context;)V" in knox_txt
            sp_txt = (bak_dir / "classes3.dex/android/os/SystemProperties.smali").read_text(encoding="utf-8")
            assert "Lio/mesalabs/unica/GalaxyAiHooks;->onSystemPropertiesGetInt(Ljava/lang/String;)Ljava/lang/Integer;" in sp_txt

            # SecSettings.apk
            sec8_copy = local / "SecSettings_r8.apk"
            sec9_copy = local / "SecSettings_r9.apk"
            sec8_copy.write_bytes((sys8 / "priv-app/SecSettings/SecSettings.apk").read_bytes())
            sec9_copy.write_bytes((sys9 / "priv-app/SecSettings/SecSettings.apk").read_bytes())
            sb8 = signing_block(sec8_copy.read_bytes())
            sb9 = signing_block(sec9_copy.read_bytes())
            assert sb8 and sb8 == sb9, f"{model} SecSettings OEM signing block mismatch"
            assert not (sys9 / "priv-app/SecSettings/oat").exists()
            with zipfile.ZipFile(sec9_copy) as zf:
                feats = json.loads(zf.read("assets/artisan/features.json").decode("utf-8"))
                assert len(feats) == 83
                assert all(f.get("key") != "persist.sys.yurom.galaxy_ai_profile" for f in feats)
                assert all(f.get("label_pl") for f in feats)
                assert "Lcom/android/settings/artisan/ArtisanI18n;" in dex_classes(zf.read("classes5.dex"))

            # YuROMUpdater.apk
            upd_copy = local / "YuROMUpdater.apk"
            upd_copy.write_bytes((sys9 / "priv-app/YuROMUpdater/YuROMUpdater.apk").read_bytes())
            assert sha256_file(upd_copy) == EXPECTED_UPDATER_SHA
            assert sha256_file(updater_apk) == EXPECTED_UPDATER_SHA
            assert not (sys9 / "priv-app/YuROMUpdater/oat").exists()
            badging = subprocess.check_output([aapt2_cmd, "dump", "badging", str(upd_copy)], text=True)
            assert "locales: '--_--' 'pl' 'tr'" in badging

            # 5 Galaxy AI priv-apps
            preload_xml = ET.parse(sys9 / "etc/sysconfig/allowed-system-preload-apps.xml").getroot()
            allowed_pkgs = {el.attrib.get("package") for el in preload_xml.findall("allowed-system-preload")}
            allow = r8_apps.parse_privapp_allowlist(sys9 / "etc/permissions")
            fw_res = local / "framework-res.apk"
            fw_res.write_bytes((sys9 / "framework/framework-res.apk").read_bytes())
            priv_perms = r8_apps.load_framework_privileged_permissions(fw_res, aapt2_cmd)

            for key, rel, perms_rel, min_arm64_libs in (
                ("SCPMClient", "priv-app/SCPMClient/SCPMClient.apk", "etc/permissions/privapp-permissions-com.samsung.android.scpm.xml", 0),
                ("SamsungCoreServices", "priv-app/SamsungCoreServices/SamsungCoreServices.apk", "etc/permissions/privapp-permissions-com.samsung.android.scs.xml", 0),
                ("PhotoEditor_Full", "priv-app/PhotoEditor_Full/PhotoEditor_Full.apk", "etc/permissions/privapp-permissions-com.sec.android.mimage.photoretouching.xml", 69),
                ("VisualCloudCore", "priv-app/VisualCloudCore/VisualCloudCore.apk", "etc/permissions/privapp-permissions-com.samsung.android.visual.cloudcore.xml", 4),
                ("SketchBook", "priv-app/SketchBook/SketchBook.apk", "etc/permissions/privapp-permissions-com.samsung.android.app.sketchbook.xml", 40),
            ):
                p = sys9 / rel
                assert p.is_file(), f"{model} missing {rel}"
                assert stat.S_IMODE(p.stat().st_mode) == 0o644
                assert os.getxattr(p, "security.selinux") == b"u:object_r:system_file:s0\x00"
                assert not (p.parent / "oat").exists()
                apk_copy = local / f"{key}.apk"
                apk_copy.write_bytes(p.read_bytes())
                assert sha256_file(apk_copy) == ai_manifest["apks"][key]["sha256"]
                r8_apps.verify_apk_signature(apk_copy, {r8_apps.SAMSUNG_PLATFORM_CERT_SHA256}, apksigner_cmd)
                ET.parse(sys9 / perms_rel)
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
                "baseline_neverallow_count": len(na_r8),
                "strict_new_neverallow_count": 0,
                "faced_neverallow_count": 0,
            }
        finally:
            subprocess.run(["sync"], check=False)
            subprocess.run(["umount", "-l", str(mnt_r9)], check=False)
            subprocess.run(["umount", "-l", str(mnt_r8)], check=False)
            subprocess.run(["umount", "-l", str(mnt_ven)], check=False)


def build_model(
    *,
    model: str,
    r8_images_dir: Path,
    r8_cache_dir: Path,
    base_release_dir: Path,
    boots_manifest: dict,
    updater_apk: Path,
    ai_inputs: Path,
    work_root: Path,
    stage_root: Path,
    build_date_utc: int,
) -> dict:
    print(f"\n==================== ASSEMBLING R37 r9 {model} ====================", flush=True)
    r8_spec = upgrade_sources.R37_R8_IMAGES[model]
    r8_sys = ensure_cached_r8_image(
        r8_images_dir / model / "system.img",
        r8_cache_dir / model / "system.img",
        *r8_spec["system"],
    )
    r8_ven = ensure_cached_r8_image(
        r8_images_dir / model / "vendor.img",
        r8_cache_dir / model / "vendor.img",
        *r8_spec["vendor"],
    )

    std_boot_entry = next(b for b in boots_manifest["boots"] if b["kind"] == "std" and b["model"] == model)
    std_boot_path = Path(std_boot_entry["file"])
    if not std_boot_path.is_file():
        raise FileNotFoundError(f"Missing R8 std boot: {std_boot_path}")
    if sha256_file(std_boot_path) != std_boot_entry["sha256"]:
        raise RuntimeError(f"Boot SHA mismatch: {std_boot_path}")

    work_dir = work_root / model
    if work_dir.exists():
        shutil.rmtree(work_dir)
    orig_sys = work_dir / "sys-ro"
    upper_sys = work_dir / "sys-upper"
    ov_work = work_dir / "sys-ovwork"
    tree_dir = work_dir / "tree"
    vendor_dir = work_dir / "vendor"
    for d in (orig_sys, upper_sys, ov_work, tree_dir):
        d.mkdir(parents=True)

    images_dir = stage_root / "images" / model
    release_dir = stage_root / "release" / model
    images_dir.mkdir(parents=True, exist_ok=True)
    if release_dir.exists():
        shutil.rmtree(release_dir)

    print(f"[{model}] 1/5 Mounting RO R8 system.img + extracting RO vendor.img for audit...", flush=True)
    ven_lbl = r7_rel.extract_ro_image(r8_ven, "ext4", vendor_dir)
    assert ven_lbl == "u:object_r:vendor_file:s0", f"{model} vendor root label: {ven_lbl}"

    sys_mounted = False
    ov_mounted = False
    try:
        subprocess.run(["mount", "-t", "erofs", "-o", "loop,ro", str(r8_sys), str(orig_sys)], check=True)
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

        print(f"[{model}] 2/5 Applying R37 r9 patches cleanly...", flush=True)
        power_upsm.configure(ROOT, system_dir, vendor_dir)
        gai.configure(ROOT, system_dir, inputs_dir=ai_inputs, install_apks=True)
        pif_rt.patch_settings_pif_toggle(ROOT, system_dir)
        yurom_updater.install_updater_apk(ROOT, system_dir, updater_apk)
        yurom_updater.install_permissions_and_init(system_dir)
        yurom_updater.stamp_yurom_identity(
            system_dir,
            model=model,
            version=VERSION,
            revision=REVISION,
            version_code=VERSION_CODE,
            release_id=RELEASE_ID,
            build_date_utc=build_date_utc,
        )
        for oat_rel in ("priv-app/YuROMUpdater/oat", "priv-app/SecSettings/oat"):
            oat_p = system_dir / oat_rel
            if oat_p.exists():
                shutil.rmtree(oat_p)

        img_maker.check_no_forbidden_vendor_adb_files(vendor_dir)
        for forbidden in (tree_dir / "adb_keys", tree_dir / "system/etc/security/adb_keys"):
            assert not forbidden.exists() and not forbidden.is_symlink()
        os.setxattr(tree_dir, "security.selinux", orig_root_lbl)
        subprocess.run(["sync"], check=True)

        print(f"[{model}] 3/5 Packing EROFS system.img (-z lz4hc,9) & reusing exact R8 vendor.img...", flush=True)
        packed_sys = pack_erofs_lz4hc9(tree_dir, images_dir / "system.img", model)
    finally:
        subprocess.run(["sync"], check=False)
        if ov_mounted:
            subprocess.run(["umount", "-l", str(tree_dir)], check=False)
        if sys_mounted:
            subprocess.run(["umount", "-l", str(orig_sys)], check=False)

    dst_ven = images_dir / "vendor.img"
    dst_ven.unlink(missing_ok=True)
    tmp_ven = dst_ven.with_name(".vendor.img.tmp")
    tmp_ven.unlink(missing_ok=True)
    shutil.copyfile(r8_ven, tmp_ven)
    os.chmod(tmp_ven, 0o644)
    os.replace(tmp_ven, dst_ven)
    assert dst_ven.stat().st_size == r8_spec["vendor"][0]
    assert sha256_file(dst_ven) == r8_spec["vendor"][1]
    subprocess.run(["e2fsck", "-fn", str(dst_ven)], check=True, stdout=subprocess.DEVNULL)
    mp.assert_clean_vendor_image(dst_ven)
    ven_free = r7_rel.measure_ext4_free(dst_ven)
    packed_ven = {
        "path": str(dst_ven),
        "bytes": dst_ven.stat().st_size,
        "sha256": r8_spec["vendor"][1],
        **ven_free,
    }

    print(
        f"[{model}] Packed system: {packed_sys['bytes']} B ({packed_sys['free_mib']} MiB free, sha256={packed_sys['sha256'][:12]}...) | "
        f"vendor: {packed_ven['free_mib']} MiB free ({packed_ven['free_inodes']} inodes)",
        flush=True,
    )

    print(f"[{model}] 4/5 Auditing mounted R9 system.img + R8 vendor.img...", flush=True)
    se = audit_packed_model(
        model=model,
        r8_sys_img=r8_sys,
        r9_sys_img=Path(packed_sys["path"]),
        ven_img=dst_ven,
        ai_inputs=ai_inputs,
        updater_apk=updater_apk,
    )
    print(
        f"[{model}] Audit PASS: secilc -N rc=0, baseline_na={se['baseline_neverallow_count']}, new_na=0",
        flush=True,
    )

    print(f"[{model}] 5/5 Packaging classic non-ZIP64 UNIFIED=1 6-part release...", flush=True)
    with tempfile.TemporaryDirectory(prefix=f"yurom-r9-base-{model}-") as td:
        base_parts = mp.extract_base_partitions_from_release(base_release_dir, model, Path(td))
        all_images = {
            "system": Path(packed_sys["path"]),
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
    assert "v35-r37-r8" in pkg["upgrade_sources"], f"{model} missing v35-r37-r8 upgrade source: {pkg['upgrade_sources']}"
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
    boots_manifest: dict,
    source_zip: Path,
) -> tuple[Path, list[str]]:
    release_root = stage_root / "release"
    ksu_dst = release_root / "Optional KernelSU Next 3.4.2"
    if ksu_dst.exists():
        shutil.rmtree(ksu_dst)
    ksu_dst.mkdir(parents=True)

    ksun_script = ROOT / "scripts/build_s10_ksun_zip.py"
    generated: list[str] = []
    for model in ALL_MODELS:
        vendor_img = stage_root / "images" / model / "vendor.img"
        if not vendor_img.is_file():
            raise FileNotFoundError(f"Missing vendor.img for {model}: {vendor_img}")
        ksun_boot = next(b for b in boots_manifest["boots"] if b["kind"] == "ksun" and b["model"] == model)
        std_boot = next(b for b in boots_manifest["boots"] if b["kind"] == "std" and b["model"] == model)
        apply_name = f"YuROM_Ultra_V35_R37_r9_{model}_KernelSU-Next-3.4.2_Apply.zip"
        revert_name = f"YuROM_Ultra_V35_R37_r9_{model}_KernelSU-Next_Revert_CleanBoot.zip"
        for mode, boot_path, out_name in (
            ("apply", ksun_boot["file"], apply_name),
            ("revert", std_boot["file"], revert_name),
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

    r9_source_name = "YuROM_Ultra_R37_r9_KernelSU-Next-3.4.2_Source.zip"
    shutil.copy2(source_zip, ksu_dst / r9_source_name)
    src_sha = sha256_file(ksu_dst / r9_source_name)
    (ksu_dst / f"{r9_source_name}.sha256").write_text(
        f"{src_sha}  {r9_source_name}\n", encoding="utf-8", newline="\n"
    )
    generated.append(r9_source_name)

    ksu_install_md = (
        "# YuROM Ultra V35 R37 r9 — Optional KernelSU-Next 3.4.2 Installation\n\n"
        "## Important: Do NOT Flash Raw `boot.img` in Official TWRP\n\n"
        "Official S10 TWRP `3.7.0_9-1` automatically runs `/sbin/nuker.sh` 5 seconds after USB init, "
        "which strips `fileencryption=aes-256-xts:aes-256-cts:v2` and SELinux labels from `/vendor/etc/fstab.exynos9820` "
        "(causing a bootloop unless Format Data is run when only a raw `boot.img` is flashed).\n\n"
        "## Safe Installation (No Format Data Required)\n\n"
        "Use the matching model's **self-healing Apply ZIP** (`*_R37_r9_<MODEL>_KernelSU-Next-3.4.2_Apply.zip`):\n"
        "1. Flash via **YuROM Updater** (1-tap rootless `/cache/recovery/yurom_ota`) OR manually in TWRP from microSD / USB-OTG / `/data/yurom_ota`.\n"
        "2. The installer kills `/sbin/nuker.sh`, verifies `/vendor` read-only first (zero writes if clean), "
        "automatically repairs any `nuker.sh` damage to `/vendor/etc/fstab.exynos9820`, VINTF manifests, init RCs, `vaultkeeperd`, and SELinux labels using the R37 r9 `/vendor` baselines, "
        "and flashes the verified KernelSU-Next 3.4.2 boot image (with `close_range` backport + `enforcing=1`) with full SHA-256 readback.\n"
        "3. Reboot System. Userdata (`/data`) is never touched.\n\n"
        "## Reverting to Clean Root-Free Standard Boot\n\n"
        "Flash the matching model's `*_R37_r9_<MODEL>_KernelSU-Next_Revert_CleanBoot.zip` the same way.\n"
    )
    mp.assert_clean_metadata_text(ksu_install_md, "KernelSU_R37_r9_INSTALLATION.md")
    (ksu_dst / "KernelSU_R37_r9_INSTALLATION.md").write_text(ksu_install_md, encoding="utf-8", newline="\n")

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
    boots_manifest: dict,
    source_zip: Path,
    updater_apk: Path,
    model_summaries: dict[str, dict],
    build_date_utc: int,
) -> dict:
    release_root = stage_root / "release"
    _, copied_ksu = build_ksun_zips_from_packed_vendors(
        stage_root=stage_root,
        boots_manifest=boots_manifest,
        source_zip=source_zip,
    )

    apk_dst = release_root / "YuROM_Updater_v1.0.0.apk"
    shutil.copy2(updater_apk, apk_dst)
    apk_sha = sha256_file(apk_dst)
    assert apk_sha == EXPECTED_UPDATER_SHA
    (release_root / "YuROM_Updater_v1.0.0.apk.sha256").write_text(
        f"{apk_sha}  YuROM_Updater_v1.0.0.apk\n", encoding="utf-8", newline="\n"
    )

    changelog_en = (
        "- Galaxy AI & Photo Assist: integrated automatic always-on Galaxy S26 (`SM-S942B`) hooks in `framework.jar` without a manual toggle, alongside official Samsung-signed `PhotoEditor_Full` `3.9.10.15`, `VisualCloudCore` `3.0.02.16`, `SketchBook` `1.3.79.6`, `SCPMClient` `9.0.09.2`, `SamsungCoreServices` `6.0.01.4`, and Gallery AI `floating_feature` flags\n"
        "- PhotoEditor & SketchBook Native Fix: patched `libPetDetector_v1.camera.samsung.so` on pre-extracted arm64 libraries (`PhotoEditor_Full`, `SketchBook`, `VisualCloudCore`) to cleanly return when `/vendor/etc/petdetector/` is absent, eliminating the native `SIGABRT` crash while keeping all Samsung APK signatures unmodified\n"
        "- Polish (`pl`) Localization: added complete Polish translations across `Settings -> YuROM Ultra` (`ArtisanControl`, 83 features) and `YuROM Updater` alongside Turkish, French, and English\n"
        "- EROFS Space Optimisation: packed `system.img` with `mkfs.erofs -z lz4hc,9` (`legacy-compress`, kernel 4.14 `lz4` compatible), freeing ~203 MiB inside the stock 5.98 GB `system` partition\n"
        "- No-Format Dirty Upgrade: supported directly from `v35-beta` and `R37 r1–r8`, keeping `/vendor`, boot images (`close_range()` backport + KernelSU-Next 3.4.2 Apply/Revert ZIPs), `/data` FBE, and user apps intact"
    )
    changelog_tr = (
        "- Galaxy AI ve Photo Assist: ayar anahtari gerektirmeden otomatik calisan Galaxy S26 (`SM-S942B`) framework kancalariyla birlikte resmi Samsung imzali `PhotoEditor_Full` `3.9.10.15`, `VisualCloudCore` `3.0.02.16`, `SketchBook` `1.3.79.6`, `SCPMClient` `9.0.09.2`, `SamsungCoreServices` `6.0.01.4` ve Galeri AI `floating_feature` ayarlari eklendi\n"
        "- PhotoEditor ve SketchBook Cokme Duzeltmesi: Samsung APK imzalari bozulmadan `PhotoEditor_Full`, `SketchBook` ve `VisualCloudCore` icinden cikarilan `libPetDetector_v1.camera.samsung.so` kutuphanelerindeki `/vendor/etc/petdetector/` kaynakli `SIGABRT` cokmesi giderildi\n"
        "- Lehce (`pl`) Dil Destegi: `Ayarlar -> YuROM Ultra` (83 ozellik) ve `YuROM Updater` uygulamasina tam Lehce ceviri eklendi\n"
        "- EROFS Alan Optimizasyonu: `system.img` imajlari kernel 4.14 uyumlu `lz4hc,9` ile paketlenerek ~203 MiB ek bos alan kazanildi\n"
        "- Veri Silmeden Guncelleme: `v35-beta` ve `R37 r1–r8` surumlerinden `/data` FBE ve uygulamalar korunarak dogrudan guncelleme destegi"
    )

    compat_sources = tuple(upgrade_sources.SOURCES.keys())
    assert "v35-r37-r8" in compat_sources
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
        "# YuROM Ultra V35 R37 r9 — Release Notes\n\n"
        "## Highlights\n\n"
        + changelog_en
        + "\n\n## Validation Status & Notes\n\n"
        "- **Validation status**: All 3 models (`SM-G970F`, `SM-G973F`, `SM-G975F`) passed full host verification "
        "(EROFS `fsck.erofs --extract` + kernel-4.14 `dump.erofs`, EXT4 `e2fsck -fn`, combined `secilc -N` with 0 new neverallows, "
        "6-partition multipart readback, SDK 36 `apksigner` / `aapt2` / `privapp-permissions`, Polish `ArtisanControl`/`YuROMUpdater` checks, and patched `libPetDetector_v1` disassembly). "
        "`SM-G973F` was physically flashed and live-verified on device (no-format dirty upgrade preserving encrypted `/data` FBE and 26 user apps, SELinux `Enforcing`, `VisualCloudCore 3.0.02.16`, Photo Assist cloud generation `Stil` / `Oluştur` / `Taşı` + `Sketch to image` + normal Photo Editor `Düzenle`, 0 crashes / 0 relevant AVCs); `SM-G970F` and `SM-G975F` await physical device testing.\n"
        "- **Partition continuity**: `/vendor`, standard and KernelSU-Next 3.4.2 boot images (`close_range()` backport + `enforcing=1`), `dtb`, `dtbo`, and `vbmeta` carry over byte-for-byte from `R37 r8`.\n"
        "- **KernelSU-Next 3.4.2**: Shipped as self-healing `Apply` and `Revert` TWRP/OTA ZIPs under `Optional KernelSU Next 3.4.2/`. Never flash raw `boot.img` via official TWRP.\n\n"
        "## Partition Free Space Budgets (Stock Exynos S10 Layout, No Repartition)\n\n"
        "| Model | `system.img` (EROFS `-z lz4hc,9`, cap 5,976,883,200 B) | `vendor.img` (EXT4, 1,153,433,600 B) |\n"
        "| --- | --- | --- |\n"
        + budget_rows
        + "\n"
    )
    install_top = (
        "# YuROM Ultra V35 R37 r9 — Installation & No-Format Upgrade Guide\n\n"
        "- **No-Format Dirty Upgrade (from v35-beta or R37 r1–r8)**:\n"
        "  1. Copy your model's `_r9_INSTALLER.zip` and all 6 `_r9_DATA_Xof6.zip` files into `/data/yurom_ota`, microSD, or USB-OTG (never `/sdcard`, which TWRP 3.7.0_9-1 cannot decrypt under FBE v2).\n"
        "  2. Flash `INSTALLER.zip` in TWRP (or use `YuROM Updater`). Userdata, apps, accounts, and FBE v2 stay intact.\n"
        "- **Clean Install**: Format Data in TWRP first if coming from stock or another ROM, mount `/data`, then flash `INSTALLER.zip`.\n"
        "- **Optional Root**: Flash the matching `Optional KernelSU Next 3.4.2/*_R37_r9_<MODEL>_KernelSU-Next-3.4.2_Apply.zip` (never raw `boot.img`).\n"
    )
    mp.assert_clean_metadata_text(release_notes, "RELEASE_NOTES.md")
    mp.assert_clean_metadata_text(install_top, "INSTALLATION_R37_r9.md")
    mp.assert_clean_metadata_text(manifest_path.read_text(encoding="utf-8"), "yurom-ota-manifest.json")

    (release_root / "RELEASE_NOTES.md").write_text(release_notes, encoding="utf-8", newline="\n")
    (release_root / "INSTALLATION_R37_r9.md").write_text(install_top, encoding="utf-8", newline="\n")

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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--r8-images-dir", type=Path, default=DEFAULT_R8_IMAGES_DIR)
    parser.add_argument("--r8-cache-dir", type=Path, default=DEFAULT_R8_CACHE_DIR)
    parser.add_argument("--base-release-dir", type=Path, default=DEFAULT_BASE_RELEASE_DIR)
    parser.add_argument("--boots-manifest", type=Path, default=DEFAULT_BOOTS_MANIFEST)
    parser.add_argument("--source-zip", type=Path, default=DEFAULT_SOURCE_ZIP)
    parser.add_argument("--updater-apk", type=Path, default=DEFAULT_UPDATER_APK)
    parser.add_argument("--ai-inputs", type=Path, default=DEFAULT_AI_INPUTS)
    parser.add_argument("--work-root", type=Path, default=DEFAULT_WORK_ROOT)
    parser.add_argument("--stage-root", type=Path, default=DEFAULT_STAGE_ROOT)
    parser.add_argument("--models", nargs="+", choices=ALL_MODELS, default=list(ALL_MODELS))
    parser.add_argument("--build-date-utc", type=int, default=int(time.time()))
    args = parser.parse_args(argv)

    if os.geteuid() != 0:
        parser.error("Linux root is required for read-only loop mounts and xattr preservation")
    if args.stage_root.resolve().is_relative_to(ROOT.resolve()):
        parser.error("--stage-root must be outside the source checkout")
    if args.work_root.resolve().is_relative_to(ROOT.resolve()):
        parser.error("--work-root must be outside the source checkout")

    boots_manifest = json.loads(args.boots_manifest.read_text(encoding="utf-8"))
    model_summaries = {}
    for model in args.models:
        model_summaries[model] = build_model(
            model=model,
            r8_images_dir=args.r8_images_dir,
            r8_cache_dir=args.r8_cache_dir,
            base_release_dir=args.base_release_dir,
            boots_manifest=boots_manifest,
            updater_apk=args.updater_apk,
            ai_inputs=args.ai_inputs,
            work_root=args.work_root,
            stage_root=args.stage_root,
            build_date_utc=args.build_date_utc,
        )

    if args.work_root.exists() and not any(args.work_root.iterdir()):
        args.work_root.rmdir()

    extras = {}
    if set(args.models) == set(ALL_MODELS):
        extras = stage_extras_and_manifest(
            stage_root=args.stage_root,
            boots_manifest=boots_manifest,
            source_zip=args.source_zip,
            updater_apk=args.updater_apk,
            model_summaries=model_summaries,
            build_date_utc=args.build_date_utc,
        )

    summary = {
        "schema": 1,
        "version": VERSION,
        "revision": REVISION,
        "version_code": VERSION_CODE,
        "release_id": RELEASE_ID,
        "build_date_utc": args.build_date_utc,
        "models": model_summaries,
        "extras": extras,
    }
    summary_path = args.stage_root / "r37-r9-build-summary.json"
    summary_text = json.dumps(summary, indent=2) + "\n"
    mp.assert_clean_metadata_text(summary_text, "r37-r9-build-summary.json")
    summary_path.write_text(summary_text, encoding="utf-8", newline="\n")
    print("\nALL R37 r9 MODELS ASSEMBLED, PACKED, AND VERIFIED!", flush=True)
    print(summary_text, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
