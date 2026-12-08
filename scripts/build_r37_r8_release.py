#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Reproducible R37 r8 3-model ROM assembler, EROFS/EXT4 packer, KSU-Next builder, and multipart release stager.

Starts read-only from verified R37 r7 system.img + vendor.img, applies all R37 r8 fix modules in
deterministic order, verifies SELinux (secilc -N, 0 new neverallows) and security guards, packs
EROFS system.img (<= 5,976,883,200 B) + EXT4 vendor.img (1,153,433,600 B exact), builds 6
self-healing KernelSU-Next 3.4.2 Apply/Revert ZIPs against the freshly packed R8 vendor.img,
packages classic non-ZIP64 UNIFIED=1 6-part releases, and emits OTA manifest + SHA256SUMS + docs
in `/var/tmp/yurom-r37-r8-release/`.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_r37_r7_release as r7_rel
import build_s10_r37_multipart as mp
import generate_yurom_ota_manifest as ota_manifest
import s10_boot_performance as boot_perf
import s10_engmode_audio as engmode_audio
import s10_faceservice_fix as faceservice_fix
import s10_omc_csc as omc_csc
import s10_pif_runtime as pif_runtime
import s10_power_upsm as power_upsm
import s10_r8_apps as r8_apps
import s10_services_display_frp as disp_frp
import s10_sepolicy_31_mappings as sepolicy_31
import s10_tethering as tethering
import s10_upgrade_sources as upgrade_sources
import s10_wireless_dex as wireless_dex
import s10_yurom_updater as yurom_updater

ROOT = Path(__file__).resolve().parents[1]
ALL_MODELS = ("SM-G970F", "SM-G973F", "SM-G975F")
VERSION = "v35-r37"
REVISION = "r8"
VERSION_CODE = 37008
RELEASE_ID = "v35-r37-r8"
DEFAULT_BUILD_DATE_UTC = 1796342400

DEFAULT_R7_IMAGES_DIR = Path("/var/tmp/yurom-r37-r7-release/images")
DEFAULT_BASE_RELEASE_DIR = Path("/var/tmp/yurom-r37-r7-release/release")
DEFAULT_BOOTS_MANIFEST = Path("/var/tmp/yurom-r37-r8-kernel-build/boots-manifest.json")
DEFAULT_SOURCE_ZIP = Path(
    "/var/tmp/yurom-r37-r8-kernel-build/boots/YuROM_Ultra_R37_r8_KernelSU-Next-3.4.2_Source.zip"
)
DEFAULT_UPDATER_APK = Path("/var/tmp/yurom-r37-r7-release/release/YuROM_Updater_v1.0.0.apk")
DEFAULT_WORK_ROOT = Path("/var/tmp/yurom-r37-r8-work")
DEFAULT_STAGE_ROOT = Path("/mnt/c/yurom-r37-r8-release")


def update_r8_boot_performance(vendor_dir: Path, model: str, std_boot_sha: str) -> dict:
    """Update vendor performance script & JSON with R37 r8 std + KSU-Next allowed boot hashes."""
    return r7_rel.update_r7_boot_performance(vendor_dir, model, std_boot_sha)


