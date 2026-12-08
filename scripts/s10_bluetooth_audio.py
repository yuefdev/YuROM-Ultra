#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Restore the migrated Samsung audio service's matching Bluetooth PCM provider."""
import hashlib
import os
import xml.etree.ElementTree as ET

from prepare_oneui9_s10_candidate import properties
from s10_models import MODELS, digest
from s10_modern_camera import replace_file

SERVICE_SHA256 = "4e5690e831fb454c7da911b12c006e79a7cc6cb9a3e8fe8971656e55fc4d8b24"
SOURCE_POLICY = "etc/a2dp_audio_policy_configuration.xml"
POLICY = "etc/s10_bluetooth_audio_policy_configuration.xml"
POLICY_INPUT_SHA256 = "e20164e2412fa4b6497a908b2304dd8fe19684925fbae38ed6461ad60f3a9ec2"
OVERLAY_INPUT_SHA256 = "bb09db8965261c6ece02e6e08e145c6ab08c91800782c1b6444dced7823acafc"
INCLUDE = b'    <xi:include href="s10_bluetooth_audio_policy_configuration.xml" />\n'
FRAGMENT = "etc/vintf/manifest/vendor.samsung.hardware.bluetooth.audio.xml"
PROVIDER = "vendor.samsung.hardware.bluetooth.audio"
FRAGMENT_BYTES = b'''<manifest version="1.0" type="device">
    <hal format="hidl">
        <name>vendor.samsung.hardware.bluetooth.audio</name>
        <transport>hwbinder</transport>
        <version>2.1</version>
        <interface>
            <name>ISehBluetoothAudioProvidersFactory</name>
            <instance>default</instance>
        </interface>
    </hal>
</manifest>
'''
# The accepted audio service is 32-bit; the 64-bit Bluetooth client embeds its HIDL proxy.
INPUTS = {
    "lib/vendor.samsung.hardware.bluetooth.audio@2.0.so": "0fac24835b28bffdd70be49fba4fc5abb5272da28d7ca18bcdef0de12921847d",
    "lib/vendor.samsung.hardware.bluetooth.audio@2.1.so": "50df21d9ae43032edd8c2cc7fd7d969c332e839210adf02cb56ba5d4f8976cdc",
    "lib/libsehbluetooth_audio_session.so": "2bd0a5a4df23623948da2282b033299d7f43bb28c3a8dcd960f9fb89e4fef182",
    "lib/hw/vendor.samsung.hardware.bluetooth.audio@2.1-impl.so": "803453b006ebe7d1c37a50f7dc13b8a19806e93f4f932a8fd4a9b1c150a6dc2e",
    "lib/hw/audio.bluetooth.default.so": "16e5b6367860b40b66482d349d45b992e9d19d8a90da7b8a0f6b24d7643e521a",
}


