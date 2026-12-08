#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Bound S10 display boosts to stock S10 limits, retain Bluetooth bonds and map the Bixby key."""
import hashlib
from pathlib import Path
import re
import struct
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile

from s10_face_unlock import ROOT, READ_ONLY_REL, _safe, _write
from s10_audio_effects import _update_allowed_preloads_xml

BT_INPUT = 'lib64/s10-r8/libbluetooth_jni.so'
BT_OUTPUT = 'lib64/hw/s10bluetooth/libbluetooth_jni.so'
BT_SHA = '5a1ee6c38267cc26d0f3b95a84f87ddf8fc300499de6496d33314391799268cd'
PRE = bytes.fromhex('00122a0140395f01086b00020054')
POST = bytes.fromhex('00122a0140395f01086bde030014')
OVERLAY_PACKAGE = 'com.artisanrom.s10.display.safe'
OVERLAY = 'product/overlay/S10DisplaySafe/S10DisplaySafe.apk'
VENDOR_DISPLAY_RRO = 'overlay/framework-res__auto_generated_rro_vendor.apk'
DONOR_DISPLAY_RRO = 'product/overlay/framework-res__m1sxxx__auto_generated_rro_product.apk'
KEYS = 'usr/keylayout/Generic_internal.kl'
INIT = 'etc/init/s10-bluetooth-bond-retention.rc'
PIN = 'assets/s10-display-safe.sha256'
ALLOWLIST = 'etc/sysconfig/allowed-system-preload-apps.xml'

# S10 Exynos panel hardware ceiling across beyond0lte/beyond1lte/beyond2lte (BRT_SCALE=100 -> 48600).
S10_SAFE_EXTENDED_MAX = 486
S10_SAFE_HBM_LUX = 5000
S10_SAFE_MAX_NITS = 850.0
S10_EXTRA_BRIGHTNESS_FACTOR = '1.6'

VENDOR_INT_ARRAYS = (
    'config_screenBrightnessBacklight',
    'config_autoBrightnessLevels',
    'config_HysteresisBrightInputLux',
    'config_HysteresisBrightOutputLux',
    'config_HysteresisDarkInputLux',
    'config_HysteresisDarkOutputLux',
    'config_screenBrightnessRangeForClearView',
    'config_aodBrightnessValues',
)
VENDOR_FLOAT_ARRAYS = (
    'config_screenBrightnessNits',
    'config_autoBrightnessDisplayValuesNits',
)
VENDOR_INTEGERS = (
    'config_autoBrightnessHbmAmbientLux',
    'config_screenBrightnessExtendedMaximum',
    'config_screenBrightnessSettingDefault',
    'config_screenBrightnessDim',
)
VENDOR_FLOAT_DIMENS = (
    'config_screenBrightnessDimFloat',
    'config_screenBrightnessSettingDefaultFloat',
)


def patch_bluetooth(data):
    # Attribution: 3arthur6/BluetoothLibraryPatcher, hexpatch.sh API 36 Exynos
    # pattern; independently matched to this SDK 37 port's r8 library.
    # This changes the local Samsung root-status gate, not pairing encryption.
    if data.count(POST) == 1 and data.count(PRE) == 0:
        original = data.replace(POST, PRE, 1)
        if hashlib.sha256(original).hexdigest() != BT_SHA:
            raise ValueError('Unknown patched Bluetooth binary')
        return data, False
    if hashlib.sha256(data).hexdigest() != BT_SHA or data.count(PRE) != 1 or POST in data:
        raise ValueError('Unknown Bluetooth input or ambiguous patch pattern')
    if data[:6] != b'\x7fELF\x02\x01' or struct.unpack_from('<H', data, 18)[0] != 183:
        raise ValueError('AArch64 little-endian ELF required')
    location = data.index(PRE) + len(PRE) - 4
    if location != 0x7abae8 or location % 4:
        raise ValueError('Unexpected aligned Bluetooth branch location')
    phoff = struct.unpack_from('<Q', data, 32)[0]
    phsize, count = struct.unpack_from('<HH', data, 54)
    executable = []
    for index in range(count):
        kind, flags, offset, address, _, size, _, _ = struct.unpack_from('<IIQQQQQQ', data, phoff + index * phsize)
        if kind == 1 and flags & 1:
            executable.append((offset, address, size))
    segment = [(o, a, s) for o, a, s in executable if o <= location < o + s]
    if len(segment) != 1:
        raise ValueError('Patch is not in an executable ELF load segment')
    offset, address, size = segment[0]
    branch = int.from_bytes(POST[-4:], 'little')
    target = address + location - offset + ((branch & 0x3ffffff) * 4)
    if branch >> 26 != 5 or target != 0x7aca60 or not address <= target < address + size:
        raise ValueError('Unexpected Bluetooth branch target')
    return data[:location] + POST[-4:] + data[location + 4:], True


