#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Idempotent R37 r7+ ROM integration for YuROMUpdater, standardized build identity, and zero-neverallow SELinux."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
import zipfile

import s10_hw_and_apps as hw
from s10_models import MODELS, digest

PACKAGE = "com.yurom.updater"
BRAND = "YuROM Ultra"
GITHUB = "https://github.com/yuefdev"

APK_REL = "priv-app/YuROMUpdater/YuROMUpdater.apk"
PRIVAPP_PERMS_REL = "etc/permissions/privapp-permissions-com.yurom.updater.xml"
DEFAULT_PERMS_REL = "etc/default-permissions/default-permissions-com.yurom.updater.xml"
ALLOWED_PRELOAD_REL = "etc/sysconfig/allowed-system-preload-apps.xml"
INIT_RC_REL = "etc/init/12-yurom-ota-dir.rc"
BRAND_JSON_REL = "etc/yurom-brand.json"

PRIVILEGED_PERMISSIONS = (
    "REBOOT",
    "RECOVERY",
    "ACCESS_CACHE_FILESYSTEM",
    "START_ACTIVITIES_FROM_BACKGROUND",
)
DEFAULT_PERMISSIONS = (
    ("POST_NOTIFICATIONS", "false"),
    ("MANAGE_EXTERNAL_STORAGE", "true"),
)

INIT_RC_CONTENT = (
    "# YuROM OTA unencrypted staging directory (readable in TWRP 3.7.0_9-1 without FBE decryption).\n"
    "on post-fs-data\n"
    "    mkdir /data/yurom_ota 0770 system cache encryption=None\n"
    "    restorecon /data/yurom_ota\n"
)

VENDOR_FILE_CONTEXTS_MARKER = "# YuROM: unencrypted OTA staging directory accessible to priv-app Updater (cache gid + cache_recovery_file)"
VENDOR_FILE_CONTEXTS_RULE = "/data/yurom_ota(/.*)? u:object_r:cache_recovery_file:s0"

CIL_MARKER = "; YuROM: RootBroker power menu + recovery script, and priv-app Updater /cache/recovery & /data/yurom_ota access (r8)"
CIL_RULES = (
    "(allow zygote power_service (service_manager (find)))",
    "(allow zygote powerctl_prop (property_service (set)))",
    "(allow zygote powerctl_prop (file (read getattr map open)))",
    "(allow zygote cache_file (dir (getattr open read search add_name remove_name write create setattr)))",
    "(allow zygote cache_recovery_file (dir (getattr open read search add_name remove_name write create setattr)))",
    "(allow zygote cache_recovery_file (file (create getattr open read write append setattr rename unlink lock)))",
    "(allow priv_app cache_file (dir (getattr open read search)))",
    "(allow priv_app cache_recovery_file (dir (getattr open read search add_name remove_name write create setattr ioctl)))",
    "(allow priv_app cache_recovery_file (file (create getattr open read write append setattr rename unlink lock ioctl)))",
)


def _get_selinux_xattr(path: Path) -> bytes | None:
    try:
        return os.getxattr(path, "security.selinux")
    except OSError:
        return None


def _set_selinux_xattr(path: Path, label: bytes | None) -> None:
    if not label:
        return
    try:
        os.setxattr(path, "security.selinux", label)
    except OSError:
        pass


def _find_reference(base: Path, candidates: tuple[str, ...], fallback_glob: str | None = None) -> Path | None:
    for rel in candidates:
        p = base / rel
        if not p.is_symlink() and p.is_file():
            return p
    if fallback_glob:
        for p in sorted(base.glob(fallback_glob)):
            if not p.is_symlink() and p.is_file():
                return p
    return None


def _atomic_install(path: Path, payload: bytes, reference: Path | None, *, mode: int = 0o644) -> None:
    """Atomically write payload to path (replacing inode) while preserving mode, uid/gid, and SELinux xattr."""
    path.parent.mkdir(parents=True, exist_ok=True)
    ref_stat = reference.stat() if reference and reference.exists() else None
    ref_label = _get_selinux_xattr(reference) if reference and reference.exists() else None
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".yurom-ota-", delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
            if ref_stat is not None:
                os.chmod(tmp, ref_stat.st_mode & 0o777)
                if os.geteuid() == 0:
                    os.chown(tmp, ref_stat.st_uid, ref_stat.st_gid)
            else:
                os.chmod(tmp, mode)
                if os.geteuid() == 0:
                    os.chown(tmp, 0, 0)
            _set_selinux_xattr(tmp, ref_label)
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def _build_tools_dir(checkout: Path) -> Path:
    tools = checkout / "out/host-tools/android-sdk-36/build-tools/android-16"
    if not tools.is_dir():
        raise FileNotFoundError(f"Android SDK build-tools not found: {tools}")
    return tools


