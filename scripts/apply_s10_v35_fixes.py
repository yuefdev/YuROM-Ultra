#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Apply and verify all seven One UI 9 Exynos 9820 S10 v35 fix modules in dependency order."""

from __future__ import annotations

import argparse
import errno
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from build_artisan_control import dex_classes, signing_block
from prepare_oneui9_s10_candidate import properties
import s10_audio_effects
import s10_camera_video_features
import s10_display_defaults
import s10_face_unlock
import s10_hw_and_apps
from s10_models import MODELS, ROOT, digest
from s10_pde_storage import verify_configuration as verify_pde_storage
import s10_security_applock
import s10_services_display_frp
import s10_systemui_fixes

STAGE_ORDER = (
    "audio_effects",
    "security_applock",
    "camera_video_features",
    "hw_and_apps",
    "services_display_frp",
    "face_unlock",
    "systemui_fixes",
)

STALE_APK_OAT_DIRS = (
    "system_ext/priv-app/SystemUI",
    "priv-app/SecSettings",
    "priv-app/SamsungCamera",
    "priv-app/SmartManager_v5",
    "priv-app/KmxService",
    "priv-app/BioFaceService",
)

PATCHED_STOCK_APKS = (
    "priv-app/SecSettings/SecSettings.apk",
    "priv-app/KmxService/KmxService.apk",
    "priv-app/SamsungCamera/SamsungCamera.apk",
    "priv-app/SmartManager_v5/SmartManager_v5.apk",
    "system_ext/priv-app/SystemUI/SystemUI.apk",
)

DEX_STORED_ARCHIVES = PATCHED_STOCK_APKS + (
    s10_face_unlock.APK_REL,
    "framework/framework.jar",
    "framework/services.jar",
)

ADDED_APKS_WITH_STATIC_NAMES = (
    "priv-app/SAppLock/SAppLock.apk",
    "priv-app/HealthServicePAR/HealthServicePAR.apk",
    "app/VideoEditorLite_Dream_N/VideoEditorLite_Dream_N.apk",
    "app/VideoTrimmer/VideoTrimmer.apk",
    "priv-app/BioFaceService/BioFaceService.apk",
    "priv-app/GameOptimizingService/GameOptimizingService.apk",
    "priv-app/GameTools_Dream/GameTools_Dream.apk",
    "app/SmartCapture/SmartCapture.apk",
    "priv-app/DigitalWellbeing/DigitalWellbeing.apk",
    "priv-app/PhotoEditor_Full/PhotoEditor_Full.apk",
    "priv-app/Routines/Routines.apk",
)

OAT_CACHE_SUFFIXES = (".odex", ".vdex", ".art")

DOCUMENTED_LIMITS = {
    "issue_3_strong_integrity": (
        "Default PIF provides BASIC / spoofed Build props; STRONG/hardware-backed DEVICE integrity "
        "requires user-supplied unrevoked keybox XML in Settings.Secure 'unica_keybox_data' plus "
        "persist.sys.unica.keybox=true."
    ),
    "issue_8_face_unlock_device_validation": (
        "The legacy face Binder/HIDL adapter is host-verified. Camera, TEE, enrolment and keyguard "
        "behaviour still require a device test; S10 face remains a weak biometric."
    ),
    "issue_13_s26_3b_llm": (
        "S26-only 3B LLM / NPU flags are disabled on Exynos 9820; locally backed PhotoEditor TFLite features remain active."
    ),
    "issue_15_niceshot": (
        "NiceShot APK is absent across local inputs; Samsung SmartCapture provides core screenshot/editing."
    ),
    "issue_19a_v4a_apk": (
        "libv4a_re.so (32/64-bit) and audio_effects XMLs are always configured; ViperFX-RE.apk is staged when supplied via --v4a-apk or unica/mods/v4a/ViperFX-RE.apk."
    ),
    "issue_19b_nexmon_monitor_injection": (
        "Unsupported out-of-box: Exynos 9820 kernel disables CFG80211_WEXT and MAC80211, bcmdhd_101_16 TX is Ethernet-only, and upstream Nexmon lacks BCM4375 B1 PCIe patches."
    ),
}

_UNSET = object()


def _assert_regular_dir(path: Path, label: str) -> None:
    if path.is_symlink() or not path.is_dir():
        raise RuntimeError(f"Expected non-symlink directory for {label}: {path}")


