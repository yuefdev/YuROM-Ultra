#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Generate and strictly validate schema 1 yurom-ota-manifest.json files for Exynos S10."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import time
import zipfile

from s10_models import MODELS, digest

SCHEMA = 1
CACHE_STAGING_LIMIT_BYTES = 400 * 1024 * 1024  # 400 MiB safe ceiling inside 600 MiB /cache
VALID_KINDS = ("hotfix-single", "full-multipart", "full-zip64-bootstrap")
VALID_CHANNELS = ("stable", "beta", "nightly")
VALID_STAGING = ("cache", "external_or_unencrypted_data")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
PATCH_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")


def recommended_staging_for(total_bytes):
    if not isinstance(total_bytes, int) or isinstance(total_bytes, bool) or total_bytes <= 0:
        raise ValueError(f"total_bytes must be a positive integer: {total_bytes!r}")
    return "cache" if total_bytes <= CACHE_STAGING_LIMIT_BYTES else "external_or_unencrypted_data"


def _validate_url(url, *, allow_http=False):
    if not isinstance(url, str) or not url or any(ch.isspace() for ch in url):
        raise ValueError(f"Invalid download URL: {url!r}")
    if url.startswith("https://"):
        return
    if allow_http and url.startswith("http://"):
        return
    raise ValueError(f"Download URL must use https:// (got {url!r})")


def _validate_basename(name):
    if not isinstance(name, str) or not name or Path(name).name != name or ".." in name:
        raise ValueError(f"File name must be a safe basename: {name!r}")


def _validate_sha256(value, label="sha256"):
    if not isinstance(value, str) or not SHA256_RE.fullmatch(value):
        raise ValueError(f"Invalid 64-char lowercase hex {label}: {value!r}")


def measure_file(path, *, expected_bytes=None, expected_sha256=None):
    """Read actual size and SHA-256 of a release artifact on disk and verify against optional pins."""
    target = Path(path)
    if target.is_symlink() or not target.is_file():
        raise FileNotFoundError(f"Release file does not exist or is not a regular file: {target}")
    actual_bytes = target.stat().st_size
    if actual_bytes <= 0:
        raise ValueError(f"Release file is empty: {target}")
    actual_sha = digest(target)
    if expected_bytes is not None and actual_bytes != expected_bytes:
        raise ValueError(f"Size mismatch for {target.name}: disk={actual_bytes}, expected={expected_bytes}")
    if expected_sha256 is not None:
        _validate_sha256(expected_sha256, label=f"expected sha256 for {target.name}")
        if actual_sha != expected_sha256:
            raise ValueError(f"SHA-256 mismatch for {target.name}: disk={actual_sha}, expected={expected_sha256}")
    return actual_bytes, actual_sha


