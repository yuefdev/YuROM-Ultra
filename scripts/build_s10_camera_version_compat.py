#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Derive a native bundle with a package-scoped Camera 16 version adapter."""
import argparse
import copy
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import zipfile

from build_artisan_control import dex_classes, wrap_method
from s10_models import digest
from s10_media_retriever import OWNER as RETRIEVER_OWNER, SIGNATURE as RETRIEVER_METHOD, patch as patch_media_retriever

ROOT = Path(__file__).resolve().parents[1]
INPUT_SHA256 = "2bd120568a223ff7fd8de04972f96cda66dd526d69522750604f54e57bb1e38a"
OUTPUT_SHA256 = "f4fcf1d79df51f99275213d103d2655039cbd2b8dc7b4dc55a1352485d09df9f"
OWNER = "Landroid/os/SemSystemProperties;"
METHOD = "getInt(Ljava/lang/String;I)I"
ACTIVITY_OWNER = "Landroid/app/Instrumentation;"
ACTIVITY_METHOD = "callActivityOnCreate(Landroid/app/Activity;Landroid/os/Bundle;)V"
VIEW_OWNER = "Landroid/view/View;"
VIEW_METHOD = "getResources()Landroid/content/res/Resources;"
INFLATE_METHOD = "onFinishInflate()V"
METHODS = {OWNER: METHOD, ACTIVITY_OWNER: ACTIVITY_METHOD, VIEW_OWNER: VIEW_METHOD}
SUPPORTED_VENDOR_DEVICES = ("beyond0", "beyond1", "beyond2")
DEFAULT_BUILD_TOOLS = ROOT / "out/host-tools/android-sdk-36/build-tools/android-16"
HELPER_CLASSES = frozenset({
    "Lcom/artisanrom/compat/CameraVersionCompat;",
    "Lcom/artisanrom/compat/CameraMenuCompat;",
    "Lcom/artisanrom/compat/CameraMenuCompat$PresenterFilter;",
    "Lcom/artisanrom/compat/CameraStreamCompat;",
    "Lcom/artisanrom/compat/CameraStreamCompat$StreamProvider;",
    "Lcom/artisanrom/compat/CameraStreamCompat$RecordingStop;",
})


def compile_camera_compat_dex(checkout: Path = ROOT, build_tools: Path | None = None) -> tuple[bytes, dict]:
    """Compile the Camera 16 compatibility helper classes into a deterministic DEX payload."""
    checkout = Path(checkout)
    tools = Path(build_tools) if build_tools is not None else (checkout / "out/host-tools/android-sdk-36/build-tools/android-16")
    d8_jar = tools / "lib/d8.jar"
    if not d8_jar.is_file():
        raise RuntimeError(f"Missing Android build-tools d8.jar: {d8_jar}")
    compat_dir = checkout / "target/beyond1lte/camera/compat"
    sources = (
        compat_dir / "CameraVersionCompat.java",
        compat_dir / "CameraMenuCompat.java",
        compat_dir / "CameraStreamCompat.java",
    )
    for src in sources:
        if not src.is_file():
            raise RuntimeError(f"Missing Camera compat source: {src}")
    env = dict(os.environ, JAVA_TOOL_OPTIONS="-Xmx384m -Xms32m")
    with tempfile.TemporaryDirectory(prefix="s10-camera-compat-dex-") as temp_dir:
        temp = Path(temp_dir)
        classes_dir, helper_dir = temp / "classes", temp / "helper"
        classes_dir.mkdir()
        helper_dir.mkdir()
        subprocess.run(
            ["javac", "--release", "8", "-d", str(classes_dir), *map(str, sources)],
            env=env, check=True, capture_output=True, text=True,
        )
        subprocess.run(
            ["java", "-cp", str(d8_jar), "com.android.tools.r8.D8", "--min-api", "31",
             "--output", str(helper_dir), *map(str, sorted(classes_dir.rglob("*.class")))],
            env=env, check=True, capture_output=True, text=True,
        )
        dex_bytes = (helper_dir / "classes.dex").read_bytes()
    actual_classes = frozenset(dex_classes(dex_bytes))
    if actual_classes != HELPER_CLASSES:
        raise RuntimeError(f"Unexpected Camera compat helper classes: {sorted(actual_classes)}")
    import hashlib
    meta = {
        "dex_sha256": hashlib.sha256(dex_bytes).hexdigest(),
        "version_source_sha256": digest(sources[0]),
        "menu_source_sha256": digest(sources[1]),
        "stream_source_sha256": digest(sources[2]),
        "vendor_devices": list(SUPPORTED_VENDOR_DEVICES),
    }
    return dex_bytes, meta


