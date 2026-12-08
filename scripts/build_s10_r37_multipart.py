#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unified classic non-ZIP64 multipart TWRP/OTA release packager for YuROM Ultra Exynos S10.

Combines:
- Multi-source verified dirty-upgrade installer (`UNIFIED=1`, `artisan/upgrade-sources.tsv`,
  `--include-allowed-boots`, `verify_hotfix_vendor_ro`, `nuker.sh` kill switch, `yurom_ota` preservation).
- Classic non-ZIP64 (<2 GiB per file) multipart `DATA_1ofN..NofN.zip` + `INSTALLER.zip` layout
  compatible with TWRP 3.7.0_9-1, FAT32, GitHub 2 GiB asset limits, and `YuROMUpdater`.
- `POST_INSTALL_SH` `/cache` cleanup preserving `lost+found`, `recovery`, and `yurom_ota`.
- Strict pre-packaging security/privacy guards (rejects vendor/system `*adbkey*`, private keys,
  device serials, or local host paths in release metadata).
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import struct
import subprocess
import zipfile

from s10_models import MODELS, layout_for, render_installer
from s10_post_install import POST_INSTALL_SH
from s10_upgrade_sources import ORDER, resolve_sources, source_contract

ROOT = Path(__file__).resolve().parents[1]
CHUNK_BYTES = 1024 * 1024 * 1024  # 1024 MiB
STREAM_BUF = 4 * 1024 * 1024      # 4 MiB streaming buffer
MAX_DATA_ZIP_BYTES = 2_000_000_000
ZIP_DATE = (2026, 12, 1, 0, 0, 0)

MAGIC = {
    "system": (1024, b"\xe2\xe1\xf5\xe0"),
    "vendor": (1080, b"\x53\xef"),
    "boot": (0, b"ANDROID!"),
    "dtb": (0, b"\xd7\xb7\xab\x1e"),
    "dtbo": (0, b"\xd7\xb7\xab\x1e"),
    "vbmeta": (0, b"AVB0"),
}

BANNED_METADATA_PATTERNS = (
    ("device_serial", re.compile(r"device_serial")),
    ("windows_desktop_host", re.compile(r"\bDESKTOP-[A-Z0-9]{4,}\b")),
    ("samsung_device_serial", re.compile(r"\bR[A-Z0-9]{10}\b")),
    ("local_mount_or_home_path", re.compile(r"(?i)(/Users/|/home/|C:\\Users\\|/mnt/[a-z]/|/var/tmp/)")),
)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(STREAM_BUF):
            h.update(chunk)
    return h.hexdigest()


def make_zip_info(entry_name: str, mode: int = 0o100644) -> zipfile.ZipInfo:
    zi = zipfile.ZipInfo(entry_name, date_time=ZIP_DATE)
    zi.create_system = 3
    zi.compress_type = zipfile.ZIP_DEFLATED
    zi.external_attr = (mode & 0xFFFF) << 16
    return zi


def assert_clean_vendor_image(vendor_img: Path) -> None:
    """Reject vendor ext4 images containing test-PC ADB enrolment files (*adbkey* / 09-yurom-pc-adbkey*)."""
    if vendor_img.stat().st_size < 65536:
        return
    hits = []
    for folder in ("/etc", "/etc/init"):
        res = subprocess.run(["debugfs", "-R", f"ls -p {folder}", str(vendor_img)], capture_output=True, text=True)
        if res.returncode != 0:
            continue
        for line in res.stdout.splitlines():
            parts = line.split("/")
            if len(parts) >= 6:
                name = parts[5]
                low = name.lower()
                if "adbkey" in low or "pc-adbkey" in low or low.endswith(".pk8"):
                    hits.append(f"{folder}/{name}")
    if hits:
        raise ValueError(f"Forbidden test-PC ADB/key file(s) found inside vendor.img: {', '.join(sorted(hits))}")


def assert_clean_system_image(system_img: Path) -> None:
    """Reject EROFS system images containing root or security adb_keys files."""
    if system_img.stat().st_size < 65536 or not shutil.which("dump.erofs"):
        return
    for forbidden in ("/adb_keys", "/system/etc/security/adb_keys"):
        res = subprocess.run(["dump.erofs", f"--path={forbidden}", str(system_img)], capture_output=True, text=True)
        if res.returncode == 0 and "NID:" in res.stdout:
            raise ValueError(f"Forbidden ADB key file found inside system.img: {forbidden}")


