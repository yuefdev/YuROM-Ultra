#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Restore the signed SDK 37 tethering provider and native S10 Hotspot/USB tethering config."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile

from prepare_oneui9_s10_candidate import properties
from s10_audio_effects import _update_allowed_preloads_xml
from s10_face_unlock import ROOT, READ_ONLY_REL
import s10_hw_and_apps as hw
from s10_models import digest
from s10_modern_camera import replace_file

PACKAGE = "com.google.android.networkstack.tethering"
OVERLAY_PACKAGE = "com.google.android.networkstack.tethering.overlay"
APK_SHA256 = "0f44994a1f6ec21e005bf6cdab68c6f50430020a49d4c7a2ac86ead14ca5bcde"
SIGNER_SHA256 = "5fa42212ad403e22dd6efe75f3f31184051fef744c0b05be5c73edf60bf62c1e"
APK = "priv-app/TetheringGoogle/TetheringGoogle.apk"
PERMISSIONS = "etc/permissions/privapp-permissions-com.google.android.networkstack.tethering.xml"
ALLOWLIST = "etc/sysconfig/allowed-system-preload-apps.xml"
PRIVILEGED = (
    "BLUETOOTH_PRIVILEGED", "INTERACT_ACROSS_USERS", "MANAGE_USB", "MANAGE_USERS",
    "MODIFY_PHONE_STATE", "READ_NETWORK_USAGE_HISTORY", "TETHER_PRIVILEGED",
    "UPDATE_APP_OPS_STATS", "UPDATE_DEVICE_STATS",
)

DONOR_SOFTAP_OVERLAYS = (
    "product/overlay/SoftapOverlay",
    "product/overlay/SoftapOverlayQC",
)
VENDOR_STOCK_SOFTAP = "overlay/SoftapOverlay/SoftapOverlay.apk"
VENDOR_TETHERING_OVERLAY = "overlay/TetheringGoogleOverlay/TetheringGoogleOverlay.apk"
VENDOR_LEGACY_TETHERING_RC = "etc/init/11-s10-tethering.rc"
OVERLAY_SOURCE_REL = "target/beyond1lte/oneui9/installer/tethering-hotfix/overlays/TetheringGoogleOverlay"

PROP_MARKER = "# YuROM: S10 tethering and SoftAp properties"
PROP_LINES = (
    "vendor.wifiap.isolate              u:object_r:vendor_wifi_prop:s0",
    "vendor.wifiap.sar                  u:object_r:vendor_wifi_prop:s0",
    "vendor.wifiap.wps_state            u:object_r:vendor_wifi_prop:s0",
)
PROP_BLOCK = PROP_MARKER + "\n" + "\n".join(PROP_LINES) + "\n"

CIL_MARKER = "; YuROM: S10 tethering and SoftAp rules"
CIL_LINES = (
    "(allow macloader exported_wifi_prop_31_0 (file (read getattr map open)))",
    "(allow macloader exported_wifi_prop_31_0 (property_service (set)))",
    "(allow hal_wifi_default exported_wifi_prop_31_0 (file (read getattr map open)))",
    "(allow hal_wifi_hostapd_default vendor_wifi_prop (file (read getattr map open)))",
    "(allow vendor_init exported_wifi_prop_31_0 (file (read getattr map open)))",
    "(allow vendor_init exported_wifi_prop_31_0 (property_service (set)))",
)
CIL_BLOCK = CIL_MARKER + "\n" + "\n".join(CIL_LINES) + "\n"

VENDOR_OVERLAY_CONTEXT = b"u:object_r:vendor_overlay_file:s0\x00"


def _assert_not_read_only(checkout: Path, *paths: Path) -> None:
    ro_roots = (ROOT / READ_ONLY_REL, checkout / READ_ONLY_REL)
    for target in paths:
        resolved = target.resolve()
        for ro in ro_roots:
            if resolved.is_relative_to(ro.resolve()):
                raise ValueError(f"Refusing to mutate read-only reference tree: {target}")


def _assert_safe_under(path: Path, root: Path, label: str) -> None:
    if path.is_symlink():
        raise ValueError(f"Symlink not allowed for {label}: {path}")
    for parent in path.parents:
        if parent == root:
            break
        if parent.is_relative_to(root) and parent.is_symlink():
            raise ValueError(f"Symlink parent not allowed for {label}: {parent}")


