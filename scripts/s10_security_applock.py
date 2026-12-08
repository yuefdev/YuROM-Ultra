#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Configure Play Integrity, Keybox, KnoxPatch, Samsung Health sensors, and App Lock for One UI 9 S10."""
import copy
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile

from build_artisan_control import dex_classes, retain_oem_certificate
from prepare_oneui9_s10_candidate import properties
from s10_models import MODELS, digest

PLATFORM_SIGNER = "34df0e7a9f1cf1892e45c056b4973cd81ccf148a4050d11aea4ac5a65f900a42"
KNOX_API_LEVEL = "41"

PATCH_SOURCES = {
    "unica/mods/pif/framework.jar/0001-Introduce-PlayIntegrityHooks.patch":
        "8b7c2a79f3757339c0dcfa907517ebfdaa8521949f75dce40fd97b80160802c8",
    "unica/mods/keybox/smali/system/framework/framework.jar/0001-Introduce-KeyboxImitationHooks.patch":
        "a9af07d69a20ccf9d5dc0b56d1569ca8a20fc74faff206504d5a50cc129517c4",
    "unica/mods/knoxpatch/framework.jar/0001-Introduce-KnoxPatchHooks.patch":
        "eef38c67a0620a073ddaead7ed2a31bb6369518c07c42bf1e119e766f7ca5c26",
}

APPLOCK_SOURCE = "prebuilts/samsung/q7qzcx/system/priv-app/AppLock/AppLock.apk"
APPLOCK_SHA256 = "fe9b59c4037605e4c1193a0c88a23a9a81cb9fcdf7f2cd8dd66abcfb29f5fdc4"
APPLOCK_PACKAGE = "com.samsung.android.applock"
APPLOCK_TARGET = "priv-app/SAppLock/SAppLock.apk"
APPLOCK_PERMISSION_PATH = "etc/permissions/privapp-permissions-com.samsung.android.applock.xml"

# Embedded from git commit prebuilts/samsung/q7qzcx/system/etc/permissions/privapp-permissions-com.samsung.android.applock.xml
APPLOCK_PERMISSIONS_XML = """<?xml version="1.0" encoding="utf-8"?>
<permissions>
    <privapp-permissions package="com.samsung.android.applock">
        <permission name="android.permission.STATUS_BAR" />
        <permission name="android.permission.SET_PROCESS_LIMIT" />
        <permission name="android.permission.REAL_GET_TASKS" />
        <permission name="android.permission.MANAGE_USERS" />
        <permission name="android.permission.ACCESS_NETWORK_STATE" />
        <permission name="android.permission.FORCE_STOP_PACKAGES" />
        <permission name="android.permission.INTERACT_ACROSS_USERS" />
        <permission name="android.permission.USE_FINGERPRINT" />
        <permission name="android.permission.READ_PRIVILEGED_PHONE_STATE" />
    </privapp-permissions>
</permissions>
"""

HEALTH_INPUT_ROOT = "out/inputs/sm-g975f-hwc2/tree/system"
HEALTH_SERVICE_PACKAGE = "com.sec.android.service.health"
HEALTH_FILES = (
    ("priv-app/HealthServicePAR/HealthServicePAR.apk",
     "23e149a4d20c1d03da444725c86609f5a844e9886c2caaf3489673d8be7490ec", 0o644),
    ("priv-app/HealthServicePAR/lib/arm64/libPlatformStrings.so",
     "2d9196878fa9706e98970beff32166ee8c5cb605345e3d7bab995cf3415443ab", 0o644),
    ("etc/permissions/privapp-permissions-com.sec.android.service.health.xml",
     "b6b9149a95eef3bb26b776ca5e7c24f7ec5990d51f7006f7f4772477d77e3563", 0o644),
)
# Stock sm-g975f-hwc2 extracted a 64-bit lib into lib/arm/; pull the genuine 32-bit
# ARM binary directly from the verified Samsung-signed HealthServicePAR.apk.
HEALTH_ARM32_LIB_REL = "priv-app/HealthServicePAR/lib/arm/libPlatformStrings.so"
HEALTH_ARM32_APK_ENTRY = "lib/armeabi/libPlatformStrings.so"
HEALTH_ARM32_LIB_SHA256 = "3a69f8c5df7fe6a537d53c109f9f6d7c332e9c2bf7c1430785386eeaebaf7135"
HRM_MODELS = ("SM-G973F", "SM-G975F")
HRM_FEATURE_FILES = (
    ("etc/permissions/android.hardware.sensor.heartrate.xml",
     "b8824492a4361ad1dd5e1058b2e98969865826ebd88590ccb890c92aaff79bb9", 0o644),
    ("etc/permissions/com.sec.feature.spo2.xml",
     "5ddb8fe3b08be2f70e99d7e35b74736329e3b3e7b5f2bb64e3ad0d0288b2aadf", 0o644),
    ("lib64/libhr.so",
     "f56453458e52f4e2048697c62d142601b4376b34cc3b12c9c7f9aa6d88e6fb3f", 0o644),
)

WSM_SYSTEM_FILES = (
    "etc/public.libraries-wsm.samsung.txt",
    "lib/libhal.wsm.samsung.so",
    "lib/vendor.samsung.hardware.security.wsm.service-V1-ndk.so",
    "lib64/libhal.wsm.samsung.so",
    "lib64/vendor.samsung.hardware.security.wsm.service-V1-ndk.so",
)

STALE_OAT_FILES = (
    "framework/oat/arm64/samsungkeystoreutils.odex",
    "framework/oat/arm64/samsungkeystoreutils.vdex",
    "priv-app/KmxService/oat/arm64/KmxService.odex",
    "priv-app/KmxService/oat/arm64/KmxService.vdex",
)

SYSTEM_PROPERTIES = {
    "ro.config.iccc_version": "",
    "ro.config.knox": "false",
    "wlan.wfd.hdcp": "disable",
    "persist.sys.unica.pif": "true",
    "persist.sys.unica.keybox": "false",
    "persist.sys.pif.product": "shiba_beta",
    "persist.sys.pif.device": "shiba",
    "persist.sys.pif.manufacturer": "Google",
    "persist.sys.pif.brand": "google",
    "persist.sys.pif.model": "Pixel 8",
    "persist.sys.pif.release": "CANARY",
    "persist.sys.pif.incremental": "16290768",
    "persist.sys.pif.id": "ZP11.260821.010",
    "persist.sys.pif.fingerprint": "google/shiba_beta/shiba:CANARY/ZP11.260821.010/16290768:user/release-keys",
    "persist.sys.pif.security_patch": "2026-08-05",
    "persist.sys.pif.first_api_level": "32",
}

EXPORTED_PROPERTY_CONTEXTS = (
    ("persist.sys.unica.pif", "u:object_r:exported_system_prop:s0 exact bool"),
    ("persist.sys.unica.keybox", "u:object_r:exported_system_prop:s0 exact bool"),
    ("persist.sys.pif.product", "u:object_r:exported_system_prop:s0 exact string"),
    ("persist.sys.pif.device", "u:object_r:exported_system_prop:s0 exact string"),
    ("persist.sys.pif.manufacturer", "u:object_r:exported_system_prop:s0 exact string"),
    ("persist.sys.pif.brand", "u:object_r:exported_system_prop:s0 exact string"),
    ("persist.sys.pif.model", "u:object_r:exported_system_prop:s0 exact string"),
    ("persist.sys.pif.release", "u:object_r:exported_system_prop:s0 exact string"),
    ("persist.sys.pif.incremental", "u:object_r:exported_system_prop:s0 exact string"),
    ("persist.sys.pif.id", "u:object_r:exported_system_prop:s0 exact string"),
    ("persist.sys.pif.fingerprint", "u:object_r:exported_system_prop:s0 exact string"),
    ("persist.sys.pif.security_patch", "u:object_r:exported_system_prop:s0 exact string"),
    ("persist.sys.pif.first_api_level", "u:object_r:exported_system_prop:s0 exact string"),
)


