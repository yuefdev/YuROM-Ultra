#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Build and natively install the Exynos S10/S10+ HIDL 2.0 Sensors MultiHAL HRM/SpO2 wrapper."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile

from s10_face_unlock import ROOT, READ_ONLY_REL
import s10_hw_and_apps as hw
from s10_models import digest

HRM_MODELS = ("SM-G973F", "SM-G975F")
SUBHAL_SRC_DIR = "target/beyond1lte/oneui9/hrm-subhal"
STOCK_LIBHR_REL = "out/inputs/sm-g975f-hwc2/tree/system/lib64/libhr.so"
STOCK_LIBHR_SHA256 = "f56453458e52f4e2048697c62d142601b4376b34cc3b12c9c7f9aa6d88e6fb3f"

VENDOR_BIO_SO = "lib64/sensors.bio.so"
VENDOR_HRM_SO = "lib64/sensors.hrm.so"
VENDOR_LIBHR_SO = "lib64/libhr.so"
VENDOR_HALS_CONF = "etc/sensors/hals.conf"
HALS_CONF_BIO_LINE = "/system/vendor/lib64/sensors.bio.so"
HALS_CONF_HRM_LINE = "/system/vendor/lib64/sensors.hrm.so"

CIL_MARKER = "; YuROM: S10 HRM sub-HAL sysfs read rules"
CIL_LINES = (
    "(allow hal_sensors_default sysfs_ski_sensor_readable (dir (ioctl read getattr lock open watch watch_reads search)))",
    "(allow hal_sensors_default sysfs_ski_sensor_readable (file (ioctl read getattr lock map open watch watch_reads)))",
)
CIL_BLOCK = CIL_MARKER + "\n" + "\n".join(CIL_LINES) + "\n"

ALLOWED_VENDOR_NEEDED = frozenset({
    "android.hardware.sensors@2.0-ScopedWakelock.so",
    "libhidlbase.so",
    "libutils.so",
    "liblog.so",
    "libc.so",
    "libdl.so",
    "libm.so",
})
ALLOWED_LIBHR_NEEDED = frozenset({"libc.so", "libdl.so", "liblog.so", "libm.so"})


def _assert_not_read_only(checkout: Path, *paths: Path) -> None:
    ro_roots = (ROOT / READ_ONLY_REL, checkout / READ_ONLY_REL)
    for target in paths:
        resolved = target.resolve()
        for ro in ro_roots:
            if resolved.is_relative_to(ro.resolve()):
                raise ValueError(f"Refusing to mutate read-only reference tree: {target}")


def _assert_safe_under(path: Path, root: Path, label: str) -> None:
    if path.is_symlink():
        raise ValueError(f"Symlink not allowed for {label}: {path}")
    for parent in path.parents:
        if parent == root:
            break
        if parent.is_relative_to(root) and parent.is_symlink():
            raise ValueError(f"Symlink parent not allowed for {label}: {parent}")


def _clang_resource_include() -> Path:
    out = subprocess.check_output(["clang++", "--print-resource-dir"], text=True).strip()
    inc = Path(out) / "include"
    if not inc.is_dir():
        raise RuntimeError(f"Missing clang resource include directory: {inc}")
    return inc


def _read_dt_needed(elf_path: Path) -> list[str]:
    out = subprocess.check_output(["readelf", "-d", str(elf_path)], text=True)
    return re.findall(r"\(NEEDED\)\s+Shared library:\s+\[([^\]]+)\]", out)


def _resolve_link_libs(system: Path, vendor: Path) -> list[Path]:
    libc_dir = system / "lib64/bootstrap" if (system / "lib64/bootstrap/libc.so").is_file() else system / "lib64"
    libs = [
        vendor / "lib64/android.hardware.sensors@2.0-ScopedWakelock.so",
        system / "lib64/libhidlbase.so",
        system / "lib64/libutils.so",
        system / "lib64/liblog.so",
        libc_dir / "libc.so",
        libc_dir / "libdl.so",
        libc_dir / "libm.so",
    ]
    for dep in libs:
        if not dep.is_file():
            raise RuntimeError(f"Missing required link dependency for sensors.hrm.so: {dep}")
    return libs


