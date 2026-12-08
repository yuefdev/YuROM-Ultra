#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Adapt the S10 legacy face service to the One UI face scheduler, off-device."""

from __future__ import annotations

import argparse
import copy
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

from build_artisan_control import dex_classes
import s10_hw_and_apps as hw
import s10_face_native as native
from s10_models import ROOT, digest
from s10_security_applock import _write_atomic
from s10_services_display_frp import _find_method, _patch_archive_dexes, _replace_once

PACKAGE = "com.samsung.android.bio.face.service"
APK_REL = "priv-app/BioFaceService/BioFaceService.apk"
ENROL_UI_REL = "priv-app/BiometricSetting/BiometricSetting.apk"
ENROL_UI = "Lcom/samsung/android/biometrics/app/setting/face/FaceEnrollActivity;"
SERVICES_REL = "framework/services.jar"
PRIV_PERMISSIONS_REL = f"etc/permissions/privapp-permissions-{PACKAGE}.xml"
DEFAULT_PERMISSIONS_REL = f"etc/default-permissions/default-permissions-{PACKAGE}.xml"
PRELOAD_ALLOWLIST_REL = "etc/sysconfig/allowed-system-preload-apps.xml"
SOURCE_REL = "scripts/android/s10_face_unlock/S10FaceHal.java"
STOCK_REL = "out/inputs/sm-g970f-hwc2/tree/system"
READ_ONLY_REL = "out/candidates/yurom-sm-g973f-v35-r36-fixed"
METADATA_ENTRY = "assets/s10-face-unlock.json"
TARGET_SDK = 35
BIO = "Lcom/samsung/android/bio/face/service/FaceService;"
HAL = "Lcom/android/server/biometrics/sensors/face/hidl/S10FaceHal;"
SENSOR = "Lcom/android/server/biometrics/sensors/face/hidl/HidlToAidlSensorAdapter;"
ENROLL = "Lcom/android/server/biometrics/sensors/face/aidl/FaceEnrollClient;"
AUTH = "Lcom/android/server/biometrics/sensors/face/aidl/FaceAuthenticationClient;"
PACKAGE_SCAN = "Lcom/android/server/pm/ScanPackageUtils;"
HOOK_OWNERS = (SENSOR, ENROLL, AUTH, PACKAGE_SCAN)
PORT_SIGNER_SHA256 = "c8a2e9bccf597c2fb6dc66bee293fc13f2fc47ec77bc6b2b0d52c11f51192ab8"
EXT = "Lcom/android/server/biometrics/sensors/face/aidl/SemFaceServiceExImpl;"
VIEW = "Lcom/samsung/android/bio/face/service/FaceViewManager;"
CAM = "Lcom/samsung/android/bio/face/service/FrCamCtrl;"
UTILS = "Lcom/samsung/android/bio/face/service/FaceUtils;"
COMPAT = "Lcom/samsung/android/bio/face/service/S10FaceCompat;"
AIDL_GROUPS = ("IFaceService", "IFaceServiceReceiver", "IFaceDaemon", "IFaceDaemonCallback")
EXTRA_PERMISSIONS = (
    "com.samsung.android.bio.face.permission.MANAGE_FACE",
    "com.samsung.android.bio.face.permission.USE_FACE",
    "android.permission.WAKE_LOCK",
    "android.permission.DUMP",
    "android.permission.CONTROL_DISPLAY_BRIGHTNESS",
    "android.permission.MANAGE_ACTIVITY_TASKS",
    "android.permission.REAL_GET_TASKS",
    "android.permission.INTERNAL_SYSTEM_WINDOW",
    "android.permission.SET_PROCESS_LIMIT",
    # SDK 37: internal|installer|role. The read-only operation token handles
    # privacy queries without broadening this permission's grant policy.
    "android.permission.OBSERVE_SENSOR_PRIVACY",
)
PRIV_PERMISSIONS = (
    "android.permission.MANAGE_USERS", "android.permission.DEVICE_POWER",
    "android.permission.USER_ACTIVITY", "android.permission.INTERACT_ACROSS_USERS",
    "android.permission.INTERACT_ACROSS_USERS_FULL", "android.permission.DUMP",
    "android.permission.REAL_GET_TASKS", "android.permission.SET_PROCESS_LIMIT",
    *EXTRA_PERMISSIONS[:2],
)
POLICY_BEGIN = "; s10_face_unlock_v1 begin"
POLICY_END = "; s10_face_unlock_v1 end"
# A platform-signed target-35 APK selects platform_app_36. Its 31.0 mapping
# already includes both platform_app and platform_app_36. Keep seapp unchanged.
POLICY = "\n".join((
    POLICY_BEGIN,
    "(allow platform_app_31_0 faced_service_31_0 (service_manager (find)))",
    "(allow platform_app_31_0 faced_31_0 (binder (call transfer)))",
    "(allow faced_31_0 platform_app_31_0 (binder (call transfer)))",
    "(allow platform_app_31_0 faced_31_0 (fd (use)))",
    "(allow faced_31_0 platform_app_31_0 (fd (use)))",
    POLICY_END,
)) + "\n"


def _run(command: list, **kwargs) -> subprocess.CompletedProcess:
    result = subprocess.run(list(map(str, command)), capture_output=True, text=True, **kwargs)
    if result.returncode:
        raise RuntimeError(f"Command failed ({result.returncode}): {' '.join(map(str, command))}\n{result.stderr[-12000:]}\n{result.stdout[-2000:]}")
    return result


def _safe(path: Path, root: Path) -> None:
    if not path.is_relative_to(root):
        raise ValueError(f"Destination outside partition: {path}")
    for item in (path, *path.parents):
        if item.is_symlink():
            raise ValueError(f"Symlink destination not allowed: {item}")
        if item == root:
            break


def _write(path: Path, data: bytes, root: Path, reference: Path | None = None, *, mode: int = 0o644) -> bool:
    _safe(path, root)
    if path.is_file() and path.read_bytes() == data:
        return False
    if not path.parent.is_dir():
        hw._ensure_labeled_parent_dirs(path.parent, reference or root / "build.prop")
    _write_atomic(path, data, mode=mode, reference=path if path.exists() else reference or root / "build.prop")
    return True