def _assert_no_symlink_chain(path: Path, root: Path, label: str) -> None:
    cur = path
    while True:
        if cur.is_symlink():
            raise RuntimeError(f"Symlink not allowed in {label}: {cur}")
        if cur == root or cur == cur.parent:
            break
        cur = cur.parent


def resolve_targets(
    *,
    candidate: Path | None = None,
    system: Path | None = None,
    vendor: Path | None = None,
) -> tuple[Path, Path, Path | None]:
    """Resolve and validate (system, vendor, manifest_path) from --candidate or --system/--vendor."""
    if candidate is not None:
        if system is not None or vendor is not None:
            raise ValueError("Specify either --candidate or --system/--vendor, not both")
        _assert_regular_dir(candidate, "candidate")
        sys_dir = candidate / "tree/system"
        vnd_dir = candidate / "vendor"
        _assert_regular_dir(candidate / "tree", "candidate/tree")
        _assert_regular_dir(sys_dir, "candidate/tree/system")
        _assert_regular_dir(vnd_dir, "candidate/vendor")
        manifest_path = candidate / "input.json"
        if manifest_path.is_symlink():
            raise RuntimeError(f"Symlink manifest not allowed: {manifest_path}")
        return sys_dir, vnd_dir, (manifest_path if manifest_path.is_file() else None)

    if system is None:
        raise ValueError("Either --candidate or --system is required")
    _assert_regular_dir(system, "system")
    resolved_vendor = vendor if vendor is not None else s10_services_display_frp.resolve_vendor_dir(system, None)
    _assert_regular_dir(resolved_vendor, "vendor")
    return system, resolved_vendor, None


def _preflight(
    checkout: Path,
    system: Path,
    vendor: Path,
    *,
    stock_system: Path,
    g970_system: Path,
    v4a_apk: Path | None,
) -> str:
    _assert_regular_dir(checkout, "checkout")
    _assert_regular_dir(stock_system, "stock_system")
    _assert_regular_dir(g970_system, "g970_system")

    tools = checkout / "out/host-tools/android-sdk-36/build-tools/android-16"
    for tool in (tools / "zipalign", tools / "aapt", tools / "aapt2", tools / "apksigner",
                 Path("/usr/bin/baksmali"), Path("/usr/bin/smali"), Path("/usr/bin/java"), Path("/usr/bin/javac"),
                 checkout / s10_face_unlock.SOURCE_REL,
                 checkout / "security/aosp_platform.pk8", checkout / "security/aosp_platform.x509.pem",
                 checkout / "out/host-tools/android-sdk-36/platform/android-36-ext19/android.jar",
                 tools / "lib/d8.jar"):
        if not tool.is_file():
            raise RuntimeError(f"Required build tool missing: {tool}")
    s10_hw_and_apps._secilc_tool(checkout)

    sys_prop = system / "build.prop"
    vnd_prop = vendor / "build.prop"
    _assert_no_symlink_chain(sys_prop, system, "system/build.prop")
    _assert_no_symlink_chain(vnd_prop, vendor, "vendor/build.prop")
    if not sys_prop.is_file() or not vnd_prop.is_file():
        raise RuntimeError("Missing regular system/build.prop or vendor/build.prop")

    hw = properties(vnd_prop)
    sys_props = properties(sys_prop)
    model = hw.get("ro.product.vendor.model", [])
    if (
        hw.get("ro.board.platform") != ["universal9820"]
        or len(model) != 1
        or model[0] not in MODELS
        or sys_props.get("ro.build.version.sdk") != ["37"]
    ):
        raise RuntimeError("Expected SDK 37 Exynos 9820 S10 target")

    if v4a_apk is not None:
        if v4a_apk.is_symlink() or not v4a_apk.is_file():
            raise RuntimeError(f"Expected regular non-symlink V4A APK: {v4a_apk}")
        s10_audio_effects._validate_apk_file(v4a_apk)

    return model[0]


