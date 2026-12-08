#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Keep HIDL 1.4 profile IDs compatible with the S10's legacy RIL."""
import copy
import hashlib
import io
import struct
import zipfile
import zlib

from prepare_oneui9_s10_candidate import properties
from s10_models import digest

INPUT_SHA256 = "e0532647d608d93301f6a85d9715be9ab39ce9ee6fd1e285aeeb5931aafff1b1"
DEX_SHA256 = "f9d37cbf9de128ae541094bd1d9891a671768b93733b2d675129ffa0acb575e8"
OFFSET = 1550974
BEFORE = bytes.fromhex("7120292c21000a02")
AFTER = bytes.fromhex("0112000000000000")
RELATIVE = "framework/telephony-common.jar"


def patch_dex(data):
    if hashlib.sha256(data).hexdigest() != DEX_SHA256 or data[OFFSET:OFFSET + 8] != BEFORE:
        raise RuntimeError("Unexpected pinned RIL profile conversion DEX")
    patched = bytearray(data)
    # convertToHalDataProfileWithCid14: move v2, v1; nop x3, instead of makeProfileId(profile, cid).
    patched[OFFSET:OFFSET + 8] = AFTER
    patched[12:32] = hashlib.sha1(patched[32:]).digest()
    struct.pack_into("<I", patched, 8, zlib.adler32(patched[12:]) & 0xffffffff)
    return bytes(patched)


def configure(system, vendor):
    from s10_modern_camera import replace_file
    path = system / RELATIVE
    if (properties(vendor / "build.prop").get("ro.board.platform") != ["universal9820"]
            or properties(system / "build.prop").get("ro.build.version.sdk") != ["37"]
            or path.is_symlink() or digest(path) != INPUT_SHA256):
        raise RuntimeError("Expected the reviewed SDK 37 S10 telephony input")
    buffer = io.BytesIO()
    with zipfile.ZipFile(path) as source, zipfile.ZipFile(buffer, "w") as target:
        if source.testzip() is not None:
            raise RuntimeError("Corrupt telephony input archive")
        target.comment = source.comment
        for item in source.infolist():
            data = source.read(item.filename)
            target.writestr(copy.copy(item), patch_dex(data) if item.filename == "classes.dex" else data)
    replace_file(path, buffer.getvalue(), path)
    return {"files": {RELATIVE: digest(path)}, "original_sha256": INPUT_SHA256,
            "class": "com.android.internal.telephony.RILUtils",
            "method": "convertToHalDataProfileWithCid14", "changed_instruction_bytes": 8,
            "legacy_profile_id_preserved": True, "other_dex_instructions_unchanged": True,
            "modem_vendor_and_apn_configuration_unchanged": True}
