#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Apply S10 One UI 9 SystemUI UI/UX and display-surface fixes."""

import argparse
import copy
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import zipfile

from build_artisan_control import dex_classes, digest, retain_oem_certificate, signing_block

SYSTEMUI_RELATIVE = "system_ext/priv-app/SystemUI/SystemUI.apk"
ZIPALIGN_RELATIVE = "out/host-tools/android-sdk-36/build-tools/android-16/zipalign"
BAKSMALI_BIN = "/usr/bin/baksmali"
SMALI_BIN = "/usr/bin/smali"

MOBILE_DATA_OWNER = (
    "Lcom/android/systemui/qs/tiles/impl/cell/domain/interactor/MobileDataTileUserActionInteractor;"
)
QS_COLOR_CURVE_OWNER = "Lcom/android/systemui/blur/QSColorCurve;"
WINDOW_BLUR_BINDER_OWNER = "Lcom/android/systemui/blur/ui/viewbinder/SecPanelWindowBlurBinder;"
DEPTH_CONTROLLER_OWNER = "Lcom/android/systemui/statusbar/NotificationShadeDepthController;"
IMAGE_ENGINE_OWNER = "Lcom/android/systemui/wallpaper/engines/image/ImageEngine;"
SCREEN_CAPTURE_HELPER_OWNER = "Lcom/android/systemui/screenshot/sep/ScreenCaptureHelper;"
CUSTOM_TILE_OWNER = "Lcom/android/systemui/qs/external/CustomTile;"
REDUCE_BRIGHT_COLORS_TILE_OWNER = "Lcom/android/systemui/qs/tiles/ReduceBrightColorsTile;"

TARGET_OWNERS = (
    MOBILE_DATA_OWNER,
    QS_COLOR_CURVE_OWNER,
    WINDOW_BLUR_BINDER_OWNER,
    DEPTH_CONTROLLER_OWNER,
    IMAGE_ENGINE_OWNER,
    SCREEN_CAPTURE_HELPER_OWNER,
    CUSTOM_TILE_OWNER,
    REDUCE_BRIGHT_COLORS_TILE_OWNER,
)

# QS panel blur baseline reduction (#17 / R37 r7): scale massive/default blur radii down for Mali-G76
# smoothness while preserving integer/theme_designer_quick_star_blur_level scaling and tablet 70.0f curve.
BLUR_MASSIVE_BEFORE = "    const/high16 v0, 0x43960000    # 300.0f"
BLUR_MASSIVE_AFTER = "    const/high16 v0, 0x43070000    # 135.0f"
BLUR_DEFAULT_BEFORE = "    const/high16 v0, 0x437a0000    # 250.0f"
BLUR_DEFAULT_LEGACY = "    const/high16 v0, 0x42f00000    # 120.0f"
BLUR_DEFAULT_AFTER = "    const/high16 v0, 0x42c00000    # 96.0f"

ENSURE_PORTRAIT_SIG = ".method private final ensurePortraitFixedSize(Landroid/view/SurfaceHolder;II)V"
ENSURE_PORTRAIT_METHOD = (
    f"{ENSURE_PORTRAIT_SIG}\n"
    "    .locals 4\n\n"
    "    if-eqz p1, :cond_done\n\n"
    "    if-lez p2, :cond_done\n\n"
    "    if-ne p2, p3, :cond_done\n\n"
    "    iget-object v0, p0, Lcom/android/systemui/wallpaper/engines/image/ImageEngine;->mWallpaperSource:"
    "Lcom/android/systemui/wallpaper/engines/image/ImageSource;\n\n"
    "    invoke-virtual {v0}, Lcom/android/systemui/wallpaper/engines/image/ImageSource;->getSupplier()"
    "Lcom/android/systemui/wallpaper/engines/image/ImageSource$ImageSupplier;\n\n"
    "    move-result-object v1\n\n"
    "    invoke-interface {v1}, Lcom/android/systemui/wallpaper/engines/image/ImageSource$ImageSupplier;"
    "->supportWallpaperScrolling()Z\n\n"
    "    move-result v1\n\n"
    "    if-nez v1, :cond_done\n\n"
    "    invoke-virtual {p0}, Lcom/android/systemui/wallpaper/engines/WallpaperEngine;->getAppContext()"
    "Landroid/content/Context;\n\n"
    "    move-result-object v1\n\n"
    "    invoke-virtual {p0}, Lcom/android/systemui/wallpaper/engines/WallpaperEngine;->getSourceWhich()I\n\n"
    "    move-result v2\n\n"
    "    invoke-static {v2, v1}, Lcom/samsung/android/wallpaper/live/sdk/utils/DisplayUtils;->getDisplayStateByWhich("
    "ILandroid/content/Context;)Lcom/samsung/android/wallpaper/live/sdk/utils/DisplayUtils$DisplayState;\n\n"
    "    move-result-object v3\n\n"
    "    if-eqz v3, :cond_rot0\n\n"
    "    iget v3, v3, Lcom/samsung/android/wallpaper/live/sdk/utils/DisplayUtils$DisplayState;->rotation:I\n\n"
    "    goto :goto_check_fixed\n\n"
    "    :cond_rot0\n"
    "    const/4 v3, 0x0\n\n"
    "    :goto_check_fixed\n"
    "    iget-object p2, p0, Lcom/android/systemui/wallpaper/engines/WallpaperEngine;->mCallback:"
    "Lcom/android/systemui/wallpaper/engines/WallpaperEngineCallback;\n\n"
    "    instance-of p3, p2, Lcom/android/systemui/wallpapers/ImageWallpaper$IntegratedEngine$2;\n\n"
    "    if-eqz p3, :cond_get_size\n\n"
    "    check-cast p2, Lcom/android/systemui/wallpapers/ImageWallpaper$IntegratedEngine$2;\n\n"
    "    iget-object p2, p2, Lcom/android/systemui/wallpapers/ImageWallpaper$IntegratedEngine$2;->this$1:"
    "Lcom/android/systemui/wallpapers/ImageWallpaper$IntegratedEngine;\n\n"
    "    if-eqz p2, :cond_get_size\n\n"
    "    invoke-virtual {p2}, Landroid/service/wallpaper/WallpaperService$Engine;->isPreview()Z\n\n"
    "    move-result p2\n\n"
    "    iget-object p0, p0, Lcom/android/systemui/wallpaper/engines/image/ImageEngine;->mSettingsHelper:"
    "Lcom/android/systemui/util/SettingsHelper;\n\n"
    "    invoke-virtual {v0, p2, p0}, Lcom/android/systemui/wallpaper/engines/image/ImageSource;->isFixedOrientation("
    "ZLcom/android/systemui/util/SettingsHelper;)Z\n\n"
    "    move-result p0\n\n"
    "    if-eqz p0, :cond_get_size\n\n"
    "    const/4 v3, 0x0\n\n"
    "    :cond_get_size\n"
    "    invoke-static {v1, v2, v3}, Lcom/samsung/android/wallpaper/live/sdk/utils/DisplayUtils;->getDisplaySize("
    "Landroid/content/Context;II)Landroid/graphics/Point;\n\n"
    "    move-result-object p0\n\n"
    "    if-eqz p0, :cond_done\n\n"
    "    iget p2, p0, Landroid/graphics/Point;->x:I\n\n"
    "    iget p0, p0, Landroid/graphics/Point;->y:I\n\n"
    "    if-lez p2, :cond_done\n\n"
    "    if-lez p0, :cond_done\n\n"
    "    if-eq p2, p0, :cond_done\n\n"
    "    invoke-interface {p1, p2, p0}, Landroid/view/SurfaceHolder;->setFixedSize(II)V\n\n"
    "    :cond_done\n"
    "    return-void\n"
    ".end method\n\n"
)