class BinaryManifest:
    """Small, bounds-checked Android binary XML editor; existing string indices stay stable."""

    def __init__(self, data: bytes):
        if len(data) < 8 or struct.unpack_from("<HHI", data) != (3, 8, len(data)):
            raise ValueError("Invalid binary XML header")
        self.chunks: list[bytearray] = []
        position = 8
        while position < len(data):
            if position + 8 > len(data):
                raise ValueError("Truncated binary XML chunk")
            kind, header, size = struct.unpack_from("<HHI", data, position)
            if header < 8 or size < header or position + size > len(data) or size % 4:
                raise ValueError("Invalid binary XML chunk bounds")
            self.chunks.append(bytearray(data[position:position + size]))
            position += size
        pools = [c for c in self.chunks if self.kind(c) == 1]
        maps = [c for c in self.chunks if self.kind(c) == 0x180]
        if len(pools) != 1 or len(maps) != 1:
            raise ValueError("Expected one XML string pool and resource map")
        self.pool, self.resource_map = pools[0], maps[0]
        header, = struct.unpack_from("<H", self.pool, 2)
        count, styles, flags, start, style_start = struct.unpack_from("<IIIII", self.pool, 8)
        if header != 28 or start < 28 + 4 * (count + styles) or start > len(self.pool):
            raise ValueError("Invalid XML string pool")
        self.utf8 = bool(flags & 0x100)
        self.flags = flags & ~1  # Appending strings invalidates SORTED_FLAG.
        self.styles = list(struct.unpack_from(f"<{styles}I", self.pool, 28 + count * 4))
        self.style_data = bytes(self.pool[style_start:]) if style_start else b""
        self.strings = []
        for offset in struct.unpack_from(f"<{count}I", self.pool, 28):
            position = start + offset
            _, position = self._length(self.pool, position, self.utf8)
            if self.utf8:
                length, position = self._length(self.pool, position, True)
                end = position + length
                if end >= len(self.pool) or self.pool[end] != 0:
                    raise ValueError("Invalid UTF-8 string terminator")
                value = bytes(self.pool[position:end]).decode("utf-8")
            else:
                length, position = self._length(self.pool, start + offset, False)
                end = position + length * 2
                if end + 2 > len(self.pool) or self.pool[end:end + 2] != b"\0\0":
                    raise ValueError("Invalid UTF-16 string terminator")
                value = bytes(self.pool[position:end]).decode("utf-16le")
            self.strings.append(value)
        self.resources = list(struct.unpack_from(f"<{(len(self.resource_map) - 8) // 4}I", self.resource_map, 8))

    @staticmethod
    def kind(chunk: bytes) -> int:
        return struct.unpack_from("<H", chunk)[0]

    @staticmethod
    def _length(data: bytes, offset: int, utf8: bool) -> tuple[int, int]:
        unit, bit = (1, 0x80) if utf8 else (2, 0x8000)
        if offset + unit > len(data):
            raise ValueError("Truncated XML string length")
        value = int.from_bytes(data[offset:offset + unit], "little")
        offset += unit
        if value & bit:
            if offset + unit > len(data):
                raise ValueError("Truncated XML string length continuation")
            value = ((value & ~bit) << (8 if utf8 else 16)) | int.from_bytes(data[offset:offset + unit], "little")
            offset += unit
        return value, offset

    @staticmethod
    def _encode_length(length: int, utf8: bool) -> bytes:
        if utf8:
            if length > 0x7fff:
                raise ValueError("XML UTF-8 string too long")
            return bytes([0x80 | (length >> 8), length & 0xff]) if length > 127 else bytes([length])
        return struct.pack("<HH", 0x8000 | (length >> 16), length & 0xffff) if length > 0x7fff else struct.pack("<H", length)

    def string(self, value: str, resource: int | None = None) -> int:
        if value not in self.strings:
            self.strings.append(value)
        index = self.strings.index(value)
        if resource is not None:
            self.resources.extend([0] * max(0, index + 1 - len(self.resources)))
            if self.resources[index] not in (0, resource):
                raise ValueError("Conflicting XML resource-map entry")
            self.resources[index] = resource
        return index

    def elements(self):
        for chunk in self.chunks:
            if self.kind(chunk) != 0x102:
                continue
            if len(chunk) < 36:
                raise ValueError("Truncated XML start element")
            name, = struct.unpack_from("<I", chunk, 20)
            start, width, count = struct.unpack_from("<HHH", chunk, 24)
            if name >= len(self.strings) or width != 20 or 16 + start + count * width > len(chunk):
                raise ValueError("Invalid XML attribute array")
            attrs = [bytearray(chunk[16 + start + i * width:16 + start + (i + 1) * width]) for i in range(count)]
            yield self.strings[name], chunk, attrs

    def resource(self, attribute: bytes) -> int:
        name, = struct.unpack_from("<I", attribute, 4)
        return self.resources[name] if name < len(self.resources) else 0

    def value(self, attribute: bytes):
        kind, value = attribute[15], struct.unpack_from("<I", attribute, 16)[0]
        return self.strings[value] if kind == 3 else value

    @staticmethod
    def _attributes(chunk: bytearray, attributes: list[bytearray]) -> None:
        start, width, count, ident, cls, style = struct.unpack_from("<6H", chunk, 24)
        original = [bytes(chunk[16 + start + i * width:16 + start + (i + 1) * width]) for i in range(count)]
        for offset, old in [(30, ident), (32, cls), (34, style)]:
            match = original[old - 1] if old else None
            new = next((i + 1 for i, a in enumerate(attributes) if bytes(a) == match), 0)
            struct.pack_into("<H", chunk, offset, new)
        tail = chunk[16 + start + count * width:]
        chunk[16 + start:] = b"".join(attributes) + tail
        struct.pack_into("<H", chunk, 28, len(attributes))
        struct.pack_into("<I", chunk, 4, len(chunk))

    def edit(self) -> bytes:
        found_manifest = found_sdk = found_service = 0
        requested = set()
        permission_template = None
        service_permission = self.string(EXTRA_PERMISSIONS[0])
        permission_name = self.string("permission", 0x01010006)
        for name, chunk, attributes in list(self.elements()):
            if name == "manifest":
                found_manifest += 1
                attributes = [a for a in attributes if self.resource(a) != 0x0101000b]
            if name == "uses-sdk":
                for attr in attributes:
                    if self.resource(attr) == 0x01010270:
                        struct.pack_into("<I", attr, 8, 0xffffffff)
                        attr[15] = 0x10
                        struct.pack_into("<I", attr, 16, TARGET_SDK)
                        found_sdk += 1
            if name == "uses-permission":
                for attr in attributes:
                    if self.resource(attr) == 0x01010003:
                        requested.add(self.value(attr))
                        permission_template = bytes(chunk)
            if name == "application" or name == "service" and any(
                    self.resource(a) == 0x01010003 and self.value(a) == PACKAGE + ".FaceService" for a in attributes):
                boot_attrs = [("directBootAware", 0x01010505)]
                if name == "application":
                    boot_attrs.append(("defaultToDeviceProtectedStorage", 0x01010504))
                for attr_name, resource in boot_attrs:
                    attributes = [a for a in attributes if self.resource(a) != resource]
                    namespace = self.string("http://schemas.android.com/apk/res/android")
                    index = self.string(attr_name, resource)
                    attributes.append(bytearray(struct.pack("<IIIHBBI", namespace, index, 0xffffffff, 8, 0, 0x12, 0xffffffff)))
                attributes.sort(key=self.resource)
            if name == "service" and any(self.resource(a) == 0x01010003 and self.value(a) == PACKAGE + ".FaceService" for a in attributes):
                found_service += 1
                if not any(self.resource(a) == 0x01010010 and self.value(a) != 0 for a in attributes):
                    raise ValueError("FaceService must remain explicitly exported")
                # Binding is system-server-only; legacy per-method checks stay intact.
                current = [a for a in attributes if self.resource(a) == 0x01010006]
                if current and (len(current) != 1 or self.value(current[0]) != EXTRA_PERMISSIONS[0]):
                    raise ValueError("Unexpected existing service binding permission")
                if not current:
                    namespace, = struct.unpack_from("<I", attributes[0])
                    attributes.append(bytearray(struct.pack("<IIIHBBI", namespace, permission_name, service_permission, 8, 0, 3, service_permission)))
                attributes.sort(key=self.resource)
            self._attributes(chunk, attributes)
        if (found_manifest, found_sdk, found_service) != (1, 1, 1) or permission_template is None:
            raise ValueError("Unexpected BioFaceService manifest structure")
        additions = []
        for permission in EXTRA_PERMISSIONS:
            if permission in requested:
                continue
            index = self.string(permission)
            start = bytearray(permission_template)
            attr_start, = struct.unpack_from("<H", start, 24)
            offset = 16 + attr_start
            struct.pack_into("<I", start, offset + 8, index)
            start[offset + 15] = 3
            struct.pack_into("<I", start, offset + 16, index)
            end = bytearray(struct.pack("<HHIII", 0x103, 16, 24, struct.unpack_from("<I", start, 8)[0], 0xffffffff))
            end += start[16:24]
            additions.extend([start, end])
        application = next(c for n, c, _ in self.elements() if n == "application")
        position = self.chunks.index(application)
        self.chunks[position:position] = additions
        offsets, encoded = [], bytearray()
        for value in self.strings:
            offsets.append(len(encoded))
            units = len(value.encode("utf-16le")) // 2
            if self.utf8:
                raw = value.encode("utf-8")
                encoded += self._encode_length(units, True) + self._encode_length(len(raw), True) + raw + b"\0"
            else:
                encoded += self._encode_length(units, False) + value.encode("utf-16le") + b"\0\0"
        encoded += b"\0" * (-len(encoded) % 4)
        start = 28 + 4 * (len(offsets) + len(self.styles))
        style_start = start + len(encoded) if self.style_data else 0
        size = start + len(encoded) + len(self.style_data)
        pool = struct.pack("<HH6I", 1, 28, size, len(offsets), len(self.styles), self.flags, start, style_start)
        pool += struct.pack(f"<{len(offsets) + len(self.styles)}I", *(offsets + self.styles)) + encoded + self.style_data
        self.pool[:] = pool
        self.resource_map[:] = struct.pack("<HHI", 0x180, 8, 8 + 4 * len(self.resources)) + struct.pack(f"<{len(self.resources)}I", *self.resources)
        data = b"".join(self.chunks)
        result = struct.pack("<HHI", 3, 8, 8 + len(data)) + data
        BinaryManifest(result)  # Validate every rewritten chunk before packaging.
        return result


def _method(text: str, descriptor: str, transform) -> str:
    match = _find_method(text, descriptor)
    return text[:match.start()] + transform(match.group()) + text[match.end():]


def _named(text: str, name: str) -> str:
    matches = re.findall(r"^\.method [^\n]* (" + re.escape(name) + r"\([^\n]+)$", text, re.M)
    if len(matches) != 1:
        raise ValueError(f"Expected one method named {name}, found {len(matches)}")
    return matches[0]


def _guard_void(text: str, name: str) -> str:
    descriptor = _named(text, name)
    match = _find_method(text, descriptor)
    body = match.group()
    flags = body.splitlines()[0].split(" ", 1)[1].rsplit(" ", 1)[0]
    if "static" in flags or not descriptor.endswith(")V"):
        raise ValueError(f"Unexpected guarded method {descriptor}")
    args = descriptor[descriptor.index("(") + 1:descriptor.index(")")]
    words = sum(2 if x in ("J", "D") else 1 for x in re.findall(r"\[*L[^;]+;|\[*[ZBCSIFJD]", args)) + 1
    registers = "{p0 .. p" + str(words - 1) + "}"
    renamed = body.replace(" " + descriptor + "\n", " s10Original$" + descriptor + "\n", 1)
    wrapper = f""".method {flags} {descriptor}
    .locals 3
    :s10_try
    invoke-direct/range {registers}, {BIO}->s10Original${descriptor}
    :s10_end
    .catch Ljava/lang/Throwable; {{:s10_try .. :s10_end}} :s10_catch
    return-void
    :s10_catch
    move-exception v0
    const-string v1, "SemBioFaceService"
    const-string v2, "Optional legacy {name} unavailable"
    invoke-static {{v1, v2, v0}}, Landroid/util/Log;->w(Ljava/lang/String;Ljava/lang/String;Ljava/lang/Throwable;)I
    return-void
.end method"""
    return text[:match.start()] + renamed + "\n\n" + wrapper + text[match.end():]


