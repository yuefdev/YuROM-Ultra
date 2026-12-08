#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Patch One UI 9 S10 services.jar, SmartManager_v5, FRP/ABI props, and WebView."""

from __future__ import annotations

import argparse
import copy
import errno
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))

from build_artisan_control import dex_classes, retain_oem_certificate
from prepare_oneui9_s10_candidate import properties
import s10_webview
from s10_models import MODELS, digest
from s10_modern_camera import replace_file

SERVICES_REL = "framework/services.jar"
SMARTMANAGER_REL = "priv-app/SmartManager_v5/SmartManager_v5.apk"
PRODUCT_PROP_REL = "product/etc/build.prop"
SYSTEM_PROP_REL = "build.prop"
VENDOR_PROP_REL = "build.prop"
WEBVIEW_INPUT_REL = "out/inputs/s10-webview-dualabi-v1/WebViewGoogle.apk"
ZIPALIGN_REL = "out/host-tools/android-sdk-36/build-tools/android-16/zipalign"

OWNER_BACKLIGHT = "Lcom/android/server/display/LocalDisplayAdapter$BacklightAdapter;"
OWNER_LIGHT_IMPL = "Lcom/android/server/lights/LightsService$LightImpl;"
OWNER_WALLPAPER = "Lcom/android/server/wallpaper/WallpaperDisplayHelper;"
OWNER_WMSCREENSHOT = "Lcom/android/server/wm/WmScreenshotController;"
OWNER_ATMS = "Lcom/android/server/wm/ActivityTaskManagerService;"
OWNER_DAR = "Lcom/android/server/knox/dar/DarManagerService;"
OWNER_STORAGE = "Lcom/android/server/StorageManagerService;"
OWNER_ATTESTATION = "Lcom/samsung/android/security/keystore/AttestationUtils;"
OWNER_CE_STORAGE = "Lcom/android/server/StorageManagerService$StorageManagerInternalImpl;"
OWNER_SMARTMGR_HIST = "Lfc/c;"

BACKLIGHT_MARKER = "# s10_backlight_clamp_v2"
LIGHT_HBM_MARKER = "# s10_seh_lights_hbm_v1"
LIGHT_HBM_HELPER = "s10TrySetExtendedBacklight(Lcom/android/server/lights/LightsService;Landroid/hardware/light/HwLight;Landroid/hardware/light/HwLightState;)Z"
BACKLIGHT_MARKER_V1 = "# s10_backlight_clamp_v1"
S10_MAX_EXTENDED_BACKLIGHT = 486
WALLPAPER_MARKER = "# s10_wallpaper_aspect_v1"
SCREENSHOT_MARKER = "# s10_screenshot_full_system_ui_v1"
PIF_MARKER = "Lio/mesalabs/unica/PlayIntegrityHooks;->shouldBypassTaskPermission(Landroid/content/Context;)Z"
DAR_INTEGRITY_MARKER = "# s10_knoxpatch_dar_check_integrity_v1"
DAR_DRK_MARKER = "# s10_knoxpatch_dar_drk_v1"
STORAGE_ROOT_MARKER = "# s10_knoxpatch_storage_not_rooted_v1"
ATTESTATION_MARKER = "# s10_attestation_verifiable_integrity_v1"
SMARTMGR_MARKER = "# s10_dc_last_charged_boot_fallback_v1"

VENDOR_FRP_PROPS = {"ro.frp.pst": ""}
PRODUCT_FRP_PROPS = {"ro.frp.pst": ""}
SYSTEM_ABI_PROPS = {
    "ro.system.product.cpu.abilist": "arm64-v8a,armeabi-v7a,armeabi",
    "ro.system.product.cpu.abilist32": "armeabi-v7a,armeabi",
}

ATMS_FOCUSED_METHOD = "getFocusedRootTaskInfo()Landroid/app/ActivityTaskManager$RootTaskInfo;"
ATMS_REGISTER_METHOD = "registerTaskStackListener(Landroid/app/ITaskStackListener;)V"
DAR_INTEGRITY_METHOD = "checkDeviceIntegrity([Ljava/security/cert/Certificate;)Z"
DAR_DRK_METHOD = "isDeviceRootKeyInstalled()Z"
STORAGE_ROOTED_METHOD = "isRootedDevice()Z"
WALLPAPER_METHOD = "ensureSaneWallpaperDisplaySize(Lcom/android/server/wallpaper/WallpaperDisplayHelper$DisplayData;I)V"
BACKLIGHT_METHOD = "setBacklight(FFFFII)V"
LIGHT_UNCHECKED_METHOD = "setLightUnchecked(IIII)V"
SCREENSHOT_METHOD = "takeScreenshotToTargetWindow(IIZLandroid/graphics/Rect;IIZZ)Lcom/samsung/android/view/ScreenshotResult;"


def _assert_safe_file(path: Path, root: Path, label: str) -> None:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Expected regular file for {label}: {path}")
    for parent in path.parents:
        if parent == root:
            break
        if parent.is_relative_to(root) and parent.is_symlink():
            raise ValueError(f"Symlink parent not allowed for {label}: {parent}")


def _atomic_replace(path: Path, payload: bytes) -> None:
    """Break hardlinks and preserve mode/uid/gid/security.selinux across atomic swap."""
    try:
        selinux_label = os.getxattr(path, "security.selinux")
    except OSError as exc:
        if exc.errno not in (errno.ENODATA, errno.ENOTSUP):
            raise
        selinux_label = None
    replace_file(path, payload, path)
    if selinux_label is not None:
        os.setxattr(path, "security.selinux", selinux_label)


def _find_method(text: str, descriptor: str) -> re.Match[str]:
    pattern = re.compile(
        r"^\.method [^\n]*? " + re.escape(descriptor) + r"\n.*?^\.end method$",
        re.M | re.S,
    )
    matches = list(pattern.finditer(text))
    if len(matches) != 1:
        raise ValueError(f"Expected exactly one concrete method {descriptor}, found {len(matches)}")
    return matches[0]


def _replace_once(haystack: str, old: str, new: str, context: str) -> str:
    count = haystack.count(old)
    if count != 1:
        raise ValueError(f"Expected exactly 1 match for {context}, found {count}")
    return haystack.replace(old, new, 1)


def _check_class_header(text: str, owner: str) -> None:
    first_line = text.splitlines()[0] if text else ""
    if not first_line.startswith(".class ") or owner not in first_line:
        raise ValueError(f"Unexpected smali class header; expected {owner}: {first_line}")


