#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Inject automatic Galaxy S26 AI hooks, Gallery/Bixby floating features, and official AI priv-apps."""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))

from build_artisan_control import dex_classes
from s10_face_unlock import READ_ONLY_REL, ROOT as FACE_ROOT, _safe
from s10_models import digest
import s10_photo_assist_fix
import s10_r8_apps as r8_apps
from s10_services_display_frp import (
    ZIPALIGN_REL,
    _atomic_replace,
    _check_class_header,
    _find_method,
    _patch_archive_dexes,
)

FRAMEWORK_REL = "framework/framework.jar"
SERVICES_REL = "framework/services.jar"
FLOATING_FEATURE_REL = "etc/floating_feature.xml"
ALLOWED_PRELOAD_REL = "etc/sysconfig/allowed-system-preload-apps.xml"
DEFAULT_INPUT_REL = "out/inputs/r37-r9-galaxy-ai"

HOOK_OWNER = "Lio/mesalabs/unica/GalaxyAiHooks;"
HOOK_SMALI_REL = "io/mesalabs/unica/GalaxyAiHooks.smali"
HOOK_JAVA_REL = "packages/GalaxyAiHooks/src/io/mesalabs/unica/GalaxyAiHooks.java"
KNOX_OWNER = "Lio/mesalabs/unica/KnoxPatchHooks;"
SYSPROP_OWNER = "Landroid/os/SystemProperties;"
PIF_OWNER = "Lio/mesalabs/unica/PlayIntegrityHooks;"
SYSCONFIG_OWNER = "Lcom/android/server/SystemConfig;"

ENN_COMPAT_LIB_NAME = "libenn_user_lib.so"
ENN_COMPAT_LIB_REL = f"lib64/{ENN_COMPAT_LIB_NAME}"
ENN_COMPAT_PUBLIC_ENTRY = f"{ENN_COMPAT_LIB_NAME} 64 nopreload"
PUBLIC_LIBRARIES_REL = "etc/public.libraries.txt"
S10_NATIVE_SHARED_LIBS_REL = "etc/s10_native_shared_libraries.txt"
S10_NATIVE_SHARED_LIBS_DEVICE_PATH = "/system/etc/s10_native_shared_libraries.txt"
SYSTEM_LIB_SELINUX = b"u:object_r:system_lib_file:s0\x00"

# Every Enn* C API symbol imported by S26 OfflineLanguageModel (4.1.01.25) and
# SamsungAiCore (3.0.02.18) libenn_public_api_cpp_lib.so.
ENN_EXPORTED_SYMBOLS: tuple[str, ...] = (
    "EnnAllocateAllBuffersWithSessionId",
    "EnnBufferCommitWithSessionId",
    "EnnBufferUncommitWithSessionId",
    "EnnCloseModel",
    "EnnCreateBuffer",
    "EnnCreateBufferCache",
    "EnnCreateBufferCacheWithFlag",
    "EnnCreateBufferFromFdWithFlag",
    "EnnCreateBufferFromFdWithOffset",
    "EnnCreateBufferWithFlag",
    "EnnDeinitialize",
    "EnnDspGetSessionId",
    "EnnExecuteCommand",
    "EnnExecuteModelBatch",
    "EnnExecuteModelCancelWithSessionId",
    "EnnExecuteModelFastIpc",
    "EnnExecuteModelWithSessionBatch",
    "EnnExecuteModelWithSessionBatchCancel",
    "EnnExecuteModelWithSessionId",
    "EnnExecuteModelWithSessionIdAndFlag",
    "EnnExecuteModelWithSessionIdAsync",
    "EnnExecuteModelWithSessionIdWait",
    "EnnGenerateBufferSpace",
    "EnnGetBufferInfoByIndex",
    "EnnGetBufferInfoByLabel",
    "EnnGetBufferMetaByIndex",
    "EnnGetBufferMetaByLabel",
    "EnnGetBuffersInfo",
    "EnnGetFileDescriptorFromEnnBuffer",
    "EnnGetMetaInfo",
    "EnnGetPreferenceCoreAffinity",
    "EnnGetPreferencePerfMode",
    "EnnGetPreferencePresetId",
    "EnnGetPreferencePriority",
    "EnnGetPreferenceTargetLatency",
    "EnnGetPreferenceTimeOut",
    "EnnGetPreferenceTriggerMode",
    "EnnInitialize",
    "EnnOpenModel",
    "EnnOpenModelFromFd",
    "EnnOpenModelFromFdWithWeight",
    "EnnOpenModelFromMemory",
    "EnnOpenModelFromMemoryWithWeight",
    "EnnOpenModelWithFileOpenFd",
    "EnnOpenModelWithFileOpenFdWeight",
    "EnnOpenModelWithWeight",
    "EnnPrepareBatch",
    "EnnProfileAppExecEnd",
    "EnnProfileAppExecStart",
    "EnnReleaseBuffer",
    "EnnReleaseBuffers",
    "EnnResetPreferenceAsDefault",
    "EnnSecureClose",
    "EnnSecureOpen",
    "EnnSetBufferByIndexWithSessionId",
    "EnnSetBufferByIndexWithStep",
    "EnnSetBufferByLabelWithSessionId",
    "EnnSetBufferByLabelWithStep",
    "EnnSetBuffersWithSessionId",
    "EnnSetExecMsgAlwaysOff",
    "EnnSetExecMsgAlwaysOn",
    "EnnSetExecMsgRate",
    "EnnSetExecuteOffsetByIndex",
    "EnnSetExecuteOffsetByLabel",
    "EnnSetFastIpc",
    "EnnSetPreferenceCoreAffinity",
    "EnnSetPreferencePerfMode",
    "EnnSetPreferencePresetId",
    "EnnSetPreferencePriority",
    "EnnSetPreferenceTargetLatency",
    "EnnSetPreferenceTimeOut",
    "EnnSetPreferenceTriggerMode",
    "EnnUnsetBuffersWithSessionId",
    "EnnUnsetFastIpc",
    "EnnUpdateBatchInfo",
    "EnnUpdateBufferInfoByIndexWithSessionId",
    "EnnUpdateBufferInfoByLabelWithSessionId",
    "EnnUpdateBufferWithSessionId",
)