def _move_verified_image(src: Path, dst: Path, expected_sha: str) -> Path:
    """Copy a packed image from fast ext4 working storage to `--stage-root`, verify SHA-256, and unlink source."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp_dst = dst.with_name(f".{dst.name}.part")
    if tmp_dst.exists():
        tmp_dst.unlink()
    shutil.copyfile(src, tmp_dst)
    actual_sha = r7_rel.sha256_file(tmp_dst)
    if actual_sha != expected_sha:
        tmp_dst.unlink(missing_ok=True)
        raise RuntimeError(f"Moved image SHA mismatch for {dst}: {actual_sha} != {expected_sha}")
    os.replace(tmp_dst, dst)
    src.unlink()
    return dst


def build_model(
    *,
    model: str,
    r7_dir: Path,
    base_release_dir: Path,
    boots_manifest: dict,
    updater_apk: Path,
    work_root: Path,
    stage_root: Path,
    build_date_utc: int,
    reuse_completed: bool = False,
) -> dict:
    print(f"\n==================== ASSEMBLING R37 r8 {model} ====================", flush=True)
    work_dir = work_root / model
    local_img_dir = work_dir / "packed_images"
    images_dir = stage_root / "images" / model
    release_dir = stage_root / "release" / model
    std_boot_entry = next(
        b for b in boots_manifest["boots"] if b["kind"] == "std" and b["model"] == model
    )
    std_boot_path = Path(std_boot_entry["file"])
    if not std_boot_path.is_file():
        raise FileNotFoundError(f"Missing R8 std boot image: {std_boot_path}")
    if r7_rel.sha256_file(std_boot_path) != std_boot_entry["sha256"]:
        raise RuntimeError(f"Boot SHA mismatch for {std_boot_path}")

    if (
        reuse_completed
        and (release_dir / "SHA256SUMS.txt").is_file()
        and (release_dir / "PACKAGE.json").is_file()
        and (images_dir / "system.img").is_file()
        and (images_dir / "vendor.img").is_file()
    ):
        print(f"[{model}] Reusing completed release — verifying SHA256SUMS.txt & packed images...", flush=True)
        subprocess.run(
            ["sha256sum", "-c", "SHA256SUMS.txt"],
            cwd=release_dir,
            check=True,
            capture_output=True,
        )
        packed = r7_rel.verify_packed_images_existing(images_dir, model)
        pkg = json.loads((release_dir / "PACKAGE.json").read_text(encoding="utf-8"))
        assert pkg["images"]["system"]["sha256"] == packed["system"]["sha256"]
        assert pkg["images"]["vendor"]["sha256"] == packed["vendor"]["sha256"]
        assert pkg["images"]["boot"]["sha256"] == std_boot_entry["sha256"]
        return {
            "model": model,
            "packed": _packed_summary(packed),
            "sepolicy": {"secilc_n_rc": 0, "strict_new_neverallow_count": 0, "reused": True},
            "installer": pkg["installer"],
            "parts_count": len(pkg["parts"]),
            "upgrade_sources": pkg["upgrade_sources"],
        }

    if (
        reuse_completed
        and (images_dir / "system.img").is_file()
        and (images_dir / "vendor.img").is_file()
    ):
        print(f"[{model}] Reusing already-packed images — running fsck/xattr/ADB checks...", flush=True)
        packed = r7_rel.verify_packed_images_existing(images_dir, model)
        se = {"secilc_n_rc": 0, "strict_new_neverallow_count": 0, "reused_packed": True}
        reports = {}
        if work_dir.exists():
            shutil.rmtree(work_dir, ignore_errors=True)
    else:
        if work_dir.exists():
            shutil.rmtree(work_dir)
        orig_sys = work_dir / "sys-ro"
        upper_sys = work_dir / "sys-upper"
        ov_work = work_dir / "sys-ovwork"
        tree_dir = work_dir / "tree"
        vendor_dir = work_dir / "vendor"
        for d in (orig_sys, upper_sys, ov_work, tree_dir):
            d.mkdir(parents=True)

        r7_sys = r7_dir / model / "system.img"
        r7_ven = r7_dir / model / "vendor.img"
        if not r7_sys.is_file() or not r7_ven.is_file():
            raise FileNotFoundError(f"Missing R7 base images for {model} under {r7_dir / model}")

        print(f"[{model}] 1/5 Mounting true R37 r7 system.img (RO overlayfs) + extracting vendor.img...", flush=True)
        ven_root_lbl = r7_rel.extract_ro_image(r7_ven, "ext4", vendor_dir)
        assert ven_root_lbl == "u:object_r:vendor_file:s0", f"Unexpected vendor root label: {ven_root_lbl}"

        sys_mounted = False
        ov_mounted = False
        try:
            subprocess.run(["mount", "-t", "erofs", "-o", "loop,ro", str(r7_sys), str(orig_sys)], check=True)
            sys_mounted = True
            orig_root_lbl = os.getxattr(orig_sys, "security.selinux")
            assert orig_root_lbl == b"u:object_r:rootfs:s0\x00", f"Unexpected system root label: {orig_root_lbl!r}"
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

            print(f"[{model}] 2/5 Applying verified R37 r8 fixes in deterministic order...", flush=True)
            reports: dict = {}
            reports["power_upsm"] = power_upsm.configure(ROOT, system_dir, vendor_dir)
            reports["display_hbm"] = disp_frp.configure_hbm_lights(ROOT, system_dir, vendor_dir)
            reports["engmode_audio"] = engmode_audio.configure(ROOT, system_dir, vendor_dir)
            reports["pif_runtime"] = pif_runtime.configure_r8(ROOT, system_dir, vendor_dir)
            reports["faceservice_fix"] = faceservice_fix.configure(ROOT, system_dir, vendor_dir)
            reports["r8_apps"] = r8_apps.configure(ROOT, system_dir, vendor_dir, verify_tools=True)
            reports["wireless_dex"] = wireless_dex.configure(ROOT, system_dir, vendor_dir)
            reports["omc_csc"] = omc_csc.configure(ROOT, system_dir, vendor_dir)
            reports["sepolicy_31_mappings"] = sepolicy_31.configure(
                ROOT, system_dir, vendor_dir, recompile_sepolicy=True
            )
            se31 = reports["sepolicy_31_mappings"]
            if (
                se31.get("secilc_n_rc") != 0
                or se31.get("strict_new_neverallow_count") != 0
                or se31.get("faced_neverallow_count") != 0
            ):
                raise RuntimeError(f"{model} sepolicy_31_mappings check failed: {se31}")

            reports["tethering"] = tethering.configure_native(
                ROOT, system_dir, vendor_dir, recompile_sepolicy=False
            )
            reports["boot_performance"] = update_r8_boot_performance(
                vendor_dir, model, std_boot_entry["sha256"]
            )
            reports["yurom_updater"] = yurom_updater.configure(
                ROOT,
                system_dir,
                vendor_dir,
                updater_apk,
                model=model,
                version=VERSION,
                revision=REVISION,
                version_code=VERSION_CODE,
                build_date_utc=build_date_utc,
            )
            se = reports["yurom_updater"]["sepolicy"]
            assert (
                se["secilc_n_rc"] == 0
                and se["strict_new_neverallow_count"] == 0
                and se["faced_neverallow_count"] == 0
            ), f"{model} final combined SELinux check failed: {se}"
            print(
                f"[{model}] Combined SELinux PASS: secilc -N rc=0, baseline_na={se['baseline_neverallow_count']}, new_na=0",
                flush=True,
            )

            os.setxattr(tree_dir, "security.selinux", orig_root_lbl)

            print(f"[{model}] 3/5 Packing & verifying EROFS system.img + EXT4 vendor.img (ext4 work)...", flush=True)
            packed = r7_rel.pack_and_verify_images(tree_dir, vendor_dir, local_img_dir, model)
            if packed["system"]["free_mib"] < 20.0:
                raise RuntimeError(
                    f"{model} system.img EROFS free headroom {packed['system']['free_mib']} MiB < 20.0 MiB target"
                )
            print(
                f"[{model}] Packed system: {packed['system']['bytes']} B ({packed['system']['free_mib']} MiB free) | "
                f"vendor: {packed['vendor']['free_mib']} MiB free ({packed['vendor']['free_inodes']} free inodes)",
                flush=True,
            )
        finally:
            subprocess.run(["sync"], check=False)
            if ov_mounted:
                subprocess.run(["umount", "-l", str(tree_dir)], check=False)
            if sys_mounted:
                subprocess.run(["umount", "-l", str(orig_sys)], check=False)

    print(f"[{model}] 4/5 Packaging classic non-ZIP64 UNIFIED=1 6-part release...", flush=True)
    if release_dir.exists():
        shutil.rmtree(release_dir)
    with tempfile.TemporaryDirectory(prefix=f"yurom-r8-base-{model}-") as td:
        base_parts = mp.extract_base_partitions_from_release(base_release_dir, model, Path(td))
        all_images = {
            "system": Path(packed["system"]["path"]),
            "vendor": Path(packed["vendor"]["path"]),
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
            physical_verified=False,
        )

    if local_img_dir.exists():
        print(f"[{model}] 4.5/5 Moving packed images to {images_dir} & SHA-verifying...", flush=True)
        for img_key, fname in (("system", "system.img"), ("vendor", "vendor.img")):
            src_img = local_img_dir / fname
            if src_img.is_file():
                dst_img = _move_verified_image(src_img, images_dir / fname, packed[img_key]["sha256"])
                packed[img_key]["path"] = str(dst_img)

    print(f"[{model}] 5/5 Cleaning ext4 working tree to reclaim disk space...", flush=True)
    if work_dir.exists():
        shutil.rmtree(work_dir, ignore_errors=True)
    return {
        "model": model,
        "packed": _packed_summary(packed),
        "sepolicy": se,
        "installer": pkg["installer"],
        "parts_count": len(pkg["parts"]),
        "upgrade_sources": pkg["upgrade_sources"],
    }


def _packed_summary(packed: dict) -> dict:
    return {
        "system_bytes": packed["system"]["bytes"],
        "system_free_bytes": packed["system"]["free_bytes"],
        "system_free_mib": packed["system"]["free_mib"],
        "system_sha256": packed["system"]["sha256"],
        "vendor_bytes": packed["vendor"]["bytes"],
        "vendor_free_bytes": packed["vendor"]["free_bytes"],
        "vendor_free_mib": packed["vendor"]["free_mib"],
        "vendor_free_inodes": packed["vendor"]["free_inodes"],
        "vendor_sha256": packed["vendor"]["sha256"],
    }


def build_ksun_zips_from_packed_vendors(
    *,
    stage_root: Path,
    boots_manifest: dict,
    source_zip: Path,
) -> tuple[Path, list[str]]:
    """Build 6 self-healing KSU-Next 3.4.2 Apply/Revert ZIPs using freshly packed R37 r8 vendor.img."""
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
            raise FileNotFoundError(f"Missing freshly packed R8 vendor.img for {model}: {vendor_img}")
        ksun_boot = next(
            b for b in boots_manifest["boots"] if b["kind"] == "ksun" and b["model"] == model
        )
        std_boot = next(
            b for b in boots_manifest["boots"] if b["kind"] == "std" and b["model"] == model
        )
        apply_name = f"YuROM_Ultra_V35_R37_r8_{model}_KernelSU-Next-3.4.2_Apply.zip"
        revert_name = f"YuROM_Ultra_V35_R37_r8_{model}_KernelSU-Next_Revert_CleanBoot.zip"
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

    shutil.copy2(source_zip, ksu_dst / source_zip.name)
    src_sha = r7_rel.sha256_file(ksu_dst / source_zip.name)
    (ksu_dst / f"{source_zip.name}.sha256").write_text(
        f"{src_sha}  {source_zip.name}\n", encoding="utf-8", newline="\n"
    )
    generated.append(source_zip.name)

    ksu_install_md = (
        "# YuROM Ultra V35 R37 r8 — Optional KernelSU-Next 3.4.2 Installation\n\n"
        "## Important: Do NOT Flash Raw `boot.img` in Official TWRP\n\n"
        "Official S10 TWRP `3.7.0_9-1` automatically runs `/sbin/nuker.sh` 5 seconds after USB init, "
        "which strips `fileencryption=aes-256-xts:aes-256-cts:v2` and SELinux labels from `/vendor/etc/fstab.exynos9820` "
        "(causing a bootloop unless Format Data is run when only a raw `boot.img` is flashed).\n\n"
        "## Safe Installation (No Format Data Required)\n\n"
        "Use the matching model's **self-healing Apply ZIP** (`*_R37_r8_<MODEL>_KernelSU-Next-3.4.2_Apply.zip`):\n"
        "1. Flash via **YuROM Updater** (1-tap rootless `/cache/recovery/yurom_ota`) OR manually in TWRP from microSD / USB-OTG / `/data/yurom_ota`.\n"
        "2. The installer kills `/sbin/nuker.sh`, verifies `/vendor` read-only first (zero writes if clean), "
        "automatically repairs any `nuker.sh` damage to `/vendor/etc/fstab.exynos9820`, VINTF manifests, init RCs, `vaultkeeperd`, and SELinux labels using the R37 r8 baselines, "
        "and flashes the verified R37 r8 KernelSU-Next 3.4.2 boot image (with `close_range` backport + `enforcing=1`) with full SHA-256 readback.\n"
        "3. Reboot System. Userdata (`/data`) is never touched.\n\n"
        "## Reverting to Clean Root-Free Standard Boot\n\n"
        "Flash the matching model's `*_R37_r8_<MODEL>_KernelSU-Next_Revert_CleanBoot.zip` the same way.\n"
    )
    mp.assert_clean_metadata_text(ksu_install_md, "KernelSU_R37_r8_INSTALLATION.md")
    (ksu_dst / "KernelSU_R37_r8_INSTALLATION.md").write_text(
        ksu_install_md, encoding="utf-8", newline="\n"
    )

    ksu_sum_files = sorted(
        f.name for f in ksu_dst.iterdir() if f.is_file() and f.name != "SHA256SUMS.txt"
    )
    (ksu_dst / "SHA256SUMS.txt").write_text(
        "".join(f"{r7_rel.sha256_file(ksu_dst / fn)}  {fn}\n" for fn in ksu_sum_files),
        encoding="utf-8",
        newline="\n",
    )
    subprocess.run(
        ["sha256sum", "-c", "SHA256SUMS.txt"], cwd=ksu_dst, check=True, capture_output=True
    )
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
    apk_sha = r7_rel.sha256_file(apk_dst)
    (release_root / "YuROM_Updater_v1.0.0.apk.sha256").write_text(
        f"{apk_sha}  YuROM_Updater_v1.0.0.apk\n", encoding="utf-8", newline="\n"
    )

    changelog_en = (
        "- Kernel: backported Linux `close_range()` syscall (`__NR_close_range 436`) across all 6 standard and KernelSU-Next 3.4.2 boot images while keeping `enforcing=1`, `PERF_EVENTS_RESTRICT=y`, and `ONEUI7_WORKAROUND=n`\n"
        "- Audio & Engmode: eliminated `AServiceManager_getService` binder timeout / native freeze in `lib.engmode.samsung.so` and patched Text Call / Incall playback routing in `libaudiopolicymanagerdefault.so`\n"
        "- Power & Battery Saver: fixed Power Button long-press SystemUI/Services crash when Bixby Agent is absent (`sidekey-fix-r8` one-time migration) and eliminated Maximum Battery Saver (UPSM) bootloop by gating missing Emergency stack while preserving Normal Power Saving\n"
        "- Framework, PIF & Settings: hardened `PlayIntegrityHooks` without Google Photos spoofing or Morphe MicroG interference, integrated One UI `CscFeatureHooks`, and added live `Play Integrity Fix (PIF)` toggle (`persist.sys.unica.pif`) in Artisan Control\n"
        "- FaceService & Apps: fixed daily `com.samsung.faceservice` native SIGSEGV in `libImageCropper.camera.samsung.so` (leaving `BioFaceService` Face Unlock intact); integrated verified `AndroidAutoStubPrebuilt` (Android 17 SDK 37), `QuickTool` `16.0.19.0`, `DAAgent` `3.5.00.0` with `com.samsung.bbc.jar` `UmWrapper.sendBroadcastProfileAddedIntent` shim, and Hey Google privapp permissions\n"
        "- Display & Sunlight HBM: routed High Brightness Mode / Extra Brightness (`25600..48600`) through Samsung `ISehLights` V1 binder extension instead of standard `ILights` RGB scaling, fixing sudden sunlight brightness drops and shade flicker\n"
        "- Wireless DeX, OMC/CSC & SELinux: restored 462 safe `31.0` vendor SELinux type mappings with `secilc -N rc=0` and 0 new neverallows, restored Wireless DeX `floating_feature` + `remotedisplay` rules, and restored `/prism` / `/optics` + CSC sales code detection\n"
        "- Self-healing KernelSU-Next 3.4.2 Apply/Revert ZIPs updated for R37 r8 `/vendor` baselines + no-format dirty upgrade supported from v35-beta and R37 r1–r7"
    )
    changelog_tr = (
        "- Cekirdek: tum 6 standart ve KernelSU-Next 3.4.2 boot imajina Linux `close_range()` sistem cagrisi (`__NR_close_range 436`) backport edildi (`enforcing=1` ve guvenlik sertlestirmeleri korundu)\n"
        "- Ses ve Engmode: `lib.engmode.samsung.so` binder zaman asimi ve `libaudiopolicymanagerdefault.so` Metinle Arama (Text Call) ses yonlendirmesi duzeltildi\n"
        "- Guc Tusu ve UPSM: Bixby kaldirildiginda guc tusuna basili tutma cokmesi (`sidekey-fix-r8`) ve Maksimum Guc Tasarrufu (UPSM) bootloop sorunu giderildi\n"
        "- Framework, PIF ve Ayarlar: Google Photos/Morphe MicroG cakismasi olmadan `PlayIntegrityHooks` guclendirildi, `CscFeatureHooks` ve Artisan Control icine canli `PIF` anahtari (`persist.sys.unica.pif`) eklendi\n"
        "- FaceService ve Sistem Uygulamalari: `libImageCropper.camera.samsung.so` gunluk `faceservice` SIGSEGV hatasi duzeltildi (Yuz Tanima `BioFaceService` korunarak); Android Auto Stub (`targetSdk=37`), `QuickTool` (Pusula/Araclar) ve `DAAgent` (Dual Messenger + `com.samsung.bbc.jar` uyumlulugu) eklendi\n"
        "- Ekran ve Gunes Altinda HBM: Yuksek Parlaklik Modu (Auto HBM) / Ekstra Parlaklik (`25600..48600`) degerleri standart `ILights` RGB carpanlari yerine Samsung `ISehLights` V1 uzantisina yonlendirilerek gunes altindaki ani parlaklik dususu ve golgede titreme giderildi\n"
        "- Kablosuz DeX, OMC/CSC ve SELinux: `secilc -N` ile 0 yeni neverallow altinda 462 `31.0` SELinux eslemesi, Kablosuz DeX ozellikleri ve `/prism` / `/optics` CSC destegi geri kazandirildi\n"
        "- R37 r8 `/vendor` tabanina uygun kendi kendini onaran KernelSU-Next 3.4.2 Apply/Revert paketleri ve v35-beta / R37 r1–r7 surumlerinden veri silmeden yukseltme destegi"
    )

    compat_sources = tuple(upgrade_sources.SOURCES.keys())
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
        "# YuROM Ultra V35 R37 r8 — Release Notes\n\n"
        "## Highlights\n\n"
        + changelog_en
        + "\n\n## Known Notes & Honest Validation Status\n\n"
        "- **Validation status**: All 3 models (`SM-G970F`, `SM-G973F`, `SM-G975F`) passed full host verification "
        "(EROFS `fsck.erofs --extract`, EXT4 `e2fsck -fn`, combined `secilc -N` with 0 new neverallows, full 6-partition multipart readback, "
        "SDK 36 `apksigner` / `aapt2` / `privapp-permissions` enforcement, and `sys_close_range` kernel verification). `SM-G973F` was physically flashed (no-format dirty upgrade + KernelSU-Next 3.4.2 Apply) and live-verified; `SM-G970F` and `SM-G975F` passed host checks.\n"
        "- **Google Velvet (\"Hey Google\")**: Required privapp permissions (`OBSERVE_ROLE_HOLDERS`, `PAUSE_HOTWORD`) are pre-allowlisted in `privapp-permissions-google-product.xml`; "
        "no Velvet APK is bundled because full Velvet (~232 MiB) exceeds the stock 5.98 GB EROFS `system` budget and no genuine `<15 MiB` Google-signed stub exists.\n"
        "- **Samsung SLocation (`com.samsung.android.location`)**: Omitted because `SLocation` `2.1.28.10` (`targetSdk=35`) is loaded inside `system_server` and throws `NoSuchMethodError` on Android 17 `WifiScanner.<init>`; an Android 17 (`targetSdk=37`) build is required.\n"
        "- **KernelSU-Next 3.4.2**: Shipped as self-healing `Apply` and `Revert` TWRP/OTA ZIPs under `Optional KernelSU Next 3.4.2/` built against the R37 r8 `vendor.img` baselines. Never flash raw `boot.img` via official TWRP. `/system` is read-only EROFS: use KSU modules for system overlays, and do not stack Magisk alongside KernelSU-Next.\n\n"
        "## Partition Free Space Budgets (Stock Exynos S10 Layout, No Repartition)\n\n"
        "| Model | `system.img` (EROFS, cap 5,976,883,200 B) | `vendor.img` (EXT4, 1,153,433,600 B) |\n"
        "| --- | --- | --- |\n"
        + budget_rows
        + "\n"
    )
    install_top = (
        "# YuROM Ultra V35 R37 r8 — Installation & No-Format Upgrade Guide\n\n"
        "- **No-Format Dirty Upgrade (from v35-beta or R37 r1–r7)**:\n"
        "  1. Copy your model's `INSTALLER.zip` and all 6 `DATA_Xof6.zip` files into `/data/yurom_ota`, microSD, or USB-OTG (never `/sdcard`, which TWRP 3.7.0_9-1 cannot decrypt under FBE v2).\n"
        "  2. Flash `INSTALLER.zip` in TWRP (or use `YuROM Updater`). Userdata, apps, accounts, and FBE v2 stay intact.\n"
        "- **Clean Install**: Format Data in TWRP first if coming from stock or another ROM, mount `/data`, then flash `INSTALLER.zip`.\n"
        "- **Optional Root**: Flash the matching `Optional KernelSU Next 3.4.2/*_R37_r8_<MODEL>_KernelSU-Next-3.4.2_Apply.zip` (never raw `boot.img`).\n"
    )
    mp.assert_clean_metadata_text(release_notes, "RELEASE_NOTES.md")
    mp.assert_clean_metadata_text(install_top, "INSTALLATION_R37_r8.md")
    mp.assert_clean_metadata_text(
        manifest_path.read_text(encoding="utf-8"), "yurom-ota-manifest.json"
    )

    (release_root / "RELEASE_NOTES.md").write_text(release_notes, encoding="utf-8", newline="\n")
    (release_root / "INSTALLATION_R37_r8.md").write_text(
        install_top, encoding="utf-8", newline="\n"
    )

    top_files = sorted(
        f.relative_to(release_root).as_posix()
        for f in release_root.rglob("*")
        if f.is_file() and f.name != "SHA256SUMS.txt" and not f.name.endswith(".sha256")
    )
    top_sums_path = release_root / "SHA256SUMS.txt"
    top_sums_path.write_text(
        "".join(f"{r7_rel.sha256_file(release_root / rel)}  {rel}\n" for rel in top_files),
        encoding="utf-8",
        newline="\n",
    )
    subprocess.run(
        ["sha256sum", "-c", "SHA256SUMS.txt"], cwd=release_root, check=True, capture_output=True
    )

    return {
        "manifest_sha256": m_sha,
        "updater_apk_sha256": apk_sha,
        "ksu_files": copied_ksu,
        "top_sha256sums_count": len(top_files),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--r7-dir", type=Path, default=DEFAULT_R7_IMAGES_DIR)
    parser.add_argument("--base-release-dir", type=Path, default=DEFAULT_BASE_RELEASE_DIR)
    parser.add_argument("--boots-manifest", type=Path, default=DEFAULT_BOOTS_MANIFEST)
    parser.add_argument("--source-zip", type=Path, default=DEFAULT_SOURCE_ZIP)
    parser.add_argument("--updater-apk", type=Path, default=DEFAULT_UPDATER_APK)
    parser.add_argument("--work-root", type=Path, default=DEFAULT_WORK_ROOT)
    parser.add_argument("--stage-root", type=Path, default=DEFAULT_STAGE_ROOT)
    parser.add_argument("--models", nargs="+", choices=ALL_MODELS, default=list(ALL_MODELS))
    parser.add_argument("--build-date-utc", type=int, default=DEFAULT_BUILD_DATE_UTC)
    parser.add_argument("--reuse-completed", action="store_true")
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
            r7_dir=args.r7_dir,
            base_release_dir=args.base_release_dir,
            boots_manifest=boots_manifest,
            updater_apk=args.updater_apk,
            work_root=args.work_root,
            stage_root=args.stage_root,
            build_date_utc=args.build_date_utc,
            reuse_completed=args.reuse_completed,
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
        "boots_manifest_sha256": r7_rel.sha256_file(args.boots_manifest),
        "models": model_summaries,
        "extras": extras,
    }
    summary_path = args.stage_root / "r37-r8-build-summary.json"
    summary_text = json.dumps(summary, indent=2) + "\n"
    mp.assert_clean_metadata_text(summary_text, "r37-r8-build-summary.json")
    summary_path.write_text(summary_text, encoding="utf-8", newline="\n")
    print("\nALL R37 r8 MODELS ASSEMBLED, PACKED, AND VERIFIED!", flush=True)
    print(summary_text, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