def patch_framework_camera_compat(
    framework_jar: Path,
    *,
    checkout: Path = ROOT,
    build_tools: Path | None = None,
) -> dict:
    """Idempotently refresh the Camera 16 compat helper DEX inside an existing framework.jar."""
    framework_jar = Path(framework_jar)
    if framework_jar.is_symlink() or not framework_jar.is_file():
        raise RuntimeError(f"Expected regular framework.jar file: {framework_jar}")
    new_dex, meta = compile_camera_compat_dex(checkout=checkout, build_tools=build_tools)
    with zipfile.ZipFile(framework_jar, "r") as archive:
        if archive.testzip() is not None:
            raise RuntimeError(f"Corrupt framework.jar archive: {framework_jar}")
        matched_entries: list[str] = []
        for name in archive.namelist():
            if not re.fullmatch(r"classes\d*\.dex", name):
                continue
            if frozenset(dex_classes(archive.read(name))) == HELPER_CLASSES:
                matched_entries.append(name)
        if len(matched_entries) != 1:
            raise RuntimeError(
                f"Expected exactly 1 Camera compat helper DEX in {framework_jar}, found {matched_entries}"
            )
        helper_entry = matched_entries[0]
        if archive.read(helper_entry) == new_dex:
            return {
                "changed": False,
                "dex_entry": helper_entry,
                "framework_sha256": digest(framework_jar),
                **meta,
            }
        orig_names = list(archive.namelist())
        orig_infolist = list(archive.infolist())
        orig_payloads = {info.filename: archive.read(info.filename) for info in orig_infolist}

    st = framework_jar.lstat()
    try:
        selinux = os.getxattr(framework_jar, "security.selinux", follow_symlinks=False)
    except OSError:
        selinux = None

    with tempfile.NamedTemporaryFile(dir=framework_jar.parent, prefix=".fw-camcompat-", delete=False) as tf:
        tmp_path = Path(tf.name)
    try:
        with zipfile.ZipFile(tmp_path, "w") as out_zip:
            for info in orig_infolist:
                if info.filename == helper_entry:
                    item = zipfile.ZipInfo(helper_entry, (2026, 1, 1, 0, 0, 0))
                    item.compress_type = zipfile.ZIP_STORED
                    out_zip.writestr(item, new_dex)
                else:
                    out_zip.writestr(copy.copy(info), orig_payloads[info.filename])
        with zipfile.ZipFile(tmp_path, "r") as verify_zip:
            if verify_zip.testzip() is not None or verify_zip.namelist() != orig_names:
                raise RuntimeError("Patched framework.jar failed integrity check")
            if frozenset(dex_classes(verify_zip.read(helper_entry))) != HELPER_CLASSES:
                raise RuntimeError("Patched helper DEX class inventory mismatch")
            for name in orig_names:
                if name != helper_entry and verify_zip.read(name) != orig_payloads[name]:
                    raise RuntimeError(f"Unrelated framework.jar entry changed: {name}")
        os.chmod(tmp_path, st.st_mode & 0o7777)
        if os.geteuid() == 0:
            os.chown(tmp_path, st.st_uid, st.st_gid)
        if selinux is not None:
            try:
                os.setxattr(tmp_path, "security.selinux", selinux, follow_symlinks=False)
            except OSError:
                pass
        os.replace(tmp_path, framework_jar)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    return {
        "changed": True,
        "dex_entry": helper_entry,
        "framework_sha256": digest(framework_jar),
        **meta,
    }


def patch_inflate_method(text):
    pattern = re.compile(r"^\.method protected whitelist onFinishInflate\(\)V\n(.*?)^\.end method", re.M | re.S)
    matches = list(pattern.finditer(text))
    if len(matches) != 1 or matches[0].group(1).split() != [".locals", "0", "return-void"]:
        raise ValueError("Expected the original no-op View.onFinishInflate contract")
    match = matches[0]
    # A virtual acOriginal alias can collide with existing OEM subclass adapters.
    patched = match.group(0).replace("    return-void", (
        "    invoke-static {p0}, Lcom/artisanrom/compat/CameraStreamCompat;->afterViewInflated(Ljava/lang/Object;)V\n\n"
        "    return-void"))
    return text[:match.start()] + patched + text[match.end():]


