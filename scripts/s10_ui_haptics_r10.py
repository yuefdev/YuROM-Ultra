#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Configure YuROM Ultra R37 r10 UI cutout alignment, softer linear haptics, and About device assets."""

from __future__ import annotations

import argparse
import copy
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))

from build_artisan_control import dex_classes, retain_oem_certificate, signing_block
from s10_audio_effects import _update_allowed_preloads_xml
from s10_models import MODELS, digest
from s10_modern_camera import replace_file
from s10_services_display_frp import _atomic_replace, _assert_safe_file, resolve_vendor_dir

OVERLAY_PACKAGE = "com.artisanrom.s10.ui.r10"
OVERLAY_APK_REL = "product/overlay/S10UiR10Overlay/S10UiR10Overlay.apk"
OVERLAY_SRC_REL = "packages/S10UiR10Overlay"
OVERLAY_PIN_ASSET = "assets/s10-ui-r10.sha256"

SYSTEMUI_REL = "system_ext/priv-app/SystemUI/SystemUI.apk"
SYSTEMUI_OAT_REL = "system_ext/priv-app/SystemUI/oat"
SERVICES_REL = "framework/services.jar"
SECSETTINGS_REL = "priv-app/SecSettings/SecSettings.apk"
SECSETTINGS_OAT_REL = "priv-app/SecSettings/oat"

FLOATING_FEATURE_REL = "etc/floating_feature.xml"
ALLOWED_PRELOAD_REL = "etc/sysconfig/allowed-system-preload-apps.xml"
FRAMEWORK_RES_REL = "framework/framework-res.apk"

SYSTEM_PROP_REL = "build.prop"
PRODUCT_PROP_REL = "product/etc/build.prop"
VENDOR_PROP_REL = "build.prop"

SDK_TOOLS_REL = "out/host-tools/android-sdk-36/build-tools/android-16"
CERT_KEY_REL = "security/aosp_testkey.pk8"
CERT_PEM_REL = "security/aosp_testkey.x509.pem"

SYSTEM_FILE_SELINUX = b"u:object_r:system_file:s0\x00"

OWNER_NO_CUTOUT = "Lcom/android/systemui/statusbar/phone/IndicatorGardenAlgorithmNoCutout;"
OWNER_VIB_WRAPPER = "Lcom/android/server/vibrator/VibratorController$NativeWrapper;"
OWNER_VIB_CONTROLLER = "Lcom/android/server/vibrator/VibratorController;"
OWNER_VIB_SETTINGS = "Lcom/android/server/vibrator/VibrationSettings;"
OWNER_DEVICE_INFO_HEADER = "Lcom/samsung/android/settings/deviceinfo/aboutphone/DeviceInfoHeader;"
OWNER_SEC_DEVICE_INFO_UTILS = "Lcom/samsung/android/settings/deviceinfo/SecDeviceInfoUtils;"

MODEL_BRAND_NAMES = {
    "SM-G970F": "Galaxy S10e",
    "SM-G973F": "Galaxy S10",
    "SM-G975F": "Galaxy S10+",
}

MODEL_CUTOUT_SPECS = {
    "SM-G970F": {
        "device": "beyond0lte",
        "cutout": "M 0,0 H -49.66666666666667 V 38.66666666666667 H 0 V 0 Z @dp @right",
        "status_bar_height_portrait": "38.666667dp",
        "status_bar_camera_top_margin": "8.333333dp",
        "status_bar_camera_bottom_margin": "0dp",
        "status_bar_camera_side_padding": "10dp",
        "status_bar_indicator_corner_padding": "19.333333dp",
    },
    "SM-G973F": {
        "device": "beyond1lte",
        "cutout": "M 0,0 H -58 V 42.57142857142857 H 0 V 0 Z @dp @right",
        "status_bar_height_portrait": "42.571429dp",
        "status_bar_camera_top_margin": "9.428571dp",
        "status_bar_camera_bottom_margin": "0dp",
        "status_bar_camera_side_padding": "10.285714dp",
        "status_bar_indicator_corner_padding": "25.142857dp",
    },
    "SM-G975F": {
        "device": "beyond2lte",
        "cutout": "M 0,0 H -93.14285714285714 V 40.57142857142857 H 0 V 0 Z @dp @right",
        "status_bar_height_portrait": "40.571429dp",
        "status_bar_camera_top_margin": "9.142857dp",
        "status_bar_camera_bottom_margin": "0dp",
        "status_bar_camera_side_padding": "9.714286dp",
        "status_bar_indicator_corner_padding": "21.428571dp",
    },
}

DEFAULT_TOUCH_VIB_LEVEL = 2
DEFAULT_CALL_VIB_LEVEL = 3
DEFAULT_NOTI_VIB_LEVEL = 2
DEFAULT_MEDIA_VIB_LEVEL = 2

_AMP_SCALE_TOUCH_NUM = 68
_AMP_SCALE_GENERAL_NUM = 82
_AMP_MIN_NONZERO = 600


def soften_amplitude_list(values: list[int], *, is_touch: bool) -> list[int]:
    """Host reference implementation matching VibrationSettings.s10SoftenAmplitudeList."""
    factor = _AMP_SCALE_TOUCH_NUM if is_touch else _AMP_SCALE_GENERAL_NUM
    out: list[int] = []
    for raw in values:
        if raw <= 0:
            out.append(0)
        else:
            scaled = (raw * factor) // 100
            clamped = max(scaled, _AMP_MIN_NONZERO)
            out.append(min(clamped, raw))
    return out


def _read_props(prop_path: Path) -> dict[str, str]:
    props: dict[str, str] = {}
    for line in prop_path.read_text(encoding="utf-8", errors="replace").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        k, v = stripped.split("=", 1)
        props[k.strip()] = v.strip()
    return props


def infer_s10_model(system: Path, vendor: Path | None = None, model: str | None = None) -> str:
    """Resolve and validate the S10 model from explicit arg or partition build.props."""
    if model is not None:
        if model not in MODELS:
            raise ValueError(f"Unsupported S10 model {model!r}; expected one of {sorted(MODELS)}")
        return model

    sys_props = _read_props(system / SYSTEM_PROP_REL)
    if sys_props.get("ro.build.version.sdk") != "37":
        raise RuntimeError(f"Expected SDK 37 target system, got {sys_props.get('ro.build.version.sdk')!r}")

    candidates: list[str] = []
    if vendor is not None and (vendor / VENDOR_PROP_REL).is_file():
        vprops = _read_props(vendor / VENDOR_PROP_REL)
        if vprops.get("ro.board.platform") not in (None, "universal9820"):
            raise RuntimeError(f"Expected Exynos 9820 platform, got {vprops.get('ro.board.platform')!r}")
        for key in ("ro.product.vendor.model", "ro.product.model"):
            if key in vprops:
                candidates.append(vprops[key])
    for key in ("ro.product.system.model", "ro.product.model"):
        if key in sys_props:
            candidates.append(sys_props[key])
    prod_prop = system / PRODUCT_PROP_REL
    if prod_prop.is_file():
        pprops = _read_props(prod_prop)
        for key in ("ro.product.product.model", "ro.product.model"):
            if key in pprops:
                candidates.append(pprops[key])

    for cand in candidates:
        if cand in MODELS:
            return cand
    raise ValueError(f"Could not infer Exynos S10 model from props (saw {candidates})")


def _ensure_dir_labeled(path: Path, root_stop: Path) -> None:
    missing: list[Path] = []
    cur = path
    while cur != root_stop and not cur.exists():
        missing.append(cur)
        cur = cur.parent
    for d in reversed(missing):
        d.mkdir(exist_ok=True)
        _apply_system_meta(d, 0o755, SYSTEM_FILE_SELINUX)


def _apply_system_meta(target: Path, mode: int, label: bytes) -> None:
    if os.name == "posix" and os.geteuid() == 0:
        os.chown(target, 0, 0)
    os.chmod(target, mode)
    if hasattr(os, "setxattr"):
        try:
            os.setxattr(target, "security.selinux", label)
        except OSError as exc:
            if exc.errno not in (errno.ENOTSUP, errno.EOPNOTSUPP):
                raise


