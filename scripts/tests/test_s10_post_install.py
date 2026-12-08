#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Prove post-install cleanup clears regenerable /cache state while preserving recovery, yurom_ota, lost+found and /data."""
import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from build_s10_twrp_bootstrap import installer
from s10_post_install import POST_INSTALL_SH


def tree(root):
    return sorted(str(p.relative_to(root)) + ("/" if p.is_dir() and not p.is_symlink() else "")
                  for p in root.rglob("*") if p != root)


def fixture(root, mounted=("/cache",)):
    cache, data, outside = root / "cache", root / "data", root / "outside"
    for path in (
        cache / "lost+found",
        cache / "recovery",
        cache / "yurom_ota",
        cache / "oneui9-metadata/aconfig",
        cache / "oneui9-metadata/apex",
        cache / "oneui9-metadata/bootstat",
        cache / "oneui9-metadata/watchdog",
        cache / "oneui9-metadata/staged-install",
        cache / "oneui9-metadata/prefetch",
        cache / "a b" / "c",
        data / "dalvik-cache/arm64",
        data / "dalvik-cache/arm",
        data / "system",
        data / "app",
        data / "media/0",
        outside,
    ):
        path.mkdir(parents=True)
    for name in (
        "cache/magisk.log",
        "cache/.hidden",
        "cache/-rf",
        "cache/a b/c/file",
        "cache/lost+found/keep",
        "cache/recovery/command",
        "cache/recovery/openrecoveryscript",
        "cache/yurom_ota/queued.zip",
        "cache/oneui9-metadata/aconfig/boot",
        "cache/oneui9-metadata/apex/state",
        "cache/oneui9-metadata/bootstat/count",
        "cache/oneui9-metadata/watchdog/mitigation_count",
        "cache/oneui9-metadata/staged-install/session",
        "cache/oneui9-metadata/prefetch/item",
        "data/dalvik-cache/arm64/boot.art",
        "data/dalvik-cache/arm64/.dot",
        "data/dalvik-cache/arm/boot.oat",
        "data/system/packages.xml",
        "data/app/base.apk",
        "data/media/0/photo.jpg",
        "data/dalvik-cache/stray",
        "outside/sentinel",
    ):
        (root / name).write_text(name)
    (cache / "link").symlink_to(outside, target_is_directory=True)
    (data / "dalvik-cache/arm64/link").symlink_to(outside / "sentinel")
    mounts = root / "mounts"
    real = {"/cache": cache, "/data": data}
    mounts.write_text("".join(f"/dev/block/x {real[point]} ext4 rw 0 0\n" for point in mounted) + "tmpfs /tmp tmpfs rw 0 0\n")
    return cache, data, mounts


def configure(snippet, cache, mounts):
    return snippet.replace("CACHE_DIR=/cache", f"CACHE_DIR={cache}").replace("MOUNTS_FILE=/proc/mounts", f"MOUNTS_FILE={mounts}")


def run(cache, mounts, shell="sh"):
    script = "set -u\nui() { printf '%s\\n' \"$*\"; }\n" + configure(POST_INSTALL_SH, cache, mounts) + "post_install_cleanup\n"
    return subprocess.run([shell, "-c", script], capture_output=True, text=True)


EXPECTED_PRESERVED = [
    "lost+found/",
    "lost+found/keep",
    "recovery/",
    "recovery/command",
    "recovery/openrecoveryscript",
    "yurom_ota/",
    "yurom_ota/queued.zip",
]


