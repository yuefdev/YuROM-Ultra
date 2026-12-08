#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Expose the maintained Exynos 9820 Samsung vibrator through the SDK 37 AIDL ABI."""
import os
from pathlib import Path
import shutil
import xml.etree.ElementTree as ET

from prepare_oneui9_s10_candidate import properties
from s10_models import MODELS, digest
from s10_modern_camera import replace_file

INPUTS = {
    "bin/hw/vendor.samsung.hardware.vibrator-service": "3c3d08e12fde541590064bffda6f60f748fc012910b3b5e875c1182f6ddbc410",
    "lib64/vendor.samsung.hardware.vibrator-V5-ndk_platform.so": "c22289dc20730f4b43f9a91d03200dfec732b0ff96ed4285046ccb0acf03789f",
    "etc/vintf/manifest/vendor.samsung.hardware.vibrator-default.xml": "a23edac889657691063ae2fe22b0408f64b79175ab0ca5fd766b17da94658a7c",
}
OLD = {
    "bin/hw/vendor.samsung.hardware.vibrator@2.2-service": "44c804137bb24cfe03a3b2752911d40fe364a9da7a2cc486b4765b4c42761afe",
    "etc/init/vendor.samsung.hardware.vibrator@2.2-service.rc": "93d68db276a13632dbc315e15c03b91af03607e0c69749afac3061ea823f62db",
}
RC = "etc/init/vendor.samsung.hardware.vibrator-default.rc"


def configure(checkout, system, vendor):
    hardware = properties(vendor / "build.prop")
    if (hardware.get("ro.board.platform") != ["universal9820"]
            or hardware.get("ro.product.vendor.model") not in [[model] for model in MODELS]
            or properties(system / "build.prop").get("ro.build.version.sdk") != ["37"]):
        raise RuntimeError("Expected the supported SDK 37 Exynos S10 vibrator target")
    source = checkout / "platform/exynos9820/patches/vendor/vendor"
    for relative, checksum in INPUTS.items():
        path, target = source / relative, vendor / relative
        if path.is_symlink() or not path.is_file() or digest(path) != checksum:
            raise RuntimeError("Missing or changed pinned AIDL vibrator input: " + relative)
        if target.exists() or target.is_symlink() or not target.parent.is_dir() or target.parent.is_symlink():
            raise RuntimeError("Conflicting AIDL vibrator destination: " + relative)
    for relative, checksum in OLD.items():
        path = vendor / relative
        if path.is_symlink() or not path.is_file() or digest(path) != checksum:
            raise RuntimeError("Unexpected legacy vibrator input: " + relative)
    if (vendor / RC).exists() or (vendor / RC).is_symlink():
        raise RuntimeError("AIDL vibrator init configuration already exists")
    contexts = (vendor / "etc/selinux/vendor_file_contexts").read_text()
    if not any(line.split() == [r"/(vendor|system/vendor)/bin/hw/vendor\.samsung\.hardware\.vibrator-service",
                               "u:object_r:hal_vibrator_default_exec:s0"] for line in contexts.splitlines()):
        raise RuntimeError("The existing AIDL vibrator execution label is required")
    manifest = vendor / "etc/vintf/manifest.xml"
    if manifest.is_symlink():
        raise RuntimeError("Unexpected vibrator manifest symlink")
    root = ET.parse(manifest).getroot()
    legacy = []
    for name, version, interface in (("android.hardware.vibrator", "1.3", "IVibrator"),
                                     ("vendor.samsung.hardware.vibrator", "2.2", "ISehVibrator")):
        entries = [node for node in root.findall("hal") if node.findtext("name") == name]
        if (len(entries) != 1 or entries[0].get("format") != "hidl"
                or entries[0].findtext("version") != version
                or entries[0].findtext("fqname") != "@" + version + "::" + interface + "/default"):
            raise RuntimeError("Unexpected legacy vibrator declaration: " + name)
        legacy.extend(entries)
    old_rc = vendor / next(name for name in OLD if name.startswith("etc/"))
    old_binary = vendor / next(name for name in OLD if name.startswith("bin/"))
    before = "service sec-vibrator-2-2 /vendor/bin/hw/vendor.samsung.hardware.vibrator@2.2-service"
    rc_text = old_rc.read_text()
    if rc_text.count(before) != 1:
        raise RuntimeError("Unexpected vibrator init service contract")
    # Keep every calibrated sysfs permission; only the transport and service change.
    rc_text = rc_text.replace(before, "service sec-vibrator-aidl /vendor/bin/hw/vendor.samsung.hardware.vibrator-service")
    for node in legacy:
        root.remove(node)
    files = {}
    for relative in INPUTS:
        target = vendor / relative
        shutil.copyfile(source / relative, target)
        executable = relative.startswith("bin/")
        os.chown(target, 0, old_binary.stat().st_gid if executable else 0)
        target.chmod(0o755 if executable else 0o644)
        label = os.getxattr(old_binary if executable else manifest, "security.selinux")
        if relative.startswith("lib64/"):
            label = b"u:object_r:vendor_file:s0\0"
        os.setxattr(target, "security.selinux", label)
        files[relative] = digest(target)
    new_rc = vendor / RC
    shutil.copy2(old_rc, new_rc)
    os.chown(new_rc, old_rc.stat().st_uid, old_rc.stat().st_gid)
    new_rc.write_text(rc_text)
    replace_file(manifest, (ET.tostring(root, encoding="unicode") + "\n").encode(), manifest)
    for relative in OLD:
        (vendor / relative).unlink()
    files[RC] = digest(new_rc)
    files["etc/vintf/manifest.xml"] = digest(manifest)
    return {"transport": "aidl", "version": 2, "samsung_extension_version": 5,
            "files": files, "removed_files": list(OLD), "calibrated_sysfs_permissions_retained": True,
            "policy_allow_rules_added": False, "device_vibration_tested": False}