def _write_bytes_preserving_meta(target: Path, payload: bytes, system_root: Path, mode: int = 0o644) -> bool:
    _ensure_dir_labeled(target.parent, system_root)
    if target.is_file() and target.read_bytes() == payload:
        return False
    if target.is_file():
        _atomic_replace(target, payload)
        _apply_system_meta(target, mode, _get_selinux_or_default(target))
        return True
    tmp = target.with_name(f".{target.name}.tmp")
    tmp.write_bytes(payload)
    _apply_system_meta(tmp, mode, SYSTEM_FILE_SELINUX)
    os.replace(tmp, target)
    return True


def _get_selinux_or_default(path: Path) -> bytes:
    if hasattr(os, "getxattr"):
        try:
            return os.getxattr(path, "security.selinux")
        except OSError:
            pass
    return SYSTEM_FILE_SELINUX


def _find_method(text: str, descriptor: str) -> re.Match[str]:
    pattern = re.compile(
        r"^\.method [^\n]*? " + re.escape(descriptor) + r"\n.*?^\.end method$",
        re.M | re.S,
    )
    matches = list(pattern.finditer(text))
    if len(matches) != 1:
        raise ValueError(f"Expected exactly one method {descriptor}, found {len(matches)}")
    return matches[0]


def _maybe_find_method(text: str, descriptor: str) -> re.Match[str] | None:
    pattern = re.compile(
        r"^\.method [^\n]*? " + re.escape(descriptor) + r"\n.*?^\.end method$",
        re.M | re.S,
    )
    matches = list(pattern.finditer(text))
    if len(matches) > 1:
        raise ValueError(f"Multiple matches for method {descriptor}")
    return matches[0] if matches else None


def _replace_once(haystack: str, old: str, new: str, context: str) -> str:
    count = haystack.count(old)
    if count != 1:
        raise ValueError(f"Expected exactly 1 match for {context}, found {count}")
    return haystack.replace(old, new, 1)


def _replace_line_block_once(haystack: str, old: str, new: str, context: str) -> str:
    """Match a block of lines while tolerating either single or double newlines (baksmali spacing)."""
    lines = [line for line in old.splitlines() if line.strip()]
    pattern = re.compile(r"\n\s*".join(re.escape(line) for line in lines), re.M)
    matches = list(pattern.finditer(haystack))
    if len(matches) != 1:
        raise ValueError(f"Expected exactly 1 match for {context}, found {len(matches)}")
    m = matches[0]
    return haystack[: m.start()] + new + haystack[m.end() :]


def _check_class_header(text: str, owner: str) -> None:
    first = text.splitlines()[0] if text else ""
    if not first.startswith(".class ") or owner not in first:
        raise ValueError(f"Expected class {owner}, got {first!r}")


def _owner_rel_smali(owner: str) -> str:
    if not (owner.startswith("L") and owner.endswith(";")):
        raise ValueError(f"Invalid DEX class descriptor: {owner}")
    return owner[1:-1] + ".smali"


def _patch_archive_dexes(
    archive_path: Path,
    owner_patchers: dict[str, tuple],
    *,
    zipalign_bin: Path | None = None,
    retain_cert: bool = False,
) -> dict:
    """Disassemble matching DEX entries, apply smali patchers, reassemble, and replace atomically."""
    orig_sha = digest(archive_path)
    with zipfile.ZipFile(archive_path) as zf:
        dex_entries = {
            name: zf.read(name)
            for name in sorted(zf.namelist())
            if name.startswith("classes") and name.endswith(".dex") and "/" not in name
        }

    owner_to_entry: dict[str, str] = {}
    entry_classes: dict[str, set[str]] = {}
    for entry, raw in dex_entries.items():
        classes = set(dex_classes(raw))
        entry_classes[entry] = classes
        for owner in owner_patchers:
            if owner in classes:
                owner_to_entry[owner] = entry

    missing = sorted(set(owner_patchers) - set(owner_to_entry))
    if missing:
        raise ValueError(f"Missing target classes in {archive_path.name}: {missing}")

    applied: list[str] = []
    skipped: list[str] = []
    patched_dexes: dict[str, bytes] = {}

    with tempfile.TemporaryDirectory(prefix="s10-ui-haptics-") as td:
        tmp_dir = Path(td)
        by_entry: dict[str, list[tuple[str, tuple]]] = {}
        for owner, patchers in owner_patchers.items():
            by_entry.setdefault(owner_to_entry[owner], []).append((owner, patchers))

        for entry, items in sorted(by_entry.items()):
            dex_file = tmp_dir / entry
            dex_file.write_bytes(dex_entries[entry])
            smali_dir = tmp_dir / f"smali_{entry}"
            subprocess.run(
                ["baksmali", "d", "-o", str(smali_dir), str(dex_file)],
                check=True,
                capture_output=True,
                text=True,
            )

            entry_changed = False
            for owner, patchers in items:
                sfile = smali_dir / _owner_rel_smali(owner)
                if not sfile.is_file():
                    raise ValueError(f"Missing disassembled smali: {sfile}")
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
                    skipped.append(owner)

            if not entry_changed:
                continue

            out_dex = tmp_dir / f"patched_{entry}"
            res = subprocess.run(
                ["smali", "a", "-a", "35", "-j", "8", "-o", str(out_dex), str(smali_dir)],
                check=True,
                capture_output=True,
                text=True,
            )
            if not out_dex.is_file():
                raise RuntimeError(f"smali failed to emit {out_dex} for {archive_path.name}/{entry}: {res.stderr}")
            new_bytes = out_dex.read_bytes()
            if set(dex_classes(new_bytes)) != entry_classes[entry]:
                raise ValueError(f"Class inventory changed repacking {archive_path.name}/{entry}")
            patched_dexes[entry] = new_bytes

        if patched_dexes:
            raw_zip = tmp_dir / ("raw_" + archive_path.name)
            with zipfile.ZipFile(archive_path) as src, zipfile.ZipFile(raw_zip, "w") as dst:
                dst.comment = src.comment
                for info in src.infolist():
                    payload = patched_dexes.get(info.filename)
                    if payload is None:
                        payload = src.read(info.filename)
                    dst.writestr(copy.copy(info), payload)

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
        "original_sha256": orig_sha,
        "sha256": digest(archive_path),
        "changed": bool(patched_dexes),
        "patched_dexes": sorted(patched_dexes),
        "applied_owners": sorted(applied),
        "already_patched_owners": sorted(skipped),
    }


def _strip_stale_oat(oat_dir: Path) -> bool:
    if oat_dir.is_symlink():
        raise ValueError(f"Unexpected symlink oat directory: {oat_dir}")
    if oat_dir.exists():
        shutil.rmtree(oat_dir)
        return True
    return False


# --- Track 1: SystemUI cutout algorithm & S10UiR10Overlay RRO ---


_NO_CUTOUT_CAMERA_TOP_MARGIN = """.method public final calculateCameraTopMargin()I
    .locals 1

    invoke-virtual {p0}, Lcom/android/systemui/statusbar/phone/IndicatorGardenAlgorithm;->getHasCutoutForIndicator()Z

    move-result v0

    if-eqz v0, :cond_s10_super

    iget-object v0, p0, Lcom/android/systemui/statusbar/phone/IndicatorGardenAlgorithm;->inputProperties:Lcom/android/systemui/statusbar/phone/IndicatorGardenInputProperties;

    iget v0, v0, Lcom/android/systemui/statusbar/phone/IndicatorGardenInputProperties;->cutoutTopMarginB:I

    if-lez v0, :cond_s10_super

    return v0

    :cond_s10_super
    invoke-super {p0}, Lcom/android/systemui/statusbar/phone/IndicatorGardenAlgorithm;->calculateCameraTopMargin()I

    move-result p0

    return p0
.end method"""


def patch_no_cutout_camera_top_margin_smali(text: str) -> tuple[str, bool]:
    """Use cutoutTopMarginB in IndicatorGardenAlgorithmNoCutout when a display cutout exists."""
    _check_class_header(text, OWNER_NO_CUTOUT)
    existing = _maybe_find_method(text, "calculateCameraTopMargin()I")
    if existing is not None:
        body = existing.group(0)
        required = (
            "->getHasCutoutForIndicator()Z",
            "->cutoutTopMarginB:I",
            "->calculateCameraTopMargin()I",
        )
        if not all(tok in body for tok in required):
            raise ValueError("Unexpected calculateCameraTopMargin implementation in IndicatorGardenAlgorithmNoCutout")
        return text, False

    anchor = _find_method(text, "calculateRightPadding()I")
    updated = text[: anchor.end()] + "\n\n" + _NO_CUTOUT_CAMERA_TOP_MARGIN + text[anchor.end() :]
    return updated, True