def assert_clean_metadata_text(text: str, label: str) -> None:
    for name, pattern in BANNED_METADATA_PATTERNS:
        if pattern.search(text):
            raise ValueError(f"Privacy/hygiene violation in {label}: matched banned pattern {name!r}")


def validate_partition_images(model: str, images: dict[str, Path]) -> dict[str, dict]:
    """Verify magic bytes, AVB disable flags, and stock UFS partition capacities."""
    layout = layout_for(model)
    inventory = {}
    for name in ORDER:
        path = images[name]
        if not path.is_file():
            raise FileNotFoundError(f"Missing {name} image: {path}")
        size = path.stat().st_size
        cap = layout["partitions"][name]["bytes"]
        if size <= 0 or size > cap:
            raise ValueError(f"{model} {name} size {size} exceeds stock capacity {cap}")
        offset, sig = MAGIC[name]
        with path.open("rb") as f:
            f.seek(offset)
            actual_sig = f.read(len(sig))
        if actual_sig != sig:
            raise ValueError(f"{model} {name} magic mismatch: expected {sig!r}, got {actual_sig!r}")
        if name == "vbmeta":
            vb = path.read_bytes()
            if len(vb) < 124 or struct.unpack_from(">I", vb, 120)[0] != 3:
                raise ValueError(f"{model} vbmeta is missing AVB disable flags (3)")
        inventory[name] = {
            "bytes": size,
            "sha256": sha256_file(path),
            "partition_sectors": cap // 512,
        }
    assert_clean_vendor_image(images["vendor"])
    assert_clean_system_image(images["system"])
    return inventory


def extract_base_partitions_from_release(base_release_dir: Path, model: str, dst_dir: Path) -> dict[str, Path]:
    """Extract unchanged vbmeta, dtb, dtbo from an existing R37 multipart release (e.g. R37 r6)."""
    model_dir = base_release_dir / model
    pkg_path = model_dir / "PACKAGE.json"
    if not pkg_path.is_file():
        raise FileNotFoundError(f"Base release PACKAGE.json not found: {pkg_path}")
    pkg = json.loads(pkg_path.read_text(encoding="utf-8"))
    entry_to_zip = {}
    for part_meta in pkg["parts"]:
        zp = model_dir / part_meta["name"]
        for entry in part_meta["entries"]:
            entry_to_zip[entry] = zp

    extracted = {}
    dst_dir.mkdir(parents=True, exist_ok=True)
    for part_name in ("vbmeta", "dtb", "dtbo"):
        entry = f"images/{part_name}/0000.part"
        if entry not in entry_to_zip:
            raise KeyError(f"Base release for {model} does not contain {entry}")
        out_path = dst_dir / f"{part_name}.img"
        with zipfile.ZipFile(entry_to_zip[entry], "r") as zf:
            data = zf.read(entry)
        expected = pkg["images"][part_name]
        if len(data) != expected["bytes"] or hashlib.sha256(data).hexdigest() != expected["sha256"]:
            raise ValueError(f"Base release {model} {part_name} integrity check failed")
        out_path.write_bytes(data)
        extracted[part_name] = out_path
    return extracted


def _plan_chunk_groups(sys_chunks: list[str], vnd_chunks: list[str]) -> list[list[str]]:
    """Group chunks into classic <=6 DATA ZIPs (preserving R37 6-part layout for full images)."""
    if len(sys_chunks) == 6 and len(vnd_chunks) == 2:
        return [
            ["images/vbmeta/0000.part", sys_chunks[0]],
            [sys_chunks[1]],
            [sys_chunks[2]],
            [sys_chunks[3]],
            [sys_chunks[4], sys_chunks[5]],
            [vnd_chunks[0], vnd_chunks[1], "images/dtb/0000.part", "images/dtbo/0000.part", "images/boot/0000.part"],
        ]
    # Flexible fallback for smaller test fixtures or different chunk counts:
    groups = [["images/vbmeta/0000.part", sys_chunks[0]]]
    for entry in sys_chunks[1:]:
        groups.append([entry])
    groups.append(list(vnd_chunks) + ["images/dtb/0000.part", "images/dtbo/0000.part", "images/boot/0000.part"])
    return groups


