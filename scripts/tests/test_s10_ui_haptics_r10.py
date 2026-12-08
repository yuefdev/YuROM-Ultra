#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit and roundtrip tests for s10_ui_haptics_r10 (R37 r10 UI cutout, haptics, About phone)."""

from __future__ import annotations

import errno
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
CHECKOUT = SCRIPTS_DIR.parent
sys.path.insert(0, str(SCRIPTS_DIR))

from build_artisan_control import signing_block
import s10_ui_haptics_r10 as mod


def _compile_and_roundtrip_smali(files: dict[str, str]) -> dict[str, str]:
    """Assemble smali classes at API 35 and disassemble back via baksmali."""
    with tempfile.TemporaryDirectory(prefix="s10-ui-haptics-unit-") as td:
        root = Path(td)
        src_dir = root / "src"
        for rel, content in files.items():
            target = src_dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")

        dex_path = root / "classes.dex"
        res = subprocess.run(
            ["smali", "a", "-a", "35", "-j", "4", "-o", str(dex_path), str(src_dir)],
            check=True,
            capture_output=True,
            text=True,
        )
        if not dex_path.is_file():
            raise RuntimeError(f"smali failed to emit {dex_path}: {res.stderr}")
        dis_dir = root / "dis"
        subprocess.run(
            ["baksmali", "d", "--debug-info", "false", "-l", "-j", "4", "-o", str(dis_dir), str(dex_path)],
            check=True,
            capture_output=True,
            text=True,
        )
        return {rel: (dis_dir / rel).read_text(encoding="utf-8") for rel in files}


