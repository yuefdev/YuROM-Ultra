#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Use the same signed WebView release with both ABIs required by the S10 runtime."""
from s10_models import digest
from s10_modern_camera import replace_file

INPUT_SHA = 'f025f9fe63530cea791bbeecde3873f82877c71198f8a3c559be1198da670687'
OUTPUT_SHA = 'ea4b3bb3e38d25881582f9568b02892a443b18bd064bc4103f271bbb0eef7f5f'
SIGNER_SHA = '6faf3c4140407473400934d117815a21af1cfefc5c0bee61c858bc3d72ba6fe5'
PATH = 'product/app/WebViewGoogle64/WebViewGoogle64.apk'
OAT = {
    'oat/arm64/WebViewGoogle64.odex': '2662a1fdddb9eceab0f05929ee81b3f16ff7773ad7ee6a03a3fb243e68e859f5',
    'oat/arm64/WebViewGoogle64.vdex': 'a1f5afec5f48bb390854c936dc1ed5d188a5ef82a2e512a76f0a5c1d5b06f7c7',
}


def configure(system, apk):
    target = system / PATH
    if (apk.is_symlink() or not apk.is_file() or digest(apk) != OUTPUT_SHA
            or target.is_symlink() or not target.is_file()
            or any(parent.is_symlink() for parent in target.parents if parent.is_relative_to(system))
            or digest(target) not in (INPUT_SHA, OUTPUT_SHA)):
        raise ValueError('Pinned signed dual-ABI WebView and original destination are required')
    caches = [target.parent / name for name in OAT]
    for cache in caches:
        if (cache.is_symlink() or (cache.exists() and (not cache.is_file()
                or digest(cache) != OAT[str(cache.relative_to(target.parent))]))
                or any(parent.is_symlink() for parent in cache.parents if parent.is_relative_to(system))):
            raise ValueError('Unreviewed WebView precompiled cache')
    if digest(target) != OUTPUT_SHA:
        replace_file(target, apk.read_bytes(), target)
    for cache in caches:
        cache.unlink(missing_ok=True)
    return {'package': 'com.google.android.webview', 'version': '147.0.7727.137',
            'signer_sha256': SIGNER_SHA, 'abis': ['arm64-v8a', 'armeabi-v7a'],
            'files': {PATH: OUTPUT_SHA}, 'removed_files': [str(path.relative_to(system)) for path in caches],
            'apk_unmodified': True, 'permission_checks_changed': False, 'device_webview_tested': False}