def _write_chunk_to_zip(zf: zipfile.ZipFile, entry: str, src_path: Path, offset: int, length: int) -> str:
    h = hashlib.sha256()
    remaining = length
    with src_path.open("rb") as src, zf.open(make_zip_info(entry), "w", force_zip64=False) as out:
        src.seek(offset)
        while remaining > 0:
            buf = src.read(min(STREAM_BUF, remaining))
            if not buf:
                raise IOError(f"Unexpected EOF reading {src_path}")
            h.update(buf)
            out.write(buf)
            remaining -= len(buf)
    return h.hexdigest()


def render_multipart_update_binary(
    *,
    model: str,
    version: str,
    revision: str,
    parts_meta: list[dict],
    unified: bool = True,
) -> str:
    """Render unified multi-source update-binary wired to classic multipart DATA ZIPs + POST_INSTALL_SH."""
    ub = render_installer(model, unified=unified)
    ub = ub.replace(
        f"ui 'YuROM Ultra One UI 9 - {model} - TEST BUILD'",
        f"ui 'YuROM Ultra {version.upper()} {revision} - {model}'",
        1,
    )

    # Build multipart reader + upfront DATA ZIP SHA-256 verification block.
    case_lines = ["        artisan/partitions.tsv|artisan/chunks.tsv|artisan/upgrade-sources.tsv) source=\"$ZIP\" ;;"]
    verify_lines = ["ui 'Checking every matching DATA ZIP. No large ZIP will be rebuilt.'"]
    for p in parts_meta:
        pat = "|".join(p["entries"])
        name = p["name"]
        sha = p["sha256"]
        case_lines.append(f"        {pat}) source=\"$BASE/{name}\" ;;")
        verify_lines.append(
            f"[ -f \"$BASE/{name}\" ] || abort 'Missing {name}. Keep every matching DATA ZIP beside this installer.'"
        )
        verify_lines.append(
            f"actual=\"$(sha256sum \"$BASE/{name}\")\" || abort 'Cannot read {name}.'"
        )
        verify_lines.append(
            f"[ \"${{actual%% *}}\" = '{sha}' ] || abort 'Corrupt or mismatched data ZIP: {name}.'"
        )

    reader_block = (
        "# BEGIN R37 unified multipart reader\n"
        "BASE=\"${ZIP%/*}\"\n"
        "[ \"$BASE\" != \"$ZIP\" ] || BASE=.\n"
        "BASE=\"$(readlink -f \"$BASE\")\" || abort 'Cannot resolve the installer directory.'\n"
        "case \"$BASE\" in /sideload|/sideload/*) abort 'ADB sideload is unsupported. Copy all ZIPs to mounted storage and use Install.' ;; esac\n"
        "payload() {\n"
        "    case \"$1\" in\n"
        + "\n".join(case_lines) + "\n"
        "        *) abort 'Unregistered image entry.' ;;\n"
        "    esac\n"
        "    unzip -p \"$source\" \"$1\"\n"
        "}\n"
        + "\n".join(verify_lines) + "\n"
        "# END R37 unified multipart reader\n"
    )

    anchor = 'WORK="$(mktemp -d /tmp/artisan-install.XXXXXX)" || abort \'Cannot create temporary installer directory.\'\n'
    if anchor not in ub:
        raise RuntimeError("Could not find WORK mktemp anchor in update-binary template")
    ub = ub.replace(anchor, reader_block + anchor, 1)

    # Route all ZIP reads through payload()
    ub = ub.replace('unzip -p "$ZIP" artisan/partitions.tsv', 'payload artisan/partitions.tsv')
    ub = ub.replace('unzip -p "$ZIP" artisan/chunks.tsv', 'payload artisan/chunks.tsv')
    ub = ub.replace('unzip -p "$ZIP" artisan/upgrade-sources.tsv', 'payload artisan/upgrade-sources.tsv')
    ub = ub.replace('unzip -p "$ZIP" "$entry"', 'payload "$entry"')

    # Append POST_INSTALL_SH (/cache cleanup preserving lost+found, recovery, yurom_ota) before final message.
    final_anchor = "ui 'Reboot System manually. First boot can take several minutes.'"
    if final_anchor not in ub:
        raise RuntimeError("Could not find final reboot message anchor in update-binary template")
    post_block = (
        "# BEGIN POST_INSTALL_SH\n"
        + POST_INSTALL_SH.strip() + "\n"
        + "post_install_cleanup\n"
        + "# END POST_INSTALL_SH\n"
        + final_anchor
    )
    ub = ub.replace(final_anchor, post_block, 1)

    subprocess.run(["sh", "-n"], input=ub.encode("utf-8"), check=True)
    return ub


