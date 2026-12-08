#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Configure /prism, /optics, /omr nofail mounts, OMC/CSC props, and SELinux rules."""
from __future__ import annotations

import argparse
from pathlib import Path
import re

from s10_sepolicy_31_mappings import (
    DEFAULT_PROPERTY_CONTEXTS_CONTEXT,
    DEFAULT_SYSTEM_FILE_CONTEXT,
    DEFAULT_VENDOR_CONFIG_CONTEXT,
    atomic_write_text,
    resolve_system_dir,
    upsert_cil_block,
)

PRISM_FSTAB_LINE = "/dev/block/by-name/prism\t/prism\text4\tro,nosuid,nodev,noatime\twait,nofail"
OPTICS_FSTAB_LINE = "/dev/block/by-name/optics\t/optics\text4\tro,nosuid,nodev,noatime\twait,nofail"
OMR_FSTAB_LINE = (
    "/dev/block/by-name/omr\t/omr\text4\t"
    "noatime,nosuid,nodev,noauto_da_alloc,discard,journal_checksum,data=ordered,errors=panic\t"
    "wait,check,nofail,latemount"
)

OMR_RC_CONTENT = (
    "# SPDX-License-Identifier: GPL-3.0-or-later\n"
    "# Mount /omr directly in post-fs so ro.crypto.state=encrypted stays intact.\n"
    "on post-fs\n"
    "    mkdir /omr 0771 system system\n"
    "    mount ext4 /dev/block/by-name/omr /omr noatime nosuid nodev noauto_da_alloc,discard,journal_checksum,data=ordered,errors=panic\n"
)

CSC_SCRIPT_CONTENT = """#!/system/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Populate Samsung CSC and OMC runtime properties without enabling data reset.

CODE=$(getprop ro.boot.carrierid)
if [ -z "$CODE" ]; then
    for mps in /efs/imei/mps_code.dat /mnt/vendor/efs/imei/mps_code.dat; do
        if [ -r "$mps" ]; then
            CODE=$(tr -d '\\r\\n\\000 ' < "$mps")
            [ -n "$CODE" ] && break
        fi
    done
fi

[ -n "$CODE" ] || exit 0
case "$CODE" in
    *[!A-Za-z0-9_-]*) exit 0 ;;
esac

[ -n "$(getprop ro.csc.sales_code)" ] || setprop ro.csc.sales_code "$CODE"
setprop ril.sales_code "$CODE"

CARRIER_DIR="/optics/configs/carriers/$CODE"
if [ -d "$CARRIER_DIR" ]; then
    setprop mdc.sys.omc_salescode "$CODE"
    setprop mdc.matched_code "$CODE"
    setprop persist.omc.sales_code "$CODE"
    if [ -d "$CARRIER_DIR/conf" ]; then
        setprop persist.sys.omc_path "$CARRIER_DIR/conf"
    else
        setprop persist.sys.omc_path "$CARRIER_DIR"
    fi
    if [ -d "$CARRIER_DIR/conf/system" ]; then
        ETC_DIR="$CARRIER_DIR/conf/system"
    elif [ -d "$CARRIER_DIR/conf" ]; then
        ETC_DIR="$CARRIER_DIR/conf"
    else
        ETC_DIR="$CARRIER_DIR"
    fi
    setprop persist.sys.omc_etcpath "$ETC_DIR"
    setprop mdc.system.path "$ETC_DIR"
    setprop mdc.system.nw_path "$ETC_DIR"
fi
"""

CSC_RC_CONTENT = (
    "# SPDX-License-Identifier: GPL-3.0-or-later\n"
    "# Populate CSC/OMC properties safely from bootloader carrierid or /efs/imei/mps_code.dat.\n"
    "on init && property:ro.boot.carrierid=*\n"
    "    setprop ro.csc.sales_code ${ro.boot.carrierid}\n"
    "    setprop ril.sales_code ${ro.boot.carrierid}\n"
    "\n"
    "service s10-csc-sales-code /system/bin/sh /system/etc/s10-csc-sales-code.sh\n"
    "    class core\n"
    "    user root\n"
    "    group root system\n"
    "    disabled\n"
    "    oneshot\n"
    "\n"
    "on post-fs\n"
    "    exec_start s10-csc-sales-code\n"
)

