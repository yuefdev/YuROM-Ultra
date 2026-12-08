#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise the Camera-only version adapter on the JVM before compiling its DEX."""
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "target/beyond1lte/camera/compat/CameraVersionCompat.java"


class CameraVersionCompatibilityTest(unittest.TestCase):
    def test_only_the_reviewed_camera_and_oneui_version_are_adapted(self):
        self.assertTrue(SOURCE.is_file(), "The scoped Camera version adapter is missing")
        with tempfile.TemporaryDirectory(prefix="s10-camera-version-") as temporary:
            folder = Path(temporary)
            probe = folder / "Probe.java"
            probe.write_text('''import com.artisanrom.compat.CameraVersionCompat;
public final class Probe {
    private static void check(String pkg, String key, int original, int expected) {
        int actual = CameraVersionCompat.getInt(pkg, key, original);
        if (actual != expected) throw new AssertionError(pkg + ":" + key + ":" + actual);
    }
    public static void main(String[] args) {
        check("com.sec.android.app.camera", "ro.build.version.oneui", 90000, 80000);
        check("com.sec.android.app.camera", "ro.build.version.oneui", 80000, 80000);
        check("com.sec.android.app.camera", "ro.build.version.oneui", 70100, 70100);
        check("com.sec.android.app.camera", "ro.build.version.oneui", 90100, 90100);
        check("com.sec.android.app.camera", "ro.build.version.sdk", 90000, 90000);
        check("com.android.settings", "ro.build.version.oneui", 90000, 90000);
        check("android", "ro.build.version.oneui", 90000, 90000);
        check("com.sec.android.app.camera.other", "ro.build.version.oneui", 90000, 90000);
        check(null, "ro.build.version.oneui", 90000, 90000);
        check("com.sec.android.app.camera", null, 90000, 90000);
        System.out.println("CAMERA_VERSION_SCOPE_PASSED");
    }
}
''')
            subprocess.run(["javac", "--release", "8", "-d", str(folder), str(SOURCE), str(probe)],
                           check=True, capture_output=True)
            result = subprocess.run(["java", "-cp", str(folder), "Probe"], check=True,
                                    capture_output=True, text=True)
            self.assertEqual(result.stdout.strip(), "CAMERA_VERSION_SCOPE_PASSED")


if __name__ == "__main__":
    unittest.main()