GALAXY_AI_APK_SPECS = (
    {
        "key": "SCPMClient",
        "package": "com.samsung.android.scpm",
        "dst_rel": "priv-app/SCPMClient/SCPMClient.apk",
        "perms_rel": "etc/permissions/privapp-permissions-com.samsung.android.scpm.xml",
        "extract_arm64_libs": False,
    },
    {
        "key": "SamsungCoreServices",
        "package": "com.samsung.android.scs",
        "dst_rel": "priv-app/SamsungCoreServices/SamsungCoreServices.apk",
        "perms_rel": "etc/permissions/privapp-permissions-com.samsung.android.scs.xml",
        "extract_arm64_libs": False,
    },
    {
        "key": "PhotoEditor_Full",
        "package": "com.sec.android.mimage.photoretouching",
        "dst_rel": "priv-app/PhotoEditor_Full/PhotoEditor_Full.apk",
        "perms_rel": "etc/permissions/privapp-permissions-com.sec.android.mimage.photoretouching.xml",
        "extract_arm64_libs": True,
    },
    {
        "key": "VisualCloudCore",
        "package": "com.samsung.android.visual.cloudcore",
        "dst_rel": "priv-app/VisualCloudCore/VisualCloudCore.apk",
        "perms_rel": "etc/permissions/privapp-permissions-com.samsung.android.visual.cloudcore.xml",
        "extract_arm64_libs": True,
    },
    {
        "key": "SketchBook",
        "package": "com.samsung.android.app.sketchbook",
        "dst_rel": "priv-app/SketchBook/SketchBook.apk",
        "perms_rel": "etc/permissions/privapp-permissions-com.samsung.android.app.sketchbook.xml",
        "extract_arm64_libs": True,
    },
)

FLOATING_FEATURE_UPDATES = (
    ("SEC_FLOATING_FEATURE_COMMON_SUPPORT_BIXBY", "TRUE"),
    ("SEC_FLOATING_FEATURE_GENAI_SUPPORT_C2PA", "TRUE"),
    ("SEC_FLOATING_FEATURE_GALLERY_CONFIG_PBE", "TRUE"),
    ("SEC_FLOATING_FEATURE_GALLERY_CONFIG_BEST_FACE_MODE", "GENIMAGE"),
)

PET_DETECTOR_LIB_NAME = "libPetDetector_v1.camera.samsung.so"
# mov x0, xzr; ret -> returns NULL cleanly so liblvm_utility skips missing /vendor/etc/petdetector/
_AARCH64_RETURN_NULL_PATCH = struct.pack("<2I", 0xAA1F03E0, 0xD65F03C0)
# stp x29, x30, [sp, #-16]!; cbz x1, +12; mov w0, wzr; blr x1; mov w0, wzr; ldp x29, x30, [sp], #16; ret
_AARCH64_INIT_CB_FAIL_PATCH = struct.pack(
    "<7I",
    0xA9BF7BFD,
    0xB4000061,
    0x2A1F03E0,
    0xD63F0020,
    0x2A1F03E0,
    0xA8C17BFD,
    0xD65F03C0,
)


def _assert_writable_system(checkout: Path, system_dir: Path) -> None:
    if any(
        system_dir.resolve().is_relative_to(p.resolve())
        for p in (FACE_ROOT / READ_ONLY_REL, checkout / READ_ONLY_REL)
    ):
        raise ValueError("The r36 reference is read-only")