def _tools_dir(checkout):
    return checkout / "out/host-tools/android-sdk-36/build-tools/android-16"


def _selinux_label(path):
    try:
        return os.getxattr(path, "security.selinux")
    except OSError as error:
        if error.errno not in (errno.ENODATA, errno.EOPNOTSUPP):
            raise
        return None


def _apply_metadata(path, mode, uid=0, gid=0, selinux_label=None):
    os.chmod(path, mode)
    if os.geteuid() == 0:
        os.chown(path, uid, gid)
    if selinux_label is not None:
        try:
            os.setxattr(path, "security.selinux", selinux_label)
        except OSError as error:
            if error.errno not in (errno.EPERM, errno.EOPNOTSUPP):
                raise


def _write_atomic(target, payload, mode=None, reference=None, default_label=None):
    """Replace an inode safely while preserving owner, mode and SELinux xattr."""
    ref = reference or (target if target.exists() else None)
    st = ref.stat() if ref is not None else None
    final_mode = mode if mode is not None else (st.st_mode & 0o7777 if st is not None else 0o644)
    uid = st.st_uid if st is not None else 0
    gid = st.st_gid if st is not None else 0
    label = _selinux_label(ref) if ref is not None else None
    if label is None:
        label = default_label
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".fwsec-", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
            _apply_metadata(temporary, final_mode, uid=uid, gid=gid, selinux_label=label)
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)


def _ensure_parent_dirs(directory, stop_at, reference):
    """Create missing directories under stop_at with root ownership and reference SELinux label."""
    label = _selinux_label(reference)
    missing = []
    cur = directory
    while cur != stop_at and not cur.exists():
        missing.append(cur)
        cur = cur.parent
    directory.mkdir(parents=True, mode=0o755, exist_ok=True)
    for d in reversed(missing):
        _apply_metadata(d, 0o755, selinux_label=label)


def extract_unica_smali(checkout):
    """Extract the 21 UN1CA PlayIntegrity/Keybox/KnoxPatch classes from pinned patches."""
    classes = {}
    marker = re.compile(r"^diff --git a/\S+ b/smali_classes\d+/(io/mesalabs/unica/[^\n]+\.smali)$")
    for rel_patch, expected_sha in PATCH_SOURCES.items():
        patch_path = checkout / rel_patch
        if not patch_path.is_file() or digest(patch_path) != expected_sha:
            raise RuntimeError(f"Missing or modified UN1CA source patch: {rel_patch}")
        lines = patch_path.read_text(encoding="utf-8", errors="strict").splitlines()
        i = 0
        while i < len(lines):
            match = marker.match(lines[i])
            if not match:
                i += 1
                continue
            rel_smali = match.group(1)
            i += 1
            is_new = False
            while i < len(lines) and not lines[i].startswith("diff --git "):
                if lines[i].startswith("new file mode "):
                    is_new = True
                elif lines[i].startswith("@@ "):
                    i += 1
                    break
                i += 1
            body = []
            while i < len(lines) and not lines[i].startswith("diff --git "):
                line = lines[i]
                if line == "-- ":
                    break
                if line.startswith("+"):
                    body.append(line[1:])
                elif line.startswith("\\ No newline"):
                    pass
                else:
                    raise RuntimeError(f"Unexpected patch line in new file {rel_smali}: {line}")
                i += 1
            if not is_new:
                continue
            if rel_smali in classes:
                raise RuntimeError(f"Duplicate UN1CA smali class extracted: {rel_smali}")
            content = "\n".join(body) + "\n"
            if rel_smali == "io/mesalabs/unica/KnoxPatchHooks.smali":
                old_api = 'const-string v0, "39"'
                new_api = f'const-string v0, "{KNOX_API_LEVEL}"'
                if content.count(old_api) != 1:
                    raise RuntimeError("Unexpected KnoxPatchHooks EDM API level literal")
                content = content.replace(old_api, new_api, 1)
            classes[rel_smali] = content
    if len(classes) != 21:
        raise RuntimeError(f"Expected 21 UN1CA helper classes, got {len(classes)}")
    return classes


def _patch_method(text, method_sig, transform):
    """Apply transform cleanly inside a single .method ... .end method block."""
    pattern = re.compile(
        r"(^\.method [^\n]*? " + re.escape(method_sig) + r"\n.*?^\.end method)",
        re.M | re.S,
    )
    matches = list(pattern.finditer(text))
    if len(matches) != 1:
        raise RuntimeError(f"Expected exactly one method matching {method_sig}, found {len(matches)}")
    match = matches[0]
    updated = transform(match.group(1))
    if updated == match.group(1):
        return text, False
    return text[:match.start()] + updated + text[match.end():], True


def _ensure_min_registers(block, min_registers):
    """Ensure .registers N is at least min_registers (or bump .locals analogously)."""
    lines = block.splitlines()
    for idx, line in enumerate(lines[:5]):
        stripped = line.strip()
        if stripped.startswith(".registers "):
            cur = int(stripped.split()[1])
            if cur < min_registers:
                lines[idx] = f"    .registers {min_registers}"
            return "\n".join(lines)
    raise RuntimeError("Expected .registers directive near start of method")


def _insert_after_header(block, insertion):
    """Insert smali snippet after .registers and optional .annotation/.param lines."""
    lines = block.splitlines()
    insert_at = None
    in_annotation = False
    for idx in range(1, len(lines)):
        s = lines[idx].strip()
        if in_annotation:
            if s == ".end annotation":
                in_annotation = False
            continue
        if s.startswith(".annotation ") or s.startswith(".param "):
            if s.startswith(".annotation "):
                in_annotation = True
            continue
        if s.startswith((".registers ", ".locals ")) or s == "":
            continue
        insert_at = idx
        break
    if insert_at is None:
        raise RuntimeError("Unable to locate method body insertion point")
    new_lines = lines[:insert_at] + insertion.splitlines() + [""] + lines[insert_at:]
    return "\n".join(new_lines)


def patch_instrumentation_smali(text):
    """Add PlayIntegrityHooks.setProps and KnoxPatchHooks.init to Instrumentation.newApplication wrappers."""
    changed = False
    for desc, ctx_reg in (
        ("newApplication(Ljava/lang/Class;Landroid/content/Context;)Landroid/app/Application;", "p1"),
        ("newApplication(Ljava/lang/ClassLoader;Ljava/lang/String;Landroid/content/Context;)Landroid/app/Application;", "p3"),
    ):
        def _transform(block, reg=ctx_reg):
            pif_call = f"    invoke-static {{{reg}}}, Lio/mesalabs/unica/PlayIntegrityHooks;->setProps(Landroid/content/Context;)V"
            knox_call = f"    invoke-static {{{reg}}}, Lio/mesalabs/unica/KnoxPatchHooks;->init(Landroid/content/Context;)V"
            if pif_call in block and knox_call in block:
                return block
            ret_matches = list(re.finditer(r"^\s*return-object \S+\s*$", block, re.M))
            if len(ret_matches) != 1:
                raise RuntimeError(f"Expected single return-object in Instrumentation.{desc}")
            rm = ret_matches[0]
            additions = []
            if pif_call not in block:
                additions.append(pif_call)
            if knox_call not in block:
                additions.append(knox_call)
            snippet = "\n\n".join(additions) + "\n\n"
            return block[:rm.start()] + snippet + block[rm.start():]

        text, did = _patch_method(text, desc, _transform)
        changed = changed or did
    return text, changed


