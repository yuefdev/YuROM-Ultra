#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Restore pinned, unmodified Samsung applications and their preload entries."""
import os
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
import zipfile

from prepare_oneui9_s10_candidate import properties
from s10_models import MODELS, digest

PLATFORM_SIGNER = "34df0e7a9f1cf1892e45c056b4973cd81ccf148a4050d11aea4ac5a65f900a42"
STORE_SIGNER = "fba3af4e7757d9016e953fb3ee4671ca2bd9af725f9a53d52ed4a38eaaa08901"
GALLERY_SHA256 = "fc552aa41255d1e9fefffb7a9b72824ffaa83c2f655a7bcf4cc6310542deea34"
BRIDGE_PATH = "app/CameraGalleryBridge/CameraGalleryBridge.apk"
BRIDGE_SHA256 = "6cd7818b628dbc1ceb186535470a1d33717f5439c541a218375649a4e870108e"
APPS = (
    ("com.sec.android.app.samsungapps", "4.6.11.4", "priv-app/GalaxyStore/GalaxyStore.apk",
     "samsung-apps-official-v1/com.sec.android.app.samsungapps.apk",
     "08d319503576c750a1c334355f36560e6850d2d817eda5e45d441d9143b66367", STORE_SIGNER),
    ("com.sec.android.app.clockpackage", "12.6.05.23", "app/ClockPackage/ClockPackage.apk",
     "samsung-apps-official-v1/com.sec.android.app.clockpackage.apk",
     "cba916854df8c8ab262b11e916dccde170e127bcde7c12119cdc61d24d0cb977", PLATFORM_SIGNER),
    ("com.sec.android.gallery3d", "15.9.01.7", "priv-app/SamsungGallery/SamsungGallery.apk",
     "samsung-apps-official-v1/com.sec.android.gallery3d.apk", GALLERY_SHA256, PLATFORM_SIGNER),
    ("com.sec.android.daemonapp", "1.6.45.21", "app/SamsungWeather/SamsungWeather.apk",
     "samsung-firmware-apps-v1/app/SamsungWeather/SamsungWeather.apk",
     "bfd2e9328f8ecfd5ce4b52e6dd4025b2c261ddc8c6fb38a25c82ac802216d8f9", PLATFORM_SIGNER),
    ("com.samsung.android.lool", "13.8.82.1", "priv-app/SmartManager_v5/SmartManager_v5.apk",
     "samsung-apps-official-v1/com.samsung.android.lool.apk",
     "8d2f699939ddb4844632695c653368ffc28edfe2aea9e9a468cebbd0fc1b241a", PLATFORM_SIGNER),
    ("com.samsung.android.app.interpreter", "1.1.26.2", "app/Interpreter/Interpreter.apk",
     "samsung-apps-official-v1/com.samsung.android.app.interpreter.apk",
     "1d5acbe5df690b499076ca369cef018aa05a548952e8325cf2900691ff6c1cbe", PLATFORM_SIGNER),
    ("com.samsung.android.calendar", "12.8.01.0", "app/SamsungCalendar/SamsungCalendar.apk",
     "samsung-apps-requested-v1/com.samsung.android.calendar.apk",
     "50161bb01e22966dbba78f90491a3695a3d870ea5630d1bd28e021557ebadc56", PLATFORM_SIGNER),
    ("com.sec.android.app.popupcalculator", "12.6.00.35", "app/SamsungCalculator/SamsungCalculator.apk",
     "samsung-apps-requested-v1/com.sec.android.app.popupcalculator.apk",
     "50aa3f9b70ee7af8e9243d826107605b358ef4af6e999e1a4b714e067e48b8d1",
     "b9a42dd5fc4e054889ae4127a6274cec64e75c41733d42f5991e7019f9ea5caf"),
    ("com.samsung.android.videolist", "1.4.22.81", "app/VideoList/VideoList.apk",
     "samsung-apps-requested-v1/com.samsung.android.videolist.apk",
     "e57acc13b23a642e003c1ea96800e76e08d5431e0ce70583d93bc41e4e887859", PLATFORM_SIGNER),
    ("com.samsung.android.goodlock", "3.0.16.6", "app/GoodLock/GoodLock.apk",
     "samsung-apps-requested-v1/com.samsung.android.goodlock.apk",
     "c419d93b97c8e7df4c7be796e1b67c0267a446e01b5669b5ecdb17d6db989757", PLATFORM_SIGNER),
    ("com.samsung.android.video", "7.3.28.1", "priv-app/SamsungVideoPlayer/SamsungVideoPlayer.apk",
      "s10-video-player-hwc1-v1/com.samsung.android.video.apk",
      "ba75022af7447c8f15f2bb3fb7622486ab5dc5293e9e3e46833dfa02f4bd4c4c", PLATFORM_SIGNER),
    ("com.samsung.android.themestore", "6.0.14.4", "priv-app/ThemeStore/ThemeStore.apk",
     "samsung-themes-official-v1/com.samsung.android.themestore.apk",
     "4e2cd64dd6ed09fe3b85da38215e2dbabacbe3d23d573ac8b22238b2ea0b156f", STORE_SIGNER),
)


