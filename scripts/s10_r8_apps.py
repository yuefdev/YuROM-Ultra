#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Stage and install verified R37 r8 system apps and privapp permission allowlists.

All staged inputs live under `out/inputs/r37-r8-apps/` with pinned SHA-256 digests and
authentic upstream signing certificates (Samsung platform or Google). Every APK is verified
with `apksigner verify --print-certs` and `aapt2 dump permissions/badging` before and after
installation, preserving root:root ownership, 0755/0644 modes, and SELinux contexts.
"""
from __future__ import annotations

import argparse
import errno
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

SAMSUNG_PLATFORM_CERT_SHA256 = (
    "34df0e7a9f1cf1892e45c056b4973cd81ccf148a4050d11aea4ac5a65f900a42"
)
GOOGLE_GEARHEAD_LEGACY_CERT_SHA256 = (
    "fdb00c43dbde8b51cb312aa81d3b5fa17713adb94b28f598d77f8eb89daceedf"
)
GOOGLE_GEARHEAD_ROTATED_CERT_SHA256 = (
    "1ca8dcc0bed3cbd872d2cb791200c0292ca9975768a82d676b8b424fb65b5295"
)

SDK36_APKSIGNER_REL = "out/host-tools/android-sdk-36/build-tools/android-16/apksigner"
SDK36_AAPT2_REL = "out/host-tools/android-sdk-36/build-tools/android-16/aapt2"

DEFAULT_INPUT_REL = "out/inputs/r37-r8-apps"
PRIVAPP_GOOGLE_PRODUCT_REL = "product/etc/permissions/privapp-permissions-google-product.xml"
ALLOWED_PRELOAD_REL = "etc/sysconfig/allowed-system-preload-apps.xml"
DAAGENT_PREINSTALL_REL = "etc/sysconfig/preinstalled-packages-com.samsung.android.da.daagent.xml"
COM_SAMSUNG_BBC_JAR_REL = "framework/com.samsung.bbc.jar"
UM_WRAPPER_SMALI_REL = "com/samsung/android/da/daagent/fwwrapper/UmWrapper.smali"

SYSTEM_FILE_SELINUX = b"u:object_r:system_file:s0\x00"

DAAGENT_PREINSTALL_XML = """<?xml version="1.0" encoding="UTF-8"?>
<config>
    <install-in-user-type package="com.samsung.android.da.daagent">
        <install-in user-type="FULL" />
    </install-in-user-type>
</config>
"""

SEND_BROADCAST_PROFILE_ADDED_SMALI = """
.method public static sendBroadcastProfileAddedIntent(Landroid/content/Context;I)V
    .registers 6
    .param p0, "ctx"    # Landroid/content/Context;
    .param p1, "userId"    # I

    invoke-static {p0, p1}, Lcom/samsung/android/da/daagent/fwwrapper/UmWrapper;->getProfileParent(Landroid/content/Context;I)Landroid/content/pm/UserInfo;

    move-result-object v0

    if-eqz v0, :cond_26

    new-instance v1, Landroid/content/Intent;

    const-string v2, "android.intent.action.MANAGED_PROFILE_ADDED"

    invoke-direct {v1, v2}, Landroid/content/Intent;-><init>(Ljava/lang/String;)V

    new-instance v2, Landroid/os/UserHandle;

    invoke-direct {v2, p1}, Landroid/os/UserHandle;-><init>(I)V

    const-string v3, "android.intent.extra.USER"

    invoke-virtual {v1, v3, v2}, Landroid/content/Intent;->putExtra(Ljava/lang/String;Landroid/os/Parcelable;)Landroid/content/Intent;

    const/high16 v2, 0x50000000

    invoke-virtual {v1, v2}, Landroid/content/Intent;->addFlags(I)Landroid/content/Intent;

    new-instance v2, Landroid/os/UserHandle;

    iget v3, v0, Landroid/content/pm/UserInfo;->id:I

    invoke-direct {v2, v3}, Landroid/os/UserHandle;-><init>(I)V

    invoke-virtual {p0, v1, v2}, Landroid/content/Context;->sendBroadcastAsUser(Landroid/content/Intent;Landroid/os/UserHandle;)V

    :cond_26
    return-void