def clean_stale_oat_caches(system: Path, *, targets: tuple[str, ...] = STALE_APK_OAT_DIRS) -> list[str]:
    """Remove stale ART oat/vdex/art caches next to DEX-modified APKs safely and idempotently."""
    removed: list[str] = []
    for rel_dir in targets:
        pkg_dir = system / rel_dir
        _assert_no_symlink_chain(pkg_dir, system, rel_dir)
        oat_dir = pkg_dir / "oat"
        if not oat_dir.exists() and not oat_dir.is_symlink():
            continue
        if oat_dir.is_symlink() or not oat_dir.is_dir():
            raise RuntimeError(f"Refusing symlink or non-directory oat cache: {oat_dir}")

        for abi in ("arm64", "arm"):
            abi_dir = oat_dir / abi
            if not abi_dir.exists() and not abi_dir.is_symlink():
                continue
            if abi_dir.is_symlink() or not abi_dir.is_dir():
                raise RuntimeError(f"Refusing symlink or non-directory oat ABI dir: {abi_dir}")
            for entry in sorted(abi_dir.iterdir()):
                if entry.is_symlink():
                    raise RuntimeError(f"Refusing symlink inside oat cache: {entry}")
                if entry.is_file() and entry.suffix in OAT_CACHE_SUFFIXES:
                    rel = str(entry.relative_to(system))
                    entry.unlink()
                    removed.append(rel)

            if abi_dir.is_dir() and not any(abi_dir.iterdir()):
                abi_dir.rmdir()

        if oat_dir.is_dir() and not any(oat_dir.iterdir()):
            oat_dir.rmdir()

    return removed


def _verify_sepolicy_bundle(checkout: Path, system: Path, vendor: Path) -> dict:
    secilc = s10_hw_and_apps._secilc_tool(checkout)
    inputs = s10_hw_and_apps._sepolicy_inputs(system, vendor)
    vendor_selinux = vendor / "etc/selinux"
    precompiled = vendor_selinux / "precompiled_sepolicy"
    if precompiled.is_symlink() or not precompiled.is_file():
        raise RuntimeError(f"Missing precompiled_sepolicy: {precompiled}")

    with tempfile.TemporaryDirectory(prefix="s10-v35-sepolicy-") as tmp_dir:
        out_bin = Path(tmp_dir) / "sepolicy.bin"
        cmd = [secilc, "-m", "-M", "true", "-G", "-c", "31", "-f", "/dev/null", "-N", "-o", str(out_bin)]
        cmd.extend(str(p) for p in inputs)
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(f"secilc -N compilation failed: {res.stderr.strip()}")

        checkpolicy = Path("/opt/selinux-tools/checkpolicy/checkpolicy")
        checkpolicy_rc: int | None = None
        if checkpolicy.is_file():
            env = {**os.environ, "LD_LIBRARY_PATH": "/opt/selinux-tools/libsepol/src"}
            cp_res = subprocess.run(
                [str(checkpolicy), "-M", "-b", "-F", "-o", "/dev/null", str(out_bin)],
                capture_output=True,
                text=True,
                env=env,
            )
            if cp_res.returncode != 0:
                raise RuntimeError(f"checkpolicy verification failed: {cp_res.stderr.strip()}")
            checkpolicy_rc = cp_res.returncode

    for part, rel in (
        ("plat", "etc/selinux/plat_sepolicy_and_mapping.sha256"),
        ("system_ext", "system_ext/etc/selinux/system_ext_sepolicy_and_mapping.sha256"),
        ("product", "product/etc/selinux/product_sepolicy_and_mapping.sha256"),
    ):
        src = system / rel
        dst = vendor_selinux / f"precompiled_sepolicy.{part}_sepolicy_and_mapping.sha256"
        if src.is_file():
            if not dst.is_file() or src.read_bytes() != dst.read_bytes():
                raise RuntimeError(f"Precompiled sepolicy sha256 sidecar out of sync for {part}")

    return {
        "secilc_n_rc": res.returncode,
        "checkpolicy_rc": checkpolicy_rc,
        "precompiled_sepolicy_sha256": digest(precompiled),
    }


