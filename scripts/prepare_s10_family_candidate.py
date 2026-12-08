#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Derive model ROM trees from verified stock vendor and the pinned native baseline."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile

from prepare_oneui9_s10_candidate import configure_s10_bluetooth, configure_s10_hdr, properties, set_property
from s10_boot_performance import boot_sha_for, configure_boot_performance
from s10_models import MODELS, ROOT, digest, verify_family_stock

BASE_SYSTEM = "e9791ad9887118c2cd9031dfda0417d90bd9dc052c212f31ce48f1848b5b197c"
BASE_VENDOR = "4a577d3784fd9599dc4e2b3b8d5e3fdd0c44d829e9cdd565094ae65977821af8"
VENDOR_DELTA_SHA256 = "22c1ccf3282f81d60542b1b4b53be5bdebd627e353ed903ab8e304ff502bc9c4"


def signature(path):
    if path.is_symlink():
        return ("link", os.readlink(path))
    if path.is_file():
        return ("file", digest(path))
    if path.is_dir():
        return ("directory",)
    return None


def vendor_delta(original, baseline, model_vendor):
    """Only transfer a shared patch when its complete original model input matches."""
    inventory = []
    paths = {p.relative_to(root) for root in (original, baseline) for p in root.rglob("*")}
    for relative in sorted(paths):
        before, after = signature(original / relative), signature(baseline / relative)
        if before != after:
            inventory.append((str(relative), before, after))
    if hashlib.sha256(json.dumps(inventory, separators=(",", ":")).encode()).hexdigest() != VENDOR_DELTA_SHA256:
        raise ValueError("The registered baseline vendor compatibility inventory changed")
    model = properties(model_vendor / "build.prop").get("ro.product.vendor.model")
    if model not in (["SM-G970F"], ["SM-G975F"]):
        raise ValueError("The model-specific HWC2 vendor identity is required")
    rows = []
    for relative, before, after in inventory:
        current = signature(model_vendor / relative)
        if current == after:
            continue
        # S10e has no telephoto camera; do not introduce its absent optical-zoom blob.
        if model == ["SM-G970F"] and relative == "lib64/libdualcam_optical_zoom.so" and current is None:
            continue
        if current != before or after is None:
            raise ValueError("Shared vendor compatibility patch conflicts with model hardware: " + str(relative))
        rows.append(relative)
    return rows


def apply_features(target, stock, model):
    before = target.read_text()
    reference = stock.read_text()
    source = {node.tag: node.text or "" for node in ET.fromstring(reference)}
    selected = {key: value for key, value in source.items() if key.startswith(("SEC_FLOATING_FEATURE_CAMERA_", "SEC_FLOATING_FEATURE_LCD_"))}
    for key in ("SEC_FLOATING_FEATURE_LOCKSCREEN_CONFIG_PUNCHHOLE_VI", "SEC_FLOATING_FEATURE_COMMON_CONFIG_EDGE"):
        if key in source:
            selected[key] = source[key]
    # Disable donor-only variable refresh/fullscreen AOD on the original 60 Hz panels.
    selected.update({"SEC_FLOATING_FEATURE_LCD_CONFIG_AOD_FULLSCREEN": "0", "SEC_FLOATING_FEATURE_LCD_CONFIG_AOD_BRIGHTNESS_ANIMATION": "0",
                     "SEC_FLOATING_FEATURE_BIOAUTH_CONFIG_FINGERPRINT_FEATURES": "capacitive_side" if model == "SM-G970F" else "ultrasonic_display_phone"})
    root = ET.fromstring(before)
    for node in list(root):
        if node.tag.startswith(("SEC_FLOATING_FEATURE_CAMERA_", "SEC_FLOATING_FEATURE_LCD_")) or node.tag in selected:
            root.remove(node)
    for key, value in selected.items():
        ET.SubElement(root, key).text = value
    target.write_text(ET.tostring(root, encoding="unicode") + "\n")
    return selected


