#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Fix R37 r8 power-button side-key system_server crash and UPSM/Maximum Battery Saver reboot loop."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from s10_models import MODELS, digest
from s10_services_display_frp import (
    SERVICES_REL,
    SMARTMANAGER_REL,
    ZIPALIGN_REL,
    _assert_safe_file,
    _atomic_replace,
    _check_class_header,
    _find_method,
    _patch_archive_dexes,
    _replace_once,
    resolve_vendor_dir,
)

FRAMEWORK_REL = "framework/framework.jar"
FLOATING_FEATURE_REL = "etc/floating_feature.xml"
DISPLAY_DEFAULTS_SH_REL = "etc/s10-display-defaults.sh"
DISPLAY_DEFAULTS_RC_REL = "etc/init/s10-display-defaults.rc"

OWNER_BIXBY = "Lcom/android/server/policy/BixbyService;"
OWNER_PWM = "Lcom/android/server/policy/PhoneWindowManager;"
OWNER_KCIM = "Lcom/android/server/policy/KeyCustomizationInfoManager;"
OWNER_EMERGENCY = "Lcom/samsung/android/emergencymode/SemEmergencyManager;"
OWNER_SM_UTILS = "Lsg/c;"
OWNER_SM_LAUNCHER = "Llg/b;"

SIDEKEY_MARKER = "# s10_sidekey_migration_r8"
SM_UPSM_MARKER = "invoke-static {}, Ltd/a;->a()Z"
SM_LAUNCHER_MARKER = ":cond_s10_b_skip"

FLOATING_FALSE_TAGS = (
    "SEC_FLOATING_FEATURE_BIXBY_SUPPORT_LONG_KEY_SERVICE",
    "SEC_FLOATING_FEATURE_COMMON_SUPPORT_ULTRA_POWER_SAVING",
)

BIXBY_PKG_HELPER_MARKER = "s10IsPackageInstalled(Landroid/content/Context;Ljava/lang/String;)Z"
BIXBY_AGENT_HELPER_MARKER = "s10IsBixbyAgentInstalled(Landroid/content/Context;)Z"
EMERGENCY_PKG_HELPER_MARKER = "s10IsPackageInstalled(Landroid/content/Context;Ljava/lang/String;)Z"

BIXBY_HELPERS = """
.method public static s10IsPackageInstalled(Landroid/content/Context;Ljava/lang/String;)Z
    .registers 4

    const/4 v0, 0x0

    if-eqz p0, :cond_ret

    invoke-static {p1}, Landroid/text/TextUtils;->isEmpty(Ljava/lang/CharSequence;)Z

    move-result v1

    if-nez v1, :cond_ret

    :try_start_0
    invoke-virtual {p0}, Landroid/content/Context;->getPackageManager()Landroid/content/pm/PackageManager;

    move-result-object v1

    if-eqz v1, :cond_ret

    invoke-virtual {v1, p1, v0}, Landroid/content/pm/PackageManager;->getApplicationInfo(Ljava/lang/String;I)Landroid/content/pm/ApplicationInfo;
    :try_end_0
    .catch Ljava/lang/Exception; {:try_start_0 .. :try_end_0} :catch_0

    const/4 v0, 0x1

    :catch_0
    :cond_ret
    return v0
.end method

.method public static s10IsBixbyAgentInstalled(Landroid/content/Context;)Z
    .registers 2

    const-string v0, "com.samsung.android.bixby.agent"

    invoke-static {p0, v0}, Lcom/android/server/policy/BixbyService;->s10IsPackageInstalled(Landroid/content/Context;Ljava/lang/String;)Z

    move-result p0

    return p0
.end method
"""

EMERGENCY_PKG_HELPER = """
.method private static s10IsPackageInstalled(Landroid/content/Context;Ljava/lang/String;)Z
    .registers 4

    const/4 v0, 0x0

    if-eqz p0, :cond_ret

    invoke-static {p1}, Landroid/text/TextUtils;->isEmpty(Ljava/lang/CharSequence;)Z

    move-result v1

    if-nez v1, :cond_ret

    :try_start_0
    invoke-virtual {p0}, Landroid/content/Context;->getPackageManager()Landroid/content/pm/PackageManager;

    move-result-object v1

    if-eqz v1, :cond_ret

    invoke-virtual {v1, p1, v0}, Landroid/content/pm/PackageManager;->getApplicationInfo(Ljava/lang/String;I)Landroid/content/pm/ApplicationInfo;
    :try_end_0
    .catch Ljava/lang/Exception; {:try_start_0 .. :try_end_0} :catch_0

    const/4 v0, 0x1

    :catch_0
    :cond_ret
    return v0
.end method
"""

