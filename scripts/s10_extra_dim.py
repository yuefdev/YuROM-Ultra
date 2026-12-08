#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Enable Android/One UI Extra Dim (ReduceBrightColors) on Exynos S10 without toggling protected_contents."""
from __future__ import annotations

import argparse
import errno
import hashlib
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
from s10_face_unlock import ROOT, READ_ONLY_REL
from s10_modern_camera import replace_file

SEC_SETTINGS_REL = "priv-app/SecSettings/SecSettings.apk"
SYSTEMUI_REL = "system_ext/priv-app/SystemUI/SystemUI.apk"
ZIPALIGN_REL = "out/host-tools/android-sdk-36/build-tools/android-16/zipalign"

OWNER_SEC_ACCESSIBILITY = "Lcom/samsung/android/settings/accessibility/SecAccessibilityUtils;"
METHOD_SEC_ACCESSIBILITY = "isSupportReduceBrightness(Landroid/content/Context;)Z"

OWNER_REDUCE_TILE = "Lcom/android/systemui/qs/tiles/ReduceBrightColorsTile;"
METHOD_REDUCE_TILE = "isAvailable()Z"

EXTRA_DIM_MARKER = "# s10_extra_dim_v1"

_PATCHED_SEC_ACCESSIBILITY = (
    ".method public static isSupportReduceBrightness(Landroid/content/Context;)Z\n"
    "    .locals 4\n\n"
    f"    {EXTRA_DIM_MARKER}\n"
    "    invoke-virtual {p0}, Landroid/content/Context;->getResources()Landroid/content/res/Resources;\n\n"
    "    move-result-object v0\n\n"
    "    invoke-static {}, Landroid/content/res/Resources;->getSystem()Landroid/content/res/Resources;\n\n"
    "    move-result-object v1\n\n"
    '    const-string v2, "config_setColorTransformAccelerated"\n\n'
    '    const-string v3, "bool"\n\n'
    '    const-string p0, "android"\n\n'
    "    invoke-virtual {v1, v2, v3, p0}, Landroid/content/res/Resources;->getIdentifier(Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;)I\n\n"
    "    move-result v1\n\n"
    "    if-lez v1, :cond_false\n\n"
    "    invoke-virtual {v0, v1}, Landroid/content/res/Resources;->getBoolean(I)Z\n\n"
    "    move-result v0\n\n"
    "    if-eqz v0, :cond_false\n\n"
    "    const/4 v0, 0x1\n\n"
    "    return v0\n\n"
    "    :cond_false\n"
    "    const/4 v0, 0x0\n\n"
    "    return v0\n"
    ".end method"
)

_PATCHED_REDUCE_TILE = (
    ".method public final isAvailable()Z\n"
    "    .locals 5\n\n"
    f"    {EXTRA_DIM_MARKER}\n"
    "    iget-boolean v0, p0, Lcom/android/systemui/qs/tiles/ReduceBrightColorsTile;->mIsAvailable:Z\n\n"
    "    const/4 v1, 0x0\n\n"
    "    if-eqz v0, :cond_false\n\n"
    "    iget-object v0, p0, Lcom/android/systemui/qs/tileimpl/QSTileImpl;->mContext:Landroid/content/Context;\n\n"
    "    invoke-virtual {v0}, Landroid/content/Context;->getResources()Landroid/content/res/Resources;\n\n"
    "    move-result-object v0\n\n"
    "    invoke-static {}, Landroid/content/res/Resources;->getSystem()Landroid/content/res/Resources;\n\n"
    "    move-result-object v2\n\n"
    '    const-string v3, "config_setColorTransformAccelerated"\n\n'
    '    const-string v4, "bool"\n\n'
    '    const-string p0, "android"\n\n'
    "    invoke-virtual {v2, v3, v4, p0}, Landroid/content/res/Resources;->getIdentifier(Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;)I\n\n"
    "    move-result v2\n\n"
    "    if-lez v2, :cond_false\n\n"
    "    invoke-virtual {v0, v2}, Landroid/content/res/Resources;->getBoolean(I)Z\n\n"
    "    move-result v0\n\n"
    "    if-eqz v0, :cond_false\n\n"
    "    const/4 v0, 0x1\n\n"
    "    return v0\n\n"
    "    :cond_false\n"
    "    return v1\n"
    ".end method"
)


