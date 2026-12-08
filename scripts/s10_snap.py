# SPDX-License-Identifier: GPL-3.0-or-later
"""Bound absent donor SNAP AIDL discovery while retaining its real error results."""
import hashlib
import xml.etree.ElementTree as ET

from prepare_oneui9_s10_candidate import properties
from s10_models import MODELS, digest
from s10_modern_camera import replace_file

LIBRARY = 'lib64/libsnap_aidl.snap.samsung.so'
INPUT_SHA256 = '1e07f5be373b7e85e0313e8b4e49adccd3f3e56f95344d7e8c05fadc961401ad'
OUTPUT_SHA256 = '05ee0d01b391b78e79a52d3ac9ad8bde0b984a3dd859708cb26df3a7c7d879c4'


def bounded_lookup_patch(data):
    if hashlib.sha256(data).hexdigest() != INPUT_SHA256 or data[0x1d784:0x1d788] != bytes.fromhex('a50e0094'):
        raise RuntimeError('Unexpected donor SNAP library; refusing bounded lookup repair')
    # Use the existing checkService PLT; leave Open and all error branches intact.
    patched = data[:0x1d784] + bytes.fromhex('990e0094') + data[0x1d788:]
    if hashlib.sha256(patched).hexdigest() != OUTPUT_SHA256:
        raise RuntimeError('Unexpected bounded SNAP output')
    return patched, {'original_sha256': INPUT_SHA256, 'sha256': OUTPUT_SHA256,
                     'file_offset': 0x1d784, 'instruction_bytes': 4, 'changed_bytes': 1,
                     'original_errors_preserved': True, 'inference_functionality_claimed': False,
                     'policy_allow_rules_added': False}


def configure(system, vendor):
    hardware = properties(vendor / 'build.prop')
    if (hardware.get('ro.board.platform') != ['universal9820']
            or hardware.get('ro.product.vendor.model') not in [[model] for model in MODELS]
            or properties(system / 'build.prop').get('ro.build.version.sdk') != ['37']):
        raise RuntimeError('Expected the supported SDK 37 Exynos S10 SNAP target')
    manifests = [vendor / 'etc/vintf/manifest.xml', *sorted((vendor / 'etc/vintf/manifest').glob('*.xml'))]
    declarations = []
    for path in manifests:
        if path.is_symlink() or not path.is_file():
            raise RuntimeError('Missing or changed SNAP vendor manifest')
        declarations.extend(hal for hal in ET.parse(path).getroot().findall('hal')
                            if hal.findtext('name') == 'vendor.samsung.hardware.snap')
    if (len(declarations) != 1 or declarations[0].get('format') != 'hidl'
            or declarations[0].findtext('version') != '1.2'
            or declarations[0].findtext('fqname') != '@1.2::ISehSnap/default'):
        raise RuntimeError('SNAP repair requires the original HIDL 1.2 vendor without a declared AIDL service')
    target = system / LIBRARY
    if target.is_symlink() or not target.is_file():
        raise RuntimeError('Expected a regular pinned SNAP library')
    patched, record = bounded_lookup_patch(target.read_bytes())
    replace_file(target, patched, target)
    return dict(record, files={LIBRARY: digest(target)}, vendor_transport_unchanged=True)