def configure(checkout, system):
    checkout, system = Path(checkout), Path(system)
    source = checkout / "out/inputs/tethering-google-seventeen-v1/TetheringGoogle.apk"
    if source.is_symlink() or not source.is_file() or digest(source) != APK_SHA256:
        raise RuntimeError("The pinned SDK 37 tethering APK is required")
    destination = system / APK
    permissions = system / PERMISSIONS
    if any((system / "priv-app" / name).exists() for name in ("TetheringGoogle", "Tethering", "InProcessTethering")) or permissions.exists():
        raise RuntimeError("An existing tethering provider must not be overwritten")
    if properties(system / "build.prop").get("ro.build.version.sdk") != ["37"]:
        raise RuntimeError("The tethering provider requires the reviewed SDK 37 platform")
    allowed = ET.parse(system / ALLOWLIST).getroot()
    if not any(node.get("package") == PACKAGE for node in allowed.findall("allowed-system-preload")):
        raise RuntimeError("The platform does not allow the tethering provider")
    reference = system / "priv-app/NetworkStackGoogle/NetworkStackGoogle.apk"
    permission_reference = system / "etc/permissions/GoogleNetworkStack_permissions.xml"
    if any(path.is_symlink() or not path.is_file() for path in (reference, permission_reference)):
        raise RuntimeError("The existing NetworkStack metadata references are required")
    tools = checkout / "out/host-tools/android-sdk-36/build-tools/android-16"
    for apk in (source, reference):
        signature = subprocess.check_output([str(tools / "apksigner"), "verify", "--print-certs", str(apk)], text=True)
        if re.findall(r"(?m)^Signer #\d+ certificate SHA-256 digest: ([0-9a-f]+)$", signature) != [SIGNER_SHA256]:
            raise RuntimeError("Tethering and NetworkStack must share the verified signer")
    subprocess.run([str(tools / "zipalign"), "-c", "4", str(source)], check=True, capture_output=True)
    with zipfile.ZipFile(source) as archive:
        if archive.testzip() is not None:
            raise RuntimeError("The tethering APK is corrupt")
    xml = ('<?xml version="1.0" encoding="utf-8"?>\n<permissions>\n'
           f'    <privapp-permissions package="{PACKAGE}">\n'
           + ''.join(f'        <permission name="android.permission.{name}"/>\n' for name in PRIVILEGED)
           + '    </privapp-permissions>\n</permissions>\n')
    # Match the original APEX grants; the restored APK lives on the system partition.
    destination.parent.mkdir()
    shutil.copystat(reference.parent, destination.parent)
    os.chown(destination.parent, reference.parent.stat().st_uid, reference.parent.stat().st_gid)
    replace_file(destination, source.read_bytes(), reference)
    replace_file(permissions, xml.encode(), permission_reference)
    return {"package": PACKAGE, "version_code": 37, "apk_unmodified": True,
            "signer_sha256": SIGNER_SHA256, "files": {APK: digest(destination), PERMISSIONS: digest(permissions)}}


def patch_vendor_property_contexts(text: str) -> tuple[str, bool]:
    """Idempotently append S10 vendor.wifiap.* property labels."""
    present = [line in text for line in PROP_LINES]
    has_marker = PROP_MARKER in text
    if all(present):
        return text, False
    if has_marker or any(present):
        raise ValueError("Partially patched vendor_property_contexts for S10 tethering")
    prefix = text if (not text or text.endswith("\n")) else text + "\n"
    return prefix + PROP_BLOCK, True


def patch_vendor_sepolicy_cil(text: str) -> tuple[str, bool]:
    """Idempotently append S10 WiFi/SoftAp tethering SELinux allow rules."""
    present = [line in text for line in CIL_LINES]
    has_marker = CIL_MARKER in text
    if all(present):
        return text, False
    if has_marker or any(present):
        raise ValueError("Partially patched vendor_sepolicy.cil for S10 tethering")
    prefix = text if (not text or text.endswith("\n")) else text + "\n"
    return prefix + CIL_BLOCK, True