def patch_bioface_smali(folder: Path) -> dict:
    path = folder / (BIO[1:-1] + ".smali")
    text = path.read_text()
    # All changes start from the clean APK. Never duplicate adapters or loosen
    # hasPermission/checkPermission/isRestricted/canUseFace.
    if "s10EnsureBinder" in text:
        raise ValueError("BioFaceService input is not a clean base")
    text += f"""
.method private s10EnsureBinder()V
    .locals 2
    iget-object v0, p0, {BIO}->mFaceBinder:Landroid/os/Binder;
    if-nez v0, :s10_ready
    new-instance v0, Lcom/samsung/android/bio/face/service/FaceService$FaceServiceWrapper;
    const/4 v1, 0x0
    invoke-direct {{v0, p0, v1}}, Lcom/samsung/android/bio/face/service/FaceService$FaceServiceWrapper;-><init>({BIO}Lcom/samsung/android/bio/face/service/FaceService$1;)V
    iput-object v0, p0, {BIO}->mFaceBinder:Landroid/os/Binder;
    :s10_ready
    return-void
.end method

.method private s10PrepareExternalPreview(Landroid/view/Surface;)Z
    .locals 4
    if-eqz p1, :s10_preview_ready
    iget-boolean v0, p0, {BIO}->mIsSurfaceManagedByDaemon:Z
    if-eqz v0, :s10_preview_ready
    :s10_preview_try
    invoke-virtual {{p1}}, Landroid/view/Surface;->isValid()Z
    move-result v0
    if-eqz v0, :s10_preview_failed
    iget-object v0, p0, {BIO}->mDaemon:Lcom/samsung/android/bio/face/service/FaceService$Daemon;
    if-eqz v0, :s10_preview_failed
    invoke-virtual {{p1}}, Landroid/view/Surface;->getDefaultSize()Landroid/graphics/Point;
    move-result-object v0
    iget v1, v0, Landroid/graphics/Point;->x:I
    iget v2, v0, Landroid/graphics/Point;->y:I
    if-lez v1, :s10_preview_failed
    if-lez v2, :s10_preview_failed
    invoke-virtual {{p0, p1, v1, v2}}, {BIO}->setPreviewTarget(Landroid/view/Surface;II)I
    move-result v0
    if-nez v0, :s10_preview_failed
    const/4 v0, 0x1
    iput-boolean v0, p0, {BIO}->mS10ExternalPreviewBound:Z
    const-string v0, "SemBioFaceService"
    const-string v1, "External preview routed through native face renderer"
    invoke-static {{v0, v1}}, Landroid/util/Log;->i(Ljava/lang/String;Ljava/lang/String;)I
    :s10_preview_end
    .catch Ljava/lang/Exception; {{:s10_preview_try .. :s10_preview_end}} :s10_preview_error
    :s10_preview_ready
    const/4 v0, 0x1
    return v0
    :s10_preview_error
    move-exception v0
    const-string v1, "SemBioFaceService"
    const-string v2, "Native face preview unavailable"
    invoke-static {{v1, v2, v0}}, Landroid/util/Log;->w(Ljava/lang/String;Ljava/lang/String;Ljava/lang/Throwable;)I
    :s10_preview_failed
    invoke-virtual {{p0}}, {BIO}->releasePreviewSurface()I
    const/4 v0, 0x0
    return v0
.end method

.method private s10ReleaseExternalPreview()V
    .locals 1
    iget-boolean v0, p0, {BIO}->mS10ExternalPreviewBound:Z
    if-eqz v0, :s10_preview_released
    const/4 v0, 0x0
    iput-boolean v0, p0, {BIO}->mS10ExternalPreviewBound:Z
    invoke-virtual {{p0}}, {BIO}->releasePreviewSurface()I
    :s10_preview_released
    return-void
.end method
"""
    text = _replace_once(text, "# instance fields", ".field public static volatile mExternalPreviewSurface:Landroid/view/Surface;\n\n# instance fields\n.field private mS10ExternalPreviewBound:Z", "external Surface field")
    for name in ("onCreate", "onBind"):
        text = _method(text, _named(text, name), lambda b: re.sub(r"(    \.registers \d+\n)", r"\1\n    invoke-direct {p0}, " + BIO + "->s10EnsureBinder()V\n", b, count=1))
    # A single SYSTEM-user service must survive switches to secondary users.
    text = _replace_once(text, "    if-eq v1, v2, :cond_1c", "    goto :cond_1c", "system-user bound service lifetime")
    text = _method(text, _named(text, "onStartCommand"), lambda b: b.replace(".catch Ljava/lang/Exception;", ".catch Ljava/lang/Throwable;").replace("Landroid/util/Log;->e(", "Landroid/util/Log;->w("))
    # Removed integrated fingerprint/face counters are not face HAL APIs. Keep
    # the stock persisted per-user 5/10/15 timed and 20-attempt permanent lockout.
    desc = _named(text, "getLockoutModeForUser")
    def lockout(body):
        begin = body.index("    invoke-direct {p0}, " + BIO + "->getBiometricService()V")
        end = body.index("    :goto_1d") + len("    :goto_1d")
        return body[:begin] + "    const/4 v1, 0x2\n    const/16 v2, 0x14\n" + body[end:]
    text = _method(text, desc, lockout)
    for name, label in (("handleFailedAttempt", ":goto_4f"), ("resetFailedAttempts", ":goto_2c")):
        def remove_integrated(body, label=label):
            begin = body.index("    invoke-direct {p0}, " + BIO + "->getBiometricService()V")
            end = body.index("    " + label) + 4 + len(label)
            return body[:begin] + body[end:]
        text = _method(text, _named(text, name), remove_integrated)
    text = text.replace("    invoke-virtual {p0}, " + BIO + "->getUserId()I\n\n    move-result v4", "    iget v4, p0, " + BIO + "->mCurrentUserId:I")
    # The only old auto-brightness call is reset(-1, -1), and v0 is false.
    text = _replace_once(text, "invoke-virtual {v1, v4, v4}, Landroid/os/PowerManager;->semSetAutoBrightnessLimit(II)V", "invoke-virtual {v1, v4, v4, v0}, Landroid/os/PowerManager;->setAutoBrightnessLimit(IIZ)V", "brightness reset API")
    text = _replace_once(text, "Landroid/hardware/display/DisplayManager;->convertToBacklight(F)I", "Landroid/hardware/display/DisplayManager;->convertToBrightness(F)I", "brightness conversion API")
    # Headless/external-preview clients are started on the APK's existing handler,
    # after all permission and profile checks in the unmodified Binder wrapper.
    # Authentication already has a null-window-token path, including wake-lock
    # setup and secure-camera requests. Keep that path, rather than returning early.
    auth_anchor = "    if-eqz v27, :cond_159"
    auth_preview = f"""    move-object/from16 v19, p15
    invoke-static/range {{v19 .. v19}}, {COMPAT}->preview(Landroid/os/Bundle;)Landroid/view/Surface;
    move-result-object v19
    sput-object v19, {BIO}->mExternalPreviewSurface:Landroid/view/Surface;
"""
    text = _method(text, _named(text, "startAuthentication"), lambda b: _replace_once(b, auth_anchor, auth_preview + auth_anchor, "auth preview before null-token branch"))
    # At this enrolment seam v19/v20 are dead and v0 is the new client. The
    # camera/daemon setup above addView must still run for a headless client.
    enrol_anchor = "    const/16 v20, 0x1"
    enrol_preview = f"""    move-object/from16 v19, p13
    invoke-static/range {{v19 .. v19}}, {COMPAT}->preview(Landroid/os/Bundle;)Landroid/view/Surface;
    move-result-object v19
    sput-object v19, {BIO}->mExternalPreviewSurface:Landroid/view/Surface;
    move-object/from16 v19, p2
    if-nez v19, :s10_window_client
    const/4 v2, 0x1
    invoke-direct {{v14, v0, v2}}, {BIO}->startClient(Lcom/samsung/android/bio/face/service/ClientMonitor;Z)V
    return-void
    :s10_window_client
"""
    text = _method(text, _named(text, "startEnrollment"), lambda b: _replace_once(b, enrol_anchor, enrol_preview + enrol_anchor, "enrol null-token external preview"))
    text = _method(text, _named(text, "startClient"), lambda b: b.replace(".catch Ljava/lang/Exception;", ".catch Ljava/lang/Throwable;"))
    # startClient may first stop a previous camera, clearing the static preview.
    # Re-read the new client's Bundle only AFTER that cleanup and before open().
    client_preview = f"""    :goto_4b
    iget-object v2, p1, Lcom/samsung/android/bio/face/service/ClientMonitor;->mAttr:Landroid/os/Bundle;
    invoke-static {{v2}}, {COMPAT}->preview(Landroid/os/Bundle;)Landroid/view/Surface;
    move-result-object v2
    sput-object v2, {BIO}->mExternalPreviewSurface:Landroid/view/Surface;
    invoke-direct {{p0, v2}}, {BIO}->s10PrepareExternalPreview(Landroid/view/Surface;)Z
    move-result v2
    if-nez v2, :s10_preview_prepared
    const/16 v2, 0x2713
    invoke-virtual {{p1, v2}}, Lcom/samsung/android/bio/face/service/ClientMonitor;->onError(I)Z
    const/4 v2, 0x0
    invoke-direct {{p0, p1, v2}}, {BIO}->removeClient(Lcom/samsung/android/bio/face/service/ClientMonitor;Z)V
    return-void
    :s10_preview_prepared
"""
    text = _method(text, _named(text, "startClient"), lambda b: _replace_once(b, "    :goto_4b\n", client_preview, "preview after previous camera cleanup"))
    for name in ("setProcessForeground", "setBrightness", "restoreBrightness", "setScreenBrightness", "listenForUserSwitches"):
        text = _guard_void(text, name)
    # Clear only after the old camera has stopped; never release a caller-owned Surface.
    text = _method(text, _named(text, "stopCameras"), lambda b: b.replace("    return-void", "    invoke-direct {p0}, " + BIO + "->s10ReleaseExternalPreview()V\n    const/4 v0, 0x0\n    sput-object v0, " + BIO + "->mExternalPreviewSurface:Landroid/view/Surface;\n    return-void"))
    privacy_desc = "isCameraPrivacyEnabled(Landroid/content/Context;Lcom/samsung/android/bio/face/IFaceServiceReceiver;J)Z"
    broker_desc = privacy_desc.replace("J)", "JLandroid/os/IBinder;)")
    text = _method(text, _named(text, "authenticateInternal"), lambda b: _replace_once(
        b, "invoke-static {v0, v13, v2, v3}, " + UTILS + "->" + privacy_desc,
        "invoke-static {v0, v13, v2, v3, v10}, " + UTILS + "->" + broker_desc, "authentication privacy capability"))
    path.write_text(text)

    wrapper = folder / "com/samsung/android/bio/face/service/FaceService$FaceServiceWrapper.smali"
    text = wrapper.read_text()
    # FIRST_SDK_INT disappeared; this compatibility branch describes the S10's
    # initial platform, not the donor framework's build version.
    text, sdk_count = re.subn(r"sget (\w+), Landroid/os/Build\$VERSION;->FIRST_SDK_INT:I", r"const/16 \1, 0x1c", text)
    if sdk_count != 1:
        raise ValueError("Unexpected FIRST_SDK_INT compatibility branch")
    def user_barrier(body):
        return body.replace("    .registers 4", "    .registers 6", 1).replace(
            "    invoke-virtual {v0, v1}, Landroid/os/Handler;->post(Ljava/lang/Runnable;)Z",
            "    const-wide/16 v2, 0x1388\n    invoke-virtual {v0, v1, v2, v3}, Landroid/os/Handler;->runWithScissors(Ljava/lang/Runnable;J)Z\n    move-result v0\n    if-nez v0, :s10_user_ready\n    new-instance v0, Ljava/lang/IllegalStateException;\n    const-string v1, \"Legacy face active-user deadline\"\n    invoke-direct {v0, v1}, Ljava/lang/IllegalStateException;-><init>(Ljava/lang/String;)V\n    throw v0\n    :s10_user_ready")
    text = _method(text, _named(text, "setActiveUser"), user_barrier)
    text = _method(text, _named(text, "enroll"), lambda b: _replace_once(
        b, "invoke-static {v0, v6, v2, v3}, " + UTILS + "->" + privacy_desc,
        "invoke-static {v0, v6, v2, v3, v12}, " + UTILS + "->" + broker_desc, "enrolment privacy capability"))
    wrapper.write_text(text)

    utils = folder / (UTILS[1:-1] + ".smali")
    text = utils.read_text()
    original = _find_method(text, privacy_desc).group()
    broker = original.replace(privacy_desc, broker_desc, 1).replace(".registers 7", ".locals 3", 1)
    begin = broker.index("    sget-object v0,")
    end = broker.index("    move-result v0", begin)
    # Preserve the stock privacy-blocked callback, not a hardcoded allow result.
    broker = broker[:begin] + f"""    const-string v1, "SemBioFaceUtils"
    invoke-static {{p4}}, {COMPAT}->cameraPrivacyEnabled(Landroid/os/IBinder;)Z

""" + broker[end:]
    utils.write_text(text + "\n" + broker + "\n")

    receivers = pending = lid = displays = 0
    for smali in folder.rglob("*.smali"):
        text = smali.read_text()
        updated, count = re.subn(r"invoke-virtual (\{[^}]+\}), Landroid/content/Context;->registerReceiver\(Landroid/content/BroadcastReceiver;Landroid/content/IntentFilter;\)Landroid/content/Intent;", r"invoke-static \1, " + COMPAT + "->registerReceiver(Landroid/content/Context;Landroid/content/BroadcastReceiver;Landroid/content/IntentFilter;)Landroid/content/Intent;", text)
        receivers += count
        for name, desc in (("getActivity", "Landroid/content/Context;ILandroid/content/Intent;I"), ("getActivities", "Landroid/content/Context;I[Landroid/content/Intent;I"), ("getActivities", "Landroid/content/Context;I[Landroid/content/Intent;ILandroid/os/Bundle;")):
            old = "Landroid/app/PendingIntent;->" + name + "(" + desc + ")Landroid/app/PendingIntent;"
            pending += updated.count(old)
            updated = updated.replace(old, COMPAT + "->" + name + "(" + desc + ")Landroid/app/PendingIntent;")
        updated, count = re.subn(r"invoke-virtual (\{[^}]+\}), Landroid/hardware/input/InputManager;->getLidState\(\)I",
                                 r"invoke-static \1, " + COMPAT + "->lidState(Landroid/hardware/input/InputManager;)I", updated)
        lid += count
        updated, count = re.subn(r"invoke-virtual (\{[^}]+\}), Landroid/content/Context;->getDisplay\(\)Landroid/view/Display;",
                                 r"invoke-static \1, " + COMPAT + "->display(Landroid/content/Context;)Landroid/view/Display;", updated)
        displays += count
        if smali.name in ("FaceService$12.smali", "FaceService$5.smali"):
            updated = updated.replace(".catch Landroid/os/RemoteException;", ".catch Ljava/lang/Throwable;")
        if updated != text:
            smali.write_text(updated)
    if (receivers, pending, lid) != (3, 3, 1):
        raise ValueError(f"Unexpected APK compatibility seams: {(receivers, pending, lid)}")
    if displays != 8:
        raise ValueError(f"Unexpected legacy display-context seams: {displays}")

    camera = folder / "com/samsung/android/bio/face/service/FrCamCtrl$1.smali"
    text = camera.read_text()
    def preview_target(body):
        # Normal Camera2 path retains the ImageReader target used by processFrontImage.
        normal = f"""    sget-object v9, {BIO}->mExternalPreviewSurface:Landroid/view/Surface;
    if-eqz v9, :s10_no_external
    invoke-virtual {{v9}}, Landroid/view/Surface;->isValid()Z
    move-result v10
    if-eqz v10, :s10_no_external
    iget-object v10, v1, Lcom/samsung/android/bio/face/service/FrCamCtrl$1;->this$0:{CAM}
    iget-object v10, v10, {CAM}->mCameraRequestBuilder:Landroid/hardware/camera2/CaptureRequest$Builder;
    invoke-virtual {{v10, v9}}, Landroid/hardware/camera2/CaptureRequest$Builder;->addTarget(Landroid/view/Surface;)V
    invoke-interface {{v8, v9}}, Ljava/util/List;->add(Ljava/lang/Object;)Z
    :s10_no_external
"""
        body = _replace_once(body, "    :cond_172\n", "    :cond_172\n" + normal, "ImageReader/external preview target")
        # Secure Camera 91 must only DMA into daemon-owned secure surfaces.
        # A UI TextureView target causes MC_SCALER secure SysMMU page faults.
        # Mirror FaceViewManager's setPreviewTarget route instead; the native
        # renderer owns the display output, not the camera capture session.
        return body
    text = _method(text, _named(text, "onOpened"), preview_target)
    camera.write_text(text)
    view = folder / (VIEW[1:-1] + ".smali")
    text = view.read_text()
    text = _method(text, "removeView()V", lambda b: _replace_once(b, "    :try_start_1\n", "    :try_start_1\n    const/4 v0, 0x0\n    sput-object v0, " + BIO + "->mExternalPreviewSurface:Landroid/view/Surface;\n", "view Surface cleanup"))
    view.write_text(text)
    return {"dynamic_receivers": receivers, "pending_intents": pending, "display_context_calls": displays, "missing_api_adapters": 8}


