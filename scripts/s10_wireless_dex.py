#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Restore Wireless DeX / Smart View floating features, props, and remotedisplay SELinux rules."""
from __future__ import annotations

import argparse
from pathlib import Path
import re
import xml.etree.ElementTree as ET

from s10_sepolicy_31_mappings import (
    DEFAULT_SYSTEM_FILE_CONTEXT,
    DEFAULT_VENDOR_CONFIG_CONTEXT,
    atomic_write_text,
    resolve_system_dir,
    strip_cil_block,
    upsert_cil_block,
)

DEX_FLOATING_FEATURES: dict[str, str] = {
    "SEC_FLOATING_FEATURE_ALLSHARE_CONFIG_VERSION": "DMC_ONLY",
    "SEC_FLOATING_FEATURE_AUDIO_SUPPORT_VOIP_VIA_SMART_VIEW": "TRUE",
    "SEC_FLOATING_FEATURE_COMMON_CONFIG_DEX_MODE": "dual,wireless,dexforpc",
    "SEC_FLOATING_FEATURE_COMMON_SUPPORT_DEX_ON_PC": "TRUE",
    "SEC_FLOATING_FEATURE_COMMON_SUPPORT_KNOX_DESKTOP": "TRUE",
    "SEC_FLOATING_FEATURE_MMFW_CONFIG_SMART_MIRRORING_PACKAGE_NAME": "com.samsung.android.smartmirroring",
    "SEC_FLOATING_FEATURE_SMART_VIEW_APP_CAST_SUPPORTED": "TRUE",
    "SEC_FLOATING_FEATURE_WIFI_SUPPORT_ADPS": "TRUE",
}

REMOTEDISPLAY_BLOCK_START = "; YuROM: Wireless DeX remotedisplay SELinux rules"
REMOTEDISPLAY_BLOCK_END = "; YuROM: end Wireless DeX remotedisplay SELinux rules"

# Conflicts with vold.te:416 strict neverallow on media_userdir_file dir writes.
_CONFLICTING_UNVERSIONED_RULE_PREFIX = "(allow remotedisplay media_rw_data_file_31_0 (dir "


def _upsert_floating_features(
    ff_path: Path,
    desired: dict[str, str],
    *,
    default_context: bytes,
) -> tuple[bool, list[str], list[str]]:
    """Idempotently update or insert SecFloatingFeatureSet keys, preserving formatting."""
    original = ff_path.read_text(encoding="utf-8")
    root = ET.fromstring(original)
    if root.tag != "SecFloatingFeatureSet":
        raise ValueError(f"Unexpected root tag {root.tag!r} in {ff_path}")

    lines = original.splitlines()
    updated_keys: list[str] = []
    inserted_keys: list[str] = []

    for key, value in desired.items():
        matches = root.findall(key)
        if len(matches) > 1:
            raise ValueError(f"Duplicate floating_feature key {key!r} in {ff_path}")

        tag_pattern = re.compile(rf"^(\s*)<{re.escape(key)}>([^<]*)</{re.escape(key)}>\s*$")
        line_indices = [idx for idx, line in enumerate(lines) if tag_pattern.match(line)]
        if len(line_indices) > 1:
            raise ValueError(f"Duplicate XML line for {key!r} in {ff_path}")

        if line_indices:
            idx = line_indices[0]
            match = tag_pattern.match(lines[idx])
            assert match is not None
            indent, current = match.group(1), match.group(2)
            if current != value:
                lines[idx] = f"{indent}<{key}>{value}</{key}>"
                updated_keys.append(key)
        else:
            close_idx = next(
                (i for i in range(len(lines) - 1, -1, -1) if lines[i].strip() == "</SecFloatingFeatureSet>"),
                None,
            )
            if close_idx is None:
                raise ValueError(f"Missing </SecFloatingFeatureSet> in {ff_path}")
            lines.insert(close_idx, f"    <{key}>{value}</{key}>")
            inserted_keys.append(key)

    new_text = "\n".join(lines) + ("\n" if original.endswith("\n") or lines else "")
    if new_text == original:
        return False, [], []
    ET.fromstring(new_text)
    changed = atomic_write_text(ff_path, new_text, mode=0o644, default_context=default_context)
    return changed, updated_keys, inserted_keys


def _ensure_wfd_build_prop(system_dir: Path) -> str:
    """Ensure wlan.wfd.hdcp=disable is set in system build.prop if present."""
    build_prop = system_dir / "build.prop"
    if not build_prop.is_file():
        return "missing"

    original = build_prop.read_text(encoding="utf-8")
    lines = original.splitlines()
    target = "wlan.wfd.hdcp=disable"
    if target in lines:
        return "unchanged"

    replaced = False
    new_lines: list[str] = []
    for line in lines:
        if line.startswith("wlan.wfd.hdcp="):
            new_lines.append(target)
            replaced = True
        else:
            new_lines.append(line)
    if not replaced:
        new_lines.append(target)

    updated = "\n".join(new_lines) + "\n"
    atomic_write_text(build_prop, updated, mode=0o644, default_context=DEFAULT_SYSTEM_FILE_CONTEXT)
    return "updated"