def patch_android_keystore_spi_smali(text):
    def _transform(block):
        call = "    invoke-static {}, Lio/mesalabs/unica/PlayIntegrityHooks;->onEngineGetCertificateChain()V"
        if call in block:
            return block
        return _insert_after_header(block, call)

    text, changed = _patch_method(
        text,
        "engineGetCertificateChain(Ljava/lang/String;)[Ljava/security/cert/Certificate;",
        _transform,
    )
    return text, changed


def patch_keymaster_utils_smali(text):
    def _transform(block):
        if "persist.sys.unica.keybox" in block:
            return block
        block = _ensure_min_registers(block, 5)
        snippet = """    const-string v0, "persist.sys.unica.keybox"

    const/4 v1, 0x0

    invoke-static {v0, v1}, Landroid/os/SemSystemProperties;->getBoolean(Ljava/lang/String;Z)Z

    move-result v0

    const/4 v2, 0x1

    if-eqz v0, :cond_unica_kb

    return v2

    :cond_unica_kb"""
        return _insert_after_header(block, snippet)

    text, changed = _patch_method(text, "isKeyMintDevice(I)Z", _transform)
    return text, changed


def patch_system_properties_smali(text):
    changed = False
    for desc, min_regs in (
        ("get(Ljava/lang/String;)Ljava/lang/String;", 2),
        ("get(Ljava/lang/String;Ljava/lang/String;)Ljava/lang/String;", 3),
    ):
        def _transform(block, mregs=min_regs):
            if "KnoxPatchHooks;->onSystemPropertiesGet" in block:
                return block
            block = _ensure_min_registers(block, mregs)
            snippet = """    invoke-static {p0}, Lio/mesalabs/unica/KnoxPatchHooks;->onSystemPropertiesGet(Ljava/lang/String;)Ljava/lang/String;

    move-result-object v0

    if-eqz v0, :cond_knoxpatch_0

    return-object v0

    :cond_knoxpatch_0"""
            return _insert_after_header(block, snippet)

        text, did = _patch_method(text, desc, _transform)
        changed = changed or did
    return text, changed


def patch_keystore2_smali(text):
    def _transform(block):
        if "KeyboxImitationHooks;->setSecurityLevel" in block:
            return block
        block = _ensure_min_registers(block, 4)
        old = """    invoke-interface {p1, p0}, Landroid/system/keystore2/IKeystoreService;->getSecurityLevel(I)Landroid/system/keystore2/IKeystoreSecurityLevel;

    move-result-object p0

    invoke-direct {v0, p0}, Landroid/security/KeyStoreSecurityLevel;-><init>(Landroid/system/keystore2/IKeystoreSecurityLevel;)V"""
        new = """    invoke-interface {p1, p0}, Landroid/system/keystore2/IKeystoreService;->getSecurityLevel(I)Landroid/system/keystore2/IKeystoreSecurityLevel;

    move-result-object v1

    invoke-direct {v0, v1}, Landroid/security/KeyStoreSecurityLevel;-><init>(Landroid/system/keystore2/IKeystoreSecurityLevel;)V

    invoke-static {v1, p0}, Lio/mesalabs/unica/KeyboxImitationHooks;->setSecurityLevel(Landroid/system/keystore2/IKeystoreSecurityLevel;I)V"""
        if block.count(old) != 1:
            raise RuntimeError("Unexpected KeyStore2.lambda$getSecurityLevel$6 body")
        return block.replace(old, new, 1)

    text, changed = _patch_method(
        text,
        "lambda$getSecurityLevel$6(ILandroid/system/keystore2/IKeystoreService;)Landroid/security/KeyStoreSecurityLevel;",
        _transform,
    )
    return text, changed


_KEYBOX_PROXY_HOOKS = {
    "android/system/keystore2/IKeystoreSecurityLevel$Stub$Proxy.smali": (
        ("createOperation(Landroid/system/keystore2/KeyDescriptor;[Landroid/hardware/security/keymint/KeyParameter;Z)Landroid/system/keystore2/CreateOperationResponse;",
         """    invoke-static {p1, p2}, Lio/mesalabs/unica/KeyboxImitationHooks;->onCreateOperation(Landroid/system/keystore2/KeyDescriptor;[Landroid/hardware/security/keymint/KeyParameter;)Landroid/system/keystore2/CreateOperationResponse;

    move-result-object v0

    if-eqz v0, :cond_keybox_0

    return-object v0

    :cond_keybox_0"""),
        ("deleteKey(Landroid/system/keystore2/KeyDescriptor;)V",
         """    invoke-static {p1}, Lio/mesalabs/unica/KeyboxImitationHooks;->onDeleteKey(Landroid/system/keystore2/KeyDescriptor;)Z

    move-result v0

    if-eqz v0, :cond_keybox_0

    return-void

    :cond_keybox_0"""),
        ("generateKey(Landroid/system/keystore2/KeyDescriptor;Landroid/system/keystore2/KeyDescriptor;[Landroid/hardware/security/keymint/KeyParameter;I[B)Landroid/system/keystore2/KeyMetadata;",
         """    invoke-static {p1, p2, p3}, Lio/mesalabs/unica/KeyboxImitationHooks;->onGenerateKey(Landroid/system/keystore2/KeyDescriptor;Landroid/system/keystore2/KeyDescriptor;[Landroid/hardware/security/keymint/KeyParameter;)Landroid/system/keystore2/KeyMetadata;

    move-result-object v0

    if-eqz v0, :cond_keybox_0

    return-object v0

    :cond_keybox_0"""),
        ("importKey(Landroid/system/keystore2/KeyDescriptor;Landroid/system/keystore2/KeyDescriptor;[Landroid/hardware/security/keymint/KeyParameter;I[B)Landroid/system/keystore2/KeyMetadata;",
         """    invoke-static {p1, p3, p5}, Lio/mesalabs/unica/KeyboxImitationHooks;->onImportKey(Landroid/system/keystore2/KeyDescriptor;[Landroid/hardware/security/keymint/KeyParameter;[B)Landroid/system/keystore2/KeyMetadata;

    move-result-object v0

    if-eqz v0, :cond_keybox_0

    return-object v0

    :cond_keybox_0"""),
    ),
    "android/system/keystore2/IKeystoreService$Stub$Proxy.smali": (
        ("deleteKey(Landroid/system/keystore2/KeyDescriptor;)V",
         """    invoke-static {p1}, Lio/mesalabs/unica/KeyboxImitationHooks;->onDeleteKey(Landroid/system/keystore2/KeyDescriptor;)Z

    move-result v0

    if-eqz v0, :cond_keybox_0

    return-void

    :cond_keybox_0"""),
        ("getKeyEntry(Landroid/system/keystore2/KeyDescriptor;)Landroid/system/keystore2/KeyEntryResponse;",
         """    invoke-static {p1}, Lio/mesalabs/unica/KeyboxImitationHooks;->onGetKeyEntry(Landroid/system/keystore2/KeyDescriptor;)Landroid/system/keystore2/KeyEntryResponse;

    move-result-object v0

    if-eqz v0, :cond_keybox_0

    return-object v0

    :cond_keybox_0"""),
        ("getNumberOfEntries(IJ)I",
         """    invoke-static {p1}, Lio/mesalabs/unica/KeyboxImitationHooks;->onGetNumberOfEntries(I)Ljava/lang/Integer;

    move-result-object v0

    if-eqz v0, :cond_keybox_0

    invoke-virtual {v0}, Ljava/lang/Integer;->intValue()I

    move-result p0

    return p0

    :cond_keybox_0"""),
        ("grant(Landroid/system/keystore2/KeyDescriptor;II)Landroid/system/keystore2/KeyDescriptor;",
         """    invoke-static {p1, p2, p3}, Lio/mesalabs/unica/KeyboxImitationHooks;->onGrant(Landroid/system/keystore2/KeyDescriptor;II)Landroid/system/keystore2/KeyDescriptor;

    move-result-object v0

    if-eqz v0, :cond_keybox_0

    return-object v0

    :cond_keybox_0"""),
        ("listEntries(IJ)[Landroid/system/keystore2/KeyDescriptor;",
         """    invoke-static {p1}, Lio/mesalabs/unica/KeyboxImitationHooks;->onListEntries(I)[Landroid/system/keystore2/KeyDescriptor;

    move-result-object v0

    if-eqz v0, :cond_keybox_0

    return-object v0

    :cond_keybox_0"""),
        ("listEntriesBatched(IJLjava/lang/String;)[Landroid/system/keystore2/KeyDescriptor;",
         """    invoke-static {p1, p4}, Lio/mesalabs/unica/KeyboxImitationHooks;->onListEntriesBatched(ILjava/lang/String;)[Landroid/system/keystore2/KeyDescriptor;

    move-result-object v0

    if-eqz v0, :cond_keybox_0

    return-object v0

    :cond_keybox_0"""),
        ("ungrant(Landroid/system/keystore2/KeyDescriptor;I)V",
         """    invoke-static {p1, p2}, Lio/mesalabs/unica/KeyboxImitationHooks;->onUngrant(Landroid/system/keystore2/KeyDescriptor;I)Z

    move-result v0

    if-eqz v0, :cond_keybox_0

    return-void

    :cond_keybox_0"""),
        ("updateSubcomponent(Landroid/system/keystore2/KeyDescriptor;[B[B)V",
         """    invoke-static {p1, p2, p3}, Lio/mesalabs/unica/KeyboxImitationHooks;->onUpdateSubcomponent(Landroid/system/keystore2/KeyDescriptor;[B[B)Z

    move-result v0

    if-eqz v0, :cond_keybox_0

    return-void

    :cond_keybox_0"""),
    ),
}


