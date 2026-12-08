#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Stage the signed Camera 16 input with its matching app-private JNI libraries."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile

from prepare_oneui9_s10_candidate import properties
from prepare_s10_samsung_camera import SIGNER_SHA256, features
from build_s10_camera_version_compat import OUTPUT_SHA256 as VERSION_FRAMEWORK_SHA256
from s10_models import MODELS, digest

APK_SHA256 = "f5742cd9c0b4195d72aea60e7da1547173bb5900b06d7f156732714913fcd4b4"
SOURCE_COMMIT = "554241f8f0596c8ef60d2e7ce339d06528357d2b"
NATIVE_INPUT_SHA256 = "aac498ed5d90fc3675a143583ccd79bf532b95255c4f7dcf4b6115a10e7a4a4a"
CODEC_LIBRARY_SHA256 = "127b601643c13f60c154a65d916f37a856cf4f3be7a33ae9f561f5b609577a37"
SIDE_VERSION_FRAMEWORK_SHA256 = "73c5785cce444e393bbe8e793c41da128e2013cd3840a1911b507864c52f2988"
LEGACY_APKS = {
    "SM-G970F": "f9513dda69e0e43477b71c4ecbf711ea149030fa334ceb71968af844b79d947a",
    "SM-G973F": "4a85de6ffa555da48c95ae1cbf262897f11aa72c058a32b41fd3f4955e0ad42a",
    "SM-G975F": "ad73cff95baf839ad3accd34331cbf0de6116386e83a7412ba0cc9b7acf8e6f0",
}
CAMERA = "priv-app/SamsungCamera/SamsungCamera.apk"
ICON = "system_ext/overlay/S10CameraIcon.apk"
ICON_PACKAGE = "com.artisanrom.s10.camera.icon"


def configure_features(text):
    key = "SEC_FLOATING_FEATURE_CAMERA_CONFIG_QRCODE_INTERVAL"
    vendor_key = "SEC_FLOATING_FEATURE_CAMERA_CONFIG_VENDOR_LIB_INFO"
    values = features(text)
    if ET.fromstring(text).tag != "SecFloatingFeatureSet":
        raise RuntimeError("Unexpected Camera floating feature root")
    if key in values:
        if not re.fullmatch(r"[0-9]+", values[key].strip()):
            raise RuntimeError("Camera QR detection interval must be non-negative")
    if text.count("</SecFloatingFeatureSet>") != 1:
        raise RuntimeError("Expected a complete Camera floating feature document")
    inventory = values.get(vendor_key, "").split(",")
    if any(not value or value != value.strip() for value in inventory):
        raise RuntimeError("Camera processing inventory is missing or ambiguous")
    codecs = [value for value in inventory if value.split(".")[0] == "image_codec"]
    if codecs not in ([], ["image_codec.samsung.v2"]):
        raise RuntimeError("Camera software codec version is unreviewed or duplicated")
    if not codecs:
        # The installed donor Simba v2 codec needs its software-node registration in Camera16.
        text, count = re.subn(r"(<" + vendor_key + r">)([^<>]*)(</" + vendor_key + r">)",
                              lambda match: match[1] + match[2] + ",image_codec.samsung.v2" + match[3], text)
        if count != 1:
            raise RuntimeError("Camera processing inventory cannot be updated exactly")
    if key in values:
        return text
    # Camera16 reads a missing interval as -1; use the donor's 250 ms scheduling value.
    return text.replace("</SecFloatingFeatureSet>", f"    <{key}>250</{key}>\n</SecFloatingFeatureSet>")


