#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit and roundtrip integration tests for s10_systemui_fixes."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from build_artisan_control import dex_classes, digest, signing_block
from s10_systemui_fixes import (
    BAKSMALI_BIN,
    BLUR_DEFAULT_AFTER,
    BLUR_DEFAULT_BEFORE,
    BLUR_DEFAULT_LEGACY,
    BLUR_MASSIVE_AFTER,
    BLUR_MASSIVE_BEFORE,
    CUSTOM_TILE_OWNER,
    DEPTH_CONTROLLER_OWNER,
    IMAGE_ENGINE_OWNER,
    MOBILE_DATA_OWNER,
    QS_COLOR_CURVE_OWNER,
    REDUCE_BRIGHT_COLORS_TILE_OWNER,
    SCREEN_CAPTURE_HELPER_OWNER,
    SMALI_BIN,
    SYSTEMUI_RELATIVE,
    TARGET_OWNERS,
    WINDOW_BLUR_BINDER_OWNER,
    ZIPALIGN_RELATIVE,
    configure,
    patch_custom_tile_smali,
    patch_depth_controller_smali,
    patch_extra_dim_tile_smali,
    patch_image_engine_smali,
    patch_mobile_data_smali,
    patch_qs_blur_smali,
    patch_screen_capture_helper_smali,
    patch_window_blur_binder_smali,
)

CANDIDATE_APKS = (
    ROOT / "out/candidates/yurom-sm-g973f-v35-family-r31-pde1/tree/system" / SYSTEMUI_RELATIVE,
    ROOT / "out/candidates/yurom-sm-g973f-v35-camera16-enforcing-r32-pde/tree/system" / SYSTEMUI_RELATIVE,
)

MOBILE_DATA_FIXTURE = f"""\
.class public final {MOBILE_DATA_OWNER}
.super Ljava/lang/Object;

.field public final context:Landroid/content/Context;
.field public final dataController:Lcom/android/settingslib/net/DataUsageController;
.field public final mobileConnectionsRepository:Lcom/android/systemui/statusbar/pipeline/mobile/data/repository/MobileConnectionsRepository;
.field public telephonyManager:Landroid/telephony/TelephonyManager;

.method public constructor <init>(Lcom/android/systemui/plugins/ActivityStarter;Lkotlinx/coroutines/CoroutineScope;Landroid/content/Context;Lcom/android/systemui/statusbar/pipeline/mobile/data/repository/MobileConnectionsRepository;Lcom/android/systemui/qs/tiles/base/domain/actions/QSTileIntentUserInputHandler;Lcom/android/systemui/statusbar/phone/SystemUIDialog$Factory;Lkotlinx/coroutines/CoroutineDispatcher;Lcom/android/systemui/animation/DialogTransitionAnimator;Lcom/android/systemui/qs/tiles/dialog/InternetDialogManager;Lcom/android/systemui/statusbar/connectivity/AccessPointController;Lcom/android/systemui/statusbar/connectivity/NetworkController;Lcom/android/systemui/qs/pipeline/domain/interactor/PanelInteractor;Lcom/android/systemui/statusbar/pipeline/airplane/data/repository/AirplaneModeRepository;Lcom/android/keyguard/KeyguardUpdateMonitor;Lcom/android/systemui/statusbar/policy/KeyguardStateController;Lcom/android/systemui/util/SettingsHelper;Lcom/android/systemui/shade/domain/interactor/ShadeDialogContextInteractor;Lcom/android/systemui/keyguard/DisplayLifecycle;Lcom/android/systemui/qp/SubscreenQsPanelController;Lcom/android/systemui/qp/util/SubscreenUtil;)V
    .locals 0
    invoke-direct {{p0}}, Ljava/lang/Object;-><init>()V
    iput-object p1, p0, {MOBILE_DATA_OWNER}->dataController:Lcom/android/settingslib/net/DataUsageController;

    return-void
.end method

.method public final getTelephonyManagerInstance()Landroid/telephony/TelephonyManager;
    .locals 0
    iget-object p0, p0, {MOBILE_DATA_OWNER}->telephonyManager:Landroid/telephony/TelephonyManager;
    return-object p0
.end method

.method public final handleClick(Lcom/android/systemui/animation/Expandable;Lkotlin/coroutines/jvm/internal/SuspendLambda;)Ljava/lang/Object;
    .locals 3
    :cond_2d7
    iget-object v0, p0, {MOBILE_DATA_OWNER}->telephonyManager:Landroid/telephony/TelephonyManager;

    if-eqz v0, :cond_2ed

    invoke-interface {{v1}}, Lcom/android/systemui/statusbar/pipeline/mobile/data/repository/MobileConnectionRepository;->getDataEnabled()Lkotlinx/coroutines/flow/StateFlow;
    :cond_2ed
    sget-object v0, Lkotlin/Unit;->INSTANCE:Lkotlin/Unit;
    return-object v0
.end method

.method public final handleInput(Lcom/android/systemui/qs/tiles/base/domain/model/QSTileInput;Lkotlin/coroutines/Continuation;)Ljava/lang/Object;
    .registers 4

    iget-object p1, p1, Lcom/android/systemui/qs/tiles/base/domain/model/QSTileInput;->action:Lcom/android/systemui/qs/tiles/base/shared/model/QSTileUserAction;

    instance-of v0, p1, Lcom/android/systemui/qs/tiles/base/shared/model/QSTileUserAction$Click;

    if-eqz v0, :cond_18

    sget-object p0, Lkotlin/Unit;->INSTANCE:Lkotlin/Unit;

    return-object p0

    :cond_18
    instance-of p2, p1, Lcom/android/systemui/qs/tiles/base/shared/model/QSTileUserAction$LongClick;

    if-eqz p2, :cond_2a

    sget-object p0, Lkotlin/Unit;->INSTANCE:Lkotlin/Unit;

    return-object p0

    :cond_2a
    instance-of p1, p1, Lcom/android/systemui/qs/tiles/base/shared/model/QSTileUserAction$ToggleClick;

    const/4 p2, 0x0

    if-eqz p1, :cond_54

    iget-object p0, p0, {MOBILE_DATA_OWNER}->mobileConnectionsRepository:Lcom/android/systemui/statusbar/pipeline/mobile/data/repository/MobileConnectionsRepository;

    invoke-interface {{p0}}, Lcom/android/systemui/statusbar/pipeline/mobile/data/repository/MobileConnectionsRepository;->getDefaultDataSubId()Lkotlinx/coroutines/flow/StateFlow;

    move-result-object p1

    invoke-interface {{p1}}, Lkotlinx/coroutines/flow/StateFlow;->getValue()Ljava/lang/Object;

    move-result-object p1

    check-cast p1, Ljava/lang/Integer;

    if-eqz p1, :cond_45

    invoke-virtual {{p1}}, Ljava/lang/Number;->intValue()I

    move-result p1

    invoke-interface {{p0, p1}}, Lcom/android/systemui/statusbar/pipeline/mobile/data/repository/MobileConnectionsRepository;->getRepoForSubId(I)Lcom/android/systemui/statusbar/pipeline/mobile/data/repository/MobileConnectionRepository;

    move-result-object p2

    :cond_45
    if-nez p2, :cond_4a

    sget-object p0, Lkotlin/Unit;->INSTANCE:Lkotlin/Unit;

    goto :goto_4c

    :cond_4a
    sget-object p0, Lkotlin/Unit;->INSTANCE:Lkotlin/Unit;

    :goto_4c
    sget-object p1, Lkotlin/coroutines/intrinsics/CoroutineSingletons;->COROUTINE_SUSPENDED:Lkotlin/coroutines/intrinsics/CoroutineSingletons;

    if-ne p0, p1, :cond_51

    return-object p0

    :cond_51
    sget-object p0, Lkotlin/Unit;->INSTANCE:Lkotlin/Unit;

    return-object p0

    :cond_54
    invoke-static {{}}, Lkotlin/LazyKt__LazyJVMKt$$ExternalSyntheticBUOutline0;->m()V
    return-object p2
.end method
"""