def make_keystore_proxy_patcher(rel_path):
    hooks = _KEYBOX_PROXY_HOOKS[rel_path]

    def _patch(text):
        changed = False
        for desc, snippet in hooks:
            def _transform(block, code=snippet):
                if "Lio/mesalabs/unica/KeyboxImitationHooks;" in block:
                    return block
                return _insert_after_header(block, code)

            text, did = _patch_method(text, desc, _transform)
            changed = changed or did
        return text, changed

    return _patch


def patch_ec_mappings_smali(text):
    def _transform(block):
        if "KeyPairGenerator.ECDSA" in block:
            return block
        block = _ensure_min_registers(block, 4)
        snippet = """    const-string v0, "KeyPairGenerator.EC"

    const-string v1, "com.android.internal.org.bouncycastle.jcajce.provider.asymmetric.ec.KeyPairGeneratorSpi$EC"

    invoke-interface {p1, v0, v1}, Lcom/android/internal/org/bouncycastle/jcajce/provider/config/ConfigurableProvider;->addAlgorithm(Ljava/lang/String;Ljava/lang/String;)V

    const-string v0, "KeyPairGenerator.ECDSA"

    const-string v1, "com.android.internal.org.bouncycastle.jcajce.provider.asymmetric.ec.KeyPairGeneratorSpi$ECDSA"

    invoke-interface {p1, v0, v1}, Lcom/android/internal/org/bouncycastle/jcajce/provider/config/ConfigurableProvider;->addAlgorithm(Ljava/lang/String;Ljava/lang/String;)V

    return-void"""
        if block.count("    return-void") != 1:
            raise RuntimeError("Unexpected EC$Mappings.configure body")
        return block.replace("    return-void", snippet, 1)

    text, changed = _patch_method(
        text,
        "configure(Lcom/android/internal/org/bouncycastle/jcajce/provider/config/ConfigurableProvider;)V",
        _transform,
    )
    return text, changed


def patch_corerune_smali(text):
    """Enable FW_SUPPORT_APPLOCK and FW_APPLOCK unconditionally in CoreRune.<clinit>."""
    already = re.search(
        r'const-string [vp]\d+, "com\.samsung\.android\.sm_cn"\n\s+'
        r'invoke-virtual \{[vp]\d+, [vp]\d+\}, Ljava/lang/String;->equals\(Ljava/lang/Object;\)Z\n\s+'
        r'move-result ([vp]\d+)\n\s+'
        r'const/4 \1, 0x1\n(?:\s+\.line \d+\n)*\s+'
        r'sput-boolean \1, Lcom/samsung/android/rune/CoreRune;->FW_SUPPORT_APPLOCK:Z\n(?:\s+\.line \d+\n)*\s+'
        r'sput-boolean \1, Lcom/samsung/android/rune/CoreRune;->FW_APPLOCK:Z',
        text,
    )
    if already:
        return text, False

    pattern = re.compile(
        r'(const-string [vp]\d+, "com\.samsung\.android\.sm_cn"\n\s+'
        r'invoke-virtual \{([vp]\d+), [vp]\d+\}, Ljava/lang/String;->equals\(Ljava/lang/Object;\)Z\n\s+'
        r'move-result ([vp]\d+))(\n(?:\s+\.line \d+\n)*\s+'
        r'sput-boolean \3, Lcom/samsung/android/rune/CoreRune;->FW_SUPPORT_APPLOCK:Z\n(?:\s+\.line \d+\n)*\s+'
        r'sput-boolean \3, Lcom/samsung/android/rune/CoreRune;->FW_APPLOCK:Z)'
    )
    matches = list(pattern.finditer(text))
    if len(matches) != 1:
        raise RuntimeError(f"Expected single CoreRune AppLock block, found {len(matches)}")
    m = matches[0]
    reg = m.group(3)
    patched = text[:m.start()] + m.group(1) + f"\n\n    const/4 {reg}, 0x1" + m.group(4) + text[m.end():]
    return patched, True


def patch_edm_smali(text):
    def _transform(block):
        target_call = "    invoke-static {}, Lio/mesalabs/unica/KnoxPatchHooks;->onEDMGetAPILevel()I"
        if target_call in block:
            return block
        header = block.splitlines()[0]
        return "\n".join((
            header,
            "    .registers 1",
            "",
            target_call,
            "",
            "    move-result v0",
            "",
            "    return v0",
            ".end method",
        ))

    text, changed = _patch_method(text, "getAPILevel()I", _transform)
    return text, changed


