#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Use real TEE wrapping for exactly two consented owner PDE secrets."""
import hashlib
import struct
import xml.etree.ElementTree as ET
from s10_models import digest
from s10_modern_camera import replace_file

FEATURE = 'SEC_FLOATING_FEATURE_FRAMEWORK_SUPPORT_PERSONALIZED_DATA_CORE'

INPUT_SHA256 = '1856ffbd5dfd3922c0987fced54031e40ebad03bc84c6b0f540995946dbc7009'
OUTPUT_SHA256 = 'f4c9ee1fd0d8de0348c77e681dbafcbc02d8d8720803045c6af0c93f56b75287'
STORAGE_PATH = '/data/misc_ce/0/vold/user_keys/1b89aa98175dcb78d8c03fdda25f3b9682db9d114ff88c50bed8fdf954956bb9/secret'
KEEP_STORAGE_PATH = '/data/misc_ce/0/vold/user_keys/3b77744e68b154467252fed656476b729dd8a31f73a9bab91dc08f0912871804/secret'
# Assembled pde-storage-tee.S at 0x159700; the original function resumes at 0x5f174.
TRAMPOLINE = bytes.fromhex(
    '09004039890000372a1d41d30b040091020000140aac40a95f9901f1e1020054e9030baaec020010'
    'cd0c80d26e1540388f154038df010f6b81000054ad0500f161ffff540a000014eb0309aacc040050'
    'cd0c80d26e1540388f154038df010f6bc1000054ad0500f161ffff5420008052bf2303d5c0035fd6'
    'fd7bbda97e16fc17') + STORAGE_PATH.encode('ascii') + KEEP_STORAGE_PATH.encode('ascii')


def tee_storage_patch(data):
    if (hashlib.sha256(data).hexdigest() != INPUT_SHA256
            or data[0x5f170:0x5f174] != bytes.fromhex('fd7bbda9')
            or set(data[0x159700:0x159900]) != {0}):
        raise RuntimeError('The pinned original vold and unused executable-segment padding are required')
    patched = bytearray(data)
    struct.pack_into('<I', patched, 0x5f170, 0x14000000 + (0x159700 - 0x5f170) // 4)
    patched[0x159700:0x159700 + len(TRAMPOLINE)] = TRAMPOLINE
    # Extend the existing RX segment within its zero-filled gap; keep W^X and all other mappings.
    size = 0x159700 + len(TRAMPOLINE) - 0x48000
    struct.pack_into('<QQ', patched, 0x108, size, size)
    if hashlib.sha256(patched).hexdigest() != OUTPUT_SHA256:
        raise RuntimeError('Unexpected scoped TEE diagnostic output')
    return bytes(patched), {'original_sha256': INPUT_SHA256, 'sha256': OUTPUT_SHA256,
                           'storage_scope': [STORAGE_PATH, KEEP_STORAGE_PATH], 'security_level': 'TRUSTED_ENVIRONMENT',
                           'strongbox_isolation': False, 'other_key_types_unchanged': True,
                           'key_creation_and_errors_unchanged': True, 'selinux_rules_added': False,
                            'key_creation_or_now_brief_tested': False}


def _feature_value(text):
    try:
        nodes = ET.fromstring(text).findall(FEATURE)
    except ET.ParseError as error:
        raise RuntimeError('A complete PDE feature document is required') from error
    if (len(nodes) != 1 or nodes[0].text not in ('FALSE', 'TRUE') or text.count(f'<{FEATURE}') != 1
            or text.count(f'<{FEATURE}>{nodes[0].text}</{FEATURE}>') != 1):
        raise RuntimeError('The exact PDE feature flag is required')
    return nodes[0].text


def _record(system):
    return {'original_sha256': INPUT_SHA256, 'sha256': OUTPUT_SHA256,
            'storage_scope': [STORAGE_PATH, KEEP_STORAGE_PATH], 'security_level': 'TRUSTED_ENVIRONMENT',
            'strongbox_isolation': False, 'other_key_types_unchanged': True,
            'key_creation_and_errors_unchanged': True, 'selinux_rules_added': False,
            'files': {'bin/vold': digest(system / 'bin/vold'),
                      'etc/floating_feature.xml': digest(system / 'etc/floating_feature.xml')}}


def configure(system):
    vold, floating = system / 'bin/vold', system / 'etc/floating_feature.xml'
    if any(path.is_symlink() or not path.is_file() for path in (vold, floating)):
        raise RuntimeError('Regular native vold and feature inputs are required')
    before = floating.read_text()
    feature = _feature_value(before)
    disabled, enabled = (f'<{FEATURE}>{value}</{FEATURE}>' for value in ('FALSE', 'TRUE'))
    current = digest(vold)
    if current == INPUT_SHA256 and feature == 'FALSE':
        patched, _ = tee_storage_patch(vold.read_bytes())
        replace_file(vold, patched, vold)
        replace_file(floating, before.replace(disabled, enabled).encode(), floating)
    elif current != OUTPUT_SHA256 or feature != 'TRUE':
        raise RuntimeError('Unknown or partially composed PDE state')
    return _record(system)


def verify_configuration(system, metadata):
    configured = 's10_pde_storage' in metadata
    expected = OUTPUT_SHA256 if configured else INPUT_SHA256
    vold, floating = system / 'bin/vold', system / 'etc/floating_feature.xml'
    if any(path.is_symlink() or not path.is_file() for path in (vold, floating)):
        raise RuntimeError('Regular native vold and feature inputs are required')
    if digest(vold) != expected or metadata.get('ce_vold_sha256') != expected:
        raise RuntimeError('The exact tokenless-CE vold dependency is required')
    if _feature_value(floating.read_text()) != ('TRUE' if configured else 'FALSE'):
        raise RuntimeError('Native vold and PDE feature states must match')
    if configured and metadata['s10_pde_storage'] != _record(system):
        raise RuntimeError('The exact two-store PDE native contract is required')