def build_hrm_subhal_so(
    checkout: Path,
    system: Path,
    vendor: Path,
    *,
    host_test: bool = False,
    strip: bool = True,
) -> bytes:
    """Compile freestanding AArch64 Bionic vendor/lib64/sensors.hrm.so against target Android libs."""
    checkout, system, vendor = Path(checkout), Path(system), Path(vendor)
    src_dir = checkout / SUBHAL_SRC_DIR
    cpp = src_dir / "sensors_hrm.cpp"
    hdr = src_dir / "hidl_sensors_abi.h"
    for req in (cpp, hdr):
        if not req.is_file():
            raise FileNotFoundError(f"Missing HRM sub-HAL source file: {req}")

    link_libs = _resolve_link_libs(system, vendor)
    clang_inc = _clang_resource_include()

    with tempfile.TemporaryDirectory(prefix="s10-hrm-subhal-") as td:
        tmp = Path(td)
        obj = tmp / "sensors_hrm.o"
        out_so = tmp / "sensors.hrm.so"
        compile_cmd = [
            "clang++",
            "--target=aarch64-linux-android31",
            "-std=c++20",
            "-O2",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-c",
            "-fPIC",
            "-ffreestanding",
            "-fno-exceptions",
            "-fno-rtti",
            "-nostdlibinc",
            "-fvisibility=hidden",
            "-ffunction-sections",
            "-fdata-sections",
            "-isystem",
            str(clang_inc),
            f"-I{src_dir}",
        ]
        if host_test:
            compile_cmd.append("-DS10_HRM_HOST_TEST")
        compile_cmd.extend([str(cpp), "-o", str(obj)])
        subprocess.run(compile_cmd, check=True, capture_output=True, text=True)

        link_cmd = [
            "aarch64-linux-gnu-ld",
            "-shared",
            "-soname",
            "sensors.hrm.so",
            "--gc-sections",
            "--build-id=none",
            "--no-undefined",
            "-z",
            "max-page-size=4096",
            "-z",
            "common-page-size=4096",
            "-z",
            "relro",
            "-z",
            "now",
            str(obj),
            *map(str, link_libs),
            "-o",
            str(out_so),
        ]
        subprocess.run(link_cmd, check=True, capture_output=True, text=True)

        if strip and shutil.which("aarch64-linux-gnu-strip"):
            subprocess.run(["aarch64-linux-gnu-strip", "--strip-unneeded", str(out_so)], check=True)

        needed = _read_dt_needed(out_so)
        unexpected = sorted(set(needed) - ALLOWED_VENDOR_NEEDED)
        if unexpected:
            raise RuntimeError(f"sensors.hrm.so has unexpected DT_NEEDED entries: {unexpected}")

        exports = subprocess.check_output(["nm", "-D", "--defined-only", str(out_so)], text=True)
        if " T sensorsHalGetSubHal" not in exports:
            raise RuntimeError("Compiled sensors.hrm.so missing exported sensorsHalGetSubHal")

        payload = out_so.read_bytes()
        if payload[:6] != b"\x7fELF\x02\x01" or struct.unpack_from("<H", payload, 18)[0] != 183:
            raise RuntimeError("Compiled sensors.hrm.so is not a valid AArch64 ELF")
        return payload


def prepare_vendor_libhr_so(checkout: Path) -> bytes:
    """Validate pinned stock Samsung libhr.so and strip unused libandroid.so DT_NEEDED for vendor use."""
    src = Path(checkout) / STOCK_LIBHR_REL
    if src.is_symlink() or not src.is_file() or digest(src) != STOCK_LIBHR_SHA256:
        raise RuntimeError(f"Pinned stock libhr.so is required: {src}")
    with tempfile.TemporaryDirectory(prefix="s10-libhr-") as td:
        work = Path(td) / "libhr.so"
        shutil.copy2(src, work)
        subprocess.run(["patchelf", "--remove-needed", "libandroid.so", str(work)], check=True)
        needed = _read_dt_needed(work)
        unexpected = sorted(set(needed) - ALLOWED_LIBHR_NEEDED)
        if unexpected or "libandroid.so" in needed:
            raise RuntimeError(f"Vendored libhr.so has unexpected DT_NEEDED: {needed}")
        exports = subprocess.check_output(["nm", "-D", "--defined-only", str(work)], text=True)
        for sym in ("_Z14hrspo2_alg_extiiiPfS_S_S_Pifff", "_Z11reset_statei", "_Z11close_statev"):
            if f" T {sym}" not in exports:
                raise RuntimeError(f"Vendored libhr.so missing symbol {sym}")
        payload = work.read_bytes()
        if payload[:6] != b"\x7fELF\x02\x01" or struct.unpack_from("<H", payload, 18)[0] != 183:
            raise RuntimeError("Vendored libhr.so is not a valid AArch64 ELF")
        return payload