def verify_apk(checkout: Path, apk_path: Path) -> str:
    """Verify YuROMUpdater.apk integrity, 4-byte zipalign, and apksigner signature; return signer SHA-256."""
    apk = Path(apk_path)
    if apk.is_symlink() or not apk.is_file():
        raise FileNotFoundError(f"YuROMUpdater APK is missing or not a regular file: {apk}")
    with zipfile.ZipFile(apk) as archive:
        bad = archive.testzip()
        if bad is not None:
            raise RuntimeError(f"Corrupt APK entry in {apk.name}: {bad}")
    tools = _build_tools_dir(checkout)
    zipalign = tools / "zipalign"
    subprocess.run([str(zipalign), "-c", "4", str(apk)], check=True, capture_output=True)

    apksigner_jar = tools / "lib/apksigner.jar"
    apksigner_bin = tools / "apksigner"
    if apksigner_jar.is_file():
        cmd = ["java", "-jar", str(apksigner_jar), "verify", "--print-certs", str(apk)]
    elif apksigner_bin.is_file():
        cmd = [str(apksigner_bin), "verify", "--print-certs", str(apk)]
    else:
        raise FileNotFoundError(f"apksigner not found in {tools}")
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"apksigner verify failed for {apk}: {(res.stderr or res.stdout).strip()}")
    signers = re.findall(r"(?m)^Signer #\d+ certificate SHA-256 digest:\s*([0-9a-f]{64})$", res.stdout)
    if not signers:
        raise RuntimeError(f"Could not parse signer SHA-256 from apksigner output for {apk}")
    return signers[0]


def install_updater_apk(checkout: Path, system: Path, apk_path: Path) -> dict:
    """Idempotently verify and install YuROMUpdater.apk into system/priv-app/YuROMUpdater/."""
    signer_sha = verify_apk(checkout, apk_path)
    ref = _find_reference(
        system,
        (
            "priv-app/SecSettings/SecSettings.apk",
            "priv-app/NetworkStackGoogle/NetworkStackGoogle.apk",
            "priv-app/BiometricSetting/BiometricSetting.apk",
        ),
        fallback_glob="priv-app/*/*.apk",
    )
    destination = system / APK_REL
    destination.parent.mkdir(parents=True, exist_ok=True)
    if ref is not None:
        parent_stat = ref.parent.stat()
        os.chmod(destination.parent, parent_stat.st_mode & 0o777)
        if os.geteuid() == 0:
            os.chown(destination.parent, parent_stat.st_uid, parent_stat.st_gid)
        _set_selinux_xattr(destination.parent, _get_selinux_xattr(ref.parent))
    else:
        os.chmod(destination.parent, 0o755)
    _atomic_install(destination, Path(apk_path).read_bytes(), ref, mode=0o644)
    return {
        "package": PACKAGE,
        "apk_rel": APK_REL,
        "apk_sha256": digest(destination),
        "signer_sha256": signer_sha,
    }


def _privapp_permissions_xml() -> str:
    body = "".join(f'        <permission name="android.permission.{perm}"/>\n' for perm in PRIVILEGED_PERMISSIONS)
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<permissions>\n'
        f'    <privapp-permissions package="{PACKAGE}">\n'
        f'{body}'
        '    </privapp-permissions>\n'
        '</permissions>\n'
    )


def _default_permissions_xml() -> str:
    body = "".join(
        f'        <permission name="android.permission.{perm}" fixed="{fixed}"/>\n'
        for perm, fixed in DEFAULT_PERMISSIONS
    )
    return (
        "<?xml version='1.0' encoding='utf-8' standalone='yes' ?>\n"
        "<exceptions>\n"
        f'    <exception package="{PACKAGE}">\n'
        f"{body}"
        "    </exception>\n"
        "</exceptions>\n"
    )