def _overlay_fingerprint(overlay_src: Path, model: str) -> tuple[str, dict[str, bytes]]:
    device = MODEL_CUTOUT_SPECS[model]["device"]
    manifest_bytes = (overlay_src / "AndroidManifest.xml").read_bytes()
    cutout_bytes = (overlay_src / "res" / device / "values/cutout.xml").read_bytes()
    vib_bytes = (overlay_src / "res/values/vibrator.xml").read_bytes()
    assets: dict[str, bytes] = {}
    for m in sorted(MODEL_BRAND_NAMES):
        asset_name = f"device_{m}.png"
        asset_path = overlay_src / "assets" / asset_name
        if not asset_path.is_file():
            raise FileNotFoundError(f"Missing overlay device asset: {asset_path}")
        assets[asset_name] = asset_path.read_bytes()
    assets["device_default.png"] = assets[f"device_{model}.png"]

    h = hashlib.sha256()
    for part_name, raw in (
        ("model", model.encode("utf-8")),
        ("manifest", manifest_bytes),
        ("cutout", cutout_bytes),
        ("vibrator", vib_bytes),
    ):
        h.update(part_name.encode("utf-8"))
        h.update(b"\0")
        h.update(raw)
    for asset_name, raw in sorted(assets.items()):
        h.update(asset_name.encode("utf-8"))
        h.update(b"\0")
        h.update(raw)
    return h.hexdigest(), {
        "manifest": manifest_bytes,
        "cutout": cutout_bytes,
        "vibrator": vib_bytes,
        **assets,
    }


