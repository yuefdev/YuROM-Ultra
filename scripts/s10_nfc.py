#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Use the stock S10 antenna position in both donor Settings validation paths."""
import copy
import hashlib
from pathlib import Path
import struct
import subprocess
import tempfile
import zipfile
import zlib

from build_artisan_control import retain_oem_certificate
from prepare_oneui9_s10_candidate import properties
from s10_models import MODELS, digest
from s10_modern_camera import replace_file

RELATIVE = "priv-app/SecSettings/SecSettings.apk"
DEX_SHA256 = "51c3384f47ce051259c2dcc0e461a58506cc335263fb7f2786edc33b99d93cf8"
OFFSETS = (4697570, 4714164)
INPUTS = {
    "57792a331109cc889d8d2be0caa8d0d4e40ade53fc1e0c608e96c582b0d20b35",
    "146049fa868db108399aa4aa5f7bcf4de1e4d78e11fc12857ef093e2c55c0ace",
}


def patch_dex(data):
    if (hashlib.sha256(data).hexdigest() != DEX_SHA256
            or any(data[offset:offset + 4] != bytes.fromhex("1a01f20d") for offset in OFFSETS)):
        raise RuntimeError("Unexpected pinned NFC antenna DEX")
    patched = bytearray(data)
    # const-string v1: donor product position "27" -> calibrated S10 position "1".
    for offset in OFFSETS:
        patched[offset:offset + 4] = bytes.fromhex("1a01a10d")
    patched[12:32] = hashlib.sha1(patched[32:]).digest()
    struct.pack_into("<I", patched, 8, zlib.adler32(patched[12:]) & 0xffffffff)
    return bytes(patched)


def configure(checkout, system, vendor):
    hardware = properties(vendor / "build.prop")
    target = system / RELATIVE
    if (hardware.get("ro.board.platform") != ["universal9820"]
            or hardware.get("ro.product.vendor.model") not in [[model] for model in MODELS]
            or hardware.get("ro.vendor.nfc.info.antpos") != ["1"]
            or properties(system / "build.prop").get("ro.build.version.sdk") != ["37"]
            or target.is_symlink() or digest(target) not in INPUTS):
        raise RuntimeError("Expected the pinned S10 NFC hardware and Settings input")
    original_sha256 = digest(target)
    with tempfile.TemporaryDirectory(prefix="s10-nfc-") as temporary:
        raw, aligned = Path(temporary) / "raw.apk", Path(temporary) / "aligned.apk"
        with zipfile.ZipFile(target) as source, zipfile.ZipFile(raw, "w") as packed:
            if source.testzip() is not None:
                raise RuntimeError("Corrupt NFC Settings archive")
            packed.comment = source.comment
            for info in source.infolist():
                payload = source.read(info.filename)
                packed.writestr(copy.copy(info), patch_dex(payload) if info.filename == "classes3.dex" else payload)
        subprocess.run([str(checkout / "out/host-tools/android-sdk-36/build-tools/android-16/zipalign"),
                        "-f", "-p", "4", str(raw), str(aligned)], check=True)
        retain_oem_certificate(target, aligned)
        replace_file(target, aligned.read_bytes(), target)
    return {"files": {RELATIVE: digest(target)}, "original_sha256": original_sha256,
            "stock_antenna_position": 1, "changed_string_operands": 2,
            "vendor_properties_unchanged": True, "validation_and_error_paths_retained": True,
            "device_nfc_ui_tested": False}