def patch_edm_utils_verify(text):
    expected = f'const-string v0, "{KNOX_API_LEVEL}"'
    def _transform(block):
        if expected not in block:
            raise RuntimeError(f"Expected knoxsdk EdmUtils API level {KNOX_API_LEVEL}")
        return block

    _patch_method(text, "getAPILevelForInternal()I", _transform)
    return text, False


def _make_simple_return_patcher(methods_to_values):
    """Build a reusable patcher forcing zero-arg boolean/int methods to return 0 or 1."""
    def _patch(text):
        changed = False
        for desc, const_hex in methods_to_values:
            def _transform(block, val=const_hex):
                header = block.splitlines()[0]
                body_lines = [ln.strip() for ln in block.splitlines()[1:-1] if ln.strip() and not ln.strip().startswith(".line")]
                if body_lines in (
                    [".registers 2", f"const/4 v0, {val}", "return v0"],
                    [".registers 1", f"const/4 p0, {val}", "return p0"],
                ):
                    return block
                return "\n".join((
                    header,
                    "    .registers 2",
                    "",
                    f"    const/4 v0, {val}",
                    "",
                    "    return v0",
                    ".end method",
                ))

            text, did = _patch_method(text, desc, _transform)
            changed = changed or did
        return text, changed

    return _patch


def patch_applock_controller_smali(text):
    def _transform(block):
        has_my_user = "Landroid/os/UserHandle;->myUserId()I" in block
        has_cn = "Lcom/samsung/android/settings/Rune;->SUPPORT_SMARTMANAGER_CN:Z" in block
        if not has_cn and has_my_user:
            return block
        cn_pattern = re.compile(
            r"\n\s*sget-boolean ([vp]\d+), Lcom/samsung/android/settings/Rune;->SUPPORT_SMARTMANAGER_CN:Z\n\s*"
            r"if-eqz \1, :[A-Za-z0-9_]+\s*\n"
        )
        matches = list(cn_pattern.finditer(block))
        if len(matches) != 1 or not has_my_user:
            raise RuntimeError("Unexpected AppLockPreferenceController.getAvailabilityStatus() body")
        m = matches[0]
        return block[:m.start()] + "\n" + block[m.end():]

    text, changed = _patch_method(text, "getAvailabilityStatus()I", _transform)
    return text, changed


def _archive_aligned(tools, archive_path):
    res = subprocess.run([str(tools / "zipalign"), "-c", "4", str(archive_path)], capture_output=True)
    return res.returncode == 0


def _patch_archive(checkout, archive_path, dex_patchers, extra_unica_smali=None, preserve_oem_cert=True):
    """Baksmali-patch target DEXes in a JAR/APK, append UN1CA DEX if needed, zipalign & preserve OEM sig."""
    tools = _tools_dir(checkout)
    with zipfile.ZipFile(archive_path) as zf:
        if zf.testzip() is not None:
            raise RuntimeError(f"Corrupt input archive: {archive_path}")
        dex_names = sorted(
            [zi.filename for zi in zf.infolist() if re.fullmatch(r"classes\d*\.dex", zi.filename)],
            key=lambda n: 1 if n == "classes.dex" else int(n[7:-4]),
        )
    if not dex_names:
        raise RuntimeError(f"No classes*.dex found in {archive_path}")

    needs_unica_dex = False
    next_unica_dex_name = None
    expected_unica_descs = None
    if extra_unica_smali is not None:
        expected_unica_descs = {
            f"L{rel[:-6]};" for rel in extra_unica_smali
        }
        existing_unica = set()
        with zipfile.ZipFile(archive_path) as zf:
            for dname in dex_names:
                for cls in dex_classes(zf.read(dname)):
                    if cls.startswith("Lio/mesalabs/unica/"):
                        existing_unica.add(cls)
        if not existing_unica:
            needs_unica_dex = True
            next_num = (1 if dex_names[-1] == "classes.dex" else int(dex_names[-1][7:-4])) + 1
            next_unica_dex_name = f"classes{next_num}.dex"
        elif existing_unica != expected_unica_descs:
            raise RuntimeError(
                f"Partial UN1CA classes already present in {archive_path}: "
                f"missing={sorted(expected_unica_descs - existing_unica)}"
            )

    with tempfile.TemporaryDirectory(prefix="s10-fwsec-") as tmp:
        tmp_dir = Path(tmp)
        replaced_dexes = {}

        with zipfile.ZipFile(archive_path) as zf:
            for dex_name, file_patchers in dex_patchers.items():
                if dex_name not in dex_names:
                    raise RuntimeError(f"Missing {dex_name} in {archive_path}")
                dex_bytes = zf.read(dex_name)
                before_classes = set(dex_classes(dex_bytes))
                in_dex = tmp_dir / f"in_{dex_name}"
                in_dex.write_bytes(dex_bytes)
                smali_dir = tmp_dir / f"smali_{dex_name[:-4]}"
                subprocess.run(["/usr/bin/baksmali", "d", "-o", str(smali_dir), str(in_dex)], check=True)
                dex_changed = False
                for rel_smali, patcher in file_patchers.items():
                    target_smali = smali_dir / rel_smali
                    if not target_smali.is_file():
                        raise RuntimeError(f"Missing target smali {rel_smali} in {archive_path}:{dex_name}")
                    updated, did = patcher(target_smali.read_text(encoding="utf-8"))
                    if did:
                        target_smali.write_text(updated, encoding="utf-8")
                        dex_changed = True
                if dex_changed:
                    out_dex = tmp_dir / f"out_{dex_name}"
                    subprocess.run(["/usr/bin/smali", "a", "-a", "35", "-o", str(out_dex), str(smali_dir)], check=True)
                    new_bytes = out_dex.read_bytes()
                    after_classes = set(dex_classes(new_bytes))
                    if before_classes != after_classes:
                        raise RuntimeError(
                            f"DEX class inventory drifted for {archive_path}:{dex_name}: "
                            f"added={after_classes - before_classes} removed={before_classes - after_classes}"
                        )
                    replaced_dexes[dex_name] = new_bytes

        if needs_unica_dex:
            unica_dir = tmp_dir / "unica_dex_smali"
            for rel_smali, body in extra_unica_smali.items():
                dst = unica_dir / rel_smali
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_text(body, encoding="utf-8")
            unica_dex = tmp_dir / next_unica_dex_name
            subprocess.run(["/usr/bin/smali", "a", "-a", "35", "-o", str(unica_dex), str(unica_dir)], check=True)
            unica_bytes = unica_dex.read_bytes()
            if set(dex_classes(unica_bytes)) != expected_unica_descs:
                raise RuntimeError(f"Assembled {next_unica_dex_name} class set mismatch")
            replaced_dexes[next_unica_dex_name] = unica_bytes

        if not replaced_dexes:
            return False

        raw = tmp_dir / ("raw" + archive_path.suffix)
        aligned = tmp_dir / ("aligned" + archive_path.suffix)
        with zipfile.ZipFile(archive_path) as source, zipfile.ZipFile(raw, "w") as packed:
            packed.comment = source.comment
            for info in source.infolist():
                out_info = copy.copy(info)
                payload = replaced_dexes.get(info.filename, source.read(info.filename))
                if info.filename in replaced_dexes:
                    out_info.compress_type = zipfile.ZIP_STORED
                packed.writestr(out_info, payload)
            if needs_unica_dex:
                zi = zipfile.ZipInfo(next_unica_dex_name)
                zi.compress_type = zipfile.ZIP_STORED
                packed.writestr(zi, replaced_dexes[next_unica_dex_name])

        subprocess.run([str(tools / "zipalign"), "-f", "-p", "4", str(raw), str(aligned)], check=True)
        if preserve_oem_cert:
            retain_oem_certificate(archive_path, aligned)
        if not _archive_aligned(tools, aligned):
            raise RuntimeError(f"Output archive failed zipalign check: {archive_path}")
        _write_atomic(archive_path, aligned.read_bytes(), reference=archive_path)
        return True