def build_tethering_overlay_apk(checkout: Path, system: Path) -> bytes:
    """Compile, zipalign, sign (v2/v3, no v4 idsig), and verify TetheringGoogleOverlay.apk."""
    checkout, system = Path(checkout), Path(system)
    tools = checkout / "out/host-tools/android-sdk-36/build-tools/android-16"
    aapt2 = tools / "aapt2"
    zipalign = tools / "zipalign"
    apksigner_jar = tools / "lib/apksigner.jar"
    fw_res = system / "framework/framework-res.apk"
    key = checkout / "security/aosp_testkey.pk8"
    cert = checkout / "security/aosp_testkey.x509.pem"
    src_dir = checkout / OVERLAY_SOURCE_REL

    for required in (
        aapt2, zipalign, apksigner_jar, fw_res, key, cert,
        src_dir / "AndroidManifest.xml", src_dir / "res/values/config.xml",
    ):
        if not required.is_file():
            raise FileNotFoundError(f"Missing required build input/tool: {required}")

    with tempfile.TemporaryDirectory(prefix="s10-teth-overlay-") as td:
        td_path = Path(td)
        compiled = td_path / "compiled.zip"
        unaligned = td_path / "unaligned.apk"
        aligned = td_path / "aligned.apk"
        subprocess.run([str(aapt2), "compile", "--dir", str(src_dir / "res"), "-o", str(compiled)],
                       check=True, capture_output=True, text=True)
        subprocess.run([
            str(aapt2), "link",
            "--manifest", str(src_dir / "AndroidManifest.xml"),
            "-I", str(fw_res),
            "-o", str(unaligned),
            str(compiled),
        ], check=True, capture_output=True, text=True)
        subprocess.run([str(zipalign), "-f", "-p", "4", str(unaligned), str(aligned)],
                       check=True, capture_output=True, text=True)
        subprocess.run([str(zipalign), "-c", "4", str(aligned)],
                       check=True, capture_output=True, text=True)
        subprocess.run([
            "java", "-jar", str(apksigner_jar), "sign",
            "--key", str(key), "--cert", str(cert),
            "--v4-signing-enabled", "false",
            str(aligned),
        ], check=True, capture_output=True, text=True)
        subprocess.run(["java", "-jar", str(apksigner_jar), "verify", "--verbose", str(aligned)],
                       check=True, capture_output=True, text=True)
        res_dump = subprocess.check_output([str(aapt2), "dump", "resources", str(aligned)], text=True)
        for token in (r"swlan\d", r"ap_br_swlan\d", r"usb\d", r"rndis\d",
                      "config_tether_enable_bpf_offload", "config_tether_usb_functions"):
            if token not in res_dump:
                raise RuntimeError(f"Compiled TetheringGoogleOverlay missing expected token {token!r}")
        if re.search(r"\\\\d", res_dump):
            raise RuntimeError("Double-escaped regex backslash detected in TetheringGoogleOverlay")
        if not re.search(r"config_tether_enable_bpf_offload[\s\S]*?false", res_dump):
            raise RuntimeError("config_tether_enable_bpf_offload must resolve to false")
        if not re.search(r"config_tether_usb_functions[\s\S]*?\b0\b", res_dump):
            raise RuntimeError("config_tether_usb_functions must resolve to 0")
        return aligned.read_bytes()


