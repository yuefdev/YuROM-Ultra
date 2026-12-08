#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Build the TWRP ZIP that restores the missing vendor root label of the released S10 images."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import zipfile
from s10_models import MODELS, layout_for

ROOT = Path(__file__).resolve().parents[1]
BLOCK = 4096
LABEL = b"u:object_r:vendor_file:s0\0"
EXT4_MAGIC_OFFSET, EXT4_UUID_OFFSET = 1080, 1128


def digest(data):
    return hashlib.sha256(data).hexdigest()


def file_digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def differing_blocks(original, fixed, chunk=1 << 20):
    """Return the 4 KiB block indexes where two same-sized images differ."""
    blocks = set()
    with original.open("rb") as first, fixed.open("rb") as second:
        offset = 0
        while True:
            left, right = first.read(chunk), second.read(chunk)
            if left != right:
                for index in range(0, max(len(left), len(right)), BLOCK):
                    if left[index:index + BLOCK] != right[index:index + BLOCK]:
                        blocks.add((offset + index) // BLOCK)
            if not left and not right:
                return sorted(blocks)
            offset += len(left)


def read_block(path, index):
    with path.open("rb") as stream:
        stream.seek(index * BLOCK)
        return stream.read(BLOCK)


def inspect(model, original, fixed):
    """Prove that the fixed image differs from the released one by exactly the root label block."""
    layout = layout_for(model)["partitions"]["vendor"]["bytes"]
    for path in (original, fixed):
        if not path.is_file() or path.stat().st_size != layout:
            raise ValueError(f"{model}: a complete vendor image of {layout} bytes is required")
    heads = []
    for path in (original, fixed):
        head = read_block(path, 0)
        if head[EXT4_MAGIC_OFFSET:EXT4_MAGIC_OFFSET + 2] != b"\x53\xef":
            raise ValueError(f"{model}: the vendor image is not ext4")
        heads.append(head[EXT4_UUID_OFFSET:EXT4_UUID_OFFSET + 16])
    if heads[0] != heads[1]:
        raise ValueError(f"{model}: the images belong to different filesystems")
    blocks = differing_blocks(original, fixed)
    if len(blocks) != 1:
        raise ValueError(f"{model}: the images must differ in exactly one 4 KiB block, found {len(blocks)}")
    before, after = read_block(original, blocks[0]), read_block(fixed, blocks[0])
    # The block also holds the first inodes of other vendor directories, which carry the same label.
    if after.count(LABEL) != before.count(LABEL) + 1:
        raise ValueError(f"{model}: the changed block must add exactly one vendor_file label")
    return {"model": model, "device": MODELS[model]["device"], "block": blocks[0], "uuid": heads[0].hex(),
            "sectors": layout // 512, "original_block_sha256": digest(before), "patched_block_sha256": digest(after),
            "patch": after, "original_vendor_sha256": file_digest(original), "fixed_vendor_sha256": file_digest(fixed)}


def build(entries, output, version, records):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,47}", version):
        raise ValueError("Invalid hotfix version")
    if output.exists() or not output.parent.is_dir():
        raise ValueError("Use a new ZIP in an existing output directory")
    if not records.is_dir() or records.resolve().is_relative_to(ROOT):
        raise ValueError("Use an existing external records directory")
    if sorted(entries) != sorted(MODELS):
        raise ValueError("One entry for each registered S10 model is required")
    inspected = {model: inspect(model, *paths) for model, paths in entries.items()}
    table, summary = [], {}
    for model in sorted(inspected):
        item = inspected[model]
        alias = item["device"].removesuffix("lte")
        table.append("\t".join((model, item["device"], alias, str(item["block"]), str(item["sectors"]), item["uuid"],
                                item["original_block_sha256"], item["patched_block_sha256"],
                                f"artisan/patches/{model}.bin")) + "\n")
        summary[model] = {key: value for key, value in item.items() if key != "patch"}
    installer = ROOT / "target/beyond1lte/oneui9/installer/vendor-label-hotfix"
    temporary = output.with_name(output.name + ".partial")
    if temporary.exists():
        raise ValueError("A previous partial ZIP must be investigated first")
    with zipfile.ZipFile(temporary, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        info = zipfile.ZipInfo("META-INF/com/google/android/update-binary", (2026, 1, 1, 0, 0, 0))
        info.create_system = 3
        info.external_attr = 0o100755 << 16
        archive.writestr(info, (installer / "update-binary").read_bytes())
        archive.writestr("META-INF/com/google/android/updater-script", "# Installation is implemented by update-binary.\n")
        archive.writestr("artisan/hotfix.tsv", "".join(table))
        for model in sorted(inspected):
            archive.writestr(f"artisan/patches/{model}.bin", inspected[model]["patch"])
        archive.writestr("artisan/manifest.json", json.dumps({"schema": 1, "rom": "YuROM Ultra", "version": version,
                                                              "fixes": "R32 vendor filesystem root without security.selinux",
                                                              "models": summary}, indent=2) + "\n")
        archive.writestr("INSTALL.md", (installer / "INSTALL.md").read_bytes())
    with zipfile.ZipFile(temporary) as archive:
        if archive.testzip() is not None or len(archive.namelist()) != len(set(archive.namelist())):
            raise RuntimeError("The packed hotfix ZIP is corrupt")
    os.rename(temporary, output)
    checksum = file_digest(output)
    output.with_suffix(output.suffix + ".sha256").write_text(checksum + "  " + output.name + "\n")
    report = {"zip_file": output.name, "zip_bytes": output.stat().st_size, "zip_sha256": checksum, "models": summary}
    with (records / "hotfix-package.json").open("x") as stream:
        json.dump(report, stream, indent=2)
        stream.write("\n")
    print(json.dumps({"zip": str(output), "bytes": output.stat().st_size, "sha256": checksum}, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--entry", nargs=3, action="append", metavar=("MODEL", "ORIGINAL", "FIXED"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--records", type=Path, required=True)
    parser.add_argument("--version", required=True)
    args = parser.parse_args()
    build({model: (Path(original), Path(fixed)) for model, original, fixed in args.entry},
          args.output, args.version, args.records)