def _require_owner(text: str, owner: str) -> None:
    lines = text.splitlines()
    if not lines or not lines[0].startswith(".class ") or not lines[0].endswith(owner):
        raise ValueError(f"Expected smali class {owner}")


def _extract_method(text: str, header_prefix: str) -> re.Match[str]:
    pattern = re.compile(r"^" + re.escape(header_prefix) + r"\n.*?^\.end method", re.M | re.S)
    matches = list(pattern.finditer(text))
    if len(matches) != 1:
        raise ValueError(f"Expected exactly one method matching {header_prefix} ({len(matches)})")
    return matches[0]


SMALI_LABEL_RE = re.compile(r"(?:(?<=^)|(?<=[\s,])):(?:cond|goto)_[0-9a-zA-Z_]+\b")


def _template_to_regex(template: str) -> tuple[re.Pattern[str], dict[str, int]]:
    """Compile a smali snippet into a regex matching renamed branch labels consistently."""
    seen: dict[str, int] = {}
    parts: list[str] = []
    pos = 0
    for m in SMALI_LABEL_RE.finditer(template):
        parts.append(re.escape(template[pos : m.start()]))
        lbl = m.group(0)
        if lbl not in seen:
            idx = len(seen)
            seen[lbl] = idx
            parts.append(rf"(?P<g{idx}>:(?:cond|goto)_[0-9a-zA-Z_]+\b)")
        else:
            parts.append(rf"(?P=g{seen[lbl]})")
        pos = m.end()
    parts.append(re.escape(template[pos:]))
    return re.compile("".join(parts)), seen


def _find_label_matches(text: str, pattern: re.Pattern[str]) -> list[re.Match[str]]:
    matches: list[re.Match[str]] = []
    for m in pattern.finditer(text):
        vals = list(m.groupdict().values())
        if len(set(vals)) == len(vals):
            matches.append(m)
    return matches


def _render_label_template(template: str, matched: re.Match[str], seen: dict[str, int]) -> str:
    if not seen:
        return template
    parts: list[str] = []
    pos = 0
    for m in SMALI_LABEL_RE.finditer(template):
        parts.append(template[pos : m.start()])
        lbl = m.group(0)
        if lbl in seen:
            parts.append(matched.group(f"g{seen[lbl]}"))
        else:
            parts.append(lbl)
        pos = m.end()
    parts.append(template[pos:])
    return "".join(parts)


def _replace_snippet_idempotent(body: str, before: str, after: str, label: str) -> str:
    before_pat, before_seen = _template_to_regex(before)
    after_pat, _ = _template_to_regex(after)
    before_matches = _find_label_matches(body, before_pat)
    after_matches = _find_label_matches(body, after_pat)
    if after_matches and not before_matches:
        return body
    if after_matches and before_matches:
        raise ValueError(f"Mixed patched/unpatched state in {label}")
    if len(before_matches) != 1:
        raise ValueError(f"Unexpected snippet in {label}")
    m = before_matches[0]
    rendered = _render_label_template(after, m, before_seen)
    return body[: m.start()] + rendered + body[m.end() :]