SIDEKEY_MIGRATION_BLOCK = """# s10_sidekey_migration_r8: migrate dirty-upgraded missing-Bixby wakeBixby -> power menu once.
directory=/data/local/tmp/s10-display-defaults
sidekey_marker="$directory/sidekey-fix-r8"
if [ "$(getprop persist.sys.yurom.sidekey_fix_r8)" != 1 ] && [ ! -f "$sidekey_marker" ]; then
    lp_type="$(settings --user 0 get global function_key_config_longpress_type || true)"
    lp_item="$(settings --user 0 get global function_key_config_longpress_selected_item || true)"
    pblp="$(settings --user 0 get global power_button_long_press || true)"
    migrate_sidekey=0
    case "$lp_type" in ""|null|0) migrate_sidekey=1 ;; esac
    case "$lp_item" in ""|null|*bixby*) migrate_sidekey=1 ;; esac
    case "$pblp" in ""|null) migrate_sidekey=1 ;; esac
    if [ "$migrate_sidekey" = 1 ]; then
        settings --user 0 put global function_key_config_longpress_type 1
        settings --user 0 put global function_key_config_longpress_selected_item long_press_power_off
        settings --user 0 put global power_button_long_press 1
    fi
    if mkdir -p "$directory" 2>/dev/null; then
        chmod 700 "$directory" 2>/dev/null || true
        printf '%s\\n' 'sidekey-fix-r8' > "$sidekey_marker" 2>/dev/null || true
        chmod 600 "$sidekey_marker" 2>/dev/null || true
    fi
    setprop persist.sys.yurom.sidekey_fix_r8 1 2>/dev/null || true
fi
"""


def _has_apk_signing_block(path: Path) -> bool:
    """Return True if ZIP central directory is immediately preceded by an APK Signing Block v2/v3."""
    size = path.stat().st_size
    if size < 22:
        return False
    tail_len = min(size, 65557)
    with path.open("rb") as f:
        f.seek(size - tail_len)
        tail = f.read(tail_len)
        eocd_idx = tail.rfind(b"PK\x05\x06")
        if eocd_idx < 0 or eocd_idx + 22 > len(tail):
            return False
        cd_offset = struct.unpack_from("<I", tail, eocd_idx + 16)[0]
        if cd_offset < 16 or cd_offset > size:
            return False
        f.seek(cd_offset - 16)
        return f.read(16) == b"APK Sig Block 42"


def patch_floating_feature_xml(text: str) -> tuple[str, bool]:
    """Set Bixby side-key and Ultra Power Saving floating feature flags to FALSE."""
    updated = text
    for tag in FLOATING_FALSE_TAGS:
        pattern = re.compile(rf"(<{re.escape(tag)}>)(.*?)(</{re.escape(tag)}>)")
        matches = list(pattern.finditer(updated))
        if len(matches) != 1:
            raise ValueError(f"Expected exactly 1 floating_feature tag {tag}, found {len(matches)}")
        current = matches[0].group(2).strip()
        if current != "FALSE":
            updated = pattern.sub(rf"\g<1>FALSE\g<3>", updated, count=1)
    return updated, updated != text


def patch_display_defaults_sh(text: str) -> tuple[str, bool]:
    """Insert one-time R8 dirty-upgrade side-key migration before applied-v2 exit guard."""
    if SIDEKEY_MARKER in text:
        required = (
            "persist.sys.yurom.sidekey_fix_r8",
            "function_key_config_longpress_type 1",
            "function_key_config_longpress_selected_item long_press_power_off",
            "power_button_long_press 1",
        )
        if all(item in text for item in required):
            return text, False
        raise ValueError("Unexpected existing R8 side-key migration block in s10-display-defaults.sh")
    anchor = 'directory=/data/local/tmp/s10-display-defaults\nmarker="$directory/applied-v2"'
    return _replace_once(text, anchor, SIDEKEY_MIGRATION_BLOCK + anchor, "s10-display-defaults anchor"), True


def patch_display_defaults_rc(text: str) -> tuple[str, bool]:
    """Ensure s10-display-defaults.rc includes supplementary group shell to write /data/local/tmp."""
    if "    group root shell\n" in text:
        return text, False
    updated = _replace_once(
        text,
        "    user root\n    group root\n",
        "    user root\n    group root shell\n",
        "s10-display-defaults.rc group root shell",
    )
    return updated, True


