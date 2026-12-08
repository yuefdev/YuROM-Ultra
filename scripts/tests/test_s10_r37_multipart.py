#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""End-to-end tests for unified classic non-ZIP64 multipart packager and ADB-key security guards."""
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_s10_r37_multipart as mp
import build_s10_twrp as twrp_builder
import generate_yurom_ota_manifest as ota_manifest
import make_oneui9_s10_images as img_maker
import s10_upgrade_sources as upgrade_sources
from test_s10_unified_packaging import fixture as twrp_fixture


def _make_tiny_images(root: Path) -> dict[str, Path]:
    imgs = {}
    for name, (off, sig) in mp.MAGIC.items():
        p = root / f"{name}.img"
        size = 4096
        buf = bytearray(size)
        buf[off : off + len(sig)] = sig
        if name == "vbmeta":
            struct.pack_into(">I", buf, 120, 3)
        p.write_bytes(bytes(buf))
        imgs[name] = p
    return imgs


class UnifiedMultipartPackagerTests(unittest.TestCase):
    def test_unified_classic_multipart_package_and_manifest_integration(self):
        with tempfile.TemporaryDirectory(prefix="s10-mp-test-") as td:
            root = Path(td)
            imgs = _make_tiny_images(root / "imgs") if (root / "imgs").mkdir() is None else {}
            out_dir = root / "release"
            pkg = mp.package_multipart_release(
                model="SM-G973F",
                images=imgs,
                out_dir=out_dir,
                version="v35-r37",
                revision="r7",
                unified=True,
                upgrade_sources="all",
                include_allowed_boots=True,
                physical_verified=False,
            )

            self.assertEqual(pkg["format"], "classic-multipart-no-zip64")
            self.assertIs(pkg["clean_install_required"], False)
            self.assertEqual(pkg["installation_modes"], ["clean", "verified-upgrade"])
            self.assertIn("v35-r37-r6", pkg["upgrade_sources"])
            self.assertTrue((out_dir / "PACKAGE.json").is_file())
            self.assertTrue((out_dir / "HOST_VERIFICATION.json").is_file())
            self.assertTrue((out_dir / "SHA256SUMS.txt").is_file())

            # Inspect INSTALLER.zip update-binary for UNIFIED=1, nuker kill, yurom_ota, POST_INSTALL_SH, payload()
            inst_zip = out_dir / pkg["installer"]["name"]
            with zipfile.ZipFile(inst_zip) as zf:
                ub = zf.read("META-INF/com/google/android/update-binary").decode("utf-8")
                contract = zf.read("artisan/upgrade-sources.tsv").decode("ascii")
            self.assertIn("UNIFIED=1", ub)
            self.assertIn("nuker.sh", ub)
            self.assertIn("lost+found|media|yurom_ota", ub)
            self.assertIn("verify_hotfix_vendor_ro", ub)
            self.assertIn("post_install_cleanup", ub)
            self.assertIn("payload() {", ub)
            self.assertIn("v35-r37-r6\t", contract)
            for cil_sha in upgrade_sources.KNOWN_VENDOR_HOTFIX_CIL_SHAS:
                self.assertIn(cil_sha, ub)
            subprocess.run(["sh", "-n"], input=ub.encode("utf-8"), check=True)

            # Ensure generated PACKAGE.json feeds seamlessly into generate_yurom_ota_manifest.py
            model, rel = ota_manifest.build_release_from_package_json(out_dir / "PACKAGE.json", version_code=37007)
            self.assertEqual(model, "SM-G973F")
            self.assertEqual(rel["kind"], "full-multipart")
            self.assertIs(rel["format_data_required"], False)
            self.assertIn("https://github.com/yuefdev/YuROM-Ultra/releases/download/", rel["files"][0]["urls"][0])

    def test_privacy_guard_rejects_serials_and_local_paths(self):
        for bad in (
            '{"device_serial": "TESTSERIAL01"}',
            '{"serial": "R58M00TEST1"}',
            '{"host": "DESKTOP-EXAMPLE"}',
            '{"path": "/var/tmp/example"}',
            '{"home": "/home/example/work"}',
        ):
            with self.assertRaisesRegex(ValueError, "Privacy/hygiene"):
                mp.assert_clean_metadata_text(bad, "HOST_VERIFICATION.json")

    def test_vendor_adbkey_security_guards(self):
        with tempfile.TemporaryDirectory(prefix="s10-adb-guard-") as td:
            root = Path(td)
            # 1. make_oneui9_s10_images guard
            ven = root / "vendor"
            (ven / "etc/init").mkdir(parents=True)
            img_maker.check_no_forbidden_vendor_adb_files(ven)
            (ven / "etc/init/09-yurom-pc-adbkey.rc").write_text("on boot\n")
            with self.assertRaisesRegex(RuntimeError, "09-yurom-pc-adbkey.rc"):
                img_maker.check_no_forbidden_vendor_adb_files(ven)

            # 2. build_s10_twrp guard
            twrp_root = root / "twrp"
            twrp_root.mkdir()
            arguments, init_sha = twrp_fixture(twrp_root, "SM-G973F")
            cand = arguments[0]
            (cand / "vendor/etc").mkdir(parents=True)
            (cand / "vendor/etc/yurom-pc-adbkey.pub").write_text("ssh-rsa fake\n")
            self.assertIn("vendor/etc/yurom-pc-adbkey.pub", twrp_builder._has_forbidden_adb_files(cand))

            # 3. build_s10_r37_multipart real ext4 vendor.img guard via mke2fs + debugfs
            ven_img = root / "vendor_dirty.img"
            with ven_img.open("wb") as f:
                f.truncate(2 * 1024 * 1024)
            subprocess.run(
                ["mke2fs", "-q", "-F", "-t", "ext4", "-b", "4096", "-d", str(ven), str(ven_img)],
                check=True,
                capture_output=True,
            )
            with self.assertRaisesRegex(ValueError, "09-yurom-pc-adbkey.rc"):
                mp.assert_clean_vendor_image(ven_img)


if __name__ == "__main__":
    unittest.main()
