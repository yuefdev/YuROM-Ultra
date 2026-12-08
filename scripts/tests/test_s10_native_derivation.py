# SPDX-License-Identifier: GPL-3.0-or-later
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import s10_yurom_branding as branding


class NativeDerivationTests(unittest.TestCase):
    def test_unregistered_baseline_rejects_before_running_tools_or_creating_outputs(self):
        with tempfile.TemporaryDirectory() as temporary:
            checkout = Path(temporary) / 'checkout'
            baseline = checkout / 'out/host-tools/unregistered'
            baseline.mkdir(parents=True)
            (baseline / 'manifest.json').write_text(json.dumps({'outputs': {'services.jar': '0' * 64}}))
            records = Path(temporary) / 'records'
            records.mkdir()
            with patch.object(branding.subprocess, 'run') as run:
                with self.assertRaisesRegex(ValueError, 'baseline'):
                    branding.build_bundles(checkout, records, baseline_name='unregistered', tag='forum-v1')
                run.assert_not_called()
            self.assertFalse((checkout / 'out/host-tools/yurom-settings-forum-v1').exists())

    def test_signature_dependency_is_hash_checked_and_cannot_escape_host_tools(self):
        with tempfile.TemporaryDirectory() as temporary:
            checkout = Path(temporary)
            artifact = checkout / 'out/host-tools/yurom-settings-signature-forum-v1.apk'
            artifact.parent.mkdir(parents=True)
            artifact.write_bytes(b'Verified code-free signature overlay')
            dependency = {'name': artifact.name, 'sha256': hashlib.sha256(artifact.read_bytes()).hexdigest()}
            manifest = {'brand_derivation': {'signature': dependency}}
            self.assertEqual(branding.signature_for_bundle(checkout, manifest), artifact)
            artifact.write_bytes(b'Changed signature overlay')
            with self.assertRaises(ValueError):
                branding.signature_for_bundle(checkout, manifest)
            dependency['name'] = '../outside.apk'
            with self.assertRaises(ValueError):
                branding.signature_for_bundle(checkout, manifest)


if __name__ == '__main__':
    unittest.main()