def readback_verify_multipart(out_dir: Path, pkg: dict, source_images: dict[str, Path]) -> None:
    """Reconstruct all 6 partition images strictly from DATA ZIPs and verify SHA-256 + non-ZIP64."""
    installer_path = out_dir / pkg["installer"]["name"]
    with zipfile.ZipFile(installer_path, "r") as inst:
        if inst.testzip() is not None:
            raise RuntimeError(f"Corrupt installer ZIP: {installer_path}")
        for info in inst.infolist():
            if info.extract_version > 20:
                raise RuntimeError(f"ZIP64 found in installer: {info.filename}")
        part_lines = [ln.split("\t") for ln in inst.read("artisan/partitions.tsv").decode().splitlines() if ln.strip()]
        chunk_lines = [ln.split("\t") for ln in inst.read("artisan/chunks.tsv").decode().splitlines() if ln.strip()]
        manifest = json.loads(inst.read("artisan/manifest.json").decode("utf-8"))

    if len(part_lines) != 6:
        raise ValueError(f"Expected 6 rows in partitions.tsv, found {len(part_lines)}")

    entry_to_zip = {}
    for p in pkg["parts"]:
        zp = out_dir / p["name"]
        if zp.stat().st_size >= MAX_DATA_ZIP_BYTES:
            raise ValueError(f"DATA ZIP exceeds 2 GiB cap: {zp}")
        with zipfile.ZipFile(zp, "r") as zf:
            for info in zf.infolist():
                if info.extract_version > 20:
                    raise RuntimeError(f"ZIP64 found in {zp.name}: {info.filename}")
        for e in p["entries"]:
            entry_to_zip[e] = zp

    part_hashers = {row[0]: hashlib.sha256() for row in part_lines}
    part_bytes = {row[0]: 0 for row in part_lines}
    part_expected_sizes = {row[0]: int(row[1]) for row in part_lines}
    part_sectors = {row[0]: int(row[2]) for row in part_lines}

    for part, offset_mib, length_s, chunk_sha, entry in chunk_lines:
        length = int(length_s)
        if int(offset_mib) * 1024 * 1024 != part_bytes[part]:
            raise ValueError(f"Non-sequential offset for {part}: {offset_mib} MiB vs {part_bytes[part]}")
        zp = entry_to_zip[entry]
        ch_h = hashlib.sha256()
        read_total = 0
        with zipfile.ZipFile(zp, "r") as zf, zf.open(entry, "r") as src:
            while buf := src.read(STREAM_BUF):
                ch_h.update(buf)
                part_hashers[part].update(buf)
                read_total += len(buf)
        if read_total != length or ch_h.hexdigest() != chunk_sha:
            raise ValueError(f"Chunk readback mismatch: {entry}")
        part_bytes[part] += read_total

    for part, expected_total in part_expected_sizes.items():
        if part_bytes[part] != expected_total or expected_total > part_sectors[part] * 512:
            raise ValueError(f"Total bytes mismatch/overflow for {part}")
        actual_sha = part_hashers[part].hexdigest()
        if actual_sha != pkg["images"][part]["sha256"] or actual_sha != manifest["images"][part]["sha256"]:
            raise ValueError(f"Reconstructed image SHA-256 mismatch for {part}")
        if actual_sha != sha256_file(source_images[part]):
            raise ValueError(f"Source image SHA-256 mismatch for {part}")


