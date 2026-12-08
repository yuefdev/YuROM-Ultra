#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Stage a resource-only modern Camera icon without modifying the OEM Camera APK."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile

from s10_models import digest

PACKAGE = "com.artisanrom.s10.camera.icon"
SOURCE_SHA256 = "d16ac508b5bc522671ee4c1b9de0f93b7ce1a90d032ee908e236c52221be2afe"
SIGNER_SHA256 = "34df0e7a9f1cf1892e45c056b4973cd81ccf148a4050d11aea4ac5a65f900a42"


def build(checkout):
    source = checkout / "out/inputs/s10-camera-icon-reference-v2/SamsungCamera.apk"
    resources = checkout / "target/beyond1lte/oneui9/camera-icon"
    sdk = checkout / "out/host-tools/android-sdk-36"
    tools = sdk / "build-tools/android-16"
    cache = checkout / "out/host-tools/s10-camera-icon-v2"
    output = cache / "S10CameraIcon.apk"
    if not source.is_file() or digest(source) != SOURCE_SHA256:
        raise RuntimeError("The pinned Samsung Camera icon resource reference is required")
    inputs = {"source_apk": SOURCE_SHA256, "builder": digest(Path(__file__)),
              **{str(path.relative_to(resources)): digest(path) for path in resources.rglob("*.xml")}}
    if cache.exists():
        manifest = json.loads((cache / "input.json").read_text())
        if manifest["inputs"] != inputs or digest(output) != manifest["apk_sha256"]:
            raise RuntimeError("The Camera icon build cache changed; retain it for inspection")
        return output
    signer = ["java", "-jar", str(tools / "lib/apksigner.jar")]
    signature = subprocess.run([*signer, "verify", "--print-certs", str(source)],
                               check=True, capture_output=True, text=True).stdout
    if "Signer #1 certificate SHA-256 digest: " + SIGNER_SHA256 not in signature:
        raise RuntimeError("Unexpected Samsung Camera resource signer")
    with tempfile.TemporaryDirectory(prefix="s10-camera-icon-") as temporary:
        temporary = Path(temporary)
        res = temporary / "res"
        shutil.copytree(resources / "res", res)
        # A more specific legacy day/night bitmap must not win resource selection.
        for qualifier in ("mdpi", "night-mdpi", "hdpi", "night-hdpi", "xxhdpi", "night-xxhdpi"):
            folder = res / ("mipmap-" + qualifier)
            folder.mkdir()
            shutil.copyfile(res / "mipmap/tw30_icon_camera.xml", folder / "tw30_icon_camera.xml")
        with zipfile.ZipFile(source) as archive:
            for density, background, foreground in (("mdpi", "idv", "M4B"), ("xhdpi", "UFs", "E9I"), ("xxhdpi", "6ux", "uSA")):
                folder = res / ("drawable-" + density)
                folder.mkdir()
                for name, member in (("bg", background), ("fg", foreground)):
                    data = archive.read("res/" + member + ".webp")
                    if data[:4] != b"RIFF" or data[8:12] != b"WEBP":
                        raise RuntimeError("The pinned adaptive icon image is not WebP")
                    (folder / ("s10_camera_" + name + ".webp")).write_bytes(data)
        compiled, unsigned, aligned, signed = (temporary / name for name in ("resources.zip", "unsigned.apk", "aligned.apk", "signed.apk"))
        def run(command):
            subprocess.run([str(part) for part in command], check=True, capture_output=True)
        run([tools / "aapt2", "compile", "--dir", res, "-o", compiled])
        run([tools / "aapt2", "link", "--manifest", resources / "AndroidManifest.xml",
             "-I", sdk / "platform/android-36-ext19/android.jar", "--auto-add-overlay",
             "--no-resource-deduping", "--no-resource-removal", "-o", unsigned, compiled])
        run([tools / "zipalign", "-p", "4", unsigned, aligned])
        run([*signer, "sign", "--key", checkout / "security/aosp_testkey.pk8",
             "--cert", checkout / "security/aosp_testkey.x509.pem", "--out", signed, aligned])
        run([*signer, "verify", signed])
        run([tools / "zipalign", "-c", "4", signed])
        with zipfile.ZipFile(signed) as archive:
            if any(name.endswith((".dex", ".so")) for name in archive.namelist()):
                raise RuntimeError("Camera icon overlays must contain no executable payload")
        cache.mkdir()
        shutil.copyfile(signed, output)
        (cache / "input.json").write_text(json.dumps({"inputs": inputs, "apk_sha256": digest(output),
                                                     "source_version": "15.0.02.40", "has_code": False}, indent=2) + "\n")
    return output


def configure(checkout, system, expected_camera_sha):
    camera = system / "priv-app/SamsungCamera/SamsungCamera.apk"
    directory = system / "system_ext/overlay"
    output = directory / "S10CameraIcon.apk"
    reference = directory / "S10SettingsSignature.apk"
    config = directory / "config/config.xml"
    allowlist = system / "etc/sysconfig/allowed-system-preload-apps.xml"
    if digest(camera) != expected_camera_sha or output.exists():
        raise RuntimeError("Expected the verified model Camera and an absent icon overlay")
    planned = []
    for path, entry in ((config, '    <overlay package="' + PACKAGE + '" enabled="true" mutable="false"/>\n'),
                        (allowlist, '    <allowed-system-preload package="' + PACKAGE + '"/>\n')):
        text = path.read_text()
        tree = ET.fromstring(text)
        if tree.tag != "config" or text.count("</config>") != 1 or any(node.get("package") == PACKAGE for node in tree):
            raise RuntimeError("Unexpected existing Camera icon overlay configuration")
        planned.append((path, text.replace("</config>", entry + "</config>", 1)))
    label = os.getxattr(reference, "security.selinux")
    artifact = build(checkout)
    shutil.copyfile(artifact, output)
    os.chown(output, 0, 0)
    os.chmod(output, 0o644)
    os.setxattr(output, "security.selinux", label)
    for path, text in planned:
        path.write_text(text)
    if digest(camera) != expected_camera_sha:
        raise RuntimeError("The model Camera APK changed during icon integration")
    return {"package": PACKAGE, "path": str(output.relative_to(system)), "source_version": "15.0.02.40",
            "camera_apk_unchanged": True, "has_code": False, "device_icon_display_tested": False,
            "files": {str(path.relative_to(system)): digest(path) for path in (output, config, allowlist)}}
