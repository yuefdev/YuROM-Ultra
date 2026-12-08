# SPDX-License-Identifier: GPL-3.0-or-later
import importlib
import importlib.util
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from s10_models import ROOT, digest

BASE = ROOT / 'out/candidates/yurom-sm-g973f-v35-forum-r1'
LIBRARY = 'lib64/libsnap_aidl.snap.samsung.so'
ORIGINAL = '1e07f5be373b7e85e0313e8b4e49adccd3f3e56f95344d7e8c05fadc961401ad'
BOUNDED = '05ee0d01b391b78e79a52d3ac9ad8bde0b984a3dd859708cb26df3a7c7d879c4'


class SnapTests(unittest.TestCase):
    def helper(self):
        self.assertIsNotNone(importlib.util.find_spec('s10_snap'), 'The bounded missing-SNAP repair is not reusable')
        return importlib.import_module('s10_snap')

    def fixture(self, root):
        system, vendor = root / 'system', root / 'vendor'
        for source, target in ((BASE / 'tree/system/build.prop', system / 'build.prop'),
                (BASE / 'vendor/build.prop', vendor / 'build.prop'),
                (BASE / 'vendor/etc/vintf/manifest.xml', vendor / 'etc/vintf/manifest.xml'),
                (BASE / 'tree/system' / LIBRARY, system / LIBRARY)):
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
        return system, vendor

    def test_only_the_indefinite_service_wait_call_changes_to_existing_check(self):
        helper = self.helper()
        original = (BASE / 'tree/system' / LIBRARY).read_bytes()
        patched, record = helper.bounded_lookup_patch(original)
        self.assertEqual(record['original_sha256'], ORIGINAL)
        self.assertEqual(record['sha256'], BOUNDED)
        self.assertEqual([i for i, (before, after) in enumerate(zip(original, patched)) if before != after], [0x1d784])
        self.assertEqual(len(patched), len(original))
        instruction = int.from_bytes(patched[0x1d784:0x1d788], 'little')
        self.assertEqual(instruction >> 26, 0b100101)
        self.assertEqual(0x1d784 + (instruction & 0x3ffffff) * 4, 0x211e8)
        self.assertTrue(record['original_errors_preserved'])
        self.assertFalse(record['inference_functionality_claimed'])

    def test_unknown_or_already_modified_libraries_are_refused(self):
        helper = self.helper()
        original = (BASE / 'tree/system' / LIBRARY).read_bytes()
        patched, _ = helper.bounded_lookup_patch(original)
        for payload in (b'', original + b'changed', patched):
            with self.subTest(size=len(payload)), self.assertRaisesRegex(RuntimeError, 'SNAP'):
                helper.bounded_lookup_patch(payload)

    def test_configure_breaks_hardlinks_but_preserves_metadata_and_the_rollback_file(self):
        helper = self.helper()
        with tempfile.TemporaryDirectory() as temporary:
            system, vendor = self.fixture(Path(temporary))
            target = system / LIBRARY
            rollback = Path(temporary) / 'rollback.so'
            os.link(target, rollback)
            before = target.stat()
            attributes = {name: os.getxattr(target, name) for name in os.listxattr(target)}
            record = helper.configure(system, vendor)
            self.assertEqual(digest(target), BOUNDED)
            self.assertEqual(digest(rollback), ORIGINAL)
            self.assertNotEqual(target.stat().st_ino, rollback.stat().st_ino)
            after = target.stat()
            self.assertEqual((after.st_mode, after.st_uid, after.st_gid), (before.st_mode, before.st_uid, before.st_gid))
            self.assertEqual({name: os.getxattr(target, name) for name in os.listxattr(target)}, attributes)
            self.assertEqual(record['files'], {LIBRARY: BOUNDED})

    def test_declared_aidl_target_unknown_model_and_symlink_are_refused_without_writes(self):
        helper = self.helper()
        for change in ('aidl', 'model', 'symlink'):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as temporary:
                system, vendor = self.fixture(Path(temporary))
                target = system / LIBRARY
                if change == 'aidl':
                    fragments = vendor / 'etc/vintf/manifest'
                    fragments.mkdir()
                    (fragments / 'snap.xml').write_text('<manifest version="1.0" type="device"><hal format="aidl">'
                        '<name>vendor.samsung.hardware.snap</name><version>3</version>'
                        '<fqname>ISehSnap/default</fqname></hal></manifest>')
                elif change == 'model':
                    (vendor / 'build.prop').write_text('ro.board.platform=universal9820\nro.product.vendor.model=SM-G999F\n')
                else:
                    target.unlink()
                    target.symlink_to(BASE / 'tree/system' / LIBRARY)
                with self.assertRaisesRegex(RuntimeError, 'SNAP'):
                    helper.configure(system, vendor)
                self.assertEqual(digest(target), ORIGINAL)


if __name__ == '__main__':
    unittest.main()