.end method
"""

# Permissions unconditionally ensured for Android Auto & "Hey Google" (Velvet).
# Full Velvet APK (~244 MiB) exceeds the 5.98 GB EROFS partition budget and has no
# genuine <15 MiB Google-signed stub, so only allowlist permissions are shipped for it.
REQUIRED_PRIVAPP_PERMISSIONS: dict[str, tuple[str, ...]] = {
    "com.google.android.projection.gearhead": (
        "android.permission.GET_ROLE_HOLDERS",
        "com.google.android.finsky.permission.GEARHEAD_SERVICE",
        "android.permission.INTERACT_ACROSS_PROFILES",
        "android.permission.CREATE_VIRTUAL_DEVICE",
        "android.permission.TOGGLE_AUTOMOTIVE_PROJECTION",
        "android.permission.REQUEST_COMPANION_PROFILE_AUTOMOTIVE_PROJECTION",
    ),
    "com.google.android.googlequicksearchbox": (
        "android.permission.OBSERVE_ROLE_HOLDERS",
        "com.google.android.googlequicksearchbox.permission.PAUSE_HOTWORD",
    ),
}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(4 * 1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def resolve_host_tools(checkout: Path) -> tuple[str, str]:
    """Locate `apksigner` (preferring SDK 36 for v3.1 cert support) and `aapt2`."""
    apksigner = checkout / SDK36_APKSIGNER_REL
    aapt2 = checkout / SDK36_AAPT2_REL
    apksigner_cmd = str(apksigner) if apksigner.is_file() else (shutil.which("apksigner") or "")
    aapt2_cmd = str(aapt2) if aapt2.is_file() else (shutil.which("aapt2") or "")
    if not apksigner_cmd:
        raise FileNotFoundError("Missing apksigner (neither SDK 36 nor PATH)")
    if not aapt2_cmd:
        raise FileNotFoundError("Missing aapt2 (neither SDK 36 nor PATH)")
    return apksigner_cmd, aapt2_cmd


def verify_apk_signature(apk_path: Path, expected_certs: set[str], apksigner_cmd: str) -> list[str]:
    """Run `apksigner verify --print-certs` and require matching signer SHA-256 digest(s)."""
    proc = subprocess.run(
        [apksigner_cmd, "verify", "--print-certs", str(apk_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    if proc.returncode != 0:
        raise RuntimeError(f"apksigner failed for {apk_path} (rc={proc.returncode}):\n{out}")

    found_certs = [
        m.group(1).lower()
        for m in re.finditer(
            r"Signer(?:\s+#\d+|\s+\([^)]+\))?\s+certificate\s+SHA-256\s+digest:\s*([0-9a-fA-F]{64})",
            out,
        )
    ]
    if not found_certs:
        raise RuntimeError(f"No signer SHA-256 parsed from apksigner output for {apk_path}:\n{out}")
    if not any(cert in expected_certs for cert in found_certs):
        raise RuntimeError(
            f"Unexpected signer for {apk_path}: {found_certs} not in {sorted(expected_certs)}"
        )
    return found_certs


def parse_aapt2_metadata(apk_path: Path, aapt2_cmd: str) -> dict:
    """Return package metadata, requested permissions, and required native libs via `aapt2`."""
    badging = subprocess.check_output(
        [aapt2_cmd, "dump", "badging", str(apk_path)], text=True, stderr=subprocess.STDOUT
    )
    perms_out = subprocess.check_output(
        [aapt2_cmd, "dump", "permissions", str(apk_path)], text=True, stderr=subprocess.STDOUT
    )

    pkg_m = re.search(r"package:\s+name='([^']+)'\s+versionCode='(\d+)'\s+versionName='([^']*)'", badging)
    if not pkg_m:
        raise RuntimeError(f"Could not parse package header from `aapt2 dump badging` on {apk_path}")

    min_sdk_m = re.search(r"(?:minSdkVersion|sdkVersion):'(\d+)'", badging)
    target_sdk_m = re.search(r"targetSdkVersion:'(\d+)'", badging)
    req_native_libs = re.findall(r"uses-native-library:'([^']+)'", badging)
    req_java_libs = re.findall(r"uses-library:'([^']+)'", badging)
    native_abis = re.findall(r"native-code:\s*(.+)", badging)

    req_perms = re.findall(r"uses-permission:\s+name='([^']+)'", perms_out)
    return {
        "package": pkg_m.group(1),
        "version_code": int(pkg_m.group(2)),
        "version_name": pkg_m.group(3),
        "min_sdk": int(min_sdk_m.group(1)) if min_sdk_m else None,
        "target_sdk": int(target_sdk_m.group(1)) if target_sdk_m else None,
        "required_native_libs": req_native_libs,
        "required_java_libs": req_java_libs,
        "native_abis": native_abis,
        "requested_permissions": req_perms,
    }


def load_framework_privileged_permissions(framework_res_apk: Path, aapt2_cmd: str) -> set[str]:
    """Parse AndroidManifest.xml of `framework-res.apk` for permissions with `privileged` (0x10) bit."""
    xt = subprocess.check_output(
        [aapt2_cmd, "dump", "xmltree", str(framework_res_apk), "--file", "AndroidManifest.xml"],
        text=True,
        stderr=subprocess.STDOUT,
    )
    priv_perms: set[str] = set()
    lines = xt.splitlines()
    i = 0
    while i < len(lines):
        s = lines[i].lstrip()
        if s.startswith("E: permission (") or s.startswith("E: permission-tree ("):
            indent = len(lines[i]) - len(s)
            name = None
            lvl = 0
            j = i + 1
            while j < len(lines) and (len(lines[j]) - len(lines[j].lstrip())) > indent:
                sj = lines[j].strip()
                if "name(" in sj and '="' in sj:
                    name = sj.split('="', 1)[1].split('"', 1)[0]
                elif "protectionLevel(" in sj:
                    rhs = sj.split("=")[-1].split(")")[-1].strip()
                    try:
                        lvl = int(rhs, 16)
                    except ValueError:
                        pass
                j += 1
            if name and (lvl & 0x10):
                priv_perms.add(name)
            i = j
            continue
        i += 1
    return priv_perms


def parse_privapp_allowlist(xml_dir: Path) -> dict[str, set[str]]:
    """Collect `<privapp-permissions>` grants across all XML files in `xml_dir`."""
    grants: dict[str, set[str]] = {}
    if not xml_dir.is_dir():
        return grants
    for xml_path in sorted(xml_dir.glob("*.xml")):
        try:
            root = ET.fromstring(xml_path.read_text(encoding="utf-8"))
        except ET.ParseError:
            continue
        for pa in root.findall("privapp-permissions"):
            pkg = pa.attrib.get("package")
            if not pkg:
                continue
            bucket = grants.setdefault(pkg, set())
            for perm in pa.findall("permission"):
                pname = perm.attrib.get("name")
                if pname:
                    bucket.add(pname)
    return grants


def parse_declared_java_libraries(system_dir: Path) -> set[str]:
    """Collect `<library name="...">` entries from permissions XML directories."""
    libs: set[str] = set()
    for rel in ("etc/permissions", "product/etc/permissions", "system_ext/etc/permissions"):
        xml_dir = system_dir / rel
        if not xml_dir.is_dir():
            continue
        for xml_path in sorted(xml_dir.glob("*.xml")):
            try:
                root = ET.fromstring(xml_path.read_text(encoding="utf-8"))
            except ET.ParseError:
                continue
            for lib in root.findall("library"):
                name = lib.attrib.get("name")
                if name:
                    libs.add(name)
    return libs


def ensure_privapp_permissions_xml(
    xml_path: Path, updates: dict[str, tuple[str, ...]]
) -> dict[str, list[str]]:
    """Ensure every permission in `updates[package]` is present in `xml_path`. Idempotent."""
    if not xml_path.is_file():
        raise FileNotFoundError(f"Missing privapp permissions XML: {xml_path}")
    orig_text = xml_path.read_text(encoding="utf-8")
    tree = ET.ElementTree(ET.fromstring(orig_text))
    root = tree.getroot()

    added: dict[str, list[str]] = {}
    by_pkg: dict[str, ET.Element] = {}
    for pa in root.findall("privapp-permissions"):
        pkg = pa.attrib.get("package")
        if pkg:
            by_pkg[pkg] = pa

    for pkg, reqs in updates.items():
        pa = by_pkg.get(pkg)
        if pa is None:
            pa = ET.SubElement(root, "privapp-permissions", {"package": pkg})
            by_pkg[pkg] = pa
        existing = {el.attrib.get("name") for el in pa.findall("permission") if el.attrib.get("name")}
        pkg_added: list[str] = []
        for perm_name in reqs:
            if perm_name not in existing:
                ET.SubElement(pa, "permission", {"name": perm_name})
                existing.add(perm_name)
                pkg_added.append(perm_name)
        added[pkg] = pkg_added

    if any(added.values()):
        ET.indent(tree, space="    ")
        new_body = ET.tostring(root, encoding="unicode")
        if orig_text.lstrip().startswith("<?xml"):
            header = orig_text.splitlines()[0].rstrip() + "\n"
        else:
            header = '<?xml version="1.0" encoding="utf-8"?>\n'
        _write_text_preserving_meta(xml_path, header + new_body + "\n")
    return added


def ensure_allowed_preload_packages(xml_path: Path, packages: list[str]) -> list[str]:
    """Ensure each package is listed in `allowed-system-preload-apps.xml`. Idempotent."""
    if not xml_path.is_file():
        raise FileNotFoundError(f"Missing allowed preload XML: {xml_path}")
    orig_text = xml_path.read_text(encoding="utf-8")
    tree = ET.ElementTree(ET.fromstring(orig_text))
    root = tree.getroot()
    existing = {
        el.attrib.get("package")
        for el in root.findall("allowed-system-preload")
        if el.attrib.get("package")
    }
    added: list[str] = []
    for pkg in packages:
        if pkg not in existing:
            ET.SubElement(root, "allowed-system-preload", {"package": pkg})
            existing.add(pkg)
            added.append(pkg)
    if added:
        ET.indent(tree, space="    ")
        header = '<?xml version="1.0" encoding="utf-8"?>\n'
        if orig_text.lstrip().startswith("<?xml"):
            header = orig_text.splitlines()[0].rstrip() + "\n"
        _write_text_preserving_meta(xml_path, header + ET.tostring(root, encoding="unicode") + "\n")
    return added


def _get_selinux_label(target: Path) -> bytes:
    if target.exists() and hasattr(os, "getxattr"):
        try:
            return os.getxattr(target, "security.selinux")
        except OSError:
            pass
    return SYSTEM_FILE_SELINUX


def _apply_system_meta(target: Path, mode: int, label: bytes) -> None:
    if os.name == "posix" and os.geteuid() == 0:
        os.chown(target, 0, 0)
    os.chmod(target, mode)
    if hasattr(os, "setxattr"):
        try:
            os.setxattr(target, "security.selinux", label)
        except OSError as exc:
            if exc.errno not in (errno.ENOTSUP, errno.EOPNOTSUPP):
                raise


def _write_text_preserving_meta(target: Path, content: str) -> None:
    label = _get_selinux_label(target)
    tmp = target.with_name(f".{target.name}.tmp")
    tmp.write_text(content, encoding="utf-8")
    _apply_system_meta(tmp, 0o644, label)
    os.replace(tmp, target)


def _ensure_dir_labeled(path: Path, root_stop: Path) -> None:
    missing: list[Path] = []
    cur = path
    while cur != root_stop and not cur.exists():
        missing.append(cur)
        cur = cur.parent
    for d in reversed(missing):
        d.mkdir(exist_ok=True)
        _apply_system_meta(d, 0o755, SYSTEM_FILE_SELINUX)


def _install_apk(src: Path, dst: Path, system_dir: Path) -> bool:
    _ensure_dir_labeled(dst.parent, system_dir)
    src_sha = sha256_file(src)
    if dst.is_file() and sha256_file(dst) == src_sha:
        return False
    tmp = dst.with_name(f".{dst.name}.tmp")
    shutil.copy2(src, tmp)
    _apply_system_meta(tmp, 0o644, SYSTEM_FILE_SELINUX)
    os.replace(tmp, dst)
    return True


def _load_input_manifest(inputs_dir: Path) -> dict:
    manifest_path = inputs_dir / "input.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Missing R8 apps manifest: {manifest_path}")
    return json.loads(manifest_path.read_text(encoding="utf-8"))


def inject_umwrapper_send_broadcast_smali(smali_text: str) -> tuple[str, bool]:
    """Append Samsung's `UmWrapper.sendBroadcastProfileAddedIntent` method if missing."""
    if ".class public Lcom/samsung/android/da/daagent/fwwrapper/UmWrapper;" not in smali_text:
        raise RuntimeError("Unexpected UmWrapper.smali header")
    if "sendBroadcastProfileAddedIntent(Landroid/content/Context;I)V" in smali_text:
        return smali_text, False
    updated = smali_text.rstrip() + "\n" + SEND_BROADCAST_PROFILE_ADDED_SMALI.lstrip("\n")
    return updated, True