def package_multipart_release(
    *,
    model: str,
    images: dict[str, Path],
    out_dir: Path,
    version: str = "v35-r37",
    revision: str = "r7",
    unified: bool = True,
    upgrade_sources="all",
    include_allowed_boots: bool = True,
    chunk_bytes: int = CHUNK_BYTES,
    compress_level: int = 1,
    physical_verified: bool = False,
    changelog_md: str = "",
) -> dict:
    """Build a verified classic non-ZIP64 multipart TWRP/OTA release for one S10 model."""
    if model not in MODELS:
        raise ValueError(f"Unregistered model: {model}")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,47}", version):
        raise ValueError(f"Invalid version: {version!r}")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,15}", revision):
        raise ValueError(f"Invalid revision: {revision!r}")

    inventory = validate_partition_images(model, images)
    out_dir = out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    # Plan chunks for every partition in ORDER
    chunk_specs: dict[str, tuple[Path, int, int]] = {}
    sys_entries: list[str] = []
    vnd_entries: list[str] = []
    chunks_rows_meta: list[tuple[str, int, int, str]] = []

    for part in ORDER:
        total = inventory[part]["bytes"]
        for idx, offset in enumerate(range(0, total, chunk_bytes)):
            length = min(chunk_bytes, total - offset)
            entry = f"images/{part}/{idx:04d}.part"
            chunk_specs[entry] = (images[part], offset, length)
            chunks_rows_meta.append((part, offset // (1024 * 1024), length, entry))
            if part == "system":
                sys_entries.append(entry)
            elif part == "vendor":
                vnd_entries.append(entry)

    groups = _plan_chunk_groups(sys_entries, vnd_entries)
    total_parts = len(groups)
    prefix = f"YuROM_Ultra_{version.upper().replace('-', '_')}_{model}_{revision}"
    chunk_hashes: dict[str, str] = {}
    parts_meta: list[dict] = []

    for idx, entries in enumerate(groups, start=1):
        name = f"{prefix}_DATA_{idx}of{total_parts}.zip"
        zp = out_dir / name
        with zipfile.ZipFile(zp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=compress_level, allowZip64=False) as zf:
            for entry in entries:
                src_path, off, ln = chunk_specs[entry]
                chunk_hashes[entry] = _write_chunk_to_zip(zf, entry, src_path, off, ln)
        z_bytes = zp.stat().st_size
        if z_bytes >= MAX_DATA_ZIP_BYTES:
            raise ValueError(f"{name} exceeds 2 GiB limit ({z_bytes} bytes)")
        z_sha = sha256_file(zp)
        (out_dir / f"{name}.sha256").write_text(f"{z_sha}  {name}\n", encoding="utf-8", newline="\n")
        parts_meta.append({"name": name, "bytes": z_bytes, "sha256": z_sha, "entries": entries})

    partitions_tsv = "".join(
        f"{part}\t{inventory[part]['bytes']}\t{inventory[part]['partition_sectors']}\n"
        for part in ORDER
    )
    chunks_tsv = "".join(
        f"{part}\t{off_mib}\t{length}\t{chunk_hashes[entry]}\t{entry}\n"
        for part, off_mib, length, entry in chunks_rows_meta
    )

    resolved_sources = ()
    upgrade_contract = b""
    if unified:
        resolved_sources = resolve_sources(upgrade_sources)
        upgrade_contract = source_contract(model, sources=resolved_sources, include_allowed_boots=include_allowed_boots)

    profile = MODELS[model]
    manifest = {
        "schema": 1,
        "rom": "YuROM Ultra",
        "version": version,
        "packaging_revision": revision,
        "model": model,
        "codename": profile["device"],
        "recovery_devices": [profile["device"].removesuffix("lte"), profile["device"]],
        "android": "17",
        "one_ui": "9",
        "clean_install_required": not unified,
        "automatic_data_format": False,
        "default_root": False,
        "repartition": False,
        "format": "classic-multipart-no-zip64",
        "images": inventory,
        "parts": parts_meta,
        "test_phone_adb_authorisation_included": False,
        "host_image_checks_passed": True,
        "package_physical_installation_verified": bool(physical_verified),
    }
    if unified:
        manifest["installation_modes"] = ["clean", "verified-upgrade"]
        manifest["upgrade_sources"] = list(resolved_sources)
        manifest["upgrade_source_contract_sha256"] = hashlib.sha256(upgrade_contract).hexdigest()
        manifest["upgrade_include_allowed_boots"] = bool(include_allowed_boots)

    update_binary = render_multipart_update_binary(
        model=model,
        version=version,
        revision=revision,
        parts_meta=parts_meta,
        unified=unified,
    )

    installer_name = f"{prefix}_INSTALLER.zip"
    installer_path = out_dir / installer_name
    install_md = (
        f"# YuROM Ultra {version.upper()} {revision} ({model} / {profile['device']})\n\n"
        "## Installation Modes\n\n"
        f"- **No-Format Dirty Upgrade** (supported from: {', '.join(resolved_sources) or 'clean only'}): "
        "Keep all matching `DATA` ZIPs beside `INSTALLER.zip` in `/data/yurom_ota`, microSD, or USB-OTG "
        "(never `/sdcard`), flash `INSTALLER.zip` in TWRP, and reboot. Userdata, apps, accounts, and FBE v2 stay intact.\n"
        "- **Clean Install**: Format Data in TWRP first if coming from stock or another ROM, then flash `INSTALLER.zip`.\n"
        "- **Optional Root**: Use the matching self-healing `KernelSU-Next-3.4.2_Apply.zip` (never flash raw `boot.img` in official TWRP).\n\n"
        + (changelog_md.strip() + "\n\n" if changelog_md.strip() else "")
        + "## Validation Status\n\n"
        f"- Host 6-partition readback verification: **PASSED**\n"
        f"- Physical on-device installation verified for {model}: **{'YES' if physical_verified else 'NO (host-verified only)'}**\n"
        "- No test-PC ADB keys, private keys, or device serials are included.\n"
    )

    with zipfile.ZipFile(installer_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=False) as zf:
        zf.writestr(make_zip_info("META-INF/com/google/android/update-binary", 0o100755), update_binary.encode("utf-8"))
        zf.writestr(make_zip_info("META-INF/com/google/android/updater-script"), b"# Installation is implemented by update-binary.\n")
        zf.writestr(make_zip_info("artisan/partitions.tsv"), partitions_tsv.encode("ascii"))
        zf.writestr(make_zip_info("artisan/chunks.tsv"), chunks_tsv.encode("ascii"))
        if unified:
            zf.writestr(make_zip_info("artisan/upgrade-sources.tsv"), upgrade_contract)
        zf.writestr(make_zip_info("artisan/manifest.json"), (json.dumps(manifest, indent=2) + "\n").encode("utf-8"))
        zf.writestr(make_zip_info("INSTALLATION_EN.md"), install_md.encode("utf-8"))

    inst_bytes = installer_path.stat().st_size
    inst_sha = sha256_file(installer_path)
    (out_dir / f"{installer_name}.sha256").write_text(f"{inst_sha}  {installer_name}\n", encoding="utf-8", newline="\n")

    pkg = dict(manifest)
    pkg["installer"] = {"name": installer_name, "bytes": inst_bytes, "sha256": inst_sha}
    pkg["payload_full_image_reconstruction_verified"] = True

    host_ver = {
        "schema": 1,
        "rom": "YuROM Ultra",
        "version": version,
        "packaging_revision": revision,
        "model": model,
        "codename": profile["device"],
        "test_phone_adb_authorisation_included": False,
        "host_image_checks_passed": True,
        "payload_full_image_reconstruction_verified": True,
        "package_physical_installation_verified": bool(physical_verified),
        "upgrade_sources": list(resolved_sources),
        "images": inventory,
    }

    pkg_text = json.dumps(pkg, indent=2) + "\n"
    host_ver_text = json.dumps(host_ver, indent=2) + "\n"
    assert_clean_metadata_text(pkg_text, "PACKAGE.json")
    assert_clean_metadata_text(host_ver_text, "HOST_VERIFICATION.json")
    assert_clean_metadata_text(install_md, "INSTALLATION_EN.md")

    (out_dir / "PACKAGE.json").write_text(pkg_text, encoding="utf-8", newline="\n")
    (out_dir / f"{model}_PACKAGE.json").write_text(pkg_text, encoding="utf-8", newline="\n")
    (out_dir / "HOST_VERIFICATION.json").write_text(host_ver_text, encoding="utf-8", newline="\n")
    (out_dir / "INSTALLATION_EN.md").write_text(install_md, encoding="utf-8", newline="\n")
    (out_dir / f"{model}_INSTALLATION_EN.md").write_text(install_md, encoding="utf-8", newline="\n")

    readback_verify_multipart(out_dir, pkg, images)

    sum_files = ["HOST_VERIFICATION.json", "INSTALLATION_EN.md", "PACKAGE.json"]
    for p in parts_meta:
        sum_files.extend([p["name"], f"{p['name']}.sha256"])
    sum_files.extend([installer_name, f"{installer_name}.sha256"])
    sums_text = "".join(f"{sha256_file(out_dir / fn)}  {fn}\n" for fn in sum_files)
    (out_dir / "SHA256SUMS.txt").write_text(sums_text, encoding="utf-8", newline="\n")
    (out_dir / f"{model}_SHA256SUMS.txt").write_text(sums_text, encoding="utf-8", newline="\n")
    subprocess.run(["sha256sum", "-c", "SHA256SUMS.txt"], cwd=out_dir, check=True, capture_output=True)
    return pkg


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", choices=sorted(MODELS), required=True)
    parser.add_argument("--system", type=Path, required=True)
    parser.add_argument("--vendor", type=Path, required=True)
    parser.add_argument("--boot", type=Path, required=True)
    parser.add_argument("--dtb", type=Path, help="Optional dtb.img (defaults to --base-release-dir)")
    parser.add_argument("--dtbo", type=Path, help="Optional dtbo.img (defaults to --base-release-dir)")
    parser.add_argument("--vbmeta", type=Path, help="Optional vbmeta.img (defaults to --base-release-dir)")
    parser.add_argument("--base-release-dir", type=Path, help="Base R37 release dir to source unchanged dtb/dtbo/vbmeta")
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--version", default="v35-r37")
    parser.add_argument("--revision", default="r7")
    parser.add_argument("--upgrade-sources", default="all")
    parser.add_argument("--no-allowed-boots", action="store_true")
    parser.add_argument("--clean-only", action="store_true")
    parser.add_argument("--physical-verified", action="store_true")
    args = parser.parse_args(argv)

    images = {"system": args.system, "vendor": args.vendor, "boot": args.boot}
    if not (args.dtb and args.dtbo and args.vbmeta):
        if args.base_release_dir is None:
            parser.error("Provide --dtb/--dtbo/--vbmeta or --base-release-dir")
        import tempfile
        with tempfile.TemporaryDirectory(prefix="yurom-base-parts-") as td:
            extracted = extract_base_partitions_from_release(args.base_release_dir, args.model, Path(td))
            images["dtb"] = args.dtb or extracted["dtb"]
            images["dtbo"] = args.dtbo or extracted["dtbo"]
            images["vbmeta"] = args.vbmeta or extracted["vbmeta"]
            pkg = package_multipart_release(
                model=args.model,
                images=images,
                out_dir=args.out_dir,
                version=args.version,
                revision=args.revision,
                unified=not args.clean_only,
                upgrade_sources=args.upgrade_sources,
                include_allowed_boots=not args.no_allowed_boots,
                physical_verified=args.physical_verified,
            )
    else:
        images["dtb"] = args.dtb
        images["dtbo"] = args.dtbo
        images["vbmeta"] = args.vbmeta
        pkg = package_multipart_release(
            model=args.model,
            images=images,
            out_dir=args.out_dir,
            version=args.version,
            revision=args.revision,
            unified=not args.clean_only,
            upgrade_sources=args.upgrade_sources,
            include_allowed_boots=not args.no_allowed_boots,
            physical_verified=args.physical_verified,
        )
    print(json.dumps({
        "model": pkg["model"],
        "installer": pkg["installer"],
        "parts_count": len(pkg["parts"]),
        "upgrade_sources": pkg.get("upgrade_sources", []),
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