QS_BLUR_FIXTURE = f"""\
.class public final {QS_COLOR_CURVE_OWNER}
.super Ljava/lang/Object;

.field public fraction:F
.field public radius:F

.method public final setFraction(F)V
    .locals 3
    iput p1, p0, {QS_COLOR_CURVE_OWNER}->fraction:F
{BLUR_MASSIVE_BEFORE}
    if-eqz p1, :cond_26
    const/high16 v0, 0x428c0000    # 70.0f
    goto :goto_28
    :cond_26
{BLUR_DEFAULT_BEFORE}
    :goto_28
    iput v0, p0, {QS_COLOR_CURVE_OWNER}->radius:F
    return-void
.end method
"""

IMAGE_ENGINE_FIXTURE = f"""\
.class public final {IMAGE_ENGINE_OWNER}
.super Lcom/android/systemui/wallpaper/engines/WallpaperEngine;

.field public TAG:Ljava/lang/String;
.field public final mSettingsHelper:Lcom/android/systemui/util/SettingsHelper;
.field public mSurfaceHolder:Landroid/view/SurfaceHolder;
.field public final mWallpaperSource:Lcom/android/systemui/wallpaper/engines/image/ImageSource;

# direct methods
.method public constructor <init>()V
    .locals 0
    invoke-direct {{p0}}, Lcom/android/systemui/wallpaper/engines/WallpaperEngine;-><init>()V
    return-void
.end method

# virtual methods
.method public final onSurfaceChanged(Landroid/view/SurfaceHolder;III)V
    .locals 0

    iget-object p0, p0, {IMAGE_ENGINE_OWNER}->TAG:Ljava/lang/String;
    invoke-static {{p0, p0}}, Landroid/util/Log;->i(Ljava/lang/String;Ljava/lang/String;)I
    return-void
.end method

.method public final onSurfaceCreated(Landroid/view/SurfaceHolder;)V
    .locals 3
    iput-object p1, p0, {IMAGE_ENGINE_OWNER}->mSurfaceHolder:Landroid/view/SurfaceHolder;

    return-void
.end method
"""

