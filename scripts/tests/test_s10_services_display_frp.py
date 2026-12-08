#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit and candidate roundtrip tests for s10_services_display_frp."""

from __future__ import annotations

import errno
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
CHECKOUT = SCRIPTS_DIR.parent
sys.path.insert(0, str(SCRIPTS_DIR))

from build_artisan_control import dex_classes
from prepare_oneui9_s10_candidate import properties
import s10_services_display_frp as mod
import s10_webview

CANDIDATE_NAMES = (
    "yurom-sm-g973f-v35-family-r31-pde1",
    "yurom-sm-g973f-v35-camera16-enforcing-r32-pde",
)
ZIPALIGN_BIN = CHECKOUT / mod.ZIPALIGN_REL


def _compile_and_roundtrip_smali(smali_rel: str, smali_text: str) -> tuple[bytes, str]:
    """Assemble smali with Android API 35 smali and disassemble back with baksmali."""
    with tempfile.TemporaryDirectory(prefix="s10-svc-unit-") as td:
        root = Path(td)
        src_dir = root / "src"
        src_file = src_dir / smali_rel
        src_file.parent.mkdir(parents=True, exist_ok=True)
        src_file.write_text(smali_text, encoding="utf-8")

        dex_path = root / "out.dex"
        subprocess.run(
            ["smali", "a", "-a", "35", "-j", "4", "-o", str(dex_path), str(src_dir)],
            check=True,
            capture_output=True,
            text=True,
        )
        dex_bytes = dex_path.read_bytes()
        dis_dir = root / "dis"
        subprocess.run(
            ["baksmali", "d", "--debug-info", "false", "-l", "-j", "4", "-o", str(dis_dir), str(dex_path)],
            check=True,
            capture_output=True,
            text=True,
        )
        return dex_bytes, (dis_dir / smali_rel).read_text(encoding="utf-8")


def _extract_eocd_signing_trailer(apk_bytes: bytes) -> bytes:
    """Return APK Signing Block slice (between last ZIP data entry end and Central Directory)."""
    eocd = apk_bytes.rfind(b"PK\x05\x06")
    if eocd < 0 or eocd + 22 > len(apk_bytes):
        raise ValueError("Missing ZIP EOCD")
    cd_offset = int.from_bytes(apk_bytes[eocd + 16 : eocd + 20], "little")
    magic = b"APK Sig Block 42"
    pos = cd_offset - len(magic)
    if pos < 8 or apk_bytes[pos:cd_offset] != magic:
        return b""
    footer_size = int.from_bytes(apk_bytes[pos - 8 : pos], "little")
    block_start = cd_offset - footer_size - 8
    return apk_bytes[block_start:cd_offset]


def _copy_with_metadata(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)
    st = src.stat()
    os.chown(dst, st.st_uid, st.st_gid)
    os.chmod(dst, st.st_mode & 0o7777)
    try:
        selinux = os.getxattr(src, "security.selinux")
    except OSError as exc:
        if exc.errno not in (errno.ENODATA, errno.ENOTSUP):
            raise
    else:
        os.setxattr(dst, "security.selinux", selinux)


def _stage_candidate_subset(
    candidate_dir: Path,
    dest_root: Path,
    *,
    hardlink_dir: Path | None = None,
) -> tuple[Path, Path]:
    """Copy minimal candidate tree needed for configure(), optionally creating hardlinks."""
    sys_src = candidate_dir / "tree" / "system"
    ven_src = candidate_dir / "vendor"
    sys_dst = dest_root / "tree" / "system"
    ven_dst = dest_root / "vendor"

    rel_sys = [
        Path("build.prop"),
        Path("product/etc/build.prop"),
        Path("framework/services.jar"),
        Path("priv-app/SmartManager_v5/SmartManager_v5.apk"),
    ]
    wv_dir = sys_src / "product" / "app" / "WebViewGoogle64"
    for p in wv_dir.rglob("*"):
        if p.is_file():
            rel_sys.append(p.relative_to(sys_src))

    for rel in rel_sys:
        dst = sys_dst / rel
        _copy_with_metadata(sys_src / rel, dst)
        if hardlink_dir is not None and rel in (
            Path("build.prop"),
            Path("product/etc/build.prop"),
            Path("framework/services.jar"),
            Path("priv-app/SmartManager_v5/SmartManager_v5.apk"),
        ):
            anchor = hardlink_dir / "system" / rel
            anchor.parent.mkdir(parents=True, exist_ok=True)
            os.link(dst, anchor)

    ven_dst_prop = ven_dst / "build.prop"
    _copy_with_metadata(ven_src / "build.prop", ven_dst_prop)
    if hardlink_dir is not None:
        anchor = hardlink_dir / "vendor" / "build.prop"
        anchor.parent.mkdir(parents=True, exist_ok=True)
        os.link(ven_dst_prop, anchor)
    return sys_dst, ven_dst


