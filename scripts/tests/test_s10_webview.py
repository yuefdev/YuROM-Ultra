#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Restore a real dual-ABI provider without changing hardlinked parents or unknown files."""
import hashlib
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class WebViewTests(unittest.TestCase):
    def test_signed_provider_replacement_is_copy_on_write_idempotent_and_fail_closed(self):
        spec = importlib.util.find_spec('s10_webview')
        self.assertIsNotNone(spec, 'The dual-ABI WebView preparation is missing')
        import s10_webview as repair
        with tempfile.TemporaryDirectory(prefix='s10-webview-') as temporary:
            root = Path(temporary)
            system = root / 'system'
            directory = system / 'product/app/WebViewGoogle64'
            directory.mkdir(parents=True)
            target = directory / 'WebViewGoogle64.apk'
            target.write_bytes(b'original signed 64-only provider')
            os.setxattr(target, 'security.selinux', b'u:object_r:system_file:s0')
            target.chmod(0o644)
            parent = root / 'parent.apk'
            os.link(target, parent)
            source = root / 'dualabi.apk'
            source.write_bytes(b'pinned signed dual-ABI provider')
            cached = directory / 'oat/arm64/WebViewGoogle64.odex'
            cached.parent.mkdir(parents=True)
            cached.write_bytes(b'old cache')
            label = os.getxattr(target, 'security.selinux')
            with mock.patch.multiple(repair,
                                     INPUT_SHA=hashlib.sha256(parent.read_bytes()).hexdigest(),
                                     OUTPUT_SHA=hashlib.sha256(source.read_bytes()).hexdigest(),
                                     OAT={'oat/arm64/WebViewGoogle64.odex': hashlib.sha256(b'old cache').hexdigest()}):
                cached.write_bytes(b'unknown cache')
                with self.assertRaises(ValueError):
                    repair.configure(system, source)
                self.assertEqual(target.read_bytes(), parent.read_bytes())
                cached.write_bytes(b'old cache')
                result = repair.configure(system, source)
                self.assertEqual(target.read_bytes(), b'pinned signed dual-ABI provider')
                self.assertEqual(parent.read_bytes(), b'original signed 64-only provider')
                self.assertFalse(cached.exists())
                self.assertEqual(os.getxattr(target, 'security.selinux'), label)
                self.assertEqual(target.stat().st_mode & 0o777, 0o644)
                self.assertEqual(set(result['files']), {'product/app/WebViewGoogle64/WebViewGoogle64.apk'})
                inode = target.stat().st_ino
                repair.configure(system, source)
                self.assertEqual(target.stat().st_ino, inode)
                source.write_bytes(b'changed download')
                with self.assertRaises(ValueError):
                    repair.configure(system, source)
                self.assertEqual(target.stat().st_ino, inode)
                source.write_bytes(b'pinned signed dual-ABI provider')
                target.unlink()
                target.symlink_to(parent)
                with self.assertRaises(ValueError):
                    repair.configure(system, source)
                self.assertEqual(parent.read_bytes(), b'original signed 64-only provider')


if __name__ == '__main__':
    unittest.main()