def main():
    assert "dalvik" not in POST_INSTALL_SH and "DATA_DIR" not in POST_INSTALL_SH, "the step must never touch /data"
    for shell in ("sh", "bash"):
        with tempfile.TemporaryDirectory(prefix="s10-post-install-") as temporary:
            root = Path(temporary)
            cache, data, mounts = fixture(root)
            before_data = tree(data)
            result = run(cache, mounts, shell)
            assert result.returncode == 0, result.stderr
            assert tree(cache) == EXPECTED_PRESERVED, tree(cache)
            assert (root / "outside/sentinel").read_text() == "outside/sentinel", "symlink target was followed"
            assert tree(data) == before_data, "/data must stay completely untouched"
            assert (data / "dalvik-cache/arm64/boot.art").exists()
            assert "Cleared /cache." in result.stdout and "WARNING" not in result.stdout
        # /cache unmounted: nothing is removed from it and a warning is printed.
        with tempfile.TemporaryDirectory(prefix="s10-post-install-") as temporary:
            root = Path(temporary)
            cache, data, mounts = fixture(root, mounted=())
            snapshot, before_data = tree(cache), tree(data)
            result = run(cache, mounts, shell)
            assert result.returncode == 0 and tree(cache) == snapshot and tree(data) == before_data
            assert "WARNING: /cache was not cleared" in result.stdout
        # Refuses anything but the registered location, including traversal and an empty setting.
        with tempfile.TemporaryDirectory(prefix="s10-post-install-") as temporary:
            root = Path(temporary)
            cache, data, mounts = fixture(root)
            snippet = configure(POST_INSTALL_SH, cache, mounts)
            for target in (str(data / "app"), str(data / "dalvik-cache"), str(cache / "recovery"), f"{cache}/../data/app",
                           "/", "", str(root / "outside")):
                script = "set -u\n" + snippet + f'wipe_contents "{target}"; echo "rc=$?"\n'
                result = subprocess.run([shell, "-c", script], capture_output=True, text=True)
                assert "rc=1" in result.stdout, (target, result.stdout)
            assert (data / "app/base.apk").exists() and (cache / "recovery/command").exists() and (root / "outside/sentinel").exists()
            empty = snippet.replace(f"CACHE_DIR={cache}", "CACHE_DIR=")
            result = subprocess.run([shell, "-c", "set -u\n" + empty + 'wipe_contents ""; echo "rc=$?"\n'], capture_output=True, text=True)
            assert "rc=1" in result.stdout

    # Whole generated launcher: cleanup only after the exact original installer exits 0.
    for status in (0, 7):
        with tempfile.TemporaryDirectory(prefix="s10-post-install-") as temporary:
            root = Path(temporary)
            cache, data, mounts = fixture(root)
            before_data = tree(data)
            payload = root / "payload.zip"
            original = f"#!/bin/sh\nprintf original > \"$3.started\"\nexit {status}\n".encode()
            with zipfile.ZipFile(payload, "w") as archive:
                archive.writestr("META-INF/com/google/android/update-binary", original)
            script = installer(payload.name, hashlib.sha256(payload.read_bytes()).hexdigest(), hashlib.sha256(original).hexdigest())
            alias = root / "by-name"
            alias.symlink_to(root, target_is_directory=True)
            launcher = root / "update-binary"
            launcher.write_text(configure(script.replace('/sbin/busybox sh "$WORK/update-binary"', '/bin/bash "$WORK/update-binary"')
                                          .replace('[ -x /sbin/busybox ]', '[ -x /bin/bash ]').replace('/dev/block/by-name', str(alias)),
                                          cache, mounts))
            result = subprocess.run(["sh", str(launcher), "3", "1", str(root / "launcher.zip")], capture_output=True, text=True)
            assert (root / "payload.zip.started").read_text() == "original"
            assert tree(data) == before_data
            if status == 0:
                assert result.returncode == 0 and tree(cache) == EXPECTED_PRESERVED
                assert "Clearing /cache" in result.stdout
            else:
                assert result.returncode == 7 and (cache / "magisk.log").exists()
                assert "Clearing /cache" not in result.stdout
    print("PASS: r3 cleanup clears regenerable /cache state, preserves lost+found/recovery/yurom_ota and all of /data, "
          "never follows symlinks, refuses other paths, warns when unmounted, and runs only after the original installer exits 0")


if __name__ == "__main__":
    main()