def validate_release(release, *, allow_http=False):
    """Validate a single release object against the schema 1 OTA manifest contract."""
    if not isinstance(release, dict):
        raise ValueError("Release entry must be an object")
    rid = release.get("id")
    if not isinstance(rid, str) or not ID_RE.fullmatch(rid):
        raise ValueError(f"Invalid release id: {rid!r}")
    version_code = release.get("version_code")
    if not isinstance(version_code, int) or isinstance(version_code, bool) or version_code <= 0:
        raise ValueError(f"{rid}: version_code must be a positive integer")
    kind = release.get("kind")
    if kind not in VALID_KINDS:
        raise ValueError(f"{rid}: unsupported release kind {kind!r}")
    channel = release.get("channel")
    if channel not in VALID_CHANNELS:
        raise ValueError(f"{rid}: unsupported channel {channel!r}")
    for key in ("rom", "version", "revision"):
        val = release.get(key)
        if not isinstance(val, str) or not val.strip():
            raise ValueError(f"{rid}: {key} must be a non-empty string")
    build_date_utc = release.get("build_date_utc")
    if not isinstance(build_date_utc, int) or isinstance(build_date_utc, bool) or build_date_utc <= 0:
        raise ValueError(f"{rid}: build_date_utc must be a positive integer")
    security_patch = release.get("security_patch")
    if not isinstance(security_patch, str) or not PATCH_RE.fullmatch(security_patch):
        raise ValueError(f"{rid}: security_patch must be YYYY-MM-DD (got {security_patch!r})")
    for list_key in ("min_installed_versions", "compatible_upgrade_sources"):
        lst = release.get(list_key)
        if not isinstance(lst, list) or not all(isinstance(x, str) and x.strip() for x in lst):
            raise ValueError(f"{rid}: {list_key} must be a list of non-empty strings")
    for bool_key in ("format_data_required", "ors_post_wipe_cache"):
        if not isinstance(release.get(bool_key), bool):
            raise ValueError(f"{rid}: {bool_key} must be a boolean")

    files = release.get("files")
    if not isinstance(files, list) or not files:
        raise ValueError(f"{rid}: files[] must be a non-empty list")
    seen_names = set()
    roles = []
    by_name = {}
    total_bytes = 0
    for entry in files:
        if not isinstance(entry, dict):
            raise ValueError(f"{rid}: each file entry must be an object")
        name = entry.get("name")
        _validate_basename(name)
        if name in seen_names:
            raise ValueError(f"{rid}: duplicate file entry {name!r}")
        seen_names.add(name)
        role = entry.get("role")
        if role not in ("hotfix", "installer", "data_part", "payload"):
            raise ValueError(f"{rid}: invalid file role {role!r} for {name}")
        size = entry.get("bytes")
        if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
            raise ValueError(f"{rid}: invalid byte size for {name}: {size!r}")
        _validate_sha256(entry.get("sha256"), label=f"sha256 for {name}")
        urls = entry.get("urls")
        if not isinstance(urls, list) or not urls:
            raise ValueError(f"{rid}: urls[] must be a non-empty list for {name}")
        for url in urls:
            _validate_url(url, allow_http=allow_http)
        roles.append(role)
        by_name[name] = entry
        total_bytes += size

    installer_file = release.get("installer_file")
    _validate_basename(installer_file)
    if installer_file not in by_name:
        raise ValueError(f"{rid}: installer_file {installer_file!r} is not listed in files[]")

    if kind == "hotfix-single":
        if roles != ["hotfix"]:
            raise ValueError(f"{rid}: hotfix-single must contain exactly one file with role 'hotfix' (got {roles})")
        if by_name[installer_file]["role"] != "hotfix":
            raise ValueError(f"{rid}: installer_file must reference the hotfix entry")
    elif kind == "full-multipart":
        if roles.count("installer") != 1 or any(r not in ("installer", "data_part") for r in roles) or roles.count("data_part") < 1:
            raise ValueError(f"{rid}: full-multipart requires 1 'installer' and >=1 'data_part' entries (got {roles})")
        if by_name[installer_file]["role"] != "installer":
            raise ValueError(f"{rid}: installer_file must reference the 'installer' entry")
    elif kind == "full-zip64-bootstrap":
        if sorted(roles) != ["installer", "payload"]:
            raise ValueError(f"{rid}: full-zip64-bootstrap requires exactly 1 'installer' and 1 'payload' entry (got {roles})")
        if by_name[installer_file]["role"] != "installer":
            raise ValueError(f"{rid}: installer_file must reference the 'installer' entry")

    expected_staging = recommended_staging_for(total_bytes)
    staging = release.get("recommended_staging")
    if staging not in VALID_STAGING or staging != expected_staging:
        raise ValueError(f"{rid}: recommended_staging={staging!r} does not match expected {expected_staging!r} for {total_bytes} bytes")

    changelog = release.get("changelog")
    if not isinstance(changelog, dict):
        raise ValueError(f"{rid}: changelog must be an object with 'en' and 'tr'")
    for lang in ("en", "tr"):
        text = changelog.get(lang)
        if not isinstance(text, str) or not text.strip():
            raise ValueError(f"{rid}: changelog.{lang} must be a non-empty string")

    applied_check = release.get("applied_check")
    if applied_check is not None:
        if not isinstance(applied_check, dict):
            raise ValueError(f"{rid}: applied_check must be an object when present")
        if "path" in applied_check:
            p = applied_check["path"]
            if not isinstance(p, str) or not p.startswith("/") or ".." in p or any(ord(ch) <= 0x20 for ch in p):
                raise ValueError(f"{rid}: applied_check.path must be a clean absolute path")
            has_hash = False
            if "sha256" in applied_check:
                _validate_sha256(applied_check["sha256"], label=f"{rid} applied_check.sha256")
                has_hash = True
            if "sha256_any" in applied_check:
                any_list = applied_check["sha256_any"]
                if not isinstance(any_list, list) or not any_list:
                    raise ValueError(f"{rid}: applied_check.sha256_any must be a non-empty list")
                for idx, item in enumerate(any_list):
                    _validate_sha256(item, label=f"{rid} applied_check.sha256_any[{idx}]")
                has_hash = True
            if not has_hash:
                raise ValueError(f"{rid}: applied_check with 'path' must specify 'sha256' and/or 'sha256_any'")
        elif "prop" in applied_check:
            if not isinstance(applied_check["prop"], str) or not applied_check["prop"].strip():
                raise ValueError(f"{rid}: applied_check.prop must be a non-empty string")
            has_matcher = False
            for eq_key in ("prop_equals", "equals", "value"):
                if eq_key in applied_check:
                    val = applied_check[eq_key]
                    if not isinstance(val, str) or not val.strip():
                        raise ValueError(f"{rid}: applied_check.{eq_key} must be a non-empty string")
                    has_matcher = True
            if "prop_min_int" in applied_check:
                min_int = applied_check["prop_min_int"]
                if not isinstance(min_int, int) or isinstance(min_int, bool):
                    raise ValueError(f"{rid}: applied_check.prop_min_int must be an integer")
                has_matcher = True
            if not has_matcher:
                raise ValueError(
                    f"{rid}: applied_check with 'prop' must specify one of 'prop_equals', 'equals', 'value', or 'prop_min_int'"
                )
        else:
            raise ValueError(f"{rid}: applied_check must specify 'path' or 'prop'")


