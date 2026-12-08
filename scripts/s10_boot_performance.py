#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Stage the checksum-pinned S10 boot performance profile and oneshot service."""

import argparse
import hashlib
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAYLOAD = ROOT / "target/beyond1lte/oneui9/performance"
FILES = {
    "etc/init/02-s10-performance.rc": "02-s10-performance.rc",
    "etc/init/05-s10-performance-state.rc": "05-s10-performance-state.rc",
    "etc/s10-performance-profile.sh": "s10-performance-profile.sh",
}

ALLOWED_BOOT_SHAS_BY_MODEL = {
    "SM-G970F": (
        "d90f5ccf69955a3a65dbd6a37c0dac7beea17ad04a26d15c4c6d80a1cd57a681",  # R37 r8 clean root-free standard boot
        "e9e650d6b1f204ce7d81404448e3d5e0fc5c4a96832c2c3e57d055554dc27dc9",  # R37 r8 KernelSU-Next 3.4.2 boot
        "217aaeaacbee25e4f756dfc22843b1f49961d67303f085b787754958be222ce4",  # R37 r7 clean root-free standard boot
        "528ffa6db21638e5d1cc3934b0aca2dbb700c4966aed1c1e671e4839b2e27e08",  # R37 r7 KernelSU-Next 3.4.2 boot
        "ef5293c6d9edbca891d2f0887901eabd09e88a0e3c13e03325940fe36f3be7fb",
        "225638a02f691a47be7a248d267a85c349ede1362d1c2147253768b1284dfeb4",
        "f77a2dad04eda7aab5595fb72d25a525807d4c8420d8bc4731e212573dd318f8",
    ),
    "SM-G973F": (
        "5aad17f676658da63d93c529b12f1ba2b54b4b5124f1042c251d6902a8c2ee84",  # R37 r8 clean root-free standard boot
        "dec477537a1fbd7d8a31aeb7c63a53ea56d4f33467bd64f62e89ab6379256b4a",  # R37 r8 KernelSU-Next 3.4.2 boot
        "6391318e140ee78dba895fa64a366c5292a9cfc8c93ed34bab56f11b82961da3",  # R37 r7 clean root-free standard boot
        "6fbda640bbacf979e1cc7016223702c13a6fdc528a3b72d7177d6ffeca3ebc19",  # R37 r7 KernelSU-Next 3.4.2 boot
        "2979c0efe7ad7c2c63c792e6a4e7ca1676387a78588f8bdf12a90c723d1b5fcc",
        "08fa08fb43f0ea7a6e8f2f496edb5486ac12473cbe12ecb6860bf2edf8d843f3",
        "c400ec8fc406fc22992b434d8b5da3ab1ec732a8daa4b6491f2e57d38cd17f10",
        "cd8e07515f8e8a364ca64be9e0c5bfbe4b1058542ed763aa487adee983993cf4",
    ),
    "SM-G975F": (
        "e8f3cda8b8c25d2c7454ce93159345ff6dcd1d8733461bf76ed36c71dbc7f9bb",  # R37 r8 clean root-free standard boot
        "6c520f25eb46d99016605fd229d213fa548699ff2fcce35ed6f5979143743fd8",  # R37 r8 KernelSU-Next 3.4.2 boot
        "d9e019a4e4d67ef0990dc6fc8dbb9094c2068761f0d77694eba58f442302f3dd",  # R37 r7 clean root-free standard boot
        "e5bbea13d6dbc3250ca3803c0d7b6f70e32a74fe85fed23003b48603c38d106f",  # R37 r7 KernelSU-Next 3.4.2 boot
        "cbd3cf225457525176e53083e02ec216239e59e5f2542c3621ccff30b6cac088",
        "accafc6eb76922daa67d6ed74df525ff86ffd0b28f944a97383e2801a0ea2fa5",
        "e45df08d6b2f1bb89baa100398690649ea610270987ac7cf41d2c3118f3c61be",
    ),
}