def _verify_ksu_release_baseline(system):
    props = properties(system / "build.prop")
    for key, expected in (
        ("ro.build.type", ["user"]),
        ("ro.build.tags", ["release-keys"]),
        ("ro.secure", ["1"]),
        ("ro.debuggable", ["0"]),
    ):
        if props.get(key) != expected:
            raise RuntimeError(f"Unexpected release/KSU-Next property {key}={props.get(key)}")
    for su_rel in ("bin/su", "xbin/su"):
        if (system / su_rel).exists() or (system / su_rel).is_symlink():
            raise RuntimeError(f"Unexpected su binary in system tree: {su_rel}")


def _update_build_prop(system):
    prop_path = system / "build.prop"
    lines = prop_path.read_text(encoding="utf-8").splitlines()
    current = properties(prop_path)
    changed = False
    for key, value in SYSTEM_PROPERTIES.items():
        vals = current.get(key, [])
        if len(vals) > 1:
            raise RuntimeError(f"Duplicate system property in build.prop: {key}")
        if vals == [value]:
            continue
        if vals:
            lines = [
                f"{key}={value}" if not ln.lstrip().startswith("#") and "=" in ln and ln.split("=", 1)[0].strip() == key else ln
                for ln in lines
            ]
        else:
            lines.append(f"{key}={value}")
        changed = True
    if changed:
        _write_atomic(prop_path, ("\n".join(lines) + "\n").encode("utf-8"), reference=prop_path)
    return digest(prop_path)


def patch_rkp_product_prop(text):
    """Allow the S10 Keymaster 4.0 TEE to use its factory attestation key.

    The donor's RKP-only requirement cannot be satisfied by this legacy HAL.
    This changes key provisioning policy, not certificates or attestation claims.
    """
    pattern = r"(?m)^[ \t]*remote_provisioning\.tee\.rkp_only[ \t]*=[ \t]*([^\r\n]*)$"
    matches = list(re.finditer(pattern, text))
    if len(matches) != 1 or matches[0][1].strip() not in ("0", "1", "false", "true"):
        raise ValueError("Expected one boolean TEE RKP-only product property")
    return re.sub(pattern, "remote_provisioning.tee.rkp_only=false", text)


def _update_rkp_product_prop(system):
    path = system / "product/etc/build.prop"
    if not path.is_file() or path.is_symlink():
        raise RuntimeError("Expected a regular product build.prop")
    before = path.read_text(encoding="utf-8")
    after = patch_rkp_product_prop(before)
    if after != before:
        _write_atomic(path, after.encode("utf-8"), reference=path)
    return digest(path)


def _update_property_contexts(system):
    pc_path = system / "etc/selinux/plat_property_contexts"
    text = pc_path.read_text(encoding="utf-8")
    if not text.endswith("\n"):
        text += "\n"
    existing = {}
    for ln in text.splitlines():
        s = ln.strip()
        if not s or s.startswith("#"):
            continue
        parts = s.split(None, 1)
        if len(parts) == 2:
            existing[parts[0]] = " ".join(parts[1].split())
    additions = []
    for key, spec in EXPORTED_PROPERTY_CONTEXTS:
        norm_spec = " ".join(spec.split())
        if key in existing:
            if existing[key] != norm_spec:
                raise RuntimeError(f"Conflicting property context for {key}: {existing[key]}")
            continue
        additions.append(f"{key} {spec}\n")
    if additions:
        payload = (text + "".join(additions)).encode("utf-8")
        _write_atomic(pc_path, payload, reference=pc_path)
    return digest(pc_path)


def _remove_files(system, rel_paths):
    removed = []
    for rel in rel_paths:
        target = system / rel
        if target.exists() or target.is_symlink():
            target.unlink()
            removed.append(rel)
    # Remove now-empty oat subdirectories created by ART cache cleanup.
    for rel in rel_paths:
        if "/oat/" in rel:
            parent = (system / rel).parent
            while parent != system and parent.name in ("arm", "arm64", "oat"):
                if parent.is_dir() and not any(parent.iterdir()):
                    parent.rmdir()
                    parent = parent.parent
                else:
                    break
    return removed


def _install_file(source_bytes, target, mode, sys_ref, stop_at, allow_existing=True):
    if target.is_symlink():
        raise RuntimeError(f"Refusing to overwrite symlink destination: {target}")
    if target.exists():
        if not allow_existing:
            raise RuntimeError(f"Conflicting destination exists: {target}")
        if hashlib.sha256(source_bytes).hexdigest() == digest(target):
            return
    ref_label = _selinux_label(sys_ref)
    _ensure_parent_dirs(target.parent, stop_at, sys_ref)
    _write_atomic(target, source_bytes, mode=mode, reference=sys_ref, default_label=ref_label)


def _install_applock_assets(checkout, system):
    tools = _tools_dir(checkout)
    apk_src = checkout / APPLOCK_SOURCE
    if not apk_src.is_file() or digest(apk_src) != APPLOCK_SHA256:
        raise RuntimeError("Missing or corrupted pinned AppLock.apk source")
    with zipfile.ZipFile(apk_src) as zf:
        if zf.testzip() is not None:
            raise RuntimeError("Corrupt AppLock.apk archive")
    subprocess.run([str(tools / "zipalign"), "-c", "4", str(apk_src)], check=True)
    sig_out = subprocess.run(
        ["java", "-jar", str(tools / "lib/apksigner.jar"), "verify", "--print-certs", str(apk_src)],
        check=True, capture_output=True, text=True,
    ).stdout
    signers = re.findall(r"(?m)^Signer #\d+ certificate SHA-256 digest: ([0-9a-f]+)$", sig_out)
    if signers != [PLATFORM_SIGNER]:
        raise RuntimeError(f"Unexpected AppLock.apk signer: {signers}")

    # Validate embedded AppLock permissions XML well-formedness.
    perm_root = ET.fromstring(APPLOCK_PERMISSIONS_XML)
    entries = perm_root.findall("privapp-permissions")
    if len(entries) != 1 or entries[0].get("package") != APPLOCK_PACKAGE:
        raise RuntimeError("Invalid embedded AppLock privapp-permissions XML")

    ref_file = system / "etc/sysconfig/allowed-system-preload-apps.xml"
    # Clean legacy unrenamed priv-app/AppLock if somehow staged in an older tree.
    removed = []
    legacy_dir = system / "priv-app/AppLock"
    if legacy_dir.is_dir():
        for child in sorted(legacy_dir.rglob("*"), reverse=True):
            if child.is_file() or child.is_symlink():
                removed.append(str(child.relative_to(system)))
                child.unlink()
            elif child.is_dir():
                child.rmdir()
        legacy_dir.rmdir()

    target_apk = system / APPLOCK_TARGET
    _install_file(apk_src.read_bytes(), target_apk, 0o644, ref_file, system)

    target_xml = system / APPLOCK_PERMISSION_PATH
    _install_file(APPLOCK_PERMISSIONS_XML.encode("utf-8"), target_xml, 0o644, ref_file, system)

    # Ensure com.samsung.android.applock is listed in allowed-system-preload-apps.xml.
    preload_text = ref_file.read_text(encoding="utf-8")
    preload_xml = ET.fromstring(preload_text)
    if preload_xml.tag != "config" or preload_text.count("</config>") != 1:
        raise RuntimeError("Unexpected allowed-system-preload-apps.xml")
    matches = [n for n in preload_xml if n.tag == "allowed-system-preload" and n.get("package") == APPLOCK_PACKAGE]
    if len(matches) > 1:
        raise RuntimeError("Duplicate AppLock preload entry")
    if not matches:
        updated_preload = preload_text.replace(
            "</config>", f'    <allowed-system-preload package="{APPLOCK_PACKAGE}"/>\n</config>', 1
        )
        _write_atomic(ref_file, updated_preload.encode("utf-8"), reference=ref_file)

    return {
        APPLOCK_TARGET: digest(target_apk),
        APPLOCK_PERMISSION_PATH: digest(target_xml),
        "etc/sysconfig/allowed-system-preload-apps.xml": digest(ref_file),
    }, removed


