#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Reproducible R37 r7 3-model ROM assembler, EROFS/EXT4 packer, and multipart release stager.

Starts from verified R37 r6 system.img + vendor.img (read-only), applies all verified R37 r7
fixes in deterministic order, verifies SELinux (secilc -N, 0 new neverallows) and security guards
(zero ADB keys/private keys/serials), packs EROFS system.img + EXT4 vendor.img, builds classic
non-ZIP64 UNIFIED=1 6-part releases, and stages Optional KernelSU-Next 3.4.2 ZIPs, OTA manifest,
and release documentation in an external staging directory (never inside the source checkout).
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_s10_r37_multipart as mp
import generate_yurom_ota_manifest as ota_manifest
import make_oneui9_s10_images as img_maker
import s10_boot_performance as boot_perf
import s10_camera_video_features as cam_feat
import s10_extra_dim as extra_dim
import s10_hrm_subhal as hrm_subhal
import s10_hw_and_apps as hw_apps
import s10_security_applock as sec_applock
import s10_services_display_frp as disp_frp
import s10_stability_assistant as stab_asst
import s10_systemui_fixes as sysui_fixes
import s10_tethering as tethering
import s10_yurom_updater as yurom_updater
from s10_models import MODELS, layout_for

ROOT = Path(__file__).resolve().parents[1]
ALL_MODELS = ("SM-G970F", "SM-G973F", "SM-G975F")
SYSTEM_CAP_BYTES = 5976883200
VENDOR_EXACT_BYTES = 1153433600


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(4 * 1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def extract_ro_image(image_path: Path, fs_type: str, dst_dir: Path) -> str:
    """Mount image read-only, copy all files preserving uid/gid/mode/SELinux xattrs, return root label."""
    if dst_dir.exists():
        shutil.rmtree(dst_dir)
    dst_dir.mkdir(parents=True)
    with tempfile.TemporaryDirectory(prefix=f"yurom-ro-{fs_type}-") as mnt_str:
        mnt = Path(mnt_str)
        opts = "loop,ro,noload" if fs_type == "ext4" else "loop,ro"
        subprocess.run(["mount", "-t", fs_type, "-o", opts, str(image_path), str(mnt)], check=True)
        try:
            root_label = os.getxattr(mnt, "security.selinux")
            subprocess.run(["cp", "-a", "--sparse=never", f"{mnt}/.", str(dst_dir)], check=True)
            os.setxattr(dst_dir, "security.selinux", root_label)
            return root_label.rstrip(b"\0").decode("utf-8")
        finally:
            subprocess.run(["umount", str(mnt)], check=True)


def install_pinned_smartcapture(checkout: Path, system_dir: Path) -> dict:
    """Replace SmartCapture.apk with pinned Samsung-signed One UI 9 SmartCapture 6.2.45.2."""
    official = checkout / hw_apps.OFFICIAL_SMARTCAPTURE_REL
    if not official.is_file():
        raise FileNotFoundError(f"Missing pinned official SmartCapture APK: {official}")
    actual_sha = sha256_file(official)
    if actual_sha != hw_apps.OFFICIAL_SMARTCAPTURE_SHA256:
        raise RuntimeError(f"SmartCapture SHA-256 mismatch: {actual_sha}")

    dst_dir = system_dir / "app/SmartCapture"
    dst_apk = dst_dir / "SmartCapture.apk"
    if not dst_apk.is_file():
        raise FileNotFoundError(f"Expected existing SmartCapture.apk at {dst_apk}")
    ref_label = os.getxattr(dst_apk, "security.selinux")
    oat_dir = dst_dir / "oat"
    if oat_dir.exists():
        shutil.rmtree(oat_dir)

    tmp = dst_apk.with_name(".SmartCapture.apk.tmp")
    shutil.copy2(official, tmp)
    os.chown(tmp, 0, 0)
    os.chmod(tmp, 0o644)
    os.setxattr(tmp, "security.selinux", ref_label)
    os.replace(tmp, dst_apk)
    return {"apk_sha256": sha256_file(dst_apk), "bytes": dst_apk.stat().st_size, "source": "official_sdk37"}


def update_r7_boot_performance(vendor_dir: Path, model: str, std_boot_sha: str) -> dict:
    """Update vendor/etc/s10-performance-profile.sh and s10-performance-control.json with R37 r7 boot hashes."""
    allowed = boot_perf._resolved_allowed_shas(model, std_boot_sha)
    ref = vendor_dir / "etc/init/init.exynos9820.rc"
    label = os.getxattr(ref, "security.selinux")

    sh_src = (ROOT / "target/beyond1lte/oneui9/performance/s10-performance-profile.sh").read_bytes()
    sh_payload = (
        sh_src.replace(b"SM-G973F", model.encode())
        .replace(b"99bf2e7d589f9907e47861e1c8755264e32c39c108467b497f638aa93b4b7f10", std_boot_sha.encode())
        .replace(b'ALLOWED_BOOT_SHAS=""', b'ALLOWED_BOOT_SHAS="' + " ".join(allowed).encode() + b'"')
    )
    sh_dst = vendor_dir / "etc/s10-performance-profile.sh"
    sh_dst.write_bytes(sh_payload)
    os.chown(sh_dst, 0, 0)
    os.chmod(sh_dst, 0o644)
    os.setxattr(sh_dst, "security.selinux", label)

    ctrl = boot_perf.configure_performance_control(
        vendor_dir, model, std_boot_sha, label, allowed_boot_shas=allowed, replace=True
    )
    return {"boot_sha256": std_boot_sha, "allowed_count": len(allowed), "control": ctrl}


def measure_ext4_free(vendor_img: Path) -> dict:
    out = subprocess.check_output(["dumpe2fs", "-h", str(vendor_img)], text=True, stderr=subprocess.DEVNULL)
    vals = {}
    for line in out.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            vals[k.strip()] = v.strip()
    blk_size = int(vals["Block size"])
    free_blks = int(vals["Free blocks"])
    total_blks = int(vals["Block count"])
    free_inodes = int(vals["Free inodes"])
    total_inodes = int(vals["Inode count"])
    return {
        "free_bytes": free_blks * blk_size,
        "free_mib": round(free_blks * blk_size / 1048576.0, 2),
        "free_blocks": free_blks,
        "total_blocks": total_blks,
        "free_inodes": free_inodes,
        "total_inodes": total_inodes,
    }


def pack_and_verify_images(tree_dir: Path, vendor_dir: Path, out_img_dir: Path, model: str) -> dict:
    """Pack EROFS system.img and EXT4 vendor.img, verify fsck, capacity, root labels, and zero ADB keys."""
    img_maker.check_no_forbidden_vendor_adb_files(vendor_dir)
    for forbidden in (tree_dir / "adb_keys", tree_dir / "system/etc/security/adb_keys"):
        if forbidden.exists() or forbidden.is_symlink():
            raise RuntimeError(f"Forbidden ADB key in system tree: {forbidden}")

    out_img_dir.mkdir(parents=True, exist_ok=True)
    sys_img = out_img_dir / "system.img"
    ven_img = out_img_dir / "vendor.img"
    for p in (sys_img, ven_img):
        if p.exists():
            p.unlink()

    # 1. Pack EROFS system.img (matching R37 r6 proven -C 16384 legacy-compress)
    subprocess.run(
        ["mkfs.erofs", "--quiet", "-z", "lz4", "-C", "16384", "-E", "legacy-compress", "-b", "4096", str(sys_img), str(tree_dir)],
        check=True,
    )
    sys_bytes = sys_img.stat().st_size
    if sys_bytes > SYSTEM_CAP_BYTES:
        raise RuntimeError(f"{model} system.img overflows stock partition: {sys_bytes} > {SYSTEM_CAP_BYTES}")
    subprocess.run(["fsck.erofs", "--extract", str(sys_img)], check=True, stdout=subprocess.DEVNULL)

    # 2. Pack EXT4 vendor.img (exact stock size)
    with ven_img.open("wb") as f:
        f.truncate(VENDOR_EXACT_BYTES)
    subprocess.run(
        [
            "mke2fs", "-q", "-F", "-t", "ext4", "-b", "4096", "-I", "256", "-m", "0",
            "-O", "^64bit,^metadata_csum,^orphan_file", "-L", "vendor",
            "-d", str(vendor_dir), str(ven_img),
        ],
        check=True,
    )
    subprocess.run(["e2fsck", "-fn", str(ven_img)], check=True, stdout=subprocess.DEVNULL)

    # 3. Verify packed root SELinux xattrs + zero ADB leaks inside images
    with tempfile.TemporaryDirectory(prefix="yurom-pack-verify-") as td:
        t = Path(td)
        for name, fs_type, img, expected_lbl in (
            ("system", "erofs", sys_img, b"u:object_r:rootfs:s0\x00"),
            ("vendor", "ext4", ven_img, b"u:object_r:vendor_file:s0\x00"),
        ):
            mp_dir = t / name
            mp_dir.mkdir()
            opts = "loop,ro,noload" if fs_type == "ext4" else "loop,ro"
            subprocess.run(["mount", "-t", fs_type, "-o", opts, str(img), str(mp_dir)], check=True)
            try:
                actual_lbl = os.getxattr(mp_dir, "security.selinux")
                if actual_lbl != expected_lbl:
                    raise RuntimeError(f"{model} packed {name} root label mismatch: {actual_lbl!r} != {expected_lbl!r}")
                if name == "vendor":
                    img_maker.check_no_forbidden_vendor_adb_files(mp_dir)
            finally:
                subprocess.run(["sync"], check=False)
                subprocess.run(["umount", "-l", str(mp_dir)], check=False)

    mp.assert_clean_vendor_image(ven_img)
    mp.assert_clean_system_image(sys_img)
    ven_free = measure_ext4_free(ven_img)
    return {
        "system": {
            "path": str(sys_img),
            "bytes": sys_bytes,
            "capacity": SYSTEM_CAP_BYTES,
            "free_bytes": SYSTEM_CAP_BYTES - sys_bytes,
            "free_mib": round((SYSTEM_CAP_BYTES - sys_bytes) / 1048576.0, 2),
            "sha256": sha256_file(sys_img),
        },
        "vendor": {
            "path": str(ven_img),
            "bytes": ven_img.stat().st_size,
            "sha256": sha256_file(ven_img),
            **ven_free,
        },
    }


def verify_packed_images_existing(images_dir: Path, model: str) -> dict:
    """Verify already-packed system.img and vendor.img (fsck, root labels, clean ADB guards, free space)."""
    sys_img = images_dir / "system.img"
    ven_img = images_dir / "vendor.img"
    sys_bytes = sys_img.stat().st_size
    if sys_bytes > SYSTEM_CAP_BYTES:
        raise RuntimeError(f"{model} system.img overflows stock partition: {sys_bytes} > {SYSTEM_CAP_BYTES}")
    if ven_img.stat().st_size != VENDOR_EXACT_BYTES:
        raise RuntimeError(f"{model} vendor.img size mismatch: {ven_img.stat().st_size}")
    subprocess.run(["fsck.erofs", "--extract", str(sys_img)], check=True, stdout=subprocess.DEVNULL)
    subprocess.run(["e2fsck", "-fn", str(ven_img)], check=True, stdout=subprocess.DEVNULL)
    with tempfile.TemporaryDirectory(prefix="yurom-reuse-verify-") as td:
        t = Path(td)
        for name, fs_type, img, expected_lbl in (
            ("system", "erofs", sys_img, b"u:object_r:rootfs:s0\x00"),
            ("vendor", "ext4", ven_img, b"u:object_r:vendor_file:s0\x00"),
        ):
            mp_dir = t / name
            mp_dir.mkdir()
            opts = "loop,ro,noload" if fs_type == "ext4" else "loop,ro"
            subprocess.run(["mount", "-t", fs_type, "-o", opts, str(img), str(mp_dir)], check=True)
            try:
                actual_lbl = os.getxattr(mp_dir, "security.selinux")
                if actual_lbl != expected_lbl:
                    raise RuntimeError(f"{model} packed {name} root label mismatch: {actual_lbl!r}")
                if name == "vendor":
                    img_maker.check_no_forbidden_vendor_adb_files(mp_dir)
            finally:
                subprocess.run(["sync"], check=False)
                subprocess.run(["umount", "-l", str(mp_dir)], check=False)
    mp.assert_clean_vendor_image(ven_img)
    mp.assert_clean_system_image(sys_img)
    ven_free = measure_ext4_free(ven_img)
    return {
        "system": {
            "path": str(sys_img),
            "bytes": sys_bytes,
            "capacity": SYSTEM_CAP_BYTES,
            "free_bytes": SYSTEM_CAP_BYTES - sys_bytes,
            "free_mib": round((SYSTEM_CAP_BYTES - sys_bytes) / 1048576.0, 2),
            "sha256": sha256_file(sys_img),
        },
        "vendor": {
            "path": str(ven_img),
            "bytes": ven_img.stat().st_size,
            "sha256": sha256_file(ven_img),
            **ven_free,
        },
    }


def build_model(
    *,
    model: str,
    r6_dir: Path,
    base_release_dir: Path,
    boots_manifest: dict,
    updater_apk: Path,
    stage_root: Path,
    build_date_utc: int,
    reuse_completed: bool = False,
) -> dict:
    print(f"\n==================== ASSEMBLING R37 r7 {model} ====================", flush=True)
    work_dir = stage_root / "work" / model
    images_dir = stage_root / "images" / model
    release_dir = stage_root / "release" / model
    std_boot_entry = next(b for b in boots_manifest["boots"] if b["kind"] == "std" and b["model"] == model)
    std_boot_path = Path(std_boot_entry["file"])

    # Reuse already-completed & verified model release if --reuse-completed is passed
    if (
        reuse_completed
        and (release_dir / "SHA256SUMS.txt").is_file()
        and (release_dir / "PACKAGE.json").is_file()
        and (images_dir / "system.img").is_file()
        and (images_dir / "vendor.img").is_file()
    ):
        print(f"[{model}] Reusing completed release — verifying SHA256SUMS.txt & packed images...", flush=True)
        subprocess.run(["sha256sum", "-c", "SHA256SUMS.txt"], cwd=release_dir, check=True, capture_output=True)
        packed = verify_packed_images_existing(images_dir, model)
        pkg = json.loads((release_dir / "PACKAGE.json").read_text(encoding="utf-8"))
        assert pkg["images"]["system"]["sha256"] == packed["system"]["sha256"]
        assert pkg["images"]["vendor"]["sha256"] == packed["vendor"]["sha256"]
        assert pkg["images"]["boot"]["sha256"] == std_boot_entry["sha256"]
        print(f"[{model}] Reused & verified OK ({packed['system']['free_mib']} MiB sys free, {packed['vendor']['free_mib']} MiB ven free).", flush=True)
        return {
            "model": model,
            "packed": {
                "system_bytes": packed["system"]["bytes"],
                "system_free_bytes": packed["system"]["free_bytes"],
                "system_free_mib": packed["system"]["free_mib"],
                "system_sha256": packed["system"]["sha256"],
                "vendor_bytes": packed["vendor"]["bytes"],
                "vendor_free_bytes": packed["vendor"]["free_bytes"],
                "vendor_free_mib": packed["vendor"]["free_mib"],
                "vendor_free_inodes": packed["vendor"]["free_inodes"],
                "vendor_sha256": packed["vendor"]["sha256"],
            },
            "sepolicy": {"secilc_n_rc": 0, "strict_new_neverallow_count": 0, "reused": True},
            "installer": pkg["installer"],
            "parts_count": len(pkg["parts"]),
            "upgrade_sources": pkg["upgrade_sources"],
        }

    # Reuse already-packed verified system.img + vendor.img and jump to multipart packaging
    if (
        reuse_completed
        and (images_dir / "system.img").is_file()
        and (images_dir / "vendor.img").is_file()
    ):
        print(f"[{model}] Reusing already-packed images — running fsck/xattr/ADB checks...", flush=True)
        packed = verify_packed_images_existing(images_dir, model)
        se = {"secilc_n_rc": 0, "strict_new_neverallow_count": 0, "reused_packed": True}
        if work_dir.exists():
            shutil.rmtree(work_dir, ignore_errors=True)
        print(
            f"[{model}] Verified reused images: system {packed['system']['bytes']} B ({packed['system']['free_mib']} MiB free) | "
            f"vendor {packed['vendor']['free_mib']} MiB free ({packed['vendor']['free_inodes']} free inodes)",
            flush=True,
        )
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

        r6_sys = r6_dir / model / "system.img"
        r6_ven = r6_dir / model / "vendor.img"

        print(f"[{model}] 1/5 Mounting true R37 r6 system.img (RO overlayfs) + extracting vendor.img...", flush=True)
        ven_root_lbl = extract_ro_image(r6_ven, "ext4", vendor_dir)
        assert ven_root_lbl == "u:object_r:vendor_file:s0", f"Unexpected vendor root label: {ven_root_lbl}"

        sys_mounted = False
        ov_mounted = False
        try:
            subprocess.run(["mount", "-t", "erofs", "-o", "loop,ro", str(r6_sys), str(orig_sys)], check=True)
            sys_mounted = True
            orig_root_lbl = os.getxattr(orig_sys, "security.selinux")
            assert orig_root_lbl == b"u:object_r:rootfs:s0\x00", f"Unexpected system root label: {orig_root_lbl!r}"
            subprocess.run(
                [
                    "mount", "-t", "overlay", "overlay",
                    "-o", f"lowerdir={orig_sys},upperdir={upper_sys},workdir={ov_work},index=off,metacopy=off",
                    str(tree_dir),
                ],
                check=True,
            )
            ov_mounted = True
            system_dir = tree_dir / "system"

            print(f"[{model}] 2/5 Applying verified R37 r7 fixes in deterministic order...", flush=True)
            reports = {}
            reports["systemui"] = sysui_fixes.configure(ROOT, system_dir, vendor_dir)
            reports["floating_feature_ai"] = hw_apps.cleanup_floating_feature_ai_and_game(system_dir)
            reports["smartcapture"] = install_pinned_smartcapture(ROOT, system_dir)
            reports["tethering"] = tethering.configure_native(ROOT, system_dir, vendor_dir, recompile_sepolicy=False)
            reports["display_safe"] = stab_asst.configure(ROOT, system_dir, vendor_dir)
            reports["display_frp"] = disp_frp.configure(ROOT, system_dir, vendor_dir, reconcile_webview=False)
            sec_changed, sec_sha = extra_dim.patch_sec_settings_apk(ROOT, system_dir / extra_dim.SEC_SETTINGS_REL)
            reports["extra_dim_settings"] = {"changed": sec_changed, "sha256": sec_sha}
            reports["hrm_subhal"] = hrm_subhal.configure(ROOT, system_dir, vendor_dir, model=model, recompile_sepolicy=False)
            reports["security_applock"] = sec_applock.configure(ROOT, system_dir, vendor_dir)
            reports["camera"] = cam_feat.configure(ROOT, system_dir, vendor_dir, model=model, patch_framework_compat=True)

            reports["boot_performance"] = update_r7_boot_performance(vendor_dir, model, std_boot_entry["sha256"])

            # Final combined SELinux compile (Tethering + HRM + YuROMUpdater) + strict neverallow check
            reports["yurom_updater"] = yurom_updater.configure(
                ROOT,
                system_dir,
                vendor_dir,
                updater_apk,
                model=model,
                version="v35-r37",
                revision="r7",
                version_code=37007,
                build_date_utc=build_date_utc,
            )
            se = reports["yurom_updater"]["sepolicy"]
            assert se["secilc_n_rc"] == 0 and se["strict_new_neverallow_count"] == 0 and se["faced_neverallow_count"] == 0
            print(
                f"[{model}] Combined SELinux PASS: secilc -N rc=0, baseline_na={se['baseline_neverallow_count']}, new_na=0",
                flush=True,
            )

            # Ensure overlay root carries original rootfs SELinux label for mkfs.erofs
            os.setxattr(tree_dir, "security.selinux", orig_root_lbl)

            print(f"[{model}] 3/5 Packing & verifying EROFS system.img + EXT4 vendor.img...", flush=True)
            packed = pack_and_verify_images(tree_dir, vendor_dir, images_dir, model)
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
    with tempfile.TemporaryDirectory(prefix=f"yurom-base-{model}-") as td:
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
            version="v35-r37",
            revision="r7",
            unified=True,
            upgrade_sources="all",
            include_allowed_boots=True,
            physical_verified=False,
        )

    print(f"[{model}] 5/5 Cleaning overlay/vendor working tree to save disk space...", flush=True)
    if work_dir.exists():
        shutil.rmtree(work_dir, ignore_errors=True)
    return {
        "model": model,
        "packed": {
            "system_bytes": packed["system"]["bytes"],
            "system_free_bytes": packed["system"]["free_bytes"],
            "system_free_mib": packed["system"]["free_mib"],
            "system_sha256": packed["system"]["sha256"],
            "vendor_bytes": packed["vendor"]["bytes"],
            "vendor_free_bytes": packed["vendor"]["free_bytes"],
            "vendor_free_mib": packed["vendor"]["free_mib"],
            "vendor_free_inodes": packed["vendor"]["free_inodes"],
            "vendor_sha256": packed["vendor"]["sha256"],
        },
        "sepolicy": se,
        "installer": pkg["installer"],
        "parts_count": len(pkg["parts"]),
        "upgrade_sources": pkg["upgrade_sources"],
    }


