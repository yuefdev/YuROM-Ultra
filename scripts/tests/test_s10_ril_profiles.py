#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Check exact-byte scope and refusal gates; RilProfileProbe exercises ART."""
import hashlib
from pathlib import Path
import struct
import sys
import unittest
import zipfile
import zlib

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from s10_ril_profiles import patch_dex


class RilProfileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = ROOT / "out/candidates/yurom-sm-g973f-v35-camera16-enforcing-r23/tree/system/framework/telephony-common.jar"
        with zipfile.ZipFile(source) as archive:
            cls.original = archive.read("classes.dex")

    def test_only_profile_encoding_call_and_dex_checksums_change(self):
        patched = patch_dex(self.original)
        self.assertEqual(len(patched), len(self.original))
        differences = {i for i, (a, b) in enumerate(zip(self.original, patched)) if a != b}
        self.assertTrue(differences)
        self.assertLessEqual(differences, set(range(8, 32)) | set(range(1550974, 1550982)))
        self.assertEqual(patched[12:32], hashlib.sha1(patched[32:]).digest())
        self.assertEqual(struct.unpack_from("<I", patched, 8)[0], zlib.adler32(patched[12:]) & 0xffffffff)

    def test_changed_or_repeated_inputs_are_rejected(self):
        for changed in (b"", b"DEX", self.original[:-1], patch_dex(self.original)):
            with self.assertRaisesRegex(RuntimeError, "pinned"):
                patch_dex(changed)


if __name__ == "__main__":
    unittest.main()
