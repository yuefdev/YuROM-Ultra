#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Build a full-image, model-checked S10 TWRP test ZIP with stock-sized images."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import zipfile
from s10_models import MODELS, layout_for, render_installer
from s10_boot_performance import boot_sha_for
from s10_upgrade_sources import resolve_sources, source_contract
from s10_pde_storage import verify_configuration as verify_pde_storage
from prepare_oneui9_s10_candidate import INIT_ENFORCING_SHA256

ROOT = Path(__file__).resolve().parents[1]
CHUNK = 1024 ** 3
ORDER = ('vbmeta', 'system', 'vendor', 'dtb', 'dtbo', 'boot')


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def write_image_chunks(archive, name, path, expected_sha256):
    """Stream each installer chunk without holding a GiB-sized compressor input."""
    chunks = []
    size = path.stat().st_size
    image_checksum = hashlib.sha256()
    with path.open('rb') as stream:
        for index, offset in enumerate(range(0, size, CHUNK)):
            length = min(CHUNK, size - offset)
            remaining = length
            checksum = hashlib.sha256()
            entry = f'images/{name}/{index:04d}.part'
            with archive.open(entry, 'w') as output:
                while remaining:
                    data = stream.read(min(1024 ** 2, remaining))
                    if not data:
                        raise RuntimeError('Image was truncated while packaging: ' + name)
                    output.write(data)
                    checksum.update(data)
                    image_checksum.update(data)
                    remaining -= len(data)
            chunks.append(f'{name}\t{offset // (1024 ** 2)}\t{length}\t{checksum.hexdigest()}\t{entry}\n')
        if stream.read(1) or image_checksum.hexdigest() != expected_sha256:
            raise RuntimeError('Image changed while packaging: ' + name)
    return chunks


def _has_forbidden_adb_files(candidate: Path) -> list[str]:
    """Detect any test-PC ADB enrolment keys or init hooks in system/vendor trees."""
    hits = []
    for rel in ('tree/adb_keys', 'tree/system/etc/security/adb_keys'):
        if (candidate / rel).exists() or (candidate / rel).is_symlink():
            hits.append(rel)
    vendor_dir = candidate / 'vendor'
    if vendor_dir.is_dir():
        for sub in ('etc', 'etc/init'):
            sd = vendor_dir / sub
            if sd.is_dir():
                for child in sorted(sd.iterdir()):
                    low = child.name.lower()
                    if 'adbkey' in low or 'pc-adbkey' in low:
                        hits.append(str(child.relative_to(candidate)))
    return hits


