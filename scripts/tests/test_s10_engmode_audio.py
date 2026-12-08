#!/usr/bin/env python3
"""Tests for scripts/s10_engmode_audio.py."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import s10_engmode_audio  # noqa: E402

REAL_FILES_SYS = Path("/tmp/fw_pif_work/files/system")
REAL_ENGMODE_64 = REAL_FILES_SYS / "lib64" / "lib.engmode.samsung.so"
REAL_AUDIOPOLICY_64 = REAL_FILES_SYS / "lib64" / "libaudiopolicymanagerdefault.so"
REAL_FLOATING_FEATURE = REAL_FILES_SYS / "etc" / "floating_feature.xml"
TOOLCHAIN_OBJDUMP = Path("/opt/s10-toolchains/clang-r547379/bin/llvm-objdump")


def _stage_minimal_system(root: Path) -> Path:
    sys_dir = root / "system"
    (sys_dir / "lib64").mkdir(parents=True, exist_ok=True)
    (sys_dir / "etc").mkdir(parents=True, exist_ok=True)
    shutil.copy2(REAL_ENGMODE_64, sys_dir / "lib64" / "lib.engmode.samsung.so")
    shutil.copy2(REAL_AUDIOPOLICY_64, sys_dir / "lib64" / "libaudiopolicymanagerdefault.so")
    os.chmod(sys_dir / "lib64" / "lib.engmode.samsung.so", 0o644)
    os.chmod(sys_dir / "lib64" / "libaudiopolicymanagerdefault.so", 0o644)
    if REAL_FLOATING_FEATURE.is_file():
        shutil.copy2(REAL_FLOATING_FEATURE, sys_dir / "etc" / "floating_feature.xml")
    else:
        (sys_dir / "etc" / "floating_feature.xml").write_text(
            "<SecFloatingFeatureSet>\n"
            "  <SEC_FLOATING_FEATURE_AUDIO_SUPPORT_VOICE_TX_FOR_INCALL_MUSIC>TRUE"
            "</SEC_FLOATING_FEATURE_AUDIO_SUPPORT_VOICE_TX_FOR_INCALL_MUSIC>\n"
            "</SecFloatingFeatureSet>\n",
            encoding="utf-8",
        )
    return sys_dir


class EngmodeAudioRealBinaryTests(unittest.TestCase):
    @unittest.skipUnless(
        REAL_ENGMODE_64.is_file() and REAL_AUDIOPOLICY_64.is_file() and TOOLCHAIN_OBJDUMP.is_file(),
        "R37 r7 extracted binaries or llvm-objdump not staged in /tmp/fw_pif_work",
    )
    def test_configure_real_r37_r7_binaries_and_idempotency(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            sys_dir = _stage_minimal_system(tmp_path)
            vendor_dir = tmp_path / "vendor"
            (vendor_dir / "etc").mkdir(parents=True)
            (vendor_dir / "etc" / "audio_policy_configuration.xml").write_text(
                "<audioPolicyConfiguration version=\"1.0\"/>\n", encoding="utf-8"
            )

            first = s10_engmode_audio.configure(REPO_ROOT, sys_dir, vendor_dir)
            self.assertFalse(first["engmode"]["present_32bit"])
            self.assertEqual(first["engmode"]["patched_sites"], 23)
            self.assertEqual(first["engmode"]["verified_sites"], 23)
            self.assertTrue(first["engmode"]["changed"])

            self.assertEqual(
                first["audiopolicy"]["sha256_before"],
                s10_engmode_audio.AUDIOPOLICY_STOCK_SHA256,
            )
            self.assertEqual(first["audiopolicy"]["file_offset"], "0x7a2b8")
            self.assertEqual(first["audiopolicy"]["target_va"], "0x7a418")
            self.assertEqual(first["audiopolicy"]["patched_bytes"], "58000014")
            self.assertTrue(first["audiopolicy"]["changed"])

            self.assertEqual(first["voice_tx_routing"]["floating_feature_voice_tx"], "TRUE")
            self.assertTrue(first["voice_tx_routing"]["vendor_xml_checked"])
            self.assertEqual(first["voice_tx_routing"]["vendor_voice_tx_routes"], [])
            self.assertTrue(first["voice_tx_routing"]["hal_uplink_needs_dual_audio_bypass"])

            # Verify file mode preserved and patched bytes at 0x7a2b8.
            ap_path = sys_dir / "lib64" / "libaudiopolicymanagerdefault.so"
            self.assertEqual(stat.S_IMODE(ap_path.lstat().st_mode), 0o644)
            ap_data = ap_path.read_bytes()
            self.assertEqual(ap_data[0x7A2B8:0x7A2BC], b"\x58\x00\x00\x14")

            # Verify llvm-objdump confirms 0 AServiceManager_getService calls in .text and `b 0x7a418`.
            dis_eng = subprocess.run(
                [str(TOOLCHAIN_OBJDUMP), "-d", "--section=.text", str(sys_dir / "lib64" / "lib.engmode.samsung.so")],
                check=True,
                text=True,
                capture_output=True,
            ).stdout
            self.assertNotIn("AServiceManager_getService", dis_eng)

            dis_ap = subprocess.run(
                [str(TOOLCHAIN_OBJDUMP), "-d", "--start-address=0x7a2b4", "--stop-address=0x7a2bc", str(ap_path)],
                check=True,
                text=True,
                capture_output=True,
            ).stdout
            self.assertIn("b\t0x7a418", dis_ap)

            # Second run must be strictly idempotent and leave SHA-256 unchanged.
            eng_sha_after_first = hashlib.sha256(
                (sys_dir / "lib64" / "lib.engmode.samsung.so").read_bytes()
            ).hexdigest()
            ap_sha_after_first = hashlib.sha256(ap_data).hexdigest()

            second = s10_engmode_audio.configure(REPO_ROOT, sys_dir, vendor_dir)
            self.assertFalse(second["engmode"]["changed"])
            self.assertTrue(second["engmode"]["already_patched"])
            self.assertEqual(second["engmode"]["patched_sites"], 0)
            self.assertEqual(second["engmode"]["verified_sites"], 23)
            self.assertFalse(second["audiopolicy"]["changed"])
            self.assertTrue(second["audiopolicy"]["already_patched"])

            self.assertEqual(
                hashlib.sha256((sys_dir / "lib64" / "lib.engmode.samsung.so").read_bytes()).hexdigest(),
                eng_sha_after_first,
            )
            self.assertEqual(hashlib.sha256(ap_path.read_bytes()).hexdigest(), ap_sha_after_first)

    @unittest.skipUnless(
        REAL_ENGMODE_64.is_file() and REAL_AUDIOPOLICY_64.is_file() and TOOLCHAIN_OBJDUMP.is_file(),
        "R37 r7 extracted binaries or llvm-objdump not staged in /tmp/fw_pif_work",
    )
    def test_unexpected_32bit_engmode_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sys_dir = _stage_minimal_system(Path(tmp))
            lib32 = sys_dir / "lib" / "lib.engmode.samsung.so"
            lib32.parent.mkdir(parents=True, exist_ok=True)
            lib32.write_bytes(b"placeholder")
            real_run = s10_engmode_audio._run_objdump

            def fake_objdump(tool: Path, binary: Path, *args: str) -> str:
                if binary == lib32:
                    return "   1000: f000 f800 bl 0x2000 <AServiceManager_getService@plt>\n"
                return real_run(tool, binary, *args)

            with mock.patch.object(s10_engmode_audio, "_run_objdump", side_effect=fake_objdump):
                with self.assertRaisesRegex(RuntimeError, "32-bit"):
                    s10_engmode_audio.configure(REPO_ROOT, sys_dir)


class EngmodeAudioHelperUnitTests(unittest.TestCase):
    def test_encode_aarch64_branch(self) -> None:
        word, raw = s10_engmode_audio._encode_aarch64_b(0x7A2B8, 0x7A418)
        self.assertEqual(word, 0x14000058)
        self.assertEqual(raw, b"\x58\x00\x00\x14")

        with self.assertRaises(ValueError):
            s10_engmode_audio._encode_aarch64_b(0x7A2B8, 0x7A2B9)

    def test_rejects_non_elf_binary(self) -> None:
        with self.assertRaises(ValueError):
            s10_engmode_audio._parse_elf64_aarch64_sections(b"NOT_AN_ELF" * 10)

    def test_missing_library_raises_file_not_found(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(FileNotFoundError):
                s10_engmode_audio.configure(REPO_ROOT, Path(tmp))


if __name__ == "__main__":
    unittest.main()