def _create_synthetic_tree(root: Path, *, sdk: str = "37", board: str = "universal9820", model: str = "SM-G973F") -> tuple[Path, Path, Path]:
    checkout = root / "checkout"
    (checkout / mod.ZIPALIGN_REL).parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ZIPALIGN_BIN, checkout / mod.ZIPALIGN_REL)

    system = root / "tree" / "system"
    vendor = root / "vendor"
    (vendor / "build.prop").parent.mkdir(parents=True, exist_ok=True)
    (system / "product/etc").mkdir(parents=True, exist_ok=True)
    (system / "framework").mkdir(parents=True, exist_ok=True)
    (system / "priv-app/SmartManager_v5").mkdir(parents=True, exist_ok=True)

    (vendor / "build.prop").write_text(
        f"ro.board.platform={board}\nro.product.vendor.model={model}\nro.frp.pst=/dev/block/persistent\n",
        encoding="utf-8",
    )
    (system / "build.prop").write_text(
        f"ro.build.version.sdk={sdk}\nro.system.product.cpu.abilist=arm64-v8a\nro.system.product.cpu.abilist32=\n",
        encoding="utf-8",
    )
    (system / "product/etc/build.prop").write_text("ro.product.product.name=beyond1\n", encoding="utf-8")

    with zipfile.ZipFile(system / "framework/services.jar", "w") as zf:
        zf.writestr("classes.dex", b"stub")
    with zipfile.ZipFile(system / "priv-app/SmartManager_v5/SmartManager_v5.apk", "w") as zf:
        zf.writestr("classes.dex", b"stub")
    return checkout, system, vendor