def _verify_cross_module_dex_links(system: Path) -> dict:
    fw_path = system / "framework/framework.jar"
    svc_path = system / "framework/services.jar"
    with zipfile.ZipFile(fw_path) as zf:
        fw_classes: set[str] = set()
        has_bypass_sym = False
        for name in zf.namelist():
            if re.fullmatch(r"classes\d*\.dex", name):
                raw = zf.read(name)
                fw_classes.update(dex_classes(raw))
                if b"shouldBypassTaskPermission" in raw:
                    has_bypass_sym = True
    for cls in (
        "Lio/mesalabs/unica/PlayIntegrityHooks;",
        "Lio/mesalabs/unica/KeyboxImitationHooks;",
        "Lio/mesalabs/unica/KnoxPatchHooks;",
    ):
        if cls not in fw_classes:
            raise RuntimeError(f"Missing UN1CA class in framework.jar: {cls}")
    if not has_bypass_sym:
        raise RuntimeError("PlayIntegrityHooks missing shouldBypassTaskPermission symbol in framework.jar")

    with zipfile.ZipFile(svc_path) as zf:
        atms_entries: list[str] = []
        ce_entries: list[str] = []
        atms_has_refs = False
        for name in zf.namelist():
            if not re.fullmatch(r"classes\d*\.dex", name):
                continue
            raw = zf.read(name)
            classes = dex_classes(raw)
            if s10_services_display_frp.OWNER_ATMS in classes:
                atms_entries.append(name)
                if b"Lio/mesalabs/unica/PlayIntegrityHooks;" in raw and b"shouldBypassTaskPermission" in raw:
                    atms_has_refs = True
            if s10_services_display_frp.OWNER_CE_STORAGE in classes:
                ce_entries.append(name)
    if len(atms_entries) != 1 or not atms_has_refs:
        raise RuntimeError(
            f"services.jar ATMS missing PlayIntegrityHooks shouldBypassTaskPermission refs (dexes={atms_entries}, has_refs={atms_has_refs})"
        )
    if len(ce_entries) != 1:
        raise RuntimeError(f"Expected StorageManagerInternalImpl in 1 services.jar DEX, found {ce_entries}")

    with tempfile.TemporaryDirectory(prefix="s10-v35-ce-") as tmp_dir:
        smali_dir = Path(tmp_dir) / "smali"
        for dex_name in dict.fromkeys((atms_entries[0], ce_entries[0])):
            subprocess.run(
                ["baksmali", "d", "--debug-info", "false", "-l", "-j", "4", "-o", str(smali_dir), f"{svc_path}/{dex_name}"],
                check=True,
                capture_output=True,
                text=True,
            )
        atms_smali = (smali_dir / s10_services_display_frp._owner_rel_smali(s10_services_display_frp.OWNER_ATMS)).read_text()
        if atms_smali.count(s10_services_display_frp.PIF_MARKER) < 2:
            raise RuntimeError("services.jar ATMS missing PlayIntegrityHooks;->shouldBypassTaskPermission call in both guarded methods")
        ce_smali = (smali_dir / s10_services_display_frp._owner_rel_smali(s10_services_display_frp.OWNER_CE_STORAGE)).read_text()
        if 'const-string p2, "!"' not in ce_smali:
            raise RuntimeError("s10_ce_storage legacy-HAT '!' sentinel missing in services.jar")

    return {
        "framework_unica_classes_verified": True,
        "services_atms_pif_link_verified": True,
        "services_ce_storage_sentinel_verified": True,
    }