def _compat_smali() -> str:
    result = f""".class public final {COMPAT}
.super Ljava/lang/Object;
.method public static display(Landroid/content/Context;)Landroid/view/Display;
    .locals 2
    :s10_display_try
    invoke-virtual {{p0}}, Landroid/content/Context;->getDisplay()Landroid/view/Display;
    move-result-object v0
    :s10_display_end
    .catch Ljava/lang/UnsupportedOperationException; {{:s10_display_try .. :s10_display_end}} :s10_background_context
    if-eqz v0, :s10_default_display
    return-object v0
    :s10_background_context
    move-exception v0
    :s10_default_display
    const-string v0, "display"
    invoke-virtual {{p0, v0}}, Landroid/content/Context;->getSystemService(Ljava/lang/String;)Ljava/lang/Object;
    move-result-object v0
    check-cast v0, Landroid/hardware/display/DisplayManager;
    const/4 v1, 0x0
    invoke-virtual {{v0, v1}}, Landroid/hardware/display/DisplayManager;->getDisplay(I)Landroid/view/Display;
    move-result-object v0
    if-eqz v0, :s10_no_display
    return-object v0
    :s10_no_display
    new-instance v0, Ljava/lang/IllegalStateException;
    const-string v1, "Built-in face display unavailable"
    invoke-direct {{v0, v1}}, Ljava/lang/IllegalStateException;-><init>(Ljava/lang/String;)V
    throw v0
.end method
.method public static cameraPrivacyEnabled(Landroid/os/IBinder;)Z
    .locals 5
    if-eqz p0, :s10_blocked
    invoke-static {{}}, Landroid/os/Parcel;->obtain()Landroid/os/Parcel;
    move-result-object v0
    invoke-static {{}}, Landroid/os/Parcel;->obtain()Landroid/os/Parcel;
    move-result-object v1
    :s10_privacy_try
    const-string v2, "com.android.server.biometrics.sensors.face.S10CameraPrivacy"
    invoke-virtual {{v0, v2}}, Landroid/os/Parcel;->writeInterfaceToken(Ljava/lang/String;)V
    const v2, 0x534650
    const/4 v3, 0x0
    invoke-interface {{p0, v2, v0, v1, v3}}, Landroid/os/IBinder;->transact(ILandroid/os/Parcel;Landroid/os/Parcel;I)Z
    move-result v2
    if-eqz v2, :s10_privacy_unknown
    invoke-virtual {{v1}}, Landroid/os/Parcel;->readException()V
    invoke-virtual {{v1}}, Landroid/os/Parcel;->readInt()I
    move-result v2
    goto :s10_privacy_result
    :s10_privacy_unknown
    const/4 v2, 0x1
    :s10_privacy_result
    :s10_privacy_end
    .catch Ljava/lang/Exception; {{:s10_privacy_try .. :s10_privacy_end}} :s10_privacy_error
    .catchall {{:s10_privacy_try .. :s10_privacy_end}} :s10_privacy_finally
    invoke-virtual {{v0}}, Landroid/os/Parcel;->recycle()V
    invoke-virtual {{v1}}, Landroid/os/Parcel;->recycle()V
    return v2
    :s10_privacy_error
    move-exception v2
    invoke-virtual {{v0}}, Landroid/os/Parcel;->recycle()V
    invoke-virtual {{v1}}, Landroid/os/Parcel;->recycle()V
    const-string v3, "SemBioFaceUtils"
    const-string v4, "Camera privacy query unavailable; blocking face operation"
    invoke-static {{v3, v4, v2}}, Landroid/util/Log;->w(Ljava/lang/String;Ljava/lang/String;Ljava/lang/Throwable;)I
    :s10_blocked
    const/4 v2, 0x1
    return v2
    :s10_privacy_finally
    move-exception v2
    invoke-virtual {{v0}}, Landroid/os/Parcel;->recycle()V
    invoke-virtual {{v1}}, Landroid/os/Parcel;->recycle()V
    throw v2
.end method
.method public static registerReceiver(Landroid/content/Context;Landroid/content/BroadcastReceiver;Landroid/content/IntentFilter;)Landroid/content/Intent;
    .locals 1
    const/4 v0, 0x2
    invoke-virtual {{p0, p1, p2, v0}}, Landroid/content/Context;->registerReceiver(Landroid/content/BroadcastReceiver;Landroid/content/IntentFilter;I)Landroid/content/Intent;
    move-result-object v0
    return-object v0
.end method
.method public static lidState(Landroid/hardware/input/InputManager;)I
    .locals 1
    if-eqz p0, :s10_unknown
    :s10_lid_try
    invoke-virtual {{p0}}, Landroid/hardware/input/InputManager;->semGetLidState()I
    move-result v0
    :s10_lid_end
    .catch Ljava/lang/Throwable; {{:s10_lid_try .. :s10_lid_end}} :s10_lid_catch
    return v0
    :s10_lid_catch
    move-exception v0
    :s10_unknown
    const/4 v0, -0x1
    return v0
.end method
.method public static preview(Landroid/os/Bundle;)Landroid/view/Surface;
    .locals 2
    if-eqz p0, :s10_none
    const-string v0, "s10_preview_surface"
    invoke-virtual {{p0, v0}}, Landroid/os/Bundle;->getParcelable(Ljava/lang/String;)Landroid/os/Parcelable;
    move-result-object v0
    instance-of v1, v0, Landroid/view/Surface;
    if-eqz v1, :s10_none
    check-cast v0, Landroid/view/Surface;
    invoke-virtual {{v0}}, Landroid/view/Surface;->isValid()Z
    move-result v1
    if-eqz v1, :s10_none
    return-object v0
    :s10_none
    const/4 v0, 0x0
    return-object v0
.end method
.method public static isHeadless(Landroid/os/Bundle;)Z
    .locals 1
    if-eqz p0, :s10_false
    const-string v0, "s10_headless"
    invoke-virtual {{p0, v0}}, Landroid/os/Bundle;->getBoolean(Ljava/lang/String;)Z
    move-result v0
    if-nez v0, :s10_true
    invoke-static {{p0}}, {COMPAT}->preview(Landroid/os/Bundle;)Landroid/view/Surface;
    move-result-object v0
    if-eqz v0, :s10_false
    :s10_true
    const/4 v0, 0x1
    return v0
    :s10_false
    const/4 v0, 0x0
    return v0
.end method
"""
    for name, descriptor, flags in (
        ("getActivity", "Landroid/content/Context;ILandroid/content/Intent;I", "p3"),
        ("getActivities", "Landroid/content/Context;I[Landroid/content/Intent;I", "p3"),
        ("getActivities", "Landroid/content/Context;I[Landroid/content/Intent;ILandroid/os/Bundle;", "p3"),
    ):
        count = 5 if "Bundle" in descriptor else 4
        registers = ", ".join("p" + str(i) for i in range(count))
        result += f"""
.method public static {name}({descriptor})Landroid/app/PendingIntent;
    .locals 1
    const v0, -0x2000001
    and-int {flags}, {flags}, v0
    const v0, 0x4000000
    or-int {flags}, {flags}, v0
    invoke-static {{{registers}}}, Landroid/app/PendingIntent;->{name}({descriptor})Landroid/app/PendingIntent;
    move-result-object v0
    return-object v0
.end method
"""
    return result