def patch_keys(text):
    matches = re.findall(r'(?m)^\s*key\s+703\s+([^\n#]+)', text)
    if len(matches) > 1 or matches and matches[0].strip() != 'ASSIST':
        raise ValueError('Conflicting Bixby key mapping')
    return text if matches else text.rstrip('\n') + '\n\n# S10 Bixby key: use the chosen digital assistant, not VOICE_ASSIST.\nkey 703   ASSIST\n'


def read_sdr_values(dump):
    match = re.search(r'array/config_sdrHdrMapSdrNits\n\s*\(\) \(array\) size=(\d+)\s*\[([^]]+)\]', dump)
    if not match:
        raise ValueError('Missing unqualified donor SDR map')
    values = [float(v.strip()) for v in match[2].split(',') if v.strip()]
    if len(values) != int(match[1]) or len(values) != 502 or any(b <= a for a, b in zip(values, values[1:])):
        raise ValueError('Unexpected SDR map size/order')
    return values


def _parse_aapt2_array(dump: str, name: str) -> list[str]:
    match = re.search(rf'array/{re.escape(name)}\n\s*\(\) \(array\) size=(\d+)\s*\[([^]]+)\]', dump)
    if not match:
        raise ValueError(f'Missing unqualified array/{name}')
    items = [v.strip() for v in match.group(2).split(',') if v.strip()]
    if len(items) != int(match.group(1)):
        raise ValueError(f'Unexpected size for array/{name}: expected {match.group(1)}, got {len(items)}')
    return items


def _parse_aapt2_string_array(dump: str, name: str) -> list[str]:
    match = re.search(rf'array/{re.escape(name)}\n\s*\(\) \(array\) size=(\d+)\s*\[([^]]+)\]', dump)
    if not match:
        raise ValueError(f'Missing unqualified string array/{name}')
    items = re.findall(r'"([^"]*)"', match.group(2))
    if len(items) != int(match.group(1)):
        raise ValueError(f'Unexpected size for string array/{name}: expected {match.group(1)}, got {len(items)}')
    return items


def _parse_aapt2_scalar(dump: str, kind: str, name: str) -> str:
    match = re.search(rf'{re.escape(kind)}/{re.escape(name)}\n\s*\(\)\s+([^\s]+)', dump)
    if not match:
        raise ValueError(f'Missing unqualified {kind}/{name}')
    return match.group(1).strip()


def read_vendor_display_profile(vendor_dump: str, donor_dump: str | None = None) -> dict:
    """Extract and safety-validate stock S10 display brightness curves from vendor RRO."""
    int_arrays = {name: [int(v) for v in _parse_aapt2_array(vendor_dump, name)] for name in VENDOR_INT_ARRAYS}
    float_arrays = {name: [float(v) for v in _parse_aapt2_array(vendor_dump, name)] for name in VENDOR_FLOAT_ARRAYS}
    integers = {name: int(_parse_aapt2_scalar(vendor_dump, 'integer', name)) for name in VENDOR_INTEGERS}
    float_dimens = {name: float(_parse_aapt2_scalar(vendor_dump, 'dimen', name)) for name in VENDOR_FLOAT_DIMENS}

    ext_max = integers['config_screenBrightnessExtendedMaximum']
    if not (255 <= ext_max <= S10_SAFE_EXTENDED_MAX):
        raise ValueError(f'Unsafe stock extended brightness max: {ext_max} (cap {S10_SAFE_EXTENDED_MAX})')
    hbm_lux = integers['config_autoBrightnessHbmAmbientLux']
    if hbm_lux < 1000:
        raise ValueError(f'Unexpected HBM ambient lux threshold: {hbm_lux}')
    backlight = int_arrays['config_screenBrightnessBacklight']
    nits = float_arrays['config_screenBrightnessNits']
    if len(backlight) != len(nits) or len(backlight) < 256:
        raise ValueError(f'Mismatched stock backlight/nits arrays: {len(backlight)} vs {len(nits)}')
    if backlight[0] != 0 or backlight[-1] != ext_max or any(b < a for a, b in zip(backlight, backlight[1:])):
        raise ValueError(f'Invalid stock backlight progression: 0..{backlight[-1]} vs {ext_max}')
    if max(nits) > S10_SAFE_MAX_NITS or max(float_arrays['config_autoBrightnessDisplayValuesNits']) > S10_SAFE_MAX_NITS:
        raise ValueError('Stock nits curve exceeds S10 panel safety cap')

    hbm_plus_capped = None
    if donor_dump and 'array/config_High_Brightness_Mode_Plus_Value' in donor_dump:
        rows = _parse_aapt2_string_array(donor_dump, 'config_High_Brightness_Mode_Plus_Value')
        capped_rows = []
        for row in rows:
            parts = []
            for tok in row.split(','):
                val = int(tok.strip())
                parts.append(str(min(val, ext_max) if val > 0 else val))
            capped_rows.append(','.join(parts))
        hbm_plus_capped = capped_rows

    return {
        'int_arrays': int_arrays,
        'float_arrays': float_arrays,
        'integers': integers,
        'float_dimens': float_dimens,
        'hbm_plus_capped': hbm_plus_capped,
        'extra_brightness_factor': S10_EXTRA_BRIGHTNESS_FACTOR,
    }


