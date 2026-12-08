# SPDX-License-Identifier: GPL-3.0-or-later
"""Preserve both NFC validation paths while selecting the real S10 antenna."""
import hashlib
import importlib.util
from pathlib import Path
import struct
import sys
import unittest
import zipfile
import zlib

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))


class NfcTests(unittest.TestCase):
    def test_only_the_two_compiled_antenna_operands_and_checksums_change(self):
        self.assertIsNotNone(importlib.util.find_spec("s10_nfc"), "Both NFC screens must use the S10 antenna contract")
        from s10_nfc import patch_dex
        source = ROOT / "out/inputs/oneui9-donor/tree/system/priv-app/SecSettings/SecSettings.apk"
        with zipfile.ZipFile(source) as archive:
            original = archive.read("classes3.dex")
        patched = patch_dex(original)
        self.assertEqual(len(patched), len(original))
        for offset in (4697570, 4714164):
            self.assertEqual(original[offset:offset + 4], bytes.fromhex("1a01f20d"))
            self.assertEqual(patched[offset:offset + 4], bytes.fromhex("1a01a10d"))
        allowed = set(range(8, 32)) | {4697572, 4714166}
        self.assertLessEqual({index for index, (before, after) in enumerate(zip(original, patched)) if before != after}, allowed)
        self.assertEqual(patched[12:32], hashlib.sha1(patched[32:]).digest())
        self.assertEqual(struct.unpack_from("<I", patched, 8)[0], zlib.adler32(patched[12:]) & 0xffffffff)
        for invalid in (b"", original[:-1], patched):
            with self.assertRaises(RuntimeError):
                patch_dex(invalid)


if __name__ == "__main__":
    unittest.main()