def _resolved_allowed_shas(model, boot_sha, allowed_boot_shas=None):
    extra = ALLOWED_BOOT_SHAS_BY_MODEL.get(model, ()) if allowed_boot_shas is None else tuple(allowed_boot_shas)
    merged = list(dict.fromkeys((boot_sha, *extra)))
    for item in merged:
        if len(item) != 64 or any(c not in "0123456789abcdef" for c in item):
            raise RuntimeError("A valid 64-char hex boot SHA256 is required")
    return merged


def configure_performance_control(vendor, model, boot_sha, label, allowed_boot_shas=None, replace=False):
    from s10_models import MODELS
    if model not in MODELS or len(boot_sha) != 64 or any(c not in "0123456789abcdef" for c in boot_sha):
        raise RuntimeError("A registered model and full boot SHA256 are required")
    allowed = _resolved_allowed_shas(model, boot_sha, allowed_boot_shas)
    name = "etc/s10-performance-control.json"
    target = vendor / name
    if target.exists() and not replace:
        raise RuntimeError("Unexpected existing adaptive performance profile")
    target.write_text(json.dumps({"schema": 1, "model": model, "boot_sha256": boot_sha,
                                  "allowed_boot_sha256": allowed,
                                  "maximum_undervolt_percent": 3, "controller": "local-thermal-load-battery"}, indent=2) + "\n")
    os.chown(target, 0, 0)
    os.chmod(target, 0o644)
    os.setxattr(target, "security.selinux", label)
    return {name: {"sha256": hashlib.sha256(target.read_bytes()).hexdigest(), "uid": 0, "gid": 0,
                   "mode": "0644", "selinux": label.rstrip(b"\0").decode()}}


def boot_sha_for(model, kernel=None):
    from s10_models import MODELS, layout_for
    if model not in MODELS:
        raise RuntimeError("A registered Exynos S10 model is required")
    boot_sha = "99bf2e7d589f9907e47861e1c8755264e32c39c108467b497f638aa93b4b7f10"
    if kernel and kernel.get("magisk"):
        # These offline-verified derivations preserve the complete custom kernel and FBE fstab.
        pins = {
            "SM-G970F": ("ef5293c6d9edbca891d2f0887901eabd09e88a0e3c13e03325940fe36f3be7fb", "f77a2dad04eda7aab5595fb72d25a525807d4c8420d8bc4731e212573dd318f8"),
            "SM-G973F": (boot_sha, "cd8e07515f8e8a364ca64be9e0c5bfbe4b1058542ed763aa487adee983993cf4"),
            "SM-G975F": ("cbd3cf225457525176e53083e02ec216239e59e5f2542c3621ccff30b6cac088", "e45df08d6b2f1bb89baa100398690649ea610270987ac7cf41d2c3118f3c61be"),
        }
        magisk = kernel["magisk"]
        version = magisk.get("version")
        apk_sha = "e0d32d2123532860f97123d927b1bb86c4e08e6fd8a48bfc6b5bee0afae9ebd5"
        if version == "31.1":
            # Verified R37 ramdisk-only derivation of the installed OC boot.
            # Other models still require their own independently verified images.
            pins = {
                "SM-G973F": ("2979c0efe7ad7c2c63c792e6a4e7ca1676387a78588f8bdf12a90c723d1b5fcc",
                             "c400ec8fc406fc22992b434d8b5da3ab1ec732a8daa4b6491f2e57d38cd17f10"),
            }
            apk_sha = "89cefac0a318afa39fb3880c45c87b036c05bc1ebf02a7a715b7f8d7c26ac6e7"
        if model not in pins:
            raise RuntimeError("An independently verified model-specific Magisk boot is required")
        original, rooted = pins[model]
        boot = kernel.get("images", {}).get("boot.img", {})
        if (kernel.get("model") != model or boot.get("sha256") != rooted
                or boot.get("size") != layout_for(model)["partitions"]["boot"]["bytes"]
                or version not in ("30.7", "31.1") or magisk.get("unrooted_boot_sha256") != original
                or magisk.get("apk_sha256") != apk_sha
                or any(magisk.get(key) is not True for key in (
                    "kernel_bytes_unchanged", "boot_header_unchanged", "fstab_unchanged", "encryption_preserved"))):
            raise RuntimeError("An independently verified model-specific Magisk boot is required")
        return rooted
    if model != "SM-G973F":
        if (model not in MODELS or not kernel or kernel.get("model") != model
                or kernel.get("performance_source_patch_sha256") != "6d353b6bc4d6af95d4ef9215f2b80825593dddfb2ac66efffdd38bca6ab654e5"
                or kernel.get("performance_profile") != {"cpu_oc_target_khz": 3016000, "gpu_oc_target_khz": 806000, "cluster_oc_requested": True}
                or kernel["images"]["boot.img"]["size"] != layout_for(model)["partitions"]["boot"]["bytes"]):
            raise RuntimeError("The model's reviewed OC source and complete boot image are required")
        boot_sha = kernel["images"]["boot.img"]["sha256"]
    return boot_sha