def install_permissions_and_init(system: Path) -> dict:
    """Idempotently install privapp-permissions, default-permissions, allowed-preload entry, and 12-yurom-ota-dir.rc."""
    priv_ref = _find_reference(
        system,
        (
            "etc/permissions/GoogleNetworkStack_permissions.xml",
            "etc/permissions/privapp-permissions-com.google.android.networkstack.tethering.xml",
        ),
        fallback_glob="etc/permissions/*.xml",
    )
    priv_dst = system / PRIVAPP_PERMS_REL
    _atomic_install(priv_dst, _privapp_permissions_xml().encode("utf-8"), priv_ref, mode=0o644)
    ET.parse(priv_dst)

    def_ref = _find_reference(
        system,
        ("etc/default-permissions/default-permissions-com.android.intentresolver.xml",),
        fallback_glob="etc/default-permissions/*.xml",
    )
    def_dst = system / DEFAULT_PERMS_REL
    _atomic_install(def_dst, _default_permissions_xml().encode("utf-8"), def_ref, mode=0o644)
    ET.parse(def_dst)

    preload_path = system / ALLOWED_PRELOAD_REL
    if not preload_path.is_file():
        raise FileNotFoundError(f"Missing required sysconfig file: {preload_path}")
    root_el = ET.parse(preload_path).getroot()
    already_allowed = any(node.get("package") == PACKAGE for node in root_el.findall("allowed-system-preload"))
    if not already_allowed:
        raw_text = preload_path.read_text(encoding="utf-8")
        if raw_text.count("</config>") != 1:
            raise RuntimeError(f"Unexpected allowed-system-preload-apps.xml structure: {preload_path}")
        entry = f'    <allowed-system-preload package="{PACKAGE}"/>\n'
        updated = raw_text.replace("</config>", entry + "</config>", 1)
        _atomic_install(preload_path, updated.encode("utf-8"), preload_path, mode=0o644)
        after_el = ET.parse(preload_path).getroot()
        if not any(node.get("package") == PACKAGE for node in after_el.findall("allowed-system-preload")):
            raise RuntimeError("Failed to register com.yurom.updater in allowed-system-preload-apps.xml")

    init_ref = _find_reference(
        system,
        ("etc/init/artisan-control.rc",),
        fallback_glob="etc/init/*.rc",
    )
    init_dst = system / INIT_RC_REL
    _atomic_install(init_dst, INIT_RC_CONTENT.encode("utf-8"), init_ref, mode=0o644)

    return {
        "privapp_permissions_sha256": digest(priv_dst),
        "default_permissions_sha256": digest(def_dst),
        "allowed_preload_sha256": digest(preload_path),
        "allowed_preload_added": not already_allowed,
        "init_rc_sha256": digest(init_dst),
    }


def _update_build_prop_text(text: str, props: dict[str, str]) -> str:
    """Idempotently replace existing keys (removing duplicates) and append any missing keys."""
    lines = text.splitlines()
    placed = set()
    output = []
    for line in lines:
        stripped = line.strip()
        if "=" in stripped and not stripped.startswith("#"):
            key = stripped.split("=", 1)[0]
            if key in props:
                if key not in placed:
                    output.append(f"{key}={props[key]}")
                    placed.add(key)
                continue
        output.append(line)

    missing = [(k, v) for k, v in props.items() if k not in placed]
    if missing:
        if output and output[-1].strip() != "" and "# YuROM public project identity" not in output:
            output.append("")
        if "# YuROM public project identity" not in output:
            output.append("# YuROM public project identity")
        for key, value in missing:
            output.append(f"{key}={value}")
    return "\n".join(output) + "\n"