def _derive_unversioned_remotedisplay_rules(vendor_cil_text: str) -> tuple[list[str], list[str]]:
    """Derive unversioned remotedisplay/remotedisplay_service rules excluding vold.te:416 conflict."""
    base_text = strip_cil_block(vendor_cil_text, REMOTEDISPLAY_BLOCK_START, REMOTEDISPLAY_BLOCK_END)
    seen: set[str] = set()
    kept: list[str] = []
    dropped: list[str] = []

    for raw_line in base_text.splitlines():
        line = raw_line.strip()
        if not line.startswith("(allow "):
            continue
        if "remotedisplay_31_0" not in line and "remotedisplay_service_31_0" not in line:
            continue
        unversioned = (
            line.replace("remotedisplay_service_31_0", "remotedisplay_service")
            .replace("remotedisplay_31_0", "remotedisplay")
        )
        if unversioned in seen:
            continue
        seen.add(unversioned)
        if unversioned.startswith(_CONFLICTING_UNVERSIONED_RULE_PREFIX):
            dropped.append(unversioned)
            continue
        kept.append(unversioned)
    return kept, dropped


def _has_typeattribute(attr: str, system_dir: Path, vendor_dir: Path) -> bool:
    """Return True when attr is declared in platform or versioned vendor CILs."""
    token = f"(typeattribute {attr})"
    for path in (
        system_dir / "etc/selinux/plat_sepolicy.cil",
        vendor_dir / "etc/selinux/plat_pub_versioned.cil",
    ):
        if path.is_file() and token in path.read_text(encoding="utf-8"):
            return True
    return False


def configure(
    checkout: Path | str,
    system_dir: Path | str,
    vendor_dir: Path | str,
) -> dict:
    """Enable Wireless DeX/Smart View floating features and unversioned remotedisplay SELinux rules."""
    del checkout
    sys_dir = resolve_system_dir(system_dir)
    ven_dir = Path(vendor_dir)

    sys_ff = sys_dir / "etc/floating_feature.xml"
    if not sys_ff.is_file():
        raise FileNotFoundError(f"Missing system floating_feature.xml: {sys_ff}")
    sys_ff_changed, sys_updated, sys_inserted = _upsert_floating_features(
        sys_ff, DEX_FLOATING_FEATURES, default_context=DEFAULT_SYSTEM_FILE_CONTEXT
    )

    ven_ff = ven_dir / "etc/floating_feature.xml"
    ven_ff_changed = False
    if ven_ff.is_file():
        ven_ff_changed, _, _ = _upsert_floating_features(
            ven_ff, DEX_FLOATING_FEATURES, default_context=DEFAULT_VENDOR_CONFIG_CONTEXT
        )

    wfd_prop_status = _ensure_wfd_build_prop(sys_dir)

    vendor_cil = ven_dir / "etc/selinux/vendor_sepolicy.cil"
    if not vendor_cil.is_file():
        raise FileNotFoundError(f"Missing vendor_sepolicy.cil: {vendor_cil}")

    cil_text = vendor_cil.read_text(encoding="utf-8")
    kept_rules, dropped_rules = _derive_unversioned_remotedisplay_rules(cil_text)
    attr_rules: list[str] = []
    if _has_typeattribute("hal_allocator_client", sys_dir, ven_dir):
        attr_rules.append("(typeattributeset hal_allocator_client (remotedisplay))")
    block_lines = (
        [f"; dropped vold.te:416 conflict: {rule}" for rule in dropped_rules]
        + attr_rules
        + kept_rules
    )
    cil_changed = upsert_cil_block(
        vendor_cil,
        REMOTEDISPLAY_BLOCK_START,
        block_lines,
        REMOTEDISPLAY_BLOCK_END,
    )

    artifacts_present = {
        "remotedisplay_rc": (sys_dir / "etc/init/remotedisplay.rc").is_file(),
        "remotedisplay_xml": (sys_dir / "etc/permissions/com.android.media.remotedisplay.xml").is_file(),
        "remotedisplay_bin": (sys_dir / "bin/remotedisplay").is_file(),
        "smartmirroring_apk": (
            (sys_dir / "app/SmartMirroring/SmartMirroring.apk").is_file()
            or (sys_dir / "priv-app/SmartMirroring/SmartMirroring.apk").is_file()
        ),
    }

    return {
        "system_floating_feature_updated": sys_ff_changed,
        "system_ff_keys_updated": sys_updated,
        "system_ff_keys_inserted": sys_inserted,
        "vendor_floating_feature_updated": ven_ff_changed,
        "wfd_hdcp_prop_status": wfd_prop_status,
        "vendor_sepolicy_updated": cil_changed,
        "remotedisplay_rules_added": len(kept_rules),
        "remotedisplay_rules_dropped": len(dropped_rules),
        "artifacts_present": artifacts_present,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", required=True)
    parser.add_argument("--system-dir", required=True)
    parser.add_argument("--vendor-dir", required=True)
    args = parser.parse_args()
    print(configure(args.checkout, args.system_dir, args.vendor_dir))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