def _extract_health_arm32_lib(apk_src):
    with zipfile.ZipFile(apk_src) as zf:
        try:
            data = zf.read(HEALTH_ARM32_APK_ENTRY)
        except KeyError as error:
            raise RuntimeError(f"Missing {HEALTH_ARM32_APK_ENTRY} inside {apk_src}") from error
    if hashlib.sha256(data).hexdigest() != HEALTH_ARM32_LIB_SHA256:
        raise RuntimeError(f"Corrupted {HEALTH_ARM32_APK_ENTRY} inside {apk_src}")
    if len(data) < 20 or data[:6] != b"\x7fELF\x01\x01" or struct.unpack_from("<H", data, 18)[0] != 40:
        raise RuntimeError(f"Expected 32-bit ARM ELF for {HEALTH_ARM32_APK_ENTRY}")
    return data


def _verify_elf64_aarch64(data, label):
    if len(data) < 20 or data[:6] != b"\x7fELF\x02\x01" or struct.unpack_from("<H", data, 18)[0] != 183:
        raise RuntimeError(f"Expected 64-bit AArch64 ELF for {label}")


def _remove_hrm_feature_files(system):
    removed = []
    for rel, _sha, _mode in HRM_FEATURE_FILES:
        target = system / rel
        if target.is_symlink():
            raise RuntimeError(f"Refusing to remove symlink HRM feature file: {target}")
        if target.exists():
            if not target.is_file():
                raise RuntimeError(f"Expected regular file for HRM feature cleanup: {target}")
            target.unlink()
            removed.append(rel)
    return removed


def _install_health_assets(checkout, system, model):
    tools = _tools_dir(checkout)
    shealth_perm = system / "etc/permissions/privapp-permissions-com.sec.android.app.shealth.xml"
    if not shealth_perm.is_file():
        raise RuntimeError("Missing privapp-permissions-com.sec.android.app.shealth.xml")
    sh_root = ET.fromstring(shealth_perm.read_text(encoding="utf-8"))
    if [e.get("package") for e in sh_root.findall("privapp-permissions")] != ["com.sec.android.app.shealth"]:
        raise RuntimeError("Unexpected SHealth privapp-permissions contract")

    root = checkout / HEALTH_INPUT_ROOT
    items = list(HEALTH_FILES)
    if model in HRM_MODELS:
        items.extend(HRM_FEATURE_FILES)

    for rel, expected_sha, _mode in items:
        src = root / rel
        if not src.is_file() or digest(src) != expected_sha:
            raise RuntimeError(f"Missing or corrupted Health input file: {rel}")

    apk_src = root / "priv-app/HealthServicePAR/HealthServicePAR.apk"
    subprocess.run([str(tools / "zipalign"), "-c", "4", str(apk_src)], check=True)
    sig_out = subprocess.run(
        ["java", "-jar", str(tools / "lib/apksigner.jar"), "verify", "--print-certs", str(apk_src)],
        check=True, capture_output=True, text=True,
    ).stdout
    if re.findall(r"(?m)^Signer #\d+ certificate SHA-256 digest: ([0-9a-f]+)$", sig_out) != [PLATFORM_SIGNER]:
        raise RuntimeError("Unexpected HealthServicePAR.apk signer")

    arm32_lib_bytes = _extract_health_arm32_lib(apk_src)
    _verify_elf64_aarch64(
        (root / "priv-app/HealthServicePAR/lib/arm64/libPlatformStrings.so").read_bytes(),
        "priv-app/HealthServicePAR/lib/arm64/libPlatformStrings.so",
    )

    lib64_ref = system / "lib64/liblog.so"
    if lib64_ref.is_symlink() or not lib64_ref.is_file():
        lib64_ref = shealth_perm

    installed = {}
    for rel, _sha, mode in items:
        src = root / rel
        dst = system / rel
        payload = src.read_bytes()
        if rel == "lib64/libhr.so":
            _verify_elf64_aarch64(payload, rel)
        ref = lib64_ref if rel.startswith("lib64/") else shealth_perm
        _install_file(payload, dst, mode, ref, system)
        installed[rel] = digest(dst)

    arm32_dst = system / HEALTH_ARM32_LIB_REL
    _install_file(arm32_lib_bytes, arm32_dst, 0o644, shealth_perm, system)
    installed[HEALTH_ARM32_LIB_REL] = digest(arm32_dst)

    if model not in HRM_MODELS:
        _remove_hrm_feature_files(system)

    # Samsung's package scanner otherwise silently skips the restored service.
    from s10_audio_effects import _update_allowed_preloads_xml
    allowlist = system / "etc/sysconfig/allowed-system-preload-apps.xml"
    updated = _update_allowed_preloads_xml(allowlist.read_text(encoding="utf-8"), HEALTH_SERVICE_PACKAGE)
    _write_atomic(allowlist, updated.encode("utf-8"), reference=allowlist)
    installed[str(allowlist.relative_to(system))] = digest(allowlist)
    return installed


def _preflight_inputs(checkout, system, model):
    """Validate all target archives, property contexts, and pinned external inputs before mutating anything."""
    product_props = system / "product/etc/build.prop"
    if not product_props.is_file() or product_props.is_symlink():
        raise RuntimeError("Expected a regular product build.prop")
    patch_rkp_product_prop(product_props.read_text(encoding="utf-8"))
    for rel in (
        "framework/framework.jar",
        "framework/knoxsdk.jar",
        "framework/samsungkeystoreutils.jar",
        "priv-app/KmxService/KmxService.apk",
        "priv-app/SecSettings/SecSettings.apk",
    ):
        arc = system / rel
        if not arc.is_file() or arc.is_symlink():
            raise RuntimeError(f"Missing target archive: {arc}")
        try:
            with zipfile.ZipFile(arc) as zf:
                bad = zf.testzip()
        except zipfile.BadZipFile as error:
            raise RuntimeError(f"Corrupt input archive: {arc}") from error
        if bad is not None:
            raise RuntimeError(f"Corrupt input archive: {arc} (entry {bad})")

    # Validate external inputs (AppLock, HealthServicePAR, and property contexts) cleanly upfront.
    apk_src = checkout / APPLOCK_SOURCE
    if not apk_src.is_file() or digest(apk_src) != APPLOCK_SHA256:
        raise RuntimeError("Missing or corrupted pinned AppLock.apk source")
    health_root = checkout / HEALTH_INPUT_ROOT
    items = list(HEALTH_FILES) + (list(HRM_FEATURE_FILES) if model in HRM_MODELS else [])
    for rel, expected_sha, _mode in items:
        src = health_root / rel
        if not src.is_file() or digest(src) != expected_sha:
            raise RuntimeError(f"Missing or corrupted Health input file: {rel}")
    _extract_health_arm32_lib(health_root / "priv-app/HealthServicePAR/HealthServicePAR.apk")