def configure(checkout, system, vendor):
    hardware = properties(vendor / "build.prop")
    model = hardware.get("ro.product.vendor.model", [])
    if (hardware.get("ro.board.platform") != ["universal9820"] or len(model) != 1 or model[0] not in MODELS
            or properties(system / "build.prop").get("ro.build.version.sdk") != ["37"]):
        raise RuntimeError("Expected the supported SDK 37 Exynos S10 application target")
    sources = [(row, checkout / "out/inputs" / row[3]) for row in APPS]
    # Check the entire input set before invoking tools or changing the target.
    for row, source in sources:
        if not source.is_file() or digest(source) != row[4]:
            raise RuntimeError("Missing or changed pinned Samsung APK: " + row[0])
    opencl = vendor / "lib64/libOpenCL.so"
    if (not opencl.is_symlink() or os.readlink(opencl) != "/vendor/lib64/egl/libGLES_mali.so"
            or not (vendor / "lib64/egl/libGLES_mali.so").is_file()
            or "libOpenCL.so" not in (vendor / "etc/public.libraries.txt").read_text().split()
            or not (system / "lib64/libagifencoder.quram.so").is_file()
            or "libagifencoder.quram.so" not in (system / "etc/public.libraries-quram.txt").read_text().split()
             or not (system / "framework/com.samsung.device.jar").is_file()
             or not (system / "priv-app/ThemeCenter/ThemeCenter.apk").is_file()
            or not (system / "priv-app/SamsungCalendarProvider/SamsungCalendarProvider.apk").is_file()):
        raise RuntimeError("A required Samsung application Java/native dependency is missing")
    library = ET.parse(system / "etc/permissions/com.samsung.device.xml").getroot()
    if not any(node.get("name") == "com.samsung.device" and node.get("file") == "/system/framework/com.samsung.device.jar" for node in library):
        raise RuntimeError("The Device Care Java library is not registered")
    for package, required in (
            ("com.sec.android.app.samsungapps", {"android.permission.INSTALL_PACKAGES", "android.permission.DELETE_PACKAGES"}),
            ("com.sec.android.gallery3d", {"android.permission.MANAGE_USERS", "android.permission.READ_SEARCH_INDEXABLES"}),
            ("com.samsung.android.lool", {"android.permission.REBOOT", "android.permission.WRITE_SECURE_SETTINGS"}),
            ("com.samsung.android.video", {"android.permission.MEDIA_CONTENT_CONTROL", "android.permission.WRITE_MEDIA_STORAGE"}),
            ("com.samsung.android.themestore", {"com.samsung.android.permission.MODIFY_THEME",
                                                "com.samsung.android.thememanager.wallpaper.permission.WRITE"})):
        permission_path = system / ("etc/permissions/privapp-permissions-" + package + ".xml")
        if not permission_path.is_file():
            raise RuntimeError("Missing existing Samsung privileged-permission contract: " + package)
        permission = ET.parse(permission_path).getroot()
        entries = permission.findall("privapp-permissions")
        if (len(entries) != 1 or entries[0].get("package") != package
                or not required <= {node.get("name") for node in entries[0].findall("permission")}):
            raise RuntimeError("Missing existing Samsung privileged-permission contract: " + package)
    tools = checkout / "out/host-tools/android-sdk-36/build-tools/android-16"
    def run(*command):
        return subprocess.run([str(part) for part in command], check=True, capture_output=True, text=True).stdout
    def signers(apk):
        return re.findall(r"(?m)^Signer #\d+ certificate SHA-256 digest: ([0-9a-f]+)$",
                          run("java", "-jar", tools / "lib/apksigner.jar", "verify", "--print-certs", apk))
    if signers(system / "framework/framework-res.apk") != [PLATFORM_SIGNER]:
        raise RuntimeError("Samsung system/shared-UID signer differs from the application inputs")
    for row, source in sources:
        package, version = row[:2]
        badging = run(tools / "aapt2", "dump", "badging", source)
        if (not badging.startswith("package: name='" + package + "'") or "versionName='" + version + "'" not in badging.splitlines()[0]
                or " split=" in badging.splitlines()[0] or signers(source) != [row[5]]):
            raise RuntimeError("Unexpected Samsung application identity, split or signer: " + package)
        with zipfile.ZipFile(source) as archive:
            if archive.testzip() is not None:
                raise RuntimeError("Corrupt Samsung application: " + package)
        run(tools / "zipalign", "-c", "4", source)
    expected = {row[0]: row for row in APPS}
    removed = []
    for partition in (system, system / "system_ext", system / "product"):
        for kind in ("app", "priv-app"):
            for apk in sorted((partition / kind).rglob("*.apk")):
                headline = run(tools / "aapt2", "dump", "badging", apk).splitlines()[0]
                match = re.match(r"package: name='([^']+)'", headline)
                if not match or match[1] not in expected:
                    continue
                row = expected[match[1]]
                if apk == system / row[2] and digest(apk) == row[4]:
                    continue
                if (str(apk.relative_to(system)) == BRIDGE_PATH and digest(apk) == BRIDGE_SHA256
                        and list(apk.parent.iterdir()) == [apk]):
                    removed.append(BRIDGE_PATH)
                else:
                    raise RuntimeError("Conflicting Samsung application must not be overwritten: " + str(apk.relative_to(system)))
    for row in APPS:
        target = system / row[2]
        if target.is_symlink() or (target.exists() and (not target.is_file() or digest(target) != row[4])):
            raise RuntimeError("Unexpected existing Samsung application destination: " + row[2])
    allowlist = system / "etc/sysconfig/allowed-system-preload-apps.xml"
    text = allowlist.read_text()
    root = ET.fromstring(text)
    if root.tag != "config" or text.count("</config>") != 1:
        raise RuntimeError("Unexpected system preload allowlist")
    additions = []
    for package in expected:
        matches = [node for node in root if node.tag == "allowed-system-preload" and node.get("package") == package]
        if len(matches) > 1:
            raise RuntimeError("Duplicate Samsung preload entry: " + package)
        if not matches:
            additions.append('    <allowed-system-preload package="' + package + '"/>\n')
    label = os.getxattr(allowlist, "security.selinux")
    files = {}
    for row, source in sources:
        target = system / row[2]
        if not target.exists():
            target.parent.mkdir(parents=True, mode=0o755, exist_ok=True)
            for directory in (target.parent.parent, target.parent):
                os.chown(directory, 0, 0)
                os.setxattr(directory, "security.selinux", label)
            with source.open("rb") as original, target.open("xb") as output:
                shutil.copyfileobj(original, output)
            os.chown(target, 0, 0)
            target.chmod(0o644)
            os.setxattr(target, "security.selinux", label)
        files[row[2]] = digest(target)
    for relative in removed:
        (system / relative).unlink()
        (system / relative).parent.rmdir()
    if additions:
        from s10_modern_camera import replace_file
        replace_file(allowlist, text.replace("</config>", "".join(additions) + "</config>", 1).encode(), allowlist)
    files[str(allowlist.relative_to(system))] = digest(allowlist)
    return {"apps": [{"package": row[0], "version": row[1], "path": row[2], "sha256": row[4],
                      "signer_sha256": row[5]} for row in APPS], "files": files, "removed_files": removed,
            "added_preloads": [package for package in expected if not any(node.get("package") == package for node in root)],
            "apks_unmodified": True, "device_apps_tested": False,
            "interpreter_language_models": "download through the original Samsung application; device acceptance pending"}