def _patch_auth_preview_hook(text: str) -> tuple[str, bool]:
    # v2 holds the operation mode across startOperation and subsequent branches.
    # Forward through a separate stack frame rather than borrowing a live local.
    descriptor = f"s10ForwardPreviewSurface({EXT})V"
    call = f"    invoke-static {{v1}}, {AUTH}->{descriptor}"
    anchor = f"    invoke-virtual {{v1, v2}}, {EXT}->startOperation(I)V"
    legacy = (r"    iget-object v2, v1, " + re.escape(EXT + "->mPreviewSurface:Landroid/view/Surface;")
              + r"\s+invoke-static \{v2\}, " + re.escape(HAL + "->setPendingPreviewSurface(Landroid/view/Surface;)V"))
    helper = f""".method private static {descriptor}
    .registers 2
    iget-object v0, p0, {EXT}->mPreviewSurface:Landroid/view/Surface;
    invoke-static {{v0}}, {HAL}->setPendingPreviewSurface(Landroid/view/Surface;)V
    return-void
.end method"""
    if call in text:
        found = _find_method(text, descriptor).group()
        normalise = lambda value: [line.strip() for line in value.splitlines() if line.strip() and not line.strip().startswith('#')]
        body = _find_method(text, "semDoAuthenticate()V").group()
        if (text.count(call) != 1 or normalise(found) != normalise(helper)
                or not re.search(re.escape(anchor) + r"\s+" + re.escape(call.strip()), body)
                or re.search(legacy, body)):
            raise ValueError("Partially installed face authentication preview hook")
        return text, False
    if descriptor in text:
        raise ValueError("Partially installed face authentication preview helper")

    def install(body):
        if HAL in text:
            updated, count = re.subn(legacy, lambda _: call, body)
            if count != 1:
                raise ValueError("Partially installed face authentication preview hook")
            return updated
        return _replace_once(body, anchor, anchor + "\n" + call, "auth preview handoff after startOperation")

    text = _method(text, "semDoAuthenticate()V", install)
    return text.rstrip() + "\n\n" + helper + "\n", True


def patch_services_smali(owner: str, text: str) -> tuple[str, bool]:
    if owner not in HOOK_OWNERS:
        raise ValueError(f"Unexpected services hook owner: {owner}")
    if owner == AUTH:
        if HAL in text and "setPendingPreviewSurface(Landroid/view/Surface;)V" not in text:
            raise ValueError(f"Partially installed face hook: {owner}")
        return _patch_auth_preview_hook(text)
    if HAL in text:
        required = ("getOrCreate(Landroid/content/Context;I)" if owner == SENSOR else
                    "adaptPackageSigning(" if owner == PACKAGE_SCAN else "setPendingPreviewSurface(Landroid/view/Surface;)V")
        if required not in text or owner == SENSOR and "ISehBiometricsFace;->getService()" in text:
            raise ValueError(f"Partially installed face hook: {owner}")
        marker = HAL + "->" + required
        expected = 2 if owner == SENSOR else 1
        if text.count(marker) != expected:
            raise ValueError(f"Partially installed face hook: {owner}")
        return text, False
    if owner == SENSOR:
        def factory(body):
            pattern = r"    invoke-static \{\}, Lvendor/samsung/hardware/biometrics/face/V[23]_0/ISehBiometricsFace;->getService\(\)Lvendor/samsung/hardware/biometrics/face/V[23]_0/ISehBiometricsFace;"
            replacement = f"""    iget-object v0, p0, Lcom/android/server/biometrics/sensors/face/aidl/Sensor;->mContext:Landroid/content/Context;
    iget-object v2, p0, Lcom/android/server/biometrics/sensors/face/aidl/Sensor;->mSensorProperties:Landroid/hardware/face/FaceSensorPropertiesInternal;
    iget v2, v2, Landroid/hardware/face/FaceSensorPropertiesInternal;->sensorId:I
    invoke-static {{v0, v2}}, {HAL}->getOrCreate(Landroid/content/Context;I){HAL}"""
            updated, count = re.subn(pattern, replacement, body)
            if count != 2:
                raise ValueError(f"Expected two HIDL factories, found {count}")
            return updated
        text = _method(text, "getIBiometricsFace()Landroid/hardware/biometrics/face/V1_0/IBiometricsFace;", factory)
    elif owner == ENROLL:
        anchor = "    iget-object v0, p0, " + ENROLL + "->mPreviewSurface:Landroid/view/Surface;"
        text = _method(text, "startHalOperation()V", lambda b: _replace_once(b, anchor, anchor + "\n    invoke-static {v0}, " + HAL + "->setPendingPreviewSurface(Landroid/view/Surface;)V", "enrol preview handoff"))
    else:
        desc = "applyPolicy(Lcom/android/internal/pm/parsing/pkg/ParsedPackage;ILcom/android/server/pm/pkg/AndroidPackage;Z)V"
        text = _method(text, desc, lambda b: re.sub(
            r"(    \.registers \d+\n)",
            r"\1\n    invoke-static {p0, p1, p2}, " + HAL + "->adaptPackageSigning(Lcom/android/internal/pm/parsing/pkg/ParsedPackage;ILcom/android/server/pm/pkg/AndroidPackage;)V\n", b, count=1))
    return text, True


def _dex_entries(archive: Path) -> dict[str, set[str]]:
    with zipfile.ZipFile(archive) as z:
        result = {n: set(dex_classes(z.read(n))) for n in z.namelist() if re.fullmatch(r"classes\d*\.dex", n)}
    if not result:
        raise ValueError(f"No DEX entries in {archive}")
    seen: set[str] = set()
    for owners in result.values():
        if seen & owners:
            raise ValueError(f"Duplicate DEX classes in {archive}: {sorted(seen & owners)[:5]}")
        seen.update(owners)
    return result


def _disassemble(archive: Path, output: Path, selected: set[str] | None = None) -> None:
    for name, owners in _dex_entries(archive).items():
        matches = owners & selected if selected is not None else owners
        if not matches:
            continue
        args = ["baksmali", "d", "--debug-info", "false", "-j", "4", "-o", output]
        if selected is not None:
            args += ["--classes", ",".join(sorted(matches))]
        _run([*args, str(archive) + "/" + name])


def _assemble(folder: Path, target: Path) -> None:
    _run(["smali", "a", "-a", "35", "-j", "4", "-o", target, folder])
    if target.read_bytes()[:4] != b"dex\n":
        raise ValueError("smali did not produce a DEX")


def _archive(source: Path, target: Path, replacements: dict[str, bytes], *, apk: bool = False) -> None:
    with zipfile.ZipFile(source) as old, zipfile.ZipFile(target, "w") as new:
        for name in sorted(set(old.namelist()) | set(replacements)):
            if name.upper().startswith(("META-INF/", "SEC-INF/")):
                continue
            data = replacements[name] if name in replacements else old.read(name)
            info = zipfile.ZipInfo(name, (2009, 1, 1, 0, 0, 0))
            info.external_attr = (0o100644 << 16)
            info.compress_type = zipfile.ZIP_STORED if name.endswith(".dex") or name == "resources.arsc" else zipfile.ZIP_DEFLATED
            new.writestr(info, data)


def _java_type(descriptor: str) -> str:
    arrays = len(descriptor) - len(descriptor.lstrip("["))
    descriptor = descriptor[arrays:]
    primitives = dict(zip("VZBCSIJFD", ["void", "boolean", "byte", "char", "short", "int", "long", "float", "double"]))
    name = primitives.get(descriptor) or descriptor[1:-1].replace("/", ".").replace("$", ".")
    return name + "[]" * arrays