def patch_hals_conf(text: str, *, enable_hrm: bool) -> tuple[str, bool]:
    """Idempotently switch sensors.bio.so <-> sensors.hrm.so in /vendor/etc/sensors/hals.conf."""
    lines = text.splitlines()
    has_bio = HALS_CONF_BIO_LINE in lines
    has_hrm = HALS_CONF_HRM_LINE in lines
    if has_bio and has_hrm:
        raise ValueError("hals.conf must not list both sensors.bio.so and sensors.hrm.so")
    if enable_hrm:
        if has_hrm:
            return text, False
        if not has_bio:
            raise ValueError("hals.conf missing expected sensors.bio.so entry")
        updated = [HALS_CONF_HRM_LINE if ln == HALS_CONF_BIO_LINE else ln for ln in lines]
        return "\n".join(updated) + "\n", True
    if not has_hrm:
        return text, False
    updated = [HALS_CONF_BIO_LINE if ln == HALS_CONF_HRM_LINE else ln for ln in lines]
    return "\n".join(updated) + "\n", True


def patch_vendor_sepolicy_cil(text: str) -> tuple[str, bool]:
    """Idempotently allow hal_sensors_default to read sysfs_ski_sensor_readable (/sys/class/sensors/hrm_sensor/name)."""
    present = [line in text for line in CIL_LINES]
    has_marker = CIL_MARKER in text
    if all(present):
        return text, False
    if has_marker or any(present):
        raise ValueError("Partially patched vendor_sepolicy.cil for S10 HRM sub-HAL")
    prefix = text if (not text or text.endswith("\n")) else text + "\n"
    return prefix + CIL_BLOCK, True


def _detect_model(vendor: Path, explicit_model: str | None) -> str:
    if explicit_model:
        return explicit_model
    props = (vendor / "build.prop").read_text(encoding="utf-8")
    m = re.search(r"(?m)^ro\.product\.vendor\.model=(SM-G97[035]F)$", props)
    if not m:
        raise ValueError("Unable to determine Exynos S10 model from vendor/build.prop")
    return m.group(1)