class ServicesDisplayFrpUnitTests(unittest.TestCase):
    def test_backlight_adapter_clamps_compiles_and_is_idempotent(self) -> None:
        sample = (
            ".class public final Lcom/android/server/display/LocalDisplayAdapter$BacklightAdapter;\n"
            ".super Ljava/lang/Object;\n\n"
            f".method public final {mod.BACKLIGHT_METHOD}\n"
            "    .locals 3\n\n"
            "    monitor-enter p0\n\n"
            "    invoke-static {p3}, Landroid/hardware/display/DisplayManagerInternal;->convertBrightnessFloatToInt(F)I\n\n"
            "    move-result p1\n\n"
            "    const/16 p2, 0xff\n\n"
            "    if-gt p1, p2, :cond_3e\n\n"
            "    and-int/lit16 p1, p1, 0xff\n\n"
            "    shl-int/lit8 p2, p1, 0x10\n\n"
            "    const/high16 p3, -0x1000000\n\n"
            "    or-int/2addr p2, p3\n\n"
            "    shl-int/lit8 p3, p1, 0x8\n\n"
            "    or-int/2addr p2, p3\n\n"
            "    or-int/2addr p1, p2\n\n"
            "    :cond_3e\n"
            "    const/4 p2, 0x0\n\n"
            "    invoke-virtual {p0, p1, p2, p2, p2}, Lcom/android/server/lights/LightsService$LightImpl;->setLightLocked(IIII)V\n\n"
            "    monitor-exit p0\n\n"
            "    return-void\n"
            ".end method\n"
        )
        patched, changed = mod.patch_backlight_adapter_smali(sample)
        self.assertTrue(changed)
        self.assertIn("const/16 p2, 0x1e6", patched)
        self.assertIn("Ljava/lang/Math;->min(II)I", patched)
        self.assertIn("Ljava/lang/Math;->max(II)I", patched)
        self.assertIn("mul-int/lit8 p1, p1, 0x64", patched)
        self.assertIn("if-gt p1, p2, :cond_s10_hbm", patched)

        # Also verify clean upgrade from R37 r1..r6 v1 (0xff-clamped) smali.
        v1_sample = (
            ".class public final Lcom/android/server/display/LocalDisplayAdapter$BacklightAdapter;\n"
            ".super Ljava/lang/Object;\n\n"
            f".method public final {mod.BACKLIGHT_METHOD}\n"
            "    .locals 3\n\n"
            "    monitor-enter p0\n\n"
            + mod._BACKLIGHT_V1_BODY + "\n\n"
            "    monitor-exit p0\n\n"
            "    return-void\n"
            ".end method\n"
        )
        upgraded, upgraded_changed = mod.patch_backlight_adapter_smali(v1_sample)
        self.assertTrue(upgraded_changed)
        self.assertEqual(upgraded, patched)

        dex_bytes, roundtrip = _compile_and_roundtrip_smali(
            "com/android/server/display/LocalDisplayAdapter$BacklightAdapter.smali",
            patched,
        )
        self.assertTrue(dex_bytes.startswith(b"dex\n"))
        self.assertEqual(dex_classes(dex_bytes), [mod.OWNER_BACKLIGHT])
        self.assertEqual(mod.patch_backlight_adapter_smali(patched)[1], False)
        self.assertEqual(mod.patch_backlight_adapter_smali(roundtrip), (roundtrip, False))

        corrupted = patched.replace("Ljava/lang/Math;->max(II)I", "Ljava/lang/Math;->abs(I)I")
        with self.assertRaises(ValueError):
            mod.patch_backlight_adapter_smali(corrupted)

    def test_lights_service_hbm_compiles_and_is_idempotent(self) -> None:
        sample = (
            ".class public final Lcom/android/server/lights/LightsService$LightImpl;\n"
            ".super Lcom/android/server/lights/LogicalLight;\n\n"
            "# instance fields\n"
            ".field public final mHwLight:Landroid/hardware/light/HwLight;\n\n"
            ".field public final synthetic this$0:Lcom/android/server/lights/LightsService;\n\n"
            f".method public final {mod.LIGHT_UNCHECKED_METHOD}\n"
            "    .registers 10\n\n"
            "    iget-object v1, p0, Lcom/android/server/lights/LightsService$LightImpl;->this$0:Lcom/android/server/lights/LightsService;\n\n"
            "    iget-object p0, p0, Lcom/android/server/lights/LightsService$LightImpl;->mHwLight:Landroid/hardware/light/HwLight;\n\n"
            "    const-wide/32 v3, 0x20000\n\n"
            "    :try_start_2f\n"
            "    new-instance v2, Landroid/hardware/light/HwLightState;\n\n"
            "    invoke-direct {v2}, Landroid/hardware/light/HwLightState;-><init>()V\n\n"
            "    iput p1, v2, Landroid/hardware/light/HwLightState;->color:I\n\n"
            "    int-to-byte p1, p2\n\n"
            "    iput-byte p1, v2, Landroid/hardware/light/HwLightState;->flashMode:B\n\n"
            "    iput p3, v2, Landroid/hardware/light/HwLightState;->flashOnMs:I\n\n"
            "    iput p4, v2, Landroid/hardware/light/HwLightState;->flashOffMs:I\n\n"
            "    const/4 p1, 0x0\n\n"
            "    iput-byte p1, v2, Landroid/hardware/light/HwLightState;->brightnessMode:B\n\n"
            "    iget-object p1, v1, Lcom/android/server/lights/LightsService;->mVintfLights:Lcom/android/server/lights/LightsService$VintfHalCache;\n\n"
            "    if-eqz p1, :cond_65\n\n"
            "    invoke-virtual {p1}, Lcom/android/server/lights/LightsService$VintfHalCache;->get()Ljava/lang/Object;\n\n"
            "    move-result-object p1\n\n"
            "    check-cast p1, Landroid/hardware/light/ILights;\n\n"
            "    iget p0, p0, Landroid/hardware/light/HwLight;->id:I\n\n"
            "    check-cast p1, Landroid/hardware/light/ILights$Stub$Proxy;\n\n"
            "    invoke-virtual {p1, p0, v2}, Landroid/hardware/light/ILights$Stub$Proxy;->setLightState(ILandroid/hardware/light/HwLightState;)V\n\n"
            "    goto :goto_74\n\n"
            "    :cond_65\n"
            "    iget-object p1, v1, Lcom/android/server/lights/LightsService;->mVintfSehLights:Lcom/android/server/lights/LightsService$VintfHalCache;\n\n"
            "    invoke-virtual {p1}, Lcom/android/server/lights/LightsService$VintfHalCache;->get()Ljava/lang/Object;\n\n"
            "    move-result-object p1\n\n"
            "    check-cast p1, Lvendor/samsung/hardware/light/ISehLights;\n\n"
            "    iget p0, p0, Landroid/hardware/light/HwLight;->id:I\n\n"
            "    check-cast p1, Lvendor/samsung/hardware/light/ISehLights$Stub$Proxy;\n\n"
            "    invoke-virtual {p1, p0, v2}, Lvendor/samsung/hardware/light/ISehLights$Stub$Proxy;->setLightState(ILandroid/hardware/light/HwLightState;)V\n"
            "    :try_end_74\n"
            "    .catch Landroid/os/RemoteException; {:try_start_2f .. :try_end_74} :goto_74\n"
            "    .catchall {:try_start_2f .. :try_end_74} :catchall_3e\n\n"
            "    :goto_74\n"
            "    invoke-static {v3, v4}, Landroid/os/Trace;->traceEnd(J)V\n\n"
            "    return-void\n\n"
            "    :catchall_3e\n"
            "    move-exception p0\n\n"
            "    invoke-static {v3, v4}, Landroid/os/Trace;->traceEnd(J)V\n\n"
            "    throw p0\n"
            ".end method\n"
        )
        patched, changed = mod.patch_lights_service_hbm_smali(sample)
        self.assertTrue(changed)
        self.assertIn(".field private static volatile s10ExtBase:Landroid/os/IBinder;", patched)
        self.assertIn(".field private static volatile s10ExtBinder:Landroid/os/IBinder;", patched)
        self.assertIn("->s10TrySetExtendedBacklight(", patched)
        self.assertIn("Lvendor/samsung/hardware/light/ISehLights;->DESCRIPTOR:Ljava/lang/String;", patched)
        self.assertIn("const/16 v2, 0x6400", patched)
        self.assertIn("const v2, 0xbdd8", patched)

        dex_bytes, roundtrip = _compile_and_roundtrip_smali(
            "com/android/server/lights/LightsService$LightImpl.smali",
            patched,
        )
        self.assertTrue(dex_bytes.startswith(b"dex\n"))
        self.assertEqual(dex_classes(dex_bytes), [mod.OWNER_LIGHT_IMPL])
        self.assertEqual(mod.patch_lights_service_hbm_smali(patched)[1], False)
        self.assertEqual(mod.patch_lights_service_hbm_smali(roundtrip), (roundtrip, False))

        corrupted = patched.replace("const v2, 0xbdd8", "const/16 v2, 0xff")
        with self.assertRaises(ValueError):
            mod.patch_lights_service_hbm_smali(corrupted)

    def test_wallpaper_display_helper_compiles_and_is_idempotent(self) -> None:
        sample = (
            ".class public final Lcom/android/server/wallpaper/WallpaperDisplayHelper;\n"
            ".super Ljava/lang/Object;\n\n"
            f".method public final {mod.WALLPAPER_METHOD}\n"
            "    .locals 0\n\n"
            "    invoke-virtual {p0, p2}, Lcom/android/server/wallpaper/WallpaperDisplayHelper;->getMaximumSizeDimension(I)I\n\n"
            "    move-result p0\n\n"
            "    iget p2, p1, Lcom/android/server/wallpaper/WallpaperDisplayHelper$DisplayData;->mWidth:I\n\n"
            "    if-ge p2, p0, :cond_a\n\n"
            "    iput p0, p1, Lcom/android/server/wallpaper/WallpaperDisplayHelper$DisplayData;->mWidth:I\n\n"
            "    :cond_a\n"
            "    iget p2, p1, Lcom/android/server/wallpaper/WallpaperDisplayHelper$DisplayData;->mHeight:I\n\n"
            "    if-ge p2, p0, :cond_10\n\n"
            "    iput p0, p1, Lcom/android/server/wallpaper/WallpaperDisplayHelper$DisplayData;->mHeight:I\n\n"
            "    :cond_10\n"
            "    return-void\n"
            ".end method\n"
        )
        patched, changed = mod.patch_wallpaper_display_helper_smali(sample)
        self.assertTrue(changed)
        dex_bytes, roundtrip = _compile_and_roundtrip_smali(
            "com/android/server/wallpaper/WallpaperDisplayHelper.smali",
            patched,
        )
        self.assertTrue(dex_bytes.startswith(b"dex\n"))
        self.assertIn("Landroid/view/DisplayInfo;->logicalWidth:I", roundtrip)
        self.assertIn("Landroid/view/DisplayInfo;->logicalHeight:I", roundtrip)
        self.assertIn("->getMaximumSizeDimension(I)I", roundtrip)
        self.assertEqual(mod.patch_wallpaper_display_helper_smali(roundtrip), (roundtrip, False))

        with self.assertRaises(ValueError):
            mod.patch_wallpaper_display_helper_smali(patched.replace("logicalHeight", "appHeight"))

    def test_wm_screenshot_controller_compiles_and_is_idempotent(self) -> None:
        sample = (
            ".class public Lcom/android/server/wm/WmScreenshotController;\n"
            ".super Ljava/lang/Object;\n\n"
            f".method public final {mod.SCREENSHOT_METHOD}\n"
            "    .locals 15\n\n"
            "    const/4 v0, 0x0\n"
            "    const/4 v1, 0x0\n"
            "    const/4 v3, 0x0\n"
            "    const/4 v6, 0x0\n"
            "    const/4 v12, 0x0\n\n"
            "    :try_start_f8\n"
            "    invoke-virtual {v1, v6, v0, v3, v12}, Lcom/android/server/wm/WmScreenshotController;->findTargetSurfaceForSystemWindowTarget(Lcom/android/server/wm/DisplayContent;IZLjava/lang/StringBuilder;)Landroid/view/SurfaceControl;\n\n"
            "    move-result-object v0\n\n"
            "    :goto_fc\n"
            "    :try_end_fd\n"
            "    .catchall {:try_start_f8 .. :try_end_fd} :catchall_exit\n\n"
            "    const/4 v0, 0x0\n\n"
            "    return-object v0\n\n"
            "    :catchall_exit\n"
            "    move-exception v0\n\n"
            "    throw v0\n"
            ".end method\n"
        )
        patched, changed = mod.patch_wm_screenshot_controller_smali(sample)
        self.assertTrue(changed)
        dex_bytes, roundtrip = _compile_and_roundtrip_smali(
            "com/android/server/wm/WmScreenshotController.smali",
            patched,
        )
        self.assertTrue(dex_bytes.startswith(b"dex\n"))
        self.assertIn("0x7df", roundtrip)
        self.assertIn("findTargetSurfaceForSystemWindowTarget", roundtrip)
        self.assertEqual(mod.patch_wm_screenshot_controller_smali(roundtrip), (roundtrip, False))

        with self.assertRaises(ValueError):
            mod.patch_wm_screenshot_controller_smali(patched.replace("if-nez v3", "if-eqz v3"))

    def test_fwsec_knoxpatch_hooks_and_attestation_compile_and_fail_closed(self) -> None:
        atms_sample = (
            ".class public Lcom/android/server/wm/ActivityTaskManagerService;\n"
            ".super Ljava/lang/Object;\n\n"
            f".method public final {mod.ATMS_FOCUSED_METHOD}\n"
            "    .locals 1\n\n"
            '    const-string/jumbo v0, "getFocusedRootTaskInfo()"\n\n'
            "    invoke-static {v0}, Lcom/android/server/wm/ActivityTaskManagerService;->enforceTaskPermission(Ljava/lang/String;)V\n\n"
            "    const/4 v0, 0x0\n\n"
            "    return-object v0\n"
            ".end method\n\n"
            f".method public final {mod.ATMS_REGISTER_METHOD}\n"
            "    .locals 1\n\n"
            '    const-string/jumbo v0, "registerTaskStackListener()"\n\n'
            "    invoke-static {v0}, Lcom/android/server/wm/ActivityTaskManagerService;->enforceTaskPermission(Ljava/lang/String;)V\n\n"
            "    return-void\n"
            ".end method\n"
        )
        atms_patched, changed = mod.patch_atms_pif_smali(atms_sample)
        self.assertTrue(changed)
        dex_bytes, atms_rt = _compile_and_roundtrip_smali(
            "com/android/server/wm/ActivityTaskManagerService.smali", atms_patched
        )
        self.assertTrue(dex_bytes.startswith(b"dex\n"))
        self.assertEqual(mod.patch_atms_pif_smali(atms_rt), (atms_rt, False))
        # Fail-closed when only 1 of 2 ATMS methods has PIF guard
        partial_atms = atms_patched.replace(mod.PIF_MARKER, "Lother/Hooks;->noop(Landroid/content/Context;)Z", 1)
        with self.assertRaises(ValueError):
            mod.patch_atms_pif_smali(partial_atms)

        dar_sample = (
            ".class public Lcom/android/server/knox/dar/DarManagerService;\n"
            ".super Ljava/lang/Object;\n\n"
            f".method public final {mod.DAR_INTEGRITY_METHOD}\n"
            "    .locals 1\n\n"
            "    const/4 v0, 0x0\n\n"
            "    return v0\n"
            ".end method\n\n"
            f".method public final {mod.DAR_DRK_METHOD}\n"
            "    .locals 1\n\n"
            "    const/4 v0, 0x0\n\n"
            "    return v0\n"
            ".end method\n"
        )
        dar_patched, changed = mod.patch_dar_manager_service_smali(dar_sample)
        self.assertTrue(changed)
        _, dar_rt = _compile_and_roundtrip_smali("com/android/server/knox/dar/DarManagerService.smali", dar_patched)
        self.assertEqual(mod.patch_dar_manager_service_smali(dar_rt), (dar_rt, False))
        with self.assertRaises(ValueError):
            mod.patch_dar_manager_service_smali(dar_patched.replace("const/4 v0, 0x1", "const/4 v0, 0x0", 1))

        sms_sample = (
            ".class public Lcom/android/server/StorageManagerService;\n"
            ".super Ljava/lang/Object;\n\n"
            f".method public static {mod.STORAGE_ROOTED_METHOD}\n"
            "    .locals 1\n\n"
            "    const/4 v0, 0x1\n\n"
            "    return v0\n"
            ".end method\n"
        )
        sms_patched, changed = mod.patch_storage_manager_service_smali(sms_sample)
        self.assertTrue(changed)
        _, sms_rt = _compile_and_roundtrip_smali("com/android/server/StorageManagerService.smali", sms_patched)
        self.assertEqual(mod.patch_storage_manager_service_smali(sms_rt), (sms_rt, False))

        att_sample = (
            ".class public final Lcom/samsung/android/security/keystore/AttestationUtils;\n"
            ".super Ljava/lang/Object;\n\n"
            ".method public attest(Lcom/samsung/android/security/keystore/AttestParameterSpec;)V\n"
            "    .locals 4\n\n"
            "    iget-boolean v0, p1, Lcom/samsung/android/security/keystore/AttestParameterSpec;->mVerifiableIntegrity:Z\n\n"
            '    const-string v3, "AttestationUtils"\n\n'
            "    if-eqz v0, :cond_139\n\n"
            "    const v0, 0x700008fe\n\n"
            "    :cond_139\n"
            "    return-void\n"
            ".end method\n"
        )
        att_patched, changed = mod.patch_attestation_utils_smali(att_sample)
        self.assertTrue(changed)
        _, att_rt = _compile_and_roundtrip_smali("com/samsung/android/security/keystore/AttestationUtils.smali", att_patched)
        self.assertEqual(mod.patch_attestation_utils_smali(att_rt), (att_rt, False))
        with self.assertRaises(ValueError):
            mod.patch_attestation_utils_smali(att_sample.replace(":cond_139", ":cond_other"))

    def test_smartmanager_battery_history_compiles_and_is_idempotent(self) -> None:
        sample = (
            ".class public final Lfc/c;\n"
            ".super Ljava/lang/Object;\n\n"
            ".method public final k()V\n"
            "    .locals 13\n\n"
            "    const/4 v0, 0x0\n"
            "    const/4 v6, 0x0\n"
            "    const/4 v12, 0x0\n\n"
            "    invoke-virtual {v0}, Ljava/lang/Object;->getBatteryEventHistory()V\n\n"
            "    :cond_c8\n"
            "    invoke-virtual {v12, v0}, Ljava/util/ArrayList;->add(Ljava/lang/Object;)Z\n\n"
            "    iget-wide v1, v0, Lgc/e;->f:J\n\n"
            "    iput-wide v1, v6, Lfc/c;->c:J\n\n"
            "    iget v0, v0, Lgc/e;->a:I\n\n"
            "    iput v0, v6, Lfc/c;->d:I\n\n"
            "    goto/16 :goto_644\n\n"
            "    :goto_644\n"
            "    return-void\n"
            ".end method\n"
        )
        patched, changed = mod.patch_smartmanager_battery_history_smali(sample)
        self.assertTrue(changed)
        dex_bytes, rt = _compile_and_roundtrip_smali("fc/c.smali", patched)
        self.assertTrue(dex_bytes.startswith(b"dex\n"))
        self.assertIn("Landroid/os/SystemClock;->elapsedRealtime()J", rt)
        self.assertEqual(mod.patch_smartmanager_battery_history_smali(rt), (rt, False))

        with self.assertRaises(ValueError):
            mod.patch_smartmanager_battery_history_smali(patched.replace("Math;->max(JJ)J", "Math;->min(JJ)J"))

    def test_update_prop_text_duplicate_and_idempotency(self) -> None:
        text1, changes1 = mod.update_prop_text("a=1\n", {"a": "2", "ro.frp.pst": ""})
        self.assertEqual(text1, "a=2\nro.frp.pst=\n")
        self.assertEqual(changes1, {"a": {"from": "1", "to": "2"}, "ro.frp.pst": {"from": None, "to": ""}})
        text2, changes2 = mod.update_prop_text(text1, {"a": "2", "ro.frp.pst": ""})
        self.assertEqual((text2, changes2), (text1, {}))
        with self.assertRaises(ValueError):
            mod.update_prop_text("ro.frp.pst=/dev/a\nro.frp.pst=/dev/b\n", {"ro.frp.pst": ""})

    def test_fail_closed_symlink_wrong_hardware_and_hardlink_xattr_isolation(self) -> None:
        with tempfile.TemporaryDirectory(prefix="s10-svc-contract-") as td:
            root = Path(td)
            checkout, system, vendor = _create_synthetic_tree(root, sdk="36")
            with self.assertRaises(RuntimeError):
                mod.configure(checkout, system, vendor, reconcile_webview=False)

            checkout2, system2, vendor2 = _create_synthetic_tree(root / "badboard", board="exynos2100")
            with self.assertRaises(RuntimeError):
                mod.configure(checkout2, system2, vendor2, reconcile_webview=False)

            # Symlink target must fail closed without following symlink
            checkout3, system3, vendor3 = _create_synthetic_tree(root / "sym")
            real_prop = root / "external.prop"
            real_prop.write_text("ro.product.product.name=test\n", encoding="utf-8")
            (system3 / "product/etc/build.prop").unlink()
            (system3 / "product/etc/build.prop").symlink_to(real_prop)
            with self.assertRaises(ValueError):
                mod.configure(checkout3, system3, vendor3, reconcile_webview=False)

            # Hardlink CoW isolation + mode + uid/gid + security.selinux xattr preservation on reconcile_prop_file
            prop = system3 / "build.prop"
            anchor = root / "anchor_build.prop"
            os.link(prop, anchor)
            os.chmod(prop, 0o640)
            orig_bytes = prop.read_bytes()
            xattr_supported = False
            try:
                os.setxattr(prop, "security.selinux", b"u:object_r:system_file:s0\x00")
                xattr_supported = True
            except OSError:
                pass
            changed, _ = mod.reconcile_prop_file(prop, system3, mod.SYSTEM_ABI_PROPS)
            self.assertTrue(changed)
            self.assertEqual(anchor.read_bytes(), orig_bytes)
            self.assertEqual(anchor.stat().st_nlink, 1)
            self.assertEqual(prop.stat().st_nlink, 1)
            self.assertEqual(prop.stat().st_mode & 0o7777, 0o640)
            if xattr_supported:
                self.assertEqual(os.getxattr(prop, "security.selinux"), b"u:object_r:system_file:s0\x00")

    def test_cli_help(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "s10_services_display_frp.py"), "--help"],
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertIn("--system", proc.stdout)