def patch_mobile_data_smali(text: str) -> str:
    """Fix #5: initialize telephonyManager across CSCs and wire ToggleClick action."""
    _require_owner(text, MOBILE_DATA_OWNER)

    # 1. Initialize telephonyManager at the end of <init> so all paths/CSCs observe a valid instance.
    init_sig = (
        ".method public constructor <init>(Lcom/android/systemui/plugins/ActivityStarter;"
        "Lkotlinx/coroutines/CoroutineScope;Landroid/content/Context;"
        "Lcom/android/systemui/statusbar/pipeline/mobile/data/repository/MobileConnectionsRepository;"
        "Lcom/android/systemui/qs/tiles/base/domain/actions/QSTileIntentUserInputHandler;"
        "Lcom/android/systemui/statusbar/phone/SystemUIDialog$Factory;"
        "Lkotlinx/coroutines/CoroutineDispatcher;"
        "Lcom/android/systemui/animation/DialogTransitionAnimator;"
        "Lcom/android/systemui/qs/tiles/dialog/InternetDialogManager;"
        "Lcom/android/systemui/statusbar/connectivity/AccessPointController;"
        "Lcom/android/systemui/statusbar/connectivity/NetworkController;"
        "Lcom/android/systemui/qs/pipeline/domain/interactor/PanelInteractor;"
        "Lcom/android/systemui/statusbar/pipeline/airplane/data/repository/AirplaneModeRepository;"
        "Lcom/android/keyguard/KeyguardUpdateMonitor;"
        "Lcom/android/systemui/statusbar/policy/KeyguardStateController;"
        "Lcom/android/systemui/util/SettingsHelper;"
        "Lcom/android/systemui/shade/domain/interactor/ShadeDialogContextInteractor;"
        "Lcom/android/systemui/keyguard/DisplayLifecycle;"
        "Lcom/android/systemui/qp/SubscreenQsPanelController;"
        "Lcom/android/systemui/qp/util/SubscreenUtil;)V"
    )
    m_init = _extract_method(text, init_sig)
    init_before = (
        f"    iput-object p1, p0, {MOBILE_DATA_OWNER}->dataController:Lcom/android/settingslib/net/DataUsageController;\n\n"
        "    return-void\n"
        ".end method"
    )
    init_after = (
        f"    iput-object p1, p0, {MOBILE_DATA_OWNER}->dataController:Lcom/android/settingslib/net/DataUsageController;\n\n"
        f"    invoke-virtual {{p0}}, {MOBILE_DATA_OWNER}->getTelephonyManagerInstance()Landroid/telephony/TelephonyManager;\n\n"
        "    move-result-object p1\n\n"
        "    return-void\n"
        ".end method"
    )
    patched_init = _replace_snippet_idempotent(m_init.group(0), init_before, init_after, "MobileData.<init>")
    text = text[: m_init.start()] + patched_init + text[m_init.end() :]

    # 2. Resolve telephonyManager via lazy getTelephonyManagerInstance() at direct setDataEnabled() callsite.
    click_sig = (
        ".method public final handleClick("
        "Lcom/android/systemui/animation/Expandable;Lkotlin/coroutines/jvm/internal/SuspendLambda;)Ljava/lang/Object;"
    )
    m_click = _extract_method(text, click_sig)
    click_before = (
        f"    iget-object v0, p0, {MOBILE_DATA_OWNER}->telephonyManager:Landroid/telephony/TelephonyManager;\n\n"
        "    if-eqz v0, :cond_2ed\n\n"
        "    invoke-interface {v1}, Lcom/android/systemui/statusbar/pipeline/mobile/data/repository/"
        "MobileConnectionRepository;->getDataEnabled()Lkotlinx/coroutines/flow/StateFlow;"
    )
    click_after = (
        f"    invoke-virtual {{p0}}, {MOBILE_DATA_OWNER}->getTelephonyManagerInstance()Landroid/telephony/TelephonyManager;\n\n"
        "    move-result-object v0\n\n"
        "    if-eqz v0, :cond_2ed\n\n"
        "    invoke-interface {v1}, Lcom/android/systemui/statusbar/pipeline/mobile/data/repository/"
        "MobileConnectionRepository;->getDataEnabled()Lkotlinx/coroutines/flow/StateFlow;"
    )
    patched_click = _replace_snippet_idempotent(m_click.group(0), click_before, click_after, "MobileData.handleClick")
    text = text[: m_click.start()] + patched_click + text[m_click.end() :]

    # 3. Delegate QSTileUserAction$ToggleClick in handleInput() instead of returning no-op Unit.
    input_sig = (
        ".method public final handleInput("
        "Lcom/android/systemui/qs/tiles/base/domain/model/QSTileInput;Lkotlin/coroutines/Continuation;)Ljava/lang/Object;"
    )
    m_input = _extract_method(text, input_sig)
    # Preserve p2 (Continuation) when falling through from LongClick to ToggleClick.
    longclick_before = (
        "    :cond_18\n"
        "    instance-of p2, p1, Lcom/android/systemui/qs/tiles/base/shared/model/QSTileUserAction$LongClick;\n\n"
        "    if-eqz p2, :cond_2a"
    )
    longclick_after = (
        "    :cond_18\n"
        "    instance-of v0, p1, Lcom/android/systemui/qs/tiles/base/shared/model/QSTileUserAction$LongClick;\n\n"
        "    if-eqz v0, :cond_2a"
    )
    patched_longclick = _replace_snippet_idempotent(
        m_input.group(0), longclick_before, longclick_after, "MobileData.handleInput.LongClick"
    )
    toggle_before = (
        "    :cond_2a\n"
        "    instance-of p1, p1, Lcom/android/systemui/qs/tiles/base/shared/model/QSTileUserAction$ToggleClick;\n\n"
        "    const/4 p2, 0x0\n\n"
        "    if-eqz p1, :cond_54\n\n"
        f"    iget-object p0, p0, {MOBILE_DATA_OWNER}->mobileConnectionsRepository:"
        "Lcom/android/systemui/statusbar/pipeline/mobile/data/repository/MobileConnectionsRepository;\n\n"
        "    invoke-interface {p0}, Lcom/android/systemui/statusbar/pipeline/mobile/data/repository/"
        "MobileConnectionsRepository;->getDefaultDataSubId()Lkotlinx/coroutines/flow/StateFlow;\n\n"
        "    move-result-object p1\n\n"
        "    invoke-interface {p1}, Lkotlinx/coroutines/flow/StateFlow;->getValue()Ljava/lang/Object;\n\n"
        "    move-result-object p1\n\n"
        "    check-cast p1, Ljava/lang/Integer;\n\n"
        "    if-eqz p1, :cond_45\n\n"
        "    invoke-virtual {p1}, Ljava/lang/Number;->intValue()I\n\n"
        "    move-result p1\n\n"
        "    invoke-interface {p0, p1}, Lcom/android/systemui/statusbar/pipeline/mobile/data/repository/"
        "MobileConnectionsRepository;->getRepoForSubId(I)"
        "Lcom/android/systemui/statusbar/pipeline/mobile/data/repository/MobileConnectionRepository;\n\n"
        "    move-result-object p2\n\n"
        "    :cond_45\n"
        "    if-nez p2, :cond_4a\n\n"
        "    sget-object p0, Lkotlin/Unit;->INSTANCE:Lkotlin/Unit;\n\n"
        "    goto :goto_4c\n\n"
        "    :cond_4a\n"
        "    sget-object p0, Lkotlin/Unit;->INSTANCE:Lkotlin/Unit;\n\n"
        "    :goto_4c\n"
        "    sget-object p1, Lkotlin/coroutines/intrinsics/CoroutineSingletons;->COROUTINE_SUSPENDED:"
        "Lkotlin/coroutines/intrinsics/CoroutineSingletons;\n\n"
        "    if-ne p0, p1, :cond_51\n\n"
        "    return-object p0\n\n"
        "    :cond_51\n"
        "    sget-object p0, Lkotlin/Unit;->INSTANCE:Lkotlin/Unit;\n\n"
        "    return-object p0\n\n"
        "    :cond_54\n"
        "    invoke-static {}, Lkotlin/LazyKt__LazyJVMKt$$ExternalSyntheticBUOutline0;->m()V"
    )
    toggle_after = (
        "    :cond_2a\n"
        "    instance-of v0, p1, Lcom/android/systemui/qs/tiles/base/shared/model/QSTileUserAction$ToggleClick;\n\n"
        "    if-eqz v0, :cond_54\n\n"
        "    check-cast p1, Lcom/android/systemui/qs/tiles/base/shared/model/QSTileUserAction$ToggleClick;\n\n"
        "    iget-object p1, p1, Lcom/android/systemui/qs/tiles/base/shared/model/QSTileUserAction$ToggleClick;->expandable:"
        "Lcom/android/systemui/animation/Expandable;\n\n"
        "    check-cast p2, Lkotlin/coroutines/jvm/internal/SuspendLambda;\n\n"
        f"    invoke-virtual {{p0, p1, p2}}, {MOBILE_DATA_OWNER}->handleClick("
        "Lcom/android/systemui/animation/Expandable;Lkotlin/coroutines/jvm/internal/SuspendLambda;)Ljava/lang/Object;\n\n"
        "    move-result-object p0\n\n"
        "    sget-object p1, Lkotlin/coroutines/intrinsics/CoroutineSingletons;->COROUTINE_SUSPENDED:"
        "Lkotlin/coroutines/intrinsics/CoroutineSingletons;\n\n"
        "    if-ne p0, p1, :cond_51\n\n"
        "    return-object p0\n\n"
        "    :cond_51\n"
        "    sget-object p0, Lkotlin/Unit;->INSTANCE:Lkotlin/Unit;\n\n"
        "    return-object p0\n\n"
        "    :cond_54\n"
        "    const/4 p2, 0x0\n\n"
        "    invoke-static {}, Lkotlin/LazyKt__LazyJVMKt$$ExternalSyntheticBUOutline0;->m()V"
    )
    patched_input = _replace_snippet_idempotent(
        patched_longclick, toggle_before, toggle_after, "MobileData.handleInput"
    )
    return text[: m_input.start()] + patched_input + text[m_input.end() :]


