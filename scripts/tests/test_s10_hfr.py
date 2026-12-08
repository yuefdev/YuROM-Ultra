#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Check the donor's two inlined refresh-rate operands without changing other code."""
import hashlib
from pathlib import Path
import struct
import sys
import unittest
import zipfile
import zlib

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))
from s10_nfc import patch_dex as patch_nfc
from s10_hfr import patch_dex


class HfrTests(unittest.TestCase):
    def test_only_inlined_main_display_values_and_dex_checksums_change(self):
        apk = ROOT / 'out/inputs/oneui9-donor/tree/system/priv-app/SecSettings/SecSettings.apk'
        with zipfile.ZipFile(apk) as archive:
            original = patch_nfc(archive.read('classes3.dex'))
        patched = patch_dex(original)
        expected = bytearray(original)
        expected[4002154:4002158] = bytes.fromhex('1a01690d')
        expected[4007458:4007462] = bytes.fromhex('1a02800e')
        expected[12:32] = hashlib.sha1(expected[32:]).digest()
        struct.pack_into('<I', expected, 8, zlib.adler32(expected[12:]) & 0xffffffff)
        self.assertEqual(patched, bytes(expected))
        self.assertEqual(len(patched), len(original))
        self.assertEqual(patched[4697570:4697574], original[4697570:4697574])
        self.assertEqual(patched[4714164:4714168], original[4714164:4714168])
        for invalid in (original[:-1], patched):
            with self.assertRaisesRegex(RuntimeError, 'pinned S10 refresh-rate DEX'):
                patch_dex(invalid)


if __name__ == '__main__':
    unittest.main()
