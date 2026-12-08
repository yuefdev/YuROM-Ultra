#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Build self-healing classic non-ZIP64 KernelSU-Next Apply & Clean-Boot Revert ZIPs for Exynos S10.

Every generated ZIP:
- Uses classic non-ZIP64 format (compatible with TWRP 3.7.0_9-1 and YuROMUpdater /cache staging).
- Kills official TWRP's /sbin/nuker.sh before and during installation.
- Embeds the 8 golden /vendor files that nuker.sh corrupts (fstab.exynos9820 with FBE v2,
  VINTF manifests, init RCs, vaultkeeperd), checks /vendor read-only first (zero writes if clean),
  and atomically repairs any nuker.sh damage + SELinux xattrs before flashing boot.
- Verifies device model, bootloader prefix, unlock state, partition sizes, and full boot SHA-256 readback.
"""
import argparse
import gzip
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import zipfile

from s10_models import MODELS, layout_for

ROOT = Path(__file__).resolve().parents[1]
UPDATE_BINARY_TEMPLATE = ROOT / "target/beyond1lte/oneui9/installer/ksun-boot/update-binary"
BOOT_PART_BYTES = 57671680
BOOT_PART_SECTORS = BOOT_PART_BYTES // 512

MODEL_BOARD = {
    "SM-G970F": "SRPRI28A016KU",
    "SM-G973F": "SRPRI28B016KU",
    "SM-G975F": "SRPRI17C016KU",
}

# Exact 8 files corrupted by official S10 TWRP 3.7.0_9-1 /sbin/nuker.sh.
# Tuple: (vendor_rel_path, mode_octal_str, owner_uid_gid, selinux_label, selinux_short, zip_basename)
VENDOR_HEAL_SPEC = (
    ("etc/fstab.exynos9820", "0644", "0:0", "u:object_r:vendor_configs_file:s0", "vendor_configs_file", "fstab.exynos9820"),
    ("etc/vintf/manifest.xml", "0644", "0:0", "u:object_r:vendor_configs_file:s0", "vendor_configs_file", "vintf_manifest.xml"),
    ("etc/vintf/manifest/vaultkeeper_manifest.xml", "0644", "0:0", "u:object_r:vendor_configs_file:s0", "vendor_configs_file", "vaultkeeper_manifest.xml"),
    ("etc/vintf/manifest/wsm_manifest.xml", "0644", "0:0", "u:object_r:vendor_configs_file:s0", "vendor_configs_file", "wsm_manifest.xml"),
    ("etc/init/cass.rc", "0644", "0:0", "u:object_r:vendor_configs_file:s0", "vendor_configs_file", "cass.rc"),
    ("etc/init/pa_daemon_teegris.rc", "0644", "0:0", "u:object_r:vendor_configs_file:s0", "vendor_configs_file", "pa_daemon_teegris.rc"),
    ("etc/init/vaultkeeper_common.rc", "0644", "0:0", "u:object_r:vendor_configs_file:s0", "vendor_configs_file", "vaultkeeper_common.rc"),
    ("bin/vaultkeeperd", "0755", "0:2000", "u:object_r:vaultkeeperd_exec:s0", "vaultkeeperd_exec", "vaultkeeperd"),
)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def validate_boot_image(boot_path: Path, model: str, mode: str) -> dict:
    """Forensically validate boot.img header, board, FBE, security flags, and KSU presence."""
    if model not in MODELS:
        raise ValueError(f"Unregistered model: {model}")
    if mode not in ("apply", "revert"):
        raise ValueError(f"Invalid mode: {mode}")
    data = boot_path.read_bytes()
    if len(data) != BOOT_PART_BYTES:
        raise ValueError(f"Boot image must be exactly {BOOT_PART_BYTES} bytes, got {len(data)}")
    if data[:8] != b"ANDROID!":
        raise ValueError("Boot image is missing ANDROID! magic header")
    ksz, _, rsz, _, _, _, _, psz = struct.unpack("<IIIIIIII", data[8:40])
    board = data[48:64].split(b"\0")[0].decode("ascii", "replace")
    cmdline = data[64:576].split(b"\0")[0].decode("ascii", "replace")
    if board != MODEL_BOARD[model]:
        raise ValueError(f"Boot board mismatch for {model}: expected {MODEL_BOARD[model]}, got {board}")
    if "enforcing=1" not in cmdline.split():
        raise ValueError(f"Boot cmdline is missing enforcing=1: {cmdline!r}")
    kernel = data[psz : psz + ksz]
    ik_s = kernel.find(b"IKCFG_ST")
    ik_e = kernel.find(b"IKCFG_ED", ik_s) if ik_s != -1 else -1
    if ik_s == -1 or ik_e == -1:
        raise ValueError("Boot kernel is missing embedded IKCONFIG")
    ik_lines = set(gzip.decompress(kernel[ik_s + 8 : ik_e]).decode("utf-8", "replace").splitlines())
    if "CONFIG_SECURITY_PERF_EVENTS_RESTRICT=y" not in ik_lines:
        raise ValueError("Boot kernel is missing CONFIG_SECURITY_PERF_EVENTS_RESTRICT=y")
    if "# CONFIG_ONEUI7_WORKAROUND is not set" not in ik_lines:
        raise ValueError("Boot kernel must have CONFIG_ONEUI7_WORKAROUND disabled")
    if b"netlink_xperm" not in kernel:
        raise ValueError("Boot kernel is missing netlink_xperm backport")

    ksu_hits = [s.decode("ascii") for s in (b"KernelSU", b"ksu_handle_", b"ksud") if s in kernel]
    if mode == "apply":
        if "CONFIG_KSU=y" not in ik_lines or not ksu_hits:
            raise ValueError(f"Apply boot image is missing KernelSU-Next (CONFIG_KSU=y / markers={ksu_hits})")
    else:
        if "CONFIG_KSU=y" in ik_lines or ksu_hits:
            raise ValueError(f"Revert clean boot image must NOT contain KernelSU (markers={ksu_hits})")

    return {
        "bytes": len(data),
        "sha256": sha256_bytes(data),
        "board": board,
        "cmdline": cmdline,
        "kernel_bytes": ksz,
        "ramdisk_bytes": rsz,
        "ksu_enabled": mode == "apply",
    }


def extract_vendor_heal_files(vendor_source: Path) -> dict[str, bytes]:
    """Read the 8 golden nuker.sh-protected vendor files from a vendor.img (via debugfs) or vendor tree."""
    files: dict[str, bytes] = {}
    if vendor_source.is_dir():
        for rel, *_ in VENDOR_HEAL_SPEC:
            p = vendor_source / rel
            if not p.is_file() or p.is_symlink():
                raise FileNotFoundError(f"Missing required vendor repair file: {p}")
            files[rel] = p.read_bytes()
    elif vendor_source.is_file():
        for rel, *_ in VENDOR_HEAL_SPEC:
            res = subprocess.run(
                ["debugfs", "-R", f"cat /{rel}", str(vendor_source)],
                capture_output=True,
            )
            if res.returncode != 0 or not res.stdout:
                raise RuntimeError(f"Failed to read /{rel} from {vendor_source}: {res.stderr.decode('utf-8', 'replace')}")
            files[rel] = res.stdout
    else:
        raise FileNotFoundError(f"Vendor source does not exist: {vendor_source}")

    fstab = files["etc/fstab.exynos9820"].decode("utf-8", "replace")
    if "fileencryption=aes-256-xts:aes-256-cts:v2" not in fstab:
        raise ValueError("Vendor fstab.exynos9820 does not contain FBE v2 flag (refusing to package nuked vendor)")
    if not files["bin/vaultkeeperd"].startswith(b"\x7fELF"):
        raise ValueError("Vendor bin/vaultkeeperd is not a valid ELF binary (possibly truncated by nuker.sh)")
    return files


def _add_entry(archive: zipfile.ZipFile, arcname: str, data: bytes, *, mode: int = 0o100644, compress_type: int = zipfile.ZIP_DEFLATED) -> None:
    info = zipfile.ZipInfo(arcname, date_time=(2026, 1, 1, 0, 0, 0))
    info.create_system = 3
    info.compress_type = compress_type
    info.external_attr = mode << 16
    archive.writestr(info, data)


def build_ksun_zip(
    *,
    model: str,
    mode: str,
    boot_img: Path,
    vendor_source: Path,
    output_zip: Path,
    boot_label: str | None = None,
    version: str = "v35-r37-r8",
) -> dict:
    """Build and verify a classic non-ZIP64 self-healing KSU-Next Apply or Clean-Boot Revert ZIP."""
    if model not in MODELS:
        raise ValueError(f"Unregistered Exynos S10 model: {model}")
    if mode not in ("apply", "revert"):
        raise ValueError(f"mode must be 'apply' or 'revert', got {mode!r}")

    boot_meta = validate_boot_image(boot_img, model, mode)
    heal_files = extract_vendor_heal_files(vendor_source)
    profile = MODELS[model]
    layout = layout_for(model)
    vendor_sectors = layout["partitions"]["vendor"]["bytes"] // 512

    dev_full = profile["device"]
    dev_short = dev_full.removesuffix("lte")
    bl_prefix = model.removeprefix("SM-") + "XX"
    label = boot_label or ("KernelSU-Next-3.4.2" if mode == "apply" else "Clean-RootFree-Standard")
    if any(ch.isspace() for ch in label):
        raise ValueError(f"boot_label must not contain whitespace: {label!r}")

    update_binary = UPDATE_BINARY_TEMPLATE.read_bytes()
    if b"\r\n" in update_binary:
        raise ValueError("ksun-boot/update-binary must use LF line endings")

    boot_tsv = (
        f"{model}\t{dev_short}\t{dev_full}\t{bl_prefix}\t"
        f"{BOOT_PART_SECTORS}\t{BOOT_PART_BYTES}\t{boot_meta['sha256']}\t"
        f"{vendor_sectors}\t{label}\n"
    ).encode("ascii")

    heal_lines = []
    heal_manifest = {}
    for rel, perm, owner, sel_label, sel_short, base in VENDOR_HEAL_SPEC:
        payload = heal_files[rel]
        sha = sha256_bytes(payload)
        entry = f"artisan/vendor-heal/{base}"
        heal_lines.append(f"{rel}\t{perm}\t{owner}\t{sel_label}\t{sel_short}\t{sha}\t{entry}\n")
        heal_manifest[rel] = {
            "bytes": len(payload),
            "sha256": sha,
            "mode": perm,
            "owner": owner,
            "selinux": sel_label,
        }
    heal_tsv = "".join(heal_lines).encode("ascii")

    manifest = {
        "schema": 1,
        "kind": "ksun-boot-self-healing-zip",
        "rom": "YuROM Ultra",
        "version": version,
        "model": model,
        "codename": dev_full,
        "mode": mode,
        "boot_label": label,
        "format": "classic-no-zip64",
        "format_data_required": False,
        "nuker_kill_switch": True,
        "vendor_fbe_self_heal": True,
        "boot": boot_meta,
        "vendor_heal_files": heal_manifest,
    }

    output_zip = output_zip.resolve()
    output_zip.parent.mkdir(parents=True, exist_ok=True)
    tmp_zip = output_zip.with_name(output_zip.name + ".partial")
    if tmp_zip.exists():
        tmp_zip.unlink()

    boot_bytes = boot_img.read_bytes()
    with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=False) as zf:
        _add_entry(zf, "META-INF/com/google/android/update-binary", update_binary, mode=0o100755)
        _add_entry(zf, "META-INF/com/google/android/updater-script", b"# Installation is implemented by update-binary.\n")
        _add_entry(zf, "artisan/mode", (mode + "\n").encode("ascii"))
        _add_entry(zf, "artisan/ksun-boot.tsv", boot_tsv)
        _add_entry(zf, "artisan/vendor-heal.tsv", heal_tsv)
        _add_entry(zf, "artisan/manifest.json", (json.dumps(manifest, indent=2) + "\n").encode("utf-8"))
        for rel, _, _, _, _, base in VENDOR_HEAL_SPEC:
            _add_entry(zf, f"artisan/vendor-heal/{base}", heal_files[rel])
        _add_entry(zf, "artisan/boot.img", boot_bytes)

    # Strict post-write verification: classic non-ZIP64 + full readback of every entry.
    with zipfile.ZipFile(tmp_zip, "r") as zf:
        bad = zf.testzip()
        if bad is not None:
            raise RuntimeError(f"Corrupt ZIP entry: {bad}")
        for info in zf.infolist():
            if info.extract_version > 20:
                raise RuntimeError(f"ZIP64 extract_version={info.extract_version} found on {info.filename}")
            if info.file_size >= 0xFFFFFFFF or info.compress_size >= 0xFFFFFFFF:
                raise RuntimeError(f"ZIP64 size overflow on {info.filename}")
        if sha256_bytes(zf.read("artisan/boot.img")) != boot_meta["sha256"]:
            raise RuntimeError("Packed boot.img readback SHA-256 mismatch")

    tmp_zip.replace(output_zip)
    zip_sha = sha256_file(output_zip)
    zip_bytes = output_zip.stat().st_size
    sidecar = Path(str(output_zip) + ".sha256")
    sidecar.write_text(f"{zip_sha}  {output_zip.name}\n", encoding="utf-8", newline="\n")

    manifest["zip_file"] = output_zip.name
    manifest["zip_bytes"] = zip_bytes
    manifest["zip_sha256"] = zip_sha
    return manifest


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", choices=sorted(MODELS), required=True)
    parser.add_argument("--mode", choices=("apply", "revert"), required=True)
    parser.add_argument("--boot", type=Path, required=True, help="57,671,680-byte verified boot.img")
    parser.add_argument("--vendor", type=Path, required=True, help="Model vendor.img (ext4) or extracted vendor/ tree")
    parser.add_argument("--output", type=Path, required=True, help="Destination ZIP path")
    parser.add_argument("--boot-label", help="Short label shown in TWRP UI (no spaces)")
    parser.add_argument("--version", default="v35-r37-r8")
    parser.add_argument("--json-out", type=Path, help="Optional path to write clean JSON summary")
    args = parser.parse_args(argv)

    result = build_ksun_zip(
        model=args.model,
        mode=args.mode,
        boot_img=args.boot,
        vendor_source=args.vendor,
        output_zip=args.output,
        boot_label=args.boot_label,
        version=args.version,
    )
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps({
        "zip_file": result["zip_file"],
        "zip_bytes": result["zip_bytes"],
        "zip_sha256": result["zip_sha256"],
        "model": result["model"],
        "mode": result["mode"],
        "boot_sha256": result["boot"]["sha256"],
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