SCREEN_CAPTURE_FIXTURE = f"""\
.class public {SCREEN_CAPTURE_HELPER_OWNER}
.super Ljava/lang/Object;

.field public displayHeight:I
.field public displayWidth:I
.field public rectToCapture:Landroid/graphics/Rect;
.field public screenHeight:I
.field public screenWidth:I

.method public final getExcludeSystemUIRect()V
    .locals 9
    const/4 v0, 0x0
    const/4 v3, 0x0
    iget v2, p0, {SCREEN_CAPTURE_HELPER_OWNER}->screenHeight:I
    iget v5, p0, {SCREEN_CAPTURE_HELPER_OWNER}->screenWidth:I
    sub-int v6, v5, v3
    iput v6, p0, {SCREEN_CAPTURE_HELPER_OWNER}->screenWidth:I
    sub-int v6, v2, v0
    iput v6, p0, {SCREEN_CAPTURE_HELPER_OWNER}->screenHeight:I
    :cond_42
    iget v5, p0, {SCREEN_CAPTURE_HELPER_OWNER}->screenWidth:I
    iget v6, p0, {SCREEN_CAPTURE_HELPER_OWNER}->screenHeight:I
    sub-int v7, v6, v3
    add-int/2addr v3, v0
    sub-int/2addr v6, v3
    iput v6, p0, {SCREEN_CAPTURE_HELPER_OWNER}->screenHeight:I
    :cond_4e
    iget v5, p0, {SCREEN_CAPTURE_HELPER_OWNER}->screenWidth:I
    sub-int/2addr v5, v3
    iget v3, p0, {SCREEN_CAPTURE_HELPER_OWNER}->screenHeight:I
    iput v5, p0, {SCREEN_CAPTURE_HELPER_OWNER}->screenWidth:I
    sub-int v6, v3, v0
    iput v6, p0, {SCREEN_CAPTURE_HELPER_OWNER}->screenHeight:I
    return-void
.end method
"""

CUSTOM_TILE_FIXTURE = f"""\
.class public final {CUSTOM_TILE_OWNER}
.super Ljava/lang/Object;

.field public mTileClassName:Ljava/lang/String;
.field public mTile:Landroid/service/quicksettings/Tile;

.method public final applyTileState(Landroid/service/quicksettings/Tile;Z)V
    .locals 4

    if-eqz p2, :cond_ba

    invoke-virtual {{p0}}, {CUSTOM_TILE_OWNER}->isSecCustomTile()Z

    move-result p2

    iget-object v0, p0, Lcom/android/systemui/qs/tileimpl/QSTileImpl;->TAG:Ljava/lang/String;

    if-eqz p2, :cond_ba

    invoke-virtual {{p0}}, {CUSTOM_TILE_OWNER}->isSecActiveTile()Z

    move-result p2

    if-nez p2, :cond_ba

    new-instance p2, Ljava/lang/StringBuilder;

    const-string v1, "NonActiveTile "

    invoke-direct {{p2, v1}}, Ljava/lang/StringBuilder;-><init>(Ljava/lang/String;)V

    invoke-static {{v0, v1}}, Landroid/util/Log;->i(Ljava/lang/String;Ljava/lang/String;)I

    return-void

    :cond_ba
    return-void
.end method

.method public final isSecActiveTile()Z
    .locals 1
    const/4 v0, 0x0
    return v0
.end method
"""


WINDOW_BLUR_BINDER_FIXTURE = f"""\
.class public final {WINDOW_BLUR_BINDER_OWNER}
.super Ljava/lang/Object;

.field public final secPanelWindowBlurInteractor:Lcom/android/systemui/blur/domain/interactor/SecPanelWindowBlurInteractor;

.method public final doBlur(Lcom/android/systemui/blur/di/SecPanelBlurBinding$BlurType;)V
    .locals 2

    iget-object p0, p0, {WINDOW_BLUR_BINDER_OWNER}->secPanelWindowBlurInteractor:Lcom/android/systemui/blur/domain/interactor/SecPanelWindowBlurInteractor;

    float-to-int p1, p1

    iget-object v0, p0, Lcom/android/systemui/blur/domain/interactor/SecPanelWindowBlurInteractor;->secPanelWindowBlurRepository:Lcom/android/systemui/blur/data/repository/SecPanelWindowBlurRepository;

    iget v0, v0, Lcom/android/systemui/blur/data/repository/SecPanelWindowBlurRepository;->windowBlurRadius:I

    if-ne v0, p1, :cond_33

    iget-object v0, p0, Lcom/android/systemui/blur/domain/interactor/SecPanelWindowBlurInteractor;->shouldShow:Lkotlinx/coroutines/flow/ReadonlyStateFlow;

    iget-object v0, v0, Lkotlinx/coroutines/flow/ReadonlyStateFlow;->$$delegate_0:Lkotlinx/coroutines/flow/StateFlow;

    invoke-interface {{v0}}, Lkotlinx/coroutines/flow/StateFlow;->getValue()Ljava/lang/Object;

    move-result-object v0

    check-cast v0, Ljava/lang/Boolean;

    invoke-virtual {{v0}}, Ljava/lang/Boolean;->booleanValue()Z

    move-result v0

    if-eqz v0, :cond_32

    goto :goto_33

    :cond_32
    return-void

    :cond_33
    :goto_33
    iget-object v0, p0, Lcom/android/systemui/blur/domain/interactor/SecPanelWindowBlurInteractor;->blurInfoData:Lkotlinx/coroutines/flow/SharedFlowImpl;

    return-void
.end method
"""

