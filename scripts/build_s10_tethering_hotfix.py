#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Build the Apply and Revert TWRP ZIPs for the YuROM V35 R37 Hotspot + USB Tethering hotfix."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import zipfile

import s10_hw_and_apps as hw
from s10_models import MODELS, layout_for

ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "target/beyond1lte/oneui9/installer/tethering-hotfix"
DEFAULT_SYSTEM = ROOT / "out/candidates/yurom-sm-g973f-v35-r37-face/tree/system"

PROP_MARKER = b"# YuROM: S10 tethering and SoftAp properties"
CIL_MARKER = b"; YuROM: S10 tethering and SoftAp rules"

PROP_ADDITION = (
    PROP_MARKER + b"\n"
    b"vendor.wifiap.isolate              u:object_r:vendor_wifi_prop:s0\n"
    b"vendor.wifiap.sar                  u:object_r:vendor_wifi_prop:s0\n"
    b"vendor.wifiap.wps_state            u:object_r:vendor_wifi_prop:s0\n"
)

CIL_ADDITION = (
    CIL_MARKER + b"\n"
    b"(allow macloader exported_wifi_prop_31_0 (file (read getattr map open)))\n"
    b"(allow macloader exported_wifi_prop_31_0 (property_service (set)))\n"
    b"(allow hal_wifi_default exported_wifi_prop_31_0 (file (read getattr map open)))\n"
    b"(allow hal_wifi_hostapd_default vendor_wifi_prop (file (read getattr map open)))\n"
    b"(allow vendor_init exported_wifi_prop_31_0 (file (read getattr map open)))\n"
    b"(allow vendor_init exported_wifi_prop_31_0 (property_service (set)))\n"
)


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _debugfs_cat(vendor: Path, rel_path: str) -> bytes:
    res = subprocess.run(["debugfs", "-R", f"cat /{rel_path}", str(vendor)], capture_output=True)
    if res.returncode != 0 or not res.stdout:
        raise RuntimeError(f"Failed to read /{rel_path} from {vendor}: {res.stderr.decode(errors='replace')}")
    return res.stdout


def extract_released_state(model: str, vendor: Path) -> dict[str, bytes]:
    """Validate an R37 vendor image and extract baseline SELinux files without mounting."""
    expected = layout_for(model)["partitions"]["vendor"]["bytes"]
    if not vendor.is_file() or vendor.stat().st_size != expected:
        raise ValueError(f"{model}: a complete vendor image of {expected} bytes is required")
    with vendor.open("rb") as stream:
        head = stream.read(2048)
    if head[1080:1082] != b"\x53\xef":
        raise ValueError(f"{model}: the vendor image is not ext4")

    ls_softap = subprocess.run(["debugfs", "-R", "ls -l overlay/SoftapOverlay", str(vendor)],
                               capture_output=True, text=True, check=True).stdout
    if "SoftapOverlay.apk" not in ls_softap:
        raise ValueError(f"{model}: missing stock /overlay/SoftapOverlay/SoftapOverlay.apk")

    ls_teth = subprocess.run(["debugfs", "-R", "ls -l overlay", str(vendor)],
                             capture_output=True, text=True, check=True).stdout
    if "TetheringGoogleOverlay" in ls_teth:
        raise ValueError(f"{model}: vendor already carries TetheringGoogleOverlay")

    prop = _debugfs_cat(vendor, "etc/selinux/vendor_property_contexts")
    cil = _debugfs_cat(vendor, "etc/selinux/vendor_sepolicy.cil")
    plat_pub = _debugfs_cat(vendor, "etc/selinux/plat_pub_versioned.cil")
    precomp = _debugfs_cat(vendor, "etc/selinux/precompiled_sepolicy")
    if PROP_MARKER in prop or CIL_MARKER in cil:
        raise ValueError(f"{model}: vendor image is already patched with YuROM tethering rules")
    return {
        "prop": prop,
        "cil": cil,
        "plat_pub": plat_pub,
        "precomp": precomp,
    }