def configure(checkout, system, vendor):
    hardware = properties(vendor / "build.prop")
    model = hardware.get("ro.product.vendor.model", [])
    if (os.geteuid() != 0 or hardware.get("ro.board.platform") != ["universal9820"]
            or len(model) != 1 or model[0] not in MODELS
            or properties(system / "build.prop").get("ro.build.version.sdk") != ["37"]):
        raise RuntimeError("Expected the supported SDK 37 Exynos S10 Bluetooth audio target")
    for name in ("lib", "lib/hw", "etc", "etc/vintf", "etc/vintf/manifest", "etc/selinux"):
        if (vendor / name).is_symlink() or not (vendor / name).is_dir():
            raise RuntimeError("Unexpected Bluetooth audio directory: " + name)
    required = ("bin/hw/android.hardware.audio.service", "lib/hw/android.hardware.audio@6.0-impl.so",
                "etc/vintf/manifest.xml", "etc/selinux/vendor_hwservice_contexts", SOURCE_POLICY)
    for name in required:
        if (vendor / name).is_symlink() or not (vendor / name).is_file():
            raise RuntimeError("Missing regular Bluetooth audio dependency: " + name)
    if digest(vendor / required[0]) != SERVICE_SHA256:
        raise RuntimeError("Unexpected migrated Samsung audio service or ABI")
    main = ET.parse(vendor / "etc/vintf/manifest.xml").getroot()
    audio = [hal for hal in main.findall("hal") if hal.findtext("name") == "android.hardware.audio"]
    if len(audio) != 1 or [node.text for node in audio[0].findall("version")] != ["6.0"]:
        raise RuntimeError("The existing HIDL 6 audio service is required")
    context = "vendor.samsung.hardware.bluetooth.audio::ISehBluetoothAudioProvidersFactory"
    lines = (vendor / "etc/selinux/vendor_hwservice_contexts").read_text().splitlines()
    if not any(line.split() == [context, "u:object_r:hal_audio_hwservice:s0"] for line in lines):
        raise RuntimeError("The original Samsung Bluetooth audio security context is required")
    for path in (vendor / "etc/vintf/manifest.xml", *sorted((vendor / "etc/vintf/manifest").glob("*.xml"))):
        if path.is_symlink():
            raise RuntimeError("Unexpected VINTF fragment symlink")
        if path != vendor / FRAGMENT and any(hal.findtext("name") == PROVIDER for hal in ET.parse(path).getroot().findall("hal")):
            raise RuntimeError("Conflicting Samsung Bluetooth audio provider declaration")
    if digest(vendor / SOURCE_POLICY) != POLICY_INPUT_SHA256:
        raise RuntimeError("Unexpected stock A2DP PCM policy")
    policy = ET.parse(vendor / SOURCE_POLICY).getroot()
    policy.set("name", "bluetooth")
    for parent in ("mixPorts", "devicePorts", "routes"):
        group = policy.find(parent)
        for node in list(group):
            if (node.get("name") == "a2dp input" or node.get("type") == "AUDIO_DEVICE_IN_BLUETOOTH_A2DP"
                    or node.get("sink") == "a2dp input"):
                group.remove(node)
    payloads = {POLICY: ET.tostring(policy, encoding="utf-8") + b"\n", FRAGMENT: FRAGMENT_BYTES}
    overlays = {}
    for layer in ("vendor_overlay", "product/vendor_overlay"):
        for api in range(28, 35):
            name = layer + "/" + str(api) + "/etc/audio_policy_configuration_sec.xml"
            path = system / name
            if path.is_symlink() or not path.is_file():
                raise RuntimeError("Missing regular active Samsung audio overlay: " + name)
            data = path.read_bytes()
            original = data.replace(INCLUDE, b"", 1) if data.count(INCLUDE) == 1 else data
            if hashlib.sha256(original).hexdigest() != OVERLAY_INPUT_SHA256 or original.count(b"</modules>") != 1:
                raise RuntimeError("Unexpected active Samsung audio overlay: " + name)
            overlays[name] = original.replace(b"</modules>", INCLUDE + b"</modules>", 1)
    source = checkout / "platform/exynos9820/patches/vendor/vendor"
    for name, expected in INPUTS.items():
        path = source / name
        if path.is_symlink() or not path.is_file() or digest(path) != expected:
            raise RuntimeError("Missing or changed maintained Bluetooth audio input: " + name)
        payloads[name] = path.read_bytes()
    for name, payload in payloads.items():
        path = vendor / name
        if path.is_symlink() or (path.exists() and (not path.is_file() or path.read_bytes() != payload)):
            raise RuntimeError("Conflicting Bluetooth audio destination: " + name)
    for name, payload in payloads.items():
        path = vendor / name
        if not path.exists() or path.read_bytes() != payload:
            reference = path if path.exists() else vendor / ("etc/vintf/manifest.xml" if name in (FRAGMENT, POLICY)
                                                           else "lib/hw/android.hardware.audio@6.0-impl.so")
            replace_file(path, payload, reference)
    for name, payload in overlays.items():
        path = system / name
        if path.read_bytes() != payload:
            replace_file(path, payload, path)
    return {"provider": PROVIDER, "version": "2.1", "service_abi": "armeabi-v7a",
            "vendor_files": {name: digest(vendor / name) for name in payloads},
            "files": {name: digest(system / name) for name in overlays},
            "primary_audio_hci_codecs_profiles_and_offload_properties_unchanged": True,
            "policy_allow_rules_added": False, "paired_audio_or_disconnect_tested": False}