def camera_preflight(system, stock, native_manifest):
    old_apk = system / "priv-app/SamsungCamera/SamsungCamera.apk"
    model_apk = stock / "priv-app/SamsungCamera/SamsungCamera.apk"
    with zipfile.ZipFile(old_apk) as old, zipfile.ZipFile(model_apk) as model:
        if old.namelist() != model.namelist():
            raise ValueError("Camera APK member inventory differs")
        for name in old.namelist():
            if not name.startswith(("META-INF/", "SEC-INF/")) and old.read(name) != model.read(name):
                raise ValueError("The model Camera code/resources require a separate adapter: " + name)
        for name, expected in native_manifest["files"].items():
            if not name.startswith("lib/"):
                continue
            leaf = Path(name).name
            patch = native_manifest["elf_changes"].get("libion.so" if leaf == "libs10.so" else leaf)
            source_name = "libion.so" if leaf == "libs10.so" else leaf
            entry = "lib/arm64-v8a/" + source_name
            if entry in model.namelist():
                checksum = hashlib.sha256(model.read(entry)).hexdigest()
            else:
                source = stock / "lib64" / source_name
                if not source.is_file():
                    source = stock.parent.parent / "vendor/lib64" / source_name
                if not source.is_file():
                    raise ValueError("Missing model Camera dependency: " + source_name)
                checksum = digest(source)
            if checksum != (patch["original_sha256"] if patch else expected):
                raise ValueError("The app-private Camera native adapter does not match model input: " + source_name)
            if digest(system / "priv-app/SamsungCamera" / name) != expected:
                raise ValueError("The baseline Camera native library changed: " + name)


def configure_runtime_compatibility(checkout, system, vendor, metadata, pde_tee=False):
    """Carry the accepted shared repairs into model preparation without repatching."""
    from prepare_oneui9_s10_candidate import (
        INIT_ENFORCING_SHA256, configure_s10_media_storage, init_enforcing_patch,
        reconcile_s10_enforcing_contexts, reconcile_s10_ims_mapping,
        reconcile_s10_secure_storage_mapping, reconcile_s10_surfaceflinger_cpuset)
    from s10_modern_camera import replace_file
    from s10_multiclientd_policy import configure as configure_multiclientd_policy
    from s10_ril_profiles import configure as configure_ril_profiles
    from s10_tethering import configure as configure_tethering
    from s10_snap import configure as configure_snap
    from s10_pde_storage import configure as configure_pde_storage, verify_configuration
    if pde_tee or 's10_pde_storage' in metadata:
        verify_configuration(system, metadata)
    stages = (
        ("s10_enforcing_contexts", reconcile_s10_enforcing_contexts, (system,)),
        ("s10_tethering_provider", configure_tethering, (checkout, system)),
        ("s10_ril_profiles", configure_ril_profiles, (system, vendor)),
        ("s10_ims_mapping", reconcile_s10_ims_mapping, (system,)),
        ("s10_secure_storage_mapping", reconcile_s10_secure_storage_mapping, (system, vendor)),
        ("s10_multiclientd_policy", configure_multiclientd_policy, (vendor,)),
        ("s10_surfaceflinger_cpuset", reconcile_s10_surfaceflinger_cpuset, (system, vendor)),
        ("s10_mainline_media_storage", configure_s10_media_storage, (system,)),
        ("s10_snap_bounded_lookup", configure_snap, (system, vendor)),
    )
    for name, _, _ in stages:
        if metadata.get(name):
            for relative, expected in metadata[name]["files"].items():
                path = system / relative
                if path.is_symlink() or not path.is_file() or digest(path) != expected:
                    raise RuntimeError("Recorded family runtime repair changed: " + relative)
            for relative, expected in metadata[name].get("vendor_files", {}).items():
                path = vendor / relative
                if path.is_symlink() or not path.is_file() or digest(path) != expected:
                    raise RuntimeError("Recorded family runtime repair changed: " + relative)
    init = system / "bin/init"
    if init.is_symlink() or not init.is_file():
        raise RuntimeError("The recorded family init must be a regular file")
    init_payload = None
    if digest(init) == INIT_ENFORCING_SHA256:
        init_record = metadata.get("init_enforcement_restoration", {})
        if init_record.get("sha256") != INIT_ENFORCING_SHA256 or init_record.get("policy_allow_rules_added") is not False:
            raise RuntimeError("The recorded Enforcing init repair changed")
    else:
        init_payload, init_record = init_enforcing_patch(init.read_bytes())
    for name, configure, inputs in stages:
        if not metadata.get(name):
            metadata[name] = configure(*inputs)
    if init_payload is not None:
        replace_file(init, init_payload, init)
    metadata["init_enforcement_restoration"] = init_record
    if pde_tee:
        metadata['s10_pde_storage'] = configure_pde_storage(system)
        metadata['ce_vold_sha256'] = metadata['s10_pde_storage']['sha256']
    # IMS and secure storage share a mapping file; record its final combined state.
    final = {relative: digest(system / relative)
             for name, _, _ in stages for relative in metadata[name]["files"]}
    if 's10_pde_storage' in metadata:
        final.update(metadata['s10_pde_storage']['files'])
    for integration in metadata.values():
        if isinstance(integration, dict) and isinstance(integration.get("files"), dict):
            integration["files"].update({name: value for name, value in final.items() if name in integration["files"]})