def validate_manifest(manifest, *, allow_http=False):
    """Validate an entire schema 1 yurom-ota-manifest.json document."""
    if not isinstance(manifest, dict):
        raise ValueError("Manifest root must be a JSON object")
    if manifest.get("schema") != SCHEMA:
        raise ValueError(f"Unsupported manifest schema: {manifest.get('schema')!r}")
    gen = manifest.get("generated_utc")
    if not isinstance(gen, int) or isinstance(gen, bool) or gen <= 0:
        raise ValueError(f"generated_utc must be a positive integer: {gen!r}")
    devices = manifest.get("devices")
    if not isinstance(devices, dict) or not devices:
        raise ValueError("Manifest devices map must be a non-empty object")
    for model, dev in devices.items():
        if model not in MODELS:
            raise ValueError(f"Unregistered model in manifest: {model!r}")
        if not isinstance(dev, dict):
            raise ValueError(f"{model}: device entry must be an object")
        expected_codename = MODELS[model]["device"]
        if dev.get("codename") != expected_codename:
            raise ValueError(f"{model}: codename must be {expected_codename!r} (got {dev.get('codename')!r})")
        releases = dev.get("releases")
        if not isinstance(releases, list) or not releases:
            raise ValueError(f"{model}: releases[] must be a non-empty list")
        seen_ids = set()
        for rel in releases:
            validate_release(rel, allow_http=allow_http)
            if rel["id"] in seen_ids:
                raise ValueError(f"{model}: duplicate release id {rel['id']!r}")
            seen_ids.add(rel["id"])
    return manifest


def _format_urls(templates, *, model, name, release_id):
    return [tmpl.format(model=model, name=name, release_id=release_id) for tmpl in templates]