def configure(checkout, system, vendor):
    """Apply #3 PIF/Keybox, #12 KnoxPatch/Samsung Health, and #16 App Lock idempotently."""
    hardware = properties(vendor / "build.prop")
    model_vals = hardware.get("ro.product.vendor.model", [])
    if (hardware.get("ro.board.platform") != ["universal9820"]
            or len(model_vals) != 1 or model_vals[0] not in MODELS):
        raise RuntimeError("Expected a supported Exynos S10 hardware target")
    model = model_vals[0]
    if properties(system / "build.prop").get("ro.build.version.sdk") != ["37"]:
        raise RuntimeError("Expected SDK 37 One UI 9 system target")
    if ET.parse(system / "etc/floating_feature.xml").getroot().tag != "SecFloatingFeatureSet":
        raise RuntimeError("Unexpected floating_feature.xml root")

    _verify_ksu_release_baseline(system)
    unica_smali = extract_unica_smali(checkout)
    _preflight_inputs(checkout, system, model)

    files = {}
    removed_files = []

    fw_rel = "framework/framework.jar"
    fw_patchers = {
        "classes.dex": {
            "android/app/Instrumentation.smali": patch_instrumentation_smali,
        },
        "classes2.dex": {
            "android/security/keystore2/AndroidKeyStoreSpi.smali": patch_android_keystore_spi_smali,
            "android/security/keystore2/KeymasterUtils.smali": patch_keymaster_utils_smali,
        },
        "classes3.dex": {
            "android/os/SystemProperties.smali": patch_system_properties_smali,
            "android/security/KeyStore2.smali": patch_keystore2_smali,
        },
        "classes4.dex": {
            "android/system/keystore2/IKeystoreSecurityLevel$Stub$Proxy.smali":
                make_keystore_proxy_patcher("android/system/keystore2/IKeystoreSecurityLevel$Stub$Proxy.smali"),
            "android/system/keystore2/IKeystoreService$Stub$Proxy.smali":
                make_keystore_proxy_patcher("android/system/keystore2/IKeystoreService$Stub$Proxy.smali"),
        },
        "classes5.dex": {
            "com/android/internal/org/bouncycastle/jcajce/provider/asymmetric/EC$Mappings.smali":
                patch_ec_mappings_smali,
        },
        "classes6.dex": {
            "com/samsung/android/rune/CoreRune.smali": patch_corerune_smali,
        },
    }
    _patch_archive(checkout, system / fw_rel, fw_patchers, extra_unica_smali=unica_smali, preserve_oem_cert=True)
    from s10_pif_runtime import configure as configure_pif_runtime
    configure_pif_runtime(checkout, system)
    files[fw_rel] = digest(system / fw_rel)

    knox_rel = "framework/knoxsdk.jar"
    _patch_archive(
        checkout,
        system / knox_rel,
        {
            "classes.dex": {
                "com/samsung/android/knox/EnterpriseDeviceManager.smali": patch_edm_smali,
                "com/samsung/android/knox/EdmUtils.smali": patch_edm_utils_verify,
            },
        },
        preserve_oem_cert=True,
    )
    files[knox_rel] = digest(system / knox_rel)

    sku_rel = "framework/samsungkeystoreutils.jar"
    _patch_archive(
        checkout,
        system / sku_rel,
        {
            "classes.dex": {
                "com/samsung/android/security/keystore/AttestParameterSpec.smali":
                    _make_simple_return_patcher((("isVerifiableIntegrity()Z", "0x1"),)),
            },
        },
        preserve_oem_cert=True,
    )
    files[sku_rel] = digest(system / sku_rel)

    kmx_rel = "priv-app/KmxService/KmxService.apk"
    rot_patcher = _make_simple_return_patcher((("getVerifiedBootState()I", "0x0"), ("isDeviceLocked()Z", "0x1")))
    status_full_patcher = _make_simple_return_patcher((("getStatus()I", "0x0"), ("isNormal()Z", "0x1")))
    status_normal_patcher = _make_simple_return_patcher((("isNormal()Z", "0x1"),))
    _patch_archive(
        checkout,
        system / kmx_rel,
        {
            "classes2.dex": {
                "com/samsung/android/kmxservice/common/util/RootOfTrust.smali": rot_patcher,
                "com/samsung/android/kmxservice/common/util/IntegrityStatus.smali": status_full_patcher,
                "com/samsung/android/kmxservice/fabrickeystore/keystore/cert/RootOfTrust.smali": rot_patcher,
                "com/samsung/android/kmxservice/fabrickeystore/keystore/cert/IntegrityStatus.smali": status_normal_patcher,
                "com/samsung/android/kmxservice/sdk/trustchain/util/RootOfTrust.smali": rot_patcher,
                "com/samsung/android/kmxservice/sdk/trustchain/util/IntegrityStatus.smali": status_full_patcher,
            },
        },
        preserve_oem_cert=True,
    )
    files[kmx_rel] = digest(system / kmx_rel)

    settings_rel = "priv-app/SecSettings/SecSettings.apk"
    _patch_archive(
        checkout,
        system / settings_rel,
        {
            "classes3.dex": {
                "com/samsung/android/settings/usefulfeature/applock/AppLockPreferenceController.smali":
                    patch_applock_controller_smali,
            },
        },
        preserve_oem_cert=True,
    )
    files[settings_rel] = digest(system / settings_rel)

    removed_files.extend(_remove_files(system, WSM_SYSTEM_FILES + STALE_OAT_FILES))

    files["build.prop"] = _update_build_prop(system)
    files["product/etc/build.prop"] = _update_rkp_product_prop(system)
    files["etc/selinux/plat_property_contexts"] = _update_property_contexts(system)

    applock_files, applock_removed = _install_applock_assets(checkout, system)
    files.update(applock_files)
    removed_files.extend(applock_removed)

    if model not in HRM_MODELS:
        removed_files.extend(_remove_hrm_feature_files(system))
    files.update(_install_health_assets(checkout, system, model))

    return {
        "model": model,
        "files": files,
        "removed_files": sorted(set(removed_files)),
        "knox_api_level": int(KNOX_API_LEVEL),
        "pif_out_of_the_box": {
            "enabled": True,
            "tier": "BASIC / spoofed Build props (software fallback when blocking DroidGuard key attestation)",
            "keybox_active_by_default": False,
            "strong_device_integrity_note": (
                "DEVICE and STRONG are server verdicts, not guaranteed by local hooks or keybox data. "
                "Preserve the factory attestation chain and verify actual Google responses."
            ),
            "legacy_tee_factory_attestation_enabled": True,
        },
        "applock_enabled": True,
        "hrm_features_installed": model in HRM_MODELS,
        "services_jar_modified": False,
        "policy_allow_rules_added": False,
    }


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--system", type=Path, required=True)
    parser.add_argument("--vendor", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(configure(args.checkout, args.system, args.vendor), indent=2))


if __name__ == "__main__":
    main()
