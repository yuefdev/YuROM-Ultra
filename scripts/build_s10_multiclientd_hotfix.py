#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Build the TWRP ZIPs that add (and remove) the stock multiclientd rules in the released S10 vendor policy."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import zipfile
from s10_models import MODELS, layout_for
from s10_multiclientd_policy import MARKER, POLICY, block

ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "target/beyond1lte/oneui9/installer/multiclientd-hotfix"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def file_digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def released_policy(model, vendor):
    """Read the released policy file out of the complete vendor image without mounting it."""
    expected = layout_for(model)["partitions"]["vendor"]["bytes"]
    if not vendor.is_file() or vendor.stat().st_size != expected:
        raise ValueError(f"{model}: a complete vendor image of {expected} bytes is required")
    with vendor.open("rb") as stream:
        head = stream.read(2048)
    if head[1080:1082] != b"\x53\xef":
        raise ValueError(f"{model}: the vendor image is not ext4")
    data = subprocess.run(["debugfs", "-R", f"cat /{POLICY}", str(vendor)], check=True,
                          capture_output=True).stdout
    if not data.endswith(b"\n") or MARKER.encode() in data:
        raise ValueError(f"{model}: the vendor policy is not the released file")
    return data


def build(entries, output, version, records, mode):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,47}", version):
        raise ValueError("Invalid hotfix version")
    if mode not in ("apply", "revert"):
        raise ValueError("Invalid mode")
    if output.exists() or not output.parent.is_dir():
        raise ValueError("Use a new ZIP in an existing output directory")
    if not records.is_dir() or records.resolve().is_relative_to(ROOT):
        raise ValueError("Use an existing external records directory")
    if sorted(entries) != sorted(MODELS):
        raise ValueError("One entry for each registered S10 model is required")
    rules = block()
    service = (INSTALLER / "03-s10-display-defaults-fix.rc").read_bytes()
    table, summary = [], {}
    for model in sorted(entries):
        original = released_policy(model, entries[model])
        patched = original + rules
        device = MODELS[model]["device"]
        sectors = layout_for(model)["partitions"]["vendor"]["bytes"] // 512
        table.append("\t".join((model, device, device.removesuffix("lte"), str(sectors), digest(original),
                                digest(patched), str(len(original)), digest(rules), digest(service))) + "\n")
        summary[model] = {"device": device, "sectors": sectors, "released_policy_sha256": digest(original),
                          "patched_policy_sha256": digest(patched), "released_policy_bytes": len(original),
                          "vendor_image_sha256": file_digest(entries[model])}
    temporary = output.with_name(output.name + ".partial")
    if temporary.exists():
        raise ValueError("A previous partial ZIP must be investigated first")
    with zipfile.ZipFile(temporary, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        info = zipfile.ZipInfo("META-INF/com/google/android/update-binary", (2026, 1, 1, 0, 0, 0))
        info.create_system = 3
        info.external_attr = 0o100755 << 16
        archive.writestr(info, (INSTALLER / "update-binary").read_bytes())
        archive.writestr("META-INF/com/google/android/updater-script", "# Installation is implemented by update-binary.\n")
        archive.writestr("artisan/mode", mode + "\n")
        archive.writestr("artisan/hotfix.tsv", "".join(table))
        archive.writestr("artisan/multiclientd.cil", rules)
        archive.writestr("artisan/display.rc", service)
        archive.writestr("artisan/manifest.json", json.dumps({
            "schema": 1, "rom": "YuROM Ultra", "version": version, "mode": mode, "policy": POLICY,
            "display_service": "etc/init/03-s10-display-defaults-fix.rc",
            "fixes": ["Calls, IMS and carrier registration fail because the telephony clients may not connect to multiclientd",
                      "S10 display defaults (camera cutout, FHD mode) are never applied because the init shell domain cannot run them"],
            "device_call_tested": False, "device_display_tested": False, "models": summary}, indent=2) + "\n")
        archive.writestr("INSTALL.md", (INSTALLER / "INSTALL.md").read_bytes())
    with zipfile.ZipFile(temporary) as archive:
        if archive.testzip() is not None or len(archive.namelist()) != len(set(archive.namelist())):
            raise RuntimeError("The packed hotfix ZIP is corrupt")
    os.rename(temporary, output)
    checksum = file_digest(output)
    output.with_suffix(output.suffix + ".sha256").write_text(checksum + "  " + output.name + "\n")
    report = {"zip_file": output.name, "zip_bytes": output.stat().st_size, "zip_sha256": checksum,
              "mode": mode, "models": summary}
    with (records / f"hotfix-package-{mode}.json").open("x") as stream:
        json.dump(report, stream, indent=2)
        stream.write("\n")
    print(json.dumps({"zip": str(output), "bytes": output.stat().st_size, "sha256": checksum}, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--entry", nargs=2, action="append", metavar=("MODEL", "VENDOR_IMAGE"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--records", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--mode", choices=("apply", "revert"), default="apply")
    args = parser.parse_args()
    build({model: Path(vendor) for model, vendor in args.entry}, args.output, args.version, args.records, args.mode)