def _interface_stub(text: str, nested: dict[str, str] | None = None) -> str:
    owner = re.search(r"^\.class .* (L[^;]+;)$", text, re.M).group(1)
    full = _java_type(owner)
    package, name = full.rsplit(".", 1)
    parents = re.findall(r"^\.implements (L[^;]+;)$", text, re.M)
    result = f"package {package}; public interface {name}"
    if parents:
        result += " extends " + ",".join(map(_java_type, parents))
    result += " {\n"
    for descriptor in re.findall(r"^\.method [^\n]*abstract[^\n]* ([^ ]+\([^\n]+)$", text, re.M):
        method, args, returns = re.match(r"([^()]+)\((.*)\)(.+)", descriptor).groups()
        parameters = re.findall(r"\[*L[^;]+;|\[*[ZBCSIJFD]", args)
        throws = "" if method == "asBinder" else " throws android.os.RemoteException"
        result += _java_type(returns) + " " + method + "(" + ",".join(_java_type(t) + " p" + str(i) for i, t in enumerate(parameters)) + ")" + throws + ";\n"
    for child, child_text in (nested or {}).items():
        methods = _interface_stub(child_text)
        methods = methods[methods.index("public interface"):]
        methods = methods.replace("public interface " + child, "interface " + child, 1)
        result += methods
    return result + "}\n"


def _build_bridge(checkout: Path, system: Path, work: Path) -> bytes:
    interfaces = [
        "android/hidl/base/V1_0/IBase", "android/hardware/biometrics/face/V1_0/IBiometricsFace",
        "android/hardware/biometrics/face/V1_0/IBiometricsFaceClientCallback",
        "vendor/samsung/hardware/biometrics/face/V2_0/ISehBiometricsFace",
        "vendor/samsung/hardware/biometrics/face/V2_0/ISehBiometricsFaceClientCallback",
        "vendor/samsung/hardware/biometrics/face/V3_0/ISehBiometricsFace",
        "vendor/samsung/hardware/biometrics/face/V3_0/ISehBiometricsFaceClientCallback",
    ]
    children = [interfaces[3] + "$sehGetSecurityLevelCallback", interfaces[3] + "$sehGetFaceTagCallback"]
    selected = {"L" + n + ";" for n in interfaces + children}
    api = work / "contracts"
    _disassemble(system / "framework/framework.jar", api, selected)
    _disassemble(system / SERVICES_REL, api, selected)
    stubs: dict[str, str] = {}
    for name in interfaces:
        path = api / (name + ".smali")
        if not path.is_file():
            raise ValueError(f"Missing HIDL build contract: {name}")
        nested = {c.split("$")[-1]: (api / (c + ".smali")).read_text() for c in children} if name == interfaces[3] else None
        stubs[name] = _interface_stub(path.read_text(), nested)
    stubs.update({
        "android/os/IHwInterface": "package android.os; public interface IHwInterface { IHwBinder asBinder(); }",
        "android/os/IHwBinder": "package android.os; public interface IHwBinder { interface DeathRecipient { void serviceDied(long cookie); } IHwInterface queryLocalInterface(String descriptor); boolean linkToDeath(DeathRecipient recipient,long cookie); boolean unlinkToDeath(DeathRecipient recipient); void transact(int c,HwParcel a,HwParcel b,int f); }",
        "android/os/HwBinder": "package android.os; public abstract class HwBinder implements IHwBinder { public HwBinder() {} public final void transact(int c,HwParcel a,HwParcel b,int f) {} public abstract void onTransact(int c,HwParcel a,HwParcel b,int f); public static void enableInstrumentation() {} }",
        "android/os/HwParcel": "package android.os; public class HwParcel { public void writeStatus(int s) {} public void send() {} }",
        "android/os/NativeHandle": "package android.os; public class NativeHandle {}",
        "android/hardware/SensorPrivacyManager": "package android.hardware; public class SensorPrivacyManager { public boolean isAllSensorPrivacyEnabled() { return true; } public boolean areAnySensorPrivacyTogglesEnabled(int sensor) { return true; } }",
        "android/content/pm/SigningDetails": "package android.content.pm; public class SigningDetails { public Signature[] getSignatures() { return null; } }",
        "android/hidl/base/V1_0/DebugInfo": "package android.hidl.base.V1_0; public class DebugInfo { public int pid,arch; public long ptr; }",
        "android/hardware/biometrics/face/V1_0/OptionalUint64": "package android.hardware.biometrics.face.V1_0; public class OptionalUint64 { public int status; public long value; }",
        "android/hardware/biometrics/face/V1_0/OptionalBool": "package android.hardware.biometrics.face.V1_0; public class OptionalBool { public int status; public boolean value; }",
        "vendor/samsung/hardware/biometrics/face/V2_0/SehFaceTag": "package vendor.samsung.hardware.biometrics.face.V2_0; public class SehFaceTag { public int id,type; public java.util.ArrayList<Byte> data=new java.util.ArrayList<>(); }",
        "com/android/server/biometrics/sensors/AcquisitionClient": "package com.android.server.biometrics.sensors; public abstract class AcquisitionClient { public abstract void onAcquired(int acquired,int vendor); }",
        "com/android/internal/pm/parsing/pkg/ParsedPackage": "package com.android.internal.pm.parsing.pkg; public interface ParsedPackage { String getPackageName(); String getPath(); android.content.pm.SigningDetails getSigningDetails(); ParsedPackage setSigningDetails(android.content.pm.SigningDetails details); }",
        "com/android/server/pm/pkg/AndroidPackage": "package com.android.server.pm.pkg; public interface AndroidPackage { android.content.pm.SigningDetails getSigningDetails(); }",
        "com/android/server/biometrics/sensors/face/aidl/AidlResponseHandler$$ExternalSyntheticLambda1": "package com.android.server.biometrics.sensors.face.aidl; public final class AidlResponseHandler$$ExternalSyntheticLambda1 {}",
        "com/android/server/biometrics/sensors/face/aidl/AidlResponseHandler": "package com.android.server.biometrics.sensors.face.aidl; public abstract class AidlResponseHandler { public abstract void onEnrollmentProgress(int id,int remaining); public abstract void onLockoutTimed(long duration); public abstract void onLockoutPermanent(); public abstract void onLockoutCleared(); public abstract void handleResponse(Class c,java.util.function.Consumer consumer,AidlResponseHandler$$ExternalSyntheticLambda1 fallback); }",
        "com/android/server/biometrics/sensors/face/hidl/HidlToAidlCallbackConverter": "package com.android.server.biometrics.sensors.face.hidl; public abstract class HidlToAidlCallbackConverter extends android.os.HwBinder implements vendor.samsung.hardware.biometrics.face.V3_0.ISehBiometricsFaceClientCallback { public final com.android.server.biometrics.sensors.face.aidl.AidlResponseHandler mAidlResponseHandler=null; public abstract void onAuthenticated(long device,int id,int user,java.util.ArrayList token); public abstract void onRemoved(int user,java.util.ArrayList ids); public abstract void onEnumerate(int user,java.util.ArrayList ids); public abstract void onError(int user,int error,int vendor); }",
    })
    sources = work / "stubs"
    for name, source in stubs.items():
        p = sources / (name + ".java"); p.parent.mkdir(parents=True, exist_ok=True); p.write_text(source)
    android = checkout / "out/host-tools/android-sdk-36/platform/android-36-ext19/android.jar"
    classes = work / "java-classes"
    classes.mkdir()
    stub_classes = work / "stub-classes"
    stub_classes.mkdir()
    _run(["javac", "--release", "8", "-classpath", android, "-d", stub_classes, *sorted(sources.rglob("*.java"))])
    _run(["javac", "--release", "8", "-classpath", str(stub_classes) + os.pathsep + str(android), "-d", classes, checkout / SOURCE_REL])
    dex = work / "java-dex"; dex.mkdir()
    _run(["java", "-Xmx1024m", "-cp", checkout / "out/host-tools/android-sdk-36/build-tools/android-16/lib/d8.jar", "com.android.tools.r8.D8", "--min-api", "31", "--lib", android, "--classpath", stub_classes, "--output", dex, *sorted(classes.rglob("*.class"))])
    payload = (dex / "classes.dex").read_bytes()
    if not all(c == HAL or c.startswith(HAL[:-1] + "$") for c in dex_classes(payload)):
        raise ValueError("Compile-only contracts leaked into bridge DEX")
    return payload


def _patch_services(checkout: Path, system: Path, work: Path, metadata: bytes) -> bytes:
    archive = system / SERVICES_REL
    inventory = _dex_entries(archive)
    replacements = {}
    found = set()
    with zipfile.ZipFile(archive) as z:
        for entry, owners in inventory.items():
            selected = owners & set(HOOK_OWNERS)
            if not selected:
                continue
            folder = work / entry.removesuffix(".dex")
            _run(["baksmali", "d", "--debug-info", "false", "-j", "4", "-o", folder, str(archive) + "/" + entry])
            changed = False
            for owner in selected:
                p = folder / (owner[1:-1] + ".smali")
                updated, did_change = patch_services_smali(owner, p.read_text())
                if did_change:
                    p.write_text(updated)
                changed |= did_change
                found.add(owner)
            if changed:
                target = folder.with_suffix(".dex")
                _assemble(folder, target)
                payload = target.read_bytes()
                if set(dex_classes(payload)) != owners:
                    raise ValueError("services.jar patch changed an unrelated class inventory")
                replacements[entry] = payload
    if found != set(HOOK_OWNERS):
        raise ValueError(f"Missing services hook owners: {sorted(set(HOOK_OWNERS) - found)}")
    bridge_entries = [n for n, owners in inventory.items() if HAL in owners]
    if bridge_entries:
        entry = bridge_entries[0]
        if len(bridge_entries) != 1 or any(not (c == HAL or c.startswith(HAL[:-1] + "$")) for c in inventory[entry]):
            raise ValueError("Bridge DEX contains unrelated classes")
    else:
        index = max(int(re.search(r"(\d*)\.dex$", n).group(1) or 1) for n in inventory) + 1
        entry = f"classes{index}.dex"
    replacements[entry] = _build_bridge(checkout, system, work / "bridge")
    replacements[METADATA_ENTRY] = metadata
    target = work / "services.jar"
    _archive(archive, target, replacements)
    _dex_entries(target)
    return target.read_bytes()