def build(candidate, kernel, boot, avb, output, version, records, unified=False,
          upgrade_sources=('v35-beta',), include_allowed_boots=False):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,47}', version):
        raise ValueError('Invalid ROM version')
    if output.exists() or not output.parent.is_dir():
        raise ValueError('Use a new ZIP in an existing output directory')
    if not records.is_dir() or records.resolve().is_relative_to(ROOT):
        raise ValueError('Use an existing external records directory')
    source = json.loads((candidate / 'input.json').read_text())
    model = source.get('model')
    if model not in MODELS:
        raise ValueError('An explicitly registered Exynos S10 model is required')
    init = candidate / 'tree/system/bin/init'
    if (init.is_symlink() or not init.is_file() or digest(init) != INIT_ENFORCING_SHA256
            or source.get('init_enforcement_restoration', {}).get('sha256') != INIT_ENFORCING_SHA256):
        raise ValueError('The verified Enforcing init repair is required before packaging')
    profile = MODELS[model]
    layout = layout_for(model)
    packed = json.loads((candidate / 'images.json').read_text())
    kernels = json.loads((kernel / 'input.json').read_text())
    bootstrap = json.loads((avb / 'input.json').read_text())
    forbidden_adb = _has_forbidden_adb_files(candidate)
    if (source.get('donor_build') != 'S942BXXU4ZZH6'
            or source.get('stock_build') != profile['build'] or source.get('repartition') is not False
            or source.get('local_adb_enrolment') or forbidden_adb):
        raise ValueError(
            'Expected a sanitised, original-layout candidate with matching model stock firmware'
            + (f' (forbidden ADB files: {", ".join(forbidden_adb)})' if forbidden_adb else '')
        )
    if any(record.get('model') != model and (unified or model != 'SM-G973F' or 'model' in record)
           for record in (kernels, source.get('kernel', {}), packed)):
        raise ValueError('Kernel, images and candidate must belong to the same model')
    if (source.get('artisan_control', {}).get('surface') != 'native-settings-fragment'
            or not source.get('s10_hdmi_audio_compatibility')
            or not source.get('s10_native_zygote_compatibility')
            or not source.get('s10_legacy_scheduler_compatibility')
            or not source.get('s10_boot_performance')):
        raise ValueError('The current native Settings, CE, HDMI and scheduler integrations are required')
    bundle = source['artisan_control']
    verify_pde_storage(candidate / 'tree/system', source)
    if (bootstrap.get('model') != model or bootstrap.get('flags') != 3
            or bootstrap.get('algorithm') != 'NONE' or not bootstrap.get('stock_descriptors_retained')):
        raise ValueError('The verified model-specific disabled-AVB metadata is required')
    if kernels.get('magisk'):
        rooted_sha = boot_sha_for(model, kernels)
        if source['s10_boot_performance']['kernel_sha256'] != rooted_sha or source.get('kernel', {}).get('magisk') != kernels['magisk']:
            raise ValueError('The candidate must carry the same verified Magisk boot and vendor performance profile')
    if digest(boot) != source['s10_boot_performance']['kernel_sha256']:
        raise ValueError('Boot image does not match the maintained performance profile')
    if packed['images']['system.img'].get('s10_pde_storage') != source.get('s10_pde_storage'):
        raise ValueError('The packed PDE state must match the verified candidate')
    images = {'system': candidate / 'system.img', 'vendor': candidate / 'vendor.img',
              'boot': boot, 'dtb': kernel / 'dtb.img', 'dtbo': kernel / 'dtbo.img', 'vbmeta': avb / 'vbmeta.img'}
    inventory = {}
    magic = {'system': (1024, b'\xe2\xe1\xf5\xe0'), 'vendor': (1080, b'\x53\xef'),
             'boot': (0, b'ANDROID!'), 'dtb': (0, b'\xd7\xb7\xab\x1e'),
             'dtbo': (0, b'\xd7\xb7\xab\x1e'), 'vbmeta': (0, b'AVB0')}
    for name, path in images.items():
        expected = (packed['images'][name + '.img'] if name in ('system', 'vendor')
                    else bootstrap['images']['vbmeta.img'] if name == 'vbmeta'
                    else kernels['images'][name + '.img'] if name in ('dtb', 'dtbo')
                    else {'size': layout['partitions']['boot']['bytes'], 'sha256': source['s10_boot_performance']['kernel_sha256']})
        size = path.stat().st_size
        checksum = digest(path)
        if size != expected['size'] or checksum != expected['sha256'] or size > layout['partitions'][name]['bytes']:
            raise ValueError('Image size or checksum mismatch: ' + name)
        offset, signature = magic[name]
        with path.open('rb') as stream:
            stream.seek(offset)
            if stream.read(len(signature)) != signature:
                raise ValueError('Unexpected image format: ' + name)
        inventory[name] = {'bytes': size, 'sha256': checksum,
                           'partition_sectors': layout['partitions'][name]['bytes'] // 512}
    vbmeta = images['vbmeta'].read_bytes()
    if struct.unpack_from('>I', vbmeta, 120)[0] != 3:
        raise ValueError('AVB disable flags are absent')
    chunks, partitions = [], []
    for name in ORDER:
        spec = inventory[name]
        partitions.append(f"{name}\t{spec['bytes']}\t{spec['partition_sectors']}\n")
    manifest = {'schema': 1, 'rom': 'YuROM Ultra', 'version': version, 'model': model,
                'recovery_devices': [profile['device'].removesuffix('lte'), profile['device']], 'donor_build': source['donor_build'],
                'stock_vendor_build': source['stock_build'], 'clean_install_required': not unified,
                'automatic_data_format': False, 'repartition': False, 'images': inventory,
                'larger_system_vendor_supported': True,
                'artisan_outputs': bundle['outputs'], 'zip_install_on_device_verified': False,
                'selinux_enforcing_validated': False, 'physical_model_acceptance': 'pending',
                'adaptive_performance_control': source.get('adaptive_performance_control', {})}
    resolved_sources = ()
    if unified:
        resolved_sources = resolve_sources(upgrade_sources)
        upgrade_contract = source_contract(model, sources=resolved_sources, include_allowed_boots=include_allowed_boots)
        upgrade_meta = {
            'installation_modes': ['clean', 'verified-upgrade'],
            'upgrade_sources': list(resolved_sources),
            'upgrade_source_contract_sha256': hashlib.sha256(upgrade_contract).hexdigest(),
        }
        if len(resolved_sources) == 1:
            upgrade_meta['upgrade_source'] = resolved_sources[0]
        if include_allowed_boots:
            upgrade_meta['upgrade_include_allowed_boots'] = True
        manifest.update(upgrade_meta)
    if kernels.get('magisk'):
        manifest['magisk'] = kernels['magisk']
    temporary = output.with_name(output.name + '.partial')
    if temporary.exists():
        raise ValueError('A previous partial ZIP must be investigated first')
    with zipfile.ZipFile(temporary, 'x', compression=zipfile.ZIP_DEFLATED, compresslevel=4, allowZip64=True) as archive:
        info = zipfile.ZipInfo('META-INF/com/google/android/update-binary', (2026, 1, 1, 0, 0, 0))
        info.create_system = 3
        info.external_attr = 0o100755 << 16
        archive.writestr(info, render_installer(model, unified=unified).encode())
        archive.writestr('META-INF/com/google/android/updater-script', '# Installation is implemented by update-binary.\n')
        for name in ORDER:
            chunks.extend(write_image_chunks(archive, name, images[name], inventory[name]['sha256']))
        archive.writestr('artisan/partitions.tsv', ''.join(partitions))
        archive.writestr('artisan/chunks.tsv', ''.join(chunks))
        if unified:
            archive.writestr('artisan/upgrade-sources.tsv', upgrade_contract)
        archive.writestr('artisan/manifest.json', json.dumps(manifest, indent=2) + '\n')
        instructions = (ROOT / 'target/beyond1lte/oneui9/installer' / ('INSTALL-unified.md' if unified else 'INSTALL.md')).read_text()
        if unified and resolved_sources != ('v35-beta',):
            instructions = instructions.replace('v35-beta', ', '.join(resolved_sources))
        if model != 'SM-G973F':
            instructions = instructions.replace('G973F', model.removeprefix('SM-')).replace('beyond1lte', profile['device']).replace('beyond1', profile['device'].removesuffix('lte')).replace('HWC1', 'HWC2')
        archive.writestr('INSTALL.md', instructions.encode())
    # Read and hash the entire archive, not merely its central directory/CRC.
    with zipfile.ZipFile(temporary) as archive:
        for line in chunks:
            name, offset, size, expected, entry = line.split()
            with archive.open(entry) as stream:
                if hashlib.file_digest(stream, 'sha256').hexdigest() != expected:
                    raise RuntimeError('Packed payload checksum mismatch: ' + entry)
        assert len(archive.namelist()) == len(set(archive.namelist()))
    os.rename(temporary, output)
    checksum = digest(output)
    output.with_suffix(output.suffix + '.sha256').write_text(checksum + '  ' + output.name + '\n')
    report = dict(manifest, zip_file=output.name, zip_bytes=output.stat().st_size, zip_sha256=checksum,
                  packed_image_chunks_verified=len(chunks))
    (records / 'package.json').write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps({'zip': str(output), 'bytes': output.stat().st_size, 'sha256': checksum,
                      'model': model, 'chunks_verified': len(chunks)}, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for argument in ('candidate', 'kernel', 'boot', 'avb', 'output', 'records'):
        parser.add_argument('--' + argument, type=Path, required=True)
    parser.add_argument('--version', required=True)
    parser.add_argument('--unified', action='store_true', help='Support clean installation and verified no-format-data upgrades')
    parser.add_argument('--upgrade-sources', default='v35-beta',
                        help='Comma-separated upgrade source IDs or "all" (default: v35-beta)')
    parser.add_argument('--include-allowed-boots', action='store_true',
                        help='Include verified Magisk/KernelSU boot hashes per upgrade source')
    args = parser.parse_args()
    build(args.candidate, args.kernel, args.boot, args.avb, args.output, args.version, args.records,
          unified=args.unified, upgrade_sources=args.upgrade_sources,
          include_allowed_boots=args.include_allowed_boots)