def patch_bixby_service_smali(text: str) -> tuple[str, bool]:
    """Guard BixbyService.startService against null onboarding component and missing Bixby package."""
    _check_class_header(text, OWNER_BIXBY)
    changed = False

    if BIXBY_PKG_HELPER_MARKER not in text or BIXBY_AGENT_HELPER_MARKER not in text:
        if BIXBY_PKG_HELPER_MARKER in text or BIXBY_AGENT_HELPER_MARKER in text:
            raise ValueError("Partial BixbyService helper methods present")
        text = text.rstrip() + "\n" + BIXBY_HELPERS.lstrip("\n")
        changed = True

    method = _find_method(text, "startService(Lcom/android/server/policy/BixbyService$Params;)V")
    body = method.group(0)
    has_onboarding_guard = bool(
        re.search(
            r"mOnboardingComponentName:Landroid/content/ComponentName;\s+if-eqz v2, :cond_",
            body,
        )
    )
    has_pkg_guard = f"{OWNER_BIXBY}->{BIXBY_PKG_HELPER_MARKER}" in body and "bixbyPackageNotInstalled" in body
    has_widened_catch = ".catch Ljava/lang/Exception; {:try_start_" in body and "Landroid/os/RemoteException;" not in body
    if has_onboarding_guard and has_pkg_guard and has_widened_catch:
        return text, changed

    updated_body = body

    old_onboarding = (
        "    :cond_1d\n"
        "    iget-object v2, p0, Lcom/android/server/policy/BixbyService;->mDefaultComponentName:Landroid/content/ComponentName;\n\n"
        "    if-eqz v2, :cond_1b\n\n"
        "    iget-object v2, p0, Lcom/android/server/policy/BixbyService;->mOnboardingComponentName:Landroid/content/ComponentName;\n\n"
        "    invoke-virtual {v2}, Landroid/content/ComponentName;->getPackageName()Ljava/lang/String;"
    )
    new_onboarding = (
        "    :cond_1d\n"
        "    iget-object v2, p0, Lcom/android/server/policy/BixbyService;->mDefaultComponentName:Landroid/content/ComponentName;\n\n"
        "    if-eqz v2, :cond_1b\n\n"
        "    iget-object v2, p0, Lcom/android/server/policy/BixbyService;->mOnboardingComponentName:Landroid/content/ComponentName;\n\n"
        "    if-eqz v2, :cond_1b\n\n"
        "    invoke-virtual {v2}, Landroid/content/ComponentName;->getPackageName()Ljava/lang/String;"
    )
    if not has_onboarding_guard:
        updated_body = _replace_once(updated_body, old_onboarding, new_onboarding, "BixbyService onboarding guard")

    old_catch = ".catch Landroid/os/RemoteException; {:try_start_33 .. :try_end_3b} :catch_42"
    new_catch = ".catch Ljava/lang/Exception; {:try_start_33 .. :try_end_3b} :catch_42"
    if not has_widened_catch:
        updated_body = _replace_once(updated_body, old_catch, new_catch, "BixbyService getApplicationEnabledSetting catch")

    old_pkg_check = (
        "    :cond_97\n"
        "    iget-object v3, p0, Lcom/android/server/policy/BixbyService;->mDefaultComponentName:Landroid/content/ComponentName;\n\n"
        "    if-nez v3, :cond_9f\n\n"
        '    const-string/jumbo v4, "bixbyComponentName is null"\n\n'
        "    goto :goto_de"
    )
    new_pkg_check = (
        "    :cond_97\n"
        "    iget-object v3, p0, Lcom/android/server/policy/BixbyService;->mDefaultComponentName:Landroid/content/ComponentName;\n\n"
        "    if-nez v3, :cond_s10_check_pkg\n\n"
        '    const-string/jumbo v4, "bixbyComponentName is null"\n\n'
        "    goto :goto_de\n\n"
        "    :cond_s10_check_pkg\n"
        "    iget-object v5, p0, Lcom/android/server/policy/BixbyService;->mContext:Landroid/content/Context;\n\n"
        "    invoke-virtual {v3}, Landroid/content/ComponentName;->getPackageName()Ljava/lang/String;\n\n"
        "    move-result-object v3\n\n"
        "    invoke-static {v5, v3}, Lcom/android/server/policy/BixbyService;->s10IsPackageInstalled(Landroid/content/Context;Ljava/lang/String;)Z\n\n"
        "    move-result v3\n\n"
        "    if-nez v3, :cond_9f\n\n"
        '    const-string/jumbo v4, "bixbyPackageNotInstalled"\n\n'
        "    goto :goto_de"
    )
    if not has_pkg_guard:
        updated_body = _replace_once(updated_body, old_pkg_check, new_pkg_check, "BixbyService installed-package guard")

    if updated_body != body:
        text = text[: method.start()] + updated_body + text[method.end() :]
        changed = True
    return text, changed