def stamp_yurom_identity(
    system: Path,
    *,
    model: str,
    version: str = "v35-r37",
    revision: str = "r7",
    version_code: int = 37007,
    release_id: str | None = None,
    build_date_utc: int | None = None,
) -> dict:
    """Idempotently stamp standardized ro.yurom.* properties in system/build.prop and system/etc/yurom-brand.json."""
    if model not in MODELS:
        raise ValueError(f"Unregistered Exynos S10 model: {model}")
    if not isinstance(version_code, int) or isinstance(version_code, bool) or version_code <= 0:
        raise ValueError(f"version_code must be a positive integer: {version_code!r}")
    rel_id = release_id or (f"{version}-{revision}" if not version.endswith(f"-{revision}") else version)
    bdate = int(time.time()) if build_date_utc is None else int(build_date_utc)

    prop_path = system / "build.prop"
    if not prop_path.is_file():
        raise FileNotFoundError(f"Missing system/build.prop: {prop_path}")

    desired_props = {
        "ro.yurom.name": BRAND,
        "ro.yurom.version": version,
        "ro.yurom.revision": revision,
        "ro.yurom.version_code": str(version_code),
        "ro.yurom.release_id": rel_id,
        "ro.yurom.build_date_utc": str(bdate),
        "ro.yurom.github": GITHUB,
    }
    before_prop = prop_path.read_text(encoding="utf-8")
    after_prop = _update_build_prop_text(before_prop, desired_props)
    if after_prop != before_prop:
        _atomic_install(prop_path, after_prop.encode("utf-8"), prop_path, mode=0o644)

    brand_path = system / BRAND_JSON_REL
    if brand_path.is_file():
        brand_data = json.loads(brand_path.read_text(encoding="utf-8"))
        brand_ref = brand_path
    else:
        brand_data = {"schema": 1}
        brand_ref = _find_reference(system, ("etc/floating_feature.xml",), fallback_glob="etc/*.xml")
    brand_data.update({
        "schema": 1,
        "name": BRAND,
        "version": version,
        "revision": revision,
        "version_code": version_code,
        "release_id": rel_id,
        "build_date_utc": bdate,
        "github": GITHUB,
        "model": model,
    })
    brand_bytes = (json.dumps(brand_data, indent=2) + "\n").encode("utf-8")
    if not brand_path.is_file() or brand_path.read_bytes() != brand_bytes:
        _atomic_install(brand_path, brand_bytes, brand_ref, mode=0o644)

    return {
        "properties": desired_props,
        "build_prop_sha256": digest(prop_path),
        "brand_json_sha256": digest(brand_path),
    }


def patch_and_compile_sepolicy(checkout: Path, system: Path, vendor: Path) -> dict:
    """Idempotently append the 9-line zero-neverallow CIL block and recompile vendor precompiled_sepolicy."""
    vendor_selinux = vendor / "etc/selinux"
    cil_path = vendor_selinux / "vendor_sepolicy.cil"
    if not cil_path.is_file():
        raise FileNotFoundError(f"Missing vendor_sepolicy.cil: {cil_path}")

    secilc = hw._secilc_tool(checkout)
    inputs = hw._sepolicy_inputs(system, vendor)
    for inp in inputs:
        if not inp.is_file():
            raise FileNotFoundError(f"Missing required SELinux CIL input: {inp}")

    original_bytes = cil_path.read_bytes()
    cil_text = original_bytes.decode("utf-8")
    missing_rules = [rule for rule in CIL_RULES if rule not in cil_text]

    fc_path = vendor_selinux / "vendor_file_contexts"
    fc_original_bytes = fc_path.read_bytes() if fc_path.is_file() else None
    fc_updated = False

    baseline_neverallows = hw._strict_neverallow_blocks(secilc, inputs) if missing_rules else None

    if missing_rules:
        addition_lines = []
        if CIL_MARKER not in cil_text:
            addition_lines.append(CIL_MARKER)
        addition_lines.extend(missing_rules)
        prefix = cil_text if (not cil_text or cil_text.endswith("\n")) else (cil_text + "\n")
        new_cil_bytes = (prefix + "\n".join(addition_lines) + "\n").encode("utf-8")
        _atomic_install(cil_path, new_cil_bytes, cil_path, mode=0o644)

    if fc_original_bytes is not None:
        fc_text = fc_original_bytes.decode("utf-8")
        if VENDOR_FILE_CONTEXTS_RULE not in fc_text:
            fc_prefix = fc_text if (not fc_text or fc_text.endswith("\n")) else (fc_text + "\n")
            fc_add = f"{VENDOR_FILE_CONTEXTS_MARKER}\n{VENDOR_FILE_CONTEXTS_RULE}\n"
            _atomic_install(fc_path, (fc_prefix + fc_add).encode("utf-8"), fc_path, mode=0o644)
            fc_updated = True

    try:
        after_neverallows = hw._strict_neverallow_blocks(secilc, inputs)
        new_neverallows = (after_neverallows - baseline_neverallows) if baseline_neverallows is not None else set()
        faced_neverallows = {block for block in after_neverallows if "faced" in block}
        if new_neverallows or faced_neverallows:
            raise RuntimeError(
                f"SELinux neverallow regression detected: new={len(new_neverallows)}, faced={len(faced_neverallows)}"
            )

        out_path = vendor_selinux / "precompiled_sepolicy"
        with tempfile.TemporaryDirectory(prefix="s10-updater-sepolicy-") as td:
            compiled = Path(td) / "precompiled_sepolicy"
            cmd = [secilc, "-m", "-M", "true", "-G", "-c", "31", "-f", "/dev/null", "-N", "-o", str(compiled)]
            cmd.extend(str(p) for p in inputs)
            res = subprocess.run(cmd, capture_output=True, text=True)
            if res.returncode != 0:
                raise RuntimeError(f"secilc -N failed: {res.stderr.strip()}")
            _atomic_install(out_path, compiled.read_bytes(), out_path if out_path.is_file() else cil_path, mode=0o644)

        for part, rel in (
            ("plat", "etc/selinux/plat_sepolicy_and_mapping.sha256"),
            ("system_ext", "system_ext/etc/selinux/system_ext_sepolicy_and_mapping.sha256"),
            ("product", "product/etc/selinux/product_sepolicy_and_mapping.sha256"),
        ):
            src = system / rel
            if src.is_file():
                dst = vendor_selinux / f"precompiled_sepolicy.{part}_sepolicy_and_mapping.sha256"
                _atomic_install(dst, src.read_bytes(), dst if dst.is_file() else cil_path, mode=0o644)
    except Exception:
        if missing_rules:
            _atomic_install(cil_path, original_bytes, cil_path, mode=0o644)
        if fc_updated and fc_original_bytes is not None:
            _atomic_install(fc_path, fc_original_bytes, fc_path, mode=0o644)
        raise

    return {
        "rules_added": len(missing_rules),
        "vendor_cil_sha256": digest(cil_path),
        "vendor_file_contexts_updated": fc_updated,
        "vendor_file_contexts_sha256": digest(fc_path) if fc_path.is_file() else None,
        "precompiled_sepolicy_sha256": digest(out_path),
        "secilc_n_rc": 0,
        "baseline_neverallow_count": len(baseline_neverallows) if baseline_neverallows is not None else len(after_neverallows),
        "strict_new_neverallow_count": 0,
        "faced_neverallow_count": 0,
    }


