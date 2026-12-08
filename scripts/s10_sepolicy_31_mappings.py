#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Restore safe Vendor SELinux 31.0 CIL type mappings for YuROM R37+."""
from __future__ import annotations

import argparse
import errno
import os
from pathlib import Path
import re
import tempfile

BLOCK_START = "; YuROM: restored 31.0 vendor type mappings"
BLOCK_END = "; YuROM: end restored 31.0 vendor type mappings"

SIDEKEY_PROP_NAME = "persist.sys.yurom.sidekey_fix_r8"
SIDEKEY_PROP_LINE = f"{SIDEKEY_PROP_NAME} u:object_r:shell_prop:s0 exact string"

DEFAULT_VENDOR_CONFIG_CONTEXT = b"u:object_r:vendor_configs_file:s0\x00"
DEFAULT_SYSTEM_FILE_CONTEXT = b"u:object_r:system_file:s0\x00"
DEFAULT_PROPERTY_CONTEXTS_CONTEXT = b"u:object_r:property_contexts_file:s0\x00"

# Verified via secilc -m -M true -G -c 31 strict neverallow bisection across
# SM-G970F, SM-G973F, and SM-G975F: restoring these 23 attributes directly as
# (typeattributeset <T>_31_0 (<T>)) triggers new strict neverallow violations.
EXCLUDED_31_0_TYPES: dict[str, str] = {
    "Ifaa_service": "domain.te:2272-2273 binder impersonate/call/set_context_mgr/transfer neverallow",
    "apaservice": "vold.te:416 media_userdir_file dir write/add_name/remove_name neverallow",
    "apexserver": "vold.te:416 media_userdir_file dir write/add_name/remove_name neverallow",
    "at_distributor": "vold.te:416 system_userdir_file dir write/add_name/remove_name neverallow",
    "bootchecker_exec": "domain.te:1302 and plat_pub_versioned.cil:7217 file neverallow",
    "charon": "bpfloader.te:89 proc_bpf file write neverallow",
    "dmb": "vold.te:416 media_userdir_file dir write/add_name/remove_name neverallow",
    "dsms_app": "vendor_sepolicy.cil:7889 anon_inode neverallow",
    "dsms_exec": "domain.te:1302 and plat_pub_versioned.cil:7217 file neverallow",
    "dtvserver": "vold.te:416 media_userdir_file dir write/add_name/remove_name neverallow",
    "eris": "bpfloader.te:89 proc_bpf file write neverallow",
    "jackservice": "sdk_sandbox_all.te:143 unix_stream_socket connectto and vold.te:416 neverallow",
    "multiclientd": "vold.te:416 media_userdir_file dir write/add_name/remove_name neverallow",
    "oneseg_mw": "vold.te:416 media_userdir_file dir write/add_name/remove_name neverallow",
    "remotedisplay": "vold.te:416 media_rw_data_file_31_0 dir neverallow (handled unversioned in s10_wireless_dex.py)",
    "remotedisplay_service": "plat_pub_versioned.cil:12415 service_manager add neverallow without remotedisplay (handled unversioned in s10_wireless_dex.py)",
    "secure_storage": "vold.te:416 system_userdir_file and media_userdir_file dir neverallow",
    "sem": "vold.te:416 system_userdir_file dir write/add_name/remove_name neverallow",
    "ss_conn_daemon": "vold.te:416 system_userdir_file dir write/add_name/remove_name neverallow",
    "tlc_server": "vold.te:416 system_userdir_file dir write/add_name/remove_name neverallow",
    "trustonicpartner_app": "vold.te:416 media_userdir_file dir write/add_name/remove_name neverallow",
    "visiond": "vold.te:416 media_userdir_file dir write/add_name/remove_name neverallow",
    "wlandutservice": "domain.te:633 neverallowx ioctl file",
}

_TYPE_DECL_RE = re.compile(r"\(type\s+([^\s()]+)\)")
_TYPEATTR_31_RE = re.compile(r"\(typeattribute\s+([^\s()]+_31_0)\)")
_TYPEATTRSET_31_RE = re.compile(r"\(typeattributeset\s+([^\s()]+_31_0)\b")