def _find_method(text: str, descriptor: str) -> re.Match[str]:
    pattern = re.compile(
        r"^\.method [^\n]*? " + re.escape(descriptor) + r"\n.*?^\.end method$",
        re.M | re.S,
    )
    matches = list(pattern.finditer(text))
    if len(matches) != 1:
        raise ValueError(f"Expected exactly 1 concrete method {descriptor}, found {len(matches)}")
    return matches[0]


def _check_header(text: str, owner: str) -> None:
    first = text.splitlines()[0] if text else ""
    if not first.startswith(".class ") or owner not in first:
        raise ValueError(f"Unexpected smali header; expected {owner}: {first}")


def patch_sec_accessibility_utils_smali(text: str) -> tuple[str, bool]:
    """Remove ro.surface_flinger.protected_contents and beyond-device blacklist from SecAccessibilityUtils."""
    _check_header(text, OWNER_SEC_ACCESSIBILITY)
    method = _find_method(text, METHOD_SEC_ACCESSIBILITY)
    body = method.group(0)
    has_accel = "config_setColorTransformAccelerated" in body
    has_gate = (
        "ro.surface_flinger.protected_contents" in body
        or "excludeDeviceNameSet" in body
        or "ro.product.vendor.device" in body
    )
    if has_accel and not has_gate:
        if "->getBoolean(I)Z" not in body or "->getIdentifier(" not in body:
            raise ValueError("Partially patched SecAccessibilityUtils.isSupportReduceBrightness")
        return text, False
    if not has_accel or "ro.surface_flinger.protected_contents" not in body or "excludeDeviceNameSet" not in body:
        raise ValueError("Unexpected SecAccessibilityUtils.isSupportReduceBrightness implementation")
    updated = text[: method.start()] + _PATCHED_SEC_ACCESSIBILITY + text[method.end() :]
    return updated, True


def patch_reduce_bright_colors_tile_smali(text: str) -> tuple[str, bool]:
    """Remove ro.surface_flinger.protected_contents and beyond-device blacklist from ReduceBrightColorsTile."""
    _check_header(text, OWNER_REDUCE_TILE)
    method = _find_method(text, METHOD_REDUCE_TILE)
    body = method.group(0)
    has_accel = "config_setColorTransformAccelerated" in body
    has_avail = "ReduceBrightColorsTile;->mIsAvailable:Z" in body
    has_gate = (
        "ro.surface_flinger.protected_contents" in body
        or "excludeDeviceNameSet" in body
        or "ro.product.vendor.device" in body
    )
    if has_accel and has_avail and not has_gate:
        if "->getBoolean(I)Z" not in body or "->getIdentifier(" not in body:
            raise ValueError("Partially patched ReduceBrightColorsTile.isAvailable")
        return text, False
    if (
        not has_accel
        or not has_avail
        or "ro.surface_flinger.protected_contents" not in body
        or "excludeDeviceNameSet" not in body
    ):
        raise ValueError("Unexpected ReduceBrightColorsTile.isAvailable implementation")
    updated = text[: method.start()] + _PATCHED_REDUCE_TILE + text[method.end() :]
    return updated, True


def _atomic_replace(path: Path, payload: bytes) -> None:
    try:
        label = os.getxattr(path, "security.selinux")
    except OSError as exc:
        if exc.errno not in (errno.ENODATA, errno.ENOTSUP):
            raise
        label = None
    replace_file(path, payload, path)
    if label is not None:
        os.setxattr(path, "security.selinux", label)