def build_and_install_overlay(checkout: Path, system: Path, model: str) -> dict:
    """Build per-model S10UiR10Overlay.apk, sign it, install into product/overlay, and allowlist it."""
    overlay_src = checkout / OVERLAY_SRC_REL
    sdk_dir = checkout / SDK_TOOLS_REL
    aapt2 = sdk_dir / "aapt2"
    zipalign = sdk_dir / "zipalign"
    apksigner = sdk_dir / "apksigner"
    key = checkout / CERT_KEY_REL
    cert = checkout / CERT_PEM_REL
    fw_res = system / FRAMEWORK_RES_REL

    for req in (overlay_src, aapt2, zipalign, apksigner, key, cert, fw_res):
        if not req.exists():
            raise FileNotFoundError(f"Missing required overlay build input: {req}")

    fingerprint, parts = _overlay_fingerprint(overlay_src, model)
    target_apk = system / OVERLAY_APK_REL
    _assert_safe_file(fw_res, system, FRAMEWORK_RES_REL)
    if target_apk.is_symlink():
        raise ValueError(f"Overlay APK target must not be symlink: {target_apk}")

    ready = False
    if target_apk.is_file():
        with zipfile.ZipFile(target_apk) as zf:
            if OVERLAY_PIN_ASSET in zf.namelist():
                ready = zf.read(OVERLAY_PIN_ASSET).decode("utf-8", "replace") == fingerprint

    apk_changed = False
    if not ready:
        with tempfile.TemporaryDirectory(prefix="s10-ui-r10-rro-") as td:
            work = Path(td)
            (work / "res/values").mkdir(parents=True)
            (work / "assets").mkdir()
            (work / "AndroidManifest.xml").write_bytes(parts["manifest"])
            (work / "res/values/cutout.xml").write_bytes(parts["cutout"])
            (work / "res/values/vibrator.xml").write_bytes(parts["vibrator"])
            for name, raw in parts.items():
                if name.startswith("device_") and name.endswith(".png"):
                    (work / "assets" / name).write_bytes(raw)
            (work / OVERLAY_PIN_ASSET).write_text(fingerprint, encoding="utf-8")

            subprocess.run(
                [str(aapt2), "compile", "--dir", str(work / "res"), "-o", str(work / "compiled.zip")],
                check=True,
                capture_output=True,
                text=True,
            )
            subprocess.run(
                [
                    str(aapt2),
                    "link",
                    "-o",
                    str(work / "raw.apk"),
                    "--manifest",
                    str(work / "AndroidManifest.xml"),
                    "-I",
                    str(fw_res),
                    "-A",
                    str(work / "assets"),
                    "--auto-add-overlay",
                    str(work / "compiled.zip"),
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            subprocess.run(
                [str(zipalign), "-f", "-p", "4", str(work / "raw.apk"), str(work / "aligned.apk")],
                check=True,
                capture_output=True,
                text=True,
            )
            subprocess.run(
                [
                    str(apksigner),
                    "sign",
                    "--key",
                    str(key),
                    "--cert",
                    str(cert),
                    "--v4-signing-enabled",
                    "false",
                    str(work / "aligned.apk"),
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            subprocess.run(
                [str(apksigner), "verify", str(work / "aligned.apk")],
                check=True,
                capture_output=True,
                text=True,
            )
            subprocess.run(
                [str(zipalign), "-c", "-p", "4", str(work / "aligned.apk")],
                check=True,
                capture_output=True,
                text=True,
            )
            apk_changed = _write_bytes_preserving_meta(target_apk, (work / "aligned.apk").read_bytes(), system, 0o644)

    preload_path = system / ALLOWED_PRELOAD_REL
    _assert_safe_file(preload_path, system, ALLOWED_PRELOAD_REL)
    orig_preload = preload_path.read_text(encoding="utf-8")
    new_preload = _update_allowed_preloads_xml(orig_preload, OVERLAY_PACKAGE)
    preload_changed = False
    if new_preload != orig_preload:
        _atomic_replace(preload_path, new_preload.encode("utf-8"))
        _apply_system_meta(preload_path, 0o644, _get_selinux_or_default(preload_path))
        preload_changed = True

    return {
        "changed": apk_changed or preload_changed,
        "apk_changed": apk_changed,
        "preload_changed": preload_changed,
        "fingerprint": fingerprint,
        "apk_sha256": digest(target_apk),
    }


# --- Track 2: Linear Vibrator HAL unstubbing & softer scaling ---


_NATIVE_WRAPPER_SPECS: list[tuple[str, str]] = [
    (
        "getAmplitudeList(I)[I",
        """    .locals 2

    iget-wide v0, p0, Lcom/android/server/vibrator/VibratorController$NativeWrapper;->mNativePtr:J

    invoke-static {v0, v1, p1}, Lcom/android/server/vibrator/VibratorController$NativeWrapper;->getAmplitudeList(JI)[I

    move-result-object v0

    return-object v0""",
    ),
    (
        "getNumberOfPrebakedHapticPattern()I",
        """    .locals 2

    iget-wide v0, p0, Lcom/android/server/vibrator/VibratorController$NativeWrapper;->mNativePtr:J

    invoke-static {v0, v1}, Lcom/android/server/vibrator/VibratorController$NativeWrapper;->getNumberOfPrebakedHapticPattern(J)I

    move-result v0

    return v0""",
    ),
    (
        "hasFeature(Ljava/lang/String;)Z",
        """    .locals 2

    iget-wide v0, p0, Lcom/android/server/vibrator/VibratorController$NativeWrapper;->mNativePtr:J

    invoke-static {v0, v1, p1}, Lcom/android/server/vibrator/VibratorController$NativeWrapper;->hasFeature(JLjava/lang/String;)Z

    move-result v0

    return v0""",
    ),
    (
        "performCommonInputff([IZI)V",
        """    .locals 2

    iget-wide v0, p0, Lcom/android/server/vibrator/VibratorController$NativeWrapper;->mNativePtr:J

    invoke-static {v0, v1, p1, p2, p3}, Lcom/android/server/vibrator/VibratorController$NativeWrapper;->performCommonInputff(J[IZI)V

    return-void""",
    ),
    (
        "performHapticEngine([II)V",
        """    .locals 2

    iget-wide v0, p0, Lcom/android/server/vibrator/VibratorController$NativeWrapper;->mNativePtr:J

    invoke-static {v0, v1, p1, p2}, Lcom/android/server/vibrator/VibratorController$NativeWrapper;->performHapticEngine(J[II)V

    return-void""",
    ),
    (
        "performPrebakedHapticPattern(JJZ)V",
        """    .locals 7

    iget-wide v0, p0, Lcom/android/server/vibrator/VibratorController$NativeWrapper;->mNativePtr:J

    move-wide v2, p1

    move-wide v4, p3

    move v6, p5

    invoke-static/range {v0 .. v6}, Lcom/android/server/vibrator/VibratorController$NativeWrapper;->performPrebakedHapticPattern(JJJZ)V

    return-void""",
    ),
    (
        "setFoldState(Z)V",
        """    .locals 2

    iget-wide v0, p0, Lcom/android/server/vibrator/VibratorController$NativeWrapper;->mNativePtr:J

    invoke-static {v0, v1, p1}, Lcom/android/server/vibrator/VibratorController$NativeWrapper;->setFoldState(JZ)V

    return-void""",
    ),
    (
        "setForceTouchAmplitude(J)V",
        """    .locals 2

    iget-wide v0, p0, Lcom/android/server/vibrator/VibratorController$NativeWrapper;->mNativePtr:J

    invoke-static {v0, v1, p1, p2}, Lcom/android/server/vibrator/VibratorController$NativeWrapper;->setForceTouchAmplitude(JJ)V

    return-void""",
    ),
    (
        "setFrequencyType(J)V",
        """    .locals 2

    iget-wide v0, p0, Lcom/android/server/vibrator/VibratorController$NativeWrapper;->mNativePtr:J

    invoke-static {v0, v1, p1, p2}, Lcom/android/server/vibrator/VibratorController$NativeWrapper;->setFrequencyType(JJ)V

    return-void""",
    ),
    (
        "setIntensity(J)V",
        """    .locals 2

    iget-wide v0, p0, Lcom/android/server/vibrator/VibratorController$NativeWrapper;->mNativePtr:J

    invoke-static {v0, v1, p1, p2}, Lcom/android/server/vibrator/VibratorController$NativeWrapper;->setIntensity(JJ)V

    return-void""",
    ),
    (
        "setTentState(Z)V",
        """    .locals 2

    iget-wide v0, p0, Lcom/android/server/vibrator/VibratorController$NativeWrapper;->mNativePtr:J

    invoke-static {v0, v1, p1}, Lcom/android/server/vibrator/VibratorController$NativeWrapper;->setTentState(JZ)V

    return-void""",
    ),
]

for _bool_getter in (
    "supportIntensityControl",
    "supportsEnhancedSamsungHapticPattern",
    "supportsFoldState",
    "supportsFrequencyControl",
    "supportsHapticEngine",
    "supportsHasFeature",
    "supportsPrebakedHapticPattern",
    "supportsTentState",
):
    _NATIVE_WRAPPER_SPECS.append(
        (
            f"{_bool_getter}()Z",
            f"""    .locals 2

    iget-wide v0, p0, Lcom/android/server/vibrator/VibratorController$NativeWrapper;->mNativePtr:J

    invoke-static {{v0, v1}}, Lcom/android/server/vibrator/VibratorController$NativeWrapper;->{_bool_getter}(J)Z

    move-result v0

    return v0""",
        )
    )


def patch_vibrator_native_wrapper_smali(text: str) -> tuple[str, bool]:
    """Forward Samsung/Exynos linear vibrator NativeWrapper methods to libandroid_servers JNI natives."""
    _check_class_header(text, OWNER_VIB_WRAPPER)
    changed = False
    for descriptor, new_body in _NATIVE_WRAPPER_SPECS:
        method_name = descriptor.split("(", 1)[0]
        m = _find_method(text, descriptor)
        cur = m.group(0)
        native_target = f"Lcom/android/server/vibrator/VibratorController$NativeWrapper;->{method_name}(J"
        if native_target in cur:
            continue
        header_line = cur.splitlines()[0]
        replacement = f"{header_line}\n{new_body}\n.end method"
        text = text[: m.start()] + replacement + text[m.end() :]
        changed = True
    # Safety check: keep sehPerformEffect returning 0L cleanly.
    seh = _find_method(text, "sehPerformEffect(JJLcom/android/server/vibrator/Vibration;Z)J")
    if "->sehPerformEffect(JJ" in seh.group(0):
        raise ValueError("sehPerformEffect must remain disabled (0L) to avoid HAL binder mismatch")
    return text, changed


def patch_vibrator_controller_soft_amplitude_smali(text: str) -> tuple[str, bool]:
    """Gently scale positive VibratorController.setAmplitude floats by 0.65f while preserving mCurrentAmplitude."""
    _check_class_header(text, OWNER_VIB_CONTROLLER)
    m = _find_method(text, "setAmplitude(F)Z")
    body = m.group(0)
    marker_tokens = (
        "0x3f266666",
        "0x3d4ccccd",
        "Ljava/lang/Math;->min(FF)F",
        "->setAmplitude(F)V",
    )
    if all(tok in body for tok in marker_tokens):
        return text, False

    pattern = re.compile(
        r"(?P<cond>if-eqz v3, :[A-Za-z0-9_]+\s+)"
        r"iget-object v3, p0, Lcom/android/server/vibrator/VibratorController;->mNativeWrapper:Lcom/android/server/vibrator/VibratorController\$NativeWrapper;\s+"
        r"invoke-virtual \{v3, p1\}, Lcom/android/server/vibrator/VibratorController\$NativeWrapper;->setAmplitude\(F\)V\s+"
        r"(?P<tail>const/4 v3, 0x1)"
    )
    matches = list(pattern.finditer(body))
    if len(matches) != 1:
        raise ValueError(f"Expected exactly 1 match for VibratorController.setAmplitude, found {len(matches)}")
    match = matches[0]

    new_block = (
        f"{match.group('cond')}"
        "const/4 v3, 0x0\n\n"
        "    cmpl-float v4, p1, v3\n\n"
        "    if-lez v4, :cond_s10_zero_amp\n\n"
        "    const v3, 0x3f266666    # 0.65f\n\n"
        "    mul-float/2addr v3, p1\n\n"
        "    const v4, 0x3d4ccccd    # 0.05f\n\n"
        "    invoke-static {v3, v4}, Ljava/lang/Math;->max(FF)F\n\n"
        "    move-result v3\n\n"
        "    invoke-static {v3, p1}, Ljava/lang/Math;->min(FF)F\n\n"
        "    move-result v3\n\n"
        "    goto :goto_s10_amp_done\n\n"
        "    :cond_s10_zero_amp\n"
        "    move v3, p1\n\n"
        "    :goto_s10_amp_done\n"
        "    iget-object v4, p0, Lcom/android/server/vibrator/VibratorController;->mNativeWrapper:Lcom/android/server/vibrator/VibratorController$NativeWrapper;\n\n"
        "    invoke-virtual {v4, v3}, Lcom/android/server/vibrator/VibratorController$NativeWrapper;->setAmplitude(F)V\n\n"
        f"    {match.group('tail')}"
    )

    patched_body = body[: match.start()] + new_block + body[match.end() :]
    return text[: m.start()] + patched_body + text[m.end() :], True


_SOFTEN_HELPER_SMALI = """.method private static s10SoftenAmplitudeList([IZ)[I
    .locals 7

    if-eqz p0, :cond_ret_orig

    array-length v0, p0

    if-eqz v0, :cond_ret_orig

    new-array v1, v0, [I

    if-eqz p1, :cond_not_touch

    const/16 v2, 0x44

    goto :goto_loop_init

    :cond_not_touch
    const/16 v2, 0x52

    :goto_loop_init
    const/16 v6, 0x258

    const/4 v3, 0x0

    :goto_loop
    if-ge v3, v0, :cond_done

    aget v4, p0, v3

    if-gtz v4, :cond_pos

    const/4 v4, 0x0

    goto :goto_store

    :cond_pos
    mul-int v5, v4, v2

    div-int/lit8 v5, v5, 0x64

    if-ge v5, v6, :cond_min_cap

    move v5, v6

    :cond_min_cap
    if-le v5, v4, :cond_store_scaled

    goto :goto_store

    :cond_store_scaled
    move v4, v5

    :goto_store
    aput v4, v1, v3

    add-int/lit8 v3, v3, 0x1

    goto :goto_loop

    :cond_done
    return-object v1

    :cond_ret_orig
    return-object p0
.end method"""


_UPDATE_AMPLITUDE_LEVEL_BODY = """.method public final updateAmplitudeLevel()V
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
    invoke-static {v7, v6}, Ljava/lang/Math;->min(II)I

    move-result v1

    aget v5, v5, v1

    iput v5, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->mTouchMagnitude:I

    const/4 v5, 0x3

    invoke-static {v5, v4}, Ljava/lang/Math;->min(II)I

    move-result v5

    aget v5, v0, v5

    iput v5, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->mCallMagnitude:I

    invoke-static {v7, v4}, Ljava/lang/Math;->min(II)I

    move-result v5

    aget v5, v0, v5

    iput v5, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->mNotiMagnitude:I

    iput v5, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->mMediaMagnitude:I

    aget v1, v0, v4

    iput v1, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->mMaxMagnitude:I

    aget v0, v0, v3

    iput v0, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->mMinMagnitude:I

    invoke-static {v7, v6}, Ljava/lang/Math;->min(II)I

    move-result v0

    invoke-virtual {p0, v0, v2}, Lcom/android/server/vibrator/VibrationCustomSettings;->loadSystemSetting(ILjava/lang/String;)I

    move-result v0

    if-gez v0, :cond_s10_t_nonneg

    const/4 v0, 0x0

    :cond_s10_t_nonneg
    if-le v0, v6, :cond_34

    goto :goto_38

    :cond_34
    iget-object v1, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->LEVEL_TO_TOUCH_MAGNITUDE:[I

    aget v0, v1, v0

    :goto_38
    iput v0, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->mTouchMagnitude:I

    const/4 v0, 0x3

    invoke-static {v0, v4}, Ljava/lang/Math;->min(II)I

    move-result v0

    const-string/jumbo v1, "VIB_RECVCALL_MAGNITUDE"

    invoke-virtual {p0, v0, v1}, Lcom/android/server/vibrator/VibrationCustomSettings;->loadSystemSetting(ILjava/lang/String;)I

    move-result v0

    if-gez v0, :cond_s10_c_nonneg

    const/4 v0, 0x0

    :cond_s10_c_nonneg
    if-le v0, v4, :cond_44

    goto :goto_48

    :cond_44
    iget-object v1, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->LEVEL_TO_MAGNITUDE:[I

    aget v0, v1, v0

    :goto_48
    iput v0, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->mCallMagnitude:I

    const/4 v0, 0x2

    invoke-static {v0, v4}, Ljava/lang/Math;->min(II)I

    move-result v0

    const-string/jumbo v1, "SEM_VIBRATION_NOTIFICATION_INTENSITY"

    invoke-virtual {p0, v0, v1}, Lcom/android/server/vibrator/VibrationCustomSettings;->loadSystemSetting(ILjava/lang/String;)I

    move-result v0

    if-gez v0, :cond_s10_n_nonneg

    const/4 v0, 0x0

    :cond_s10_n_nonneg
    if-le v0, v4, :cond_54

    goto :goto_58

    :cond_54
    iget-object v1, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->LEVEL_TO_MAGNITUDE:[I

    aget v0, v1, v0

    :goto_58
    iput v0, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->mNotiMagnitude:I

    const/4 v0, 0x2

    invoke-static {v0, v4}, Ljava/lang/Math;->min(II)I

    move-result v0

    const-string/jumbo v1, "media_vibration_intensity"

    invoke-virtual {p0, v0, v1}, Lcom/android/server/vibrator/VibrationCustomSettings;->loadSystemSetting(ILjava/lang/String;)I

    move-result v0

    if-gez v0, :cond_s10_m_nonneg

    const/4 v0, 0x0

    :cond_s10_m_nonneg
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
    const-string/jumbo p0, "magnitudeMaxLevel : "

    const-string v0, ", touchMagnitudeMaxLevel : "

    invoke-static {v4, v6, p0, v0, v1}, Lcom/android/server/asks/ASKSManagerService$$ExternalSyntheticOutline1;->m(IILjava/lang/String;Ljava/lang/String;Ljava/lang/String;)V

    return-void

    :cond_74
    sget-boolean v0, Lcom/samsung/android/vibrator/VibRune;->SUPPORT_HAPTIC_FEEDBACK_ON_DC_MOTOR:Z

    if-eqz v0, :cond_97

    iget v0, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->mMotorType:I

    if-ne v0, v3, :cond_97

    iget-object v0, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->LEVEL_TO_TOUCH_MAGNITUDE:[I

    array-length v0, v0

    sub-int/2addr v0, v3

    invoke-virtual {p0, v0, v2}, Lcom/android/server/vibrator/VibrationCustomSettings;->loadSystemSetting(ILjava/lang/String;)I

    move-result v0

    :try_start_84
    iget-object v2, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->LEVEL_TO_TOUCH_MAGNITUDE:[I

    aget v0, v2, v0

    iput v0, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->mTouchMagnitude:I
    :try_end_8a
    .catch Ljava/lang/ArrayIndexOutOfBoundsException; {:try_start_84 .. :try_end_8a} :catch_8b

    return-void

    :catch_8b
    const-string/jumbo v0, "failed to set DcHapticFeedbackMagnitude"

    invoke-static {v1, v0}, Landroid/util/Log;->i(Ljava/lang/String;Ljava/lang/String;)I

    iget-object v0, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->LEVEL_TO_TOUCH_MAGNITUDE:[I

    aget v0, v0, v3

    iput v0, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->mTouchMagnitude:I

    :cond_97
    return-void
.end method"""


_UPDATE_CUSTOM_SETTINGS_BODY = """.method public final updateCustomSettings()V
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
    const/4 v3, 0x2

    invoke-static {v3, v1}, Ljava/lang/Math;->min(II)I

    move-result v3

    const-string/jumbo v2, "VIB_FEEDBACK_MAGNITUDE"

    invoke-virtual {p0, v3, v2}, Lcom/android/server/vibrator/VibrationCustomSettings;->loadSystemSetting(ILjava/lang/String;)I

    move-result v2

    if-gez v2, :cond_s10_t_nonneg

    const/4 v2, 0x0

    :cond_s10_t_nonneg
    if-le v2, v1, :cond_1c

    goto :goto_20

    :cond_1c
    iget-object v1, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->LEVEL_TO_TOUCH_MAGNITUDE:[I

    aget v2, v1, v2

    :goto_20
    iput v2, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->mTouchMagnitude:I

    const/4 v3, 0x3

    invoke-static {v3, v0}, Ljava/lang/Math;->min(II)I

    move-result v3

    const-string/jumbo v1, "VIB_RECVCALL_MAGNITUDE"

    invoke-virtual {p0, v3, v1}, Lcom/android/server/vibrator/VibrationCustomSettings;->loadSystemSetting(ILjava/lang/String;)I

    move-result v1

    if-gez v1, :cond_s10_c_nonneg

    const/4 v1, 0x0

    :cond_s10_c_nonneg
    if-le v1, v0, :cond_2c

    goto :goto_30

    :cond_2c
    iget-object v2, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->LEVEL_TO_MAGNITUDE:[I

    aget v1, v2, v1

    :goto_30
    iput v1, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->mCallMagnitude:I

    const/4 v3, 0x2

    invoke-static {v3, v0}, Ljava/lang/Math;->min(II)I

    move-result v3

    const-string/jumbo v1, "SEM_VIBRATION_NOTIFICATION_INTENSITY"

    invoke-virtual {p0, v3, v1}, Lcom/android/server/vibrator/VibrationCustomSettings;->loadSystemSetting(ILjava/lang/String;)I

    move-result v1

    if-gez v1, :cond_s10_n_nonneg

    const/4 v1, 0x0

    :cond_s10_n_nonneg
    if-le v1, v0, :cond_3c

    goto :goto_40

    :cond_3c
    iget-object v2, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->LEVEL_TO_MAGNITUDE:[I

    aget v1, v2, v1

    :goto_40
    iput v1, p0, Lcom/android/server/vibrator/VibrationCustomSettings;->mNotiMagnitude:I

    const-string/jumbo v1, "media_vibration_intensity"

    invoke-virtual {p0, v3, v1}, Lcom/android/server/vibrator/VibrationCustomSettings;->loadSystemSetting(ILjava/lang/String;)I

    move-result v1

    if-gez v1, :cond_s10_m_nonneg

    const/4 v1, 0x0

    :cond_s10_m_nonneg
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
    const-string/jumbo p0, "magnitudeMaxLevel : "

    const-string v2, ", touchMagnitudeMaxLevel : "

    const-string/jumbo v3, "VibrationCustomSettings"

    invoke-static {v0, v1, p0, v2, v3}, Lcom/android/server/asks/ASKSManagerService$$ExternalSyntheticOutline1;->m(IILjava/lang/String;Ljava/lang/String;Ljava/lang/String;)V

    return-void
.end method"""


def patch_vibration_settings_smali(text: str) -> tuple[str, bool]:
    """Soften HAL/default vibration amplitude lists, fix touch null fallback, and calm default levels."""
    _check_class_header(text, OWNER_VIB_SETTINGS)
    changed = False

    if _maybe_find_method(text, "s10SoftenAmplitudeList([IZ)[I") is None:
        text = text.rstrip() + "\n\n" + _SOFTEN_HELPER_SMALI + "\n"
        changed = True

    if "->s10SoftenAmplitudeList([IZ)[I" not in text:
        hal_pat = re.compile(
            r"(?P<prefix>const/4 v6, 0x0\s+(?::[A-Za-z0-9_]+\s+)?)"
            r"(?P<tail>iget v14, v1, Lcom/android/server/vibrator/VibrationCustomSettings;->mMotorType:I)"
        )
        hal_matches = list(hal_pat.finditer(text))
        if len(hal_matches) != 1:
            raise ValueError(f"Expected 1 match for VibrationSettings HAL softening anchor, found {len(hal_matches)}")
        hm = hal_matches[0]
        hal_insert = (
            f"{hm.group('prefix')}"
            "if-eqz v6, :cond_s10_skip_hal_soften\n\n"
            "    const/4 v14, 0x0\n\n"
            "    invoke-static {v5, v14}, Lcom/android/server/vibrator/VibrationSettings;->s10SoftenAmplitudeList([IZ)[I\n\n"
            "    move-result-object v5\n\n"
            "    const/4 v14, 0x1\n\n"
            "    invoke-static {v3, v14}, Lcom/android/server/vibrator/VibrationSettings;->s10SoftenAmplitudeList([IZ)[I\n\n"
            "    move-result-object v3\n\n"
            "    :cond_s10_skip_hal_soften\n"
            f"    {hm.group('tail')}"
        )
        text = text[: hm.start()] + hal_insert + text[hm.end() :]
        changed = True

    coin_patched_pat = re.compile(
        r"iput-boolean v2, v1, Lcom/android/server/vibrator/VibrationCustomSettings;->mIsHapticSupported:Z\s+"
        r"if-eqz v6, (?P<lbl>:[A-Za-z0-9_]+)\s+"
        r"move-object v7, v5\s+"
        r"move-object v9, v3\s+"
        r"(?P=lbl)\s+"
        r"iput-object v7, v1, Lcom/android/server/vibrator/VibrationCustomSettings;->LEVEL_TO_MAGNITUDE:\[I\s+"
        r"iput-object v9, v1, Lcom/android/server/vibrator/VibrationCustomSettings;->LEVEL_TO_TOUCH_MAGNITUDE:\[I"
    )
    if len(coin_patched_pat.findall(text)) != 1:
        coin_pat = re.compile(
            r"(?P<hdr>iput-boolean v2, v1, Lcom/android/server/vibrator/VibrationCustomSettings;->mIsHapticSupported:Z\s+)"
            r"if-eqz v6, (?P<lbl>:[A-Za-z0-9_]+)\s+"
            r"move-object v7, v5\s+"
            r"(?P=lbl)\s+"
            r"(?P<put_mag>iput-object v7, v1, Lcom/android/server/vibrator/VibrationCustomSettings;->LEVEL_TO_MAGNITUDE:\[I\s+)"
            r"iput-object v3, v1, Lcom/android/server/vibrator/VibrationCustomSettings;->LEVEL_TO_TOUCH_MAGNITUDE:\[I"
        )
        coin_matches = list(coin_pat.finditer(text))
        if len(coin_matches) != 1:
            raise ValueError(
                f"Expected 1 match for VibrationSettings mMotorType==2 touch anchor, found {len(coin_matches)}"
            )
        cm = coin_matches[0]
        coin_replace = (
            f"{cm.group('hdr')}"
            f"if-eqz v6, {cm.group('lbl')}\n\n"
            "    move-object v7, v5\n\n"
            "    move-object v9, v3\n\n"
            f"    {cm.group('lbl')}\n"
            f"    {cm.group('put_mag')}"
            "iput-object v9, v1, Lcom/android/server/vibrator/VibrationCustomSettings;->LEVEL_TO_TOUCH_MAGNITUDE:[I"
        )
        text = text[: cm.start()] + coin_replace + text[cm.end() :]
        changed = True

    lin_patched_pat = re.compile(
        r"if-eqz v6, (?P<lbl>:[A-Za-z0-9_]+)\s+"
        r"move-object v8, v5\s+"
        r"move-object v10, v3\s+"
        r"(?P=lbl)\s+"
        r"iput-object v8, v1, Lcom/android/server/vibrator/VibrationCustomSettings;->LEVEL_TO_MAGNITUDE:\[I\s+"
        r"iput-object v10, v1, Lcom/android/server/vibrator/VibrationCustomSettings;->LEVEL_TO_TOUCH_MAGNITUDE:\[I\s+"
        r"iput-boolean v2, v1, Lcom/android/server/vibrator/VibrationCustomSettings;->mIsEnableIntensity:Z"
    )
    if len(lin_patched_pat.findall(text)) != 1:
        lin_pat = re.compile(
            r"if-eqz v6, (?P<lbl>:[A-Za-z0-9_]+)\s+"
            r"move-object v8, v5\s+"
            r"(?P=lbl)\s+"
            r"(?P<put_mag>iput-object v8, v1, Lcom/android/server/vibrator/VibrationCustomSettings;->LEVEL_TO_MAGNITUDE:\[I\s+)"
            r"iput-object v3, v1, Lcom/android/server/vibrator/VibrationCustomSettings;->LEVEL_TO_TOUCH_MAGNITUDE:\[I\s+"
            r"(?P<enable>iput-boolean v2, v1, Lcom/android/server/vibrator/VibrationCustomSettings;->mIsEnableIntensity:Z)"
        )
        lin_matches = list(lin_pat.finditer(text))
        if len(lin_matches) != 1:
            raise ValueError(f"Expected 1 match for VibrationSettings linear touch anchor, found {len(lin_matches)}")
        lm = lin_matches[0]
        lin_replace = (
            f"if-eqz v6, {lm.group('lbl')}\n\n"
            "    move-object v8, v5\n\n"
            "    move-object v10, v3\n\n"
            f"    {lm.group('lbl')}\n"
            f"    {lm.group('put_mag')}"
            "iput-object v10, v1, Lcom/android/server/vibrator/VibrationCustomSettings;->LEVEL_TO_TOUCH_MAGNITUDE:[I\n\n"
            f"    {lm.group('enable')}"
        )
        text = text[: lm.start()] + lin_replace + text[lm.end() :]
        changed = True

    amp_m = _find_method(text, "updateAmplitudeLevel()V")
    if "invoke-static {v7, v6}, Ljava/lang/Math;->min(II)I" not in amp_m.group(0):
        text = text[: amp_m.start()] + _UPDATE_AMPLITUDE_LEVEL_BODY + text[amp_m.end() :]
        changed = True

    cust_m = _find_method(text, "updateCustomSettings()V")
    if "invoke-static {v3, v1}, Ljava/lang/Math;->min(II)I" not in cust_m.group(0):
        text = text[: cust_m.start()] + _UPDATE_CUSTOM_SETTINGS_BODY + text[cust_m.end() :]
        changed = True

    return text, changed


# --- Track 3: About device illustration, brand name, and S10e HRM verification ---


_INIT_DEVICE_IMAGE_SMALI = """.method public final initDeviceImage()V
    .locals 3

    iget-object v0, p0, Lcom/samsung/android/settings/deviceinfo/aboutphone/DeviceInfoHeader;->mHeaderView:Landroid/view/View;

    if-eqz v0, :cond_s10_ret

    const v1, 0x7f0b0572

    invoke-virtual {v0, v1}, Landroid/view/View;->findViewById(I)Landroid/view/View;

    move-result-object v0

    check-cast v0, Landroid/widget/ImageView;

    if-eqz v0, :cond_s10_ret

    iget-object p0, p0, Lcom/samsung/android/settings/deviceinfo/aboutphone/DeviceInfoHeader;->mContext:Landroid/content/Context;

    if-eqz p0, :cond_s10_ret

    const/4 v1, 0x0

    invoke-static {p0}, Lcom/samsung/android/settings/deviceinfo/aboutphone/DeviceImageFileUtils;->isImageFileExist(Landroid/content/Context;)Z

    move-result v2

    if-eqz v2, :cond_s10_overlay

    const-string v1, "DeviceInfoHeader"

    const-string v2, "set DeviceImage"

    invoke-static {v1, v2}, Landroid/util/Log;->d(Ljava/lang/String;Ljava/lang/String;)I

    invoke-static {p0}, Lcom/samsung/android/settings/deviceinfo/aboutphone/DeviceImageFileUtils;->getImageFilePath(Landroid/content/Context;)Ljava/lang/String;

    move-result-object v1

    invoke-static {v1}, Landroid/graphics/BitmapFactory;->decodeFile(Ljava/lang/String;)Landroid/graphics/Bitmap;

    move-result-object v1

    :cond_s10_overlay
    if-nez v1, :cond_s10_apply

    invoke-static {p0}, Lcom/samsung/android/settings/deviceinfo/aboutphone/DeviceInfoHeader;->s10LoadOverlayDeviceBitmap(Landroid/content/Context;)Landroid/graphics/Bitmap;

    move-result-object v1

    :cond_s10_apply
    if-eqz v1, :cond_s10_ret

    invoke-virtual {v0, v1}, Landroid/widget/ImageView;->setImageBitmap(Landroid/graphics/Bitmap;)V

    const/4 p0, 0x0

    invoke-virtual {v0, p0}, Landroid/widget/ImageView;->setVisibility(I)V

    :cond_s10_ret
    return-void
.end method"""


_LOAD_OVERLAY_BITMAP_SMALI = """.method private static s10LoadOverlayDeviceBitmap(Landroid/content/Context;)Landroid/graphics/Bitmap;
    .locals 3

    const/4 v0, 0x0

    :try_start_0
    const-string v1, "com.artisanrom.s10.ui.r10"

    const/4 v2, 0x0

    invoke-virtual {p0, v1, v2}, Landroid/content/Context;->createPackageContext(Ljava/lang/String;I)Landroid/content/Context;

    move-result-object p0

    invoke-virtual {p0}, Landroid/content/Context;->getAssets()Landroid/content/res/AssetManager;

    move-result-object p0
    :try_end_11
    .catchall {:try_start_0 .. :try_end_11} :catchall_outer

    :try_start_12
    new-instance v1, Ljava/lang/StringBuilder;

    const-string v2, "device_"

    invoke-direct {v1, v2}, Ljava/lang/StringBuilder;-><init>(Ljava/lang/String;)V

    sget-object v2, Landroid/os/Build;->MODEL:Ljava/lang/String;

    invoke-virtual {v1, v2}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;

    const-string v2, ".png"

    invoke-virtual {v1, v2}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;

    invoke-virtual {v1}, Ljava/lang/StringBuilder;->toString()Ljava/lang/String;

    move-result-object v1

    invoke-virtual {p0, v1}, Landroid/content/res/AssetManager;->open(Ljava/lang/String;)Ljava/io/InputStream;

    move-result-object p0
    :try_end_2d
    .catch Ljava/lang/Exception; {:try_start_12 .. :try_end_2d} :catch_fallback
    .catchall {:try_start_12 .. :try_end_2d} :catchall_outer

    goto :goto_36

    :catch_fallback
    move-exception v1

    :try_start_2f
    const-string v1, "device_default.png"

    invoke-virtual {p0, v1}, Landroid/content/res/AssetManager;->open(Ljava/lang/String;)Ljava/io/InputStream;

    move-result-object p0
    :try_end_35
    .catchall {:try_start_2f .. :try_end_35} :catchall_outer

    :goto_36
    if-eqz p0, :cond_46

    :try_start_38
    invoke-static {p0}, Landroid/graphics/BitmapFactory;->decodeStream(Ljava/io/InputStream;)Landroid/graphics/Bitmap;

    move-result-object v1
    :try_end_3c
    .catchall {:try_start_38 .. :try_end_3c} :catchall_close

    :try_start_3c
    invoke-virtual {p0}, Ljava/io/InputStream;->close()V
    :try_end_3f
    .catch Ljava/lang/Exception; {:try_start_3c .. :try_end_3f} :catch_done_close
    .catchall {:try_start_3c .. :try_end_3f} :catchall_outer

    goto :goto_done_close

    :catch_done_close
    move-exception p0

    :goto_done_close
    return-object v1

    :catchall_close
    move-exception v1

    :try_start_41
    invoke-virtual {p0}, Ljava/io/InputStream;->close()V
    :try_end_44
    .catch Ljava/lang/Exception; {:try_start_41 .. :try_end_44} :catch_throw
    .catchall {:try_start_41 .. :try_end_44} :catchall_outer

    goto :goto_45

    :catch_throw
    move-exception p0

    :goto_45
    :try_start_45
    throw v1
    :try_end_46
    .catchall {:try_start_45 .. :try_end_46} :catchall_outer

    :cond_46
    return-object v0

    :catchall_outer
    move-exception p0

    return-object v0
.end method"""


_GET_DEFAULT_DEVICE_NAME_SMALI = """.method public static getDefaultDeviceName(Landroid/content/Context;)Ljava/lang/String;
    .locals 2

    invoke-static {}, Lcom/samsung/android/feature/SemFloatingFeature;->getInstance()Lcom/samsung/android/feature/SemFloatingFeature;

    move-result-object v0

    const-string v1, "SEC_FLOATING_FEATURE_SETTINGS_CONFIG_BRAND_NAME"

    invoke-virtual {v0, v1}, Lcom/samsung/android/feature/SemFloatingFeature;->getString(Ljava/lang/String;)Ljava/lang/String;

    move-result-object v0

    invoke-static {v0}, Landroid/text/TextUtils;->isEmpty(Ljava/lang/CharSequence;)Z

    move-result v1

    if-nez v1, :cond_s10_ff_empty

    return-object v0

    :cond_s10_ff_empty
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

    invoke-static {p0}, Landroid/text/TextUtils;->isEmpty(Ljava/lang/CharSequence;)Z

    move-result v0

    if-nez v0, :cond_3b

    return-object p0

    :cond_3b
    sget-object p0, Landroid/os/Build;->MODEL:Ljava/lang/String;

    return-object p0
.end method"""


def patch_sec_device_info_utils_smali(text: str) -> tuple[str, bool]:
    """Prefer SEC_FLOATING_FEATURE_SETTINGS_CONFIG_BRAND_NAME over stale Global default_device_name."""
    _check_class_header(text, OWNER_SEC_DEVICE_INFO_UTILS)
    m = _find_method(text, "getDefaultDeviceName(Landroid/content/Context;)Ljava/lang/String;")
    body = m.group(0)
    if (
        '"SEC_FLOATING_FEATURE_SETTINGS_CONFIG_BRAND_NAME"' not in body
        or '"default_device_name"' not in body
    ):
        raise ValueError("Unexpected getDefaultDeviceName() smali layout in SecDeviceInfoUtils")
    if body.index('"SEC_FLOATING_FEATURE_SETTINGS_CONFIG_BRAND_NAME"') < body.index('"default_device_name"'):
        return text, False
    return text[: m.start()] + _GET_DEFAULT_DEVICE_NAME_SMALI + text[m.end() :], True


def patch_device_info_header_smali(text: str) -> tuple[str, bool]:
    """Keep SCPM DeviceImage when present and fall back to S10UiR10Overlay model artwork."""
    _check_class_header(text, OWNER_DEVICE_INFO_HEADER)
    changed = False

    m = _find_method(text, "initDeviceImage()V")
    if "->s10LoadOverlayDeviceBitmap(Landroid/content/Context;)Landroid/graphics/Bitmap;" not in m.group(0):
        text = text[: m.start()] + _INIT_DEVICE_IMAGE_SMALI + text[m.end() :]
        changed = True

    if _maybe_find_method(text, "s10LoadOverlayDeviceBitmap(Landroid/content/Context;)Landroid/graphics/Bitmap;") is None:
        m = _find_method(text, "initDeviceImage()V")
        text = text[: m.end()] + "\n\n" + _LOAD_OVERLAY_BITMAP_SMALI + text[m.end() :]
        changed = True

    return text, changed


def patch_floating_feature_xml(text: str, model: str) -> tuple[str, bool, list[str]]:
    """Disable DC motor haptic flag and restore per-model Galaxy S10/S10e/S10+ brand name."""
    if model not in MODEL_BRAND_NAMES:
        raise ValueError(f"Unsupported model for floating_feature: {model}")

    # Confirm hardware reality for SM-G970F (physically lacks MAX86915 HRM/SpO2 sensor).
    if model == "SM-G970F":
        hrm_hits = re.findall(r"<SEC_FLOATING_FEATURE_[^>]*(?:HRM|SPO2)[^>]*>", text)
        if hrm_hits:
            raise ValueError(f"SM-G970F physically lacks rear HRM/SpO2 sensor; unexpected tags: {hrm_hits}")

    updated = text
    changes: list[str] = []

    dc_pat = re.compile(
        r"(<SEC_FLOATING_FEATURE_AUDIO_SUPPORT_DC_MOTOR_HAPTIC_FEEDBACK>)"
        r"([^<]*)"
        r"(</SEC_FLOATING_FEATURE_AUDIO_SUPPORT_DC_MOTOR_HAPTIC_FEEDBACK>)"
    )
    dc_match = dc_pat.search(updated)
    if dc_match is None:
        raise ValueError("Missing SEC_FLOATING_FEATURE_AUDIO_SUPPORT_DC_MOTOR_HAPTIC_FEEDBACK in floating_feature.xml")
    if dc_match.group(2) != "FALSE":
        updated = dc_pat.sub(r"\1FALSE\3", updated, count=1)
        changes.append(f"DC_MOTOR_HAPTIC_FEEDBACK:{dc_match.group(2)}->FALSE")

    brand_name = MODEL_BRAND_NAMES[model]
    brand_pat = re.compile(
        r"(<SEC_FLOATING_FEATURE_SETTINGS_CONFIG_BRAND_NAME>)"
        r"([^<]*)"
        r"(</SEC_FLOATING_FEATURE_SETTINGS_CONFIG_BRAND_NAME>)"
    )
    brand_match = brand_pat.search(updated)
    if brand_match is None:
        raise ValueError("Missing SEC_FLOATING_FEATURE_SETTINGS_CONFIG_BRAND_NAME in floating_feature.xml")
    if brand_match.group(2) != brand_name:
        updated = brand_pat.sub(rf"\1{brand_name}\3", updated, count=1)
        changes.append(f"CONFIG_BRAND_NAME:{brand_match.group(2)}->{brand_name}")

    return updated, bool(changes), changes


def configure(
    checkout: Path,
    system: Path,
    vendor: Path | None = None,
    *,
    model: str | None = None,
) -> dict:
    """Apply all YuROM R37 r10 UI cutout, softer linear haptic, and About phone fixes idempotently."""
    checkout = Path(checkout)
    system = Path(system)
    resolved_vendor = None
    if vendor is not None:
        resolved_vendor = resolve_vendor_dir(system, Path(vendor))
    else:
        for candidate in (system.parent / "vendor", system.parent.parent / "vendor"):
            if (candidate / VENDOR_PROP_REL).is_file():
                resolved_vendor = candidate
                break

    target_model = infer_s10_model(system, resolved_vendor, model=model)
    zipalign_bin = checkout / SDK_TOOLS_REL / "zipalign"

    for rel in (SYSTEMUI_REL, SERVICES_REL, SECSETTINGS_REL, FLOATING_FEATURE_REL, ALLOWED_PRELOAD_REL):
        _assert_safe_file(system / rel, system, rel)

    overlay_report = build_and_install_overlay(checkout, system, target_model)

    systemui_report = _patch_archive_dexes(
        system / SYSTEMUI_REL,
        {OWNER_NO_CUTOUT: (patch_no_cutout_camera_top_margin_smali,)},
        zipalign_bin=zipalign_bin,
        retain_cert=True,
    )
    sysui_oat_removed = _strip_stale_oat(system / SYSTEMUI_OAT_REL)

    services_report = _patch_archive_dexes(
        system / SERVICES_REL,
        {
            OWNER_VIB_WRAPPER: (patch_vibrator_native_wrapper_smali,),
            OWNER_VIB_CONTROLLER: (patch_vibrator_controller_soft_amplitude_smali,),
            OWNER_VIB_SETTINGS: (patch_vibration_settings_smali,),
        },
        zipalign_bin=zipalign_bin,
        retain_cert=False,
    )

    settings_report = _patch_archive_dexes(
        system / SECSETTINGS_REL,
        {
            OWNER_DEVICE_INFO_HEADER: (patch_device_info_header_smali,),
            OWNER_SEC_DEVICE_INFO_UTILS: (patch_sec_device_info_utils_smali,),
        },
        zipalign_bin=zipalign_bin,
        retain_cert=True,
    )
    settings_oat_removed = _strip_stale_oat(system / SECSETTINGS_OAT_REL)

    ff_path = system / FLOATING_FEATURE_REL
    ff_orig = ff_path.read_text(encoding="utf-8")
    ff_new, ff_changed, ff_changes = patch_floating_feature_xml(ff_orig, target_model)
    if ff_changed:
        _atomic_replace(ff_path, ff_new.encode("utf-8"))
        _apply_system_meta(ff_path, 0o644, _get_selinux_or_default(ff_path))

    changed_files: list[str] = []
    if overlay_report["apk_changed"]:
        changed_files.append(OVERLAY_APK_REL)
    if overlay_report["preload_changed"]:
        changed_files.append(ALLOWED_PRELOAD_REL)
    if systemui_report["changed"]:
        changed_files.append(SYSTEMUI_REL)
    if services_report["changed"]:
        changed_files.append(SERVICES_REL)
    if settings_report["changed"]:
        changed_files.append(SECSETTINGS_REL)
    if ff_changed:
        changed_files.append(FLOATING_FEATURE_REL)

    return {
        "schema": 1,
        "model": target_model,
        "device": MODEL_CUTOUT_SPECS[target_model]["device"],
        "brand_name": MODEL_BRAND_NAMES[target_model],
        "s10e_hrm_hardware_present": target_model != "SM-G970F",
        "changed_files": changed_files,
        "overlay": overlay_report,
        "systemui": {**systemui_report, "oat_removed": sysui_oat_removed},
        "services": services_report,
        "secsettings": {**settings_report, "oat_removed": settings_oat_removed},
        "floating_feature": {"changed": ff_changed, "changes": ff_changes, "sha256": digest(ff_path)},
        "oem_cert_retained": {
            SYSTEMUI_REL: bool(signing_block((system / SYSTEMUI_REL).read_bytes())),
            SECSETTINGS_REL: bool(signing_block((system / SECSETTINGS_REL).read_bytes())),
        },
        "vendor_written": False,
        "device_runtime_verified": False,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--system", type=Path, required=True)
    parser.add_argument("--vendor", type=Path, default=None)
    parser.add_argument("--model", choices=sorted(MODELS), default=None)
    args = parser.parse_args(argv)
    report = configure(args.checkout, args.system, args.vendor, model=args.model)
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