def patch_qs_blur_smali(text: str) -> str:
    """Fix #17 / R37 r7: scale QSColorCurve blur radii down (135px massive, 96px default) for Mali-G76 smoothness."""
    _require_owner(text, QS_COLOR_CURVE_OWNER)
    m = _extract_method(text, ".method public final setFraction(F)V")
    body = _replace_snippet_idempotent(m.group(0), BLUR_MASSIVE_BEFORE, BLUR_MASSIVE_AFTER, "QSColorCurve.massive")
    if BLUR_DEFAULT_LEGACY in body and BLUR_DEFAULT_BEFORE not in body and BLUR_DEFAULT_AFTER not in body:
        body = _replace_snippet_idempotent(body, BLUR_DEFAULT_LEGACY, BLUR_DEFAULT_AFTER, "QSColorCurve.default_r6")
    else:
        body = _replace_snippet_idempotent(body, BLUR_DEFAULT_BEFORE, BLUR_DEFAULT_AFTER, "QSColorCurve.default")
    return text[: m.start()] + body + text[m.end() :]


WINDOW_BLUR_DOBLUR_SIG = (
    ".method public final doBlur(Lcom/android/systemui/blur/di/SecPanelBlurBinding$BlurType;)V"
)
WINDOW_BLUR_DOBLUR_BEFORE = (
    "    float-to-int p1, p1\n\n"
    "    iget-object v0, p0, Lcom/android/systemui/blur/domain/interactor/SecPanelWindowBlurInteractor;"
    "->secPanelWindowBlurRepository:Lcom/android/systemui/blur/data/repository/SecPanelWindowBlurRepository;\n\n"
    "    iget v0, v0, Lcom/android/systemui/blur/data/repository/SecPanelWindowBlurRepository;->windowBlurRadius:I\n\n"
    "    if-ne v0, p1, :cond_33\n\n"
    "    iget-object v0, p0, Lcom/android/systemui/blur/domain/interactor/SecPanelWindowBlurInteractor;"
    "->shouldShow:Lkotlinx/coroutines/flow/ReadonlyStateFlow;\n\n"
    "    iget-object v0, v0, Lkotlinx/coroutines/flow/ReadonlyStateFlow;->$$delegate_0:Lkotlinx/coroutines/flow/StateFlow;\n\n"
    "    invoke-interface {v0}, Lkotlinx/coroutines/flow/StateFlow;->getValue()Ljava/lang/Object;\n\n"
    "    move-result-object v0\n\n"
    "    check-cast v0, Ljava/lang/Boolean;\n\n"
    "    invoke-virtual {v0}, Ljava/lang/Boolean;->booleanValue()Z\n\n"
    "    move-result v0\n\n"
    "    if-eqz v0, :cond_32\n\n"
    "    goto :goto_33\n\n"
    "    :cond_32\n"
    "    return-void\n\n"
    "    :cond_33\n"
    "    :goto_33\n"
    "    iget-object v0, p0, Lcom/android/systemui/blur/domain/interactor/SecPanelWindowBlurInteractor;"
    "->blurInfoData:Lkotlinx/coroutines/flow/SharedFlowImpl;"
)
WINDOW_BLUR_DOBLUR_AFTER = (
    "    float-to-int p1, p1\n\n"
    "    iget-object v0, p0, Lcom/android/systemui/blur/domain/interactor/SecPanelWindowBlurInteractor;"
    "->shouldBlockWindowBlur:Lkotlinx/coroutines/flow/ReadonlyStateFlow;\n\n"
    "    iget-object v0, v0, Lkotlinx/coroutines/flow/ReadonlyStateFlow;->$$delegate_0:Lkotlinx/coroutines/flow/StateFlow;\n\n"
    "    invoke-interface {v0}, Lkotlinx/coroutines/flow/StateFlow;->getValue()Ljava/lang/Object;\n\n"
    "    move-result-object v0\n\n"
    "    check-cast v0, Ljava/lang/Boolean;\n\n"
    "    invoke-virtual {v0}, Ljava/lang/Boolean;->booleanValue()Z\n\n"
    "    move-result v0\n\n"
    "    if-eqz v0, :cond_quant\n\n"
    "    :cond_zero\n"
    "    const/4 p1, 0x0\n\n"
    "    goto :goto_dedup\n\n"
    "    :cond_quant\n"
    "    if-lez p1, :cond_zero\n\n"
    "    add-int/lit8 p1, p1, 0x2\n\n"
    "    and-int/lit8 p1, p1, -0x4\n\n"
    "    :goto_dedup\n"
    "    iget-object v0, p0, Lcom/android/systemui/blur/domain/interactor/SecPanelWindowBlurInteractor;"
    "->secPanelWindowBlurRepository:Lcom/android/systemui/blur/data/repository/SecPanelWindowBlurRepository;\n\n"
    "    iget v0, v0, Lcom/android/systemui/blur/data/repository/SecPanelWindowBlurRepository;->windowBlurRadius:I\n\n"
    "    if-ne v0, p1, :cond_33\n\n"
    "    return-void\n\n"
    "    :cond_33\n"
    "    iget-object v0, p0, Lcom/android/systemui/blur/domain/interactor/SecPanelWindowBlurInteractor;"
    "->blurInfoData:Lkotlinx/coroutines/flow/SharedFlowImpl;"
)