def patch_phone_window_manager_smali(text: str) -> tuple[str, bool]:
    """Fall back to GlobalActions power menu when Bixby is unsupported or uninstalled."""
    _check_class_header(text, OWNER_PWM)
    method = _find_method(text, "acOriginal$powerLongPress(JLandroid/view/KeyEvent;)V")
    body = method.group(0)
    if (
        f"{OWNER_BIXBY}->{BIXBY_AGENT_HELPER_MARKER}" in body
        and re.search(
            r'const-string v1, "Bixby feature is not supported\."\s+'
            r"invoke-static \{v15, v1\}, Landroid/util/Log;->d\(Ljava/lang/String;Ljava/lang/String;\)I\s+"
            r"(?::[A-Za-z0-9_]+\s+)?const/4 v2, 0x1\s+goto(?:/16)? :goto_",
            body,
        )
    ):
        return text, False
    updated_body = body

    old_branch = (
        "    :pswitch_19b\n"
        "    if-eqz v10, :cond_1e5\n\n"
        "    invoke-virtual {v9, v12, v7}, Lcom/android/server/policy/PhoneWindowManagerExt;->openDictationIfNeeded(IZ)Z"
    )
    new_branch = (
        "    :pswitch_19b\n"
        "    if-eqz v10, :cond_1e5\n\n"
        "    iget-object v2, v9, Lcom/android/server/policy/PhoneWindowManagerExt;->mContext:Landroid/content/Context;\n\n"
        "    invoke-static {v2}, Lcom/android/server/policy/BixbyService;->s10IsBixbyAgentInstalled(Landroid/content/Context;)Z\n\n"
        "    move-result v2\n\n"
        "    if-eqz v2, :cond_1e5\n\n"
        "    invoke-virtual {v9, v12, v7}, Lcom/android/server/policy/PhoneWindowManagerExt;->openDictationIfNeeded(IZ)Z"
    )
    if f"{OWNER_BIXBY}->{BIXBY_AGENT_HELPER_MARKER}" not in updated_body:
        updated_body = _replace_once(updated_body, old_branch, new_branch, "PhoneWindowManager powerLongPress Bixby branch")

    old_fallback = (
        "    :cond_1e5\n"
        "    invoke-static {}, Lcom/android/server/policy/KeyCustomizationConstants;->isSafeDebugInput()Z\n\n"
        "    move-result v1\n\n"
        "    if-eqz v1, :cond_1fa\n\n"
        '    const-string v1, "Bixby feature is not supported."\n\n'
        "    invoke-static {v15, v1}, Landroid/util/Log;->d(Ljava/lang/String;Ljava/lang/String;)I\n\n"
        "    goto :goto_1fa"
    )
    new_fallback = (
        "    :cond_1e5\n"
        "    invoke-static {}, Lcom/android/server/policy/KeyCustomizationConstants;->isSafeDebugInput()Z\n\n"
        "    move-result v1\n\n"
        "    if-eqz v1, :cond_s10_fallback\n\n"
        '    const-string v1, "Bixby feature is not supported."\n\n'
        "    invoke-static {v15, v1}, Landroid/util/Log;->d(Ljava/lang/String;Ljava/lang/String;)I\n\n"
        "    :cond_s10_fallback\n"
        "    const/4 v2, 0x1\n\n"
        "    goto/16 :goto_209"
    )
    updated_body = _replace_once(updated_body, old_fallback, new_fallback, "PhoneWindowManager powerLongPress GlobalActions fallback")

    if updated_body == body:
        return text, False
    return text[: method.start()] + updated_body + text[method.end() :], True