def _pack_archive(path: Path, dex_map: dict[str, bytes], *, with_fake_sig_block: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("AndroidManifest.xml", b"stub-manifest")
        for name, data in dex_map.items():
            zf.writestr(name, data)
    if with_fake_sig_block:
        raw = path.read_bytes()
        eocd = raw.rfind(b"PK\x05\x06")
        cd_offset = struct.unpack_from("<I", raw, eocd + 16)[0]
        payload = b"S10_FAKE_OEM_CERT_BLOCK"
        block_size = 8 + len(payload) + 16
        sig_block = struct.pack("<Q", block_size) + payload + struct.pack("<Q", block_size) + b"APK Sig Block 42"
        updated = bytearray(raw[:cd_offset] + sig_block + raw[cd_offset:])
        struct.pack_into("<I", updated, eocd + len(sig_block) + 16, cd_offset + len(sig_block))
        path.write_bytes(bytes(updated))


def _assemble_smali_dict(files: dict[str, str]) -> bytes:
    with tempfile.TemporaryDirectory(prefix="s10-dex-asm-") as td:
        root = Path(td)
        src_dir = root / "src"
        for rel, content in files.items():
            p = src_dir / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
        out = root / "out.dex"
        res = subprocess.run(
            ["smali", "a", "-a", "35", "-j", "4", "-o", str(out), str(src_dir)],
            check=True,
            capture_output=True,
            text=True,
        )
        if not out.is_file():
            raise RuntimeError(f"smali did not produce {out}: {res.stderr}")
        return out.read_bytes()


def _build_synthetic_framework_res(out_apk: Path) -> None:
    """Compile a minimal framework-res APK defining the private overlay resource IDs."""
    tools = CHECKOUT / mod.SDK_TOOLS_REL
    with tempfile.TemporaryDirectory(prefix="s10-fwres-") as td:
        work = Path(td)
        res_dir = work / "res/values"
        res_dir.mkdir(parents=True)
        (work / "AndroidManifest.xml").write_text(
            '<manifest xmlns:android="http://schemas.android.com/apk/res/android" package="android" '
            'android:versionCode="37" android:versionName="17">'
            '<uses-sdk android:minSdkVersion="31" android:targetSdkVersion="37" />'
            '<application android:hasCode="false" /></manifest>\n',
            encoding="utf-8",
        )
        (res_dir / "config.xml").write_text(
            """<?xml version="1.0" encoding="utf-8"?>
<resources>
    <attr name="versionCode" format="integer" />
    <attr name="versionName" format="string" />
    <attr name="minSdkVersion" format="integer|string" />
    <attr name="targetSdkVersion" format="integer|string" />
    <attr name="isStatic" format="boolean" />
    <attr name="priority" format="integer" />
    <attr name="targetPackage" format="string" />
    <attr name="hasCode" format="boolean" />
    <public type="attr" name="hasCode" id="0x0101000c" />
    <public type="attr" name="priority" id="0x0101001c" />
    <public type="attr" name="targetPackage" id="0x01010021" />
    <public type="attr" name="minSdkVersion" id="0x0101020c" />
    <public type="attr" name="versionCode" id="0x0101021b" />
    <public type="attr" name="versionName" id="0x0101021c" />
    <public type="attr" name="targetSdkVersion" id="0x01010270" />
    <public type="attr" name="isStatic" id="0x0101055a" />
    <string name="config_mainBuiltInDisplayCutout" translatable="false"></string>
    <dimen name="status_bar_height_portrait">30dp</dimen>
    <dimen name="status_bar_camera_top_margin">0dp</dimen>
    <dimen name="status_bar_camera_bottom_margin">0dp</dimen>
    <dimen name="status_bar_camera_side_padding">0dp</dimen>
    <dimen name="status_bar_indicator_corner_padding">0dp</dimen>
    <item name="status_bar_scale_garden_fixed_ratio" format="float" type="dimen">0</item>
    <integer-array name="config_valuesOfDefaultMagnitudeLevel"><item>0</item></integer-array>
    <integer-array name="config_valuesOfDefaultMagnitudeLevelFrequency"><item>0</item></integer-array>
    <integer-array name="config_valuesOfDefaultTouchMagnitudeLevel"><item>0</item></integer-array>
    <integer-array name="config_valuesOfDefaultTouchMagnitudeLevelFrequency"><item>0</item></integer-array>
    <integer name="config_defaultAlarmVibrationIntensity">3</integer>
    <integer name="config_defaultHapticFeedbackIntensity">2</integer>
    <integer name="config_defaultKeyboardVibrationIntensity">2</integer>
    <integer name="config_defaultMediaVibrationIntensity">2</integer>
    <integer name="config_defaultNotificationVibrationIntensity">2</integer>
    <integer name="config_defaultRingVibrationIntensity">2</integer>
    <integer name="config_defaultVibrationAmplitude">255</integer>
</resources>
""",
            encoding="utf-8",
        )
        subprocess.run([str(tools / "aapt2"), "compile", "--dir", str(work / "res"), "-o", str(work / "compiled.zip")], check=True)
        out_apk.parent.mkdir(parents=True, exist_ok=True)
        android_jar = CHECKOUT / "out/host-tools/android-sdk-36/platform/android-36-ext19/android.jar"
        subprocess.run(
            [
                str(tools / "aapt2"),
                "link",
                "-o",
                str(out_apk),
                "--manifest",
                str(work / "AndroidManifest.xml"),
                "-I",
                str(android_jar),
                "--auto-add-overlay",
                str(work / "compiled.zip"),
            ],
            check=True,
        )


_NO_CUTOUT_FIXTURE = """.class public final Lcom/android/systemui/statusbar/phone/IndicatorGardenAlgorithmNoCutout;
.super Lcom/android/systemui/statusbar/phone/IndicatorGardenAlgorithm;
.source "IndicatorGardenAlgorithmNoCutout.kt"

.method public constructor <init>(Landroid/content/Context;Lcom/android/systemui/statusbar/phone/IndicatorGardenInputProperties;)V
    .locals 0

    invoke-direct {p0, p1, p2}, Lcom/android/systemui/statusbar/phone/IndicatorGardenAlgorithm;-><init>(Landroid/content/Context;Lcom/android/systemui/statusbar/phone/IndicatorGardenInputProperties;)V

    return-void
.end method

.method public final calculateCenterContainerMaxWidth()I
    .locals 1

    const/4 v0, 0x0

    return v0
.end method

.method public final calculateLeftContainerMaxWidth(Lcom/android/systemui/statusbar/phone/IndicatorGarden;)I
    .locals 0

    const/4 p0, 0x0

    return p0
.end method

.method public final calculateLeftPadding()I
    .locals 2

    const/4 v0, 0x0

    const/4 v1, 0x0

    invoke-static {p0, v0, v1}, Lcom/artisanrom/control/S10IndicatorInsets;->padding(Ljava/lang/Object;IZ)I

    move-result v0

    return v0
.end method

.method public final calculateRightContainerMaxWidth(Lcom/android/systemui/statusbar/phone/IndicatorGarden;)I
    .locals 0

    const/4 p0, 0x0

    return p0
.end method

.method public final calculateRightPadding()I
    .locals 2

    const/4 v0, 0x0

    const/4 v1, 0x1

    invoke-static {p0, v0, v1}, Lcom/artisanrom/control/S10IndicatorInsets;->padding(Ljava/lang/Object;IZ)I

    move-result v0

    return v0
.end method
"""

_INDICATOR_STUBS = {
    "com/artisanrom/control/S10IndicatorInsets.smali": """.class public final Lcom/artisanrom/control/S10IndicatorInsets;
.super Ljava/lang/Object;
.method public static padding(Ljava/lang/Object;IZ)I
    .locals 0
    return p1
.end method
""",
    "com/android/systemui/statusbar/phone/IndicatorGardenInputProperties.smali": """.class public final Lcom/android/systemui/statusbar/phone/IndicatorGardenInputProperties;
.super Ljava/lang/Object;
.field public cutoutTopMarginB:I
""",
    "com/android/systemui/statusbar/phone/IndicatorGarden.smali": """.class public interface abstract Lcom/android/systemui/statusbar/phone/IndicatorGarden;
.super Ljava/lang/Object;
""",
    "com/android/systemui/statusbar/phone/IndicatorGardenAlgorithm.smali": """.class public Lcom/android/systemui/statusbar/phone/IndicatorGardenAlgorithm;
.super Ljava/lang/Object;
.field public final inputProperties:Lcom/android/systemui/statusbar/phone/IndicatorGardenInputProperties;
.method public constructor <init>(Landroid/content/Context;Lcom/android/systemui/statusbar/phone/IndicatorGardenInputProperties;)V
    .locals 0
    invoke-direct {p0}, Ljava/lang/Object;-><init>()V
    iput-object p2, p0, Lcom/android/systemui/statusbar/phone/IndicatorGardenAlgorithm;->inputProperties:Lcom/android/systemui/statusbar/phone/IndicatorGardenInputProperties;
    return-void
.end method
.method public calculateCameraTopMargin()I
    .locals 1
    const/4 v0, 0x6
    return v0
.end method
.method public final getHasCutoutForIndicator()Z
    .locals 1
    const/4 v0, 0x1
    return v0
.end method
""",
}

_NATIVE_WRAPPER_FIXTURE = """.class public Lcom/android/server/vibrator/VibratorController$NativeWrapper;
.super Ljava/lang/Object;
.field public mNativePtr:J
.method public constructor <init>()V
    .locals 0
    invoke-direct {p0}, Ljava/lang/Object;-><init>()V
    return-void
.end method
.method private static native getAmplitudeList(JI)[I
.end method
.method private static native getNumberOfPrebakedHapticPattern(J)I
.end method
.method private static native hasFeature(JLjava/lang/String;)Z
.end method
.method private static native performCommonInputff(J[IZI)V
.end method
.method private static native performHapticEngine(J[II)V
.end method
.method private static native performPrebakedHapticPattern(JJJZ)V
.end method
.method private static native sehPerformEffect(JJJLcom/android/server/vibrator/Vibration;Z)J
.end method
.method private static native setAmplitude(JF)V
.end method
.method private static native setFoldState(JZ)V
.end method
.method private static native setForceTouchAmplitude(JJ)V
.end method
.method private static native setFrequencyType(JJ)V
.end method
.method private static native setIntensity(JJ)V
.end method
.method private static native setTentState(JZ)V
.end method
.method private static native supportIntensityControl(J)Z
.end method
.method private static native supportsEnhancedSamsungHapticPattern(J)Z
.end method
.method private static native supportsFoldState(J)Z
.end method
.method private static native supportsFrequencyControl(J)Z
.end method
.method private static native supportsHapticEngine(J)Z
.end method
.method private static native supportsHasFeature(J)Z
.end method
.method private static native supportsPrebakedHapticPattern(J)Z
.end method
.method private static native supportsTentState(J)Z
.end method
.method public final getAmplitudeList(I)[I
    .locals 1
    const/4 v0, 0x0
    return-object v0
.end method
.method public final getNumberOfPrebakedHapticPattern()I
    .locals 1
    const/4 v0, 0x0
    return v0
.end method
.method public final hasFeature(Ljava/lang/String;)Z
    .locals 1
    const/4 v0, 0x0
    return v0
.end method
.method public final performCommonInputff([IZI)V
    .locals 0
    return-void
.end method
.method public final performHapticEngine([II)V
    .locals 0
    return-void
.end method
.method public final performPrebakedHapticPattern(JJZ)V
    .locals 0
    return-void
.end method
.method public final sehPerformEffect(JJLcom/android/server/vibrator/Vibration;Z)J
    .locals 2
    const-wide/16 v0, 0x0
    return-wide v0
.end method
.method public final setAmplitude(F)V
    .locals 2
    iget-wide v0, p0, Lcom/android/server/vibrator/VibratorController$NativeWrapper;->mNativePtr:J
    invoke-static {v0, v1, p1}, Lcom/android/server/vibrator/VibratorController$NativeWrapper;->setAmplitude(JF)V
    return-void
.end method
.method public final setFoldState(Z)V
    .locals 0
    return-void
.end method
.method public final setForceTouchAmplitude(J)V
    .locals 0
    return-void
.end method
.method public final setFrequencyType(J)V
    .locals 0
    return-void
.end method
.method public final setIntensity(J)V
    .locals 0
    return-void
.end method
.method public final setTentState(Z)V
    .locals 0
    return-void
.end method
.method public final supportIntensityControl()Z
    .locals 1
    const/4 v0, 0x0
    return v0
.end method
.method public final supportsEnhancedSamsungHapticPattern()Z
    .locals 1
    const/4 v0, 0x0
    return v0
.end method
.method public final supportsFoldState()Z
    .locals 1
    const/4 v0, 0x0
    return v0
.end method
.method public final supportsFrequencyControl()Z
    .locals 1
    const/4 v0, 0x0
    return v0
.end method
.method public final supportsHapticEngine()Z
    .locals 1
    const/4 v0, 0x0
    return v0
.end method
.method public final supportsHasFeature()Z
    .locals 1
    const/4 v0, 0x0
    return v0
.end method
.method public final supportsPrebakedHapticPattern()Z
    .locals 1
    const/4 v0, 0x0
    return v0
.end method
.method public final supportsTentState()Z
    .locals 1
    const/4 v0, 0x0
    return v0
.end method
"""

_VIB_CONTROLLER_FIXTURE = """.class public final Lcom/android/server/vibrator/VibratorController;
.super Ljava/lang/Object;
.field public volatile mCurrentAmplitude:F
.field public mCurrentState:Lcom/android/server/vibrator/HalVibrator$State;
.field public final mLock:Ljava/lang/Object;
.field public final mNativeWrapper:Lcom/android/server/vibrator/VibratorController$NativeWrapper;
.field public volatile mVibratorInfo:Landroid/os/VibratorInfo;
.method public final setAmplitude(F)Z
    .locals 6
    const-string v0, "HalVibrator.setAmplitude"
    const-wide/32 v1, 0x800000
    invoke-static {v1, v2, v0}, Landroid/os/Trace;->traceBegin(JLjava/lang/String;)V
    :try_start_8
    iget-object v0, p0, Lcom/android/server/vibrator/VibratorController;->mLock:Ljava/lang/Object;
    monitor-enter v0
    :try_end_b
    .catchall {:try_start_8 .. :try_end_b} :catchall_2e
    :try_start_b
    iget-object v3, p0, Lcom/android/server/vibrator/VibratorController;->mVibratorInfo:Landroid/os/VibratorInfo;
    const-wide/16 v4, 0x4
    invoke-virtual {v3, v4, v5}, Landroid/os/VibratorInfo;->hasCapability(J)Z
    move-result v3
    if-eqz v3, :cond_1e
    iget-object v3, p0, Lcom/android/server/vibrator/VibratorController;->mNativeWrapper:Lcom/android/server/vibrator/VibratorController$NativeWrapper;
    invoke-virtual {v3, p1}, Lcom/android/server/vibrator/VibratorController$NativeWrapper;->setAmplitude(F)V
    const/4 v3, 0x1
    goto :goto_1f
    :catchall_1c
    move-exception p0
    goto :goto_2c
    :cond_1e
    const/4 v3, 0x0
    :goto_1f
    iget-object v4, p0, Lcom/android/server/vibrator/VibratorController;->mCurrentState:Lcom/android/server/vibrator/HalVibrator$State;
    sget-object v5, Lcom/android/server/vibrator/HalVibrator$State;->VIBRATING:Lcom/android/server/vibrator/HalVibrator$State;
    if-ne v4, v5, :cond_27
    iput p1, p0, Lcom/android/server/vibrator/VibratorController;->mCurrentAmplitude:F
    :cond_27
    monitor-exit v0
    :try_end_28
    .catchall {:try_start_b .. :try_end_28} :catchall_1c
    invoke-static {v1, v2}, Landroid/os/Trace;->traceEnd(J)V
    return v3
    :goto_2c
    :try_start_2c
    monitor-exit v0
    :try_end_2d
    .catchall {:try_start_2c .. :try_end_2d} :catchall_1c
    :try_start_2d
    throw p0
    :try_end_2e
    .catchall {:try_start_2d .. :try_end_2e} :catchall_2e
    :catchall_2e
    move-exception p0
    invoke-static {v1, v2}, Landroid/os/Trace;->traceEnd(J)V
    throw p0
.end method
"""

_VIB_SETTINGS_FIXTURE = """.class public final Lcom/android/server/vibrator/VibrationSettings;
.super Ljava/lang/Object;
.field public final mCustomSettings:Lcom/android/server/vibrator/VibrationCustomSettings;
.method public constructor <init>()V
    .locals 15
    invoke-direct {p0}, Ljava/lang/Object;-><init>()V
    move-object/from16 v0, p0
    iget-object v1, v0, Lcom/android/server/vibrator/VibrationSettings;->mCustomSettings:Lcom/android/server/vibrator/VibrationCustomSettings;
    const/4 v2, 0x1
    const/4 v4, 0x2
    const/4 v3, 0x0
    const/4 v5, 0x0
    const/4 v7, 0x0
    const/4 v8, 0x0
    const/4 v9, 0x0
    const/4 v10, 0x0
    const/4 v11, 0x0
    const/4 v12, 0x0
    const/4 v13, 0x0
    if-nez v5, :cond_1e8
    const/4 v6, 0x1
    goto :goto_1e9
    :cond_1e8
    const/4 v6, 0x0
    :goto_1e9
    iget v14, v1, Lcom/android/server/vibrator/VibrationCustomSettings;->mMotorType:I
    const/4 v4, 0x2
    if-ne v14, v4, :cond_21d
    iput-boolean v2, v1, Lcom/android/server/vibrator/VibrationCustomSettings;->mIsEnableIntensity:Z
    iput-boolean v2, v1, Lcom/android/server/vibrator/VibrationCustomSettings;->mIsHapticSupported:Z
    if-eqz v6, :cond_204
    move-object v7, v5
    :cond_204
    iput-object v7, v1, Lcom/android/server/vibrator/VibrationCustomSettings;->LEVEL_TO_MAGNITUDE:[I
    iput-object v3, v1, Lcom/android/server/vibrator/VibrationCustomSettings;->LEVEL_TO_TOUCH_MAGNITUDE:[I
    goto :goto_25e
    :cond_21d
    const/4 v4, 0x5
    if-ne v14, v4, :cond_232
    if-eqz v6, :cond_223
    move-object v8, v5
    :cond_223
    iput-object v8, v1, Lcom/android/server/vibrator/VibrationCustomSettings;->LEVEL_TO_MAGNITUDE:[I
    if-eqz v6, :cond_228
    move-object v10, v3
    :cond_228
    iput-object v10, v1, Lcom/android/server/vibrator/VibrationCustomSettings;->LEVEL_TO_TOUCH_MAGNITUDE:[I
    invoke-static {v2}, Lcom/samsung/android/vibrator/VibRune;->SET_CIRRUS_HAPTIC(Z)V
    iput-boolean v2, v1, Lcom/android/server/vibrator/VibrationCustomSettings;->mIsEnableIntensity:Z
    iput-boolean v2, v1, Lcom/android/server/vibrator/VibrationCustomSettings;->mIsHapticSupported:Z
    goto :goto_25e
    :cond_232
    const/4 v4, 0x6
    if-eq v14, v4, :cond_253
    return-void
    :cond_253
    :goto_253
    if-eqz v6, :cond_256
    move-object v8, v5
    :cond_256
    iput-object v8, v1, Lcom/android/server/vibrator/VibrationCustomSettings;->LEVEL_TO_MAGNITUDE:[I
    iput-object v3, v1, Lcom/android/server/vibrator/VibrationCustomSettings;->LEVEL_TO_TOUCH_MAGNITUDE:[I
    iput-boolean v2, v1, Lcom/android/server/vibrator/VibrationCustomSettings;->mIsEnableIntensity:Z
    iput-boolean v2, v1, Lcom/android/server/vibrator/VibrationCustomSettings;->mIsHapticSupported:Z
    :cond_25e
    :goto_25e
    return-void
.end method
.method public final updateAmplitudeLevel()V
    .locals 8
    iget-object p0, p0, Lcom/android/server/vibrator/VibrationSettings;->mCustomSettings:Lcom/android/server/vibrator/VibrationCustomSettings;
    iget-boolean v0, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->mIsEnableIntensity:Z
    const-string/jumbo v1, "VibrationCustomSettings"
    const-string/jumbo v2, "VIB_FEEDBACK_MAGNITUDE"
    const/4 v3, 0x1
    if-eqz v0, :cond_74
    iget-object v0, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->LEVEL_TO_MAGNITUDE:[I
    array-length v4, v0
    sub-int/2addr v4, v3
    iget-object v5, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->LEVEL_TO_TOUCH_MAGNITUDE:[I
    array-length v6, v5
    sub-int/2addr v6, v3
    const/4 v7, 0x2
    if-lt v4, v7, :cond_6b
    if-ge v6, v7, :cond_1b
    goto :goto_6b
    :cond_1b
    aget v1, v5, v6
    iput v1, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->mTouchMagnitude:I
    aget v1, v0, v4
    iput v1, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->mCallMagnitude:I
    iput v1, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->mNotiMagnitude:I
    iput v1, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->mMaxMagnitude:I
    aget v0, v0, v3
    iput v0, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->mMinMagnitude:I
    iput v1, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->mMediaMagnitude:I
    invoke-virtual {p0, v6, v2}, Lcom/android/server/vibrator/VibrationCustomSettings;->loadSystemSetting(ILjava/lang/String;)I
    move-result v0
    if-le v0, v6, :cond_34
    goto :goto_38
    :cond_34
    iget-object v1, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->LEVEL_TO_TOUCH_MAGNITUDE:[I
    aget v0, v1, v0
    :goto_38
    iput v0, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->mTouchMagnitude:I
    const-string/jumbo v0, "VIB_RECVCALL_MAGNITUDE"
    invoke-virtual {p0, v4, v0}, Lcom/android/server/vibrator/VibrationCustomSettings;->loadSystemSetting(ILjava/lang/String;)I
    move-result v0
    if-le v0, v4, :cond_44
    goto :goto_48
    :cond_44
    iget-object v1, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->LEVEL_TO_MAGNITUDE:[I
    aget v0, v1, v0
    :goto_48
    iput v0, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->mCallMagnitude:I
    const-string/jumbo v0, "SEM_VIBRATION_NOTIFICATION_INTENSITY"
    invoke-virtual {p0, v4, v0}, Lcom/android/server/vibrator/VibrationCustomSettings;->loadSystemSetting(ILjava/lang/String;)I
    move-result v0
    if-le v0, v4, :cond_54
    goto :goto_58
    :cond_54
    iget-object v1, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->LEVEL_TO_MAGNITUDE:[I
    aget v0, v1, v0
    :goto_58
    iput v0, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->mNotiMagnitude:I
    const-string/jumbo v0, "media_vibration_intensity"
    invoke-virtual {p0, v4, v0}, Lcom/android/server/vibrator/VibrationCustomSettings;->loadSystemSetting(ILjava/lang/String;)I
    move-result v0
    if-le v0, v4, :cond_64
    goto :goto_68
    :cond_64
    iget-object v1, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->LEVEL_TO_MAGNITUDE:[I
    aget v0, v1, v0
    :goto_68
    iput v0, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->mMediaMagnitude:I
    return-void
    :cond_6b
    :goto_6b
    return-void
    :cond_74
    return-void
.end method
.method public final updateCustomSettings()V
    .locals 4
    iget-object p0, p0, Lcom/android/server/vibrator/VibrationSettings;->mCustomSettings:Lcom/android/server/vibrator/VibrationCustomSettings;
    iget-object v0, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->LEVEL_TO_MAGNITUDE:[I
    array-length v0, v0
    add-int/lit8 v0, v0, -0x1
    iget-object v1, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->LEVEL_TO_TOUCH_MAGNITUDE:[I
    array-length v1, v1
    add-int/lit8 v1, v1, -0x1
    const/4 v2, 0x2
    if-lt v0, v2, :cond_53
    if-ge v1, v2, :cond_12
    goto :goto_53
    :cond_12
    const-string/jumbo v2, "VIB_FEEDBACK_MAGNITUDE"
    invoke-virtual {p0, v1, v2}, Lcom/android/server/vibrator/VibrationCustomSettings;->loadSystemSetting(ILjava/lang/String;)I
    move-result v2
    if-le v2, v1, :cond_1c
    goto :goto_20
    :cond_1c
    iget-object v1, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->LEVEL_TO_TOUCH_MAGNITUDE:[I
    aget v2, v1, v2
    :goto_20
    iput v2, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->mTouchMagnitude:I
    const-string/jumbo v1, "VIB_RECVCALL_MAGNITUDE"
    invoke-virtual {p0, v0, v1}, Lcom/android/server/vibrator/VibrationCustomSettings;->loadSystemSetting(ILjava/lang/String;)I
    move-result v1
    if-le v1, v0, :cond_2c
    goto :goto_30
    :cond_2c
    iget-object v2, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->LEVEL_TO_MAGNITUDE:[I
    aget v1, v2, v1
    :goto_30
    iput v1, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->mCallMagnitude:I
    const-string/jumbo v1, "SEM_VIBRATION_NOTIFICATION_INTENSITY"
    invoke-virtual {p0, v0, v1}, Lcom/android/server/vibrator/VibrationCustomSettings;->loadSystemSetting(ILjava/lang/String;)I
    move-result v1
    if-le v1, v0, :cond_3c
    goto :goto_40
    :cond_3c
    iget-object v2, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->LEVEL_TO_MAGNITUDE:[I
    aget v1, v2, v1
    :goto_40
    iput v1, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->mNotiMagnitude:I
    const-string/jumbo v1, "media_vibration_intensity"
    invoke-virtual {p0, v0, v1}, Lcom/android/server/vibrator/VibrationCustomSettings;->loadSystemSetting(ILjava/lang/String;)I
    move-result v1
    if-le v1, v0, :cond_4c
    goto :goto_50
    :cond_4c
    iget-object v0, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->LEVEL_TO_MAGNITUDE:[I
    aget v1, v0, v1
    :goto_50
    iput v1, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->mMediaMagnitude:I
    return-void
    :cond_53
    :goto_53
    return-void
.end method
"""

_VIB_STUBS = {
    "com/android/server/vibrator/Vibration.smali": ".class public Lcom/android/server/vibrator/Vibration;\n.super Ljava/lang/Object;\n",
    "com/android/server/vibrator/HalVibrator$State.smali": ".class public final enum Lcom/android/server/vibrator/HalVibrator$State;\n.super Ljava/lang/Enum;\n.field public static final enum VIBRATING:Lcom/android/server/vibrator/HalVibrator$State;\n",
    "com/android/server/vibrator/VibrationCustomSettings.smali": """.class public final Lcom/android/server/vibrator/VibrationCustomSettings;
.super Ljava/lang/Object;
.field public LEVEL_TO_MAGNITUDE:[I
.field public LEVEL_TO_TOUCH_MAGNITUDE:[I
.field public mCallMagnitude:I
.field public mIsEnableIntensity:Z
.field public mIsHapticSupported:Z
.field public mMaxMagnitude:I
.field public mMediaMagnitude:I
.field public mMinMagnitude:I
.field public mMotorType:I
.field public mNotiMagnitude:I
.field public mTouchMagnitude:I
.method public final loadSystemSetting(ILjava/lang/String;)I
    .locals 0
    return p1
.end method
""",
    "com/android/server/asks/ASKSManagerService$$ExternalSyntheticOutline1.smali": """.class public abstract synthetic Lcom/android/server/asks/ASKSManagerService$$ExternalSyntheticOutline1;
.super Ljava/lang/Object;
.method public static m(IILjava/lang/String;Ljava/lang/String;Ljava/lang/String;)V
    .locals 0
    return-void
.end method
""",
    "com/samsung/android/vibrator/VibRune.smali": """.class public Lcom/samsung/android/vibrator/VibRune;
.super Ljava/lang/Object;
.field public static SUPPORT_HAPTIC_FEEDBACK_ON_DC_MOTOR:Z
.method public static SET_CIRRUS_HAPTIC(Z)V
    .locals 0
    return-void
.end method
""",
}

_DEVICE_INFO_HEADER_FIXTURE = """.class public Lcom/samsung/android/settings/deviceinfo/aboutphone/DeviceInfoHeader;
.super Ljava/lang/Object;
.field public mContext:Landroid/content/Context;
.field public mHeaderView:Landroid/view/View;
.method public final initDeviceImage()V
    .locals 3
    iget-object v0, p0, Lcom/samsung/android/settings/deviceinfo/aboutphone/DeviceInfoHeader;->mHeaderView:Landroid/view/View;
    const v1, 0x7f0b0572
    invoke-virtual {v0, v1}, Landroid/view/View;->findViewById(I)Landroid/view/View;
    move-result-object v0
    check-cast v0, Landroid/widget/ImageView;
    iget-object v1, p0, Lcom/samsung/android/settings/deviceinfo/aboutphone/DeviceInfoHeader;->mContext:Landroid/content/Context;
    invoke-static {v1}, Lcom/samsung/android/settings/deviceinfo/aboutphone/DeviceImageFileUtils;->isImageFileExist(Landroid/content/Context;)Z
    move-result v1
    if-eqz v1, :cond_2b
    const-string v1, "DeviceInfoHeader"
    const-string v2, "set DeviceImage"
    invoke-static {v1, v2}, Landroid/util/Log;->d(Ljava/lang/String;Ljava/lang/String;)I
    iget-object p0, p0, Lcom/samsung/android/settings/deviceinfo/aboutphone/DeviceInfoHeader;->mContext:Landroid/content/Context;
    invoke-static {p0}, Lcom/samsung/android/settings/deviceinfo/aboutphone/DeviceImageFileUtils;->getImageFilePath(Landroid/content/Context;)Ljava/lang/String;
    move-result-object p0
    invoke-static {p0}, Landroid/graphics/BitmapFactory;->decodeFile(Ljava/lang/String;)Landroid/graphics/Bitmap;
    move-result-object p0
    invoke-virtual {v0, p0}, Landroid/widget/ImageView;->setImageBitmap(Landroid/graphics/Bitmap;)V
    const/4 p0, 0x0
    invoke-virtual {v0, p0}, Landroid/widget/ImageView;->setVisibility(I)V
    :cond_2b
    return-void
.end method
"""

_SEC_DEVICE_INFO_UTILS_FIXTURE = """.class public Lcom/samsung/android/settings/deviceinfo/SecDeviceInfoUtils;
.super Ljava/lang/Object;

.method public static getDefaultDeviceName(Landroid/content/Context;)Ljava/lang/String;
    .locals 2

    invoke-virtual {p0}, Landroid/content/Context;->getContentResolver()Landroid/content/ContentResolver;

    move-result-object p0

    const-string v0, "default_device_name"

    invoke-static {p0, v0}, Landroid/provider/Settings$Global;->getString(Landroid/content/ContentResolver;Ljava/lang/String;)Ljava/lang/String;

    move-result-object p0

    invoke-static {p0}, Landroid/text/TextUtils;->isEmpty(Ljava/lang/CharSequence;)Z

    move-result v0

    if-nez v0, :cond_19

    sget-object v0, Landroid/os/Build;->MODEL:Ljava/lang/String;

    invoke-virtual {p0, v0}, Ljava/lang/String;->equals(Ljava/lang/Object;)Z

    move-result v0

    if-nez v0, :cond_19

    return-object p0

    :cond_19
    invoke-static {}, Lcom/samsung/android/feature/SemCscFeature;->getInstance()Lcom/samsung/android/feature/SemCscFeature;

    move-result-object p0

    const-string v0, "CscFeature_Common_ConfigDevBrandName"

    invoke-virtual {p0, v0}, Lcom/samsung/android/feature/SemCscFeature;->getString(Ljava/lang/String;)Ljava/lang/String;

    move-result-object p0

    invoke-static {}, Lcom/samsung/android/feature/SemFloatingFeature;->getInstance()Lcom/samsung/android/feature/SemFloatingFeature;

    move-result-object v0

    const-string v1, "SEC_FLOATING_FEATURE_SETTINGS_CONFIG_BRAND_NAME"

    invoke-virtual {v0, v1}, Lcom/samsung/android/feature/SemFloatingFeature;->getString(Ljava/lang/String;)Ljava/lang/String;

    move-result-object v0

    invoke-static {p0}, Landroid/text/TextUtils;->isEmpty(Ljava/lang/CharSequence;)Z

    move-result v1

    if-nez v1, :cond_34

    return-object p0

    :cond_34
    invoke-static {v0}, Landroid/text/TextUtils;->isEmpty(Ljava/lang/CharSequence;)Z

    move-result p0

    if-nez p0, :cond_3b

    return-object v0

    :cond_3b
    sget-object p0, Landroid/os/Build;->MODEL:Ljava/lang/String;

    return-object p0
.end method
"""

_DEVICE_INFO_STUBS = {
    "com/samsung/android/settings/deviceinfo/aboutphone/DeviceImageFileUtils.smali": """.class public abstract Lcom/samsung/android/settings/deviceinfo/aboutphone/DeviceImageFileUtils;
.super Ljava/lang/Object;
.method public static getImageFilePath(Landroid/content/Context;)Ljava/lang/String;
    .locals 0
    const/4 p0, 0x0
    return-object p0
.end method
.method public static isImageFileExist(Landroid/content/Context;)Z
    .locals 0
    const/4 p0, 0x0
    return p0
.end method
""",
    "com/samsung/android/feature/SemFloatingFeature.smali": """.class public Lcom/samsung/android/feature/SemFloatingFeature;
.super Ljava/lang/Object;
.method public static getInstance()Lcom/samsung/android/feature/SemFloatingFeature;
    .locals 1
    const/4 v0, 0x0
    return-object v0
.end method
.method public getString(Ljava/lang/String;)Ljava/lang/String;
    .locals 0
    const/4 p0, 0x0
    return-object p0
.end method
""",
    "com/samsung/android/feature/SemCscFeature.smali": """.class public Lcom/samsung/android/feature/SemCscFeature;
.super Ljava/lang/Object;
.method public static getInstance()Lcom/samsung/android/feature/SemCscFeature;
    .locals 1
    const/4 v0, 0x0
    return-object v0
.end method
.method public getString(Ljava/lang/String;)Ljava/lang/String;
    .locals 0
    const/4 p0, 0x0
    return-object p0
.end method
""",
}


class S10UiHapticsR10Tests(unittest.TestCase):
    def test_cutout_dp_and_overlay_manifest_geometry(self) -> None:
        overlay_dir = CHECKOUT / mod.OVERLAY_SRC_REL
        manifest = ET.fromstring((overlay_dir / "AndroidManifest.xml").read_text(encoding="utf-8"))
        ns = "{http://schemas.android.com/apk/res/android}"
        self.assertEqual(manifest.attrib["package"], mod.OVERLAY_PACKAGE)
        ov = manifest.find("overlay")
        self.assertIsNotNone(ov)
        self.assertEqual(ov.attrib[ns + "targetPackage"], "android")
        self.assertEqual(ov.attrib[ns + "isStatic"], "true")
        self.assertEqual(int(ov.attrib[ns + "priority"]), 100)

        # Compare FHD+ 420dpi and WQHD+ 560dpi conversions against S10 vendor cutout geometry.
        s10_xml = ET.fromstring((overlay_dir / "res/beyond1lte/values/cutout.xml").read_text(encoding="utf-8"))
        dims = {el.attrib["name"]: el.text for el in s10_xml}
        self.assertIn("-58 V 42.57142857142857", dims["config_mainBuiltInDisplayCutout"])
        self.assertEqual(round(float(dims["status_bar_camera_top_margin"][:-2]) * 2.625), 25)
        self.assertEqual(round(float(dims["status_bar_camera_top_margin"][:-2]) * 3.5), 33)
        self.assertEqual(round(float(dims["status_bar_height_portrait"][:-2]) * 2.625), 112)
        self.assertEqual(round(float(dims["status_bar_height_portrait"][:-2]) * 3.5), 149)
        self.assertEqual(round(float(dims["status_bar_camera_side_padding"][:-2]) * 2.625), 27)
        self.assertEqual(round(float(dims["status_bar_camera_side_padding"][:-2]) * 3.5), 36)
        self.assertEqual(round(float(dims["status_bar_indicator_corner_padding"][:-2]) * 2.625), 66)
        self.assertEqual(round(float(dims["status_bar_indicator_corner_padding"][:-2]) * 3.5), 88)
        self.assertEqual(dims["status_bar_camera_bottom_margin"], "0dp")
        self.assertEqual(dims["status_bar_scale_garden_fixed_ratio"], "0")

    def test_device_artwork_pngs_distinct_and_rgba(self) -> None:
        asset_dir = CHECKOUT / mod.OVERLAY_SRC_REL / "assets"
        digests: set[str] = set()
        for model in sorted(mod.MODEL_BRAND_NAMES):
            png = asset_dir / f"device_{model}.png"
            self.assertTrue(png.is_file(), f"Missing {png}")
            raw = png.read_bytes()
            self.assertEqual(raw[:8], b"\x89PNG\r\n\x1a\n")
            width, height, depth, color_type = struct.unpack_from(">IIBB", raw, 16)
            self.assertEqual((width, height, depth, color_type), (320, 320, 8, 6))
            digests.add(mod.digest(png))
        self.assertEqual(len(digests), 3)

    def test_systemui_no_cutout_preserves_s10_insets_and_roundtrips(self) -> None:
        patched, changed = mod.patch_no_cutout_camera_top_margin_smali(_NO_CUTOUT_FIXTURE)
        self.assertTrue(changed)
        self.assertEqual(patched.count("S10IndicatorInsets;->padding"), 2)
        rt = _compile_and_roundtrip_smali(
            {
                **_INDICATOR_STUBS,
                "com/android/systemui/statusbar/phone/IndicatorGardenAlgorithmNoCutout.smali": patched,
            }
        )["com/android/systemui/statusbar/phone/IndicatorGardenAlgorithmNoCutout.smali"]
        _, changed_again = mod.patch_no_cutout_camera_top_margin_smali(rt)
        self.assertFalse(changed_again)
        self.assertIn("calculateCameraTopMargin()I", rt)
        self.assertIn("->cutoutTopMarginB:I", rt)

    def test_vibrator_patches_roundtrip_and_soften_math(self) -> None:
        hal_sample = [0, 1500, 4000, 6000, 8000, 10000]
        soft_general = mod.soften_amplitude_list(hal_sample, is_touch=False)
        soft_touch = mod.soften_amplitude_list(hal_sample, is_touch=True)
        self.assertEqual(soft_general, [0, 1230, 3280, 4920, 6560, 8200])
        self.assertEqual(soft_touch, [0, 1020, 2720, 4080, 5440, 6800])
        self.assertEqual(mod.soften_amplitude_list([0, 300], is_touch=True), [0, 300])

        nw_patched, nw_changed = mod.patch_vibrator_native_wrapper_smali(_NATIVE_WRAPPER_FIXTURE)
        self.assertTrue(nw_changed)
        vc_patched, vc_changed = mod.patch_vibrator_controller_soft_amplitude_smali(_VIB_CONTROLLER_FIXTURE)
        self.assertTrue(vc_changed)
        vs_patched, vs_changed = mod.patch_vibration_settings_smali(_VIB_SETTINGS_FIXTURE)
        self.assertTrue(vs_changed)

        rt = _compile_and_roundtrip_smali(
            {
                **_VIB_STUBS,
                "com/android/server/vibrator/VibratorController$NativeWrapper.smali": nw_patched,
                "com/android/server/vibrator/VibratorController.smali": vc_patched,
                "com/android/server/vibrator/VibrationSettings.smali": vs_patched,
            }
        )
        nw_rt = rt["com/android/server/vibrator/VibratorController$NativeWrapper.smali"]
        vc_rt = rt["com/android/server/vibrator/VibratorController.smali"]
        vs_rt = rt["com/android/server/vibrator/VibrationSettings.smali"]

        self.assertFalse(mod.patch_vibrator_native_wrapper_smali(nw_rt)[1])
        self.assertFalse(mod.patch_vibrator_controller_soft_amplitude_smali(vc_rt)[1])
        self.assertFalse(mod.patch_vibration_settings_smali(vs_rt)[1])
        # Verify :cond_253 (linear motor 6/7) and mMotorType == 2 both guard touch fallback despite mMotorType == 5.
        self.assertRegex(
            vs_rt,
            r"iput-object v8, v1, Lcom/android/server/vibrator/VibrationCustomSettings;->LEVEL_TO_MAGNITUDE:\[I\s+"
            r"iput-object v10, v1, Lcom/android/server/vibrator/VibrationCustomSettings;->LEVEL_TO_TOUCH_MAGNITUDE:\[I\s+"
            r"iput-boolean v2, v1, Lcom/android/server/vibrator/VibrationCustomSettings;->mIsEnableIntensity:Z",
        )
        self.assertRegex(
            vs_rt,
            r"iput-object v7, v1, Lcom/android/server/vibrator/VibrationCustomSettings;->LEVEL_TO_MAGNITUDE:\[I\s+"
            r"iput-object v9, v1, Lcom/android/server/vibrator/VibrationCustomSettings;->LEVEL_TO_TOUCH_MAGNITUDE:\[I",
        )
        # mCurrentAmplitude must store unscaled p1, while NativeWrapper receives scaled amplitude.
        self.assertIn("iput p1, p0, Lcom/android/server/vibrator/VibratorController;->mCurrentAmplitude:F", vc_rt)
        self.assertIn("const-wide/16 v0, 0x0", nw_rt)

    def test_secsettings_device_info_header_roundtrip(self) -> None:
        patched, changed = mod.patch_device_info_header_smali(_DEVICE_INFO_HEADER_FIXTURE)
        self.assertTrue(changed)
        rt = _compile_and_roundtrip_smali(
            {
                **_DEVICE_INFO_STUBS,
                "com/samsung/android/settings/deviceinfo/aboutphone/DeviceInfoHeader.smali": patched,
            }
        )["com/samsung/android/settings/deviceinfo/aboutphone/DeviceInfoHeader.smali"]
        self.assertFalse(mod.patch_device_info_header_smali(rt)[1])
        self.assertIn("s10LoadOverlayDeviceBitmap", rt)
        self.assertIn("DeviceImageFileUtils;->isImageFileExist", rt)

    def test_secsettings_default_device_name_roundtrip(self) -> None:
        patched, changed = mod.patch_sec_device_info_utils_smali(_SEC_DEVICE_INFO_UTILS_FIXTURE)
        self.assertTrue(changed)
        rt = _compile_and_roundtrip_smali(
            {
                **_DEVICE_INFO_STUBS,
                "com/samsung/android/settings/deviceinfo/SecDeviceInfoUtils.smali": patched,
            }
        )["com/samsung/android/settings/deviceinfo/SecDeviceInfoUtils.smali"]
        self.assertLess(
            rt.index('"SEC_FLOATING_FEATURE_SETTINGS_CONFIG_BRAND_NAME"'),
            rt.index('"default_device_name"'),
        )
        self.assertFalse(mod.patch_sec_device_info_utils_smali(rt)[1])
        with self.assertRaises(ValueError):
            mod.patch_sec_device_info_utils_smali(".class public Lcom/samsung/android/settings/deviceinfo/SecDeviceInfoUtils;\n")

    def test_floating_feature_and_s10e_hrm_guard(self) -> None:
        sample_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            "<SecFloatingFeatureSet>\n"
            "    <SEC_FLOATING_FEATURE_AUDIO_SUPPORT_DC_MOTOR_HAPTIC_FEEDBACK>TRUE"
            "</SEC_FLOATING_FEATURE_AUDIO_SUPPORT_DC_MOTOR_HAPTIC_FEEDBACK>\n"
            "    <SEC_FLOATING_FEATURE_SETTINGS_CONFIG_BRAND_NAME>Galaxy S26"
            "</SEC_FLOATING_FEATURE_SETTINGS_CONFIG_BRAND_NAME>\n"
            "</SecFloatingFeatureSet>\n"
        )
        for model, expected_brand in mod.MODEL_BRAND_NAMES.items():
            updated, changed, _ = mod.patch_floating_feature_xml(sample_xml, model)
            self.assertTrue(changed)
            self.assertIn("<SEC_FLOATING_FEATURE_AUDIO_SUPPORT_DC_MOTOR_HAPTIC_FEEDBACK>FALSE<", updated)
            self.assertIn(f"<SEC_FLOATING_FEATURE_SETTINGS_CONFIG_BRAND_NAME>{expected_brand}<", updated)
            _, changed2, _ = mod.patch_floating_feature_xml(updated, model)
            self.assertFalse(changed2)

        bad_s10e = sample_xml.replace(
            "</SecFloatingFeatureSet>",
            "    <SEC_FLOATING_FEATURE_FRAMEWORK_CONFIG_HRM_SERVICE>true"
            "</SEC_FLOATING_FEATURE_FRAMEWORK_CONFIG_HRM_SERVICE>\n</SecFloatingFeatureSet>",
        )
        with self.assertRaises(ValueError):
            mod.patch_floating_feature_xml(bad_s10e, "SM-G970F")

    def test_end_to_end_configure_all_models_idempotent(self) -> None:
        tools = CHECKOUT / mod.SDK_TOOLS_REL
        ui_dex = _assemble_smali_dict(
            {**_INDICATOR_STUBS, "com/android/systemui/statusbar/phone/IndicatorGardenAlgorithmNoCutout.smali": _NO_CUTOUT_FIXTURE}
        )
        svc_dex = _assemble_smali_dict(
            {
                **_VIB_STUBS,
                "com/android/server/vibrator/VibratorController$NativeWrapper.smali": _NATIVE_WRAPPER_FIXTURE,
                "com/android/server/vibrator/VibratorController.smali": _VIB_CONTROLLER_FIXTURE,
                "com/android/server/vibrator/VibrationSettings.smali": _VIB_SETTINGS_FIXTURE,
            }
        )
        set_dex = _assemble_smali_dict(
            {
                **_DEVICE_INFO_STUBS,
                "com/samsung/android/settings/deviceinfo/aboutphone/DeviceInfoHeader.smali": _DEVICE_INFO_HEADER_FIXTURE,
                "com/samsung/android/settings/deviceinfo/SecDeviceInfoUtils.smali": _SEC_DEVICE_INFO_UTILS_FIXTURE,
            }
        )

        with tempfile.TemporaryDirectory(prefix="s10-ui-haptics-e2e-") as td:
            fw_res = Path(td) / "base-framework-res.apk"
            _build_synthetic_framework_res(fw_res)

            for model, spec in mod.MODEL_CUTOUT_SPECS.items():
                root = Path(td) / model
                system = root / "system"
                vendor = root / "vendor"
                (system / "framework").mkdir(parents=True)
                (system / "etc/sysconfig").mkdir(parents=True)
                vendor.mkdir(parents=True)

                (system / "build.prop").write_text(
                    f"ro.build.version.sdk=37\nro.product.system.model={model}\n", encoding="utf-8"
                )
                (vendor / "build.prop").write_text(
                    f"ro.board.platform=universal9820\nro.product.vendor.model={model}\n", encoding="utf-8"
                )
                (vendor / "marker.txt").write_bytes(b"ro-vendor")
                (system / mod.FRAMEWORK_RES_REL).write_bytes(fw_res.read_bytes())
                (system / mod.ALLOWED_PRELOAD_REL).write_text(
                    '<?xml version="1.0" encoding="utf-8"?>\n<config>\n</config>\n', encoding="utf-8"
                )
                (system / mod.FLOATING_FEATURE_REL).write_text(
                    '<?xml version="1.0" encoding="UTF-8"?>\n'
                    "<SecFloatingFeatureSet>\n"
                    "    <SEC_FLOATING_FEATURE_AUDIO_SUPPORT_DC_MOTOR_HAPTIC_FEEDBACK>TRUE"
                    "</SEC_FLOATING_FEATURE_AUDIO_SUPPORT_DC_MOTOR_HAPTIC_FEEDBACK>\n"
                    "    <SEC_FLOATING_FEATURE_SETTINGS_CONFIG_BRAND_NAME>Galaxy S26"
                    "</SEC_FLOATING_FEATURE_SETTINGS_CONFIG_BRAND_NAME>\n"
                    "</SecFloatingFeatureSet>\n",
                    encoding="utf-8",
                )
                _pack_archive(system / mod.SYSTEMUI_REL, {"classes3.dex": ui_dex}, with_fake_sig_block=True)
                _pack_archive(system / mod.SERVICES_REL, {"classes2.dex": svc_dex}, with_fake_sig_block=False)
                _pack_archive(system / mod.SECSETTINGS_REL, {"classes3.dex": set_dex}, with_fake_sig_block=True)
                (system / mod.SYSTEMUI_OAT_REL).mkdir(parents=True)
                (system / mod.SYSTEMUI_OAT_REL / "stale.odex").write_bytes(b"oat")

                sysui_sig_before = signing_block((system / mod.SYSTEMUI_REL).read_bytes())
                set_sig_before = signing_block((system / mod.SECSETTINGS_REL).read_bytes())

                rep1 = mod.configure(CHECKOUT, system, vendor)
                self.assertEqual(rep1["model"], model)
                self.assertEqual(rep1["device"], spec["device"])
                self.assertEqual(rep1["brand_name"], mod.MODEL_BRAND_NAMES[model])
                self.assertEqual(rep1["s10e_hrm_hardware_present"], model != "SM-G970F")
                self.assertTrue(rep1["systemui"]["oat_removed"])
                self.assertFalse((system / mod.SYSTEMUI_OAT_REL).exists())
                self.assertEqual(signing_block((system / mod.SYSTEMUI_REL).read_bytes()), sysui_sig_before)
                self.assertEqual(signing_block((system / mod.SECSETTINGS_REL).read_bytes()), set_sig_before)

                self.assertEqual(mod.SYSTEMUI_REL, "system_ext/priv-app/SystemUI/SystemUI.apk")
                ov_apk = system / mod.OVERLAY_APK_REL
                self.assertTrue(ov_apk.is_file())
                self.assertEqual(os.stat(ov_apk).st_mode & 0o777, 0o644)
                subprocess.run([str(tools / "apksigner"), "verify", str(ov_apk)], check=True, capture_output=True)
                for aligned_rel in (mod.OVERLAY_APK_REL, mod.SYSTEMUI_REL, mod.SERVICES_REL, mod.SECSETTINGS_REL):
                    aligned_path = system / aligned_rel
                    subprocess.run([str(tools / "zipalign"), "-c", "4", str(aligned_path)], check=True, capture_output=True)
                    subprocess.run([str(tools / "zipalign"), "-c", "-p", "4", str(aligned_path)], check=True, capture_output=True)
                dump = subprocess.check_output([str(tools / "aapt2"), "dump", "resources", str(ov_apk)], text=True)
                self.assertIn(spec["cutout"], dump)
                self.assertIn("dimen/status_bar_scale_garden_fixed_ratio", dump)
                self.assertIn("array/config_valuesOfDefaultTouchMagnitudeLevel", dump)
                with zipfile.ZipFile(ov_apk) as zf:
                    self.assertEqual(
                        zf.read("assets/device_default.png"),
                        zf.read(f"assets/device_{model}.png"),
                    )

                rep2 = mod.configure(CHECKOUT, system, vendor)
                self.assertEqual(rep2["changed_files"], [])
                self.assertEqual((vendor / "marker.txt").read_bytes(), b"ro-vendor")


if __name__ == "__main__":
    unittest.main()
