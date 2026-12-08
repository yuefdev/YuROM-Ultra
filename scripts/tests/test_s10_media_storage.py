#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Check the mainline media domain and matched FUSE-only storage configuration."""
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import prepare_oneui9_s10_candidate as candidate

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "out/inputs/oneui9-donor/tree/system/etc/selinux/plat_seapp_contexts"


@unittest.skipUnless(SOURCE.is_file(), "requires the pinned donor application contexts")
class MediaStorageTest(unittest.TestCase):
    def fixture(self, folder):
        system = Path(folder)
        contexts = system / "etc/selinux/plat_seapp_contexts"
        contexts.parent.mkdir(parents=True)
        shutil.copyfile(SOURCE, contexts)
        (system / "build.prop").write_text("ro.sys.sdcardfs=0\nro.adb.secure=1\n")
        return system, contexts

    def test_mainline_media_uses_its_existing_domain_and_fuse_backend(self):
        self.assertTrue(hasattr(candidate, "configure_s10_media_storage"), "The mainline media storage contract is missing")
        with tempfile.TemporaryDirectory(prefix="s10-media-storage-") as folder:
            system, contexts = self.fixture(folder)
            original = contexts.read_text()
            result = candidate.configure_s10_media_storage(system)
            rows = [dict(word.split("=", 1) for word in line.split()) for line in contexts.read_text().splitlines()
                    if line.startswith("user=_app ")]
            for name in ("com.android.providers.media.module", "com.android.providers.media.module:*"):
                matches = [row for row in rows if row.get("name") == name]
                self.assertEqual(len(matches), 1)
                self.assertNotIn("seinfo", matches[0])
                self.assertEqual(matches[0]["domain"], "mediaprovider_app")
                self.assertEqual(matches[0]["type"], "privapp_data_file")
                self.assertEqual(matches[0]["isPrivApp"], "true")
            removed = "\n".join(line for line in original.splitlines() if "name=com.android.providers.media.module" not in line)
            retained = "\n".join(line for line in contexts.read_text().splitlines() if "name=com.android.providers.media.module" not in line)
            self.assertEqual(retained, removed)
            self.assertEqual(candidate.properties(system / "build.prop"),
                             {"ro.sys.sdcardfs": ["0"], "ro.adb.secure": ["1"], "external_storage.sdcardfs.enabled": ["false"]})
            self.assertFalse(result["policy_allow_rules_added"])

    def test_unknown_context_or_storage_configuration_refuses_before_any_write(self):
        self.assertTrue(hasattr(candidate, "configure_s10_media_storage"), "The mainline media storage contract is missing")
        for changed in ("context", "property"):
            with tempfile.TemporaryDirectory(prefix="s10-media-storage-refuse-") as folder:
                system, contexts = self.fixture(folder)
                if changed == "context":
                    contexts.write_text(contexts.read_text() + "# unexpected input\n")
                else:
                    (system / "build.prop").write_text("ro.sys.sdcardfs=1\n")
                before = {path: path.read_bytes() for path in (contexts, system / "build.prop")}
                with self.assertRaises(RuntimeError):
                    candidate.configure_s10_media_storage(system)
                self.assertEqual({path: path.read_bytes() for path in before}, before)


if __name__ == "__main__":
    unittest.main()