def patch_key_customization_info_manager_smali(text: str) -> tuple[str, bool]:
    """Default side-key long-press to globalAction and remap wakeBixby -> globalAction when Bixby is absent."""
    _check_class_header(text, OWNER_KCIM)
    changed = False

    get_method = _find_method(
        text,
        "getSideKeyLongInfoFromGlobalSetting()Lcom/samsung/android/view/SemWindowManager$KeyCustomizationInfo;",
    )
    get_body = get_method.group(0)
    updated_get = get_body
    get_patched = (
        f"{OWNER_BIXBY}->{BIXBY_AGENT_HELPER_MARKER}" in get_body
        and "const/4 v3, 0x1" in get_body
        and "move v3, v1" not in get_body
    )

    old_ctx_default = (
        "    iget-object p0, p0, Lcom/android/server/policy/KeyCustomizationInfoManager;->mContext:Landroid/content/Context;\n\n"
        "    invoke-virtual {p0}, Landroid/content/Context;->getContentResolver()Landroid/content/ContentResolver;\n\n"
        "    move-result-object p0\n\n"
        "    sget-boolean v0, Lcom/samsung/android/rune/InputRune;->PWM_SIDE_KEY_DIGITAL_ASSISTANT:Z\n\n"
        "    const/4 v1, 0x0\n\n"
        "    const/4 v2, 0x2\n\n"
        "    if-eqz v0, :cond_e\n\n"
        "    move v3, v2\n\n"
        "    goto :goto_f\n\n"
        "    :cond_e\n"
        "    move v3, v1"
    )
    new_ctx_default = (
        "    iget-object v5, p0, Lcom/android/server/policy/KeyCustomizationInfoManager;->mContext:Landroid/content/Context;\n\n"
        "    invoke-virtual {v5}, Landroid/content/Context;->getContentResolver()Landroid/content/ContentResolver;\n\n"
        "    move-result-object p0\n\n"
        "    sget-boolean v0, Lcom/samsung/android/rune/InputRune;->PWM_SIDE_KEY_DIGITAL_ASSISTANT:Z\n\n"
        "    const/4 v1, 0x0\n\n"
        "    const/4 v2, 0x2\n\n"
        "    if-eqz v0, :cond_e\n\n"
        "    move v3, v2\n\n"
        "    goto :goto_f\n\n"
        "    :cond_e\n"
        "    const/4 v3, 0x1"
    )
    if not get_patched:
        updated_get = _replace_once(updated_get, old_ctx_default, new_ctx_default, "getSideKeyLongInfo default type=1")

    old_wake_branch = (
        "    :cond_2d\n"
        "    if-nez p0, :cond_37\n\n"
        '    const-string/jumbo p0, "wakeBixby/wakeBixby"\n\n'
        "    invoke-static {p0}, Landroid/content/ComponentName;->unflattenFromString(Ljava/lang/String;)Landroid/content/ComponentName;\n\n"
        "    move-result-object p0\n\n"
        "    goto :goto_2b"
    )
    new_wake_branch = (
        "    :cond_2d\n"
        "    if-nez p0, :cond_37\n\n"
        "    invoke-static {v5}, Lcom/android/server/policy/BixbyService;->s10IsBixbyAgentInstalled(Landroid/content/Context;)Z\n\n"
        "    move-result p0\n\n"
        "    if-eqz p0, :cond_s10_global\n\n"
        '    const-string/jumbo p0, "wakeBixby/wakeBixby"\n\n'
        "    invoke-static {p0}, Landroid/content/ComponentName;->unflattenFromString(Ljava/lang/String;)Landroid/content/ComponentName;\n\n"
        "    move-result-object p0\n\n"
        "    goto :goto_2b\n\n"
        "    :cond_s10_global\n"
        '    const-string/jumbo p0, "globalAction/globalAction"\n\n'
        "    invoke-static {p0}, Landroid/content/ComponentName;->unflattenFromString(Ljava/lang/String;)Landroid/content/ComponentName;\n\n"
        "    move-result-object p0\n\n"
        "    move v9, v1\n\n"
        "    goto :goto_45"
    )
    if not get_patched:
        updated_get = _replace_once(updated_get, old_wake_branch, new_wake_branch, "getSideKeyLongInfo missing-Bixby remap")

    if updated_get != get_body:
        text = text[: get_method.start()] + updated_get + text[get_method.end() :]
        changed = True

    upd_method = _find_method(text, "updateGlobalSettingsIfNeeded()Z")
    upd_body = upd_method.group(0)
    updated_upd = upd_body
    upd_patched = (
        f"{OWNER_BIXBY}->{BIXBY_AGENT_HELPER_MARKER}" in upd_body
        and "const/4 v2, 0x1" in upd_body
        and "move v2, v4" not in upd_body
    )

    old_upd_default = (
        "    if-eqz v2, :cond_e\n\n"
        "    move v2, v3\n\n"
        "    goto :goto_f\n\n"
        "    :cond_e\n"
        "    move v2, v4"
    )
    new_upd_default = (
        "    if-eqz v2, :cond_e\n\n"
        "    move v2, v3\n\n"
        "    goto :goto_f\n\n"
        "    :cond_e\n"
        "    const/4 v2, 0x1"
    )
    if not upd_patched:
        updated_upd = _replace_once(updated_upd, old_upd_default, new_upd_default, "updateGlobalSettingsIfNeeded default type=1")

    old_upd_wake = (
        "    :cond_5d\n"
        '    const-string/jumbo v3, "wakeBixby/wakeBixby"\n\n'
        "    invoke-virtual {v3, v9}, Ljava/lang/String;->equals(Ljava/lang/Object;)Z\n\n"
        "    move-result v3\n\n"
        "    if-eqz v3, :cond_69\n\n"
        "    if-nez v1, :cond_69\n\n"
        "    goto :goto_5c"
    )
    new_upd_wake = (
        "    :cond_5d\n"
        '    const-string/jumbo v3, "wakeBixby/wakeBixby"\n\n'
        "    invoke-virtual {v3, v9}, Ljava/lang/String;->equals(Ljava/lang/Object;)Z\n\n"
        "    move-result v3\n\n"
        "    if-eqz v3, :cond_69\n\n"
        "    if-nez v1, :cond_69\n\n"
        "    iget-object v3, p0, Lcom/android/server/policy/KeyCustomizationInfoManager;->mContext:Landroid/content/Context;\n\n"
        "    invoke-static {v3}, Lcom/android/server/policy/BixbyService;->s10IsBixbyAgentInstalled(Landroid/content/Context;)Z\n\n"
        "    move-result v3\n\n"
        "    if-eqz v3, :cond_69\n\n"
        "    goto :goto_5c"
    )
    if not upd_patched:
        updated_upd = _replace_once(updated_upd, old_upd_wake, new_upd_wake, "updateGlobalSettingsIfNeeded wakeBixby validation")

    if updated_upd != upd_body:
        text = text[: upd_method.start()] + updated_upd + text[upd_method.end() :]
        changed = True

    return text, changed