def build_tethering_overlay_apk(system_tree: Path) -> bytes:
    """Compile, zipalign, sign (v2/v3, no v4 idsig), and verify TetheringGoogleOverlay.apk."""
    tools = ROOT / "out/host-tools/android-sdk-36/build-tools/android-16"
    aapt2 = tools / "aapt2"
    zipalign = tools / "zipalign"
    apksigner_jar = tools / "lib/apksigner.jar"
    fw_res = system_tree / "framework/framework-res.apk"
    key = ROOT / "security/aosp_testkey.pk8"
    cert = ROOT / "security/aosp_testkey.x509.pem"
    src_dir = INSTALLER / "overlays/TetheringGoogleOverlay"

    for p in (aapt2, zipalign, apksigner_jar, fw_res, key, cert,
              src_dir / "AndroidManifest.xml", src_dir / "res/values/config.xml"):
        if not p.exists():
            raise FileNotFoundError(f"Missing required build input/tool: {p}")

    with tempfile.TemporaryDirectory(prefix="s10-teth-apk-") as td:
        td_path = Path(td)
        compiled = td_path / "compiled.zip"
        unaligned = td_path / "unaligned.apk"
        aligned = td_path / "aligned.apk"
        subprocess.run([str(aapt2), "compile", "--dir", str(src_dir / "res"), "-o", str(compiled)], check=True)
        subprocess.run([
            str(aapt2), "link",
            "--manifest", str(src_dir / "AndroidManifest.xml"),
            "-I", str(fw_res),
            "-o", str(unaligned),
            str(compiled),
        ], check=True)
        subprocess.run([str(zipalign), "-f", "-p", "4", str(unaligned), str(aligned)], check=True)
        subprocess.run([str(zipalign), "-c", "4", str(aligned)], check=True)
        subprocess.run([
            "java", "-jar", str(apksigner_jar), "sign",
            "--key", str(key), "--cert", str(cert),
            "--v4-signing-enabled", "false",
            str(aligned),
        ], check=True)
        subprocess.run(["java", "-jar", str(apksigner_jar), "verify", "--verbose", str(aligned)],
                       check=True, capture_output=True)
        res_dump = subprocess.check_output([str(aapt2), "dump", "resources", str(aligned)], text=True)
        for token in (r"swlan\d", r"usb\d", r"rndis\d", "config_tether_enable_bpf_offload"):
            if token not in res_dump:
                raise RuntimeError(f"Compiled TetheringGoogleOverlay missing expected token {token!r}")
        if re.search(r"\\\\d", res_dump):
            raise RuntimeError("Double-escaped regex backslash detected in TetheringGoogleOverlay")
        if not re.search(r"config_tether_enable_bpf_offload[\s\S]*?false", res_dump):
            raise RuntimeError("config_tether_enable_bpf_offload must resolve to false")
        return aligned.read_bytes()


def patch_and_compile_selinux(system_tree: Path, released: dict[str, bytes]) -> dict[str, bytes]:
    """Patch vendor_property_contexts & vendor_sepolicy.cil, check neverallows, and compile precompiled_sepolicy."""
    prop_orig = released["prop"]
    cil_orig = released["cil"]
    plat_pub = released["plat_pub"]

    prop_patched = (prop_orig if prop_orig.endswith(b"\n") else prop_orig + b"\n") + PROP_ADDITION
    cil_patched = (cil_orig if cil_orig.endswith(b"\n") else cil_orig + b"\n") + CIL_ADDITION

    secilc = hw._secilc_tool(ROOT)
    with tempfile.TemporaryDirectory(prefix="s10-teth-selinux-") as td:
        vdir = Path(td)
        vs = vdir / "etc/selinux"
        vs.mkdir(parents=True)
        (vs / "plat_pub_versioned.cil").write_bytes(plat_pub)
        (vs / "vendor_sepolicy.cil").write_bytes(cil_orig)
        inputs = hw._sepolicy_inputs(system_tree, vdir)
        base_neverallows = hw._strict_neverallow_blocks(secilc, inputs)

        (vs / "vendor_sepolicy.cil").write_bytes(cil_patched)
        after_neverallows = hw._strict_neverallow_blocks(secilc, inputs)
        new_neverallows = after_neverallows - base_neverallows
        faced_neverallows = {b for b in after_neverallows if "faced" in b}
        if new_neverallows or faced_neverallows:
            raise RuntimeError(f"SELinux neverallow regression: {sorted(new_neverallows or faced_neverallows)}")

        compiled = vdir / "precompiled_sepolicy"
        cmd = [secilc, "-m", "-M", "true", "-G", "-c", "31", "-f", "/dev/null", "-N", "-o", str(compiled)]
        cmd.extend(str(p) for p in inputs)
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(f"secilc -N failed: {res.stderr.strip()}")
        precomp_patched = compiled.read_bytes()

    return {
        "prop_patched": prop_patched,
        "cil_patched": cil_patched,
        "precomp_patched": precomp_patched,
    }