def build_hotfix_releases_from_source(
    hotfix_zip,
    *,
    hotfix_json=None,
    release_id=None,
    version_code=3700601,
    channel="stable",
    rom="YuROM Ultra",
    version="v35-r37",
    revision=None,
    build_date_utc=None,
    security_patch="2026-08-05",
    min_installed_versions=("v35-r37-r1", "v35-r37-r6"),
    compatible_upgrade_sources=("v35-r37-r1", "v35-r37-r3", "v35-r37-r4", "v35-r37-r5", "v35-r37-r6"),
    url_templates=(),
    changelog_en=None,
    changelog_tr=None,
    models=None,
    applied_check=None,
    ors_post_wipe_cache=False,
    allow_http=False,
):
    """Build verified per-model hotfix-single release entries from a hotfix ZIP and/or hotfix JSON record."""
    zip_path = Path(hotfix_zip)
    meta = {}
    if hotfix_json is not None:
        meta = json.loads(Path(hotfix_json).read_text(encoding="utf-8"))
    with zipfile.ZipFile(zip_path) as archive:
        if "artisan/manifest.json" in archive.namelist():
            embedded = json.loads(archive.read("artisan/manifest.json"))
            meta = {**embedded, **meta}

    expected_bytes = meta.get("zip_bytes")
    expected_sha = meta.get("zip_sha256")
    actual_bytes, actual_sha = measure_file(zip_path, expected_bytes=expected_bytes, expected_sha256=expected_sha)

    target_models = tuple(models) if models else tuple(sorted(meta.get("models", MODELS).keys()))
    for model in target_models:
        if model not in MODELS:
            raise ValueError(f"Unregistered model: {model}")

    rev = revision or meta.get("version") or "r1"
    rid = release_id or f"v35-r37-hotfix-{rev}"
    bdate = build_date_utc or int(zip_path.stat().st_mtime)
    if not url_templates:
        url_templates = (
            f"https://github.com/yuefdev/YuROM-Ultra/releases/download/{rid}/{{name}}",
        )

    fixes = meta.get("fixes") or []
    en_text = changelog_en or (
        "\n".join(f"- {item}" for item in fixes) if fixes else f"- YuROM hotfix {rid}"
    )
    tr_text = changelog_tr or en_text

    per_model = {}
    for model in target_models:
        model_applied_check = applied_check
        if model_applied_check is None and isinstance(meta.get("models"), dict):
            m_info = meta["models"].get(model, {})
            if isinstance(m_info, dict) and "tethering_overlay_sha256" in m_info:
                model_applied_check = {
                    "path": "/vendor/overlay/TetheringGoogleOverlay/TetheringGoogleOverlay.apk",
                    "sha256": m_info["tethering_overlay_sha256"],
                }
        rel = {
            "id": rid,
            "version_code": int(version_code),
            "kind": "hotfix-single",
            "channel": channel,
            "rom": rom,
            "version": version,
            "revision": rev,
            "build_date_utc": int(bdate),
            "security_patch": security_patch,
            "min_installed_versions": list(min_installed_versions),
            "compatible_upgrade_sources": list(compatible_upgrade_sources),
            "format_data_required": False,
            "recommended_staging": recommended_staging_for(actual_bytes),
            "ors_post_wipe_cache": bool(ors_post_wipe_cache),
            "installer_file": zip_path.name,
            "files": [
                {
                    "name": zip_path.name,
                    "role": "hotfix",
                    "bytes": actual_bytes,
                    "sha256": actual_sha,
                    "urls": _format_urls(url_templates, model=model, name=zip_path.name, release_id=rid),
                }
            ],
            "changelog": {
                "tr": tr_text,
                "en": en_text,
            },
        }
        if model_applied_check is not None:
            rel["applied_check"] = model_applied_check
        validate_release(rel, allow_http=allow_http)
        per_model[model] = rel
    return per_model