def verify_combined_state(
    checkout: Path,
    system: Path,
    vendor: Path,
    *,
    v4a_apk_staged: bool = False,
    expected_display_defaults: dict[str, str] | None = None,
    require_face_unlock: bool = True,
) -> dict:
    """Verify all seven stages; historical candidates may explicitly use the six-stage contract."""
    tools = checkout / "out/host-tools/android-sdk-36/build-tools/android-16"
    zipalign = tools / "zipalign"

    for rel in DEX_STORED_ARCHIVES:
        if rel == s10_face_unlock.APK_REL and not require_face_unlock:
            continue  # Historical six-stage references contain the unadapted APK.
        path = system / rel
        _assert_no_symlink_chain(path, system, rel)
        if not path.is_file():
            raise RuntimeError(f"Missing target archive: {rel}")
        with zipfile.ZipFile(path) as zf:
            bad = zf.testzip()
            if bad is not None:
                raise RuntimeError(f"Corrupt ZIP entry {bad} in {rel}")
            for zi in zf.infolist():
                if re.fullmatch(r"classes\d*\.dex", zi.filename) and zi.compress_type != zipfile.ZIP_STORED:
                    raise RuntimeError(f"Expected uncompressed ZIP_STORED DEX in {rel}: {zi.filename}")

    for rel in PATCHED_STOCK_APKS:
        apk_path = system / rel
        subprocess.run([str(zipalign), "-c", "-p", "4", str(apk_path)], check=True, capture_output=True)
        if not signing_block(apk_path.read_bytes()):
            raise RuntimeError(f"OEM APK Signing Block 42 missing on {rel}")

    added_apks = list(ADDED_APKS_WITH_STATIC_NAMES)
    if (system / "app/GameHome/GameHome.apk").is_file():
        added_apks.append("app/GameHome/GameHome.apk")
    elif (system / "priv-app/GameHome/GameHome.apk").is_file():
        added_apks.append("priv-app/GameHome/GameHome.apk")
    else:
        raise RuntimeError("Missing installed GameHome.apk")
    for rel in added_apks:
        apk_path = system / rel
        if not apk_path.is_file() or apk_path.is_symlink():
            raise RuntimeError(f"Missing installed APK: {rel}")
        subprocess.run([str(zipalign), "-c", "4", str(apk_path)], check=True, capture_output=True)

    if expected_display_defaults:
        for rel, expected_sha in expected_display_defaults.items():
            p = system / rel
            if not p.is_file() or p.is_symlink() or digest(p) != expected_sha:
                raise RuntimeError(f"s10_display_defaults payload changed unexpectedly: {rel}")

    ff_root = ET.fromstring((system / "etc/floating_feature.xml").read_text(encoding="utf-8"))
    if ff_root.tag != "SecFloatingFeatureSet":
        raise RuntimeError("Unexpected floating_feature.xml root")
    if "smart_scan.samsung" not in (ff_root.findtext("SEC_FLOATING_FEATURE_CAMERA_CONFIG_VENDOR_LIB_INFO") or ""):
        raise RuntimeError("smart_scan.samsung missing from floating_feature.xml")
    if ff_root.findtext("SEC_FLOATING_FEATURE_LCD_CONFIG_HFR_MODE") != "0":
        raise RuntimeError("60 Hz HFR mode altered in floating_feature.xml")
    if ff_root.find("SEC_FLOATING_FEATURE_GENAI_CONFIG_FOUNDATION_MODEL") is not None:
        raise RuntimeError("S26 3B foundation model flag still present in floating_feature.xml")

    allow_root = ET.fromstring((system / "etc/sysconfig/allowed-system-preload-apps.xml").read_text(encoding="utf-8"))
    pkgs = [n.get("package") for n in allow_root if n.tag == "allowed-system-preload"]
    if pkgs.count(s10_security_applock.APPLOCK_PACKAGE) != 1:
        raise RuntimeError(f"Expected 1 AppLock entry in allowed-system-preload-apps.xml, found {pkgs.count(s10_security_applock.APPLOCK_PACKAGE)}")
    if v4a_apk_staged and pkgs.count(s10_audio_effects.V4A_PACKAGE) != 1:
        raise RuntimeError(f"Expected 1 V4A entry in allowed-system-preload-apps.xml, found {pkgs.count(s10_audio_effects.V4A_PACKAGE)}")

    sys_props = properties(system / "build.prop")
    vnd_props = properties(vendor / "build.prop")
    prd_props = properties(system / "product/etc/build.prop")
    expected_sys = {
        **s10_audio_effects.TARGET_PROPS,
        **s10_security_applock.SYSTEM_PROPERTIES,
        **s10_services_display_frp.SYSTEM_ABI_PROPS,
        "ro.telephony.iwlan_operation_mode": "legacy",
    }
    for k, v in expected_sys.items():
        if sys_props.get(k) != [v]:
            raise RuntimeError(f"system/build.prop mismatch for {k}: {sys_props.get(k)} != {[v]}")
    if prd_props.get("ro.frp.pst") != [""] or vnd_props.get("ro.frp.pst") != [""]:
        raise RuntimeError("ro.frp.pst was not cleared in product and vendor build.prop")
    if vnd_props.get("vendor.sec.rild.libpath") != ["/vendor/lib64/libsec-ril.so"]:
        raise RuntimeError(f"Unexpected vendor.sec.rild.libpath: {vnd_props.get('vendor.sec.rild.libpath')}")

    for etc_dir in (system / "etc", system / "system_ext/etc", system / "product/etc", vendor / "etc"):
        if not etc_dir.is_dir():
            continue
        for pub_cfg in sorted(etc_dir.glob("public.libraries-*.txt")):
            company = pub_cfg.name[len("public.libraries-"):-len(".txt")]
            for raw_line in pub_cfg.read_text(encoding="utf-8").splitlines():
                s = raw_line.strip()
                if not s or s.startswith("#"):
                    continue
                libname = s.split()[0]
                if not (libname.startswith("lib") and libname.endswith(f".{company}.so")):
                    raise RuntimeError(f"Invalid libnativeloader entry {libname!r} in {pub_cfg}")

    dex_links = _verify_cross_module_dex_links(system)
    sepolicy = _verify_sepolicy_bundle(checkout, system, vendor)
    face_unlock = s10_face_unlock.verify(checkout, system, vendor) if require_face_unlock else None
    return {
        "face_unlock": face_unlock,
        "dex_links": dex_links,
        "sepolicy": sepolicy,
        "zipalign_and_oem_sigs_verified": len(PATCHED_STOCK_APKS),
        "added_apks_zipalign_verified": len(added_apks),
        "preload_allowlist_entries": len(pkgs),
    }