def _zip_info(name: str, mode: int = 0o100644) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0))
    info.create_system = 3
    info.external_attr = mode << 16
    return info


def build(entries: dict[str, Path], system_tree: Path, output: Path, version: str, records: Path, mode: str) -> None:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,47}", version):
        raise ValueError("Invalid hotfix version")
    if mode not in ("apply", "revert"):
        raise ValueError("Invalid mode")
    if output.exists() or not output.parent.is_dir():
        raise ValueError(f"Use a new ZIP in an existing output directory: {output}")
    if not records.is_dir() or records.resolve().is_relative_to(ROOT):
        raise ValueError(f"Use an existing external records directory: {records}")
    if sorted(entries) != sorted(MODELS):
        raise ValueError("One entry for each registered S10 model is required")

    baseline_by_model = {m: extract_released_state(m, entries[m]) for m in sorted(entries)}
    first_model = sorted(entries)[0]
    first = baseline_by_model[first_model]
    for m, state in baseline_by_model.items():
        for k in ("prop", "cil", "plat_pub", "precomp"):
            if state[k] != first[k]:
                raise ValueError(f"{m}: {k} differs from {first_model}; shared payload assumption violated")

    overlay_apk = build_tethering_overlay_apk(system_tree)
    rc_bytes = (INSTALLER / "11-s10-tethering.rc").read_bytes()
    patched = patch_and_compile_selinux(system_tree, first)

    orig_cil_h = digest(first["cil"])
    patch_cil_h = digest(patched["cil_patched"])
    orig_prop_h = digest(first["prop"])
    patch_prop_h = digest(patched["prop_patched"])
    orig_precomp_h = digest(first["precomp"])
    patch_precomp_h = digest(patched["precomp_patched"])
    overlay_h = digest(overlay_apk)
    rc_h = digest(rc_bytes)

    table, summary = [], {}
    for model in sorted(entries):
        device = MODELS[model]["device"]
        sectors = layout_for(model)["partitions"]["vendor"]["bytes"] // 512
        table.append("\t".join((
            model, device, device.removesuffix("lte"), str(sectors),
            orig_cil_h, patch_cil_h,
            orig_prop_h, patch_prop_h,
            orig_precomp_h, patch_precomp_h,
            overlay_h, rc_h,
        )) + "\n")
        summary[model] = {
            "device": device,
            "sectors": sectors,
            "vendor_image_sha256": file_digest(entries[model]),
            "released_cil_sha256": orig_cil_h,
            "patched_cil_sha256": patch_cil_h,
            "released_prop_sha256": orig_prop_h,
            "patched_prop_sha256": patch_prop_h,
            "released_precompiled_sepolicy_sha256": orig_precomp_h,
            "patched_precompiled_sepolicy_sha256": patch_precomp_h,
            "tethering_overlay_sha256": overlay_h,
            "tethering_rc_sha256": rc_h,
        }

    temporary = output.with_name(output.name + ".partial")
    if temporary.exists():
        raise ValueError(f"A previous partial ZIP must be investigated first: {temporary}")

    with zipfile.ZipFile(temporary, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        archive.writestr(_zip_info("META-INF/com/google/android/update-binary", 0o100755),
                         (INSTALLER / "update-binary").read_bytes())
        archive.writestr(_zip_info("META-INF/com/google/android/updater-script"),
                         b"# Installation is implemented by update-binary.\n")
        archive.writestr(_zip_info("artisan/mode"), (mode + "\n").encode())
        archive.writestr(_zip_info("artisan/hotfix.tsv"), "".join(table).encode())
        if mode == "apply":
            archive.writestr(_zip_info("artisan/TetheringGoogleOverlay.apk"), overlay_apk)
            archive.writestr(_zip_info("artisan/11-s10-tethering.rc"), rc_bytes)
            archive.writestr(_zip_info("artisan/vendor_property_contexts"), patched["prop_patched"])
            archive.writestr(_zip_info("artisan/vendor_sepolicy.cil"), patched["cil_patched"])
            archive.writestr(_zip_info("artisan/precompiled_sepolicy"), patched["precomp_patched"])
        else:
            archive.writestr(_zip_info("artisan/vendor_property_contexts"), first["prop"])
            archive.writestr(_zip_info("artisan/vendor_sepolicy.cil"), first["cil"])
            archive.writestr(_zip_info("artisan/precompiled_sepolicy"), first["precomp"])

        manifest = {
            "schema": 1,
            "rom": "YuROM Ultra V35 R37",
            "version": version,
            "mode": mode,
            "targets": [
                "overlay/TetheringGoogleOverlay/TetheringGoogleOverlay.apk",
                "etc/init/11-s10-tethering.rc",
                "etc/selinux/vendor_property_contexts",
                "etc/selinux/vendor_sepolicy.cil",
                "etc/selinux/precompiled_sepolicy",
            ],
            "fixes": [
                "Install static RRO for com.google.android.networkstack.tethering (S10 regexes, BPF offload disabled)",
                "Bind-mount stock /vendor/overlay/SoftapOverlay/SoftapOverlay.apk over donor S26 SoftapOverlay and SoftapOverlayQC at post-fs",
                "Allow macloader/hal_wifi_default/hal_wifi_hostapd_default/vendor_init WiFi/SoftAp properties and recompile precompiled_sepolicy",
            ],
            "host_verified_models": sorted(entries),
            "device_tested": False,
            "models": summary,
        }
        archive.writestr(_zip_info("artisan/manifest.json"), (json.dumps(manifest, indent=2) + "\n").encode())
        archive.writestr(_zip_info("INSTALL.md"), (INSTALLER / "INSTALL.md").read_bytes())

    with zipfile.ZipFile(temporary) as archive:
        if archive.testzip() is not None or len(archive.namelist()) != len(set(archive.namelist())):
            raise RuntimeError("The packed hotfix ZIP is corrupt")

    os.rename(temporary, output)
    checksum = file_digest(output)
    output.with_suffix(output.suffix + ".sha256").write_text(f"{checksum}  {output.name}\n")
    report = {
        "zip_file": output.name,
        "zip_bytes": output.stat().st_size,
        "zip_sha256": checksum,
        "mode": mode,
        "version": version,
        "models": summary,
    }
    with (records / f"tethering-hotfix-{mode}.json").open("w") as stream:
        json.dump(report, stream, indent=2)
        stream.write("\n")
    print(json.dumps({"zip": str(output), "bytes": output.stat().st_size, "sha256": checksum}, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--entry", nargs=2, action="append", metavar=("MODEL", "VENDOR_IMAGE"), required=True)
    parser.add_argument("--system-tree", type=Path, default=DEFAULT_SYSTEM)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--records", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--mode", choices=("apply", "revert"), default="apply")
    args = parser.parse_args()
    build(
        {model: Path(vendor) for model, vendor in args.entry},
        args.system_tree,
        args.output,
        args.version,
        args.records,
        args.mode,
    )