def build_release_from_package_json(
    package_json_path,
    *,
    files_dir=None,
    release_id=None,
    version_code=37007,
    channel="stable",
    build_date_utc=None,
    security_patch="2026-08-05",
    min_installed_versions=None,
    compatible_upgrade_sources=None,
    url_templates=(),
    changelog_en=None,
    changelog_tr=None,
    ors_post_wipe_cache=None,
    allow_http=False,
):
    """Build a verified full-multipart or full-zip64-bootstrap release entry from PACKAGE.json or bootstrap-package.json."""
    pkg_path = Path(package_json_path)
    data = json.loads(pkg_path.read_text(encoding="utf-8"))
    base_dir = Path(files_dir) if files_dir is not None else pkg_path.parent
    model = data.get("model")
    if model not in MODELS:
        raise ValueError(f"{pkg_path}: unknown model {model!r}")

    version = data.get("version", "v35-r37")
    revision = data.get("packaging_revision") or data.get("revision") or "r1"
    rid = release_id or (f"{version}-{revision}" if not str(version).endswith(f"-{revision}") else str(version))
    rom = data.get("rom", "YuROM Ultra")
    bdate = build_date_utc or int(pkg_path.stat().st_mtime)
    if not url_templates:
        url_templates = (
            f"https://github.com/yuefdev/YuROM-Ultra/releases/download/{rid}/{{name}}",
        )

    files = []
    if data.get("kind") == "twrp-zip64-compatibility-launcher" or ("launcher_file" in data and "payload_file" in data):
        kind = "full-zip64-bootstrap"
        installer_name = data["launcher_file"]
        payload_name = data["payload_file"]
        inst_bytes, inst_sha = measure_file(
            base_dir / installer_name,
            expected_bytes=data.get("launcher_bytes"),
            expected_sha256=data.get("launcher_sha256"),
        )
        pay_bytes, pay_sha = measure_file(
            base_dir / payload_name,
            expected_bytes=data.get("payload_bytes"),
            expected_sha256=data.get("payload_sha256"),
        )
        files.append({
            "name": installer_name,
            "role": "installer",
            "bytes": inst_bytes,
            "sha256": inst_sha,
            "urls": _format_urls(url_templates, model=model, name=installer_name, release_id=rid),
        })
        files.append({
            "name": payload_name,
            "role": "payload",
            "bytes": pay_bytes,
            "sha256": pay_sha,
            "urls": _format_urls(url_templates, model=model, name=payload_name, release_id=rid),
        })
        unified = data.get("installation_modes") == ["clean", "verified-upgrade"]
        format_required = not unified
        inferred_sources = data.get("upgrade_sources") or ([data["upgrade_source"]] if "upgrade_source" in data else [])
    elif data.get("format") == "classic-multipart-no-zip64" or ("installer" in data and "parts" in data):
        kind = "full-multipart"
        installer_spec = data["installer"]
        installer_name = installer_spec["name"]
        inst_bytes, inst_sha = measure_file(
            base_dir / installer_name,
            expected_bytes=installer_spec.get("bytes"),
            expected_sha256=installer_spec.get("sha256"),
        )
        files.append({
            "name": installer_name,
            "role": "installer",
            "bytes": inst_bytes,
            "sha256": inst_sha,
            "urls": _format_urls(url_templates, model=model, name=installer_name, release_id=rid),
        })
        for part in data["parts"]:
            pname = part["name"]
            p_bytes, p_sha = measure_file(
                base_dir / pname,
                expected_bytes=part.get("bytes"),
                expected_sha256=part.get("sha256"),
            )
            files.append({
                "name": pname,
                "role": "data_part",
                "bytes": p_bytes,
                "sha256": p_sha,
                "urls": _format_urls(url_templates, model=model, name=pname, release_id=rid),
            })
        format_required = bool(data.get("clean_install_required", True))
        inferred_sources = data.get("upgrade_sources") or ([data["upgrade_source"]] if "upgrade_source" in data else [])
    else:
        raise ValueError(f"{pkg_path}: unrecognized package metadata structure")

    total_bytes = sum(f["bytes"] for f in files)
    compat = list(compatible_upgrade_sources) if compatible_upgrade_sources is not None else list(inferred_sources)
    min_ver = list(min_installed_versions) if min_installed_versions is not None else list(compat)
    wipe_cache = True if ors_post_wipe_cache is None else bool(ors_post_wipe_cache)
    en_text = changelog_en or f"- {rom} {rid} release for {model}"
    tr_text = changelog_tr or f"- {model} için {rom} {rid} sürümü"

    release = {
        "id": rid,
        "version_code": int(version_code),
        "kind": kind,
        "channel": channel,
        "rom": rom,
        "version": version,
        "revision": revision,
        "build_date_utc": int(bdate),
        "security_patch": security_patch,
        "min_installed_versions": min_ver,
        "compatible_upgrade_sources": compat,
        "format_data_required": format_required,
        "recommended_staging": recommended_staging_for(total_bytes),
        "ors_post_wipe_cache": wipe_cache,
        "installer_file": installer_name,
        "files": files,
        "changelog": {
            "tr": tr_text,
            "en": en_text,
        },
    }
    validate_release(release, allow_http=allow_http)
    return model, release