def _patch_apk_single_class(
    checkout: Path,
    apk_path: Path,
    owner: str,
    patcher,
) -> tuple[bool, str]:
    """Patch one class inside an APK while retaining the OEM signing block and 4-byte zipalign."""
    if apk_path.is_symlink() or not apk_path.is_file():
        raise FileNotFoundError(f"Missing target APK: {apk_path}")
    zipalign = checkout / ZIPALIGN_REL
    if not zipalign.is_file():
        raise FileNotFoundError(f"Missing zipalign binary: {zipalign}")

    original_bytes = apk_path.read_bytes()
    rel_smali = owner[1:-1] + ".smali"

    with zipfile.ZipFile(apk_path, "r") as zin:
        dex_matches = [
            name for name in zin.namelist()
            if re.fullmatch(r"classes\d*\.dex", name) and owner in dex_classes(zin.read(name))
        ]
        if len(dex_matches) != 1:
            raise RuntimeError(f"Expected exactly 1 DEX owning {owner} in {apk_path.name}, found {dex_matches}")
        dex_name = dex_matches[0]
        dex_bytes = zin.read(dex_name)

    with tempfile.TemporaryDirectory(prefix="s10-extra-dim-") as td:
        tmp = Path(td)
        in_dex = tmp / dex_name
        out_dir = tmp / "smali"
        out_dex = tmp / "patched.dex"
        in_dex.write_bytes(dex_bytes)
        subprocess.run(["baksmali", "d", str(in_dex), "-o", str(out_dir)], check=True, capture_output=True, text=True)
        smali_path = out_dir / rel_smali
        if not smali_path.is_file():
            raise RuntimeError(f"baksmali did not emit expected class {rel_smali}")
        updated_smali, changed = patcher(smali_path.read_text(encoding="utf-8"))
        if not changed:
            return False, hashlib.sha256(original_bytes).hexdigest()
        smali_path.write_text(updated_smali, encoding="utf-8")
        subprocess.run(["smali", "a", str(out_dir), "-o", str(out_dex)], check=True, capture_output=True, text=True)
        new_dex = out_dex.read_bytes()
        if set(dex_classes(new_dex)) != set(dex_classes(dex_bytes)):
            raise RuntimeError(f"DEX class inventory changed while patching {owner}")

        rebuilt = tmp / "rebuilt.apk"
        aligned = tmp / "aligned.apk"
        with zipfile.ZipFile(apk_path, "r") as zin, zipfile.ZipFile(rebuilt, "w") as zout:
            for info in zin.infolist():
                payload = new_dex if info.filename == dex_name else zin.read(info.filename)
                zi = zipfile.ZipInfo(info.filename, info.date_time)
                zi.compress_type = info.compress_type
                zi.external_attr = info.external_attr
                zi.flag_bits = info.flag_bits & ~0x08
                zout.writestr(zi, payload, compress_type=info.compress_type)

        subprocess.run([str(zipalign), "-f", "-p", "4", str(rebuilt), str(aligned)], check=True, capture_output=True, text=True)
        retain_oem_certificate(apk_path, aligned)
        final_bytes = aligned.read_bytes()
        _atomic_replace(apk_path, final_bytes)
        return True, hashlib.sha256(final_bytes).hexdigest()


def patch_sec_settings_apk(checkout: Path, apk_path: Path) -> tuple[bool, str]:
    return _patch_apk_single_class(checkout, apk_path, OWNER_SEC_ACCESSIBILITY, patch_sec_accessibility_utils_smali)


def patch_systemui_apk(checkout: Path, apk_path: Path) -> tuple[bool, str]:
    return _patch_apk_single_class(checkout, apk_path, OWNER_REDUCE_TILE, patch_reduce_bright_colors_tile_smali)


def configure(checkout: Path, system: Path) -> dict:
    """Apply Extra Dim patches to SecSettings.apk and SystemUI.apk inside a writable system tree."""
    checkout, system = Path(checkout), Path(system)
    for ro in (ROOT / READ_ONLY_REL, checkout / READ_ONLY_REL):
        if system.resolve().is_relative_to(ro.resolve()):
            raise ValueError(f"Refusing to mutate read-only reference tree: {system}")
    sec_changed, sec_sha = patch_sec_settings_apk(checkout, system / SEC_SETTINGS_REL)
    ui_changed, ui_sha = patch_systemui_apk(checkout, system / SYSTEMUI_REL)
    changed = []
    if sec_changed:
        changed.append(SEC_SETTINGS_REL)
    if ui_changed:
        changed.append(SYSTEMUI_REL)
    return {
        "schema": 1,
        "changed_files": changed,
        "files": {
            SEC_SETTINGS_REL: sec_sha,
            SYSTEMUI_REL: ui_sha,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path, default=ROOT)
    parser.add_argument("--system", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(configure(args.checkout, args.system), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