def apply_v35_fixes(
    checkout: Path | str,
    system: Path | str,
    vendor: Path | str | None = None,
    *,
    stock_system: Path | str | None = None,
    g970_system: Path | str | None = None,
    firmware_apps_dir: Path | str | None | object = _UNSET,
    r34_apk_dir: Path | str | None | object = _UNSET,
    kernel_dir: Path | str | None | object = _UNSET,
    v4a_apk: Path | str | None = None,
    reconcile_webview: bool = True,
    clean_stale_oat: bool = True,
    verify: bool = True,
) -> dict:
    """Apply all seven S10 v35 fix modules, optional stale OAT cleanup, and cross-module verification."""
    os.environ.setdefault("JAVA_TOOL_OPTIONS", "-Xmx1024m -Xms64m")
    checkout_path = Path(checkout)
    system_path = Path(system)
    vendor_path = Path(vendor) if vendor is not None else s10_services_display_frp.resolve_vendor_dir(system_path, None)
    protected = (checkout_path / s10_face_unlock.READ_ONLY_REL).resolve()
    if any(p.resolve().is_relative_to(base) for p in (system_path, vendor_path)
           for base in {protected, (ROOT / s10_face_unlock.READ_ONLY_REL).resolve()}):
        raise ValueError("The r36 reference candidate is read-only; stage a copy first")
    stock_path = Path(stock_system) if stock_system is not None else (checkout_path / s10_camera_video_features.DEFAULT_STOCK_REL)
    g970_path = Path(g970_system) if g970_system is not None else (checkout_path / "out/inputs/sm-g970f-hwc2/tree/system")
    v4a_path = Path(v4a_apk) if v4a_apk is not None else None

    if firmware_apps_dir is _UNSET:
        cand_fw = checkout_path / "out/inputs/samsung-firmware-apps-v1"
        fw_apps_path = cand_fw if cand_fw.is_dir() else None
    else:
        fw_apps_path = Path(firmware_apps_dir) if firmware_apps_dir is not None else None

    if r34_apk_dir is _UNSET:
        cand_r34 = Path("/mnt/e/YuROM-r33-work/r34/apk")
        r34_path = cand_r34 if cand_r34.is_dir() else None
    else:
        r34_path = Path(r34_apk_dir) if r34_apk_dir is not None else None

    if kernel_dir is _UNSET:
        cand_kern = Path("/opt/s10-kernel-ksun")
        kern_path = cand_kern if cand_kern.is_dir() else None
    else:
        kern_path = Path(kernel_dir) if kernel_dir is not None else None

    model = _preflight(
        checkout_path,
        system_path,
        vendor_path,
        stock_system=stock_path,
        g970_system=g970_path,
        v4a_apk=v4a_path,
    )

    display_defaults_before = {
        rel: digest(system_path / rel)
        for rel in s10_display_defaults.FILES.values()
        if (system_path / rel).is_file() and not (system_path / rel).is_symlink()
    }

    audio_report = s10_audio_effects.configure(
        system_path,
        vendor_path,
        repo_root=checkout_path,
        v4a_apk=v4a_path,
    )
    security_report = s10_security_applock.configure(
        checkout_path,
        system_path,
        vendor_path,
    )
    cam_video_report = s10_camera_video_features.configure(
        checkout_path,
        system_path,
        vendor_path,
        stock_system=stock_path,
    )
    hw_apps_report = s10_hw_and_apps.configure_s10_hw_and_apps(
        checkout_path,
        system_path,
        vendor_path,
        g970_system=g970_path,
        firmware_apps_dir=fw_apps_path,
        r34_apk_dir=r34_path,
        kernel_dir=kern_path,
    )
    services_report = s10_services_display_frp.configure(
        checkout_path,
        system_path,
        vendor_path,
        reconcile_webview=reconcile_webview,
    )
    face_report = s10_face_unlock.configure(checkout_path, system_path, vendor_path, stock_system=g970_path)
    hw_apps_report["face_unlock"]["services_jar_has_s10_face_hal_bridge"] = face_report["bridge_installed"]
    hw_apps_report["face_unlock"]["requires_services_jar_face_bridge"] = not face_report["bridge_installed"]
    systemui_report = s10_systemui_fixes.configure(
        checkout_path,
        system_path,
        vendor_path,
    )

    stale_oat_removed = clean_stale_oat_caches(system_path) if clean_stale_oat else []

    verification = (
        verify_combined_state(
            checkout_path,
            system_path,
            vendor_path,
            v4a_apk_staged=bool(audio_report.get("v4a_apk_staged")),
            expected_display_defaults=display_defaults_before or None,
        )
        if verify
        else None
    )

    return {
        "schema": 1,
        "model": model,
        "stage_order": list(STAGE_ORDER),
        "clean_stale_oat": clean_stale_oat,
        "stale_oat_removed": stale_oat_removed,
        "modules": {
            "audio_effects": audio_report,
            "security_applock": security_report,
            "camera_video_features": cam_video_report,
            "hw_and_apps": hw_apps_report,
            "services_display_frp": services_report,
            "face_unlock": face_report,
            "systemui_fixes": systemui_report,
        },
        "verification": verification,
        "documented_limits": dict(DOCUMENTED_LIMITS),
    }


