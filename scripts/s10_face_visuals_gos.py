#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Restore model-stock punch-hole animation and an explicit CSC country code."""
import copy
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile

from build_artisan_control import retain_oem_certificate
from s10_face_unlock import ENROL_UI_REL, _safe, _write, READ_ONLY_REL, ROOT

FEATURE = 'SEC_FLOATING_FEATURE_LOCKSCREEN_CONFIG_PUNCHHOLE_VI'
SYSTEMUI = 'system_ext/priv-app/SystemUI/SystemUI.apk'
FEATURES = 'etc/floating_feature.xml'
COUNTRY = 'ro.csc.countryiso_code'


def patch_feature(text, stock):
    root = ET.fromstring(stock)
    values = root.findall(FEATURE)
    if len(values) != 1 or not values[0].text:
        raise ValueError('Expected exactly one stock punch-hole feature')
    value = values[0].text.strip()
    if not re.fullmatch(r'face,pos:0\.\d+:0\.\d+,size:0\.\d+:0\.\d+,type:[a-z0-9-]+', value):
        raise ValueError('Unsupported stock punch-hole geometry')
    ET.fromstring(text)
    result, count = re.subn(r'(<'+FEATURE+r'>)[^<]*(</'+FEATURE+r'>)',
                            lambda m: m[1] + value + m[2], text)
    if count != 1:
        raise ValueError('Expected exactly one target punch-hole feature')
    return result, value


def patch_country(text, country):
    if not re.fullmatch(r'[A-Z]{2}', country):
        raise ValueError('An explicit uppercase ISO country code is required')
    pattern = r'(?m)^' + re.escape(COUNTRY) + r'=([^\r\n]*)$'
    matches = re.findall(pattern, text)
    if len(matches) > 1 or matches and matches[0] not in ('', country):
        raise ValueError('Conflicting CSC country code; do not change an existing region')
    if matches:
        return re.sub(pattern, COUNTRY + '=' + country, text)
    return text.rstrip('\n') + '\n\n# Explicit CSC country for regional Samsung services.\n' + COUNTRY + '=' + country + '\n'


def animation_assets(stock_apk, value):
    kind = value.rsplit('type:', 1)[1]
    result = {}
    with zipfile.ZipFile(stock_apk) as archive:
        for suffix in ('', '_whitebg'):
            name = f'assets/punch_hole_ic_{kind}{suffix}.json'
            data = archive.read(name)
            animation = json.loads(data)
            if animation.get('w', 0) <= 0 or animation.get('h', 0) <= 0 or not animation.get('layers'):
                raise ValueError('Invalid stock animation: ' + name)
            result[name] = data
    return result


def _install_animations(checkout, system, apk, assets):
    _safe(apk, system)
    with zipfile.ZipFile(apk) as archive:
        needs_assets = any(n not in archive.namelist() or archive.read(n) != data for n, data in assets.items())
    if needs_assets:
        with tempfile.TemporaryDirectory(prefix='s10-face-visuals-') as td:
            raw, aligned = Path(td) / 'raw.apk', Path(td) / 'aligned.apk'
            with zipfile.ZipFile(apk) as source, zipfile.ZipFile(raw, 'w') as target:
                target.comment = source.comment
                for info in source.infolist():
                    target.writestr(copy.copy(info), assets.get(info.filename, source.read(info.filename)))
                for name, data in assets.items():
                    if name not in source.namelist():
                        target.writestr(name, data, compress_type=zipfile.ZIP_DEFLATED)
            align = checkout / 'out/host-tools/android-sdk-36/build-tools/android-16/zipalign'
            subprocess.run([str(align), '-f', '-p', '4', str(raw), str(aligned)], check=True)
            # Follow the existing OEM system-APK packaging policy, without
            # changing signing checks, certificate identity or executable code.
            retain_oem_certificate(apk, aligned)
            subprocess.run([str(align), '-c', '-p', '4', str(aligned)], check=True)
            with zipfile.ZipFile(apk) as before, zipfile.ZipFile(aligned) as after:
                assert set(after.namelist()) == set(before.namelist()) | set(assets)
                for name in before.namelist():
                    if name not in assets:
                        assert before.read(name) == after.read(name), name
                for name, data in assets.items():
                    assert after.read(name) == data
            return _write(apk, aligned.read_bytes(), system)
    return False


def configure_enrollment_assets(checkout, system):
    """Keep the enrollment animation in sync with the model's SystemUI."""
    checkout, system = Path(checkout), Path(system)
    for protected in (checkout / READ_ONLY_REL, ROOT / READ_ONLY_REL):
        if system.resolve().is_relative_to(protected.resolve()):
            raise ValueError('The r36 reference is read-only')
    current = (system / FEATURES).read_text()
    _, value = patch_feature(current, current)
    assets = animation_assets(system / SYSTEMUI, value)
    return _install_animations(checkout, system, system / ENROL_UI_REL, assets)


def configure(checkout, system, stock_features, stock_apk, country):
    checkout, system = Path(checkout), Path(system)
    for protected in (checkout / READ_ONLY_REL, ROOT / READ_ONLY_REL):
        if system.resolve().is_relative_to(protected.resolve()):
            raise ValueError('The r36 reference is read-only')
    for rel in (SYSTEMUI, ENROL_UI_REL, FEATURES, 'build.prop'):
        _safe(system / rel, system)
    feature_text, value = patch_feature((system / FEATURES).read_text(), Path(stock_features).read_text())
    prop_text = patch_country((system / 'build.prop').read_text(), country)
    for rel in ('product/etc/build.prop', 'system_ext/etc/build.prop'):
        path = system / rel
        if path.exists():
            existing = re.findall(r'(?m)^' + re.escape(COUNTRY) + r'=(.*)$', path.read_text())
            if any(v != country for v in existing):
                raise ValueError('Conflicting partition country code: ' + rel)
    assets = animation_assets(stock_apk, value)
    changed = [SYSTEMUI] if _install_animations(checkout, system, system / SYSTEMUI, assets) else []
    if _install_animations(checkout, system, system / ENROL_UI_REL, assets):
        changed.append(ENROL_UI_REL)
    for rel, text in ((FEATURES, feature_text), ('build.prop', prop_text)):
        if _write(system / rel, text.encode(), system):
            changed.append(rel)
    return {'schema':1, 'changed_files':changed, 'punch_hole':value, 'country_iso':country,
            'stock_assets':{n:hashlib.sha256(d).hexdigest() for n,d in assets.items()},
            'files':{rel:hashlib.sha256((system / rel).read_bytes()).hexdigest() for rel in (SYSTEMUI, ENROL_UI_REL, FEATURES, 'build.prop')},
            'systemui_code_unchanged':True, 'camera_privacy_indicator_preserved':True,
            'gos_apk_unchanged':True, 'device_runtime_verified':False}