def _remove_com_samsung_bbc_oat(system_dir: Path) -> list[str]:
    """Delete pre-compiled oat/vdex caches for com.samsung.bbc.jar so ART executes updated DEX."""
    removed: list[str] = []
    oat_root = system_dir / "framework/oat"
    if not oat_root.is_dir():
        return removed
    for abi_dir in sorted(oat_root.iterdir()):
        if not abi_dir.is_dir():
            continue
        for artifact in sorted(abi_dir.glob("com.samsung.bbc.*")):
            if artifact.is_file() or artifact.is_symlink():
                artifact.unlink()
                removed.append(artifact.relative_to(system_dir).as_posix())
    return removed


def _rewrite_jar_classes_dex(jar_path: Path, new_dex: bytes) -> None:
    """Replace `classes.dex` (stored uncompressed) in an unsigned JAR, preserving metadata."""
    label = _get_selinux_label(jar_path)
    tmp = jar_path.with_name(f".{jar_path.name}.tmp")
    with zipfile.ZipFile(jar_path, "r") as zin, zipfile.ZipFile(tmp, "w") as zout:
        dex_info = zipfile.ZipInfo("classes.dex")
        dex_info.compress_type = zipfile.ZIP_STORED
        zout.writestr(dex_info, new_dex, compress_type=zipfile.ZIP_STORED)
        for info in zin.infolist():
            if info.filename == "classes.dex":
                continue
            new_info = zipfile.ZipInfo(info.filename, date_time=info.date_time)
            new_info.compress_type = info.compress_type
            new_info.external_attr = info.external_attr
            zout.writestr(new_info, zin.read(info.filename), compress_type=info.compress_type)
    _apply_system_meta(tmp, 0o644, label)
    os.replace(tmp, jar_path)