def build_release_from_explicit_files(
    *,
    model,
    release_id,
    version_code,
    kind,
    file_specs,
    installer_file=None,
    channel="stable",
    rom="YuROM Ultra",
    version="v35-r37",
    revision="r7",
    build_date_utc=None,
    security_patch="2026-08-05",
    min_installed_versions=(),
    compatible_upgrade_sources=(),
    format_data_required=False,
    ors_post_wipe_cache=None,
    changelog_en=None,
    changelog_tr=None,
    applied_check=None,
    allow_http=False,
):
    """Build a verified release entry from explicit (role, path, urls) dicts by hashing files on disk."""
    if model not in MODELS:
        raise ValueError(f"Unregistered model: {model}")
    files = []
    inferred_installer = None
    for spec in file_specs:
        role = spec["role"]
        path = Path(spec["path"])
        actual_bytes, actual_sha = measure_file(
            path,
            expected_bytes=spec.get("bytes"),
            expected_sha256=spec.get("sha256"),
        )
        urls = list(spec.get("urls") or [])
        if not urls and spec.get("url_templates"):
            urls = _format_urls(spec["url_templates"], model=model, name=path.name, release_id=release_id)
        files.append({
            "name": path.name,
            "role": role,
            "bytes": actual_bytes,
            "sha256": actual_sha,
            "urls": urls,
        })
        if role in ("installer", "hotfix") and inferred_installer is None:
            inferred_installer = path.name

    inst_name = installer_file or inferred_installer
    total_bytes = sum(f["bytes"] for f in files)
    wipe_cache = (kind != "hotfix-single") if ors_post_wipe_cache is None else bool(ors_post_wipe_cache)
    bdate = build_date_utc or int(time.time())
    release = {
        "id": release_id,
        "version_code": int(version_code),
        "kind": kind,
        "channel": channel,
        "rom": rom,
        "version": version,
        "revision": revision,
        "build_date_utc": int(bdate),
        "security_patch": security_patch,
        "min_installed_versions": list(min_installed_versions),
        "compatible_upgrade_sources": list(compatible_upgrade_sources),
        "format_data_required": bool(format_data_required),
        "recommended_staging": recommended_staging_for(total_bytes),
        "ors_post_wipe_cache": wipe_cache,
        "installer_file": inst_name,
        "files": files,
        "changelog": {
            "tr": changelog_tr or f"- {model} için {rom} {release_id}",
            "en": changelog_en or f"- {rom} {release_id} for {model}",
        },
    }
    if applied_check is not None:
        release["applied_check"] = applied_check
    validate_release(release, allow_http=allow_http)
    return release


def assemble_manifest(devices_releases, *, generated_utc=None, allow_http=False):
    """Assemble and validate a deterministic schema 1 yurom-ota-manifest.json dictionary."""
    gen = int(time.time()) if generated_utc is None else int(generated_utc)
    devices = {}
    for model in sorted(devices_releases):
        if model not in MODELS:
            raise ValueError(f"Unregistered model: {model}")
        devices[model] = {
            "codename": MODELS[model]["device"],
            "releases": list(devices_releases[model]),
        }
    manifest = {
        "schema": SCHEMA,
        "generated_utc": gen,
        "devices": devices,
    }
    return validate_manifest(manifest, allow_http=allow_http)


def write_manifest(manifest, output_path, *, allow_http=False):
    """Validate, deterministically serialize, and write manifest + .sha256 sidecar."""
    validate_manifest(manifest, allow_http=allow_http)
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    output.write_bytes(payload)
    checksum = hashlib.sha256(payload).hexdigest()
    sidecar = output.with_name(output.name + ".sha256")
    sidecar.write_text(f"{checksum}  {output.name}\n", encoding="utf-8")
    return checksum, sidecar