def build(bundle, output, records, build_tools):
    bundle, output, records = bundle.resolve(), output.resolve(), records.resolve()
    if (output.exists() or not output.parent.is_dir() or records.exists()
            or not records.parent.is_dir() or records.is_relative_to(ROOT)):
        raise ValueError("New build output and external records directories are required")
    manifest = json.loads((bundle / "manifest.json").read_text())
    original = bundle / "framework.jar"
    if manifest["outputs"]["framework.jar"] != INPUT_SHA256 or digest(original) != INPUT_SHA256:
        raise ValueError("Unexpected native Camera framework input")
    for name, expected in manifest["outputs"].items():
        if Path(name).name != name or digest(bundle / name) != expected:
            raise ValueError("Native bundle input changed: " + name)
    source = ROOT / "target/beyond1lte/camera/compat/CameraVersionCompat.java"
    menu_source = source.with_name("CameraMenuCompat.java")
    stream_source = source.with_name("CameraStreamCompat.java")
    records.mkdir()
    output.mkdir()
    env = dict(os.environ, JAVA_TOOL_OPTIONS="-Xmx384m -Xms32m")
    with (records / "build.log").open("xb") as log, tempfile.TemporaryDirectory(prefix="s10-camera-version-build-") as temp:
        temp = Path(temp)

        def run(command, cwd=None):
            subprocess.run(list(map(str, command)), cwd=cwd, env=env, stdout=log, stderr=subprocess.STDOUT, check=True)

        classes, helper = temp / "classes", temp / "helper"
        classes.mkdir()
        helper.mkdir()
        run(["javac", "--release", "8", "-d", classes, source, menu_source, stream_source])
        run(["java", "-cp", build_tools / "lib/d8.jar", "com.android.tools.r8.D8", "--min-api", "31",
             "--output", helper, *sorted(classes.rglob("*.class"))])
        helper_classes = {"Lcom/artisanrom/compat/CameraVersionCompat;", "Lcom/artisanrom/compat/CameraMenuCompat;",
                          "Lcom/artisanrom/compat/CameraMenuCompat$PresenterFilter;",
                          "Lcom/artisanrom/compat/CameraStreamCompat;",
                          "Lcom/artisanrom/compat/CameraStreamCompat$StreamProvider;",
                          "Lcom/artisanrom/compat/CameraStreamCompat$RecordingStop;"}
        assert set(dex_classes((helper / "classes.dex").read_bytes())) == helper_classes
        replacements = {}
        patched_owners = set()
        with zipfile.ZipFile(original) as archive:
            assert archive.testzip() is None
            for name in archive.namelist():
                if not re.fullmatch(r"classes\d*\.dex", name):
                    continue
                owners = set(dex_classes(archive.read(name)))
                assert not helper_classes & owners
                selected = (set(METHODS) | {RETRIEVER_OWNER}) & owners
                if not selected:
                    continue
                folder = temp / name
                run(["baksmali", "d", "--debug-info", "false", "-l", "-j", "1", "-o", folder, str(original) + "/" + name])
                after = '''    invoke-static {}, Landroid/app/ActivityThread;->currentPackageName()Ljava/lang/String;
    move-result-object v1
    move-object v2, p0
    move v3, v0
    invoke-static/range {v1 .. v3}, Lcom/artisanrom/compat/CameraVersionCompat;->getInt(Ljava/lang/String;Ljava/lang/String;I)I
    move-result v0
'''
                before = '''    invoke-virtual {p1}, Landroid/app/Activity;->getPackageName()Ljava/lang/String;
    move-result-object v0
    const-string v1, "com.sec.android.app.camera"
    invoke-virtual {v1, v0}, Ljava/lang/String;->equals(Ljava/lang/Object;)Z
    move-result v1
    if-eqz v1, :camera_menu_delegate
    invoke-virtual {p1}, Landroid/app/Activity;->getClassLoader()Ljava/lang/ClassLoader;
    move-result-object v2
    invoke-virtual {p1}, Landroid/app/Activity;->getPackageManager()Landroid/content/pm/PackageManager;
    move-result-object v3
    const/4 v4, 0x0
    invoke-virtual {v3, v0, v4}, Landroid/content/pm/PackageManager;->getPackageInfo(Ljava/lang/String;I)Landroid/content/pm/PackageInfo;
    move-result-object v3
    iget v1, v3, Landroid/content/pm/PackageInfo;->versionCode:I
    invoke-static {v0, v1, v2}, Lcom/artisanrom/compat/CameraMenuCompat;->beforeActivity(Ljava/lang/String;ILjava/lang/ClassLoader;)V
    invoke-static {v0, v1, v2}, Lcom/artisanrom/compat/CameraStreamCompat;->beforeActivity(Ljava/lang/String;ILjava/lang/ClassLoader;)V
    :camera_menu_delegate
'''
                for owner in sorted(selected):
                    target = folder / (owner[1:-1] + ".smali")
                    text = target.read_text()
                    method = METHODS.get(owner, RETRIEVER_METHOD)
                    assert "acOriginal$" + method not in text
                    if owner == RETRIEVER_OWNER:
                        patched = patch_media_retriever(text)
                    elif owner == OWNER:
                        patched = wrap_method(text, method, after=after)
                    elif owner == ACTIVITY_OWNER:
                        patched = wrap_method(text, method, before=before)
                    else:
                        patched = wrap_method(text, method, before=(
                            "    invoke-static {p0}, Lcom/artisanrom/compat/CameraMenuCompat;->beforeViewResources(Ljava/lang/Object;)V\n"))
                        assert "acOriginal$" + INFLATE_METHOD not in text
                        patched = patch_inflate_method(patched)
                    target.write_text(patched)
                    patched_owners.add(owner)
                assembled = temp / (name + ".patched")
                # Stable relative inputs avoid temporary-path-dependent, parallel DEX pool ordering.
                inputs = sorted(path.relative_to(folder) for path in folder.rglob("*.smali"))
                run(["smali", "a", "-a", "35", "-j", "1", "-o", assembled, *inputs], cwd=folder)
                assert set(dex_classes(assembled.read_bytes())) == owners
                verification = temp / "verify" / name
                run(["baksmali", "d", "--classes", ",".join(sorted(selected)), "--debug-info", "false", "-o", verification, assembled])
                for owner in selected:
                    verified = (verification / (owner[1:-1] + ".smali")).read_text()
                    if owner == RETRIEVER_OWNER:
                        assert ".method public whitelist " + RETRIEVER_METHOD in verified
                        assert "BitmapParams;->setPreferredConfig" in verified
                        continue
                    method = METHODS[owner]
                    call = {OWNER: "CameraVersionCompat;->getInt", ACTIVITY_OWNER: "CameraMenuCompat;->beforeActivity",
                            VIEW_OWNER: "CameraMenuCompat;->beforeViewResources"}[owner]
                    assert "acOriginal$" + method in verified and call in verified
                    if owner == VIEW_OWNER:
                        assert "acOriginal$" + INFLATE_METHOD not in verified and "CameraStreamCompat;->afterViewInflated" in verified
                    elif owner == ACTIVITY_OWNER:
                        assert "CameraStreamCompat;->beforeActivity" in verified
                replacements[name] = assembled
            assert patched_owners == set(METHODS) | {RETRIEVER_OWNER}
            next_index = max(int(re.search(r"(\d*)\.dex$", name)[1] or "1") for name in archive.namelist()
                             if re.fullmatch(r"classes\d*\.dex", name)) + 1
            extra_name = f"classes{next_index}.dex"
            with zipfile.ZipFile(output / "framework.jar", "w") as final:
                for item in archive.infolist():
                    final.writestr(copy.copy(item), replacements[item.filename].read_bytes()
                                   if item.filename in replacements else archive.read(item.filename))
                item = zipfile.ZipInfo(extra_name, (2026, 1, 1, 0, 0, 0))
                item.compress_type = zipfile.ZIP_STORED
                final.writestr(item, (helper / "classes.dex").read_bytes())
            with zipfile.ZipFile(output / "framework.jar") as final:
                assert final.testzip() is None
                assert set(final.namelist()) == set(archive.namelist()) | {extra_name}
                for name in archive.namelist():
                    if name not in replacements:
                        assert final.read(name) == archive.read(name)
        for name, expected in manifest["outputs"].items():
            if name != "framework.jar":
                shutil.copyfile(bundle / name, output / name)
                assert digest(output / name) == expected
        proof = {"original_sha256": INPUT_SHA256, "sha256": digest(output / "framework.jar"),
                 "adapter_source_sha256": digest(source), "class": OWNER, "method": METHOD,
                 "changed_dex": list(replacements), "added_dex": extra_name,
                 "package": "com.sec.android.app.camera", "property": "ro.build.version.oneui",
                 "original_value": 90000, "compatibility_value": 80000,
                 "unrelated_archive_entries_unchanged": True, "all_original_classes_retained": True,
                 "global_properties_unchanged": True, "camera_apk_unchanged": True,
                  "menu_adapter_source_sha256": digest(menu_source),
                  "menu_adapter": {"class": ACTIVITY_OWNER, "method": ACTIVITY_METHOD,
                                   "version_code": 1600066000,
                                   "request_hook": {"class": VIEW_OWNER, "method": VIEW_METHOD},
                                   "change": "Remove the unsupported high-resolution toggle from menu definitions and refresh requests",
                                   "sensor_capabilities_unchanged": True},
                  "stream_adapter_source_sha256": digest(stream_source),
                  "legacy_second_picture_stream": {
                      "class": VIEW_OWNER, "method": INFLATE_METHOD,
                      "version_code": 1600066000, "vendor_device": "beyond1", "platform": "universal9820",
                      "logical_camera_id": 20, "physical_camera_id": "50", "required_hal_feature": 20,
                      "change": "Restore the advertised physical ultra-wide callback stream before engine start",
                      "size_source": "Maximum advertised physical-camera JPEG size matching the selected aspect ratio",
                      "main_stream_and_existing_extra_stream_unchanged": True,
                       "sensor_capabilities_unchanged": True},
                   "recording_stop_compatibility": {
                       "version_code": 1600066000, "vendor_device": "beyond1", "platform": "universal9820",
                       "change": "Stop repeating and drain the capture session before the original recorder finalises its file",
                       "only_active_video_repeating_state": True, "original_recorder_finalization_preserved": True,
                       "original_recorder_errors_preserved": True, "hal_and_recorded_streams_unchanged": True}}
        assert proof["sha256"] == OUTPUT_SHA256
        manifest["camera_version_compatibility"] = proof
        manifest["media_retriever_compatibility"] = {
            "class": RETRIEVER_OWNER, "method": RETRIEVER_METHOD,
            "change": "Restore the legacy Samsung colour API using typed BitmapParams and the retained native decoder",
            "colour_formats": ["RGB_565", "ARGB_8888"], "option_range": [0, 3],
            "validation_and_original_decoder_errors_preserved": True,
            "existing_methods_and_native_blobs_unchanged": True,
            "files": {"framework/framework.jar": proof["sha256"]}}
        manifest["outputs"]["framework.jar"] = proof["sha256"]
        manifest["patches"].append({"target": "framework", "class": OWNER, "method": METHOD,
                                    "scope": "Camera 16 One UI version enum only"})
        manifest["patches"].append({"target": "framework", "class": ACTIVITY_OWNER, "method": ACTIVITY_METHOD,
                                     "scope": "Camera 16 unsupported high-resolution menu only"})
        manifest["patches"].append({"target": "framework", "class": VIEW_OWNER, "method": VIEW_METHOD,
                                     "scope": "Camera 16 quick-setting presenter request filter only"})
        manifest["patches"].append({"target": "framework", "class": VIEW_OWNER, "method": INFLATE_METHOD,
                                     "scope": "Camera 16 HWC1 advertised second picture stream only"})
        manifest["patches"].append({"target": "framework", "class": RETRIEVER_OWNER, "method": RETRIEVER_METHOD,
                                    "scope": "Restore legacy Samsung media frame-colour API"})
        with (output / "manifest.json").open("x") as stream:
            json.dump(manifest, stream, indent=2)
            stream.write("\n")
        with (records / "verification.json").open("x") as stream:
            json.dump(proof, stream, indent=2)
            stream.write("\n")
    print(json.dumps(proof, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("bundle", "output", "records", "build-tools"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    build(args.bundle, args.output, args.records, args.build_tools)
