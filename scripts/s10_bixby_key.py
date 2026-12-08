# SPDX-License-Identifier: GPL-3.0-or-later
"""Adapt the S10 hardware assistant key and default touch amplitude."""

from s10_face_unlock import SERVICES_REL, _write
from s10_services_display_frp import _find_method, _patch_archive_dexes, _replace_once


OWNER = "Lcom/android/server/policy/PhoneWindowManager;"
SIGNATURE = "launchAssistAction(IILjava/lang/String;IJ)V"
HOOK = "    :cond_d\n    new-instance v0, Landroid/os/Bundle;"
FALLBACK = "s10OpenAssistantSettings(I)Z"
CALL = f"""    :cond_d
    invoke-direct {{p0, p1}}, {OWNER}->{FALLBACK}
    move-result v0
    if-nez v0, :goto_5f
    new-instance v0, Landroid/os/Bundle;"""

METHOD = f"""
.method private {FALLBACK}
    .locals 4

    invoke-static {{p1}}, Landroid/view/InputDevice;->getDevice(I)Landroid/view/InputDevice;
    move-result-object v0
    if-eqz v0, :unchanged
    invoke-virtual {{v0}}, Landroid/view/InputDevice;->getName()Ljava/lang/String;
    move-result-object v0
    const-string v1, "gpio_keys"
    invoke-virtual {{v1, v0}}, Ljava/lang/String;->equals(Ljava/lang/Object;)Z
    move-result v0
    if-eqz v0, :unchanged

    invoke-virtual {{p0}}, {OWNER}->keyguardOn()Z
    move-result v0
    if-nez v0, :unchanged

    iget-object v0, p0, {OWNER}->mContext:Landroid/content/Context;
    new-instance v1, Lcom/android/internal/app/AssistUtils;
    invoke-direct {{v1, v0}}, Lcom/android/internal/app/AssistUtils;-><init>(Landroid/content/Context;)V
    iget v2, p0, {OWNER}->mCurrentUserId:I
    invoke-virtual {{v1, v2}}, Lcom/android/internal/app/AssistUtils;->getAssistComponentForUser(I)Landroid/content/ComponentName;
    move-result-object v1
    if-nez v1, :unchanged

    new-instance v1, Landroid/content/Intent;
    const-string v2, "android.settings.VOICE_INPUT_SETTINGS"
    invoke-direct {{v1, v2}}, Landroid/content/Intent;-><init>(Ljava/lang/String;)V
    const/high16 v2, 0x10000000
    invoke-virtual {{v1, v2}}, Landroid/content/Intent;->addFlags(I)Landroid/content/Intent;
    const/4 v2, 0x0
    sget-object v3, Landroid/os/UserHandle;->CURRENT:Landroid/os/UserHandle;
    invoke-virtual {{p0, v1, v2, v3}}, {OWNER}->startActivityAsUser(Landroid/content/Intent;ILandroid/os/UserHandle;)V
    const/4 v0, 0x1
    return v0

    :unchanged
    const/4 v0, 0x0
    return v0
.end method
"""


def patch_policy(text):
    assist = _find_method(text, SIGNATURE)
    if FALLBACK in text:
        fallback = _find_method(text, FALLBACK).group()
        if (assist.group().count(f"{OWNER}->{FALLBACK}") == 1
                and '"gpio_keys"' in fallback and '"android.settings.VOICE_INPUT_SETTINGS"' in fallback
                and "->keyguardOn()Z" in fallback and "->getAssistComponentForUser(I)" in fallback):
            return text, False
        raise ValueError("Unexpected existing S10 assistant chooser hook")
    start, end = assist.span()
    method = _replace_once(text[start:end], HOOK, CALL, SIGNATURE)
    return text[:start] + method + text[end:] + METHOD, True


VIBRATOR_OWNER = "Lcom/android/server/vibrator/SetAmplitudeVibratorStep;"
AMPLITUDE_DESCRIPTOR = "startVibrating(JF)J"
AMPLITUDE_METHOD = "s10ResolveTouchAmplitude(F)F"
CHANGE_AMPLITUDE = "    invoke-virtual {p0, p3}, Lcom/android/server/vibrator/AbstractVibratorStep;->changeAmplitude(F)V"

RESOLVE_TOUCH_AMPLITUDE = f"""
.method private {AMPLITUDE_METHOD}
    .locals 4

    const/high16 v0, -0x40800000    # -1.0f, platform default amplitude
    cmpl-float v0, p1, v0
    if-nez v0, :unchanged

    iget-object v0, p0, Lcom/android/server/vibrator/Step;->conductor:Lcom/android/server/vibrator/VibrationStepConductor;
    iget-object v0, v0, Lcom/android/server/vibrator/VibrationStepConductor;->mVibration:Lcom/android/server/vibrator/HalVibration;
    iget-object v1, v0, Lcom/android/server/vibrator/Vibration;->callerInfo:Lcom/android/server/vibrator/VibrationSession$CallerInfo;
    iget-object v1, v1, Lcom/android/server/vibrator/VibrationSession$CallerInfo;->attrs:Landroid/os/VibrationAttributes;
    invoke-virtual {{v1}}, Landroid/os/VibrationAttributes;->getUsage()I
    move-result v1
    const/16 v2, 0x12    # USAGE_TOUCH
    if-ne v1, v2, :unchanged

    # Apply the existing intensity and adaptive scales to the default pulse.
    iget v1, v0, Lcom/android/server/vibrator/HalVibration;->mScaleFactor:F
    iget v2, v0, Lcom/android/server/vibrator/HalVibration;->mAdaptiveScale:F
    mul-float/2addr v1, v2
    const v2, 0x3f266666    # 0.65f baseline so medium is below full drive
    mul-float/2addr v1, v2
    const/high16 v3, 0x3f800000    # strongest supported amplitude
    invoke-static {{v1, v3}}, Ljava/lang/Math;->min(FF)F
    move-result v1
    return v1

    :unchanged
    return p1
.end method
"""


def patch_touch_amplitude(text):
    start_method = _find_method(text, AMPLITUDE_DESCRIPTOR)
    body = start_method.group()
    if AMPLITUDE_METHOD in text:
        _find_method(text, AMPLITUDE_METHOD)
        if body.count(f"{VIBRATOR_OWNER}->{AMPLITUDE_METHOD}") == 1:
            return text, False
        raise ValueError("Unexpected S10 touch amplitude hook")
    before_change = (f"    invoke-direct {{p0, p3}}, {VIBRATOR_OWNER}->{AMPLITUDE_METHOD}\n"
                     f"    move-result p3\n\n{CHANGE_AMPLITUDE}")
    body = _replace_once(body, CHANGE_AMPLITUDE, before_change, AMPLITUDE_DESCRIPTOR)
    start, end = start_method.span()
    return text[:start] + body + text[end:] + RESOLVE_TOUCH_AMPLITUDE, True


def configure(system):
    """Apply after the other services.jar compatibility changes."""
    from pathlib import Path
    import shutil
    import tempfile

    system = Path(system)
    target = system / SERVICES_REL
    with tempfile.TemporaryDirectory(prefix="s10-bixby-key-") as tmp:
        staged = Path(tmp) / target.name
        shutil.copyfile(target, staged)
        report = _patch_archive_dexes(staged, {OWNER: (patch_policy,), VIBRATOR_OWNER: (patch_touch_amplitude,)},
                                      verify_ce_preserved=True)
        _write(target, staged.read_bytes(), system, target)
    return report