def patch_window_blur_binder_smali(text: str) -> str:
    """R37 r7: quantize panel window blur to 4px steps and enforce windowBlurRadius deduplication."""
    _require_owner(text, WINDOW_BLUR_BINDER_OWNER)
    m = _extract_method(text, WINDOW_BLUR_DOBLUR_SIG)
    body = m.group(0)
    if "    .locals 2\n" not in body:
        raise ValueError("Unexpected SecPanelWindowBlurBinder.doBlur() register layout")
    patched = _replace_snippet_idempotent(
        body,
        WINDOW_BLUR_DOBLUR_BEFORE,
        WINDOW_BLUR_DOBLUR_AFTER,
        f"{WINDOW_BLUR_BINDER_OWNER}->doBlur",
    )
    if patched == body:
        return text
    return text[: m.start()] + patched + text[m.end() :]


DEPTH_COMPUTE_SIG = ".method public final computeBlurAndZoomOut()Lkotlin/Pair;"
DEPTH_COMPUTE_BEFORE = (
    "    :cond_de\n"
    "    new-instance v1, Lkotlin/Pair;\n\n"
    "    invoke-static {v0}, Ljava/lang/Integer;->valueOf(I)Ljava/lang/Integer;\n\n"
    "    move-result-object v0\n\n"
    "    invoke-static {p0}, Ljava/lang/Float;->valueOf(F)Ljava/lang/Float;\n\n"
    "    move-result-object p0\n\n"
    "    invoke-direct {v1, v0, p0}, Lkotlin/Pair;-><init>(Ljava/lang/Object;Ljava/lang/Object;)V\n\n"
    "    return-object v1"
)
DEPTH_COMPUTE_AFTER = (
    "    :cond_de\n"
    "    new-instance v1, Lkotlin/Pair;\n\n"
    "    invoke-static {v0}, Ljava/lang/Integer;->valueOf(I)Ljava/lang/Integer;\n\n"
    "    move-result-object v0\n\n"
    "    invoke-static {v4}, Ljava/lang/Float;->valueOf(F)Ljava/lang/Float;\n\n"
    "    move-result-object p0\n\n"
    "    invoke-direct {v1, v0, p0}, Lkotlin/Pair;-><init>(Ljava/lang/Object;Ljava/lang/Object;)V\n\n"
    "    return-object v1"
)

DEPTH_ON_APPLIED_SIG = (
    ".method public static final access$onBlurApplied("
    "Lcom/android/systemui/statusbar/NotificationShadeDepthController;IF)V"
)
DEPTH_ON_APPLIED_BEFORE = (
    "    :cond_5c\n"
    "    iput p1, p2, Lcom/android/systemui/shade/NotificationShadeWindowState;->backgroundBlurRadius:I\n\n"
    "    invoke-virtual {p0, p2}, Lcom/android/systemui/shade/NotificationShadeWindowControllerImpl;"
    "->apply(Lcom/android/systemui/shade/NotificationShadeWindowState;)V\n\n"
    "    return-void"
)
DEPTH_ON_APPLIED_AFTER = (
    "    :cond_5c\n"
    "    iput p1, p2, Lcom/android/systemui/shade/NotificationShadeWindowState;->backgroundBlurRadius:I\n\n"
    "    return-void"
)