class ServicesDisplayFrpCandidateIntegrationTests(unittest.TestCase):
    def _disassemble_classes(self, archive: Path, classes: list[str], out_dir: Path) -> dict[str, str]:
        targets = {mod._owner_rel_smali(c): c for c in classes}
        with zipfile.ZipFile(archive) as zf:
            dex_map = {n: set(dex_classes(zf.read(n))) for n in zf.namelist() if re.fullmatch(r"classes\d*\.dex", n)}
        needed_entries = {
            entry
            for cls in classes
            for entry, cls_set in dex_map.items()
            if cls in cls_set
        }
        for entry in sorted(needed_entries):
            subprocess.run(
                ["baksmali", "d", "--debug-info", "false", "-l", "-j", "8", "-o", str(out_dir), f"{archive}/{entry}"],
                check=True,
                capture_output=True,
                text=True,
            )
        return {owner: (out_dir / rel).read_text(encoding="utf-8") for rel, owner in targets.items()}

    def test_r31_and_r32_candidates_roundtrip_and_idempotency(self) -> None:
        for cand_name in CANDIDATE_NAMES:
            cand_dir = CHECKOUT / "out" / "candidates" / cand_name
            if not cand_dir.is_dir():
                self.fail(f"Missing baseline candidate directory: {cand_dir}")

            with self.subTest(candidate=cand_name), tempfile.TemporaryDirectory(prefix=f"s10-svc-{cand_name[:12]}-") as td:
                root = Path(td)
                hardlink_dir = root / "hardlink_anchors"
                sys_dir, ven_dir = _stage_candidate_subset(cand_dir, root / "stage", hardlink_dir=hardlink_dir)

                orig_svc = hardlink_dir / "system" / mod.SERVICES_REL
                orig_sm = hardlink_dir / "system" / mod.SMARTMANAGER_REL
                orig_sm_sig = _extract_eocd_signing_trailer(orig_sm.read_bytes())
                self.assertTrue(orig_sm_sig, "Expected non-empty APK Signing Block 42 on SmartManager_v5.apk")

                with zipfile.ZipFile(orig_svc) as zf:
                    orig_svc_classes = {
                        n: set(dex_classes(zf.read(n)))
                        for n in zf.namelist()
                        if re.fullmatch(r"classes\d*\.dex", n)
                    }
                    orig_svc_non_dex = {n: zf.read(n) for n in zf.namelist() if not re.fullmatch(r"classes\d*\.dex", n)}
                with zipfile.ZipFile(orig_sm) as zf:
                    orig_sm_classes = {
                        n: set(dex_classes(zf.read(n)))
                        for n in zf.namelist()
                        if re.fullmatch(r"classes\d*\.dex", n)
                    }
                    orig_sm_non_dex = {n: zf.read(n) for n in zf.namelist() if not re.fullmatch(r"classes\d*\.dex", n)}

                # Pass 1
                res1 = mod.configure(CHECKOUT, sys_dir, ven_dir)
                self.assertEqual(res1["model"], "SM-G973F")
                self.assertTrue(res1["services_jar"]["changed"])
                self.assertTrue(res1["smartmanager_v5"]["changed"])
                self.assertEqual(sorted(res1["services_jar"]["already_patched_owners"]), [])
                self.assertEqual(len(res1["services_jar"]["applied_owners"]), 8)
                self.assertEqual(res1["smartmanager_v5"]["applied_owners"], [mod.OWNER_SMARTMGR_HIST])

                # Props check (#20 FRP + ABI)
                self.assertEqual(properties(ven_dir / mod.VENDOR_PROP_REL)["ro.frp.pst"], [""])
                self.assertEqual(properties(sys_dir / mod.PRODUCT_PROP_REL)["ro.frp.pst"], [""])
                sys_props = properties(sys_dir / mod.SYSTEM_PROP_REL)
                self.assertEqual(sys_props["ro.system.product.cpu.abilist"], ["arm64-v8a,armeabi-v7a,armeabi"])
                self.assertEqual(sys_props["ro.system.product.cpu.abilist32"], ["armeabi-v7a,armeabi"])

                # WebView check (#20 r31 already_dualabi vs r32 upgraded)
                wv_file = sys_dir / s10_webview.PATH
                self.assertEqual(mod.digest(wv_file), s10_webview.OUTPUT_SHA)
                if cand_name == "yurom-sm-g973f-v35-family-r31-pde1":
                    self.assertEqual(res1["webview"]["status"], "already_dualabi")
                else:
                    self.assertEqual(res1["webview"]["status"], "upgraded")
                    self.assertFalse((sys_dir / "product/app/WebViewGoogle64/oat/arm64/WebViewGoogle64.odex").exists())
                    self.assertFalse((sys_dir / "product/app/WebViewGoogle64/oat/arm64/WebViewGoogle64.vdex").exists())

                # Hardlink CoW isolation & xattr/mode preservation
                patched_svc = sys_dir / mod.SERVICES_REL
                patched_sm = sys_dir / mod.SMARTMANAGER_REL
                for orig_path, patched_path in (
                    (orig_svc, patched_svc),
                    (orig_sm, patched_sm),
                    (hardlink_dir / "vendor/build.prop", ven_dir / mod.VENDOR_PROP_REL),
                    (hardlink_dir / "system" / mod.SYSTEM_PROP_REL, sys_dir / mod.SYSTEM_PROP_REL),
                    (hardlink_dir / "system" / mod.PRODUCT_PROP_REL, sys_dir / mod.PRODUCT_PROP_REL),
                ):
                    self.assertEqual(orig_path.stat().st_nlink, 1)
                    self.assertEqual(patched_path.stat().st_nlink, 1)
                    self.assertNotEqual(orig_path.stat().st_ino, patched_path.stat().st_ino)
                    self.assertEqual(orig_path.stat().st_mode, patched_path.stat().st_mode)

                try:
                    expected_selinux = os.getxattr(cand_dir / "tree/system" / mod.SERVICES_REL, "security.selinux")
                except OSError:
                    expected_selinux = None
                if expected_selinux is not None:
                    self.assertEqual(os.getxattr(patched_svc, "security.selinux"), expected_selinux)

                # Hardlink anchor must remain untouched original SHA
                self.assertEqual(mod.digest(orig_svc), res1["services_jar"]["original_sha256"])
                self.assertEqual(mod.digest(orig_sm), res1["smartmanager_v5"]["original_sha256"])

                # zipalign + OEM cert preservation on SmartManager_v5.apk
                subprocess.run(
                    [str(ZIPALIGN_BIN), "-c", "-p", "4", str(patched_sm)],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(_extract_eocd_signing_trailer(patched_sm.read_bytes()), orig_sm_sig)

                # Class inventory + non-DEX ZIP entry byte parity
                with zipfile.ZipFile(patched_svc) as zf:
                    for n, expected in orig_svc_classes.items():
                        self.assertEqual(set(dex_classes(zf.read(n))), expected)
                    for n, expected_bytes in orig_svc_non_dex.items():
                        self.assertEqual(zf.read(n), expected_bytes)
                with zipfile.ZipFile(patched_sm) as zf:
                    for n, expected in orig_sm_classes.items():
                        self.assertEqual(set(dex_classes(zf.read(n))), expected)
                    for n, expected_bytes in orig_sm_non_dex.items():
                        self.assertEqual(zf.read(n), expected_bytes)

                # Verify all patched bytecode + s10_ce_storage preservation via fresh baksmali
                svc_smali = self._disassemble_classes(
                    patched_svc,
                    [
                        mod.OWNER_CE_STORAGE,
                        mod.OWNER_BACKLIGHT,
                        mod.OWNER_LIGHT_IMPL,
                        mod.OWNER_WALLPAPER,
                        mod.OWNER_WMSCREENSHOT,
                        mod.OWNER_ATMS,
                        mod.OWNER_DAR,
                        mod.OWNER_STORAGE,
                        mod.OWNER_ATTESTATION,
                    ],
                    root / "dis_svc",
                )
                self.assertIn('const-string p2, "!"', svc_smali[mod.OWNER_CE_STORAGE])
                self.assertIn("Ljava/lang/Math;->min(II)I", svc_smali[mod.OWNER_BACKLIGHT])
                self.assertIn("Ljava/lang/Math;->max(II)I", svc_smali[mod.OWNER_BACKLIGHT])
                self.assertIn("const/16 p2, 0x1e6", svc_smali[mod.OWNER_BACKLIGHT])
                self.assertIn("mul-int/lit8 p1, p1, 0x64", svc_smali[mod.OWNER_BACKLIGHT])
                self.assertIn("->s10TrySetExtendedBacklight(", svc_smali[mod.OWNER_LIGHT_IMPL])
                self.assertIn("Landroid/view/DisplayInfo;->logicalWidth:I", svc_smali[mod.OWNER_WALLPAPER])
                self.assertIn("->getMaximumSizeDimension(I)I", svc_smali[mod.OWNER_WALLPAPER])
                self.assertIn("const/16 v14, 0x7df", svc_smali[mod.OWNER_WMSCREENSHOT])
                self.assertIn("findTargetSurfaceForSystemWindowTarget", svc_smali[mod.OWNER_WMSCREENSHOT])
                self.assertEqual(svc_smali[mod.OWNER_ATMS].count(mod.PIF_MARKER), 2)
                self.assertTrue(mod._is_const_bool_return_method(mod._find_method(svc_smali[mod.OWNER_DAR], mod.DAR_INTEGRITY_METHOD).group(0), 1))
                self.assertTrue(mod._is_const_bool_return_method(mod._find_method(svc_smali[mod.OWNER_DAR], mod.DAR_DRK_METHOD).group(0), 1))
                self.assertTrue(mod._is_const_bool_return_method(mod._find_method(svc_smali[mod.OWNER_STORAGE], mod.STORAGE_ROOTED_METHOD).group(0), 0))
                self.assertIn(mod._ATTEST_PATCHED_SEQ, svc_smali[mod.OWNER_ATTESTATION])
                self.assertNotIn(mod._ATTEST_OLD_BLOCK, svc_smali[mod.OWNER_ATTESTATION])

                sm_smali = self._disassemble_classes(patched_sm, [mod.OWNER_SMARTMGR_HIST], root / "dis_sm")
                self.assertIn(mod._SMARTMGR_PATCHED_SEQ, sm_smali[mod.OWNER_SMARTMGR_HIST])

                # Face #14 viability check
                self.assertFalse(res1["face_bridge_assessment"]["viable_in_services_jar_only"])
                self.assertFalse(res1["face_bridge_assessment"]["services_jar_has_ifacedaemon_bridge"])
                self.assertTrue(res1["face_bridge_assessment"]["services_jar_has_aosp_face_hidl_adapter"])
                self.assertTrue(res1["face_bridge_assessment"]["services_jar_has_aosp_face_aidl_provider"])

                # Pass 2 (idempotency check)
                svc_ino, svc_sha = patched_svc.stat().st_ino, mod.digest(patched_svc)
                sm_ino, sm_sha = patched_sm.stat().st_ino, mod.digest(patched_sm)
                res2 = mod.configure(CHECKOUT, sys_dir, ven_dir)
                self.assertEqual(res2["changed_files"], [])
                self.assertFalse(res2["services_jar"]["changed"])
                self.assertEqual(res2["services_jar"]["applied_owners"], [])
                self.assertEqual(len(res2["services_jar"]["already_patched_owners"]), 8)
                self.assertFalse(res2["smartmanager_v5"]["changed"])
                self.assertEqual(res2["smartmanager_v5"]["already_patched_owners"], [mod.OWNER_SMARTMGR_HIST])
                self.assertEqual(res2["webview"]["status"], "already_dualabi")
                self.assertEqual((patched_svc.stat().st_ino, mod.digest(patched_svc)), (svc_ino, svc_sha))
                self.assertEqual((patched_sm.stat().st_ino, mod.digest(patched_sm)), (sm_ino, sm_sha))


if __name__ == "__main__":
    unittest.main()