def update_candidate_manifest(
    system: Path,
    vendor: Path,
    metadata: dict,
    report: dict,
    *,
    parent_candidate: str | None = None,
) -> dict:
    """Refresh existing file digests in input.json and embed the consolidated s10_v35_fixes summary."""
    for key, integration in metadata.items():
        if key == "s10_v35_fixes" or not isinstance(integration, dict):
            continue
        files_map = integration.get("files")
        if isinstance(files_map, dict):
            for relative in list(files_map):
                target = system / relative
                if target.is_file() and not target.is_symlink():
                    files_map[relative] = digest(target)
        vendor_map = integration.get("vendor_files")
        if isinstance(vendor_map, dict):
            for relative in list(vendor_map):
                target = vendor / relative
                if target.is_file() and not target.is_symlink():
                    vendor_map[relative] = digest(target)

    if isinstance(metadata.get("s10_settings_branding"), dict):
        metadata["s10_settings_branding"]["settings_sha256"] = digest(system / "priv-app/SecSettings/SecSettings.apk")
    if isinstance(metadata.get("samsung_camera_integration"), dict):
        metadata["samsung_camera_integration"]["apk_sha256"] = digest(system / "priv-app/SamsungCamera/SamsungCamera.apk")

    precompiled = vendor / "etc/selinux/precompiled_sepolicy"
    if precompiled.is_file():
        metadata["binary_policy_sha256"] = digest(precompiled)
    if parent_candidate is not None:
        metadata["parent_candidate"] = parent_candidate

    if "s10_pde_storage" in metadata:
        verify_pde_storage(system, metadata)

    modules = report["modules"]
    metadata["s10_face_unlock"] = {
        "schema": modules["face_unlock"]["schema"],
        "bridge_installed": modules["face_unlock"]["bridge_installed"],
        "device_runtime_verified": modules["face_unlock"]["device_runtime_verified"],
        "files": dict(modules["face_unlock"]["files"]),
        "vendor_files": dict(modules["face_unlock"]["vendor_files"]),
        "verification": modules["face_unlock"]["verification"],
    }
    metadata["s10_v35_fixes"] = {
        "schema": report["schema"],
        "stage_order": report["stage_order"],
        "clean_stale_oat": report["clean_stale_oat"],
        "stale_oat_removed": report["stale_oat_removed"],
        "v4a_apk_staged": modules["audio_effects"]["v4a_apk_staged"],
        "applock_enabled": modules["security_applock"]["applock_enabled"],
        "pif_tier": modules["security_applock"]["pif_out_of_the_box"]["tier"],
        "face_unlock_native_restored": True,
        "face_unlock_requires_services_bridge": not modules["face_unlock"]["bridge_installed"],
        "face_unlock_device_runtime_verified": modules["face_unlock"]["device_runtime_verified"],
        "nexmon_supported_out_of_box": modules["hw_and_apps"]["nexmon"]["supported_out_of_box"],
        "webview_status": modules["services_display_frp"]["webview"]["status"],
        "verification": report["verification"],
        "files": {
            "framework/framework.jar": digest(system / "framework/framework.jar"),
            "framework/services.jar": digest(system / "framework/services.jar"),
            s10_face_unlock.APK_REL: digest(system / s10_face_unlock.APK_REL),
            s10_face_unlock.DEFAULT_PERMISSIONS_REL: digest(system / s10_face_unlock.DEFAULT_PERMISSIONS_REL),
            "priv-app/SecSettings/SecSettings.apk": digest(system / "priv-app/SecSettings/SecSettings.apk"),
            "priv-app/SamsungCamera/SamsungCamera.apk": digest(system / "priv-app/SamsungCamera/SamsungCamera.apk"),
            "priv-app/SmartManager_v5/SmartManager_v5.apk": digest(system / "priv-app/SmartManager_v5/SmartManager_v5.apk"),
            "system_ext/priv-app/SystemUI/SystemUI.apk": digest(system / "system_ext/priv-app/SystemUI/SystemUI.apk"),
            "build.prop": digest(system / "build.prop"),
            "etc/floating_feature.xml": digest(system / "etc/floating_feature.xml"),
            "etc/sysconfig/allowed-system-preload-apps.xml": digest(system / "etc/sysconfig/allowed-system-preload-apps.xml"),
        },
        "vendor_files": {
            "build.prop": digest(vendor / "build.prop"),
            "etc/vintf/manifest.xml": digest(vendor / "etc/vintf/manifest.xml"),
            "etc/selinux/precompiled_sepolicy": digest(precompiled),
        },
        "documented_limits": report["documented_limits"],
    }
    return metadata