def patch_sem_emergency_manager_smali(text: str) -> tuple[str, bool]:
    """Guard SemEmergencyManager service/launcher calls when emergency packages are absent."""
    _check_class_header(text, OWNER_EMERGENCY)
    changed = False

    if EMERGENCY_PKG_HELPER_MARKER not in text:
        text = text.rstrip() + "\n" + EMERGENCY_PKG_HELPER.lstrip("\n")
        changed = True

    start_method = _find_method(text, "startService(Ljava/lang/String;ZIZLandroid/content/Intent;)V")
    start_body = start_method.group(0)
    if f"{OWNER_EMERGENCY}->{EMERGENCY_PKG_HELPER_MARKER}" not in start_body:
        old_start = (
            "    :try_start_6\n"
            "    new-instance v2, Landroid/content/Intent;"
        )
        new_start = (
            "    :try_start_6\n"
            "    iget-object v2, p0, Lcom/samsung/android/emergencymode/SemEmergencyManager;->mContext:Landroid/content/Context;\n\n"
            '    const-string v3, "com.sec.android.emergencymode.service"\n\n'
            "    invoke-static {v2, v3}, Lcom/samsung/android/emergencymode/SemEmergencyManager;->s10IsPackageInstalled(Landroid/content/Context;Ljava/lang/String;)Z\n\n"
            "    move-result v2\n\n"
            "    if-nez v2, :cond_s10_svc_ok\n\n"
            "    goto :goto_85\n\n"
            "    :cond_s10_svc_ok\n"
            "    new-instance v2, Landroid/content/Intent;"
        )
        updated_start = _replace_once(start_body, old_start, new_start, "SemEmergencyManager.startService package guard")
        text = text[: start_method.start()] + updated_start + text[start_method.end() :]
        changed = True

    turnoff_method = _find_method(text, "turnOffMaxPowerSaving()V")
    turnoff_body = turnoff_method.group(0)
    if f"{OWNER_EMERGENCY}->{EMERGENCY_PKG_HELPER_MARKER}" not in turnoff_body:
        old_turnoff = (
            "    :try_start_0\n"
            "    new-instance v0, Landroid/content/Intent;"
        )
        new_turnoff = (
            "    :try_start_0\n"
            "    iget-object v0, p0, Lcom/samsung/android/emergencymode/SemEmergencyManager;->mContext:Landroid/content/Context;\n\n"
            '    const-string v1, "com.sec.android.emergencylauncher"\n\n'
            "    invoke-static {v0, v1}, Lcom/samsung/android/emergencymode/SemEmergencyManager;->s10IsPackageInstalled(Landroid/content/Context;Ljava/lang/String;)Z\n\n"
            "    move-result v0\n\n"
            "    if-nez v0, :cond_s10_upsm_pkg_ok\n\n"
            "    return-void\n\n"
            "    :cond_s10_upsm_pkg_ok\n"
            "    new-instance v0, Landroid/content/Intent;"
        )
        updated_turnoff = _replace_once(
            turnoff_body, old_turnoff, new_turnoff, "SemEmergencyManager.turnOffMaxPowerSaving package guard"
        )
        text = text[: turnoff_method.start()] + updated_turnoff + text[turnoff_method.end() :]
        changed = True

    return text, changed


