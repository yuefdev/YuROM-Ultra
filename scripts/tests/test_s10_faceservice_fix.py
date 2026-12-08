#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for scripts/s10_faceservice_fix.py."""
from __future__ import annotations

import hashlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_PARENT = Path(__file__).resolve().parent.parent
if (_PARENT / "s10_faceservice_fix.py").is_file() and str(_PARENT) not in sys.path:
    sys.path.insert(0, str(_PARENT))

import s10_faceservice_fix as mod


def _make_fake_so() -> bytes:
    buf = bytearray(mod.EXPECTED_FILE_SIZE)
    buf[mod.PATCH_OFFSET : mod.PATCH_OFFSET + len(mod.ORIGINAL_BYTES)] = mod.ORIGINAL_BYTES
    return bytes(buf)


class FaceServiceFixTests(unittest.TestCase):
    def test_patch_and_idempotency(self) -> None:
        fake = _make_fake_so()
        fake_sha = hashlib.sha256(fake).hexdigest()
        with mock.patch.object(mod, "BASELINE_SHA256", fake_sha):
            patched, changed = mod.patch_libimagecropper_bytes(fake)
            self.assertTrue(changed)
            self.assertEqual(len(patched), mod.EXPECTED_FILE_SIZE)
            self.assertEqual(
                patched[mod.PATCH_OFFSET : mod.PATCH_OFFSET + len(mod.PATCHED_BYTES)],
                mod.PATCHED_BYTES,
            )
            # Second pass is an exact no-op
            again, changed2 = mod.patch_libimagecropper_bytes(patched)
            self.assertFalse(changed2)
            self.assertEqual(again, patched)

    def test_rejects_unexpected_bytes_or_size(self) -> None:
        with self.assertRaises(ValueError):
            mod.patch_libimagecropper_bytes(b"\x00" * 100)
        bad = bytearray(_make_fake_so())
        with self.assertRaises(ValueError):
            mod.patch_libimagecropper_bytes(bytes(bad))

    def test_configure_leaves_bioface_untouched(self) -> None:
        fake = _make_fake_so()
        fake_sha = hashlib.sha256(fake).hexdigest()
        with tempfile.TemporaryDirectory() as td:
            sys_dir = Path(td) / "system"
            so_path = sys_dir / mod.LIB_IMAGE_CROPPER_REL
            bio_path = sys_dir / mod.BIO_FACE_APK_REL
            so_path.parent.mkdir(parents=True)
            bio_path.parent.mkdir(parents=True)
            so_path.write_bytes(fake)
            bio_bytes = b"bio-face-unlock-apk-placeholder"
            bio_path.write_bytes(bio_bytes)

            with mock.patch.object(mod, "BASELINE_SHA256", fake_sha), mock.patch.object(
                mod, "_verify_disassembly"
            ):
                rep = mod.configure(Path(td), sys_dir)
                self.assertTrue(rep["changed"])
                self.assertTrue(rep["bio_face_present"])
                self.assertEqual(bio_path.read_bytes(), bio_bytes)
                self.assertEqual(
                    rep["bio_face_sha256"], hashlib.sha256(bio_bytes).hexdigest()
                )
                rep2 = mod.configure(Path(td), sys_dir)
                self.assertFalse(rep2["changed"])


if __name__ == "__main__":
    unittest.main()