def overlay_resources(values, vendor_profile=None):
    root = ET.Element('resources')
    # SDR and HDR use identical luminance requests: no donor 5x gain/dimming.
    for name in ('config_sdrHdrMapSdrNits', 'config_sdrHdrMapHdrNits'):
        array = ET.SubElement(root, 'array', {'name': name})
        for value in values:
            ET.SubElement(array, 'item', {'type': 'float'}).text = format(value, '.9g')

    if vendor_profile is None:
        ET.SubElement(root, 'integer', {'name': 'config_autoBrightnessHbmAmbientLux'}).text = str(S10_SAFE_HBM_LUX)
        ET.SubElement(root, 'integer', {'name': 'config_screenBrightnessExtendedMaximum'}).text = str(S10_SAFE_EXTENDED_MAX)
        extra = ET.SubElement(root, 'string-array', {'name': 'config_Extra_Brightness_Display_Solution_Brightness_Value'})
        ET.SubElement(extra, 'item').text = S10_EXTRA_BRIGHTNESS_FACTOR
    else:
        for name in VENDOR_INTEGERS:
            ET.SubElement(root, 'integer', {'name': name}).text = str(vendor_profile['integers'][name])
        for name in VENDOR_FLOAT_DIMENS:
            ET.SubElement(root, 'item', {'name': name, 'format': 'float', 'type': 'dimen'}).text = format(
                vendor_profile['float_dimens'][name], '.9g'
            )
        for name in VENDOR_INT_ARRAYS:
            arr = ET.SubElement(root, 'integer-array', {'name': name})
            for value in vendor_profile['int_arrays'][name]:
                ET.SubElement(arr, 'item').text = str(value)
        for name in VENDOR_FLOAT_ARRAYS:
            arr = ET.SubElement(root, 'array', {'name': name})
            for value in vendor_profile['float_arrays'][name]:
                ET.SubElement(arr, 'item', {'type': 'float'}).text = format(value, '.9g')
        extra = ET.SubElement(root, 'string-array', {'name': 'config_Extra_Brightness_Display_Solution_Brightness_Value'})
        ET.SubElement(extra, 'item').text = str(vendor_profile['extra_brightness_factor'])
        if vendor_profile.get('hbm_plus_capped'):
            hbm_plus = ET.SubElement(root, 'string-array', {'name': 'config_High_Brightness_Mode_Plus_Value'})
            for row in vendor_profile['hbm_plus_capped']:
                ET.SubElement(hbm_plus, 'item').text = row

    ET.indent(root)
    return ET.tostring(root, encoding='unicode') + '\n'