def verify_native(system: Path, vendor: Path) -> dict:
    """Verify native R37 r7 tethering integration invariants on system and vendor trees."""
    system, vendor = Path(system), Path(vendor)
    provider = system / APK
    perms = system / PERMISSIONS
    if not provider.is_file() or digest(provider) != APK_SHA256:
        raise RuntimeError(f"Missing or mismatched {APK}")
    if not perms.is_file():
        raise RuntimeError(f"Missing {PERMISSIONS}")

    for rel in DONOR_SOFTAP_OVERLAYS:
        if (system / rel).exists() or (system / rel).is_symlink():
            raise RuntimeError(f"Donor S26 SoftAp overlay still present: {rel}")

    stock_softap = vendor / VENDOR_STOCK_SOFTAP
    if not stock_softap.is_file() or stock_softap.is_symlink():
        raise RuntimeError(f"Missing stock vendor SoftAp overlay: {VENDOR_STOCK_SOFTAP}")

    legacy_rc = vendor / VENDOR_LEGACY_TETHERING_RC
    if legacy_rc.exists() or legacy_rc.is_symlink():
        raise RuntimeError(f"Legacy bind-mount RC should not be present in native integration: {VENDOR_LEGACY_TETHERING_RC}")

    overlay = vendor / VENDOR_TETHERING_OVERLAY
    if not overlay.is_file() or overlay.is_symlink():
        raise RuntimeError(f"Missing vendor tethering overlay: {VENDOR_TETHERING_OVERLAY}")
    with zipfile.ZipFile(overlay) as zf:
        if zf.testzip() is not None:
            raise RuntimeError("Vendor TetheringGoogleOverlay.apk is corrupt")

    allowlist_root = ET.parse(system / ALLOWLIST).getroot()
    allowed_pkgs = {node.get("package") for node in allowlist_root.findall("allowed-system-preload")}
    for pkg in (PACKAGE, OVERLAY_PACKAGE):
        if pkg not in allowed_pkgs:
            raise RuntimeError(f"Missing preload allowlist entry: {pkg}")

    prop_text = (vendor / "etc/selinux/vendor_property_contexts").read_text(encoding="utf-8")
    for line in PROP_LINES:
        if line not in prop_text:
            raise RuntimeError(f"Missing vendor_property_contexts rule: {line}")

    cil_text = (vendor / "etc/selinux/vendor_sepolicy.cil").read_text(encoding="utf-8")
    for line in CIL_LINES:
        if line not in cil_text:
            raise RuntimeError(f"Missing vendor_sepolicy.cil rule: {line}")

    return {
        "provider_sha256": digest(provider),
        "overlay_sha256": digest(overlay),
        "overlay_bytes": overlay.stat().st_size,
        "donor_softap_removed": True,
        "legacy_rc_absent": True,
        "selinux_rules_present": True,
    }