def configure(
    checkout: Path,
    system: Path,
    vendor: Path,
    apk_path: Path,
    *,
    model: str,
    version: str = "v35-r37",
    revision: str = "r7",
    version_code: int = 37007,
    release_id: str | None = None,
    build_date_utc: int | None = None,
) -> dict:
    """Integrate YuROMUpdater priv-app, permissions, init dir, identity props, and SELinux policy into R37 r7+ trees."""
    checkout_p = Path(checkout)
    system_p = Path(system)
    vendor_p = Path(vendor)
    apk_p = Path(apk_path)

    apk_info = install_updater_apk(checkout_p, system_p, apk_p)
    perms_info = install_permissions_and_init(system_p)
    identity_info = stamp_yurom_identity(
        system_p,
        model=model,
        version=version,
        revision=revision,
        version_code=version_code,
        release_id=release_id,
        build_date_utc=build_date_utc,
    )
    sepolicy_info = patch_and_compile_sepolicy(checkout_p, system_p, vendor_p)
    return {
        "model": model,
        "apk": apk_info,
        "permissions_and_init": perms_info,
        "identity": identity_info,
        "sepolicy": sepolicy_info,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--system", type=Path, required=True)
    parser.add_argument("--vendor", type=Path, required=True)
    parser.add_argument("--apk", type=Path, required=True)
    parser.add_argument("--model", choices=sorted(MODELS), required=True)
    parser.add_argument("--version", default="v35-r37")
    parser.add_argument("--revision", default="r7")
    parser.add_argument("--version-code", type=int, default=37007)
    parser.add_argument("--release-id")
    parser.add_argument("--build-date-utc", type=int)
    args = parser.parse_args(argv)

    result = configure(
        args.checkout,
        args.system,
        args.vendor,
        args.apk,
        model=args.model,
        version=args.version,
        revision=args.revision,
        version_code=args.version_code,
        release_id=args.release_id,
        build_date_utc=args.build_date_utc,
    )
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