def patch_depth_controller_smali(text: str) -> str:
    """R37 r7: zero shade wallpaper zoom-out and drop redundant per-frame WM apply() IPCs."""
    _require_owner(text, DEPTH_CONTROLLER_OWNER)

    m_compute = _extract_method(text, DEPTH_COMPUTE_SIG)
    compute_body = m_compute.group(0)
    if "    const/4 v4, 0x0\n" not in compute_body:
        raise ValueError("Unexpected NotificationShadeDepthController.computeBlurAndZoomOut() zero register")
    patched_compute = _replace_snippet_idempotent(
        compute_body,
        DEPTH_COMPUTE_BEFORE,
        DEPTH_COMPUTE_AFTER,
        f"{DEPTH_CONTROLLER_OWNER}->computeBlurAndZoomOut",
    )
    if patched_compute != compute_body:
        text = text[: m_compute.start()] + patched_compute + text[m_compute.end() :]

    m_applied = _extract_method(text, DEPTH_ON_APPLIED_SIG)
    applied_body = m_applied.group(0)
    patched_applied = _replace_snippet_idempotent(
        applied_body,
        DEPTH_ON_APPLIED_BEFORE,
        DEPTH_ON_APPLIED_AFTER,
        f"{DEPTH_CONTROLLER_OWNER}->access$onBlurApplied",
    )
    if patched_applied != applied_body:
        text = text[: m_applied.start()] + patched_applied + text[m_applied.end() :]

    return text


def patch_image_engine_smali(text: str) -> str:
    """Fix #10a: preserve portrait display proportions when WMS provides a square wallpaper surface."""
    _require_owner(text, IMAGE_ENGINE_OWNER)

    if ENSURE_PORTRAIT_SIG in text:
        m_helper = _extract_method(text, ENSURE_PORTRAIT_SIG)
        helper_pat, _ = _template_to_regex(ENSURE_PORTRAIT_METHOD.rstrip("\n"))
        if not any(m.span() == (0, len(m_helper.group(0))) for m in _find_label_matches(m_helper.group(0), helper_pat)):
            raise ValueError("Unexpected ImageEngine.ensurePortraitFixedSize implementation")
    else:
        anchor = "# virtual methods\n"
        if text.count(anchor) != 1:
            raise ValueError("Missing '# virtual methods' section in ImageEngine")
        text = text.replace(anchor, ENSURE_PORTRAIT_METHOD + anchor, 1)

    m_changed = _extract_method(text, ".method public final onSurfaceChanged(Landroid/view/SurfaceHolder;III)V")
    changed_head_before = f"    .locals 0\n\n    iget-object p0, p0, {IMAGE_ENGINE_OWNER}->TAG:Ljava/lang/String;"
    changed_head_after = (
        "    .locals 0\n\n"
        f"    invoke-direct {{p0, p1, p3, p4}}, {IMAGE_ENGINE_OWNER}"
        "->ensurePortraitFixedSize(Landroid/view/SurfaceHolder;II)V\n\n"
        f"    iget-object p0, p0, {IMAGE_ENGINE_OWNER}->TAG:Ljava/lang/String;"
    )
    patched_changed = _replace_snippet_idempotent(
        m_changed.group(0), changed_head_before, changed_head_after, "ImageEngine.onSurfaceChanged"
    )
    text = text[: m_changed.start()] + patched_changed + text[m_changed.end() :]

    m_created = _extract_method(text, ".method public final onSurfaceCreated(Landroid/view/SurfaceHolder;)V")
    created_tail_before = (
        f"    iput-object p1, p0, {IMAGE_ENGINE_OWNER}->mSurfaceHolder:Landroid/view/SurfaceHolder;\n\n"
        "    return-void\n"
        ".end method"
    )
    created_tail_after = (
        f"    iput-object p1, p0, {IMAGE_ENGINE_OWNER}->mSurfaceHolder:Landroid/view/SurfaceHolder;\n\n"
        "    invoke-interface {p1}, Landroid/view/SurfaceHolder;->getSurfaceFrame()Landroid/graphics/Rect;\n\n"
        "    move-result-object v0\n\n"
        "    if-eqz v0, :cond_ret\n\n"
        "    invoke-virtual {v0}, Landroid/graphics/Rect;->width()I\n\n"
        "    move-result v1\n\n"
        "    invoke-virtual {v0}, Landroid/graphics/Rect;->height()I\n\n"
        "    move-result v2\n\n"
        f"    invoke-direct {{p0, p1, v1, v2}}, {IMAGE_ENGINE_OWNER}"
        "->ensurePortraitFixedSize(Landroid/view/SurfaceHolder;II)V\n\n"
        "    :cond_ret\n"
        "    return-void\n"
        ".end method"
    )
    patched_created = _replace_snippet_idempotent(
        m_created.group(0), created_tail_before, created_tail_after, "ImageEngine.onSurfaceCreated"
    )
    return text[: m_created.start()] + patched_created + text[m_created.end() :]


def patch_screen_capture_helper_smali(text: str) -> str:
    """Fix #10b: read immutable displayWidth/displayHeight in getExcludeSystemUIRect to stop double-crop."""
    _require_owner(text, SCREEN_CAPTURE_HELPER_OWNER)
    m = _extract_method(text, ".method public final getExcludeSystemUIRect()V")
    lines = m.group(0).splitlines()
    new_lines = []
    changed = 0
    already = 0
    for line in lines:
        if "iget " in line and f"{SCREEN_CAPTURE_HELPER_OWNER}->screenWidth:I" in line:
            new_lines.append(line.replace("->screenWidth:I", "->displayWidth:I"))
            changed += 1
        elif "iget " in line and f"{SCREEN_CAPTURE_HELPER_OWNER}->screenHeight:I" in line:
            new_lines.append(line.replace("->screenHeight:I", "->displayHeight:I"))
            changed += 1
        else:
            if "iget " in line and (
                f"{SCREEN_CAPTURE_HELPER_OWNER}->displayWidth:I" in line
                or f"{SCREEN_CAPTURE_HELPER_OWNER}->displayHeight:I" in line
            ):
                already += 1
            new_lines.append(line)
    if changed == 0 and already == 6:
        return text
    if changed != 6 or already != 0:
        raise ValueError(
            f"Unexpected ScreenCaptureHelper.getExcludeSystemUIRect() field reads (changed={changed}, already={already})"
        )
    return text[: m.start()] + "\n".join(new_lines) + text[m.end() :]