def _strip_comment_lines(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def _is_const_bool_return_method(body: str, value: int) -> bool:
    lines = [line.strip() for line in _strip_comment_lines(body).splitlines() if line.strip()]
    return len(lines) == 5 and lines[1:-1] == [".locals 1", f"const/4 v0, 0x{value}", "return v0"]


def _replace_method_in_text(text: str, match: re.Match[str], new_method: str) -> str:
    return text[: match.start()] + new_method + text[match.end() :]


_BACKLIGHT_V1_BODY = (
    "    invoke-static {p3}, Landroid/hardware/display/DisplayManagerInternal;->convertBrightnessFloatToInt(F)I\n\n"
    "    move-result p1\n\n"
    "    const/16 p2, 0xff\n\n"
    "    invoke-static {p1, p2}, Ljava/lang/Math;->min(II)I\n\n"
    "    move-result p1\n\n"
    "    const/4 p2, 0x0\n\n"
    "    invoke-static {p1, p2}, Ljava/lang/Math;->max(II)I\n\n"
    "    move-result p1\n\n"
    "    and-int/lit16 p1, p1, 0xff\n\n"
    "    shl-int/lit8 p2, p1, 0x10\n\n"
    "    const/high16 p3, -0x1000000\n\n"
    "    or-int/2addr p2, p3\n\n"
    "    shl-int/lit8 p3, p1, 0x8\n\n"
    "    or-int/2addr p2, p3\n\n"
    "    or-int/2addr p1, p2\n\n"
    "    const/4 p2, 0x0\n\n"
    "    invoke-virtual {p0, p1, p2, p2, p2}, Lcom/android/server/lights/LightsService$LightImpl;->setLightLocked(IIII)V"
)

_BACKLIGHT_V2_REQUIRED = (
    "const/16 p2, 0x1e6",
    "Ljava/lang/Math;->min(II)I",
    "Ljava/lang/Math;->max(II)I",
    "const/16 p2, 0xff",
    "if-gt p1, p2,",
    "const/high16 p3, -0x1000000",
    "mul-int/lit8 p1, p1, 0x64",
)


def patch_backlight_adapter_smali(text: str) -> tuple[str, bool]:
    """Clamp float->int backlight to S10 safe [0, 486], pack ARGB for <=255, and scale *100 for HBM 256..486."""
    _check_class_header(text, OWNER_BACKLIGHT)
    method = _find_method(text, BACKLIGHT_METHOD)
    body = method.group(0)
    stripped_body = _strip_comment_lines(body)

    # Already patched with v2 (survives smali/baksmali label renaming and comment stripping).
    if all(tok in stripped_body for tok in _BACKLIGHT_V2_REQUIRED):
        return text, False
    if BACKLIGHT_MARKER in body or "mul-int/lit8 p1, p1, 0x64" in stripped_body or "const/16 p2, 0x1e6" in stripped_body:
        raise ValueError("Partially patched v2 BacklightAdapter.setBacklight detected")

    new_block = (
        "    invoke-static {p3}, Landroid/hardware/display/DisplayManagerInternal;->convertBrightnessFloatToInt(F)I\n\n"
        "    move-result p1\n\n"
        f"    {BACKLIGHT_MARKER}\n"
        "    const/16 p2, 0x1e6\n\n"
        "    invoke-static {p1, p2}, Ljava/lang/Math;->min(II)I\n\n"
        "    move-result p1\n\n"
        "    const/4 p2, 0x0\n\n"
        "    invoke-static {p1, p2}, Ljava/lang/Math;->max(II)I\n\n"
        "    move-result p1\n\n"
        "    const/16 p2, 0xff\n\n"
        "    if-gt p1, p2, :cond_s10_hbm\n\n"
        "    and-int/lit16 p1, p1, 0xff\n\n"
        "    shl-int/lit8 p2, p1, 0x10\n\n"
        "    const/high16 p3, -0x1000000\n\n"
        "    or-int/2addr p2, p3\n\n"
        "    shl-int/lit8 p3, p1, 0x8\n\n"
        "    or-int/2addr p2, p3\n\n"
        "    or-int/2addr p1, p2\n\n"
        "    goto :cond_s10_apply\n\n"
        "    :cond_s10_hbm\n"
        "    mul-int/lit8 p1, p1, 0x64\n\n"
        "    :cond_s10_apply\n"
        "    const/4 p2, 0x0\n\n"
        "    invoke-virtual {p0, p1, p2, p2, p2}, Lcom/android/server/lights/LightsService$LightImpl;->setLightLocked(IIII)V"
    )

    # Upgrade cleanly from R37 r1..r6 v1 clamp (with or without comment marker).
    v1_with_marker = _BACKLIGHT_V1_BODY.replace(
        "    const/16 p2, 0xff\n\n",
        f"    {BACKLIGHT_MARKER_V1}\n    const/16 p2, 0xff\n\n",
        1,
    )
    if v1_with_marker in body:
        updated_body = _replace_once(body, v1_with_marker, new_block, "BacklightAdapter.setBacklight v1->v2 upgrade")
        return _replace_method_in_text(text, method, updated_body), True
    if _BACKLIGHT_V1_BODY in body:
        updated_body = _replace_once(body, _BACKLIGHT_V1_BODY, new_block, "BacklightAdapter.setBacklight v1->v2 upgrade")
        return _replace_method_in_text(text, method, updated_body), True
    if BACKLIGHT_MARKER_V1 in body or "Ljava/lang/Math;->min(II)I" in stripped_body:
        raise ValueError("Partially patched v1 BacklightAdapter.setBacklight detected")

    if body.count(":cond_3e") != 2:
        raise ValueError("Unexpected :cond_3e occurrences in BacklightAdapter.setBacklight")

    old_block = (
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
        "    invoke-virtual {p0, p1, p2, p2, p2}, Lcom/android/server/lights/LightsService$LightImpl;->setLightLocked(IIII)V"
    )
    updated_body = _replace_once(body, old_block, new_block, "BacklightAdapter.setBacklight safe 486 HBM clamp")
    return _replace_method_in_text(text, method, updated_body), True


_LIGHT_HBM_STATIC_FIELDS = (
    "# static fields\n"
    ".field private static volatile s10ExtBase:Landroid/os/IBinder;\n\n"
    ".field private static volatile s10ExtBinder:Landroid/os/IBinder;\n\n\n"
)

_LIGHT_HBM_HELPER_SMALI = """
.method private static s10TrySetExtendedBacklight(Lcom/android/server/lights/LightsService;Landroid/hardware/light/HwLight;Landroid/hardware/light/HwLightState;)Z
    .registers 10

    if-eqz p0, :cond_fail

    if-eqz p1, :cond_fail

    if-eqz p2, :cond_fail

    iget-byte v0, p1, Landroid/hardware/light/HwLight;->type:B

    if-nez v0, :cond_fail

    iget v1, p2, Landroid/hardware/light/HwLightState;->color:I

    const/16 v2, 0x6400

    if-lt v1, v2, :cond_fail

    const v2, 0xbdd8

    if-gt v1, v2, :cond_fail

    # Fall back cleanly to 25500 (0xFFFFFFFF) if ISehLights extension fails.
    const/4 v0, -0x1

    iput v0, p2, Landroid/hardware/light/HwLightState;->color:I

    :try_start_outer
    const/4 v0, 0x0

    iget-object v2, p0, Lcom/android/server/lights/LightsService;->mVintfLights:Lcom/android/server/lights/LightsService$VintfHalCache;

    if-eqz v2, :cond_try_seh

    invoke-virtual {v2}, Lcom/android/server/lights/LightsService$VintfHalCache;->get()Ljava/lang/Object;

    move-result-object v2

    if-eqz v2, :cond_fail

    check-cast v2, Landroid/os/IInterface;

    invoke-interface {v2}, Landroid/os/IInterface;->asBinder()Landroid/os/IBinder;

    move-result-object v2

    if-eqz v2, :cond_fail

    sget-object v3, Lcom/android/server/lights/LightsService$LightImpl;->s10ExtBase:Landroid/os/IBinder;

    if-ne v3, v2, :cond_refresh_ext

    sget-object v0, Lcom/android/server/lights/LightsService$LightImpl;->s10ExtBinder:Landroid/os/IBinder;

    if-eqz v0, :cond_refresh_ext

    invoke-interface {v0}, Landroid/os/IBinder;->isBinderAlive()Z

    move-result v3

    if-nez v3, :cond_have_ext

    :cond_refresh_ext
    const/4 v3, 0x0

    sput-object v3, Lcom/android/server/lights/LightsService$LightImpl;->s10ExtBase:Landroid/os/IBinder;

    sput-object v3, Lcom/android/server/lights/LightsService$LightImpl;->s10ExtBinder:Landroid/os/IBinder;

    invoke-interface {v2}, Landroid/os/IBinder;->getExtension()Landroid/os/IBinder;

    move-result-object v0

    if-eqz v0, :cond_fail

    invoke-static {v0}, Landroid/os/Binder;->allowBlocking(Landroid/os/IBinder;)Landroid/os/IBinder;

    move-result-object v0

    sput-object v2, Lcom/android/server/lights/LightsService$LightImpl;->s10ExtBase:Landroid/os/IBinder;

    sput-object v0, Lcom/android/server/lights/LightsService$LightImpl;->s10ExtBinder:Landroid/os/IBinder;

    goto :cond_have_ext

    :cond_try_seh
    iget-object v2, p0, Lcom/android/server/lights/LightsService;->mVintfSehLights:Lcom/android/server/lights/LightsService$VintfHalCache;

    if-eqz v2, :cond_fail

    invoke-virtual {v2}, Lcom/android/server/lights/LightsService$VintfHalCache;->get()Ljava/lang/Object;

    move-result-object v2

    if-eqz v2, :cond_fail

    check-cast v2, Landroid/os/IInterface;

    invoke-interface {v2}, Landroid/os/IInterface;->asBinder()Landroid/os/IBinder;

    move-result-object v0

    :cond_have_ext
    if-eqz v0, :cond_fail

    invoke-static {v0}, Landroid/os/Parcel;->obtain(Landroid/os/IBinder;)Landroid/os/Parcel;

    move-result-object v2

    invoke-static {}, Landroid/os/Parcel;->obtain()Landroid/os/Parcel;

    move-result-object v3

    :try_start_parcel
    sget-object v4, Lvendor/samsung/hardware/light/ISehLights;->DESCRIPTOR:Ljava/lang/String;

    invoke-virtual {v2, v4}, Landroid/os/Parcel;->writeInterfaceToken(Ljava/lang/String;)V

    iget v4, p1, Landroid/hardware/light/HwLight;->id:I

    invoke-virtual {v2, v4}, Landroid/os/Parcel;->writeInt(I)V

    const/4 v4, 0x0

    invoke-virtual {v2, p2, v4}, Landroid/os/Parcel;->writeTypedObject(Landroid/os/Parcelable;I)V

    invoke-virtual {v2, v1}, Landroid/os/Parcel;->writeInt(I)V

    const/4 v5, 0x1

    invoke-interface {v0, v5, v2, v3, v4}, Landroid/os/IBinder;->transact(ILandroid/os/Parcel;Landroid/os/Parcel;I)Z

    move-result v0

    if-eqz v0, :cond_unimpl

    invoke-virtual {v3}, Landroid/os/Parcel;->readException()V
    :try_end_parcel
    .catchall {:try_start_parcel .. :try_end_parcel} :catchall_parcel

    invoke-virtual {v3}, Landroid/os/Parcel;->recycle()V

    invoke-virtual {v2}, Landroid/os/Parcel;->recycle()V

    const/4 v0, 0x1

    return v0

    :cond_unimpl
    :try_start_unimpl
    new-instance v0, Landroid/os/RemoteException;

    const-string/jumbo v1, "Unimplemented"

    invoke-direct {v0, v1}, Landroid/os/RemoteException;-><init>(Ljava/lang/String;)V

    throw v0
    :try_end_unimpl
    .catchall {:try_start_unimpl .. :try_end_unimpl} :catchall_parcel

    :catchall_parcel
    move-exception v0

    invoke-virtual {v3}, Landroid/os/Parcel;->recycle()V

    invoke-virtual {v2}, Landroid/os/Parcel;->recycle()V

    throw v0
    :try_end_outer
    .catch Ljava/lang/Throwable; {:try_start_outer .. :try_end_outer} :catch_outer

    :catch_outer
    move-exception v0

    const/4 v1, 0x0

    sput-object v1, Lcom/android/server/lights/LightsService$LightImpl;->s10ExtBase:Landroid/os/IBinder;

    sput-object v1, Lcom/android/server/lights/LightsService$LightImpl;->s10ExtBinder:Landroid/os/IBinder;

    const-string/jumbo v1, "LightsService"

    const-string/jumbo v2, "s10TrySetExtendedBacklight fallback"

    invoke-static {v1, v2, v0}, Lcom/android/server/power/Slog;->e(Ljava/lang/String;Ljava/lang/String;Ljava/lang/Throwable;)I

    :cond_fail
    const/4 v0, 0x0

    return v0
.end method
"""


def patch_lights_service_hbm_smali(text: str) -> tuple[str, bool]:
    """Route 25600..48600 HBM backlight updates through ISehLights V1 extendedBrightness."""
    _check_class_header(text, OWNER_LIGHT_IMPL)
    method = _find_method(text, LIGHT_UNCHECKED_METHOD)
    body = method.group(0)
    has_helper_call = "->s10TrySetExtendedBacklight(" in body
    has_helper_def = f".method private static {LIGHT_HBM_HELPER}" in text
    has_fields = (
        ".field private static volatile s10ExtBase:Landroid/os/IBinder;" in text
        and ".field private static volatile s10ExtBinder:Landroid/os/IBinder;" in text
    )
    if has_helper_call or has_helper_def or has_fields or LIGHT_HBM_MARKER in text:
        required = (
            has_helper_call,
            has_helper_def,
            has_fields,
            "Lvendor/samsung/hardware/light/ISehLights;->DESCRIPTOR:Ljava/lang/String;" in text,
            "const/16 v2, 0x6400" in text,
            "const v2, 0xbdd8" in text,
        )
        if all(required):
            return text, False
        raise ValueError("Partially patched LightsService$LightImpl ISehLights HBM support detected")

    done_match = re.search(
        r"invoke-virtual \{p1, p0, v2\}, Landroid/hardware/light/ILights\$Stub\$Proxy;->setLightState"
        r"\(ILandroid/hardware/light/HwLightState;\)V\s+goto (:[A-Za-z0-9_]+)",
        body,
    )
    if not done_match:
        raise ValueError("Cannot locate ILights setLightState done goto label in setLightUnchecked")
    done_label = done_match.group(1)

    old_anchor = (
        "    const/4 p1, 0x0\n\n"
        "    iput-byte p1, v2, Landroid/hardware/light/HwLightState;->brightnessMode:B\n\n"
        "    iget-object p1, v1, Lcom/android/server/lights/LightsService;->mVintfLights:Lcom/android/server/lights/LightsService$VintfHalCache;"
    )
    new_anchor = (
        "    const/4 p1, 0x0\n\n"
        "    iput-byte p1, v2, Landroid/hardware/light/HwLightState;->brightnessMode:B\n\n"
        f"    {LIGHT_HBM_MARKER}\n"
        f"    invoke-static {{v1, p0, v2}}, {OWNER_LIGHT_IMPL}->{LIGHT_HBM_HELPER}\n\n"
        "    move-result p1\n\n"
        "    if-eqz p1, :cond_s10_std_lights\n\n"
        f"    goto {done_label}\n\n"
        "    :cond_s10_std_lights\n"
        "    iget-object p1, v1, Lcom/android/server/lights/LightsService;->mVintfLights:Lcom/android/server/lights/LightsService$VintfHalCache;"
    )
    updated_body = _replace_once(body, old_anchor, new_anchor, "LightsService$LightImpl.setLightUnchecked ISehLights HBM hook")
    updated_text = _replace_method_in_text(text, method, updated_body)
    updated_text = _replace_once(updated_text, "# instance fields\n", _LIGHT_HBM_STATIC_FIELDS + "# instance fields\n", "LightsService$LightImpl static fields")
    return updated_text.rstrip() + "\n\n" + _LIGHT_HBM_HELPER_SMALI.lstrip("\n"), True

def patch_wallpaper_display_helper_smali(text: str) -> tuple[str, bool]:
    """Use DisplayInfo logicalWidth/logicalHeight instead of getMaximumSizeDimension square."""
    _check_class_header(text, OWNER_WALLPAPER)
    method = _find_method(text, WALLPAPER_METHOD)
    body = method.group(0)
    if WALLPAPER_MARKER in body or "->getDisplayInfo(I)Landroid/view/DisplayInfo;" in body:
        required = (
            "->getDisplayInfo(I)Landroid/view/DisplayInfo;",
            "Landroid/view/DisplayInfo;->logicalWidth:I",
            "Landroid/view/DisplayInfo;->logicalHeight:I",
            "->getMaximumSizeDimension(I)I",
        )
        if not all(tok in body for tok in required):
            raise ValueError("Partially patched WallpaperDisplayHelper.ensureSaneWallpaperDisplaySize")
        return text, False

    old_method = (
        f".method public final {WALLPAPER_METHOD}\n"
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
        ".end method"
    )
    if body != old_method:
        raise ValueError("Unexpected WallpaperDisplayHelper.ensureSaneWallpaperDisplaySize body")

    new_method = (
        f".method public final {WALLPAPER_METHOD}\n"
        "    .locals 2\n\n"
        f"    {WALLPAPER_MARKER}\n"
        "    invoke-virtual {p0, p2}, Lcom/android/server/wallpaper/WallpaperDisplayHelper;->getDisplayInfo(I)Landroid/view/DisplayInfo;\n\n"
        "    move-result-object v0\n\n"
        "    if-eqz v0, :cond_18\n\n"
        "    iget v1, v0, Landroid/view/DisplayInfo;->logicalWidth:I\n\n"
        "    if-lez v1, :cond_18\n\n"
        "    iget v0, v0, Landroid/view/DisplayInfo;->logicalHeight:I\n\n"
        "    if-lez v0, :cond_18\n\n"
        "    iget p0, p1, Lcom/android/server/wallpaper/WallpaperDisplayHelper$DisplayData;->mWidth:I\n\n"
        "    if-ge p0, v1, :cond_11\n\n"
        "    iput v1, p1, Lcom/android/server/wallpaper/WallpaperDisplayHelper$DisplayData;->mWidth:I\n\n"
        "    :cond_11\n"
        "    iget p0, p1, Lcom/android/server/wallpaper/WallpaperDisplayHelper$DisplayData;->mHeight:I\n\n"
        "    if-ge p0, v0, :cond_17\n\n"
        "    iput v0, p1, Lcom/android/server/wallpaper/WallpaperDisplayHelper$DisplayData;->mHeight:I\n\n"
        "    :cond_17\n"
        "    return-void\n\n"
        "    :cond_18\n"
        "    invoke-virtual {p0, p2}, Lcom/android/server/wallpaper/WallpaperDisplayHelper;->getMaximumSizeDimension(I)I\n\n"
        "    move-result p0\n\n"
        "    iget p2, p1, Lcom/android/server/wallpaper/WallpaperDisplayHelper$DisplayData;->mWidth:I\n\n"
        "    if-ge p2, p0, :cond_22\n\n"
        "    iput p0, p1, Lcom/android/server/wallpaper/WallpaperDisplayHelper$DisplayData;->mWidth:I\n\n"
        "    :cond_22\n"
        "    iget p2, p1, Lcom/android/server/wallpaper/WallpaperDisplayHelper$DisplayData;->mHeight:I\n\n"
        "    if-ge p2, p0, :cond_28\n\n"
        "    iput p0, p1, Lcom/android/server/wallpaper/WallpaperDisplayHelper$DisplayData;->mHeight:I\n\n"
        "    :cond_28\n"
        "    return-void\n"
        ".end method"
    )
    return _replace_method_in_text(text, method, new_method), True


_SCREENSHOT_PATCHED_RE = re.compile(
    r"    const/16 v14, 0x7df\n\n"
    r"    if-ne v0, v14, (:cond_[0-9a-zA-Z_]+)\n\n"
    r"    if-nez v3, \1\n\n"
    r"    const/4 v0, 0x0\n\n"
    r"    goto (:goto_[0-9a-zA-Z_]+)\n\n"
    r"    \1\n"
    r"    invoke-virtual \{v1, v6, v0, v3, v12\}, Lcom/android/server/wm/WmScreenshotController;->findTargetSurfaceForSystemWindowTarget\(Lcom/android/server/wm/DisplayContent;IZLjava/lang/StringBuilder;\)Landroid/view/SurfaceControl;\n\n"
    r"    move-result-object v0\n"
    r"(?:    :try_end_[0-9a-zA-Z_]+\n    \.catchall \{[^}]+\} :[0-9a-zA-Z_]+\n)?"
    r"\n    \2"
)


def patch_wm_screenshot_controller_smali(text: str) -> tuple[str, bool]:
    """Capture full display for targetWindowType=0x7df, containTarget=false without stripping overlays."""
    _check_class_header(text, OWNER_WMSCREENSHOT)
    method = _find_method(text, SCREENSHOT_METHOD)
    body = method.group(0)
    stripped_body = _strip_comment_lines(body)
    if SCREENSHOT_MARKER in body or "0x7df" in stripped_body:
        if len(_SCREENSHOT_PATCHED_RE.findall(stripped_body)) != 1:
            raise ValueError("Partially patched WmScreenshotController.takeScreenshotToTargetWindow")
        return text, False

    old_block = (
        "    :try_start_f8\n"
        "    invoke-virtual {v1, v6, v0, v3, v12}, Lcom/android/server/wm/WmScreenshotController;->findTargetSurfaceForSystemWindowTarget(Lcom/android/server/wm/DisplayContent;IZLjava/lang/StringBuilder;)Landroid/view/SurfaceControl;\n\n"
        "    move-result-object v0\n\n"
        "    :goto_fc"
    )
    new_block = (
        "    :try_start_f8\n"
        f"    {SCREENSHOT_MARKER}\n"
        "    const/16 v14, 0x7df\n\n"
        "    if-ne v0, v14, :cond_s10_find_target\n\n"
        "    if-nez v3, :cond_s10_find_target\n\n"
        "    const/4 v0, 0x0\n\n"
        "    goto :goto_fc\n\n"
        "    :cond_s10_find_target\n"
        "    invoke-virtual {v1, v6, v0, v3, v12}, Lcom/android/server/wm/WmScreenshotController;->findTargetSurfaceForSystemWindowTarget(Lcom/android/server/wm/DisplayContent;IZLjava/lang/StringBuilder;)Landroid/view/SurfaceControl;\n\n"
        "    move-result-object v0\n\n"
        "    :goto_fc"
    )
    updated_body = _replace_once(body, old_block, new_block, "WmScreenshotController.takeScreenshotToTargetWindow 0x7df")
    return _replace_method_in_text(text, method, updated_body), True


def patch_atms_pif_smali(text: str) -> tuple[str, bool]:
    """Guard enforceTaskPermission in ATMS with PlayIntegrityHooks.shouldBypassTaskPermission."""
    _check_class_header(text, OWNER_ATMS)
    specs = (
        (ATMS_FOCUSED_METHOD, "getFocusedRootTaskInfo()", ":cond_pif_bypass_focus"),
        (ATMS_REGISTER_METHOD, "registerTaskStackListener()", ":cond_pif_bypass_reg"),
    )
    patched_flags = []
    for desc, msg, _ in specs:
        method = _find_method(text, desc)
        body = method.group(0)
        has_pif = PIF_MARKER in body
        if has_pif and ("if-nez v0," not in body or f'const-string/jumbo v0, "{msg}"' not in body):
            raise ValueError(f"Partially patched ActivityTaskManagerService PIF hook in {desc}")
        patched_flags.append(has_pif)
    if all(patched_flags):
        return text, False
    if any(patched_flags):
        raise ValueError("Partially patched ActivityTaskManagerService PIF hooks")

    current = text
    for desc, msg, label in specs:
        method = _find_method(current, desc)
        body = method.group(0)
        old_block = (
            f'    const-string/jumbo v0, "{msg}"\n\n'
            "    invoke-static {v0}, Lcom/android/server/wm/ActivityTaskManagerService;->enforceTaskPermission(Ljava/lang/String;)V"
        )
        new_block = (
            "    iget-object v0, p0, Lcom/android/server/wm/ActivityTaskManagerService;->mContext:Landroid/content/Context;\n\n"
            f"    invoke-static {{v0}}, {PIF_MARKER}\n\n"
            "    move-result v0\n\n"
            f"    if-nez v0, {label}\n\n"
            f'    const-string/jumbo v0, "{msg}"\n\n'
            "    invoke-static {v0}, Lcom/android/server/wm/ActivityTaskManagerService;->enforceTaskPermission(Ljava/lang/String;)V\n\n"
            f"    {label}"
        )
        updated_body = _replace_once(body, old_block, new_block, f"ATMS {desc}")
        current = _replace_method_in_text(current, method, updated_body)
    return current, True


def patch_dar_manager_service_smali(text: str) -> tuple[str, bool]:
    """Bypass Knox DAR integrity/DRK checks per @fwsec (#13)."""
    _check_class_header(text, OWNER_DAR)
    m_int = _find_method(text, DAR_INTEGRITY_METHOD)
    m_drk = _find_method(text, DAR_DRK_METHOD)
    is_int = _is_const_bool_return_method(m_int.group(0), 1)
    is_drk = _is_const_bool_return_method(m_drk.group(0), 1)
    if (DAR_INTEGRITY_MARKER in m_int.group(0) and not is_int) or (DAR_DRK_MARKER in m_drk.group(0) and not is_drk):
        raise ValueError("Partially patched DarManagerService KnoxPatch hooks")
    if is_int and is_drk:
        return text, False
    if is_int != is_drk:
        raise ValueError("Partially patched DarManagerService KnoxPatch hooks")

    new_int = (
        f".method public final {DAR_INTEGRITY_METHOD}\n"
        "    .locals 1\n\n"
        f"    {DAR_INTEGRITY_MARKER}\n"
        "    const/4 v0, 0x1\n\n"
        "    return v0\n"
        ".end method"
    )
    new_drk = (
        f".method public final {DAR_DRK_METHOD}\n"
        "    .locals 1\n\n"
        f"    {DAR_DRK_MARKER}\n"
        "    const/4 v0, 0x1\n\n"
        "    return v0\n"
        ".end method"
    )
    current = _replace_method_in_text(text, m_int, new_int)
    m_drk2 = _find_method(current, DAR_DRK_METHOD)
    current = _replace_method_in_text(current, m_drk2, new_drk)
    return current, True


def patch_storage_manager_service_smali(text: str) -> tuple[str, bool]:
    """Return false from StorageManagerService.isRootedDevice() per @fwsec (#13)."""
    _check_class_header(text, OWNER_STORAGE)
    method = _find_method(text, STORAGE_ROOTED_METHOD)
    body = method.group(0)
    is_const0 = _is_const_bool_return_method(body, 0)
    if STORAGE_ROOT_MARKER in body and not is_const0:
        raise ValueError("Partially patched StorageManagerService.isRootedDevice")
    if is_const0:
        return text, False
    new_method = (
        f".method public static {STORAGE_ROOTED_METHOD}\n"
        "    .locals 1\n\n"
        f"    {STORAGE_ROOT_MARKER}\n"
        "    const/4 v0, 0x0\n\n"
        "    return v0\n"
        ".end method"
    )
    return _replace_method_in_text(text, method, new_method), True


_ATTEST_OLD_BLOCK = (
    "    iget-boolean v0, p1, Lcom/samsung/android/security/keystore/AttestParameterSpec;->mVerifiableIntegrity:Z\n\n"
    '    const-string v3, "AttestationUtils"\n\n'
    "    if-eqz v0, :cond_139\n\n"
    "    const v0, 0x700008fe"
)
_ATTEST_PATCHED_SEQ = '    const-string v3, "AttestationUtils"\n\n    const v0, 0x700008fe'


def patch_attestation_utils_smali(text: str) -> tuple[str, bool]:
    """Always emit verifiable integrity keymint param when KeyAttestation runs (#13)."""
    _check_class_header(text, OWNER_ATTESTATION)
    stripped = _strip_comment_lines(text)
    if ATTESTATION_MARKER in text or _ATTEST_PATCHED_SEQ in stripped:
        if _ATTEST_OLD_BLOCK in text or stripped.count(_ATTEST_PATCHED_SEQ) != 1:
            raise ValueError("Partially patched AttestationUtils")
        return text, False
    if "\n    :cond_139\n" not in text:
        raise ValueError("Expected :cond_139 branch label in AttestationUtils")
    new_block = f"    {ATTESTATION_MARKER}\n{_ATTEST_PATCHED_SEQ}"
    return _replace_once(text, _ATTEST_OLD_BLOCK, new_block, "AttestationUtils mVerifiableIntegrity"), True


_SMARTMGR_PATCHED_SEQ = (
    "    invoke-virtual {v12, v0}, Ljava/util/ArrayList;->add(Ljava/lang/Object;)Z\n\n"
    "    iget-wide v1, v0, Lgc/e;->f:J\n\n"
    "    invoke-static {}, Landroid/os/SystemClock;->elapsedRealtime()J\n\n"
    "    move-result-wide v3\n\n"
    "    sub-long/2addr v1, v3\n\n"
    "    const-wide/16 v3, 0x0\n\n"
    "    invoke-static {v1, v2, v3, v4}, Ljava/lang/Math;->max(JJ)J\n\n"
    "    move-result-wide v1\n\n"
    "    iput-wide v1, v0, Lgc/e;->f:J\n\n"
    "    iput-wide v1, v6, Lfc/c;->c:J\n\n"
    "    iget v0, v0, Lgc/e;->a:I\n\n"
    "    iput v0, v6, Lfc/c;->d:I"
)


def patch_smartmanager_battery_history_smali(text: str) -> tuple[str, bool]:
    """Anchor empty-SDHMS fallback timestamp to boot time instead of now."""
    _check_class_header(text, OWNER_SMARTMGR_HIST)
    method = _find_method(text, "k()V")
    body = method.group(0)
    stripped_body = _strip_comment_lines(body)
    if SMARTMGR_MARKER in body or "Landroid/os/SystemClock;->elapsedRealtime()J" in stripped_body:
        if _SMARTMGR_PATCHED_SEQ not in stripped_body:
            raise ValueError("Partially patched SmartManager_v5 Lfc/c;->k()")
        return text, False
    if "getBatteryEventHistory" not in body:
        raise ValueError("Expected getBatteryEventHistory inside SmartManager_v5 Lfc/c;->k()")

    old_block = (
        "    :cond_c8\n"
        "    invoke-virtual {v12, v0}, Ljava/util/ArrayList;->add(Ljava/lang/Object;)Z\n\n"
        "    iget-wide v1, v0, Lgc/e;->f:J\n\n"
        "    iput-wide v1, v6, Lfc/c;->c:J\n\n"
        "    iget v0, v0, Lgc/e;->a:I\n\n"
        "    iput v0, v6, Lfc/c;->d:I\n\n"
        "    goto/16 :goto_644"
    )
    new_block = (
        "    :cond_c8\n"
        f"    {SMARTMGR_MARKER}\n"
        f"{_SMARTMGR_PATCHED_SEQ}\n\n"
        "    goto/16 :goto_644"
    )
    updated_body = _replace_once(body, old_block, new_block, "SmartManager_v5 Lfc/c empty-SDHMS fallback")
    return _replace_method_in_text(text, method, updated_body), True


def update_prop_text(text: str, updates: dict[str, str]) -> tuple[str, dict[str, dict[str, str | None]]]:
    """Update or append key=value properties cleanly, rejecting duplicate keys."""
    lines = text.splitlines()
    ends_with_newline = text.endswith("\n") or text == ""
    seen: dict[str, list[int]] = {k: [] for k in updates}
    existing: dict[str, str | None] = {k: None for k in updates}

    for idx, line in enumerate(lines):
        if line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        if key in updates:
            seen[key].append(idx)
            existing[key] = val

    for key, idxs in seen.items():
        if len(idxs) > 1:
            raise ValueError(f"Duplicate property key {key!r} ({len(idxs)} occurrences)")

    changes: dict[str, dict[str, str | None]] = {}
    for key, new_val in updates.items():
        old_val = existing[key]
        if old_val == new_val:
            continue
        if seen[key]:
            lines[seen[key][0]] = f"{key}={new_val}"
        else:
            lines.append(f"{key}={new_val}")
        changes[key] = {"from": old_val, "to": new_val}

    if not changes:
        return text, {}
    result = "\n".join(lines) + ("\n" if ends_with_newline else "")
    return result, changes


def reconcile_prop_file(path: Path, root: Path, updates: dict[str, str]) -> tuple[bool, dict[str, dict[str, str | None]]]:
    """Atomically apply property updates preserving metadata, xattrs, and CoW safety."""
    _assert_safe_file(path, root, str(path))
    before = path.read_text(encoding="utf-8")
    after, changes = update_prop_text(before, updates)
    if not changes:
        return False, {}
    _atomic_replace(path, after.encode("utf-8"))
    return True, changes


def _owner_rel_smali(owner: str) -> str:
    if not owner.startswith("L") or not owner.endswith(";"):
        raise ValueError(f"Invalid class descriptor: {owner}")
    return owner[1:-1] + ".smali"


def _patch_archive_dexes(
    archive_path: Path,
    owner_patchers: dict[str, tuple],
    *,
    zipalign_bin: Path | None = None,
    retain_cert: bool = False,
    verify_ce_preserved: bool = False,
) -> dict:
    """Baksmali/patch/smali affected DEX entries with fail-closed class inventory validation."""
    with zipfile.ZipFile(archive_path) as zf:
        if zf.testzip() is not None:
            raise ValueError(f"Corrupt zip archive: {archive_path}")
        dex_entries = [n for n in zf.namelist() if re.fullmatch(r"classes\d*\.dex", n)]
        if not dex_entries:
            raise ValueError(f"No DEX entries found in {archive_path}")
        entry_classes = {name: set(dex_classes(zf.read(name))) for name in dex_entries}

        by_entry: dict[str, list[tuple[str, tuple]]] = {}
        ce_entry: str | None = None
        if verify_ce_preserved:
            ce_matches = [n for n, cls in entry_classes.items() if OWNER_CE_STORAGE in cls]
            if len(ce_matches) > 1:
                raise ValueError(f"Expected {OWNER_CE_STORAGE} in at most 1 DEX, found {ce_matches}")
            if ce_matches:
                ce_entry = ce_matches[0]

        for owner, patchers in owner_patchers.items():
            matches = [n for n, cls in entry_classes.items() if owner in cls]
            if len(matches) != 1:
                raise ValueError(f"Expected owner {owner} in 1 DEX of {archive_path.name}, found {matches}")
            by_entry.setdefault(matches[0], []).append((owner, patchers))

    original_sha = digest(archive_path)
    patched_dexes: dict[str, bytes] = {}
    applied: list[str] = []
    skipped_already_patched: list[str] = []

    with tempfile.TemporaryDirectory(prefix="s10-svc-dex-") as tmp:
        tmp_dir = Path(tmp)
        by_entry_scan = {**by_entry}
        if ce_entry and ce_entry not in by_entry_scan:
            by_entry_scan[ce_entry] = []

        for entry, items in sorted(by_entry_scan.items()):
            smali_dir = tmp_dir / f"smali_{entry.replace('.', '_')}"
            subprocess.run(
                ["baksmali", "d", "--debug-info", "false", "-l", "-j", "8", "-o", str(smali_dir), f"{archive_path}/{entry}"],
                check=True,
                capture_output=True,
                text=True,
            )

            ce_before = False
            ce_file = smali_dir / _owner_rel_smali(OWNER_CE_STORAGE)
            if verify_ce_preserved and entry == ce_entry and ce_file.is_file():
                ce_before = 'const-string p2, "!"' in ce_file.read_text(encoding="utf-8")

            entry_changed = False
            for owner, patchers in items:
                sfile = smali_dir / _owner_rel_smali(owner)
                if not sfile.is_file():
                    raise ValueError(f"Missing disassembled smali file: {sfile}")
                text = sfile.read_text(encoding="utf-8")
                owner_changed = False
                for fn in patchers:
                    text, changed = fn(text)
                    if changed:
                        owner_changed = True
                if owner_changed:
                    sfile.write_text(text, encoding="utf-8")
                    entry_changed = True
                    applied.append(owner)
                else:
                    skipped_already_patched.append(owner)

            if verify_ce_preserved and entry == ce_entry and ce_file.is_file():
                ce_after = 'const-string p2, "!"' in ce_file.read_text(encoding="utf-8")
                if ce_before and not ce_after:
                    raise ValueError("s10_ce_storage unlockCeStorage sentinel was unexpectedly removed")

            if not entry_changed:
                continue

            out_dex = tmp_dir / f"patched_{entry}"
            subprocess.run(
                ["smali", "a", "-a", "35", "-j", "8", "-o", str(out_dex), str(smali_dir)],
                check=True,
                capture_output=True,
                text=True,
            )
            new_bytes = out_dex.read_bytes()
            if set(dex_classes(new_bytes)) != entry_classes[entry]:
                raise ValueError(f"Class inventory changed when repacking {archive_path.name}/{entry}")
            patched_dexes[entry] = new_bytes

        if patched_dexes:
            raw_zip = tmp_dir / ("raw_" + archive_path.name)
            with zipfile.ZipFile(archive_path) as source, zipfile.ZipFile(raw_zip, "w") as packed:
                packed.comment = source.comment
                for info in source.infolist():
                    payload = patched_dexes.get(info.filename)
                    if payload is None:
                        payload = source.read(info.filename)
                    packed.writestr(copy.copy(info), payload)

            with zipfile.ZipFile(archive_path) as source, zipfile.ZipFile(raw_zip) as check_zip:
                for name in source.namelist():
                    if name not in patched_dexes and check_zip.read(name) != source.read(name):
                        raise ValueError(f"Unrelated archive entry changed in {archive_path.name}: {name}")

            final_path = raw_zip
            if zipalign_bin is not None:
                if not zipalign_bin.is_file():
                    raise FileNotFoundError(f"Missing zipalign binary: {zipalign_bin}")
                aligned_zip = tmp_dir / ("aligned_" + archive_path.name)
                subprocess.run(
                    [str(zipalign_bin), "-f", "-p", "4", str(raw_zip), str(aligned_zip)],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                if retain_cert:
                    retain_oem_certificate(archive_path, aligned_zip)
                subprocess.run(
                    [str(zipalign_bin), "-c", "-p", "4", str(aligned_zip)],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                final_path = aligned_zip

            _atomic_replace(archive_path, final_path.read_bytes())

    return {
        "original_sha256": original_sha,
        "sha256": digest(archive_path),
        "changed": bool(patched_dexes),
        "patched_dexes": sorted(patched_dexes),
        "applied_owners": applied,
        "already_patched_owners": skipped_already_patched,
    }


def assess_face_daemon_bridge(system: Path) -> dict:
    """Evaluate #14 services.jar Face IFaceDaemon bridge viability against S10 BioFaceService/faced."""
    services_jar = system / SERVICES_REL
    bioface_apk = system / "priv-app/BioFaceService/BioFaceService.apk"
    faced_bin = system / "bin/faced"
    with zipfile.ZipFile(services_jar) as zf:
        svc_classes: set[str] = set()
        has_ifacedaemon_in_services = False
        for name in zf.namelist():
            if name.endswith(".dex"):
                raw = zf.read(name)
                svc_classes.update(dex_classes(raw))
                if b"IFaceDaemon" in raw:
                    has_ifacedaemon_in_services = True

    has_aosp_hidl_adapter = "Lcom/android/server/biometrics/sensors/face/hidl/HidlToAidlSensorAdapter;" in svc_classes
    has_aosp_aidl_provider = "Lcom/android/server/biometrics/sensors/face/aidl/FaceProvider;" in svc_classes
    return {
        "viable_in_services_jar_only": False,
        "services_jar_has_ifacedaemon_bridge": has_ifacedaemon_in_services,
        "services_jar_has_aosp_face_hidl_adapter": has_aosp_hidl_adapter,
        "services_jar_has_aosp_face_aidl_provider": has_aosp_aidl_provider,
        "bioface_apk_present": bioface_apk.is_file(),
        "faced_binary_present": faced_bin.is_file(),
        "blocking_contract_gap": (
            "S10 faced exposes proprietary Binder com.samsung.android.bio.face.IFaceDaemon "
            "with Java Camera2 frame capture in BioFaceService (service name 'samsung.face', SDK 31), "
            "whereas One UI 9 services.jar FaceService/FaceProvider registers AOSP 'face' expecting "
            "android.hardware.biometrics.face.IFace AIDL or IBiometricsFace@1.0/ISehBiometricsFace HIDL."
        ),
    }


def resolve_vendor_dir(system: Path, vendor: Path | None) -> Path:
    """Resolve explicit vendor path or candidate sibling vendor dir."""
    if vendor is not None:
        return vendor
    for candidate in (system.parent / "vendor", system.parent.parent / "vendor"):
        if (candidate / VENDOR_PROP_REL).is_file():
            return candidate
    raise ValueError(f"Could not locate vendor partition directory alongside {system}")


def _validate_target_contract(checkout: Path, system: Path, vendor: Path) -> str:
    if not checkout.is_dir() or not system.is_dir() or not vendor.is_dir():
        raise ValueError("checkout, system, and vendor must be existing directories")
    vendor_prop = vendor / VENDOR_PROP_REL
    system_prop = system / SYSTEM_PROP_REL
    product_prop = system / PRODUCT_PROP_REL
    _assert_safe_file(vendor_prop, vendor, "vendor/build.prop")
    _assert_safe_file(system_prop, system, "system/build.prop")
    _assert_safe_file(product_prop, system, "system/product/etc/build.prop")
    _assert_safe_file(system / SERVICES_REL, system, SERVICES_REL)
    _assert_safe_file(system / SMARTMANAGER_REL, system, SMARTMANAGER_REL)

    hw = properties(vendor_prop)
    sys_props = properties(system_prop)
    model = hw.get("ro.product.vendor.model", [])
    if (
        hw.get("ro.board.platform") != ["universal9820"]
        or len(model) != 1
        or model[0] not in MODELS
        or sys_props.get("ro.build.version.sdk") != ["37"]
    ):
        raise RuntimeError("Expected the SDK 37 Exynos 9820 S10 target")
    return model[0]



def configure_hbm_lights(checkout: Path, system: Path, vendor: Path | None = None) -> dict:
    """Patch BacklightAdapter 486 HBM clamp and LightsService ISehLights extended brightness."""
    checkout = Path(checkout)
    system = Path(system)
    resolved_vendor = None
    if vendor is not None:
        resolved_vendor = resolve_vendor_dir(system, Path(vendor))
        _assert_safe_file(resolved_vendor / VENDOR_PROP_REL, resolved_vendor, "vendor/build.prop")
        hw = properties(resolved_vendor / VENDOR_PROP_REL)
        if (
            hw.get("ro.board.platform") != ["universal9820"]
            or hw.get("ro.product.vendor.model", [None])[0] not in MODELS
        ):
            raise RuntimeError("Expected an Exynos 9820 S10 vendor directory")
    _assert_safe_file(system / SERVICES_REL, system, SERVICES_REL)
    zipalign_bin = checkout / ZIPALIGN_REL
    if not zipalign_bin.is_file():
        raise FileNotFoundError(f"Missing zipalign host tool: {zipalign_bin}")
    services_report = _patch_archive_dexes(
        system / SERVICES_REL,
        {
            OWNER_BACKLIGHT: (patch_backlight_adapter_smali,),
            OWNER_LIGHT_IMPL: (patch_lights_service_hbm_smali,),
        },
        zipalign_bin=zipalign_bin,
        verify_ce_preserved=True,
    )
    return {
        "vendor_validated": str(resolved_vendor) if resolved_vendor is not None else None,
        "services_jar": services_report,
    }


def configure(
    checkout: Path,
    system: Path,
    vendor: Path | None = None,
    *,
    reconcile_webview: bool = True,
) -> dict:
    """Apply #7, #10a, #10b, #20, #6, and #13 services/display/FRP/battery fixes atomically."""
    checkout = Path(checkout)
    system = Path(system)
    vendor = resolve_vendor_dir(system, Path(vendor) if vendor is not None else None)
    model = _validate_target_contract(checkout, system, vendor)

    zipalign_bin = checkout / ZIPALIGN_REL
    if not zipalign_bin.is_file():
        raise FileNotFoundError(f"Missing zipalign host tool: {zipalign_bin}")

    webview_target = system / s10_webview.PATH
    webview_input = checkout / WEBVIEW_INPUT_REL
    if reconcile_webview and webview_target.exists():
        _assert_safe_file(webview_target, system, s10_webview.PATH)
        wv_sha = digest(webview_target)
        if wv_sha == s10_webview.OUTPUT_SHA:
            webview_report = {
                "status": "already_dualabi",
                "files": {s10_webview.PATH: wv_sha},
            }
        elif wv_sha == s10_webview.INPUT_SHA:
            webview_report = {"status": "upgraded", **s10_webview.configure(system, webview_input)}
        else:
            raise ValueError(f"Unexpected WebViewGoogle64.apk sha256: {wv_sha}")
    else:
        webview_report = {"status": "skipped"}

    services_owners = {
        OWNER_BACKLIGHT: (patch_backlight_adapter_smali,),
        OWNER_LIGHT_IMPL: (patch_lights_service_hbm_smali,),
        OWNER_WALLPAPER: (patch_wallpaper_display_helper_smali,),
        OWNER_WMSCREENSHOT: (patch_wm_screenshot_controller_smali,),
        OWNER_ATMS: (patch_atms_pif_smali,),
        OWNER_DAR: (patch_dar_manager_service_smali,),
        OWNER_STORAGE: (patch_storage_manager_service_smali,),
        OWNER_ATTESTATION: (patch_attestation_utils_smali,),
    }
    services_report = _patch_archive_dexes(
        system / SERVICES_REL,
        services_owners,
        verify_ce_preserved=True,
    )

    smartmanager_report = _patch_archive_dexes(
        system / SMARTMANAGER_REL,
        {OWNER_SMARTMGR_HIST: (patch_smartmanager_battery_history_smali,)},
        zipalign_bin=zipalign_bin,
        retain_cert=True,
    )

    vendor_prop_changed, vendor_prop_changes = reconcile_prop_file(
        vendor / VENDOR_PROP_REL, vendor, VENDOR_FRP_PROPS
    )
    product_prop_changed, product_prop_changes = reconcile_prop_file(
        system / PRODUCT_PROP_REL, system, PRODUCT_FRP_PROPS
    )
    system_prop_changed, system_prop_changes = reconcile_prop_file(
        system / SYSTEM_PROP_REL, system, SYSTEM_ABI_PROPS
    )

    face_bridge_assessment = assess_face_daemon_bridge(system)

    changed_files: list[str] = []
    if services_report["changed"]:
        changed_files.append(SERVICES_REL)
    if smartmanager_report["changed"]:
        changed_files.append(SMARTMANAGER_REL)
    if vendor_prop_changed:
        changed_files.append("vendor/" + VENDOR_PROP_REL)
    if product_prop_changed:
        changed_files.append(PRODUCT_PROP_REL)
    if system_prop_changed:
        changed_files.append(SYSTEM_PROP_REL)
    if webview_report.get("status") == "upgraded":
        changed_files.append(s10_webview.PATH)

    return {
        "model": model,
        "changed_files": changed_files,
        "services_jar": services_report,
        "smartmanager_v5": smartmanager_report,
        "props": {
            "vendor_build_prop": {"changed": vendor_prop_changed, "changes": vendor_prop_changes},
            "product_build_prop": {"changed": product_prop_changed, "changes": product_prop_changes},
            "system_build_prop": {"changed": system_prop_changed, "changes": system_prop_changes},
        },
        "webview": webview_report,
        "face_bridge_assessment": face_bridge_assessment,
        "notes": {
            "sdrToHdrSpline_plateau_slope_zero": (
                "m1sxxx RRO config_sdrHdrMapHdrNits clamps at 1500 nits from index 300..501; "
                "': 0.0' in dumpsys is segment dY/dX slope, not 0 nit output, and BacklightAdapter "
                "clamps all values <= 255 before 0xFF000000 ARGB packing."
            ),
            "battery_service_mSavedFullStatusDuration": (
                "BattInfoManager prints 'unsupported' when S10 kernel lacks full-status sysfs; "
                "benign vs SmartManager_v5 empty-SDHMS fallback."
            ),
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--system", type=Path, required=True)
    parser.add_argument("--vendor", type=Path, default=None)
    parser.add_argument("--skip-webview", action="store_true")
    args = parser.parse_args(argv)
    report = configure(
        args.checkout,
        args.system,
        args.vendor,
        reconcile_webview=not args.skip_webview,
    )
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