def _normalize_errno_exit(exc: OSError) -> int:
    return exc.errno if exc.errno in (errno.EACCES, errno.ENOENT) else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path, default=ROOT)
    parser.add_argument("--candidate", type=Path, default=None, help="Candidate root containing tree/system, vendor, and optional input.json")
    parser.add_argument("--system", type=Path, default=None, help="Target system directory (when not using --candidate)")
    parser.add_argument("--vendor", type=Path, default=None, help="Target vendor directory (when not using --candidate)")
    parser.add_argument("--stock-system", type=Path, default=None, help="G975F HWC2 stock system tree")
    parser.add_argument("--g970-system", type=Path, default=None, help="G970F HWC2 stock system tree")
    parser.add_argument("--r34-apk-dir", type=Path, default=None, help="Optional SDK 37 r34 APK directory")
    parser.add_argument("--v4a-apk", type=Path, default=None, help="Optional ViperFX-RE.apk to preload")
    parser.add_argument("--skip-webview", action="store_true", help="Skip WebViewGoogle64 dual-ABI reconciliation")
    parser.add_argument("--keep-stale-oat", action="store_true", help="Do not delete stale oat/arm64 caches next to DEX-modified APKs")
    parser.add_argument("--skip-verify", action="store_true", help="Skip post-apply cross-module/SELinux verification")
    parser.add_argument("--no-update-manifest", action="store_true", help="Do not update candidate input.json")
    parser.add_argument("--parent-candidate", type=str, default=None, help="Optional parent_candidate name to record in input.json")
    parser.add_argument("--report", type=Path, default=None, help="Optional path to write full consolidated JSON report")
    args = parser.parse_args(argv)

    system, vendor, manifest_path = resolve_targets(
        candidate=args.candidate,
        system=args.system,
        vendor=args.vendor,
    )
    r34_arg = args.r34_apk_dir if args.r34_apk_dir is not None else _UNSET
    report = apply_v35_fixes(
        args.checkout,
        system,
        vendor,
        stock_system=args.stock_system,
        g970_system=args.g970_system,
        r34_apk_dir=r34_arg,
        v4a_apk=args.v4a_apk,
        reconcile_webview=not args.skip_webview,
        clean_stale_oat=not args.keep_stale_oat,
        verify=not args.skip_verify,
    )

    if manifest_path is not None and not args.no_update_manifest:
        metadata = json.loads(manifest_path.read_text(encoding="utf-8"))
        update_candidate_manifest(
            system,
            vendor,
            metadata,
            report,
            parent_candidate=args.parent_candidate,
        )
        manifest_path.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")

    payload = json.dumps(report, indent=2) + "\n"
    if args.report is not None:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(payload, encoding="utf-8")
    print(payload, end="")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except OSError as exc:
        print(f"apply_s10_v35_fixes error: {exc}", file=sys.stderr)
        raise SystemExit(_normalize_errno_exit(exc))