CUSTOM_TILE_APPLY_SIG = ".method public final applyTileState(Landroid/service/quicksettings/Tile;Z)V"
CUSTOM_TILE_BEFORE = (
    "    invoke-virtual {p0}, Lcom/android/systemui/qs/external/CustomTile;->isSecActiveTile()Z\n\n"
    "    move-result p2\n\n"
    "    if-nez p2, :cond_ba\n\n"
    "    new-instance p2, Ljava/lang/StringBuilder;\n"
)
CUSTOM_TILE_AFTER = (
    "    invoke-virtual {p0}, Lcom/android/systemui/qs/external/CustomTile;->isSecActiveTile()Z\n\n"
    "    move-result p2\n\n"
    "    if-nez p2, :cond_ba\n\n"
    "    const-string v1, \"ScreenRecorder\"\n\n"
    "    iget-object v2, p0, Lcom/android/systemui/qs/external/CustomTile;->mTileClassName:Ljava/lang/String;\n\n"
    "    invoke-virtual {v1, v2}, Ljava/lang/String;->equals(Ljava/lang/Object;)Z\n\n"
    "    move-result v1\n\n"
    "    if-nez v1, :cond_ba\n\n"
    "    new-instance p2, Ljava/lang/StringBuilder;\n"
)


def patch_custom_tile_smali(text: str) -> str:
    """Fix #11: Samsung Screen Recorder tile (SmartCapture 4.9, no ACTIVE_TILE metadata) must not be forced to STATE_UNAVAILABLE."""
    _require_owner(text, CUSTOM_TILE_OWNER)
    m = _extract_method(text, CUSTOM_TILE_APPLY_SIG)
    body = m.group(0)
    if "    .locals 4\n" not in body:
        raise ValueError("Unexpected CustomTile.applyTileState() register layout")
    patched = _replace_snippet_idempotent(
        body,
        CUSTOM_TILE_BEFORE,
        CUSTOM_TILE_AFTER,
        f"{CUSTOM_TILE_OWNER}->applyTileState",
    )
    if patched == body:
        return text
    return text[: m.start()] + patched + text[m.end() :]


def patch_extra_dim_tile_smali(text: str) -> str:
    """Extra Dim: drop the beyond/d1/d2 device and protected_contents gates from ReduceBrightColorsTile.isAvailable.

    The smali rewrite is owned by s10_extra_dim; it is imported lazily so this module keeps its small import
    surface, and it fails closed on unexpected or partially patched bytecode.
    """
    from s10_extra_dim import OWNER_REDUCE_TILE, patch_reduce_bright_colors_tile_smali

    if OWNER_REDUCE_TILE != REDUCE_BRIGHT_COLORS_TILE_OWNER:
        raise ValueError(f"s10_extra_dim targets {OWNER_REDUCE_TILE}, expected {REDUCE_BRIGHT_COLORS_TILE_OWNER}")
    patched, _changed = patch_reduce_bright_colors_tile_smali(text)
    return patched


PATCHERS = {
    MOBILE_DATA_OWNER: patch_mobile_data_smali,
    QS_COLOR_CURVE_OWNER: patch_qs_blur_smali,
    WINDOW_BLUR_BINDER_OWNER: patch_window_blur_binder_smali,
    DEPTH_CONTROLLER_OWNER: patch_depth_controller_smali,
    IMAGE_ENGINE_OWNER: patch_image_engine_smali,
    SCREEN_CAPTURE_HELPER_OWNER: patch_screen_capture_helper_smali,
    CUSTOM_TILE_OWNER: patch_custom_tile_smali,
    REDUCE_BRIGHT_COLORS_TILE_OWNER: patch_extra_dim_tile_smali,
}


def replace_file(path: Path, payload: bytes, reference: Path) -> None:
    """Replace an APK inode atomically so hardlinked rollback trees stay untouched."""
    metadata = reference.stat()
    selinux = None
    if hasattr(os, "listxattr") and hasattr(os, "getxattr") and "security.selinux" in os.listxattr(reference):
        selinux = os.getxattr(reference, "security.selinux")
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".sysui-", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
            shutil.copystat(reference, temporary)
            if os.geteuid() == 0:
                os.chown(temporary, metadata.st_uid, metadata.st_gid)
            if selinux is not None and hasattr(os, "setxattr"):
                os.setxattr(temporary, "security.selinux", selinux)
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def _locate_target_dex_entries(archive: zipfile.ZipFile) -> dict[str, list[str]]:
    owner_to_dex: dict[str, list[str]] = {owner: [] for owner in TARGET_OWNERS}
    dex_to_owners: dict[str, list[str]] = {}
    for entry in archive.namelist():
        if not re.fullmatch(r"classes\d*\.dex", entry):
            continue
        classes = set(dex_classes(archive.read(entry)))
        for owner in TARGET_OWNERS:
            if owner in classes:
                owner_to_dex[owner].append(entry)
                dex_to_owners.setdefault(entry, []).append(owner)
    missing = [owner for owner, entries in owner_to_dex.items() if len(entries) != 1]
    if missing:
        raise ValueError(f"Each SystemUI target class must occur in exactly one DEX: {owner_to_dex}")
    return dex_to_owners