def compile_galaxy_ai_hooks_smali(checkout: Path) -> str:
    """Compile GalaxyAiHooks.java directly against android.jar + D8 and disassemble to single-class smali."""
    checkout = Path(checkout)
    sdk = checkout / "out/host-tools/android-sdk-36"
    android_jar = sdk / "platform/android-36-ext19/android.jar"
    d8_jar = sdk / "build-tools/android-16/lib/d8.jar"
    java_src = checkout / HOOK_JAVA_REL
    for req in (android_jar, d8_jar, java_src):
        if not req.is_file():
            raise FileNotFoundError(f"Missing required GalaxyAiHooks build input: {req}")

    with tempfile.TemporaryDirectory(prefix="s10-galaxy-ai-dex-") as td:
        tmp = Path(td)
        classes = tmp / "classes"
        dex_dir = tmp / "dex"
        smali_dir = tmp / "smali"
        for d in (classes, dex_dir, smali_dir):
            d.mkdir(parents=True)

        subprocess.run(
            [
                "javac",
                "--release",
                "8",
                "-classpath",
                str(android_jar),
                "-d",
                str(classes),
                str(java_src),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        compiled_classes = sorted(classes.rglob("*.class"))
        if [c.name for c in compiled_classes] != ["GalaxyAiHooks.class"]:
            raise ValueError(
                f"Expected single GalaxyAiHooks.class without inner classes, got {[c.name for c in compiled_classes]}"
            )
        subprocess.run(
            [
                "java",
                "-cp",
                str(d8_jar),
                "com.android.tools.r8.D8",
                "--min-api",
                "31",
                "--lib",
                str(android_jar),
                "--output",
                str(dex_dir),
                str(compiled_classes[0]),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        dex_file = dex_dir / "classes.dex"
        owners = dex_classes(dex_file.read_bytes())
        if owners != [HOOK_OWNER]:
            raise ValueError(f"Unexpected DEX class list for GalaxyAiHooks: {owners}")

        subprocess.run(
            ["baksmali", "d", "--debug-info", "false", "-l", "-o", str(smali_dir), str(dex_file)],
            check=True,
            capture_output=True,
            text=True,
        )
        smali_file = smali_dir / HOOK_SMALI_REL
        if not smali_file.is_file():
            raise FileNotFoundError(f"Missing disassembled {smali_file}")
        return smali_file.read_text(encoding="utf-8")


def _ensure_galaxy_ai_hooks_class(framework_jar: Path, hooks_smali: str, zipalign_bin: Path) -> dict:
    """Inject or update Lio/mesalabs/unica/GalaxyAiHooks; in the UN1CA hooks DEX of framework.jar."""
    with zipfile.ZipFile(framework_jar, "r") as zf:
        if zf.testzip() is not None:
            raise ValueError(f"Corrupt zip archive: {framework_jar}")
        dex_entries = [n for n in zf.namelist() if re.fullmatch(r"classes\d*\.dex", n)]
        entry_classes = {n: set(dex_classes(zf.read(n))) for n in dex_entries}
        existing_entries = [n for n, cls in entry_classes.items() if HOOK_OWNER in cls]
        if existing_entries:
            if len(existing_entries) != 1:
                raise ValueError(f"Expected at most 1 DEX owning {HOOK_OWNER}, found {existing_entries}")
            target_dex = existing_entries[0]
            expected_owners = set(entry_classes[target_dex])
        else:
            pif_matches = [n for n, cls in entry_classes.items() if PIF_OWNER in cls]
            if len(pif_matches) != 1:
                raise ValueError(f"Expected 1 DEX owning {PIF_OWNER} in {framework_jar}, found {pif_matches}")
            target_dex = pif_matches[0]
            expected_owners = set(entry_classes[target_dex]) | {HOOK_OWNER}

        with tempfile.TemporaryDirectory(prefix="s10-galaxy-ai-cls-") as td:
            tmp = Path(td)
            smali_dir = tmp / "smali"
            out_dex = tmp / f"patched_{target_dex}"
            subprocess.run(
                [
                    "baksmali",
                    "d",
                    "--debug-info",
                    "false",
                    "-l",
                    "-j",
                    "8",
                    "-o",
                    str(smali_dir),
                    f"{framework_jar}/{target_dex}",
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            dst_smali = smali_dir / HOOK_SMALI_REL
            if dst_smali.is_file() and dst_smali.read_text(encoding="utf-8") == hooks_smali:
                return {"changed": False, "dex": target_dex, "sha256": digest(framework_jar)}
            dst_smali.parent.mkdir(parents=True, exist_ok=True)
            dst_smali.write_text(hooks_smali, encoding="utf-8")
            subprocess.run(
                ["smali", "a", "-a", "35", "-j", "8", "-o", str(out_dex), str(smali_dir)],
                check=True,
                capture_output=True,
                text=True,
            )
            new_dex = out_dex.read_bytes()
            if set(dex_classes(new_dex)) != expected_owners:
                raise ValueError(f"Unexpected class inventory after injecting {HOOK_OWNER}")

            raw_jar = tmp / "raw.jar"
            aligned_jar = tmp / "aligned.jar"
            with zipfile.ZipFile(raw_jar, "w") as out:
                out.comment = zf.comment
                for info in zf.infolist():
                    payload = new_dex if info.filename == target_dex else zf.read(info.filename)
                    zi = copy.copy(info)
                    zi.flag_bits &= ~0x08
                    out.writestr(zi, payload, compress_type=info.compress_type)
            with zipfile.ZipFile(raw_jar, "r") as check_zf:
                for name in zf.namelist():
                    if name != target_dex and check_zf.read(name) != zf.read(name):
                        raise ValueError(f"Unrelated entry changed in {framework_jar.name}: {name}")
            subprocess.run(
                [str(zipalign_bin), "-f", "-p", "4", str(raw_jar), str(aligned_jar)],
                check=True,
                capture_output=True,
                text=True,
            )
            subprocess.run(
                [str(zipalign_bin), "-c", "-p", "4", str(aligned_jar)],
                check=True,
                capture_output=True,
                text=True,
            )
            _atomic_replace(framework_jar, aligned_jar.read_bytes())

    return {"changed": True, "dex": target_dex, "sha256": digest(framework_jar)}


def patch_knox_patch_hooks_smali(smali_text: str) -> tuple[str, bool]:
    """Wire GalaxyAiHooks.init and GalaxyAiHooks.onSystemPropertiesGet into KnoxPatchHooks safely."""
    _check_class_header(smali_text, KNOX_OWNER)
    text = smali_text
    changed = False

    init_call = f"{HOOK_OWNER}->init(Landroid/content/Context;)V"
    init_method = _find_method(text, "init(Landroid/content/Context;)V")
    init_body = init_method.group(0)
    if init_call not in init_body:
        init_anchor_re = re.compile(
            r"(    :cond_[0-9a-f]+\n+    sput-object v0, Lio/mesalabs/unica/KnoxPatchHooks;->sPackageName:Ljava/lang/String;)"
        )
        matches = list(init_anchor_re.finditer(init_body))
        if len(matches) != 1:
            raise ValueError(
                f"Expected 1 sPackageName store anchor in KnoxPatchHooks.init, found {len(matches)}"
            )
        new_init_body = init_anchor_re.sub(
            rf"\1\n\n    invoke-static {{p0}}, {init_call}",
            init_body,
            count=1,
        )
        text = text[: init_method.start()] + new_init_body + text[init_method.end() :]
        changed = True

    get_call = f"{HOOK_OWNER}->onSystemPropertiesGet(Ljava/lang/String;)Ljava/lang/String;"
    get_method = _find_method(text, "onSystemPropertiesGet(Ljava/lang/String;)Ljava/lang/String;")
    get_body = get_method.group(0)
    if get_call not in get_body:
        fallback_re = re.compile(
            r"(    :cond_[0-9a-f]+\n+)    const/4 v0, 0x0(\n+    :goto_[0-9a-f]+)"
        )
        matches = list(fallback_re.finditer(get_body))
        if len(matches) != 1:
            raise ValueError(
                f"Expected 1 fallback null return in KnoxPatchHooks.onSystemPropertiesGet, found {len(matches)}"
            )
        replacement = (
            rf"\1    invoke-static {{p0}}, {get_call}\n\n"
            "    move-result-object v0\n\n"
            r"    return-object v0\2"
        )
        new_get_body = fallback_re.sub(replacement, get_body, count=1)
        text = text[: get_method.start()] + new_get_body + text[get_method.end() :]
        changed = True

    return text, changed


def patch_system_properties_smali(smali_text: str) -> tuple[str, bool]:
    """Intercept SystemProperties.getInt(String, int) via GalaxyAiHooks.onSystemPropertiesGetInt."""
    _check_class_header(smali_text, SYSPROP_OWNER)
    hook_call = f"{HOOK_OWNER}->onSystemPropertiesGetInt(Ljava/lang/String;)Ljava/lang/Integer;"
    method = _find_method(smali_text, "getInt(Ljava/lang/String;I)I")
    body = method.group(0)
    if hook_call in body:
        return smali_text, False

    if "    .locals 0\n" in body:
        updated_body = body.replace("    .locals 0\n", "    .locals 1\n", 1)
    elif "    .registers 2\n" in body:
        updated_body = body.replace("    .registers 2\n", "    .registers 3\n", 1)
    else:
        raise ValueError("Unexpected register directive in SystemProperties.getInt(String, int)")

    anchor = "    invoke-static {p0, p1}, Landroid/os/SystemProperties;->native_get_int(Ljava/lang/String;I)I"
    if updated_body.count(anchor) != 1:
        raise ValueError("Expected single native_get_int call in SystemProperties.getInt")

    hook = (
        f"    invoke-static {{p0}}, {hook_call}\n\n"
        "    move-result-object v0\n\n"
        "    if-eqz v0, :cond_s10_ai_orig\n\n"
        "    invoke-virtual {v0}, Ljava/lang/Integer;->intValue()I\n\n"
        "    move-result v0\n\n"
        "    return v0\n\n"
        "    :cond_s10_ai_orig\n"
        + anchor
    )
    updated_body = updated_body.replace(anchor, hook, 1)
    new_text = smali_text[: method.start()] + updated_body + smali_text[method.end() :]
    return new_text, True


def patch_floating_features(system_dir: Path) -> dict:
    """Enable Bixby and Gallery/PhotoEditor AI flags while asserting side-key/UPSM/offline-LLM stay FALSE."""
    ff_path = Path(system_dir) / FLOATING_FEATURE_REL
    _safe(ff_path, Path(system_dir))
    orig = ff_path.read_text(encoding="utf-8")
    for false_tag in (
        "SEC_FLOATING_FEATURE_BIXBY_SUPPORT_LONG_KEY_SERVICE",
        "SEC_FLOATING_FEATURE_COMMON_SUPPORT_ULTRA_POWER_SAVING",
    ):
        if f"<{false_tag}>FALSE</{false_tag}>" not in orig:
            raise ValueError(f"Expected {false_tag} to remain FALSE in {ff_path}")

    offline_tag = "SEC_FLOATING_FEATURE_GENAI_SUPPORT_OFFLINE_LANGUAGEMODEL"
    if f"<{offline_tag}>" in orig and f"<{offline_tag}>FALSE</{offline_tag}>" not in orig:
        raise ValueError(f"Expected {offline_tag} to remain FALSE in {ff_path}")

    updated = orig
    updated_tags: dict[str, str] = {}
    final_values: dict[str, str] = {}

    for tag, target_val in FLOATING_FEATURE_UPDATES:
        pat = re.compile(rf"(<{tag}>)(.*?)(</{tag}>)")
        matches = list(pat.finditer(updated))
        if len(matches) > 1:
            raise ValueError(f"Expected at most 1 {tag} tag in {ff_path}, found {len(matches)}")
        if len(matches) == 1:
            if matches[0].group(2).strip() != target_val:
                updated = pat.sub(rf"\g<1>{target_val}\g<3>", updated, count=1)
                updated_tags[tag] = target_val
        else:
            root_close = re.search(r"([ \t]*</[A-Za-z0-9_]+>\s*)$", updated)
            if not root_close:
                raise ValueError(f"Could not locate closing root element in {ff_path}")
            insert_pos = root_close.start(1)
            prefix = "" if insert_pos == 0 or updated[insert_pos - 1] == "\n" else "\n"
            updated = updated[:insert_pos] + f"{prefix}    <{tag}>{target_val}</{tag}>\n" + updated[insert_pos:]
            updated_tags[tag] = target_val
        final_values[tag] = target_val

    if updated != orig:
        ET.fromstring(updated)
        r8_apps._write_text_preserving_meta(ff_path, updated)
    return {"changed": updated != orig, "value": "TRUE", "updated": updated_tags, "features": final_values}


def patch_floating_feature_bixby(system_dir: Path) -> dict:
    """Backwards-compatible wrapper enabling Bixby and Gallery/PhotoEditor AI floating features."""
    return patch_floating_features(system_dir)


def _ensure_or_create_privapp_permissions_xml(
    perms_xml: Path, package: str, perms: tuple[str, ...]
) -> list[str]:
    """Create a minimal `<permissions/>` file if absent, then ensure every privileged permission."""
    perms_xml = Path(perms_xml)
    if not perms_xml.is_file():
        perms_xml.parent.mkdir(parents=True, exist_ok=True)
        r8_apps._apply_system_meta(perms_xml.parent, 0o755, r8_apps.SYSTEM_FILE_SELINUX)
        tmp = perms_xml.with_name(f".{perms_xml.name}.tmp")
        tmp.write_text('<?xml version="1.0" encoding="utf-8"?>\n<permissions/>\n', encoding="utf-8")
        r8_apps._apply_system_meta(tmp, 0o644, r8_apps.SYSTEM_FILE_SELINUX)
        tmp.replace(perms_xml)
    return r8_apps.ensure_privapp_permissions_xml(perms_xml, {package: tuple(perms)}).get(package, [])


def patch_pet_detector_so(so_bytes: bytes) -> bytes:
    """Stub PetDetectorWrapper create/init_Cb in libPetDetector_v1.camera.samsung.so to avoid missing-/vendor abort."""
    if len(so_bytes) < 64 or so_bytes[:7] != b"\x7fELF\x02\x01\x01":
        raise ValueError("Expected 64-bit little-endian ELF binary")

    (
        _e_type,
        e_machine,
        _e_version,
        _e_entry,
        _e_phoff,
        e_shoff,
        _e_flags,
        _e_ehsize,
        _e_phentsize,
        _e_phnum,
        e_shentsize,
        e_shnum,
        _e_shstrndx,
    ) = struct.unpack_from("<HHIQQQIHHHHHH", so_bytes, 16)
    if e_machine != 183:
        raise ValueError(f"Expected AArch64 ELF (e_machine=183), got {e_machine}")
    if e_shentsize != 64 or e_shnum == 0:
        raise ValueError(f"Unexpected ELF section header table: shentsize={e_shentsize}, shnum={e_shnum}")
    if e_shoff + e_shnum * e_shentsize > len(so_bytes):
        raise ValueError("ELF section header table extends beyond file end")

    shdrs = [
        struct.unpack_from("<IIQQQQIIQQ", so_bytes, e_shoff + idx * e_shentsize)
        for idx in range(e_shnum)
    ]

    dynsym_hdr = next((hdr for hdr in shdrs if hdr[1] == 11), None)
    if dynsym_hdr is None:
        raise ValueError("Missing SHT_DYNSYM section in ELF")
    _dynsym_name, _dynsym_type, _dynsym_flags, _dynsym_addr, dynsym_off, dynsym_size, dynsym_link, _dynsym_info, _dynsym_align, dynsym_entsize = dynsym_hdr
    if dynsym_entsize != 24 or dynsym_link >= len(shdrs):
        raise ValueError(f"Invalid SHT_DYNSYM metadata: entsize={dynsym_entsize}, link={dynsym_link}")

    strtab_hdr = shdrs[dynsym_link]
    if strtab_hdr[1] != 3:
        raise ValueError(f"Linked dynsym strtab section is not SHT_STRTAB: type={strtab_hdr[1]}")
    strtab_off, strtab_size = strtab_hdr[4], strtab_hdr[5]
    strtab = so_bytes[strtab_off : strtab_off + strtab_size]

    targets = {
        "PetDetectorWrapper_create": _AARCH64_RETURN_NULL_PATCH,
        "PetDetectorWrapper_initialize_Cb": _AARCH64_INIT_CB_FAIL_PATCH,
    }
    found: dict[str, tuple[int, int, int]] = {}
    num_syms = dynsym_size // dynsym_entsize
    for sym_idx in range(num_syms):
        st_name, _st_info, _st_other, st_shndx, st_value, st_size = struct.unpack_from(
            "<IBBHQQ", so_bytes, dynsym_off + sym_idx * dynsym_entsize
        )
        if st_name >= len(strtab):
            continue
        end = strtab.find(b"\x00", st_name)
        name = (strtab[st_name:] if end == -1 else strtab[st_name:end]).decode("ascii", "ignore")
        if name in targets:
            found[name] = (st_shndx, st_value, st_size)

    missing = [name for name in targets if name not in found]
    if missing:
        raise ValueError(f"Missing expected PetDetector symbols in ELF: {missing}")

    out = bytearray(so_bytes)
    for name, patch_bytes in targets.items():
        st_shndx, st_value, st_size = found[name]
        if not (0 < st_shndx < len(shdrs)):
            raise ValueError(f"Invalid section index {st_shndx} for {name}")
        _sh_name, sh_type, sh_flags, sh_addr, sh_offset, sh_size, *_rest = shdrs[st_shndx]
        if sh_type != 1 or (sh_flags & 0x4) == 0:
            raise ValueError(f"Target section for {name} is not executable PROGBITS (type={sh_type}, flags={sh_flags:#x})")
        if st_value < sh_addr:
            raise ValueError(f"Symbol {name} virtual address {st_value:#x} precedes section addr {sh_addr:#x}")
        if st_size < len(patch_bytes):
            raise ValueError(f"Symbol {name} size {st_size} smaller than patch size {len(patch_bytes)}")
        file_off = sh_offset + (st_value - sh_addr)
        if file_off + len(patch_bytes) > sh_offset + sh_size or file_off + len(patch_bytes) > len(out):
            raise ValueError(f"Patch range for {name} exceeds target section bounds")
        out[file_off : file_off + len(patch_bytes)] = patch_bytes

    return bytes(out)


def _sync_arm64_native_libs(apk_path: Path, app_dir: Path, system_dir: Path) -> int:
    """Pre-extract `lib/arm64-v8a/*.so` to `<app_dir>/lib/arm64/` with exact SELinux/mode metadata."""
    prefix = "lib/arm64-v8a/"
    desired_shas: dict[str, str] = {}
    patched_libs: dict[str, bytes] = {}
    with zipfile.ZipFile(apk_path, "r") as zf:
        for info in zf.infolist():
            name = info.filename
            if not name.startswith(prefix) or not name.endswith(".so"):
                continue
            rel_name = name[len(prefix) :]
            if not rel_name or "/" in rel_name or rel_name in (".", ".."):
                raise ValueError(f"Unexpected native library entry {name} in {apk_path}")
            if rel_name == PET_DETECTOR_LIB_NAME:
                patched = patch_pet_detector_so(zf.read(info))
                patched_libs[rel_name] = patched
                desired_shas[rel_name] = hashlib.sha256(patched).hexdigest()
            else:
                h = hashlib.sha256()
                with zf.open(info, "r") as src_f:
                    while chunk := src_f.read(1024 * 1024):
                        h.update(chunk)
                desired_shas[rel_name] = h.hexdigest()

    lib_dir = app_dir / "lib"
    arm64_dir = lib_dir / "arm64"
    if not desired_shas:
        if lib_dir.exists():
            shutil.rmtree(lib_dir)
        return 0

    if lib_dir.is_dir() and arm64_dir.is_dir():
        lib_entries = [p.name for p in lib_dir.iterdir()]
        if lib_entries == ["arm64"]:
            existing_entries = {p.name: p for p in arm64_dir.iterdir()}
            if set(existing_entries.keys()) == set(desired_shas.keys()) and all(
                p.is_file() and r8_apps.sha256_file(p) == desired_shas[name]
                for name, p in existing_entries.items()
            ):
                return len(desired_shas)

    if lib_dir.exists():
        shutil.rmtree(lib_dir)
    stop_root = system_dir if app_dir.resolve().is_relative_to(system_dir.resolve()) else app_dir.parent
    r8_apps._ensure_dir_labeled(arm64_dir, stop_root)

    with zipfile.ZipFile(apk_path, "r") as zf:
        for rel_name in sorted(desired_shas):
            dst_so = arm64_dir / rel_name
            tmp_so = arm64_dir / f".{rel_name}.tmp"
            if rel_name in patched_libs:
                tmp_so.write_bytes(patched_libs[rel_name])
            else:
                with zf.open(prefix + rel_name, "r") as src_f, tmp_so.open("wb") as out_f:
                    shutil.copyfileobj(src_f, out_f, 1024 * 1024)
            r8_apps._apply_system_meta(tmp_so, 0o644, r8_apps.SYSTEM_FILE_SELINUX)
            tmp_so.replace(dst_so)

    return len(desired_shas)


def _manifest_declares_system_process(apk_path: Path, aapt2_cmd: str) -> bool:
    xt = subprocess.check_output(
        [aapt2_cmd, "dump", "xmltree", str(apk_path), "--file", "AndroidManifest.xml"],
        text=True,
        stderr=subprocess.STDOUT,
    )
    for line in xt.splitlines():
        if "android:process(" in line and '="system"' in line:
            return True
    return False


def install_galaxy_ai_apks(checkout: Path, system_dir: Path, inputs_dir: Path) -> dict:
    """Verify and install official Samsung-signed SCPMClient and SamsungCoreServices priv-apps."""
    checkout = Path(checkout)
    system_dir = Path(system_dir)
    inputs_dir = Path(inputs_dir)
    manifest = r8_apps._load_input_manifest(inputs_dir)
    apksigner_cmd, aapt2_cmd = r8_apps.resolve_host_tools(checkout)

    fw_res = system_dir / "framework/framework-res.apk"
    if not fw_res.is_file():
        raise FileNotFoundError(f"Missing framework-res.apk: {fw_res}")
    priv_perms = r8_apps.load_framework_privileged_permissions(fw_res, aapt2_cmd)
    declared_java_libs = r8_apps.parse_declared_java_libraries(system_dir)

    installed: dict[str, dict] = {}
    preload_packages: list[str] = []

    for spec in GALAXY_AI_APK_SPECS:
        key = spec["key"]
        entry = manifest["apks"][key]
        src = inputs_dir / entry["file"]
        if not src.is_file():
            raise FileNotFoundError(f"Missing staged APK {src}")
        actual_sha = r8_apps.sha256_file(src)
        if actual_sha != entry["sha256"]:
            raise RuntimeError(f"{key} SHA-256 mismatch: {actual_sha} != {entry['sha256']}")

        certs = r8_apps.verify_apk_signature(src, {r8_apps.SAMSUNG_PLATFORM_CERT_SHA256}, apksigner_cmd)
        meta = r8_apps.parse_aapt2_metadata(src, aapt2_cmd)
        if meta["package"] != spec["package"]:
            raise RuntimeError(f"{key} package mismatch: {meta['package']} != {spec['package']}")
        if meta["min_sdk"] is None or meta["min_sdk"] > 37:
            raise RuntimeError(f"{key} incompatible min_sdk={meta['min_sdk']}")
        if _manifest_declares_system_process(src, aapt2_cmd):
            raise RuntimeError(f"{key} unexpectedly declares android:process=system")
        abis = " ".join(meta["native_abis"])
        if abis and "arm64-v8a" not in abis and "armeabi-v7a" not in abis:
            raise RuntimeError(f"{key} has incompatible ABIs: {abis}")
        missing_libs = [lib for lib in meta["required_java_libs"] if lib not in declared_java_libs]
        if missing_libs:
            raise RuntimeError(f"{key} missing declared Java libraries: {missing_libs}")
        lib64_dir = system_dir / "lib64"
        missing_native = [lib for lib in meta["required_native_libs"] if not (lib64_dir / lib).is_file()]
        if missing_native:
            raise RuntimeError(f"{key} missing required native libraries in system/lib64: {missing_native}")

        dst = system_dir / spec["dst_rel"]
        changed = r8_apps._install_apk(src, dst, system_dir)
        oat_dir = dst.parent / "oat"
        if oat_dir.exists():
            shutil.rmtree(oat_dir)

        arm64_libs = 0
        if spec.get("extract_arm64_libs"):
            arm64_libs = _sync_arm64_native_libs(src, dst.parent, system_dir)

        needed_priv = tuple(p for p in meta["requested_permissions"] if p in priv_perms)
        perms_xml = system_dir / spec["perms_rel"]
        perm_added = _ensure_or_create_privapp_permissions_xml(perms_xml, spec["package"], needed_priv)
        preload_packages.append(spec["package"])

        installed[key] = {
            "package": meta["package"],
            "version_name": meta["version_name"],
            "version_code": meta["version_code"],
            "sha256": actual_sha,
            "certs": certs,
            "changed": changed,
            "arm64_libs": arm64_libs,
            "privapp_permissions_added": perm_added,
        }

    preload_xml = system_dir / ALLOWED_PRELOAD_REL
    preload_added = r8_apps.ensure_allowed_preload_packages(preload_xml, preload_packages)
    return {"apks": installed, "allowed_preload_added": preload_added}


def build_enn_compat_so(symbols: tuple[str, ...] = ENN_EXPORTED_SYMBOLS) -> bytes:
    """Build a deterministic, freestanding AArch64 libenn_user_lib.so exporting fail-safe Enn* stubs."""
    if not symbols:
        raise ValueError("Expected non-empty Enn* symbol export tuple")
    seen: set[str] = set()
    lines: list[str] = []
    for sym in symbols:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", sym):
            raise ValueError(f"Invalid C symbol name: {sym!r}")
        if sym in seen:
            raise ValueError(f"Duplicate symbol in ENN_EXPORTED_SYMBOLS: {sym}")
        seen.add(sym)
        # Return nonzero EnnRet failure cleanly so S26 NPU callers fall back instead of dereferencing NPU state.
        lines.append(f'__attribute__((visibility("default"))) int {sym}(void) {{ return 1; }}')

    c_source = "\n".join(lines) + "\n"
    with tempfile.TemporaryDirectory(prefix="s10-enn-compat-") as td:
        tmp = Path(td)
        c_path = tmp / "enn_user_lib.c"
        c_path.write_text(c_source, encoding="utf-8")
        subprocess.run(
            [
                "clang++",
                "--target=aarch64-linux-android31",
                "-x",
                "c",
                "-std=c11",
                "-O2",
                "-g0",
                "-c",
                "-fPIC",
                "-ffreestanding",
                "-fno-exceptions",
                "-fno-asynchronous-unwind-tables",
                "-nostdlibinc",
                "-fvisibility=hidden",
                "enn_user_lib.c",
                "-o",
                "enn_user_lib.o",
            ],
            cwd=tmp,
            check=True,
            capture_output=True,
            text=True,
        )
        out_so = tmp / ENN_COMPAT_LIB_NAME
        subprocess.run(
            [
                "aarch64-linux-gnu-ld",
                "-shared",
                "-soname",
                ENN_COMPAT_LIB_NAME,
                "--gc-sections",
                "--build-id=none",
                "enn_user_lib.o",
                "-o",
                ENN_COMPAT_LIB_NAME,
            ],
            cwd=tmp,
            check=True,
            capture_output=True,
            text=True,
        )
        dyn_hdr = subprocess.check_output(
            ["aarch64-linux-gnu-objdump", "-p", str(out_so)],
            text=True,
        )
        needed = [
            line.strip()
            for line in dyn_hdr.splitlines()
            if line.strip().startswith("NEEDED")
        ]
        if needed:
            raise RuntimeError(f"Freestanding {ENN_COMPAT_LIB_NAME} unexpectedly has DT_NEEDED entries: {needed}")
        return out_so.read_bytes()


def patch_system_config_smali(smali_text: str) -> tuple[str, bool]:
    """Load /system/etc/s10_native_shared_libraries.txt inside SystemConfig.readPublicNativeLibrariesList()."""
    _check_class_header(smali_text, SYSCONFIG_OWNER)
    method = _find_method(smali_text, "readPublicNativeLibrariesList()V")
    body = method.group(0)
    if S10_NATIVE_SHARED_LIBS_DEVICE_PATH in body:
        return smali_text, False

    anchor_re = re.compile(
        r"(    new-instance (?P<reg_file>[vp]\d+), Ljava/io/File;\n+"
        r'    const-string (?P<reg_str>[vp]\d+), "/vendor/etc/public\.libraries\.txt"\n+'
        r"    invoke-direct \{(?P=reg_file), (?P=reg_str)\}, Ljava/io/File;-><init>\(Ljava/lang/String;\)V\n+"
        r"    invoke-virtual \{p0, (?P=reg_file)\}, Lcom/android/server/SystemConfig;->readPublicLibrariesListFile\(Ljava/io/File;\)V)"
    )
    matches = list(anchor_re.finditer(body))
    if len(matches) != 1:
        raise ValueError(
            "Expected 1 /vendor/etc/public.libraries.txt anchor in SystemConfig.readPublicNativeLibrariesList, "
            f"found {len(matches)}"
        )
    m = matches[0]
    reg_file = m.group("reg_file")
    reg_str = m.group("reg_str")
    extra_call = (
        f"\n\n    new-instance {reg_file}, Ljava/io/File;\n\n"
        f'    const-string {reg_str}, "{S10_NATIVE_SHARED_LIBS_DEVICE_PATH}"\n\n'
        f"    invoke-direct {{{reg_file}, {reg_str}}}, Ljava/io/File;-><init>(Ljava/lang/String;)V\n\n"
        f"    invoke-virtual {{p0, {reg_file}}}, Lcom/android/server/SystemConfig;->readPublicLibrariesListFile(Ljava/io/File;)V"
    )
    new_body = body[: m.end()] + extra_call + body[m.end() :]
    return smali_text[: method.start()] + new_body + smali_text[method.end() :], True


def _ensure_public_library_entry(
    config_path: Path,
    system_dir: Path,
    entry: str,
    *,
    header_comment: str | None = None,
) -> bool:
    """Ensure `<libname> ...` is present once with exact flags in a public-libraries text file. Idempotent."""
    _safe(config_path, system_dir)
    target_lib = entry.split()[0]
    if config_path.is_file():
        lines = config_path.read_text(encoding="utf-8").splitlines()
    else:
        lines = [header_comment] if header_comment else []

    out_lines: list[str] = []
    found = False
    changed = not config_path.is_file()
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            lib = stripped.split()[0]
            if lib == target_lib:
                if not found:
                    found = True
                    if stripped != entry:
                        out_lines.append(entry)
                        changed = True
                    else:
                        out_lines.append(line)
                else:
                    changed = True
                continue
        out_lines.append(line)

    if not found:
        out_lines.append(entry)
        changed = True
    if not changed:
        return False

    r8_apps._ensure_dir_labeled(config_path.parent, system_dir)
    updated = "\n".join(out_lines) + "\n"
    r8_apps._write_text_preserving_meta(config_path, updated)
    return True


def install_enn_compat_lib(
    checkout: Path,
    system_dir: Path,
    *,
    zipalign_bin: Path | None = None,
    patch_services: bool = True,
) -> dict:
    """Install libenn_user_lib.so and register it in SystemConfig + public.libraries.txt to prevent PM -9."""
    checkout = Path(checkout)
    system_dir = Path(system_dir)
    _assert_writable_system(checkout, system_dir)

    so_bytes = build_enn_compat_so()
    desired_sha = hashlib.sha256(so_bytes).hexdigest()
    dst_so = system_dir / ENN_COMPAT_LIB_REL
    _safe(dst_so, system_dir)
    so_changed = not dst_so.is_file() or r8_apps.sha256_file(dst_so) != desired_sha
    if so_changed:
        r8_apps._ensure_dir_labeled(dst_so.parent, system_dir)
        tmp_so = dst_so.with_name(f".{dst_so.name}.tmp")
        tmp_so.write_bytes(so_bytes)
        r8_apps._apply_system_meta(tmp_so, 0o644, SYSTEM_LIB_SELINUX)
        tmp_so.replace(dst_so)

    s10_native_changed = _ensure_public_library_entry(
        system_dir / S10_NATIVE_SHARED_LIBS_REL,
        system_dir,
        ENN_COMPAT_PUBLIC_ENTRY,
        header_comment="# Additional S10 native shared libraries loaded by SystemConfig for PM uses-native-library checks",
    )

    pub_libs_path = system_dir / PUBLIC_LIBRARIES_REL
    public_libs_changed = False
    if pub_libs_path.is_file():
        public_libs_changed = _ensure_public_library_entry(pub_libs_path, system_dir, ENN_COMPAT_PUBLIC_ENTRY)

    services_report = None
    if patch_services:
        resolved_zipalign = Path(zipalign_bin) if zipalign_bin is not None else (checkout / ZIPALIGN_REL)
        if not resolved_zipalign.is_file():
            raise FileNotFoundError(f"Missing zipalign tool: {resolved_zipalign}")
        services_jar = system_dir / SERVICES_REL
        _safe(services_jar, system_dir)
        services_report = _patch_archive_dexes(
            services_jar,
            {SYSCONFIG_OWNER: (patch_system_config_smali,)},
            zipalign_bin=resolved_zipalign,
            retain_cert=False,
        )

    return {
        "so_changed": so_changed,
        "so_path": str(dst_so),
        "so_sha256": desired_sha,
        "exported_symbols": len(ENN_EXPORTED_SYMBOLS),
        "s10_native_libs_changed": s10_native_changed,
        "public_libs_changed": public_libs_changed,
        "services_dex": services_report,
    }


def configure(
    checkout: Path,
    system_dir: Path,
    inputs_dir: Path | None = None,
    *,
    install_apks: bool = True,
    install_enn_compat: bool = True,
    apply_photo_assist_fix: bool = True,
) -> dict:
    """Apply Galaxy S26 hooks, Floating Feature flags, AI priv-apps, Enn compat lib, and Photo Assist fix."""
    checkout = Path(checkout)
    system_dir = Path(system_dir)
    _assert_writable_system(checkout, system_dir)

    fw_jar = system_dir / FRAMEWORK_REL
    _safe(fw_jar, system_dir)
    zipalign_bin = checkout / ZIPALIGN_REL
    if not zipalign_bin.is_file():
        raise FileNotFoundError(f"Missing zipalign tool: {zipalign_bin}")

    hooks_smali = compile_galaxy_ai_hooks_smali(checkout)
    class_report = _ensure_galaxy_ai_hooks_class(fw_jar, hooks_smali, zipalign_bin)
    dex_report = _patch_archive_dexes(
        fw_jar,
        {
            KNOX_OWNER: (patch_knox_patch_hooks_smali,),
            SYSPROP_OWNER: (patch_system_properties_smali,),
        },
        zipalign_bin=zipalign_bin,
        retain_cert=False,
    )
    bixby_report = patch_floating_feature_bixby(system_dir)

    apk_report = None
    if install_apks:
        resolved_inputs = Path(inputs_dir) if inputs_dir is not None else (checkout / DEFAULT_INPUT_REL)
        apk_report = install_galaxy_ai_apks(checkout, system_dir, resolved_inputs)

    enn_report = None
    if install_enn_compat:
        enn_report = install_enn_compat_lib(
            checkout,
            system_dir,
            zipalign_bin=zipalign_bin,
            patch_services=True,
        )

    photo_assist_report = None
    if apply_photo_assist_fix:
        photo_assist_report = s10_photo_assist_fix.configure(
            checkout,
            system_dir,
            zipalign_bin=zipalign_bin,
        )

    return {
        "hooks_class": class_report,
        "framework_dex": dex_report,
        "floating_feature_bixby": bixby_report,
        "apks": apk_report,
        "enn_compat": enn_report,
        "photo_assist_fix": photo_assist_report,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--system", type=Path, required=True)
    parser.add_argument("--inputs", type=Path)
    parser.add_argument("--no-install-apks", action="store_true")
    parser.add_argument("--no-enn-compat", action="store_true")
    parser.add_argument("--no-photo-assist-fix", action="store_true")
    args = parser.parse_args(argv)
    report = configure(
        args.checkout,
        args.system,
        args.inputs,
        install_apks=not args.no_install_apks,
        install_enn_compat=not args.no_enn_compat,
        apply_photo_assist_fix=not args.no_photo_assist_fix,
    )
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