DEPTH_CONTROLLER_FIXTURE = f"""\
.class public final {DEPTH_CONTROLLER_OWNER}
.super Ljava/lang/Object;

.method public static final access$onBlurApplied(Lcom/android/systemui/statusbar/NotificationShadeDepthController;IF)V
    .locals 6

    :cond_51
    iget-object p0, p0, {DEPTH_CONTROLLER_OWNER}->notificationShadeWindowController:Lcom/android/systemui/statusbar/NotificationShadeWindowController;

    check-cast p0, Lcom/android/systemui/shade/NotificationShadeWindowControllerImpl;

    iget-object p2, p0, Lcom/android/systemui/shade/NotificationShadeWindowControllerImpl;->mCurrentState:Lcom/android/systemui/shade/NotificationShadeWindowState;

    iget v0, p2, Lcom/android/systemui/shade/NotificationShadeWindowState;->backgroundBlurRadius:I

    if-ne v0, p1, :cond_5c

    return-void

    :cond_5c
    iput p1, p2, Lcom/android/systemui/shade/NotificationShadeWindowState;->backgroundBlurRadius:I

    invoke-virtual {{p0, p2}}, Lcom/android/systemui/shade/NotificationShadeWindowControllerImpl;->apply(Lcom/android/systemui/shade/NotificationShadeWindowState;)V

    return-void
.end method

.method public final computeBlurAndZoomOut()Lkotlin/Pair;
    .locals 8

    const/4 v4, 0x0

    const/4 v0, 0x0

    move p0, v4

    :cond_de
    new-instance v1, Lkotlin/Pair;

    invoke-static {{v0}}, Ljava/lang/Integer;->valueOf(I)Ljava/lang/Integer;

    move-result-object v0

    invoke-static {{p0}}, Ljava/lang/Float;->valueOf(F)Ljava/lang/Float;

    move-result-object p0

    invoke-direct {{v1, v0, p0}}, Lkotlin/Pair;-><init>(Ljava/lang/Object;Ljava/lang/Object;)V

    return-object v1
.end method
"""

EXTRA_DIM_TILE_FIXTURE = f"""\
.class public final {REDUCE_BRIGHT_COLORS_TILE_OWNER}
.super Lcom/android/systemui/qs/tileimpl/QSTileImpl;

.field public final mIsAvailable:Z

.method public final isAvailable()Z
    .locals 6

    iget-boolean v0, p0, {REDUCE_BRIGHT_COLORS_TILE_OWNER}->mIsAvailable:Z
    const/4 v1, 0x0
    if-eqz v0, :cond_54
    iget-object p0, p0, Lcom/android/systemui/qs/tileimpl/QSTileImpl;->mContext:Landroid/content/Context;
    invoke-virtual {{p0}}, Landroid/content/Context;->getResources()Landroid/content/res/Resources;
    move-result-object p0
    invoke-static {{}}, Landroid/content/res/Resources;->getSystem()Landroid/content/res/Resources;
    move-result-object v0
    const-string v2, "bool"
    const-string v3, "android"
    const-string v4, "config_setColorTransformAccelerated"
    invoke-virtual {{v0, v4, v2, v3}}, Landroid/content/res/Resources;->getIdentifier(Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;)I
    move-result v0
    const-string/jumbo v2, "ro.surface_flinger.protected_contents"
    invoke-static {{v2, v1}}, Landroid/os/SystemProperties;->getBoolean(Ljava/lang/String;Z)Z
    move-result v2
    const/4 v3, 0x1
    if-eqz v2, :cond_48
    sget-object v4, {REDUCE_BRIGHT_COLORS_TILE_OWNER}->excludeDeviceNameSet:Ljava/util/HashSet;
    invoke-virtual {{v4}}, Ljava/util/HashSet;->isEmpty()Z
    move-result v2
    if-nez v2, :cond_48
    :cond_46
    if-lez v0, :cond_54
    invoke-virtual {{p0, v0}}, Landroid/content/res/Resources;->getBoolean(I)Z
    move-result p0
    if-eqz p0, :cond_54
    return v3
    :cond_48
    :cond_54
    return v1
.end method
"""


