#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for scripts/s10_video_pause_fix.py."""
from __future__ import annotations

import hashlib
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_PARENT = Path(__file__).resolve().parent.parent
if (_PARENT / "s10_video_pause_fix.py").is_file() and str(_PARENT) not in sys.path:
    sys.path.insert(0, str(_PARENT))

import s10_video_pause_fix as mod

R9_MOUNTED_SF64 = Path("/tmp/r9_mnt/system/lib64/libstagefright.so")


def _make_fake_so() -> bytes:
    buf = bytearray(mod.EXPECTED_FILE_SIZE)
    for hunk in mod.PATCH_HUNKS:
        end = hunk.file_offset + len(hunk.original)
        buf[hunk.file_offset : end] = hunk.original
    return bytes(buf)


class VideoPauseFixTests(unittest.TestCase):
    def test_patch_and_idempotency(self) -> None:
        fake = _make_fake_so()
        fake_sha = hashlib.sha256(fake).hexdigest()
        with mock.patch.object(mod, "BASELINE_SHA256", fake_sha):
            self.assertEqual(mod.inspect_libstagefright_bytes(fake), "unpatched")
            patched, changed = mod.patch_libstagefright_bytes(fake)
            self.assertTrue(changed)
            self.assertEqual(len(patched), mod.EXPECTED_FILE_SIZE)
            self.assertEqual(mod.inspect_libstagefright_bytes(patched), "patched")

            for hunk in mod.PATCH_HUNKS:
                end = hunk.file_offset + len(hunk.patched)
                self.assertEqual(patched[hunk.file_offset : end], hunk.patched)

            # Second pass is a strict no-op.
            again, changed2 = mod.patch_libstagefright_bytes(patched)
            self.assertFalse(changed2)
            self.assertEqual(again, patched)

    def test_rejects_bad_size_hash_or_partial_patch(self) -> None:
        with self.assertRaises(ValueError):
            mod.patch_libstagefright_bytes(b"\x00" * 100)

        # Correct window bytes but unmocked SHA-256 must fail baseline check.
        fake = _make_fake_so()
        with self.assertRaises(ValueError):
            mod.patch_libstagefright_bytes(fake)

        # Partially patched binary (only first hunk applied) must be rejected.
        partial = bytearray(fake)
        h0 = mod.PATCH_HUNKS[0]
        partial[h0.file_offset : h0.file_offset + len(h0.patched)] = h0.patched
        with self.assertRaises(ValueError):
            mod.patch_libstagefright_bytes(bytes(partial))

    def test_configure_cli_and_mode_preservation(self) -> None:
        fake = _make_fake_so()
        fake_sha = hashlib.sha256(fake).hexdigest()
        with tempfile.TemporaryDirectory() as td:
            sys_dir = Path(td) / "system"
            so_path = sys_dir / mod.LIB_STAGEFRIGHT_REL
            so_path.parent.mkdir(parents=True)
            so_path.write_bytes(fake)
            so_path.chmod(0o644)

            with mock.patch.object(mod, "BASELINE_SHA256", fake_sha), mock.patch.object(
                mod, "_verify_disassembly"
            ):
                check_rep = mod.configure(Path(td), sys_dir, dry_run=True)
                self.assertEqual(check_rep["status"], "unpatched")
                self.assertFalse(check_rep["changed"])
                self.assertEqual(so_path.read_bytes(), fake)

                rc = mod.main(["--system-dir", str(sys_dir)])
                self.assertEqual(rc, 0)
                self.assertEqual(so_path.stat().st_mode & 0o777, 0o644)

                rep2 = mod.configure(Path(td), sys_dir)
                self.assertEqual(rep2["status"], "patched")
                self.assertFalse(rep2["changed"])

                rc_check = mod.main(["--so-path", str(so_path), "--check"])
                self.assertEqual(rc_check, 0)

    def test_missing_target_raises(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(FileNotFoundError):
                mod.configure(Path(td), Path(td) / "system")

    @unittest.skipUnless(R9_MOUNTED_SF64.is_file(), "R9 mounted libstagefright.so not present")
    def test_real_r9_copy_patch_and_objdump_verify(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            copy_so = Path(td) / "libstagefright.so"
            shutil.copy2(R9_MOUNTED_SF64, copy_so)
            copy_so.chmod(0o644)

            rep = mod.apply_to_so(copy_so, verify_asm=True)
            self.assertEqual(rep["status"], "patched")
            self.assertTrue(rep["changed"])
            self.assertEqual(rep["size"], mod.EXPECTED_FILE_SIZE)
            self.assertNotEqual(rep["sha256_before"], rep["sha256_after"])

            rep2 = mod.apply_to_so(copy_so, verify_asm=True)
            self.assertEqual(rep2["status"], "patched")
            self.assertFalse(rep2["changed"])
            self.assertEqual(rep2["sha256_after"], rep["sha256_after"])


if __name__ == "__main__":
    unittest.main()