def shim_com_samsung_bbc_jar(system_dir: Path, verify_tools: bool = True) -> dict:
    """Ensure `com.samsung.bbc.jar` `UmWrapper` provides `sendBroadcastProfileAddedIntent`."""
    jar_path = system_dir / COM_SAMSUNG_BBC_JAR_REL
    if not jar_path.is_file():
        return {"present": False, "changed": False, "removed_oat_files": []}

    baksmali_cmd = shutil.which("baksmali")
    smali_cmd = shutil.which("smali")
    if not baksmali_cmd or not smali_cmd:
        if verify_tools:
            raise FileNotFoundError("Missing baksmali/smali required to patch com.samsung.bbc.jar")
        return {"present": True, "changed": False, "skipped_no_tools": True, "removed_oat_files": []}

    jar_changed = False
    with tempfile.TemporaryDirectory() as td:
        smali_dir = Path(td) / "smali"
        subprocess.run(
            [baksmali_cmd, "d", str(jar_path), "-o", str(smali_dir)],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        um_path = smali_dir / UM_WRAPPER_SMALI_REL
        if not um_path.is_file():
            raise FileNotFoundError(f"Missing {UM_WRAPPER_SMALI_REL} inside {jar_path}")
        new_smali, needs_patch = inject_umwrapper_send_broadcast_smali(
            um_path.read_text(encoding="utf-8")
        )
        if needs_patch:
            um_path.write_text(new_smali, encoding="utf-8")
            out_dex = Path(td) / "classes.dex"
            subprocess.run(
                [smali_cmd, "a", str(smali_dir), "-o", str(out_dex)],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
            )
            _rewrite_jar_classes_dex(jar_path, out_dex.read_bytes())
            jar_changed = True

    removed_oat = _remove_com_samsung_bbc_oat(system_dir)
    return {
        "present": True,
        "changed": jar_changed,
        "removed_oat_files": removed_oat,
        "sha256": sha256_file(jar_path),
    }


def configure(
    checkout: Path,
    system_dir: Path,
    vendor_dir: Path | None = None,
    inputs_dir: Path | None = None,
    verify_tools: bool = True,
) -> dict:
    """Install verified R8 APKs and privapp/preload XMLs into unpacked `system_dir`."""
    _ = vendor_dir
    inp_dir = inputs_dir or (checkout / DEFAULT_INPUT_REL)
    manifest = _load_input_manifest(inp_dir)

    apksigner_cmd = aapt2_cmd = ""
    fw_priv_perms: set[str] = set()
    declared_java_libs: set[str] = set()
    if verify_tools:
        apksigner_cmd, aapt2_cmd = resolve_host_tools(checkout)
        fw_res = system_dir / "framework/framework-res.apk"
        if fw_res.is_file():
            fw_priv_perms = load_framework_privileged_permissions(fw_res, aapt2_cmd)
        declared_java_libs = parse_declared_java_libraries(system_dir)

    installed_reports: list[dict] = []
    gearhead_priv_extras: list[str] = list(
        REQUIRED_PRIVAPP_PERMISSIONS["com.google.android.projection.gearhead"]
    )
    installed_packages: list[str] = []
    total_apk_bytes = 0

    for entry in manifest.get("apps", []):
        if not entry.get("enabled", True):
            continue
        src_apk = inp_dir / entry["file"]
        if not src_apk.is_file():
            raise FileNotFoundError(f"Missing staged APK: {src_apk}")
        actual_sha = sha256_file(src_apk)
        if actual_sha != entry["sha256"]:
            raise RuntimeError(
                f"SHA-256 mismatch for {src_apk}: {actual_sha} != {entry['sha256']}"
            )
        if src_apk.stat().st_size != entry["bytes"]:
            raise RuntimeError(
                f"Byte size mismatch for {src_apk}: {src_apk.stat().st_size} != {entry['bytes']}"
            )

        expected_certs = {c.lower() for c in entry["allowed_signers_sha256"]}
        meta = {}
        found_certs: list[str] = []
        if verify_tools:
            found_certs = verify_apk_signature(src_apk, expected_certs, apksigner_cmd)
            meta = parse_aapt2_metadata(src_apk, aapt2_cmd)
            if meta["package"] != entry["package"]:
                raise RuntimeError(
                    f"Package mismatch for {src_apk}: {meta['package']} != {entry['package']}"
                )
            if meta["min_sdk"] is not None and meta["min_sdk"] > 37:
                raise RuntimeError(
                    f"APK {src_apk} minSdk={meta['min_sdk']} > 37 (Android 17)"
                )
            for req_lib in meta["required_native_libs"]:
                if not (system_dir / "lib64" / req_lib).is_file():
                    raise RuntimeError(
                        f"Missing required native library {req_lib} for {entry['package']}"
                    )
            if declared_java_libs:
                for req_jlib in meta["required_java_libs"]:
                    if req_jlib not in declared_java_libs:
                        raise RuntimeError(
                            f"Missing required shared library {req_jlib} for {entry['package']}"
                        )
            if entry["target_rel"].startswith(("product/priv-app/", "priv-app/")):
                if entry["package"] == "com.google.android.projection.gearhead":
                    for perm in meta["requested_permissions"]:
                        if perm in fw_priv_perms and perm not in gearhead_priv_extras:
                            gearhead_priv_extras.append(perm)

        dst_apk = system_dir / entry["target_rel"]
        changed = _install_apk(src_apk, dst_apk, system_dir)
        installed_packages.append(entry["package"])
        total_apk_bytes += dst_apk.stat().st_size
        installed_reports.append(
            {
                "package": entry["package"],
                "target_rel": entry["target_rel"],
                "version_name": entry.get("version_name"),
                "bytes": dst_apk.stat().st_size,
                "sha256": actual_sha,
                "signers": found_certs,
                "changed": changed,
                "aapt2": meta,
            }
        )

    # Update privapp-permissions-google-product.xml for gearhead & Velvet.
    priv_xml = system_dir / PRIVAPP_GOOGLE_PRODUCT_REL
    priv_updates = {
        "com.google.android.projection.gearhead": tuple(dict.fromkeys(gearhead_priv_extras)),
        "com.google.android.googlequicksearchbox": REQUIRED_PRIVAPP_PERMISSIONS[
            "com.google.android.googlequicksearchbox"
        ],
    }
    priv_added = ensure_privapp_permissions_xml(priv_xml, priv_updates)

    # Ensure allowed-system-preload-apps.xml allows all installed packages.
    preload_xml = system_dir / ALLOWED_PRELOAD_REL
    preload_added: list[str] = []
    if preload_xml.is_file():
        preload_added = ensure_allowed_preload_packages(preload_xml, installed_packages)

    # Remove stale SLocation if omitted from manifest so system_server never loads an incompatible APK.
    slocation_included = "com.samsung.android.location" in installed_packages
    slocation_removed = False
    if not slocation_included:
        sloc_dir = system_dir / "app/SLocation"
        if sloc_dir.is_symlink():
            sloc_dir.unlink()
            slocation_removed = True
        elif sloc_dir.exists():
            shutil.rmtree(sloc_dir)
            slocation_removed = True

    # Ensure Dual Messenger preinstall sysconfig exists if DAAgent was installed.
    daagent_sysconfig_created = False
    if "com.samsung.android.da.daagent" in installed_packages:
        da_xml = system_dir / DAAGENT_PREINSTALL_REL
        if not da_xml.is_file():
            _ensure_dir_labeled(da_xml.parent, system_dir)
            _write_text_preserving_meta(da_xml, DAAGENT_PREINSTALL_XML)
            daagent_sysconfig_created = True

    # Ensure com.samsung.bbc.jar provides UmWrapper.sendBroadcastProfileAddedIntent for DAAgent 3.5.
    bbc_shim = shim_com_samsung_bbc_jar(system_dir, verify_tools=verify_tools)

    # Enforce privapp allowlist completeness on every priv-app installed here.
    if verify_tools and fw_priv_perms:
        etc_grants = parse_privapp_allowlist(system_dir / "etc/permissions")
        prod_grants = parse_privapp_allowlist(system_dir / "product/etc/permissions")
        for rep in installed_reports:
            if not rep["target_rel"].startswith(("priv-app/", "product/priv-app/")):
                continue
            pkg = rep["package"]
            allowed_set = etc_grants.get(pkg, set()) | prod_grants.get(pkg, set())
            missing = [
                p
                for p in rep["aapt2"].get("requested_permissions", [])
                if p in fw_priv_perms and p not in allowed_set
            ]
            if missing:
                raise RuntimeError(
                    f"Un-allowlisted privileged permissions for {pkg}: {missing}"
                )

    return {
        "apps": installed_reports,
        "total_installed_bytes": total_apk_bytes,
        "velvet_apk_included": False,
        "slocation_included": slocation_included,
        "slocation_removed": slocation_removed,
        "velvet_reason": "No <15 MiB genuine Google-signed Velvet stub exists; full APK is ~232 MiB and exceeds EROFS budget",
        "privapp_permissions_added": priv_added,
        "allowed_preload_added": preload_added,
        "daagent_preinstall_created": daagent_sysconfig_created,
        "com_samsung_bbc_shim": bbc_shim,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--system-dir", type=Path, required=True, help="Path to unpacked /system directory")
    parser.add_argument("--inputs-dir", type=Path, default=None, help="Override staged APK directory")
    parser.add_argument("--no-tools", action="store_true", help="Skip external apksigner/aapt2 checks")
    args = parser.parse_args(argv)
    checkout = Path(__file__).resolve().parents[1]
    rep = configure(checkout, args.system_dir, inputs_dir=args.inputs_dir, verify_tools=not args.no_tools)
    print(json.dumps(rep, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