class SystemUIFixesUnitTests(unittest.TestCase):
    def test_mobile_data_patch_and_idempotence(self):
        once = patch_mobile_data_smali(MOBILE_DATA_FIXTURE)
        self.assertEqual(patch_mobile_data_smali(once), once)
        self.assertEqual(once.count("->getTelephonyManagerInstance()Landroid/telephony/TelephonyManager;"), 2)
        self.assertNotIn("    const/4 p2, 0x0\n\n    if-eqz p1, :cond_54", once)
        self.assertNotIn("instance-of p2, p1", once)
        self.assertIn(
            "    :cond_18\n"
            "    instance-of v0, p1, Lcom/android/systemui/qs/tiles/base/shared/model/QSTileUserAction$LongClick;\n\n"
            "    if-eqz v0, :cond_2a",
            once,
        )
        self.assertIn("QSTileUserAction$ToggleClick;->expandable", once)
        self.assertIn("->handleClick(", once)

        # Partial state where ToggleClick was already patched while LongClick still wrote p2.
        partial = once.replace(
            "instance-of v0, p1, Lcom/android/systemui/qs/tiles/base/shared/model/QSTileUserAction$LongClick;\n\n"
            "    if-eqz v0, :cond_2a",
            "instance-of p2, p1, Lcom/android/systemui/qs/tiles/base/shared/model/QSTileUserAction$LongClick;\n\n"
            "    if-eqz p2, :cond_2a",
        )
        self.assertEqual(patch_mobile_data_smali(partial), once)

        renumbered = (
            once.replace(":cond_2ed", ":cond_2ef")
            .replace(":cond_18", ":cond_19")
            .replace(":cond_2a", ":cond_2b")
            .replace(":cond_54", ":cond_40")
            .replace(":cond_51", ":cond_3d")
        )
        self.assertEqual(patch_mobile_data_smali(renumbered), renumbered)

        for bad in (
            MOBILE_DATA_FIXTURE.replace(MOBILE_DATA_OWNER, "Lcom/example/Other;"),
            MOBILE_DATA_FIXTURE.replace("return-void", "nop\n    return-void", 1),
            MOBILE_DATA_FIXTURE.replace(":cond_54", ":cond_broken", 1),
            MOBILE_DATA_FIXTURE.replace("QSTileUserAction$LongClick;", "Lcom/example/OtherLongClick;"),
            MOBILE_DATA_FIXTURE.replace("QSTileUserAction$ToggleClick;", "Lcom/example/OtherAction;"),
        ):
            with self.assertRaises(ValueError):
                patch_mobile_data_smali(bad)

    def test_qs_blur_patch_and_idempotence(self):
        once = patch_qs_blur_smali(QS_BLUR_FIXTURE)
        self.assertEqual(patch_qs_blur_smali(once), once)
        self.assertIn(BLUR_MASSIVE_AFTER, once)
        self.assertIn(BLUR_DEFAULT_AFTER, once)
        self.assertIn("70.0f", once)
        self.assertNotIn("300.0f", once)
        self.assertNotIn("250.0f", once)

        # Existing R37 r1-r6 SystemUI builds already carry 135.0f/120.0f and must upgrade cleanly to 96.0f.
        r6_state = QS_BLUR_FIXTURE.replace(BLUR_MASSIVE_BEFORE, BLUR_MASSIVE_AFTER).replace(
            BLUR_DEFAULT_BEFORE, BLUR_DEFAULT_LEGACY
        )
        upgraded = patch_qs_blur_smali(r6_state)
        self.assertEqual(upgraded, once)
        self.assertEqual(patch_qs_blur_smali(upgraded), upgraded)

        with self.assertRaises(ValueError):
            patch_qs_blur_smali(QS_BLUR_FIXTURE.replace(BLUR_DEFAULT_BEFORE, "    const/high16 v0, 0x43480000    # 200.0f"))

    def test_window_blur_binder_patch_and_idempotence(self):
        once = patch_window_blur_binder_smali(WINDOW_BLUR_BINDER_FIXTURE)
        self.assertNotEqual(once, WINDOW_BLUR_BINDER_FIXTURE)
        self.assertEqual(patch_window_blur_binder_smali(once), once)
        self.assertIn("->shouldBlockWindowBlur:", once)
        self.assertNotIn("->shouldShow:", once)
        self.assertIn("add-int/lit8 p1, p1, 0x2", once)
        self.assertIn("and-int/lit8 p1, p1, -0x4", once)

        # Verify label-agnostic idempotence after smali/baksmali offset renumbering.
        relabeled = (
            once.replace(":cond_quant", ":cond_2a")
            .replace(":cond_zero", ":cond_26")
            .replace(":goto_dedup", ":goto_31")
            .replace(":cond_33", ":cond_3b")
        )
        self.assertEqual(patch_window_blur_binder_smali(relabeled), relabeled)

        with self.assertRaises(ValueError):
            patch_window_blur_binder_smali(WINDOW_BLUR_BINDER_FIXTURE.replace(".locals 2", ".locals 1"))
        with self.assertRaises(ValueError):
            patch_window_blur_binder_smali(WINDOW_BLUR_BINDER_FIXTURE.replace(WINDOW_BLUR_BINDER_OWNER, "Lother/Binder;"))

    def test_depth_controller_patch_and_idempotence(self):
        once = patch_depth_controller_smali(DEPTH_CONTROLLER_FIXTURE)
        self.assertNotEqual(once, DEPTH_CONTROLLER_FIXTURE)
        self.assertEqual(patch_depth_controller_smali(once), once)
        self.assertIn("invoke-static {v4}, Ljava/lang/Float;->valueOf(F)Ljava/lang/Float;", once)
        self.assertNotIn("invoke-static {p0}, Ljava/lang/Float;->valueOf(F)Ljava/lang/Float;", once)
        self.assertNotIn("NotificationShadeWindowControllerImpl;->apply(", once)
        self.assertIn("->backgroundBlurRadius:I", once)

        relabeled = once.replace(":cond_de", ":cond_e4").replace(":cond_5c", ":cond_60")
        self.assertEqual(patch_depth_controller_smali(relabeled), relabeled)

        with self.assertRaises(ValueError):
            patch_depth_controller_smali(DEPTH_CONTROLLER_FIXTURE.replace("const/4 v4, 0x0", "const/4 v4, 0x1"))
        with self.assertRaises(ValueError):
            patch_depth_controller_smali(DEPTH_CONTROLLER_FIXTURE.replace(DEPTH_CONTROLLER_OWNER, "Lother/Depth;"))

    def test_image_engine_patch_assembles_and_is_idempotent(self):
        once = patch_image_engine_smali(IMAGE_ENGINE_FIXTURE)
        self.assertEqual(patch_image_engine_smali(once), once)
        self.assertIn("ensurePortraitFixedSize(Landroid/view/SurfaceHolder;II)V", once)
        self.assertIn("->getSurfaceFrame()Landroid/graphics/Rect;", once)

        renumbered = (
            once.replace(":cond_done", ":cond_50")
            .replace(":cond_rot0", ":cond_23")
            .replace(":goto_check_fixed", ":goto_24")
            .replace(":cond_get_size", ":cond_3d")
            .replace(":cond_ret", ":cond_2a")
        )
        self.assertEqual(patch_image_engine_smali(renumbered), renumbered)

        with tempfile.TemporaryDirectory(prefix="s10-sysui-img-") as tmp:
            folder = Path(tmp)
            (folder / "ImageEngine.smali").write_text(once)
            subprocess.run(
                [SMALI_BIN, "a", "-a", "35", "-o", str(folder / "classes.dex"), str(folder)],
                check=True,
                capture_output=True,
            )
            self.assertEqual((folder / "classes.dex").read_bytes()[:4], b"dex\n")

        with self.assertRaises(ValueError):
            patch_image_engine_smali(IMAGE_ENGINE_FIXTURE.replace("# virtual methods\n", ""))

    def test_screen_capture_helper_patch_and_idempotence(self):
        once = patch_screen_capture_helper_smali(SCREEN_CAPTURE_FIXTURE)
        self.assertEqual(patch_screen_capture_helper_smali(once), once)
        self.assertEqual(once.count("iget "), 6)
        self.assertEqual(once.count("->displayWidth:I"), 3)
        self.assertEqual(once.count("->displayHeight:I"), 3)
        # Stores back into screenWidth/screenHeight remain intact (5 iput lines in fixture).
        self.assertEqual(once.count("iput "), 5)

        with self.assertRaises(ValueError):
            patch_screen_capture_helper_smali(SCREEN_CAPTURE_FIXTURE.replace("iget v2,", "nop #"))

    def test_custom_tile_screen_recorder_patch_and_idempotence(self):
        once = patch_custom_tile_smali(CUSTOM_TILE_FIXTURE)
        self.assertNotEqual(once, CUSTOM_TILE_FIXTURE)
        self.assertEqual(patch_custom_tile_smali(once), once)
        # Re-disassembly shifts bytecode offset labels (e.g. :cond_ba -> :cond_c6); verify label-agnostic idempotence.
        relabeled = once.replace(":cond_ba", ":cond_c6")
        self.assertEqual(patch_custom_tile_smali(relabeled), relabeled)
        self.assertEqual(once.count('const-string v1, "ScreenRecorder"'), 1)
        self.assertEqual(once.count(":cond_ba"), 5)
        self.assertEqual(once.count("if-nez v1, :cond_ba"), 1)
        # The NonActiveTile branch itself and unrelated methods stay untouched.
        self.assertIn('const-string v1, "NonActiveTile "', once)
        self.assertIn(".method public final isSecActiveTile()Z", once)

        with self.assertRaises(ValueError):
            patch_custom_tile_smali(CUSTOM_TILE_FIXTURE.replace("if-nez p2, :cond_ba", "if-eqz p2, :cond_ba"))
        with self.assertRaises(ValueError):
            patch_custom_tile_smali(CUSTOM_TILE_FIXTURE.replace(".locals 4", ".locals 3"))
        with self.assertRaises(ValueError):
            patch_custom_tile_smali(CUSTOM_TILE_FIXTURE.replace(CUSTOM_TILE_OWNER, "Lother/Owner;"))

    def test_extra_dim_tile_patch_is_registered_and_idempotent(self):
        import s10_extra_dim
        import s10_systemui_fixes

        self.assertEqual(REDUCE_BRIGHT_COLORS_TILE_OWNER, s10_extra_dim.OWNER_REDUCE_TILE)
        self.assertIn(REDUCE_BRIGHT_COLORS_TILE_OWNER, TARGET_OWNERS)
        self.assertIs(s10_systemui_fixes.PATCHERS[REDUCE_BRIGHT_COLORS_TILE_OWNER], patch_extra_dim_tile_smali)
        self.assertEqual(set(s10_systemui_fixes.PATCHERS), set(TARGET_OWNERS))

        once = patch_extra_dim_tile_smali(EXTRA_DIM_TILE_FIXTURE)
        self.assertNotEqual(once, EXTRA_DIM_TILE_FIXTURE)
        self.assertEqual(patch_extra_dim_tile_smali(once), once)
        # Same bytes as the standalone s10_extra_dim helper, so either entry point leaves the other a no-op.
        self.assertEqual(once, s10_extra_dim.patch_reduce_bright_colors_tile_smali(EXTRA_DIM_TILE_FIXTURE)[0])
        self.assertEqual(s10_extra_dim.patch_reduce_bright_colors_tile_smali(once), (once, False))
        self.assertNotIn("ro.surface_flinger.protected_contents", once)
        self.assertNotIn("excludeDeviceNameSet", once)
        self.assertIn("ReduceBrightColorsTile;->mIsAvailable:Z", once)
        self.assertIn('const-string v3, "config_setColorTransformAccelerated"', once)

        # Label-agnostic after smali/baksmali renumbering.
        relabeled = once.replace(":cond_false", ":cond_3a")
        self.assertEqual(patch_extra_dim_tile_smali(relabeled), relabeled)

        with tempfile.TemporaryDirectory(prefix="s10-sysui-dim-") as tmp:
            folder = Path(tmp)
            (folder / "ReduceBrightColorsTile.smali").write_text(once)
            subprocess.run(
                [SMALI_BIN, "a", "-a", "35", "-o", str(folder / "classes.dex"), str(folder)],
                check=True,
                capture_output=True,
            )
            self.assertEqual((folder / "classes.dex").read_bytes()[:4], b"dex\n")

        for bad in (
            EXTRA_DIM_TILE_FIXTURE.replace(REDUCE_BRIGHT_COLORS_TILE_OWNER, "Lother/Tile;"),
            EXTRA_DIM_TILE_FIXTURE.replace("excludeDeviceNameSet", "otherDeviceSet"),
            EXTRA_DIM_TILE_FIXTURE.replace("config_setColorTransformAccelerated", "config_other"),
        ):
            with self.assertRaises(ValueError):
                patch_extra_dim_tile_smali(bad)