OMC_BLOCK_START = "; YuROM: OMC/CSC mounts and sec_system_init_shell rules"
OMC_BLOCK_END = "; YuROM: end OMC/CSC mounts and sec_system_init_shell rules"

OMC_SEPOLICY_RULES: list[str] = [
    "(allow init_31_0 omr_block_device (blk_file (ioctl read write getattr lock append map open watch watch_reads)))",
    "(allow init_31_0 block_device_31_0 (blk_file (ioctl read getattr lock map open watch watch_reads)))",
    "(allow init_31_0 omr_file_31_0 (dir (mounton getattr open read search)))",
    "(allow init_31_0 system_file_31_0 (dir (mounton)))",
    "(allow init_31_0 vendor_file_31_0 (dir (mounton)))",
    "(allow init_31_0 vendor_configs_file_31_0 (dir (mounton)))",
    "(allow sec_system_init_shell_31_0 toolbox_exec_31_0 (file (read getattr map execute execute_no_trans open)))",
    "(allow sec_system_init_shell_31_0 system_file_31_0 (file (read getattr open)))",
    "(allow sec_system_init_shell_31_0 system_file_31_0 (dir (search getattr open read)))",
    "(allow sec_system_init_shell_31_0 vendor_file_31_0 (dir (search getattr open read)))",
    "(allow sec_system_init_shell_31_0 vendor_configs_file_31_0 (dir (search getattr open read)))",
    "(allow sec_system_init_shell_31_0 vendor_configs_file_31_0 (file (read getattr open)))",
    "(allow sec_system_init_shell_31_0 carrier_file_31_0 (dir (search getattr open read)))",
    "(allow sec_system_init_shell_31_0 efs_file_31_0 (dir (search getattr)))",
    "(allow sec_system_init_shell_31_0 efs_file_31_0 (lnk_file (read getattr)))",
    "(allow sec_system_init_shell_31_0 imei_efs_file (dir (search getattr open read)))",
    "(allow sec_system_init_shell_31_0 imei_efs_file (file (read getattr open)))",
    "(allow sec_system_init_shell_31_0 property_socket_31_0 (sock_file (write)))",
    "(allow sec_system_init_shell_31_0 init_31_0 (unix_stream_socket (connectto)))",
    "(allow sec_system_init_shell_31_0 csc_prop_31_0 (property_service (set)))",
    "(allow sec_system_init_shell_31_0 csc_prop_31_0 (file (read getattr map open)))",
    "(allow sec_system_init_shell_31_0 radio_prop_31_0 (property_service (set)))",
    "(allow sec_system_init_shell_31_0 radio_prop_31_0 (file (read getattr map open)))",
]

PERSIST_OMC_SALES_CODE_PROP_NAME = "persist.omc.sales_code"
PERSIST_OMC_SALES_CODE_PROP_LINE = f"{PERSIST_OMC_SALES_CODE_PROP_NAME} u:object_r:csc_prop:s0"

_FSTAB_USERDATA_FBE_RE = re.compile(r"fileencryption=aes-256-xts:aes-256-cts:v2\b")


def _update_fstab(fstab_path: Path) -> bool:
    """Idempotently add /prism and /optics nofail entries while preserving userdata FBE v2."""
    original = fstab_path.read_text(encoding="utf-8")
    if "/data" in original and not _FSTAB_USERDATA_FBE_RE.search(original):
        raise ValueError(f"Expected FBE v2 userdata entry missing in {fstab_path}")

    desired_by_mnt = {
        "/prism": PRISM_FSTAB_LINE,
        "/optics": OPTICS_FSTAB_LINE,
    }
    lines = original.splitlines()
    if all(target in lines for target in desired_by_mnt.values()):
        return False

    filtered: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            parts = stripped.split()
            if len(parts) >= 2 and parts[1] in desired_by_mnt:
                continue
        filtered.append(line)

    insert_idx = next(
        (i for i, line in enumerate(filtered) if line.startswith("# VOLD:") or line.startswith("# Samsung ODE")),
        len(filtered),
    )
    while insert_idx > 0 and filtered[insert_idx - 1].strip() == "":
        insert_idx -= 1

    new_lines = (
        filtered[:insert_idx]
        + [PRISM_FSTAB_LINE, OPTICS_FSTAB_LINE]
        + filtered[insert_idx:]
    )
    updated = "\n".join(new_lines) + "\n"
    if updated == original:
        return False
    return atomic_write_text(
        fstab_path, updated, mode=0o644, default_context=DEFAULT_VENDOR_CONFIG_CONTEXT
    )