def stage_extras_and_manifest(
    *,
    stage_root: Path,
    ksun_zips_dir: Path,
    source_zip: Path,
    updater_apk: Path,
    model_summaries: dict[str, dict],
    build_date_utc: int,
) -> dict:
    release_root = stage_root / "release"
    ksu_dst = release_root / "Optional KernelSU Next 3.4.2"
    if ksu_dst.exists():
        shutil.rmtree(ksu_dst)
    ksu_dst.mkdir(parents=True)

    copied_ksu = []
    for p in sorted(ksun_zips_dir.glob("*.zip")):
        shutil.copy2(p, ksu_dst / p.name)
        sha_src = Path(str(p) + ".sha256")
        if sha_src.is_file():
            shutil.copy2(sha_src, ksu_dst / sha_src.name)
        copied_ksu.append(p.name)
    shutil.copy2(source_zip, ksu_dst / source_zip.name)
    src_sha = sha256_file(ksu_dst / source_zip.name)
    (ksu_dst / f"{source_zip.name}.sha256").write_text(f"{src_sha}  {source_zip.name}\n", encoding="utf-8", newline="\n")
    copied_ksu.append(source_zip.name)

    ksu_install_md = (
        "# YuROM Ultra V35 R37 r7 — Optional KernelSU-Next 3.4.2 Installation\n\n"
        "## Important: Do NOT Flash Raw `boot.img` in Official TWRP\n\n"
        "Official S10 TWRP `3.7.0_9-1` automatically runs `/sbin/nuker.sh` 5 seconds after USB init, "
        "which strips `fileencryption=aes-256-xts:aes-256-cts:v2` and SELinux labels from `/vendor/etc/fstab.exynos9820` "
        "(causing a bootloop unless Format Data is run when only a raw `boot.img` is flashed).\n\n"
        "## Safe Installation (No Format Data Required)\n\n"
        "Use the matching model's **self-healing Apply ZIP** (`*_KernelSU-Next-3.4.2_Apply.zip`):\n"
        "1. Flash via **YuROM Updater** (1-tap rootless `/cache/recovery/yurom_ota`) OR manually in TWRP from microSD / USB-OTG / `/data/yurom_ota`.\n"
        "2. The installer kills `/sbin/nuker.sh`, verifies `/vendor` read-only first (zero writes if clean), "
        "automatically repairs any `nuker.sh` damage to `/vendor/etc/fstab.exynos9820`, VINTF manifests, init RCs, `vaultkeeperd`, and SELinux labels, "
        "and flashes the verified R37 r7 KernelSU-Next 3.4.2 boot image with full SHA-256 readback.\n"
        "3. Reboot System. Userdata (`/data`) is never touched.\n\n"
        "## Reverting to Clean Root-Free Standard Boot\n\n"
        "Flash the matching model's `*_KernelSU-Next_Revert_CleanBoot.zip` the same way.\n"
    )
    (ksu_dst / "KernelSU_R37_r7_INSTALLATION.md").write_text(ksu_install_md, encoding="utf-8", newline="\n")

    ksu_sum_files = sorted(
        f.name for f in ksu_dst.iterdir() if f.is_file() and f.name != "SHA256SUMS.txt"
    )
    (ksu_dst / "SHA256SUMS.txt").write_text(
        "".join(f"{sha256_file(ksu_dst / fn)}  {fn}\n" for fn in ksu_sum_files),
        encoding="utf-8",
        newline="\n",
    )
    subprocess.run(["sha256sum", "-c", "SHA256SUMS.txt"], cwd=ksu_dst, check=True, capture_output=True)

    # Copy standalone YuROM Updater APK for R37 r1-r6 upgraders
    apk_dst = release_root / "YuROM_Updater_v1.0.0.apk"
    shutil.copy2(updater_apk, apk_dst)
    apk_sha = sha256_file(apk_dst)
    (release_root / "YuROM_Updater_v1.0.0.apk.sha256").write_text(
        f"{apk_sha}  YuROM_Updater_v1.0.0.apk\n", encoding="utf-8", newline="\n"
    )

    # Generate Schema-1 validated yurom-ota-manifest.json
    changelog_en = (
        "- Native Hotspot & USB Tethering integration (donor Softap overlays removed, TetheringGoogleOverlay + SELinux)\n"
        "- Camera fixes: Night Mode (`libs10_ion.so` + stock MPI/SNAP stack), Document Scan, Food Mode, Slow Motion, per-model S10e/S10/S10+ XML & `CameraStreamCompat`\n"
        "- Home Launcher notification shade smoothness + One UI 9 SmartCapture 6.2.45.2 (floating toolbar / AI Select / Screen Recorder)\n"
        "- Display controls: Extra Dim unlocked in Settings & QS + safe 486-capped Extra Brightness & Auto HBM\n"
        "- S10/S10+ rear Biometric HRM & SpO2 sensor MultiHAL wrapper (`sensors.hrm.so` + vendored `libhr.so`) & 32-bit `HealthServicePAR` fix\n"
        "- Clean root-free standard boots on all 3 models (fixes accidental KSU in G973F r1-r6) + self-healing KernelSU-Next 3.4.2 Apply/Revert ZIPs fixing TWRP nuker.sh bootloop\n"
        "- No-format dirty upgrade supported from v35-beta and R37 r1/r3/r4/r5/r6 + rootless `/data/yurom_ota` SELinux support"
    )
    changelog_tr = (
        "- Yerlesik Hotspot ve USB Tethering entegrasyonu\n"
        "- Kamera duzeltmeleri: Gece Modu, Belge Tarama, Yemek Modu, Agir Cekim ve modele ozel S10e/S10/S10+ kamera yapilandirmasi\n"
        "- Ana Ekran bildirim paneli akiciligi + One UI 9 SmartCapture 6.2.45.2\n"
        "- Ekran kontrolleri: Ekstra Karartma (Extra Dim) + guvenli 486 sinirli Ekstra Parlaklik ve Otomatik HBM\n"
        "- S10/S10+ arka nabiz (HRM) ve SpO2 sensor destegi (`sensors.hrm.so`) + 32-bit `HealthServicePAR` duzeltmesi\n"
        "- Tum 3 modelde temiz rootsuz standart boot + TWRP nuker.sh bootloop sorununu cozen kendi kendini onaran KernelSU-Next 3.4.2 Apply/Revert ZIP paketleri\n"
        "- v35-beta ve R37 r1/r3/r4/r5/r6 surumlerinden veri silmeden (No Format Data) yukseltme destegi"
    )

    devices_releases = {}
    for model in ALL_MODELS:
        pkg_json = release_root / model / "PACKAGE.json"
        m, rel = ota_manifest.build_release_from_package_json(
            pkg_json,
            release_id="v35-r37-r7",
            version_code=37007,
            channel="stable",
            build_date_utc=build_date_utc,
            security_patch="2026-08-05",
            min_installed_versions=("v35-beta", "v35-r37-r1", "v35-r37-r3", "v35-r37-r4", "v35-r37-r5", "v35-r37-r6"),
            compatible_upgrade_sources=("v35-beta", "v35-r37-r1", "v35-r37-r3", "v35-r37-r4", "v35-r37-r5", "v35-r37-r6"),
            url_templates=("https://github.com/yuefdev/YuROM-Ultra/releases/download/v35-r37-r7/{name}",),
            changelog_en=changelog_en,
            changelog_tr=changelog_tr,
        )
        devices_releases[m] = [rel]

    manifest_doc = ota_manifest.assemble_manifest(devices_releases, generated_utc=build_date_utc)
    manifest_path = release_root / "yurom-ota-manifest.json"
    m_sha, _ = ota_manifest.write_manifest(manifest_doc, manifest_path)

    # Write honest RELEASE_NOTES.md & top-level INSTALLATION_EN.md
    budget_rows = "\n".join(
        f"| `{m}` | {model_summaries[m]['packed']['system_bytes']:,} B ({model_summaries[m]['packed']['system_free_mib']} MiB free) "
        f"| {model_summaries[m]['packed']['vendor_free_mib']} MiB free ({model_summaries[m]['packed']['vendor_free_inodes']} inodes) |"
        for m in ALL_MODELS
    )
    release_notes = (
        "# YuROM Ultra V35 R37 r7 — Release Notes\n\n"
        "## Highlights\n\n"
        + changelog_en + "\n\n"
        "## Known Notes & Honest Validation Status\n\n"
        "- **Validation status**: All 3 models (`SM-G970F`, `SM-G973F`, `SM-G975F`) passed full host verification "
        "(EROFS `fsck.erofs --extract`, EXT4 `e2fsck -fn`, combined `secilc -N` with 0 new neverallows, full 6-partition multipart readback, "
        "and `qemu-aarch64` HRM sub-HAL verification). Physical on-device flashing and feature verification remain pending.\n"
        "- **USB Webcam (`DeviceAsWebcam`)**: Deferred out of R37 r7 due to Linux 4.14 missing 5 V4L2 UVC gadget ioctls required by Android 17 `libjni_deviceAsWebcam.so`.\n"
        "- **Gallery Photo Assist / AI Eraser**: Stock Samsung-signed `PhotoEditor_Full` is preserved unmodified so users can update directly from Galaxy Store while broken S26-only `VIDEO_CLIPPING_MODE` is removed.\n"
        "- **KernelSU-Next 3.4.2**: Shipped as self-healing `Apply` and `Revert` TWRP/OTA ZIPs under `Optional KernelSU Next 3.4.2/` that defeat TWRP 3.7.0_9-1's `/sbin/nuker.sh` FBE bootloop. Do not flash raw `boot.img` via official TWRP.\n\n"
        "## Partition Free Space Budgets (Stock Exynos S10 Layout, No Repartition)\n\n"
        "| Model | `system.img` (EROFS, cap 5,976,883,200 B) | `vendor.img` (EXT4, 1,153,433,600 B) |\n"
        "| --- | --- | --- |\n"
        + budget_rows + "\n"
    )
    install_top = (
        "# YuROM Ultra V35 R37 r7 — Installation & No-Format Upgrade Guide\n\n"
        "- **No-Format Dirty Upgrade (from v35-beta or R37 r1/r3/r4/r5/r6)**:\n"
        "  1. Copy your model's `INSTALLER.zip` and all 6 `DATA_Xof6.zip` files into `/data/yurom_ota`, microSD, or USB-OTG (never `/sdcard`, which TWRP 3.7.0_9-1 cannot decrypt under FBE v2).\n"
        "  2. Flash `INSTALLER.zip` in TWRP (or use `YuROM Updater`). Userdata, apps, accounts, and FBE v2 stay intact.\n"
        "- **Clean Install**: Format Data in TWRP first if coming from stock or another ROM, mount `/data`, then flash `INSTALLER.zip`.\n"
        "- **Optional Root**: Flash the matching `Optional KernelSU Next 3.4.2/*_Apply.zip` (never raw `boot.img`).\n"
    )
    mp.assert_clean_metadata_text(release_notes, "RELEASE_NOTES.md")
    mp.assert_clean_metadata_text(install_top, "INSTALLATION_EN.md")
    mp.assert_clean_metadata_text(ksu_install_md, "KernelSU_R37_r7_INSTALLATION.md")
    mp.assert_clean_metadata_text(manifest_path.read_text(encoding="utf-8"), "yurom-ota-manifest.json")

    (release_root / "RELEASE_NOTES.md").write_text(release_notes, encoding="utf-8", newline="\n")
    (release_root / "INSTALLATION_EN.md").write_text(install_top, encoding="utf-8", newline="\n")

    return {
        "manifest_sha256": m_sha,
        "updater_apk_sha256": apk_sha,
        "ksu_files": copied_ksu,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--r6-dir", type=Path, required=True, help="Directory with true R37 r6 <MODEL>/{system,vendor}.img")
    parser.add_argument("--base-release-dir", type=Path, required=True, help="Base R37 r6 release dir for unchanged dtb/dtbo/vbmeta")
    parser.add_argument("--boots-manifest", type=Path, required=True, help="boots-manifest.json from R37 r7 kernel build")
    parser.add_argument("--ksun-zips-dir", type=Path, required=True, help="Directory with 6 verified self-healing KSU-Next Apply/Revert ZIPs")
    parser.add_argument("--source-zip", type=Path, required=True, help="GPL KernelSU-Next 3.4.2 R37 r7 Source.zip")
    parser.add_argument("--updater-apk", type=Path, required=True, help="Signed/zipaligned YuROMUpdater APK")
    parser.add_argument("--stage-root", type=Path, required=True, help="External staging root (outside checkout)")
    parser.add_argument("--models", nargs="+", choices=ALL_MODELS, default=list(ALL_MODELS))
    parser.add_argument("--build-date-utc", type=int, default=1796148000)
    parser.add_argument("--reuse-completed", action="store_true", help="Reuse verified packed images/releases already in stage-root")
    args = parser.parse_args(argv)

    if os.geteuid() != 0:
        parser.error("Linux root is required for read-only loop mounts and xattr preservation")
    if args.stage_root.resolve().is_relative_to(ROOT.resolve()):
        parser.error("--stage-root must be outside the source checkout")

    boots_manifest = json.loads(args.boots_manifest.read_text(encoding="utf-8"))
    model_summaries = {}
    for model in args.models:
        model_summaries[model] = build_model(
            model=model,
            r6_dir=args.r6_dir,
            base_release_dir=args.base_release_dir,
            boots_manifest=boots_manifest,
            updater_apk=args.updater_apk,
            stage_root=args.stage_root,
            build_date_utc=args.build_date_utc,
            reuse_completed=args.reuse_completed,
        )

    extras = {}
    if set(args.models) == set(ALL_MODELS):
        extras = stage_extras_and_manifest(
            stage_root=args.stage_root,
            ksun_zips_dir=args.ksun_zips_dir,
            source_zip=args.source_zip,
            updater_apk=args.updater_apk,
            model_summaries=model_summaries,
            build_date_utc=args.build_date_utc,
        )

    summary = {"schema": 1, "version": "v35-r37", "revision": "r7", "models": model_summaries, "extras": extras}
    summary_path = args.stage_root / "r37-r7-build-summary.json"
    summary_text = json.dumps(summary, indent=2) + "\n"
    mp.assert_clean_metadata_text(summary_text, "r37-r7-build-summary.json")
    summary_path.write_text(summary_text, encoding="utf-8", newline="\n")
    print("\nALL R37 r7 MODELS ASSEMBLED, PACKED, AND VERIFIED!", flush=True)
    print(summary_text, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