class SystemUIRoundtripTests(unittest.TestCase):
    def test_cli_help_and_fail_closed_missing_or_symlink_target(self):
        proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts/s10_systemui_fixes.py"), "--help"],
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertIn("--system", proc.stdout)

        with tempfile.TemporaryDirectory(prefix="s10-sysui-neg-") as tmp_dir:
            tmp = Path(tmp_dir)
            empty_sys = tmp / "empty_system"
            empty_sys.mkdir()
            with self.assertRaises(RuntimeError):
                configure(ROOT, empty_sys)

            sym_sys = tmp / "sym_system"
            sym_apk = sym_sys / SYSTEMUI_RELATIVE
            sym_apk.parent.mkdir(parents=True)
            dummy = tmp / "dummy.apk"
            dummy.write_bytes(b"not-an-apk")
            sym_apk.symlink_to(dummy)
            with self.assertRaises(RuntimeError):
                configure(ROOT, sym_sys)

    def test_roundtrip_on_isolated_candidate_apk_copies(self):
        seen_hashes = {}
        zipalign = ROOT / ZIPALIGN_RELATIVE
        self.assertTrue(zipalign.is_file(), f"Missing zipalign tool: {zipalign}")

        for source_apk in CANDIDATE_APKS:
            if not source_apk.is_file():
                self.fail(f"Missing baseline candidate SystemUI.apk: {source_apk}")
            apk_sha = digest(source_apk)
            if apk_sha in seen_hashes:
                # Candidate builds that share identical baseline SystemUI.apk verified once per unique APK.
                continue
            seen_hashes[apk_sha] = source_apk

            with tempfile.TemporaryDirectory(prefix="s10-sysui-rt-") as tmp_dir:
                tmp = Path(tmp_dir)
                system_dir = tmp / "system"
                staged_apk = system_dir / SYSTEMUI_RELATIVE
                staged_apk.parent.mkdir(parents=True)
                shutil.copy2(source_apk, staged_apk)
                os.chmod(staged_apk, 0o644)

                orig_selinux = None
                if (
                    os.geteuid() == 0
                    and hasattr(os, "listxattr")
                    and "security.selinux" in os.listxattr(source_apk)
                ):
                    orig_selinux = os.getxattr(source_apk, "security.selinux")
                    os.setxattr(staged_apk, "security.selinux", orig_selinux)

                # Create a sibling hardlink to verify configure() breaks hardlinks via atomic replace_file.
                rollback_copy = tmp / "rollback.apk"
                os.link(staged_apk, rollback_copy)
                orig_sig = signing_block(staged_apk.read_bytes())
                self.assertTrue(orig_sig, "Expected OEM signing block on candidate SystemUI.apk")

                first = configure(ROOT, system_dir)
                self.assertTrue(first["changed"])
                self.assertFalse(first["already_configured"])
                self.assertEqual(first["original_sha256"], apk_sha)
                self.assertEqual(first["patched_sha256"], first["files"][SYSTEMUI_RELATIVE])
                self.assertNotEqual(first["patched_sha256"], apk_sha)
                self.assertEqual(digest(rollback_copy), apk_sha)
                self.assertEqual(os.stat(staged_apk).st_nlink, 1)
                self.assertEqual(os.stat(staged_apk).st_mode & 0o777, 0o644)
                if orig_selinux is not None:
                    self.assertEqual(os.getxattr(staged_apk, "security.selinux"), orig_selinux)

                # Verify zipalign, OEM signing block, class inventory, and non-DEX preservation.
                subprocess.run([str(zipalign), "-c", "4", str(staged_apk)], check=True, capture_output=True)
                self.assertEqual(signing_block(staged_apk.read_bytes()), orig_sig)
                with zipfile.ZipFile(rollback_copy) as orig_zf, zipfile.ZipFile(staged_apk) as new_zf:
                    self.assertEqual(set(orig_zf.namelist()), set(new_zf.namelist()))
                    for entry in orig_zf.namelist():
                        if entry in first["patched_dex_entries"]:
                            self.assertEqual(
                                set(dex_classes(orig_zf.read(entry))),
                                set(dex_classes(new_zf.read(entry))),
                                f"Class inventory drifted in {entry}",
                            )
                        else:
                            self.assertEqual(orig_zf.read(entry), new_zf.read(entry), f"Unrelated entry changed: {entry}")

                # Re-disassemble patched DEX entries and verify all 4 patches parse back cleanly.
                smali_texts = {}
                for dex_entry in first["patched_dex_entries"]:
                    dex_dump = tmp / dex_entry
                    with zipfile.ZipFile(staged_apk) as zf:
                        dex_dump.write_bytes(zf.read(dex_entry))
                    re_smali = tmp / f"re_{dex_entry}"
                    subprocess.run(
                        [BAKSMALI_BIN, "d", "--debug-info", "false", "-l", "-j", "8", "-o", str(re_smali), str(dex_dump)],
                        check=True,
                        capture_output=True,
                    )
                    for owner in TARGET_OWNERS:
                        candidate = re_smali / (owner[1:-1] + ".smali")
                        if candidate.is_file():
                            smali_texts[owner] = candidate.read_text()

                self.assertEqual(len(smali_texts), len(TARGET_OWNERS))
                self.assertEqual(
                    patch_extra_dim_tile_smali(smali_texts[REDUCE_BRIGHT_COLORS_TILE_OWNER]),
                    smali_texts[REDUCE_BRIGHT_COLORS_TILE_OWNER],
                )
                self.assertNotIn("ro.surface_flinger.protected_contents", smali_texts[REDUCE_BRIGHT_COLORS_TILE_OWNER])
                self.assertEqual(patch_custom_tile_smali(smali_texts[CUSTOM_TILE_OWNER]), smali_texts[CUSTOM_TILE_OWNER])
                self.assertEqual(patch_mobile_data_smali(smali_texts[MOBILE_DATA_OWNER]), smali_texts[MOBILE_DATA_OWNER])
                self.assertEqual(patch_qs_blur_smali(smali_texts[QS_COLOR_CURVE_OWNER]), smali_texts[QS_COLOR_CURVE_OWNER])
                self.assertEqual(
                    patch_window_blur_binder_smali(smali_texts[WINDOW_BLUR_BINDER_OWNER]),
                    smali_texts[WINDOW_BLUR_BINDER_OWNER],
                )
                self.assertEqual(
                    patch_depth_controller_smali(smali_texts[DEPTH_CONTROLLER_OWNER]),
                    smali_texts[DEPTH_CONTROLLER_OWNER],
                )
                self.assertEqual(patch_image_engine_smali(smali_texts[IMAGE_ENGINE_OWNER]), smali_texts[IMAGE_ENGINE_OWNER])
                self.assertEqual(
                    patch_screen_capture_helper_smali(smali_texts[SCREEN_CAPTURE_HELPER_OWNER]),
                    smali_texts[SCREEN_CAPTURE_HELPER_OWNER],
                )

                # Verify second configure() run is completely idempotent and avoids rewriting APK.
                second = configure(ROOT, system_dir)
                self.assertFalse(second["changed"])
                self.assertTrue(second["already_configured"])
                self.assertEqual(second["patched_sha256"], first["patched_sha256"])

        self.assertGreaterEqual(len(seen_hashes), 1)


if __name__ == "__main__":
    unittest.main()