def _ensure_persist_omc_prop_context(system_dir: Path) -> str:
    """Label persist.omc.sales_code as csc_prop so sec_system_init_shell avoids default_prop."""
    prop_ctx = system_dir / "system_ext/etc/selinux/system_ext_property_contexts"
    if not prop_ctx.is_file():
        return "missing"

    original = prop_ctx.read_text(encoding="utf-8")
    lines = original.splitlines()
    if PERSIST_OMC_SALES_CODE_PROP_LINE in lines:
        return "unchanged"

    filtered = [
        line for line in lines
        if not (line.strip() and not line.lstrip().startswith("#") and line.split()[0] == PERSIST_OMC_SALES_CODE_PROP_NAME)
    ]
    filtered.append(PERSIST_OMC_SALES_CODE_PROP_LINE)
    atomic_write_text(
        prop_ctx,
        "\n".join(filtered) + "\n",
        mode=0o644,
        default_context=DEFAULT_PROPERTY_CONTEXTS_CONTEXT,
    )
    return "updated"


def configure(
    checkout: Path | str,
    system_dir: Path | str,
    vendor_dir: Path | str,
) -> dict:
    """Configure OMC/CSC fstab mounts, /omr nofail rc, sales code script/rc, and SELinux rules."""
    del checkout
    sys_dir = resolve_system_dir(system_dir)
    ven_dir = Path(vendor_dir)

    fstab_path = ven_dir / "etc/fstab.exynos9820"
    if not fstab_path.is_file():
        raise FileNotFoundError(f"Missing fstab.exynos9820: {fstab_path}")
    fstab_updated = _update_fstab(fstab_path)

    fstab_omr_path = ven_dir / "etc/fstab.omr"
    fstab_omr_removed = False
    if fstab_omr_path.is_file() or fstab_omr_path.is_symlink():
        fstab_omr_path.unlink()
        fstab_omr_removed = True

    omr_rc_path = ven_dir / "etc/init/09-yurom-omc-prism.rc"
    omr_rc_updated = atomic_write_text(
        omr_rc_path,
        OMR_RC_CONTENT,
        mode=0o644,
        default_context=DEFAULT_VENDOR_CONFIG_CONTEXT,
    )

    csc_script_path = sys_dir / "etc/s10-csc-sales-code.sh"
    csc_script_updated = atomic_write_text(
        csc_script_path,
        CSC_SCRIPT_CONTENT,
        mode=0o755,
        default_context=DEFAULT_SYSTEM_FILE_CONTEXT,
    )

    csc_rc_path = sys_dir / "etc/init/s10-csc-sales-code.rc"
    csc_rc_updated = atomic_write_text(
        csc_rc_path,
        CSC_RC_CONTENT,
        mode=0o644,
        default_context=DEFAULT_SYSTEM_FILE_CONTEXT,
    )

    prop_ctx_status = _ensure_persist_omc_prop_context(sys_dir)

    vendor_cil = ven_dir / "etc/selinux/vendor_sepolicy.cil"
    if not vendor_cil.is_file():
        raise FileNotFoundError(f"Missing vendor_sepolicy.cil: {vendor_cil}")
    cil_updated = upsert_cil_block(
        vendor_cil,
        OMC_BLOCK_START,
        OMC_SEPOLICY_RULES,
        OMC_BLOCK_END,
    )

    return {
        "fstab_updated": fstab_updated,
        "fstab_omr_removed": fstab_omr_removed,
        "omr_rc_updated": omr_rc_updated,
        "csc_script_updated": csc_script_updated,
        "csc_rc_updated": csc_rc_updated,
        "persist_omc_prop_status": prop_ctx_status,
        "vendor_sepolicy_updated": cil_updated,
        "omc_rules_count": len(OMC_SEPOLICY_RULES),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", required=True)
    parser.add_argument("--system-dir", required=True)
    parser.add_argument("--vendor-dir", required=True)
    args = parser.parse_args()
    print(configure(args.checkout, args.system_dir, args.vendor_dir))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