def build_from_spec(spec_path, *, allow_http=False):
    """Build a complete manifest from a structured JSON specification file."""
    spec = json.loads(Path(spec_path).read_text(encoding="utf-8"))
    devices_releases = {}
    for item in spec.get("releases", []):
        source_type = item.get("source", "explicit")
        if source_type == "hotfix":
            per_model = build_hotfix_releases_from_source(
                item["zip"],
                hotfix_json=item.get("hotfix_json"),
                release_id=item.get("id"),
                version_code=item.get("version_code", 3700601),
                channel=item.get("channel", "stable"),
                rom=item.get("rom", "YuROM Ultra"),
                version=item.get("version", "v35-r37"),
                revision=item.get("revision"),
                build_date_utc=item.get("build_date_utc"),
                security_patch=item.get("security_patch", "2026-08-05"),
                min_installed_versions=item.get("min_installed_versions", ("v35-r37-r1", "v35-r37-r6")),
                compatible_upgrade_sources=item.get("compatible_upgrade_sources", ("v35-r37-r1", "v35-r37-r6")),
                url_templates=tuple(item.get("url_templates", ())),
                changelog_en=item.get("changelog", {}).get("en"),
                changelog_tr=item.get("changelog", {}).get("tr"),
                models=item.get("models"),
                applied_check=item.get("applied_check"),
                ors_post_wipe_cache=item.get("ors_post_wipe_cache", False),
                allow_http=allow_http,
            )
            for model, rel in per_model.items():
                devices_releases.setdefault(model, []).append(rel)
        elif source_type == "package_json":
            model, rel = build_release_from_package_json(
                item["package_json"],
                files_dir=item.get("files_dir"),
                release_id=item.get("id"),
                version_code=item.get("version_code", 37007),
                channel=item.get("channel", "stable"),
                build_date_utc=item.get("build_date_utc"),
                security_patch=item.get("security_patch", "2026-08-05"),
                min_installed_versions=item.get("min_installed_versions"),
                compatible_upgrade_sources=item.get("compatible_upgrade_sources"),
                url_templates=tuple(item.get("url_templates", ())),
                changelog_en=item.get("changelog", {}).get("en"),
                changelog_tr=item.get("changelog", {}).get("tr"),
                ors_post_wipe_cache=item.get("ors_post_wipe_cache"),
                allow_http=allow_http,
            )
            devices_releases.setdefault(model, []).append(rel)
        elif source_type == "explicit":
            models = item.get("models") or [item["model"]]
            for model in models:
                rel = build_release_from_explicit_files(
                    model=model,
                    release_id=item["id"],
                    version_code=item["version_code"],
                    kind=item["kind"],
                    file_specs=item["files"],
                    installer_file=item.get("installer_file"),
                    channel=item.get("channel", "stable"),
                    rom=item.get("rom", "YuROM Ultra"),
                    version=item.get("version", "v35-r37"),
                    revision=item.get("revision", "r7"),
                    build_date_utc=item.get("build_date_utc"),
                    security_patch=item.get("security_patch", "2026-08-05"),
                    min_installed_versions=item.get("min_installed_versions", ()),
                    compatible_upgrade_sources=item.get("compatible_upgrade_sources", ()),
                    format_data_required=item.get("format_data_required", False),
                    ors_post_wipe_cache=item.get("ors_post_wipe_cache"),
                    changelog_en=item.get("changelog", {}).get("en"),
                    changelog_tr=item.get("changelog", {}).get("tr"),
                    applied_check=item.get("applied_check"),
                    allow_http=allow_http,
                )
                devices_releases.setdefault(model, []).append(rel)
        else:
            raise ValueError(f"Unknown spec release source: {source_type!r}")
    return assemble_manifest(
        devices_releases,
        generated_utc=spec.get("generated_utc"),
        allow_http=allow_http,
    )