def configure(
    checkout: Path,
    system: Path,
    vendor: Path,
    *,
    model: str | None = None,
    recompile_sepolicy: bool = True,
) -> dict:
    """Install sensors.hrm.so + vendored libhr.so + SELinux on SM-G973F/SM-G975F; keep SM-G970F clean."""
    checkout, system, vendor = Path(checkout), Path(system), Path(vendor)
    _assert_not_read_only(checkout, system, vendor)

    detected_model = _detect_model(vendor, model)
    hals_conf = vendor / VENDOR_HALS_CONF
    bio_so = vendor / VENDOR_BIO_SO
    hrm_so = vendor / VENDOR_HRM_SO
    libhr_so = vendor / VENDOR_LIBHR_SO
    cil_path = vendor / "etc/selinux/vendor_sepolicy.cil"

    for p, label in (
        (hals_conf, VENDOR_HALS_CONF),
        (bio_so, VENDOR_BIO_SO),
        (hrm_so, VENDOR_HRM_SO),
        (libhr_so, VENDOR_LIBHR_SO),
        (cil_path, "vendor_sepolicy.cil"),
    ):
        _assert_safe_under(p, vendor, label)

    changed: list[str] = []
    removed: list[str] = []

    if detected_model not in HRM_MODELS:
        # SM-G970F (S10e) has no MAX86915 HRM sensor: ensure no HRM sub-HAL files remain.
        for rel, target in ((VENDOR_HRM_SO, hrm_so), (VENDOR_LIBHR_SO, libhr_so)):
            if target.exists():
                target.unlink()
                removed.append(f"vendor/{rel}")
        if hals_conf.is_file():
            before = hals_conf.read_text(encoding="utf-8")
            after, conf_changed = patch_hals_conf(before, enable_hrm=False)
            if conf_changed:
                hw._install_bytes(hals_conf, after.encode("utf-8"), 0o644, hals_conf)
                changed.append(f"vendor/{VENDOR_HALS_CONF}")
        return {
            "schema": 1,
            "model": detected_model,
            "hrm_enabled": False,
            "changed": changed,
            "removed": removed,
            "sepolicy": None,
        }

    for required in (hals_conf, bio_so, cil_path):
        if not required.is_file():
            raise RuntimeError(f"Missing required vendor file for HRM sub-HAL: {required}")

    hals_before = hals_conf.read_text(encoding="utf-8")
    hals_after, hals_changed = patch_hals_conf(hals_before, enable_hrm=True)
    cil_before = cil_path.read_text(encoding="utf-8")
    cil_after, cil_changed = patch_vendor_sepolicy_cil(cil_before)

    hrm_bytes = build_hrm_subhal_so(checkout, system, vendor)
    libhr_bytes = prepare_vendor_libhr_so(checkout)

    for rel, dst, payload in (
        (VENDOR_HRM_SO, hrm_so, hrm_bytes),
        (VENDOR_LIBHR_SO, libhr_so, libhr_bytes),
    ):
        if not dst.is_file() or dst.stat().st_nlink != 1 or dst.read_bytes() != payload:
            hw._install_bytes(dst, payload, 0o644, bio_so, uid=0, gid=0)
            changed.append(f"vendor/{rel}")

    if hals_changed:
        hw._install_bytes(hals_conf, hals_after.encode("utf-8"), 0o644, hals_conf)
        changed.append(f"vendor/{VENDOR_HALS_CONF}")

    baseline_neverallows = None
    if recompile_sepolicy and cil_changed:
        secilc = hw._secilc_tool(checkout)
        baseline_neverallows = hw._strict_neverallow_blocks(secilc, hw._sepolicy_inputs(system, vendor))

    if cil_changed:
        hw._install_bytes(cil_path, cil_after.encode("utf-8"), 0o644, cil_path)
        changed.append("vendor/etc/selinux/vendor_sepolicy.cil")

    sepolicy_report = None
    if recompile_sepolicy and (cil_changed or not (vendor / "etc/selinux/precompiled_sepolicy").is_file()):
        sepolicy_report = hw._compile_and_verify_sepolicy(
            checkout, system, vendor, baseline_neverallows=baseline_neverallows
        )
        changed.append("vendor/etc/selinux/precompiled_sepolicy")

    return {
        "schema": 1,
        "model": detected_model,
        "hrm_enabled": True,
        "changed": changed,
        "removed": removed,
        "sensors_hrm_bytes": len(hrm_bytes),
        "sensors_hrm_sha256": hashlib.sha256(hrm_bytes).hexdigest(),
        "vendor_libhr_bytes": len(libhr_bytes),
        "vendor_libhr_sha256": hashlib.sha256(libhr_bytes).hexdigest(),
        "sepolicy": sepolicy_report,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path, default=ROOT)
    parser.add_argument("--candidate", type=Path)
    parser.add_argument("--system", type=Path)
    parser.add_argument("--vendor", type=Path)
    parser.add_argument("--model", choices=("SM-G970F", "SM-G973F", "SM-G975F"))
    parser.add_argument("--skip-sepolicy-compile", action="store_true")
    args = parser.parse_args()
    if args.candidate:
        system, vendor = args.candidate / "tree/system", args.candidate / "vendor"
    elif args.system and args.vendor:
        system, vendor = args.system, args.vendor
    else:
        parser.error("Pass either --candidate or both --system and --vendor")
    report = configure(
        args.checkout, system, vendor, model=args.model, recompile_sepolicy=not args.skip_sepolicy_compile
    )
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