def _patch_apk(checkout: Path, stock: Path, work: Path, metadata: bytes) -> bytes:
    source = stock / APK_REL
    folder = work / "apk-smali"
    _disassemble(source, folder)
    patch_bioface_smali(folder)
    main = work / "classes.dex"
    _assemble(folder, main)
    aidl = work / "aidl"
    inventory = _dex_entries(stock / "framework/framework.jar")
    selected = {c for owners in inventory.values() for c in owners if any(c == f"Lcom/samsung/android/bio/face/{g};" or c.startswith(f"Lcom/samsung/android/bio/face/{g}$") for g in AIDL_GROUPS)}
    if len(selected) != 16:
        raise ValueError(f"Expected 16 stock legacy AIDL classes, found {len(selected)}")
    if selected & set(dex_classes(main.read_bytes())):
        raise ValueError("Legacy AIDL classes already present in the APK's primary DEX")
    _disassemble(stock / "framework/framework.jar", aidl, selected)
    compat = aidl / (COMPAT[1:-1] + ".smali"); compat.parent.mkdir(parents=True, exist_ok=True); compat.write_text(_compat_smali())
    extra = work / "classes2.dex"; _assemble(aidl, extra)
    with zipfile.ZipFile(source) as z:
        if any(n != "classes.dex" and re.fullmatch(r"classes\d*\.dex", n) for n in z.namelist()):
            raise ValueError("Unexpected multidex clean BioFaceService APK")
        manifest = BinaryManifest(z.read("AndroidManifest.xml")).edit()
    unsigned = work / "unsigned.apk"
    _archive(source, unsigned, {"AndroidManifest.xml": manifest, "classes.dex": main.read_bytes(), "classes2.dex": extra.read_bytes(), METADATA_ENTRY: metadata}, apk=True)
    tools = checkout / "out/host-tools/android-sdk-36/build-tools/android-16"
    aligned = work / "aligned.apk"
    _run([tools / "zipalign", "-p", "-f", "4", unsigned, aligned])
    _run([tools / "apksigner", "sign", "--key", checkout / "security/aosp_platform.pk8", "--cert", checkout / "security/aosp_platform.x509.pem", "--v4-signing-enabled", "false", aligned])
    verify_apk(checkout, aligned)
    return aligned.read_bytes()


def verify_apk(checkout: Path, path: Path) -> dict:
    tools = checkout / "out/host-tools/android-sdk-36/build-tools/android-16"
    tree = _run([tools / "aapt", "dump", "xmltree", path, "AndroidManifest.xml"]).stdout
    badging = _run([tools / "aapt2", "dump", "badging", path]).stdout
    signature = _run([tools / "apksigner", "verify", "--verbose", "--print-certs", path]).stdout
    _run([tools / "zipalign", "-c", "-p", "4", path])
    if "sharedUserId" in tree or "targetSdkVersion:'35'" not in badging or f"package: name='{PACKAGE}'" not in badging:
        raise ValueError("Adapted APK identity/SDK/shared UID invariant failed")
    if "android:exported(0x01010010)=(type 0x12)0xffffffff" not in tree:
        raise ValueError("FaceService is not exported")
    if "android:permission(0x01010006)" not in tree:
        raise ValueError("Missing signature-protected service binding")
    for attribute, resource, count in (("directBootAware", "0x01010505", 2), ("defaultToDeviceProtectedStorage", "0x01010504", 1)):
        if tree.count(f"android:{attribute}({resource})=(type 0x12)0xffffffff") != count:
            raise ValueError(f"Missing face direct-boot attribute: {attribute}")
    if re.findall(r"(?m)^Signer #\d+ certificate SHA-256 digest: ([0-9a-f]+)$", signature) != [PORT_SIGNER_SHA256]:
        raise ValueError("APK is not signed with the platform key")
    for permission in EXTRA_PERMISSIONS:
        if f"uses-permission: name='{permission}'" not in badging:
            raise ValueError(f"Missing requested face-service permission: {permission}")
    inventory = _dex_entries(path)
    aidl = {c for c in inventory.get("classes2.dex", set()) if "/bio/face/IFace" in c}
    if len(aidl) != 16 or any("/bio/face/IFace" in c for c in inventory["classes.dex"]):
        raise ValueError("Incorrect legacy AIDL DEX split")
    with zipfile.ZipFile(path) as z:
        if z.getinfo("resources.arsc").compress_type != zipfile.ZIP_STORED or any(n.startswith("SEC-INF/") for n in z.namelist()):
            raise ValueError("Invalid adapted APK resource/signature packaging")
        manifest = BinaryManifest(z.read("AndroidManifest.xml"))
        services = [attrs for name, _, attrs in manifest.elements() if name == "service" and
                    any(manifest.resource(a) == 0x01010003 and manifest.value(a) == PACKAGE + ".FaceService" for a in attrs)]
        if len(services) != 1 or not all(any(manifest.resource(a) == resource and manifest.value(a) == value for a in services[0])
                                         for resource, value in ((0x01010010, 0xffffffff), (0x01010006, EXTRA_PERMISSIONS[0]))):
            raise ValueError("FaceService export/binding permission invariant failed")
    return {"target_sdk": TARGET_SDK, "legacy_aidl_classes": len(aidl), "signature_verified": True, "zipalign_verified": True}


def _policy(checkout: Path, system: Path, vendor: Path) -> dict:
    path = vendor / "etc/selinux/vendor_sepolicy.cil"
    _safe(path, vendor)
    inputs = hw._sepolicy_inputs(system, vendor)
    secilc = hw._secilc_tool(checkout)
    text = path.read_text()
    if text.count(POLICY_BEGIN) != text.count(POLICY_END) or text.count(POLICY_BEGIN) > 1:
        raise ValueError("Partial/duplicate face SELinux block")
    text = re.sub(re.escape(POLICY_BEGIN) + r".*?" + re.escape(POLICY_END) + r"\n?", "", text, flags=re.S).rstrip() + "\n\n" + POLICY
    with tempfile.TemporaryDirectory(prefix="s10-face-policy-") as td:
        work = Path(td)
        copied = []
        for index, source in enumerate(inputs):
            target = work / f"{index}-{source.name}"
            shutil.copyfile(source, target)
            copied.append(target)
        # Both strict runs use the SAME copied paths: diagnostics include paths
        # and source line numbers. Publishing is forbidden until all checks pass.
        before = hw._strict_neverallow_blocks(secilc, copied)
        copied[inputs.index(path)].write_text(text)
        after = hw._strict_neverallow_blocks(secilc, copied)
        new = after - before
        if new:
            raise RuntimeError(f"Face SELinux neverallow regression: {sorted(new)}")
        compiled = work / "policy.bin"
        _run([secilc, "-m", "-M", "true", "-G", "-c", "31", "-f", "/dev/null", "-N", "-o", compiled, *copied])
        binary = compiled.read_bytes()
    changed = _write(path, text.encode(), vendor)
    output = vendor / "etc/selinux/precompiled_sepolicy"
    _write(output, binary, vendor, path)
    for part, rel in (
        ("plat", "etc/selinux/plat_sepolicy_and_mapping.sha256"),
        ("system_ext", "system_ext/etc/selinux/system_ext_sepolicy_and_mapping.sha256"),
        ("product", "product/etc/selinux/product_sepolicy_and_mapping.sha256"),
    ):
        source = system / rel
        if source.is_file():
            _write(vendor / f"etc/selinux/precompiled_sepolicy.{part}_sepolicy_and_mapping.sha256", source.read_bytes(), vendor, path)
    return {"precompiled_sepolicy_sha256": digest(output), "secilc_n_rc": 0,
            "changed": changed, "strict_new_neverallow_count": 0,
            "existing_neverallow_count": len(before), "app_domain": "platform_app_36"}


def patch_enrol_preview(text: str) -> tuple[str, bool]:
    # The donor uses TextureView's on-screen size (e.g. 876x877) as the
    # camera stream size. The S10 HAL requires a supported landscape buffer;
    # TextureView still scales it into the existing enrolment view.
    descriptor = "startEnrollment()V"
    method = _find_method(text, descriptor).group()
    anchor = "    new-instance v1, Landroid/view/Surface;"
    sizing = """    const/16 v1, 0x280
    const/16 v2, 0x1e0
    invoke-virtual {v0, v1, v2}, Landroid/graphics/SurfaceTexture;->setDefaultBufferSize(II)V

"""
    if "->setDefaultBufferSize(II)V" in method:
        pattern = r"\s+".join(re.escape(line.strip()) for line in (sizing + anchor).splitlines() if line.strip())
        if len(re.findall(pattern, method)) != 1 or method.count("->setDefaultBufferSize(II)V") != 1:
            raise ValueError("Unrecognised face enrolment preview sizing")
        return text, False
    if not re.search(r"->getSurfaceTexture\(\)Landroid/graphics/SurfaceTexture;\s+move-result-object v0\s+" + re.escape(anchor.strip()), method):
        raise ValueError("Face enrolment SurfaceTexture register contract changed")
    if not re.search(r"\.(?:registers 12|locals 11)\s", method) or method.count("invoke-virtual/range {v2 .. v10}, Landroid/hardware/face/FaceManager;->enroll(") != 1:
        raise ValueError("Face enrolment argument register contract changed")
    return _method(text, descriptor, lambda body: _replace_once(body, anchor, sizing + anchor, "supported face preview buffer")), True