def configure(checkout, system, vendor):
    checkout, system, vendor = map(Path, (checkout, system, vendor))
    if any(system.resolve().is_relative_to(p.resolve()) for p in (ROOT / READ_ONLY_REL, checkout / READ_ONLY_REL)):
        raise ValueError('The r36 reference is read-only')
    props = (vendor / 'build.prop').read_text()
    if not re.search(r'(?m)^ro.product.vendor.model=SM-G97[035]F$', props) or 'ro.board.platform=universal9820' not in props:
        raise ValueError('Supported Exynos S10 hardware required')
    for rel in (BT_OUTPUT, OVERLAY, KEYS, INIT, ALLOWLIST):
        _safe(system / rel, system)
    key_payload = patch_keys((system / KEYS).read_text()).encode()
    allowed = _update_allowed_preloads_xml((system / ALLOWLIST).read_text(), OVERLAY_PACKAGE).encode()
    source = vendor / BT_INPUT
    patched, _ = patch_bluetooth(source.read_bytes())
    bind = (
        "# Bond-retention patch is isolated; vendor and unrelated APEX files stay unchanged.\n"
        "on zygote-start\n"
        f"    mount none /system/{BT_OUTPUT} /apex/com.android.bt/lib64/libbluetooth_jni.so bind\n"
    )
    tools = checkout / 'out/host-tools/android-sdk-36/build-tools/android-16'
    donor = system / DONOR_DISPLAY_RRO
    vendor_rro = vendor / VENDOR_DISPLAY_RRO
    if not donor.is_file() or donor.is_symlink():
        raise ValueError(f'Missing donor display RRO: {donor}')
    if not vendor_rro.is_file() or vendor_rro.is_symlink():
        raise ValueError(f'Missing stock vendor display RRO: {vendor_rro}')
    dump = subprocess.check_output([str(tools / 'aapt2'), 'dump', 'resources', str(donor)], text=True)
    vendor_dump = subprocess.check_output([str(tools / 'aapt2'), 'dump', 'resources', str(vendor_rro)], text=True)
    values = read_sdr_values(dump)
    vendor_profile = read_vendor_display_profile(vendor_dump, dump)
    xml = overlay_resources(values, vendor_profile)
    manifest = f'''<manifest xmlns:android="http://schemas.android.com/apk/res/android" package="{OVERLAY_PACKAGE}" android:versionCode="2" android:versionName="2.0">
    <uses-sdk android:minSdkVersion="31" android:targetSdkVersion="37" />
    <overlay android:targetPackage="android" android:isStatic="true" android:priority="999" />
    <application android:hasCode="false" />
</manifest>'''
    fingerprint = hashlib.sha256((xml + manifest).encode()).hexdigest()
    changed = []
    ready = False
    if (system / OVERLAY).exists():
        with zipfile.ZipFile(system / OVERLAY) as z:
            if PIN not in z.namelist():
                raise ValueError('Unexpected existing S10 display overlay')
            ready = z.read(PIN).decode() == fingerprint
    if not ready:
        with tempfile.TemporaryDirectory(prefix='s10-display-safe-') as td:
            work = Path(td)
            (work / 'res/values').mkdir(parents=True)
            (work / 'assets').mkdir()
            (work / 'res/values/config.xml').write_text(xml)
            (work / 'AndroidManifest.xml').write_text(manifest)
            (work / 'assets/s10-display-safe.sha256').write_text(fingerprint)
            subprocess.run([str(tools / 'aapt2'), 'compile', '--dir', str(work / 'res'), '-o', str(work / 'compiled.zip')], check=True)
            subprocess.run([
                str(tools / 'aapt2'), 'link', '-o', str(work / 'raw.apk'),
                '--manifest', str(work / 'AndroidManifest.xml'),
                '-I', str(system / 'framework/framework-res.apk'),
                '-A', str(work / 'assets'), '--auto-add-overlay', str(work / 'compiled.zip'),
            ], check=True)
            subprocess.run([str(tools / 'zipalign'), '-f', '-p', '4', str(work / 'raw.apk'), str(work / 'aligned.apk')], check=True)
            subprocess.run([
                str(tools / 'apksigner'), 'sign',
                '--key', str(checkout / 'security/aosp_platform.pk8'),
                '--cert', str(checkout / 'security/aosp_platform.x509.pem'),
                '--v4-signing-enabled', 'false', str(work / 'aligned.apk'),
            ], check=True)
            subprocess.run([str(tools / 'apksigner'), 'verify', str(work / 'aligned.apk')], check=True)
            _write(system / OVERLAY, (work / 'aligned.apk').read_bytes(), system, donor)
            changed.append(OVERLAY)
    for rel, payload, reference in (
        (BT_OUTPUT, patched, system / 'lib64/libFaceService.so'),
        (INIT, bind.encode(), system / 'etc/init/artisan-control.rc'),
        (KEYS, key_payload, system / KEYS),
        (ALLOWLIST, allowed, system / ALLOWLIST),
    ):
        if _write(system / rel, payload, system, reference):
            changed.append(rel)
    return {
        'schema': 2,
        'changed_files': changed,
        'files': {r: hashlib.sha256((system / r).read_bytes()).hexdigest() for r in (BT_OUTPUT, OVERLAY, KEYS, INIT, ALLOWLIST)},
        'bluetooth_original_sha256': BT_SHA,
        'bluetooth_branch_offset': 0x7abae8,
        'bluetooth_patch_credit': '3arthur6/BluetoothLibraryPatcher hexpatch.sh API 36',
        'hdr_sdr_ratio': 1,
        'sdr_map_values': len(values),
        'sunlight_hbm_threshold_lux': vendor_profile['integers']['config_autoBrightnessHbmAmbientLux'],
        'brightness_extended_maximum': vendor_profile['integers']['config_screenBrightnessExtendedMaximum'],
        'extra_brightness_factor': vendor_profile['extra_brightness_factor'],
        'backlight_curve_entries': len(vendor_profile['int_arrays']['config_screenBrightnessBacklight']),
        'bixby_scan_code': 703,
        'bixby_android_key': 'ASSIST',
        'vendor_written': False,
        'oc_default_changed': False,
        'device_runtime_verified': False,
    }


if __name__ == '__main__':
    import argparse
    import json
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--checkout', type=Path, default=ROOT)
    parser.add_argument('--candidate', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(configure(args.checkout, args.candidate / 'tree/system', args.candidate / 'vendor'), indent=2))
