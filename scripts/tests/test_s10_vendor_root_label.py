#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""The packed vendor root label gate and the label hotfix package builder."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))


def load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


images = load("make_oneui9_s10_images")
hotfix = load("build_s10_vendor_label_hotfix")
ATTRIBUTE = "user.s10_root_label_test"


def setxattr_supported(directory):
    probe = Path(directory) / "probe"
    probe.mkdir()
    try:
        os.setxattr(probe, ATTRIBUTE, b"x")
    except OSError:
        return False
    return True


class RootLabelGateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir="/var/tmp")
        self.addCleanup(self.tmp.cleanup)
        if not setxattr_supported(self.tmp.name):
            self.skipTest("the temporary filesystem has no user xattrs")
        self.source, self.packed = Path(self.tmp.name) / "source", Path(self.tmp.name) / "packed"
        self.source.mkdir()
        self.packed.mkdir()

    def test_missing_packed_label_is_rejected(self):
        os.setxattr(self.source, ATTRIBUTE, b"u:object_r:vendor_file:s0\0")
        with self.assertRaisesRegex(RuntimeError, "missing or differs"):
            images.verify_root_label(self.source, self.packed, ATTRIBUTE)

    def test_different_packed_label_is_rejected(self):
        os.setxattr(self.source, ATTRIBUTE, b"u:object_r:vendor_file:s0\0")
        os.setxattr(self.packed, ATTRIBUTE, b"u:object_r:unlabeled:s0\0")
        with self.assertRaises(RuntimeError):
            images.verify_root_label(self.source, self.packed, ATTRIBUTE)

    def test_unlabeled_candidate_is_rejected(self):
        os.setxattr(self.packed, ATTRIBUTE, b"u:object_r:vendor_file:s0\0")
        with self.assertRaises(RuntimeError):
            images.verify_root_label(self.source, self.packed, ATTRIBUTE)

    def test_matching_label_passes(self):
        for path in (self.source, self.packed):
            os.setxattr(path, ATTRIBUTE, b"u:object_r:vendor_file:s0\0")
        images.verify_root_label(self.source, self.packed, ATTRIBUTE)


class PackerGateTest(unittest.TestCase):
    def test_vendor_mount_is_checked_before_the_file_comparisons(self):
        source = (SCRIPTS / "make_oneui9_s10_images.py").read_text()
        gate = source.index("verify_root_label(expected_root, mount)")
        self.assertLess(gate, source.index("for relative in paths:"))
        self.assertLess(source.index('if name == "vendor":\n                    verify_root_label'), gate)


class HotfixBuilderTest(unittest.TestCase):
    """Synthetic 'vendor' images: same size and UUID, differing by one block that gains the label."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir="/var/tmp")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.size = hotfix.layout_for("SM-G973F")["partitions"]["vendor"]["bytes"]
        self.records = self.root / "records"
        self.records.mkdir()

    def image(self, path, label=False, uuid=b"\x11" * 16, extra_block=None):
        with path.open("wb") as stream:
            stream.truncate(self.size)
            stream.seek(1080)
            stream.write(b"\x53\xef")
            stream.seek(1128)
            stream.write(uuid)
            stream.seek(88 * hotfix.BLOCK)
            stream.write(b"inode:" + (hotfix.LABEL if label else b"unlabeled\0"))
            if extra_block:
                stream.seek(extra_block * hotfix.BLOCK)
                stream.write(b"changed")
        return path

    def test_inspect_accepts_exactly_one_labelled_block(self):
        original, fixed = self.image(self.root / "a.img"), self.image(self.root / "b.img", label=True)
        found = hotfix.inspect("SM-G973F", original, fixed)
        self.assertEqual(found["block"], 88)
        self.assertEqual(found["sectors"], self.size // 512)
        self.assertEqual(len(found["patch"]), hotfix.BLOCK)

    def test_inspect_rejects_additional_changes(self):
        original = self.image(self.root / "a.img")
        fixed = self.image(self.root / "b.img", label=True, extra_block=500)
        with self.assertRaisesRegex(ValueError, "exactly one"):
            hotfix.inspect("SM-G973F", original, fixed)

    def test_inspect_rejects_a_fix_without_the_label(self):
        original = self.image(self.root / "a.img")
        fixed = self.image(self.root / "b.img")
        with fixed.open("r+b") as stream:
            stream.seek(88 * hotfix.BLOCK)
            stream.write(b"other-change")
        with self.assertRaisesRegex(ValueError, "exactly one vendor_file label"):
            hotfix.inspect("SM-G973F", original, fixed)

    def test_inspect_rejects_a_different_filesystem(self):
        original = self.image(self.root / "a.img")
        fixed = self.image(self.root / "b.img", label=True, uuid=b"\x22" * 16)
        with self.assertRaisesRegex(ValueError, "different filesystems"):
            hotfix.inspect("SM-G973F", original, fixed)

    def test_inspect_rejects_a_short_image(self):
        original = self.image(self.root / "a.img")
        short = self.root / "short.img"
        short.write_bytes(b"\0" * 4096)
        with self.assertRaisesRegex(ValueError, "complete vendor image"):
            hotfix.inspect("SM-G973F", original, short)

    def test_package_contains_manifest_patches_and_a_syntactically_valid_installer(self):
        entries = {}
        for index, model in enumerate(sorted(hotfix.MODELS)):
            uuid = bytes([index + 1]) * 16
            entries[model] = (self.image(self.root / (model + "-a.img"), uuid=uuid),
                              self.image(self.root / (model + "-b.img"), label=True, uuid=uuid))
        output = self.root / "hotfix.zip"
        hotfix.build(entries, output, "t1", self.records)
        with zipfile.ZipFile(output) as archive:
            names = set(archive.namelist())
            table = [line.split("\t") for line in archive.read("artisan/hotfix.tsv").decode().splitlines()]
            manifest = json.loads(archive.read("artisan/manifest.json"))
            script = archive.read("META-INF/com/google/android/update-binary")
        self.assertEqual({row[0] for row in table}, set(hotfix.MODELS))
        for row in table:
            self.assertIn(row[8], names)
            self.assertEqual(len(row), 9)
        self.assertEqual(set(manifest["models"]), set(hotfix.MODELS))
        self.assertTrue(output.with_suffix(".zip.sha256").is_file())
        self.assertIn(b"/proc/self/fd/$OUTFD", script)
        self.assertEqual(subprocess.run(["sh", "-n"], input=script).returncode, 0)

    def test_existing_output_and_internal_records_are_refused(self):
        entries = {model: (self.root / "a", self.root / "b") for model in hotfix.MODELS}
        existing = self.root / "exists.zip"
        existing.write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "new ZIP"):
            hotfix.build(entries, existing, "t1", self.records)
        with self.assertRaisesRegex(ValueError, "external records"):
            hotfix.build(entries, self.root / "new.zip", "t1", SCRIPTS)


if __name__ == "__main__":
    unittest.main()