def clean_stale_artifacts(system: Path, apk_rel: str = APK_REL) -> list[str]:
    directory = system / Path(apk_rel).parent
    _safe(directory, system)
    removed = []
    for path in sorted(directory.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        if path.is_symlink():
            raise ValueError(f"Symlink in BioFaceService cache: {path}")
        if path.is_file() and ("oat" in path.relative_to(directory).parts or path.suffix in (".prof", ".bprof", ".odex", ".vdex", ".art")):
            removed.append(str(path.relative_to(system))); path.unlink()
        elif path.is_dir() and "oat" in path.relative_to(directory).parts and not any(path.iterdir()):
            path.rmdir()
    return sorted(removed)


def _metadata(path: Path) -> dict | None:
    with zipfile.ZipFile(path) as z:
        return json.loads(z.read(METADATA_ENTRY)) if METADATA_ENTRY in z.namelist() else None


def verify(checkout: Path, system: Path, vendor: Path | None = None) -> dict:
    native.verify(system, checkout / STOCK_REL)
    apk = verify_apk(checkout, system / APK_REL)
    apk_meta = _metadata(system / APK_REL)
    if not apk_meta or apk_meta != _metadata(system / SERVICES_REL):
        raise ValueError("Face APK and services.jar adapter identities differ")
    inventory = _dex_entries(system / SERVICES_REL)
    if sum(HAL in owners for owners in inventory.values()) != 1 or any("Lcom/samsung/android/bio/face/IFace" in c for owners in inventory.values() for c in owners):
        raise ValueError("Missing bridge or duplicate legacy AIDL in services.jar")
    with tempfile.TemporaryDirectory(prefix="s10-face-verify-") as td:
        folder = Path(td)
        _disassemble(system / SERVICES_REL, folder, set(HOOK_OWNERS))
        for owner in HOOK_OWNERS:
            _, changed = patch_services_smali(owner, (folder / (owner[1:-1] + ".smali")).read_text())
            if changed:
                raise ValueError(f"Face service hook missing: {owner}")
        _disassemble(system / ENROL_UI_REL, folder / "enrol-ui", {ENROL_UI})
        _, changed = patch_enrol_preview((folder / "enrol-ui" / (ENROL_UI[1:-1] + ".smali")).read_text())
        if changed:
            raise ValueError("Supported face enrolment preview buffer missing")
    for rel in (PRIV_PERMISSIONS_REL, DEFAULT_PERMISSIONS_REL, "etc/permissions/biofaceservice.xml"):
        root = ET.fromstring((system / rel).read_bytes())
        if rel == "etc/permissions/biofaceservice.xml" and root.find("feature[@name='com.samsung.android.bio.face']") is None:
            raise ValueError("Face feature declaration missing")
        if rel == DEFAULT_PERMISSIONS_REL:
            if root.find(f"./exception[@package='{PACKAGE}']/permission[@name='android.permission.CAMERA']") is None:
                raise ValueError("Face camera default grant missing")
        else:
            granted = {p.get("name") for p in root.findall(f"./privapp-permissions[@package='{PACKAGE}']/permission")}
            if not set(PRIV_PERMISSIONS) <= granted:
                raise ValueError("Face privileged permissions missing")
    if vendor is not None and POLICY not in (vendor / "etc/selinux/vendor_sepolicy.cil").read_text():
        raise ValueError("Face SELinux block missing")
    preload = ET.fromstring((system / PRELOAD_ALLOWLIST_REL).read_bytes())
    if len(preload.findall(f"allowed-system-preload[@package='{PACKAGE}']")) != 1:
        raise ValueError("Face system-preload allowlist entry missing or duplicated")
    return {**apk, "services_hooks_verified": 3, "package_scoped_platform_trust_verified": True,
            "bridge_verified": True, "enrol_preview_buffer": [640, 480],
            "source_fingerprint": apk_meta["fingerprint"]}


def configure(checkout: Path | str, system: Path | str, vendor: Path | str, *, stock_system: Path | str | None = None) -> dict:
    checkout, system, vendor = Path(checkout), Path(system), Path(vendor)
    protected = (checkout / READ_ONLY_REL).resolve()
    if any(p.resolve().is_relative_to(base) for p in (system, vendor) for base in {protected, (ROOT / READ_ONLY_REL).resolve()}):
        raise ValueError("The r36 reference candidate is read-only; stage a copy first")
    stock = Path(stock_system) if stock_system is not None else checkout / STOCK_REL
    for root in (system, vendor):
        if root.is_symlink() or not root.is_dir():
            raise ValueError(f"Expected regular partition directory: {root}")
    for rel in (APK_REL, ENROL_UI_REL, SERVICES_REL, "framework/framework.jar", "etc/permissions/biofaceservice.xml", PRELOAD_ALLOWLIST_REL):
        _safe(system / rel, system)
        if not (system / rel).is_file():
            raise FileNotFoundError(system / rel)
    native.verify_platform_binder(system)
    native_payloads = native.build(stock)
    native_payloads[native.INIT] = native.init_payload(system)
    for rel in native_payloads:
        _safe(system / rel, system)
    if (system / native.CLIENT).read_bytes() not in (native_payloads[native.CLIENT], (stock / native.CLIENT).read_bytes()):
        raise ValueError("Unrecognised libFaceService native modifications; refusing to overwrite")
    for p in (stock / APK_REL, stock / "framework/framework.jar", checkout / SOURCE_REL):
        if not p.is_file():
            raise FileNotFoundError(p)
    for rel in (PRIV_PERMISSIONS_REL, DEFAULT_PERMISSIONS_REL):
        _safe(system / rel, system)
    for path in hw._sepolicy_inputs(system, vendor):
        _safe(path, vendor if path.is_relative_to(vendor) else system)
    _safe(vendor / "etc/selinux/precompiled_sepolicy", vendor)
    for part in ("plat", "system_ext", "product"):
        _safe(vendor / f"etc/selinux/precompiled_sepolicy.{part}_sepolicy_and_mapping.sha256", vendor)
    existing = ET.fromstring((system / "etc/permissions/biofaceservice.xml").read_bytes())
    if existing.tag != "permissions" or existing.find("feature[@name='com.samsung.android.bio.face']") is None:
        raise ValueError("Missing stock face feature declaration")
    for p in (system / Path(APK_REL).parent).rglob("*"):
        if p.is_symlink():
            raise ValueError(f"Symlink in BioFaceService cache: {p}")
    source_hash = digest(stock / APK_REL)
    fingerprint = hashlib.sha256(Path(__file__).read_bytes() + Path(native.__file__).read_bytes() + (checkout / SOURCE_REL).read_bytes() + source_hash.encode() + digest(stock / "framework/framework.jar").encode()).hexdigest()
    info = {"schema": 1, "module": "s10_face_unlock", "fingerprint": fingerprint, "stock_apk_sha256": source_hash, "target_sdk": TARGET_SDK}
    metadata = (json.dumps(info, sort_keys=True, separators=(",", ":")) + "\n").encode()
    changed = []
    preload_path = system / PRELOAD_ALLOWLIST_REL
    preload_text = preload_path.read_text()
    preload = ET.fromstring(preload_text)
    if preload.tag != "config":
        raise ValueError("Unexpected system-preload allowlist root")
    if preload.find(f"allowed-system-preload[@package='{PACKAGE}']") is None:
        preload_text = _replace_once(preload_text, "</config>", f'    <allowed-system-preload package="{PACKAGE}"/>\n</config>', "face preload entry")
        if _write(preload_path, preload_text.encode(), system):
            changed.append(PRELOAD_ALLOWLIST_REL)
    apk_ready = _metadata(system / APK_REL) == info
    services_ready = _metadata(system / SERVICES_REL) == info
    with tempfile.TemporaryDirectory(prefix="s10-face-build-") as td:
        work = Path(td)
        apk_payload = services_payload = None
        if not apk_ready:
            folder = work / "apk"; folder.mkdir()
            apk_payload = _patch_apk(checkout, stock, folder, metadata)
        if not services_ready:
            folder = work / "services"; folder.mkdir()
            services_payload = _patch_services(checkout, system, folder, metadata)
        enrol_ui = work / "BiometricSetting.apk"
        shutil.copyfile(system / ENROL_UI_REL, enrol_ui)
        ui_report = _patch_archive_dexes(enrol_ui, {ENROL_UI: (patch_enrol_preview,)},
                                       zipalign_bin=checkout / "out/host-tools/android-sdk-36/build-tools/android-16/zipalign",
                                       retain_cert=True)
        # Validate the copied policy as well as both built archives before
        # replacing either input. A compiler/neverallow failure publishes nothing.
        policy = _policy(checkout, system, vendor)
        for rel, payload in ((APK_REL, apk_payload), (SERVICES_REL, services_payload),
                             (ENROL_UI_REL, enrol_ui.read_bytes() if ui_report["changed"] else None)):
            if payload is not None and _write(system / rel, payload, system):
                changed.append(rel)
    permissions = ET.Element("permissions")
    grants = ET.SubElement(permissions, "privapp-permissions", {"package": PACKAGE})
    previous = {p.get("name") for p in existing.findall(f"privapp-permissions[@package='{PACKAGE}']/permission")}
    for permission in sorted(previous | set(PRIV_PERMISSIONS)):
        ET.SubElement(grants, "permission", {"name": permission})
    ET.indent(permissions, space="    ")
    payload = ET.tostring(permissions, encoding="utf-8", xml_declaration=True) + b"\n"
    if _write(system / PRIV_PERMISSIONS_REL, payload, system):
        changed.append(PRIV_PERMISSIONS_REL)
    for node in list(existing.findall(f"privapp-permissions[@package='{PACKAGE}']")):
        existing.remove(node)
    existing.append(copy.deepcopy(grants))
    ET.indent(existing, space="    ")
    if _write(system / "etc/permissions/biofaceservice.xml", ET.tostring(existing, encoding="utf-8", xml_declaration=True) + b"\n", system):
        changed.append("etc/permissions/biofaceservice.xml")
    defaults = f'''<?xml version="1.0" encoding="utf-8"?>
<exceptions>
    <exception package="{PACKAGE}">
        <permission name="android.permission.CAMERA" fixed="true" />
    </exception>
</exceptions>
'''
    if _write(system / DEFAULT_PERMISSIONS_REL, defaults.encode(), system):
        changed.append(DEFAULT_PERMISSIONS_REL)
    removed = clean_stale_artifacts(system) + clean_stale_artifacts(system, ENROL_UI_REL)
    for rel, payload in native_payloads.items():
        if _write(system / rel, payload, system, system / native.CLIENT, mode=0o755 if rel == "bin/faced" else 0o644):
            changed.append(rel)
    verification = verify(checkout, system, vendor)
    files = {rel: digest(system / rel) for rel in (APK_REL, ENROL_UI_REL, SERVICES_REL, PRIV_PERMISSIONS_REL, DEFAULT_PERMISSIONS_REL, PRELOAD_ALLOWLIST_REL, "etc/permissions/biofaceservice.xml")}
    files.update({rel: digest(system / rel) for rel in native_payloads})
    return {"schema": 1, "changed_files": changed, "removed_files": removed, "files": files,
            "vendor_files": {"etc/selinux/vendor_sepolicy.cil": digest(vendor / "etc/selinux/vendor_sepolicy.cil"), "etc/selinux/precompiled_sepolicy": digest(vendor / "etc/selinux/precompiled_sepolicy")},
            "bridge_installed": True, "device_runtime_verified": False,
            "unsupported_legacy_features": ["attention/diversity configuration", "face tags"],
            "sepolicy": policy, "verification": verification}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path, default=ROOT)
    parser.add_argument("--system", type=Path, required=True)
    parser.add_argument("--vendor", type=Path, required=True)
    parser.add_argument("--stock-system", type=Path)
    args = parser.parse_args()
    print(json.dumps(configure(args.checkout, args.system, args.vendor, stock_system=args.stock_system), indent=2))


if __name__ == "__main__":
    main()