def configure(checkout: Path | str, system: Path | str, vendor: Path | str | None = None) -> dict:
    """Apply all SystemUI smali fixes in one idempotent pass while preserving zipalign and OEM certificates."""
    del vendor  # Reserved for standard s10_* stage signature; SystemUI fixes are CSC/model independent.
    checkout_path = Path(checkout)
    system_path = Path(system)
    zipalign = checkout_path / ZIPALIGN_RELATIVE
    target = system_path / SYSTEMUI_RELATIVE

    for tool in (zipalign, Path(BAKSMALI_BIN), Path(SMALI_BIN)):
        if not tool.is_file():
            raise RuntimeError(f"Required SystemUI build tool missing: {tool}")
    if not target.is_file() or target.is_symlink():
        raise RuntimeError(f"Expected regular non-symlink SystemUI APK: {target}")

    original_sha256 = digest(target)
    original_sig = signing_block(target.read_bytes())

    with tempfile.TemporaryDirectory(prefix="s10-systemui-") as tmp_dir:
        tmp = Path(tmp_dir)
        patched_dexes: dict[str, bytes] = {}

        with zipfile.ZipFile(target) as src_archive:
            if src_archive.testzip() is not None:
                raise RuntimeError(f"Corrupt SystemUI archive: {target}")
            dex_to_owners = _locate_target_dex_entries(src_archive)

            for dex_name in sorted(dex_to_owners):
                orig_dex_bytes = src_archive.read(dex_name)
                dex_file = tmp / dex_name
                dex_file.write_bytes(orig_dex_bytes)
                smali_dir = tmp / f"smali_{dex_name}"
                subprocess.run(
                    [BAKSMALI_BIN, "d", "--debug-info", "false", "-l", "-j", "8", "-o", str(smali_dir), str(dex_file)],
                    check=True,
                    capture_output=True,
                )

                dex_modified = False
                for owner in dex_to_owners[dex_name]:
                    smali_file = smali_dir / (owner[1:-1] + ".smali")
                    if not smali_file.is_file():
                        raise RuntimeError(f"Missing disassembled target file: {smali_file}")
                    source_text = smali_file.read_text()
                    patcher = PATCHERS[owner]
                    patched_once = patcher(source_text)
                    if patcher(patched_once) != patched_once:
                        raise AssertionError(f"Patcher is not idempotent for {owner}")
                    if patched_once != source_text:
                        smali_file.write_text(patched_once)
                        dex_modified = True

                if dex_modified:
                    out_dex = tmp / f"patched_{dex_name}"
                    subprocess.run(
                        [SMALI_BIN, "a", "-a", "35", "-j", "8", "-o", str(out_dex), str(smali_dir)],
                        check=True,
                        capture_output=True,
                    )
                    rebuilt = out_dex.read_bytes()
                    if set(dex_classes(rebuilt)) != set(dex_classes(orig_dex_bytes)):
                        raise ValueError(f"SystemUI class inventory changed unexpectedly in {dex_name}")
                    patched_dexes[dex_name] = rebuilt

        already_configured = not patched_dexes
        if patched_dexes:
            raw_apk = tmp / "raw.apk"
            aligned_apk = tmp / "aligned.apk"
            with zipfile.ZipFile(target) as src_archive, zipfile.ZipFile(raw_apk, "w") as dst_archive:
                dst_archive.comment = src_archive.comment
                for item in src_archive.infolist():
                    payload = patched_dexes.get(item.filename)
                    if payload is None:
                        payload = src_archive.read(item.filename)
                    dst_archive.writestr(copy.copy(item), payload)

            subprocess.run([str(zipalign), "-f", "-p", "4", str(raw_apk), str(aligned_apk)], check=True, capture_output=True)
            retain_oem_certificate(target, aligned_apk)
            subprocess.run([str(zipalign), "-c", "4", str(aligned_apk)], check=True, capture_output=True)

            if signing_block(aligned_apk.read_bytes()) != original_sig:
                raise ValueError("OEM signing block was not preserved for SystemUI.apk")

            with zipfile.ZipFile(target) as src_archive, zipfile.ZipFile(aligned_apk) as out_archive:
                if set(src_archive.namelist()) != set(out_archive.namelist()):
                    raise ValueError("SystemUI archive entry inventory changed unexpectedly")
                for name in src_archive.namelist():
                    if name not in patched_dexes and out_archive.read(name) != src_archive.read(name):
                        raise ValueError(f"Unrelated SystemUI archive entry changed: {name}")

            replace_file(target, aligned_apk.read_bytes(), target)

    return {
        "files": {SYSTEMUI_RELATIVE: digest(target)},
        "original_sha256": original_sha256,
        "patched_sha256": digest(target),
        "changed": not already_configured,
        "already_configured": already_configured,
        "oem_certificate_retained": bool(original_sig),
        "patched_dex_entries": sorted(patched_dexes),
        "patched_classes": sorted(TARGET_OWNERS),
        "fixes": {
            "mobile_data_qs_tile": "telephonyManager initialized in <init>, lazy getter in handleClick, ToggleClick wired",
            "notification_panel_blur": {
                "massive_radius_px": 135.0,
                "default_radius_px": 96.0,
                "window_blur_step_px": 4,
                "window_blur_dedup": True,
            },
            "notification_shade_depth": "zeroes shade wallpaper zoom-out and skips redundant per-frame backgroundBlurRadius WindowManager apply() IPC",
            "lockscreen_wallpaper_crop": "ImageEngine ensures portrait SurfaceHolder size when non-scrolling square surface is received",
            "screenshot_systemui_exclusions": "ScreenCaptureHelper.getExcludeSystemUIRect reads immutable displayWidth/displayHeight",
            "screen_recorder_qs_tile": "CustomTile.applyTileState keeps the legacy SmartCapture ScreenRecorder tile clickable instead of STATE_UNAVAILABLE",
            "extra_dim_qs_tile": "ReduceBrightColorsTile.isAvailable drops the beyond/d1/d2 device and protected_contents gates (s10_extra_dim)",
        },
        "dressroom_checked_no_patch_needed": True,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--checkout",
        type=Path,
        default=Path(__file__).resolve().parent.parent,
        help="Path to the oneui9-s10-port checkout",
    )
    parser.add_argument("--system", type=Path, required=True, help="Path to staged system tree directory")
    parser.add_argument("--vendor", type=Path, default=None, help="Optional path to staged vendor tree directory")
    args = parser.parse_args()
    result = configure(args.checkout, args.system, args.vendor)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