def configure_boot_performance(vendor, reference_vendor=None, model="SM-G973F", kernel=None,
                               allowed_boot_shas=None, replace=False):
    boot_sha = boot_sha_for(model, kernel)
    allowed = _resolved_allowed_shas(model, boot_sha, allowed_boot_shas)
    reference = (reference_vendor or vendor) / "etc/init/init.exynos9820.rc"
    label = os.getxattr(reference, "security.selinux")
    if not replace:
        for name in FILES:
            if (vendor / name).exists():
                raise RuntimeError(f"Unexpected existing S10 boot performance file: {name}")
    files = {}
    for name, source in FILES.items():
        target = vendor / name
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = (PAYLOAD / source).read_bytes()
        if source.endswith(".sh"):
            payload = (
                payload.replace(b"SM-G973F", model.encode())
                .replace(b"99bf2e7d589f9907e47861e1c8755264e32c39c108467b497f638aa93b4b7f10", boot_sha.encode())
                .replace(b'ALLOWED_BOOT_SHAS=""', b'ALLOWED_BOOT_SHAS="' + " ".join(allowed).encode() + b'"')
            )
        target.write_bytes(payload)
        os.chown(target, 0, 0)
        os.chmod(target, 0o644)
        os.setxattr(target, "security.selinux", label)
        files[name] = {"sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
                       "uid": 0, "gid": 0, "mode": "0644",
                       "selinux": label.rstrip(b"\0").decode()}
    files.update(configure_performance_control(vendor, model, boot_sha, label,
                                               allowed_boot_shas=allowed, replace=replace))
    return {"files": files, "inputs": {}, "trigger": "sys.boot_completed=1",
            "service": "vendor.s10-performance", "oneshot": True,
            "kernel_sha256": boot_sha, "allowed_boot_sha256": allowed,
            "voltage_margin_percent": -3, "m4_ceiling_khz": 3016000,
            "interrupted_application_disables_future_attempts": True,
            "charging_state_changed": False, "device_boot_tested": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stock-vendor", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    records = Path(os.environ.get("ARTISANROM_RECORDS_DIR", ROOT.parent / "ArtisanROM_records")).resolve()
    args.output = args.output.resolve()
    if records.is_relative_to(ROOT.resolve()) or not args.output.is_relative_to(records):
        parser.error("The bundle must be below the external records directory.")
    if args.output.is_relative_to(ROOT.resolve()):
        parser.error("The bundle must not be inside the source checkout.")
    if args.output.exists() or not args.output.parent.is_dir():
        parser.error("Use a new bundle directory under an existing parent.")
    args.output.mkdir()
    metadata = configure_boot_performance(args.output, args.stock_vendor)
    with (args.output / "manifest.json").open("x") as output:
        json.dump(metadata, output, indent=2)
        output.write("\n")
    print(json.dumps(metadata, indent=2))


if __name__ == "__main__":
    main()