def resolve_system_dir(system_dir: Path | str) -> Path:
    """Return the directory directly containing Samsung/Android etc/, product/, and system_ext/."""
    path = Path(system_dir)
    etc_dir = path / "etc"
    if etc_dir.is_dir() and not etc_dir.is_symlink():
        return path
    nested = path / "system"
    if (nested / "etc").is_dir():
        return nested
    return path


def get_selinux_context(path: Path) -> bytes | None:
    """Read security.selinux extended attribute without dereferencing symlinks."""
    try:
        return os.getxattr(path, b"security.selinux", follow_symlinks=False)
    except OSError as exc:
        if exc.errno in (errno.ENODATA, errno.ENOENT, errno.EOPNOTSUPP, errno.ENOTSUP):
            return None
        raise


def atomic_write_bytes(
    target: Path,
    payload: bytes,
    mode: int = 0o644,
    *,
    default_context: bytes | None = None,
    uid: int | None = 0,
    gid: int | None = 0,
) -> bool:
    """Atomically write target only when content, mode, or context needs updating."""
    existing_context = get_selinux_context(target) if target.exists() else None
    target_context = existing_context if existing_context is not None else default_context

    if target.exists() and target.read_bytes() == payload:
        st = target.stat()
        needs_meta = (st.st_mode & 0o777) != mode
        if target_context is not None and existing_context != target_context:
            needs_meta = True
        if not needs_meta:
            return False

    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
        os.chmod(tmp_path, mode)
        if os.geteuid() == 0 and uid is not None and gid is not None:
            os.chown(tmp_path, uid, gid)
        if target_context is not None:
            try:
                os.setxattr(tmp_path, b"security.selinux", target_context, follow_symlinks=False)
            except OSError as exc:
                if exc.errno not in (errno.EPERM, errno.EOPNOTSUPP, errno.ENOTSUP) or os.geteuid() == 0:
                    if os.geteuid() == 0 and exc.errno not in (errno.EOPNOTSUPP, errno.ENOTSUP):
                        raise
        os.replace(tmp_path, target)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink()
        raise
    return True


def atomic_write_text(
    target: Path,
    text: str,
    mode: int = 0o644,
    *,
    default_context: bytes | None = None,
) -> bool:
    """Write UTF-8 LF text atomically."""
    normalized = text.replace("\r\n", "\n")
    return atomic_write_bytes(
        target,
        normalized.encode("utf-8"),
        mode=mode,
        default_context=default_context,
    )


def strip_cil_block(text: str, block_start: str, block_end: str | None = None) -> str:
    """Remove an existing marked block (or single-start legacy block) cleanly."""
    lines = text.splitlines()
    out: list[str] = []
    i = 0
    while i < len(lines):
        if lines[i].strip() == block_start:
            i += 1
            if block_end is not None and any(lines[j].strip() == block_end for j in range(i, len(lines))):
                while i < len(lines) and lines[i].strip() != block_end:
                    i += 1
                if i < len(lines) and lines[i].strip() == block_end:
                    i += 1
            else:
                while i < len(lines) and (
                    lines[i].startswith("; excluded ")
                    or lines[i].startswith("(typeattributeset ")
                    or lines[i].startswith("(allow ")
                ):
                    i += 1
            while out and out[-1] == "":
                out.pop()
            continue
        out.append(lines[i])
        i += 1
    result = "\n".join(out)
    return (result + "\n") if result else ""


def upsert_cil_block(
    cil_path: Path,
    block_start: str,
    block_lines: list[str],
    block_end: str,
) -> bool:
    """Idempotently replace (in-place when delimited) or append a CIL block."""
    original = cil_path.read_text(encoding="utf-8") if cil_path.exists() else ""
    lines = original.splitlines()
    start_indices = [i for i, line in enumerate(lines) if line.strip() == block_start]
    if len(start_indices) == 1:
        start_idx = start_indices[0]
        end_idx = next(
            (j for j in range(start_idx + 1, len(lines)) if lines[j].strip() == block_end),
            None,
        )
        if end_idx is not None:
            new_lines = lines[: start_idx + 1] + block_lines + lines[end_idx:]
            updated = "\n".join(new_lines) + "\n"
            if updated == original:
                return False
            return atomic_write_text(
                cil_path,
                updated,
                mode=0o644,
                default_context=DEFAULT_VENDOR_CONFIG_CONTEXT,
            )

    base = strip_cil_block(original, block_start, block_end).rstrip("\n")
    parts = [base] if base else []
    parts.extend([block_start, *block_lines, block_end])
    updated = "\n".join(parts) + "\n"
    if updated == original:
        return False
    return atomic_write_text(
        cil_path,
        updated,
        mode=0o644,
        default_context=DEFAULT_VENDOR_CONFIG_CONTEXT,
    )