def replace_file(path, payload, reference):
    """Replace the inode so a hardlinked rollback tree remains untouched."""
    metadata = reference.stat()
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".camera-", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
            shutil.copystat(reference, temporary)
            os.chown(temporary, metadata.st_uid, metadata.st_gid)
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def configure(checkout, system, vendor, manifest):
    hardware = properties(vendor / "build.prop")
    model = hardware.get("ro.product.vendor.model", [])
    if (os.geteuid() != 0 or len(model) != 1 or model[0] not in MODELS or manifest.get("model") != model[0]
            or hardware.get("ro.board.platform") != ["universal9820"]
            or properties(system / "build.prop").get("ro.build.version.sdk") != ["37"]):
        raise RuntimeError("Expected the registered SDK 37 Exynos S10 Camera target")
    source = checkout / "out/inputs/samsung-camera-extremerom-sixteen-v1/SamsungCamera.apk"
    native_input = checkout / "out/inputs/s10-camera-native-hwc1-v5/input.json"
    if digest(source) != APK_SHA256 or digest(native_input) != NATIVE_INPUT_SHA256:
        raise RuntimeError("A pinned Camera application or native input changed")
    camera = system / CAMERA
    native = manifest["samsung_camera_native"]
    integration = manifest["samsung_camera_integration"]
    if (camera.is_symlink() or digest(camera) != LEGACY_APKS[model[0]]
            or native.get("native_input_sha256") != NATIVE_INPUT_SHA256):
        raise RuntimeError("Expected the unchanged model Camera and reviewed private native adapter")
    old_files = {**integration["files"], **native["files"]}
    app = camera.parent
    actual = {str(path.relative_to(system)) for path in app.rglob("*") if path.is_file()}
    recorded = {name for name in old_files if name.startswith("priv-app/SamsungCamera/")}
    if actual != recorded or any(path.is_symlink() for path in app.rglob("*")):
        raise RuntimeError("Unrecorded or symlinked Camera input must not be overwritten")
    for relative in actual:
        if digest(system / relative) != old_files[relative]:
            raise RuntimeError("The registered Camera native/application input changed: " + relative)
    framework = system / "framework/framework.jar"
    framework_sha = SIDE_VERSION_FRAMEWORK_SHA256 if model == ["SM-G970F"] else VERSION_FRAMEWORK_SHA256
    if framework.is_symlink() or not framework.is_file() or digest(framework) != framework_sha:
        raise RuntimeError("The scoped Camera One UI version framework adapter is missing or changed")
    public = set()
    for path in (system / "etc").glob("public.libraries*.txt"):
        public.update(line.split()[0] for line in path.read_text().splitlines()
                      if line.strip() and not line.lstrip().startswith("#"))
    required = ("libMyFilterPlugin.camera.samsung.so", "libagifencoder.quram.so", "libexifa.camera.samsung.so",
                "libjpega.camera.samsung.so", "libsecimaging_pdk.camera.samsung.so")
    if any(not (system / "lib64" / name).is_file() or name not in public for name in required):
        raise RuntimeError("A required public Camera native library is missing")
    codec = system / "lib64/libsimba.media.samsung.so"
    if (codec.is_symlink() or not codec.is_file() or digest(codec) != CODEC_LIBRARY_SHA256
            or codec.name not in public):
        raise RuntimeError("The verified public Camera software codec is missing or changed")
    opencl = vendor / "lib64/libOpenCL.so"
    if (not opencl.is_symlink() or os.readlink(opencl) != "/vendor/lib64/egl/libGLES_mali.so"
            or not (vendor / "lib64/egl/libGLES_mali.so").is_file()
            or "libOpenCL.so" not in (vendor / "etc/public.libraries.txt").read_text().split()):
        raise RuntimeError("The model Camera OpenCL contract is missing")
    for name in ("semextendedformat.jar", "secimaging.jar"):
        if not (system / "framework" / name).is_file():
            raise RuntimeError("A required Camera Java library is missing: " + name)
    permissions = ET.parse(system / "etc/permissions/privapp-permissions-com.sec.android.app.camera.xml").getroot()
    if not any(node.get("package") == "com.sec.android.app.camera" for node in permissions.findall("privapp-permissions")):
        raise RuntimeError("The original Camera privileged permission contract is missing")
    tools = checkout / "out/host-tools/android-sdk-36/build-tools/android-16"
    for apk in (source, system / "framework/framework-res.apk"):
        signature = subprocess.run(["java", "-jar", str(tools / "lib/apksigner.jar"), "verify", "--print-certs", str(apk)],
                                   check=True, capture_output=True, text=True).stdout
        if re.findall(r"(?m)^Signer #\d+ certificate SHA-256 digest: ([0-9a-f]+)$", signature) != [SIGNER_SHA256]:
            raise RuntimeError("The signed Camera and platform identities differ")
    badging = subprocess.run([str(tools / "aapt2"), "dump", "badging", str(source)],
                             check=True, capture_output=True, text=True).stdout
    if (not badging.startswith("package: name='com.sec.android.app.camera' versionCode='1600066000' versionName='16.0.00.66'")
            or " split=" in badging.splitlines()[0]):
        raise RuntimeError("Unexpected Camera package, version or split")
    subprocess.run([str(tools / "zipalign"), "-c", "4", str(source)], check=True, capture_output=True, text=True)
    updates = {}
    with zipfile.ZipFile(source) as archive:
        if archive.testzip() is not None:
            raise RuntimeError("The Camera APK ZIP payload is corrupt")
        for entry in archive.namelist():
            if re.fullmatch(r"lib/arm64-v8a/[A-Za-z0-9_.+-]+\.so", entry):
                payload = archive.read(entry)
                if payload[:6] != b"\x7fELF\x02\x01" or payload[18:20] != b"\xb7\x00":
                    raise RuntimeError("A Camera JNI library is not little-endian ARM64")
                updates["priv-app/SamsungCamera/lib/arm64/" + Path(entry).name] = payload
    if len(updates) != 18:
        raise RuntimeError("The pinned Camera JNI inventory differs")
    removed = [name for name in actual if name.endswith(".prof")]
    if any(name != CAMERA and not name.endswith((".so", ".prof")) for name in actual):
        raise RuntimeError("Unreviewed compiled Camera artifacts require a separate migration")
    icon = manifest.get("s10_camera_icon")
    if icon:
        if digest(system / ICON) != "5ad60ab881849fee6a64a684940a27da3455b384d0a9f1f5095c089efea6b714":
            raise RuntimeError("The legacy Camera icon overlay changed")
        for relative, tag in (("system_ext/overlay/config/config.xml", "overlay"),
                              ("etc/sysconfig/allowed-system-preload-apps.xml", "allowed-system-preload")):
            text = (system / relative).read_text()
            root = ET.fromstring(text)
            if root.tag != "config" or len([node for node in root if node.get("package") == ICON_PACKAGE]) != 1:
                raise RuntimeError("Unexpected legacy Camera icon configuration")
            pattern = r'(?m)^[ \t]*<' + tag + r'\s+package="' + re.escape(ICON_PACKAGE) + r'"[^<>]*/>[ \t]*\r?\n?'
            updated, count = re.subn(pattern, "", text)
            if count != 1:
                raise RuntimeError("The legacy Camera icon entry cannot be removed exactly")
            updates[relative] = updated.encode()
        removed.append(ICON)
    elif (system / ICON).exists():
        raise RuntimeError("An unregistered Camera icon overlay is present")
    updates["etc/floating_feature.xml"] = configure_features((system / "etc/floating_feature.xml").read_text()).encode()
    updates[CAMERA] = source.read_bytes()
    # shortcut: retain legacy processing plugins until model-specific capture tests establish replacements.
    template = system / "priv-app/SamsungCamera/lib/arm64/libnode-jni.so"
    for relative, payload in updates.items():
        target = system / relative
        replace_file(target, payload, target if target.exists() else template)
    for relative in removed:
        (system / relative).unlink()
    changed = {relative: digest(system / relative) for relative in updates}
    changed["framework/framework.jar"] = framework_sha
    changed["lib64/libsimba.media.samsung.so"] = CODEC_LIBRARY_SHA256
    for value in manifest.values():
        if isinstance(value, dict) and isinstance(value.get("files"), dict):
            for relative in removed:
                value["files"].pop(relative, None)
            value["files"].update({name: sha for name, sha in changed.items() if name in value["files"]})
    integration["files"].update(changed)
    native["files"].update({name: sha for name, sha in changed.items() if "/lib/arm64/" in name})
    native["library_count"] = len(native["files"])
    native["legacy_native_input_sha256"] = native.pop("native_input_sha256")
    native["matching_apk_jni_sha256"] = APK_SHA256
    integration.update({"sensor_data_source_build": integration["source_build"],
                        "source_build": "ExtremeROM/sixteen@" + SOURCE_COMMIT,
                        "version_name": "16.0.00.66", "apk_sha256": APK_SHA256,
                        "apk_unmodified": True, "device_acceptance": "pending"})
    manifest.pop("s10_camera_icon", None)
    manifest.update({"device_boot_tested": False, "ready_for_installation": False})
    return {"version_name": "16.0.00.66", "apk_sha256": APK_SHA256, "signer_sha256": SIGNER_SHA256,
            "source_commit": SOURCE_COMMIT, "files": changed, "removed_files": removed,
             "matching_apk_jni_libraries": 18, "original_sensor_features_retained": True,
             "software_image_codec": "image_codec.samsung.v2",
            "vendor_and_hal_unchanged": True, "package_verification_unchanged": True,
            "device_camera_tested": False, "emulator_app_launch_tested": False}
