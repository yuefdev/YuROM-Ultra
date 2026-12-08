#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Match Settings' inlined donor refresh-rate values to the original 60 Hz S10 panels."""
import copy
import hashlib
from pathlib import Path
import struct
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile
import zlib

from build_artisan_control import retain_oem_certificate
from prepare_oneui9_s10_candidate import properties
from s10_models import MODELS, digest
from s10_modern_camera import replace_file

RELATIVE = 'priv-app/SecSettings/SecSettings.apk'
DEX_SHA256 = '070ccb838d9f5736f60894b933a82ae9f5e04d3864306cdc4d6c1c8908e4147a'
CHANGES = ((4002154, '1a01220e', '1a01690d'), (4007458, '1a02a30d', '1a02800e'))


def patch_dex(data):
    if (hashlib.sha256(data).hexdigest() != DEX_SHA256
            or any(data[offset:offset + 4] != bytes.fromhex(before) for offset, before, after in CHANGES)):
        raise RuntimeError('Unexpected pinned S10 refresh-rate DEX')
    patched = bytearray(data)
    # Change the two operands in SecDisplayUtils, preserving its callers and branches.
    for offset, before, after in CHANGES:
        patched[offset:offset + 4] = bytes.fromhex(after)
    patched[12:32] = hashlib.sha1(patched[32:]).digest()
    struct.pack_into('<I', patched, 8, zlib.adler32(patched[12:]) & 0xffffffff)
    return bytes(patched)


def configure(checkout, system, vendor):
    hardware = properties(vendor / 'build.prop')
    features = ET.parse(system / 'etc/floating_feature.xml').getroot()
    target = system / RELATIVE
    if (hardware.get('ro.board.platform') != ['universal9820']
            or hardware.get('ro.product.vendor.model') not in [[model] for model in MODELS]
            or properties(system / 'build.prop').get('ro.build.version.sdk') != ['37']
            or [node.text for node in features.findall('SEC_FLOATING_FEATURE_LCD_CONFIG_HFR_MODE')] != ['0']
            or [node.text for node in features.findall('SEC_FLOATING_FEATURE_LCD_CONFIG_HFR_DEFAULT_REFRESH_RATE')] != ['60']
            or target.is_symlink()):
        raise RuntimeError('Expected the original 60 Hz SDK 37 S10 display contract')
    original_sha256 = digest(target)
    with tempfile.TemporaryDirectory(prefix='s10-hfr-') as temporary:
        raw, aligned = Path(temporary) / 'raw.apk', Path(temporary) / 'aligned.apk'
        with zipfile.ZipFile(target) as source, zipfile.ZipFile(raw, 'w') as packed:
            if source.testzip() is not None or source.namelist().count('classes3.dex') != 1:
                raise RuntimeError('Unexpected Settings refresh-rate archive')
            packed.comment = source.comment
            for info in source.infolist():
                payload = source.read(info.filename)
                packed.writestr(copy.copy(info), patch_dex(payload) if info.filename == 'classes3.dex' else payload)
        subprocess.run([str(checkout / 'out/host-tools/android-sdk-36/build-tools/android-16/zipalign'),
                        '-f', '-p', '4', str(raw), str(aligned)], check=True)
        retain_oem_certificate(target, aligned)
        replace_file(target, aligned.read_bytes(), target)
    return {'files': {RELATIVE: digest(target)}, 'original_sha256': original_sha256,
            'inlined_main_display_hfr_mode': 0, 'inlined_main_display_refresh_rates': [60],
            'nfc_antenna_validation_retained': True, 'unrelated_settings_code_unchanged': True,
            'device_display_ui_tested': False}