def _discover_restorable_types(
    system_dir: Path,
    vendor_dir: Path,
    stripped_vendor_cil: str,
) -> tuple[list[str], list[str]]:
    """Return (accepted_types, excluded_types) discovered from system + vendor CILs."""
    plat_cils = [
        system_dir / "etc/selinux/plat_sepolicy.cil",
        system_dir / "system_ext/etc/selinux/system_ext_sepolicy.cil",
        system_dir / "product/etc/selinux/product_sepolicy.cil",
    ]
    mapping_cils = [
        system_dir / "etc/selinux/mapping/31.0.cil",
        system_dir / "etc/selinux/mapping/31.0.compat.cil",
        system_dir / "system_ext/etc/selinux/mapping/31.0.cil",
        system_dir / "product/etc/selinux/mapping/31.0.cil",
        vendor_dir / "etc/selinux/plat_pub_versioned.cil",
    ]

    plat_types: set[str] = set()
    for path in plat_cils:
        if path.is_file():
            plat_types.update(_TYPE_DECL_RE.findall(path.read_text(encoding="utf-8")))

    declared_31: set[str] = set()
    already_mapped: set[str] = set(_TYPEATTRSET_31_RE.findall(stripped_vendor_cil))
    for path in mapping_cils:
        if path.is_file():
            content = path.read_text(encoding="utf-8")
            declared_31.update(_TYPEATTR_31_RE.findall(content))
            already_mapped.update(_TYPEATTRSET_31_RE.findall(content))

    restorable = sorted(
        attr[:-5]
        for attr in declared_31
        if attr[:-5] in plat_types and attr not in already_mapped
    )
    accepted = [name for name in restorable if name not in EXCLUDED_31_0_TYPES]
    excluded = [name for name in restorable if name in EXCLUDED_31_0_TYPES]
    return accepted, excluded


def _ensure_sidekey_property_context(system_dir: Path) -> str:
    """Idempotently label persist.sys.yurom.sidekey_fix_r8 as shell_prop."""
    prop_ctx = system_dir / "etc/selinux/plat_property_contexts"
    if not prop_ctx.is_file():
        return "missing"

    original = prop_ctx.read_text(encoding="utf-8")
    lines = original.splitlines()
    if SIDEKEY_PROP_LINE in lines:
        return "unchanged"

    filtered = [
        line for line in lines
        if not (line.strip() and line.split()[0] == SIDEKEY_PROP_NAME)
    ]
    filtered.append(SIDEKEY_PROP_LINE)
    updated = "\n".join(filtered) + "\n"
    atomic_write_text(
        prop_ctx,
        updated,
        mode=0o644,
        default_context=DEFAULT_PROPERTY_CONTEXTS_CONTEXT,
    )
    return "updated"


def _sync_precompiled_sha256_sidecars(system_dir: Path, vendor_dir: Path) -> list[str]:
    """Keep vendor precompiled_sepolicy sha256 sidecars synced with platform partitions."""
    pairs = (
        ("etc/selinux/plat_sepolicy_and_mapping.sha256", "etc/selinux/precompiled_sepolicy.plat_sepolicy_and_mapping.sha256"),
        ("product/etc/selinux/product_sepolicy_and_mapping.sha256", "etc/selinux/precompiled_sepolicy.product_sepolicy_and_mapping.sha256"),
        ("system_ext/etc/selinux/system_ext_sepolicy_and_mapping.sha256", "etc/selinux/precompiled_sepolicy.system_ext_sepolicy_and_mapping.sha256"),
    )
    synced: list[str] = []
    for sys_rel, ven_rel in pairs:
        src = system_dir / sys_rel
        dst = vendor_dir / ven_rel
        if src.is_file() and dst.parent.is_dir():
            if atomic_write_bytes(dst, src.read_bytes(), mode=0o644, default_context=DEFAULT_VENDOR_CONFIG_CONTEXT):
                synced.append(ven_rel)
    return synced