def patch_smartmanager_ebs_support_smali(text: str) -> tuple[str, bool]:
    """Require ULTRA_POWER_SAVING floating feature for SmartManager_v5 PowerModeEbs (Lsg/c;->d)."""
    _check_class_header(text, OWNER_SM_UTILS)
    method = _find_method(text, "d(Landroid/content/Context;)Z")
    body = method.group(0)
    if SM_UPSM_MARKER in body:
        return text, False

    anchor = (
        '    const-string v0, "context"\n\n'
        "    invoke-static {p0, v0}, Lkotlin/jvm/internal/l;->e(Ljava/lang/Object;Ljava/lang/String;)V"
    )
    replacement = (
        anchor
        + "\n\n"
        + "    invoke-static {}, Ltd/a;->a()Z\n\n"
        + "    move-result v0\n\n"
        + "    if-nez v0, :cond_s10_upsm_supported\n\n"
        + "    const/4 p0, 0x0\n\n"
        + "    return p0\n\n"
        + "    :cond_s10_upsm_supported"
    )
    updated = _replace_once(body, anchor, replacement, "SmartManager sg/c.d ULTRA_POWER_SAVING gate")
    return text[: method.start()] + updated + text[method.end() :], True


def patch_smartmanager_launcher_service_smali(text: str) -> tuple[str, bool]:
    """Guard SmartManager_v5 Llg/b;->b() against missing com.sec.android.emergencylauncher."""
    _check_class_header(text, OWNER_SM_LAUNCHER)
    method = _find_method(text, "b()V")
    body = method.group(0)
    if "Landroid/content/pm/PackageManager;->resolveService(" in body and ".catch Ljava/lang/Exception;" in body:
        return text, False

    old = (
        "    iget-object p0, p0, Llg/b;->c:Landroid/content/Context;\n\n"
        "    invoke-virtual {p0, v0}, Landroid/content/Context;->startService(Landroid/content/Intent;)Landroid/content/ComponentName;\n\n"
        "    return-void"
    )
    new = (
        "    iget-object p0, p0, Llg/b;->c:Landroid/content/Context;\n\n"
        "    :try_start_s10_b\n"
        "    invoke-virtual {p0}, Landroid/content/Context;->getPackageManager()Landroid/content/pm/PackageManager;\n\n"
        "    move-result-object v1\n\n"
        "    if-eqz v1, :cond_s10_b_skip\n\n"
        "    const/4 v2, 0x0\n\n"
        "    invoke-virtual {v1, v0, v2}, Landroid/content/pm/PackageManager;->resolveService(Landroid/content/Intent;I)Landroid/content/pm/ResolveInfo;\n\n"
        "    move-result-object v1\n\n"
        "    if-eqz v1, :cond_s10_b_skip\n\n"
        "    invoke-virtual {p0, v0}, Landroid/content/Context;->startService(Landroid/content/Intent;)Landroid/content/ComponentName;\n"
        "    :try_end_s10_b\n"
        "    .catch Ljava/lang/Exception; {:try_start_s10_b .. :try_end_s10_b} :catch_s10_b\n\n"
        "    :cond_s10_b_skip\n"
        "    :catch_s10_b\n"
        "    return-void"
    )
    updated = _replace_once(body, old, new, "SmartManager lg/b.b startService guard")
    return text[: method.start()] + updated + text[method.end() :], True