def _parse_file_arg(raw):
    if "=" not in raw:
        raise argparse.ArgumentTypeError("Expected role=path (e.g. hotfix=/path/to/fix.zip)")
    role, path = raw.split("=", 1)
    return {"role": role.strip(), "path": path.strip()}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="Output path for yurom-ota-manifest.json")
    parser.add_argument("--spec", type=Path, help="JSON spec describing one or more releases across models")
    parser.add_argument("--from-hotfix-json", type=Path, help="Hotfix metadata JSON (e.g. tethering-hotfix-apply.json)")
    parser.add_argument("--hotfix-zip", type=Path, help="Hotfix ZIP file on disk to measure and verify")
    parser.add_argument("--from-package-json", type=Path, action="append", default=[],
                        help="PACKAGE.json or bootstrap-package.json path(s)")
    parser.add_argument("--files-dir", type=Path, help="Optional directory containing files referenced by --from-package-json")
    parser.add_argument("--kind", choices=VALID_KINDS, help="Explicit release kind (when using --file)")
    parser.add_argument("--file", type=_parse_file_arg, action="append", default=[],
                        help="Explicit file spec role=path (repeatable)")
    parser.add_argument("--installer-file", help="Override installer_file basename for explicit --file mode")
    parser.add_argument("--models", default="SM-G970F,SM-G973F,SM-G975F", help="Comma-separated models")
    parser.add_argument("--id", dest="release_id", help="Release ID (e.g. v35-r37-hotfix-tether-r1)")
    parser.add_argument("--version-code", type=int, default=3700601, help="Monotonic integer version_code")
    parser.add_argument("--channel", choices=VALID_CHANNELS, default="stable")
    parser.add_argument("--rom", default="YuROM Ultra")
    parser.add_argument("--version", default="v35-r37")
    parser.add_argument("--revision", default="r1")
    parser.add_argument("--build-date-utc", type=int)
    parser.add_argument("--generated-utc", type=int)
    parser.add_argument("--security-patch", default="2026-08-05")
    parser.add_argument("--min-installed-versions", default="v35-r37-r1,v35-r37-r6")
    parser.add_argument("--compatible-upgrade-sources", default="v35-r37-r1,v35-r37-r6")
    parser.add_argument("--format-data-required", action="store_true")
    parser.add_argument("--ors-post-wipe-cache", choices=("true", "false"))
    parser.add_argument("--url-template", action="append", default=[],
                        help="Download URL template(s) supporting {model}, {name}, {release_id}")
    parser.add_argument("--changelog-en", help="English changelog text")
    parser.add_argument("--changelog-tr", help="Turkish changelog text")
    parser.add_argument("--allow-http", action="store_true", help="Allow http:// URLs (testing only)")
    args = parser.parse_args(argv)

    if args.spec:
        manifest = build_from_spec(args.spec, allow_http=args.allow_http)
    else:
        devices_releases = {}
        min_vers = [x.strip() for x in args.min_installed_versions.split(",") if x.strip()]
        compat = [x.strip() for x in args.compatible_upgrade_sources.split(",") if x.strip()]
        models = [x.strip() for x in args.models.split(",") if x.strip()]
        wipe_override = None if args.ors_post_wipe_cache is None else (args.ors_post_wipe_cache == "true")

        if args.hotfix_zip or args.from_hotfix_json:
            if not args.hotfix_zip:
                raise SystemExit("--hotfix-zip is required when using --from-hotfix-json")
            per_model = build_hotfix_releases_from_source(
                args.hotfix_zip,
                hotfix_json=args.from_hotfix_json,
                release_id=args.release_id,
                version_code=args.version_code,
                channel=args.channel,
                rom=args.rom,
                version=args.version,
                revision=args.revision,
                build_date_utc=args.build_date_utc,
                security_patch=args.security_patch,
                min_installed_versions=min_vers,
                compatible_upgrade_sources=compat,
                url_templates=tuple(args.url_template),
                changelog_en=args.changelog_en,
                changelog_tr=args.changelog_tr,
                models=models,
                ors_post_wipe_cache=False if wipe_override is None else wipe_override,
                allow_http=args.allow_http,
            )
            for model, rel in per_model.items():
                devices_releases.setdefault(model, []).append(rel)

        for pkg_json in args.from_package_json:
            model, rel = build_release_from_package_json(
                pkg_json,
                files_dir=args.files_dir,
                release_id=args.release_id,
                version_code=args.version_code,
                channel=args.channel,
                build_date_utc=args.build_date_utc,
                security_patch=args.security_patch,
                min_installed_versions=min_vers,
                compatible_upgrade_sources=compat,
                url_templates=tuple(args.url_template),
                changelog_en=args.changelog_en,
                changelog_tr=args.changelog_tr,
                ors_post_wipe_cache=wipe_override,
                allow_http=args.allow_http,
            )
            devices_releases.setdefault(model, []).append(rel)

        if args.file:
            if not args.kind or not args.release_id:
                raise SystemExit("--kind and --id are required with --file")
            for model in models:
                specs = []
                for item in args.file:
                    specs.append({
                        **item,
                        "url_templates": tuple(args.url_template) or (
                            f"https://github.com/yuefdev/YuROM-Ultra/releases/download/{args.release_id}/{{name}}",
                        ),
                    })
                rel = build_release_from_explicit_files(
                    model=model,
                    release_id=args.release_id,
                    version_code=args.version_code,
                    kind=args.kind,
                    file_specs=specs,
                    installer_file=args.installer_file,
                    channel=args.channel,
                    rom=args.rom,
                    version=args.version,
                    revision=args.revision,
                    build_date_utc=args.build_date_utc,
                    security_patch=args.security_patch,
                    min_installed_versions=min_vers,
                    compatible_upgrade_sources=compat,
                    format_data_required=args.format_data_required,
                    ors_post_wipe_cache=wipe_override,
                    changelog_en=args.changelog_en,
                    changelog_tr=args.changelog_tr,
                    allow_http=args.allow_http,
                )
                devices_releases.setdefault(model, []).append(rel)

        if not devices_releases:
            raise SystemExit("Specify --spec, --hotfix-zip, --from-package-json, or --file")

        manifest = assemble_manifest(
            devices_releases,
            generated_utc=args.generated_utc,
            allow_http=args.allow_http,
        )

    checksum, sidecar = write_manifest(manifest, args.output, allow_http=args.allow_http)
    print(json.dumps({
        "output": str(args.output),
        "sha256": checksum,
        "sidecar": str(sidecar),
        "models": sorted(manifest["devices"].keys()),
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