def configure_native(
    checkout: Path,
    system: Path,
    vendor: Path,
    *,
    recompile_sepolicy: bool = True,
) -> dict:
    """Natively integrate S10 Hotspot + USB Tethering into system and vendor trees (idempotent)."""
    checkout, system, vendor = Path(checkout), Path(system), Path(vendor)
    _assert_not_read_only(checkout, system, vendor)

    # Validate required baseline files before mutating anything.
    stock_softap = vendor / VENDOR_STOCK_SOFTAP
    _assert_safe_under(stock_softap, vendor, VENDOR_STOCK_SOFTAP)
    if not stock_softap.is_file():
        raise RuntimeError(f"Stock Samsung vendor SoftAp overlay required before removing donor overlays: {stock_softap}")

    prop_path = vendor / "etc/selinux/vendor_property_contexts"
    cil_path = vendor / "etc/selinux/vendor_sepolicy.cil"
    allowlist_path = system / ALLOWLIST
    for p, root, label in (
        (prop_path, vendor, "vendor_property_contexts"),
        (cil_path, vendor, "vendor_sepolicy.cil"),
        (allowlist_path, system, ALLOWLIST),
    ):
        _assert_safe_under(p, root, label)
        if not p.is_file():
            raise RuntimeError(f"Missing required file: {p}")

    # Validate patchability up-front (fail before any mutation).
    prop_before = prop_path.read_text(encoding="utf-8")
    prop_after, prop_changed = patch_vendor_property_contexts(prop_before)
    cil_before = cil_path.read_text(encoding="utf-8")
    cil_after, cil_changed = patch_vendor_sepolicy_cil(cil_before)

    changed: list[str] = []
    removed: list[str] = []

    # 1. Ensure signed SDK 37 TetheringGoogle provider is staged on /system.
    provider_path = system / APK
    perms_path = system / PERMISSIONS
    if not provider_path.exists() and not perms_path.exists():
        configure(checkout, system)
        changed.extend([APK, PERMISSIONS])
    elif not provider_path.is_file() or digest(provider_path) != APK_SHA256 or not perms_path.is_file():
        raise RuntimeError("Existing TetheringGoogle provider does not match pinned SDK 37 package")

    # 2. Ensure overlay package is whitelisted in allowed-system-preload-apps.xml.
    allowlist_before = allowlist_path.read_text(encoding="utf-8")
    allowlist_after = _update_allowed_preloads_xml(allowlist_before, OVERLAY_PACKAGE)
    if allowlist_after != allowlist_before:
        replace_file(allowlist_path, allowlist_after.encode("utf-8"), allowlist_path)
        changed.append(ALLOWLIST)

    # 3. Remove donor S26 SoftAp overlays so stock Samsung /vendor/overlay/SoftapOverlay takes over natively.
    for rel in DONOR_SOFTAP_OVERLAYS:
        target = system / rel
        if target.is_symlink():
            raise ValueError(f"Refusing to remove symlinked overlay path: {target}")
        if target.exists():
            shutil.rmtree(target)
            removed.append(rel)

    # 4. Remove legacy standalone hotfix RC (no longer needed without bind-mounts).
    legacy_rc = vendor / VENDOR_LEGACY_TETHERING_RC
    if legacy_rc.is_symlink():
        raise ValueError(f"Refusing to remove symlinked RC: {legacy_rc}")
    if legacy_rc.exists():
        legacy_rc.unlink()
        removed.append(VENDOR_LEGACY_TETHERING_RC)

    # 5. Compile & install static RRO /vendor/overlay/TetheringGoogleOverlay/TetheringGoogleOverlay.apk.
    overlay_dst = vendor / VENDOR_TETHERING_OVERLAY
    _assert_safe_under(overlay_dst, vendor, VENDOR_TETHERING_OVERLAY)
    overlay_bytes = build_tethering_overlay_apk(checkout, system)
    need_overlay = (
        not overlay_dst.is_file()
        or overlay_dst.stat().st_nlink != 1
        or overlay_dst.read_bytes() != overlay_bytes
    )
    if need_overlay:
        overlay_dir = overlay_dst.parent
        ref_dir = stock_softap.parent
        ref_dir_st = ref_dir.stat()
        overlay_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(overlay_dir, 0o755)
        try:
            os.chown(overlay_dir, ref_dir_st.st_uid, ref_dir_st.st_gid)
        except PermissionError:
            pass
        ref_ctx = hw._selinux_context(stock_softap) or VENDOR_OVERLAY_CONTEXT
        try:
            os.setxattr(overlay_dir, "security.selinux", ref_ctx)
        except OSError:
            pass
        hw._install_bytes(
            overlay_dst,
            overlay_bytes,
            0o644,
            stock_softap,
            uid=0,
            gid=0,
            context=ref_ctx,
        )
        changed.append(f"vendor/{VENDOR_TETHERING_OVERLAY}")

    # 6. Patch vendor SELinux property contexts + CIL, then recompile & verify zero new neverallows.
    baseline_neverallows: set[str] | None = None
    if recompile_sepolicy and cil_changed:
        secilc = hw._secilc_tool(checkout)
        baseline_neverallows = hw._strict_neverallow_blocks(secilc, hw._sepolicy_inputs(system, vendor))

    if prop_changed:
        hw._install_bytes(prop_path, prop_after.encode("utf-8"), 0o644, prop_path)
        changed.append("vendor/etc/selinux/vendor_property_contexts")

    if cil_changed:
        hw._install_bytes(cil_path, cil_after.encode("utf-8"), 0o644, cil_path)
        changed.append("vendor/etc/selinux/vendor_sepolicy.cil")

    sepolicy_report = None
    if recompile_sepolicy and (cil_changed or not (vendor / "etc/selinux/precompiled_sepolicy").is_file()):
        sepolicy_report = hw._compile_and_verify_sepolicy(
            checkout, system, vendor, baseline_neverallows=baseline_neverallows
        )
        changed.append("vendor/etc/selinux/precompiled_sepolicy")

    verification = verify_native(system, vendor)
    return {
        "schema": 2,
        "package": PACKAGE,
        "overlay_package": OVERLAY_PACKAGE,
        "changed": changed,
        "removed": removed,
        "sepolicy": sepolicy_report,
        "verification": verification,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path, default=ROOT)
    parser.add_argument("--candidate", type=Path)
    parser.add_argument("--system", type=Path)
    parser.add_argument("--vendor", type=Path)
    parser.add_argument("--skip-sepolicy-compile", action="store_true")
    args = parser.parse_args()
    if args.candidate:
        system = args.candidate / "tree/system"
        vendor = args.candidate / "vendor"
    elif args.system and args.vendor:
        system, vendor = args.system, args.vendor
    else:
        parser.error("Pass either --candidate or both --system and --vendor")
    report = configure_native(
        args.checkout, system, vendor, recompile_sepolicy=not args.skip_sepolicy_compile
    )
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