def _validate_target(checkout: Path, system_dir: Path, vendor_dir: Path | None) -> Path | None:
    resolved_vendor = resolve_vendor_dir(system_dir, vendor_dir) if vendor_dir is not None else None
    if resolved_vendor is not None:
        _assert_safe_file(resolved_vendor / "build.prop", resolved_vendor, "vendor/build.prop")
        v_text = (resolved_vendor / "build.prop").read_text(encoding="utf-8", errors="ignore")
        model_match = re.search(r"^ro\.product\.vendor\.model=(.+)$", v_text, re.M)
        if not model_match or model_match.group(1).strip() not in MODELS:
            raise ValueError(f"Unsupported S10 vendor model in {resolved_vendor}")
    for rel in (
        FLOATING_FEATURE_REL,
        DISPLAY_DEFAULTS_SH_REL,
        DISPLAY_DEFAULTS_RC_REL,
        FRAMEWORK_REL,
        SERVICES_REL,
        SMARTMANAGER_REL,
    ):
        _assert_safe_file(system_dir / rel, system_dir, rel)
    if not (checkout / ZIPALIGN_REL).is_file():
        raise FileNotFoundError(f"Missing zipalign binary: {checkout / ZIPALIGN_REL}")
    return resolved_vendor


def configure(checkout: Path, system_dir: Path, vendor_dir: Path | None = None) -> dict:
    """Apply R37 r8 side-key power-menu fixes and UPSM/Maximum Battery Saver guards."""
    checkout = Path(checkout)
    system_dir = Path(system_dir)
    vendor_path = Path(vendor_dir) if vendor_dir is not None else None
    resolved_vendor = _validate_target(checkout, system_dir, vendor_path)
    zipalign_bin = checkout / ZIPALIGN_REL

    ff_path = system_dir / FLOATING_FEATURE_REL
    ff_before = ff_path.read_text(encoding="utf-8")
    ff_after, ff_changed = patch_floating_feature_xml(ff_before)
    if ff_changed:
        _atomic_replace(ff_path, ff_after.encode("utf-8"))

    sh_path = system_dir / DISPLAY_DEFAULTS_SH_REL
    sh_before = sh_path.read_text(encoding="utf-8")
    sh_after, sh_changed = patch_display_defaults_sh(sh_before)
    if sh_changed:
        _atomic_replace(sh_path, sh_after.encode("utf-8"))

    rc_path = system_dir / DISPLAY_DEFAULTS_RC_REL
    rc_before = rc_path.read_text(encoding="utf-8")
    rc_after, rc_changed = patch_display_defaults_rc(rc_before)
    if rc_changed:
        _atomic_replace(rc_path, rc_after.encode("utf-8"))

    svc_path = system_dir / SERVICES_REL
    services_report = _patch_archive_dexes(
        svc_path,
        {
            OWNER_BIXBY: (patch_bixby_service_smali,),
            OWNER_PWM: (patch_phone_window_manager_smali,),
            OWNER_KCIM: (patch_key_customization_info_manager_smali,),
        },
        zipalign_bin=zipalign_bin,
        retain_cert=_has_apk_signing_block(svc_path),
        verify_ce_preserved=True,
    )

    fw_path = system_dir / FRAMEWORK_REL
    framework_report = _patch_archive_dexes(
        fw_path,
        {OWNER_EMERGENCY: (patch_sem_emergency_manager_smali,)},
        zipalign_bin=zipalign_bin,
        retain_cert=_has_apk_signing_block(fw_path),
    )

    sm_path = system_dir / SMARTMANAGER_REL
    smartmanager_report = _patch_archive_dexes(
        sm_path,
        {
            OWNER_SM_UTILS: (patch_smartmanager_ebs_support_smali,),
            OWNER_SM_LAUNCHER: (patch_smartmanager_launcher_service_smali,),
        },
        zipalign_bin=zipalign_bin,
        retain_cert=_has_apk_signing_block(sm_path),
    )

    return {
        "vendor_validated": str(resolved_vendor) if resolved_vendor is not None else None,
        "floating_feature": {"changed": ff_changed, "sha256": digest(ff_path)},
        "display_defaults_sh": {"changed": sh_changed, "sha256": digest(sh_path)},
        "display_defaults_rc": {"changed": rc_changed, "sha256": digest(rc_path)},
        "services_jar": services_report,
        "framework_jar": framework_report,
        "smartmanager_apk": smartmanager_report,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--system", type=Path, required=True)
    parser.add_argument("--vendor", type=Path, default=None)
    args = parser.parse_args(argv)
    print(json.dumps(configure(args.checkout, args.system, args.vendor), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