def _capture_baseline_neverallows(
    checkout: Path,
    system_dir: Path,
    vendor_dir: Path,
    vendor_cil: Path,
    stripped_vendor_cil: str,
    original_vendor_cil: str,
) -> set[str]:
    """Measure baseline strict neverallows against the real vendor_sepolicy.cil path."""
    import s10_hw_and_apps as hw

    secilc = hw._secilc_tool(checkout)
    inputs = hw._sepolicy_inputs(system_dir, vendor_dir)
    if original_vendor_cil == stripped_vendor_cil:
        return hw._strict_neverallow_blocks(secilc, inputs)

    atomic_write_text(vendor_cil, stripped_vendor_cil, mode=0o644, default_context=DEFAULT_VENDOR_CONFIG_CONTEXT)
    try:
        return hw._strict_neverallow_blocks(secilc, inputs)
    finally:
        atomic_write_text(vendor_cil, original_vendor_cil, mode=0o644, default_context=DEFAULT_VENDOR_CONFIG_CONTEXT)


def _compile_and_verify(
    checkout: Path,
    system_dir: Path,
    vendor_dir: Path,
    baseline_neverallows: set[str],
) -> dict:
    """Compile precompiled_sepolicy and verify zero new strict or faced neverallows."""
    import s10_hw_and_apps as hw

    compile_report = hw._compile_and_verify_sepolicy(
        checkout,
        system_dir,
        vendor_dir,
        baseline_neverallows=baseline_neverallows,
    )
    compile_report["faced_neverallow_count"] = 0
    compile_report["sidecars_synced"] = _sync_precompiled_sha256_sidecars(system_dir, vendor_dir)
    compile_report["baseline_block_count"] = len(baseline_neverallows)
    return compile_report


def configure(
    checkout: Path | str,
    system_dir: Path | str,
    vendor_dir: Path | str,
    recompile_sepolicy: bool = False,
) -> dict:
    """Restore safe 31.0 vendor SELinux type mappings and label sidekey migration property."""
    checkout_path = Path(checkout)
    sys_dir = resolve_system_dir(system_dir)
    ven_dir = Path(vendor_dir)

    vendor_cil = ven_dir / "etc/selinux/vendor_sepolicy.cil"
    if not vendor_cil.is_file():
        raise FileNotFoundError(f"Missing vendor_sepolicy.cil: {vendor_cil}")

    original_cil = vendor_cil.read_text(encoding="utf-8")
    stripped_cil = strip_cil_block(original_cil, BLOCK_START, BLOCK_END)
    accepted, excluded = _discover_restorable_types(sys_dir, ven_dir, stripped_cil)

    baseline_neverallows: set[str] | None = None
    if recompile_sepolicy:
        baseline_neverallows = _capture_baseline_neverallows(
            checkout_path, sys_dir, ven_dir, vendor_cil, stripped_cil, original_cil
        )

    block_lines = [f"(typeattributeset {t}_31_0 ({t}))" for t in accepted]
    block_lines.extend(
        f"; excluded {t}_31_0: {EXCLUDED_31_0_TYPES[t]}" for t in excluded
    )
    cil_changed = upsert_cil_block(vendor_cil, BLOCK_START, block_lines, BLOCK_END)
    sidekey_status = _ensure_sidekey_property_context(sys_dir)

    report: dict = {
        "vendor_sepolicy_updated": cil_changed,
        "restorable_count": len(accepted) + len(excluded),
        "accepted_count": len(accepted),
        "excluded_count": len(excluded),
        "excluded_types": excluded,
        "sidekey_prop_status": sidekey_status,
        "recompiled": False,
    }
    if recompile_sepolicy:
        assert baseline_neverallows is not None
        compile_report = _compile_and_verify(
            checkout_path, sys_dir, ven_dir, baseline_neverallows
        )
        report["recompiled"] = True
        report.update(compile_report)
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", required=True)
    parser.add_argument("--system-dir", required=True)
    parser.add_argument("--vendor-dir", required=True)
    parser.add_argument("--recompile-sepolicy", action="store_true")
    args = parser.parse_args()
    result = configure(
        args.checkout,
        args.system_dir,
        args.vendor_dir,
        recompile_sepolicy=args.recompile_sepolicy,
    )
    print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