def configure_inherited_settings(checkout, system, metadata, model, version, bundle, endpoint=None):
    """Derive owned v35 records only after checking every inherited payload."""
    from s10_display_defaults import FILES, build, require_indicator_adapter
    from s10_modern_camera import replace_file
    from s10_telemetry import configure as configure_telemetry
    from s10_yurom_branding import signature_for_bundle

    telemetry = system / "etc/artisan-telemetry.json"
    old = metadata["telemetry"]
    expected = {"schema": 1, "endpoint": old["endpoint"], "build": metadata["distribution"]["version"]}
    if telemetry.is_symlink() or json.loads(telemetry.read_text()) != expected or not old["opt_in_required"]:
        raise ValueError("The inherited telemetry record changed")
    display = metadata["s10_display_defaults"]
    current = build(checkout, checkout / "out/host-tools/s10-display-defaults-v6")
    for name, relative in FILES.items():
        path = system / relative
        if path.is_symlink() or digest(path) != display["outputs"][name]:
            raise ValueError("The inherited display payload changed: " + relative)
    require_indicator_adapter(system, bundle)
    profile = current["models"][model]
    branding = metadata["yurom_branding"]
    brand_path = system / "etc/yurom-brand.json"
    brand = {key: value for key, value in branding.items() if key not in ("files", "signature_sha256")}
    if brand_path.is_symlink() or json.loads(brand_path.read_text()) != brand:
        raise ValueError("The inherited branding record changed")
    signature = system / "system_ext/overlay/S10SettingsSignature.apk"
    if signature.is_symlink() or digest(signature) != branding["signature_sha256"]:
        raise ValueError("The inherited branding signature changed")
    if "brand_derivation" in bundle and digest(signature_for_bundle(checkout, bundle)) != digest(signature):
        raise ValueError("The native bundle requires a different branding signature")
    for relative, expected in metadata["s10_camera_icon"]["files"].items():
        path = system / relative
        if path.is_symlink() or digest(path) != expected:
            raise ValueError("The inherited Camera icon payload changed: " + relative)
    if properties(system / "build.prop").get("ro.yurom.version") != [brand["version"]]:
        raise ValueError("The inherited public ROM version changed")
    feature_path = system / "etc/floating_feature.xml"
    feature_text = feature_path.read_text()
    if model == "SM-G973F":
        features = ET.fromstring(feature_text)
        for suffix, before, after in (("MODE", "4", "0"), ("DEFAULT_REFRESH_RATE", "120", "60"),
                                      ("SUPPORTED_REFRESH_RATE", "1,60,120", "60")):
            key = "SEC_FLOATING_FEATURE_LCD_CONFIG_HFR_" + suffix
            nodes = features.findall(key)
            if len(nodes) != 1 or nodes[0].text not in (before, after):
                raise ValueError("The inherited 60 Hz panel feature changed: " + key)
            encoded = f"<{key}>{nodes[0].text}</{key}>"
            if feature_text.count(encoded) != 1:
                raise ValueError("The inherited panel feature encoding changed: " + key)
            feature_text = feature_text.replace(encoded, f"<{key}>{after}</{key}>", 1)

    # Use the original endpoint validator without removing the inherited record.
    with tempfile.TemporaryDirectory(prefix="s10-family-telemetry-") as temporary:
        stage = Path(temporary)
        (stage / "etc").mkdir()
        shutil.copy2(system / "etc/floating_feature.xml", stage / "etc/floating_feature.xml")
        updated = configure_telemetry(stage, version, old["endpoint"] if endpoint is None else endpoint)
        replace_file(telemetry, (stage / "etc/artisan-telemetry.json").read_bytes(), telemetry)
    for name, relative in FILES.items():
        target = system / relative
        replace_file(target, (checkout / "out/host-tools/s10-display-defaults-v6" / name).read_bytes(), target)
    set_property(system / "build.prop", "ro.yurom.version", version, brand["version"])
    brand.update({"model": model, "version": version})
    replace_file(brand_path, (json.dumps(brand, indent=2) + "\n").encode(), brand_path)
    if feature_text != feature_path.read_text():
        replace_file(feature_path, feature_text.encode(), feature_path)
    metadata["telemetry"] = {**updated, "files": {"etc/artisan-telemetry.json": digest(telemetry)}}
    metadata["yurom_branding"] = {**branding, **brand}
    metadata["s10_display_defaults"] = {**display, **current, "model": model,
        "camera_inset_portrait_dp": profile["portrait_indicator_padding_dp"],
        "default_native_mode": profile["default_mode"], "default_density": profile["default_density"]}


def prepare(args):
    resume = args.resume_copy and args.output.is_dir() and {p.name for p in args.output.iterdir()} == {"tree"}
    if (os.geteuid() != 0 or (args.output.exists() and not resume) or not args.output.parent.is_dir()
            or not args.records.is_dir() or args.records.resolve().is_relative_to(ROOT)):
        raise ValueError("Linux root, new candidate output and existing external records are required")
    metadata = json.loads((args.baseline / "input.json").read_text())
    if metadata.get("model") != "SM-G973F" or digest(args.baseline / "system.img") != BASE_SYSTEM or digest(args.baseline / "vendor.img") != BASE_VENDOR:
        raise ValueError("The pinned original-layout native v35 baseline is required")
    if args.pde_tee or 's10_pde_storage' in metadata:
        from s10_pde_storage import verify_configuration
        if args.pde_bundle:
            from s10_personal_data import configure as configure_pde
            # Validate the bundle's TRUE-to-FALSE transition without touching either candidate.
            with tempfile.TemporaryDirectory(prefix='s10-pde-preflight-') as temporary:
                stage = Path(temporary)
                for name in ('bin/vold', 'etc/floating_feature.xml', 'priv-app/SamsungSmartSuggestions/SamsungSmartSuggestions.apk'):
                    (stage / name).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(args.baseline / 'tree/system' / name, stage / name)
                configure_pde(stage, args.pde_bundle)
                verify_configuration(stage, metadata)
        else:
            verify_configuration(args.baseline / 'tree/system', metadata)
    kernel = json.loads((args.kernel / "input.json").read_text())
    rooted = bool(kernel.get("magisk"))
    if rooted:
        expected_boot = boot_sha_for(args.model, kernel)
        if args.boot.resolve() != (args.kernel / "boot.img").resolve() or digest(args.boot) != expected_boot:
            raise ValueError("The verified model-specific Magisk boot image is required")
        for name in ("boot.img", "dtb.img", "dtbo.img"):
            if digest(args.kernel / name) != kernel["images"][name]["sha256"]:
                raise ValueError("The rooted kernel bundle changed: " + name)
    if args.model == "SM-G973F":
        stock = None
        if digest(args.boot) != metadata["s10_boot_performance"]["kernel_sha256"]:
            raise ValueError("The working G973F full boot pin must be retained")
        patches = []
    else:
        stock = verify_family_stock(args.stock, args.model)
        if kernel.get("model") != args.model or kernel.get("device") != MODELS[args.model]["device"]:
            raise ValueError("A separately built kernel and DTBO for this model are required")
        for name, spec in kernel["images"].items():
            if digest(args.kernel / name) != spec["sha256"]:
                raise ValueError("The model kernel image changed: " + name)
        if args.boot.resolve() != (args.kernel / "boot.img").resolve():
            raise ValueError("Use the model's own full boot image")
        patches = vendor_delta(args.reference_stock / "vendor", args.baseline / "vendor", args.stock / "vendor")
        native = json.loads((args.camera_native / "input.json").read_text())
        camera_preflight(args.baseline / "tree/system", args.stock / "tree/system", native)
    bundle = json.loads((args.bundle / "manifest.json").read_text())
    if args.model == "SM-G970F" and bundle.get("model_adaptation", {}).get("model") != args.model:
        raise ValueError("The S10e side-fingerprint native adapter is required")
    if args.model != "SM-G970F" and bundle.get("model_adaptation"):
        raise ValueError("Side-sensor firmware cannot be installed on an in-display sensor model")
    for name, expected in bundle["outputs"].items():
        if Path(name).name != name or digest(args.bundle / name) != expected:
            raise ValueError("Artisan bundle hash mismatch")
    args.output.mkdir(exist_ok=resume)
    for name, source in (("tree", args.baseline / "tree"), ("vendor", (args.stock / "vendor") if stock else args.baseline / "vendor")):
        destination = args.output / name
        destination.mkdir(exist_ok=resume)
        subprocess.run(["cp", "-a", "--reflink=auto", str(source) + "/.", str(destination)], check=True)
    system, vendor = args.output / "tree/system", args.output / "vendor"
    if stock:
        for name in patches:
            source, target = args.baseline / "vendor" / name, vendor / name
            if source.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                shutil.copystat(source, target)
                os.chown(target, source.stat().st_uid, source.stat().st_gid)
            else:
                subprocess.run(["cp", "-a", str(source), str(target)], check=True)
        model_system = args.stock / "tree/system"
        for partition, file in (("system", system / "build.prop"), ("system_ext", system / "system_ext/etc/build.prop"), ("product", system / "product/etc/build.prop")):
            for field, value, expected in (("model", args.model, "SM-G973F"), ("device", MODELS[args.model]["device"].removesuffix("lte"), "beyond1"),
                                           ("name", MODELS[args.model]["device"] + "xx", "beyond1ltexx")):
                set_property(file, "ro.product." + partition + "." + field, value, expected)
        metadata["model_hardware_features"] = apply_features(system / "etc/floating_feature.xml", model_system / "etc/floating_feature.xml", args.model)
        for name in metadata["copied_stock_inputs"]:
            source, target = model_system / name, system / name
            target.write_bytes(source.read_bytes())
            metadata["copied_stock_inputs"][name] = digest(target)
        # Keep the original model APK signed and use the preflight-proven common native adapter.
        camera = system / "priv-app/SamsungCamera/SamsungCamera.apk"
        camera.write_bytes((model_system / "priv-app/SamsungCamera/SamsungCamera.apk").read_bytes())
        shutil.rmtree(system / "cameradata")
        subprocess.run(["cp", "-a", str(model_system / "cameradata"), str(system / "cameradata")], check=True)
        metadata["samsung_camera_integration"].update({"source_build": stock["build"], "apk_sha256": digest(camera)})
        metadata["samsung_camera_integration"]["camera_features"] = {key: value for key, value in metadata["model_hardware_features"].items() if key.startswith("SEC_FLOATING_FEATURE_CAMERA_")}
        metadata["samsung_camera_integration"]["files"] = {str(p.relative_to(system)): digest(p) for directory in (system / "cameradata", system / "priv-app/SamsungCamera") for p in directory.rglob("*") if p.is_file()}
        metadata["samsung_camera_integration"]["files"]["etc/floating_feature.xml"] = digest(system / "etc/floating_feature.xml")
        metadata["model_vendor_patch_files"] = patches
        metadata["stock_build"] = stock["build"]
        metadata["stock_input_archive_sha256"] = stock["archive_sha256"]
        metadata["kernel"] = kernel
    else:
        if rooted:
            metadata["kernel"] = kernel
    performance_files = ("etc/init/02-s10-performance.rc", "etc/s10-performance-profile.sh", "etc/s10-performance-control.json")
    for name in performance_files:
        target = vendor / name
        if target.is_symlink() or digest(target) != metadata["s10_boot_performance"]["files"][name]["sha256"]:
            raise ValueError("The recorded boot performance input changed: " + name)
    for name in performance_files:
        (vendor / name).unlink()
    metadata["s10_boot_performance"] = configure_boot_performance(vendor, model=args.model, kernel=kernel if rooted or stock else None)
    for label, spec in bundle["inputs"].items():
        target = system / spec["path"]
        if digest(target) != metadata["artisan_control"]["outputs"][label + target.suffix]:
            raise ValueError("The baseline native Artisan target changed: " + label)
        target.write_bytes((args.bundle / (label + target.suffix)).read_bytes())
    (system / "framework/artisan-control-broker.jar").write_bytes((args.bundle / "ArtisanControlBroker.jar").read_bytes())
    metadata["artisan_control"].update({"outputs": bundle["outputs"], "features": bundle["features"], "patches": bundle["patches"]})
    if "camera_version_compatibility" in bundle:
        metadata["samsung_camera_version_compatibility"] = bundle["camera_version_compatibility"]
    if "media_retriever_compatibility" in bundle:
        metadata["s10_media_retriever_compatibility"] = bundle["media_retriever_compatibility"]
    set_property(system / "build.prop", "ro.debuggable", "0")
    configure_inherited_settings(ROOT, system, metadata, args.model, args.version, bundle, args.telemetry_endpoint)
    metadata["s10_settings_branding"]["settings_sha256"] = bundle["outputs"]["settings.apk"]
    if args.pde_bundle:
        from s10_personal_data import configure as configure_pde
        metadata["s10_personal_data_compatibility"] = configure_pde(system, args.pde_bundle)
        metadata["samsung_camera_integration"]["files"]["etc/floating_feature.xml"] = digest(system / "etc/floating_feature.xml")
    configure_runtime_compatibility(ROOT, system, vendor, metadata, pde_tee=args.pde_tee)
    metadata["s10_bluetooth_compatibility"] = configure_s10_bluetooth(system, vendor)
    from s10_vibrator import configure as configure_vibrator
    vibrator = metadata["s10_vibrator_compatibility"] = configure_vibrator(ROOT, system, vendor)
    from s10_bluetooth_audio import configure as configure_bluetooth_audio
    bluetooth_audio = metadata["s10_bluetooth_audio"] = configure_bluetooth_audio(ROOT, system, vendor)
    if "policy_files" in metadata.get("s10_hdmi_audio_compatibility", {}):
        metadata["s10_hdmi_audio_compatibility"]["policy_files"].update(bluetooth_audio["files"])
    if stock:
        metadata["model_vendor_patch_files"] = sorted(set(metadata["model_vendor_patch_files"])
                                                      | set(vibrator["files"]) | set(vibrator["removed_files"])
                                                      | set(bluetooth_audio["vendor_files"]))
    if "brand_derivation" in bundle:
        metadata["s10_settings_branding"]["apk_sha256"] = metadata["yurom_branding"]["signature_sha256"]
        metadata["s10_settings_branding"]["settings_sha256"] = bundle["outputs"]["settings.apk"]
    metadata["s10_hdr_compatibility"] = configure_s10_hdr(system, vendor)
    from prepare_oneui9_s10_candidate import reconcile_s10_eye_comfort_features
    metadata["s10_eye_comfort_features"] = reconcile_s10_eye_comfort_features(system, vendor)
    from s10_samsung_apps import configure as configure_samsung_apps
    apps = metadata["s10_samsung_apps"] = configure_samsung_apps(ROOT, system, vendor)
    from s10_webview import configure as configure_webview
    metadata["s10_webview"] = configure_webview(system, ROOT / "out/inputs/s10-webview-dualabi-v1/WebViewGoogle.apk")
    from s10_nfc import configure as configure_nfc
    nfc = metadata["s10_nfc_compatibility"] = configure_nfc(ROOT, system, vendor)
    from s10_hfr import configure as configure_hfr
    hfr = metadata["s10_hfr_compatibility"] = configure_hfr(ROOT, system, vendor)
    nfc["files"].update(hfr["files"])
    metadata["s10_settings_branding"]["settings_sha256"] = hfr["files"]["priv-app/SecSettings/SecSettings.apk"]
    photos = metadata.get("google_photos_integration")
    if photos and apps["removed_files"]:
        for relative in apps["removed_files"]:
            photos["files"].pop(relative)
        photos["gallery_adapter"] = None
    changed = {**metadata["s10_hdr_compatibility"]["files"], **metadata["s10_eye_comfort_features"]["files"], **apps["files"], **nfc["files"],
               **metadata["s10_secure_storage_mapping"]["files"], **metadata["s10_surfaceflinger_cpuset"]["files"],
               "build.prop": digest(system / "build.prop")}
    for integration in metadata.values():
        if isinstance(integration, dict) and isinstance(integration.get("files"), dict):
            integration["files"].update({name: value for name, value in changed.items() if name in integration["files"]})
    metadata.update({"model": args.model, "parent_candidate": args.baseline.name, "layout": MODELS[args.model]["device"],
                     "adaptive_performance_control": {"surface": "native-settings", "local_learning": True, "device_tested": False},
                     "device_boot_tested": False, "ready_for_installation": False, "repartition": False})
    metadata["distribution"].update({"supported_model": args.model, "version": args.version, "final_zip_device_install_tested": False})
    if args.modern_camera:
        from s10_modern_camera import configure as configure_modern_camera
        metadata["s10_modern_camera"] = configure_modern_camera(ROOT, system, vendor, metadata)
    if getattr(args, "apply_v35_fixes", False):
        from apply_s10_v35_fixes import apply_v35_fixes, update_candidate_manifest
        v35_report = apply_v35_fixes(
            ROOT,
            system,
            vendor,
            v4a_apk=getattr(args, "v4a_apk", None),
        )
        update_candidate_manifest(system, vendor, metadata, v35_report)
        (args.records / "v35-fixes-report.json").write_text(json.dumps(v35_report, indent=2) + "\n")
    (args.output / "input.json").write_text(json.dumps(metadata, indent=2) + "\n")
    (args.records / "candidate-preparation.json").write_text(json.dumps({"model": args.model, "shared_vendor_patches": patches, "kernel": kernel["images"],
                                                                       "device_writes": False, "physical_acceptance": "pending"}, indent=2) + "\n")
    print("Prepared native " + args.version + " candidate: " + args.model)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", choices=MODELS, required=True)
    parser.add_argument("--version", default="v28-test")
    parser.add_argument("--telemetry-endpoint", default=None)
    parser.add_argument("--pde-bundle", type=Path)
    parser.add_argument("--pde-tee", action="store_true", help="Enable real TEE storage for exactly two owner PDE secrets")
    parser.add_argument("--modern-camera", action="store_true", help="Stage the signed Camera 16 test input and matching JNI libraries")
    parser.add_argument("--apply-v35-fixes", action="store_true", help="Apply all verified v35 S10 fix modules after baseline preparation")
    parser.add_argument("--v4a-apk", type=Path, default=None, help="Optional ViperFX-RE.apk to preload when --apply-v35-fixes is set")
    parser.add_argument("--resume-copy", action="store_true", help="Resume only an interrupted initial tree copy before vendor creation")
    for name in ("baseline", "reference-stock", "stock", "kernel", "boot", "camera-native", "bundle", "output", "records"):
        parser.add_argument("--" + name, type=Path, required=True)
    prepare(parser.parse_args())
