# SPDX-License-Identifier: GPL-3.0-or-later
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / 'out/candidates/yurom-sm-g973f-v35-forum-r1'


@unittest.skipUnless(os.geteuid() == 0 and BASE.is_dir(), 'requires the verified Linux family baseline')
class FamilyInitGateTests(unittest.TestCase):
    def test_image_packer_rejects_explicit_wrong_g973f_kernel_model_before_output(self):
        for model in ('SM-G970F', 'SM-G975F', None):
            with self.subTest(kernel_model=model), tempfile.TemporaryDirectory(prefix='s10-image-model-') as temporary:
                candidate, records = Path(temporary) / 'candidate', Path(temporary) / 'records'
                candidate.mkdir()
                records.mkdir()
                manifest = json.loads((BASE / 'input.json').read_text())
                manifest['kernel'] = {'model': model}
                (candidate / 'input.json').write_text(json.dumps(manifest))
                result = subprocess.run(['python3', '-B', str(ROOT / 'scripts/make_oneui9_s10_images.py'),
                    '--candidate', str(candidate), '--records', str(records)], capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("registered stock vendor and kernel", result.stdout + result.stderr)
                self.assertFalse((candidate / 'system.img').exists())
                self.assertFalse((candidate / 'vendor.img').exists())
                self.assertEqual(list(records.iterdir()), [])

    def test_image_packer_refuses_the_old_permissive_init_before_creating_images(self):
        with tempfile.TemporaryDirectory() as temporary:
            candidate, records = Path(temporary) / 'candidate', Path(temporary) / 'records'
            (candidate / 'tree/system/bin').mkdir(parents=True)
            records.mkdir()
            manifest = json.loads((BASE / 'input.json').read_text())
            (candidate / 'input.json').write_text(json.dumps(manifest))
            os.link(BASE / 'tree/system/bin/init', candidate / 'tree/system/bin/init')
            result = subprocess.run(['python3', '-B', str(ROOT / 'scripts/make_oneui9_s10_images.py'),
                '--candidate', str(candidate), '--records', str(records)], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('Enforcing init', result.stdout + result.stderr)
            self.assertFalse((candidate / 'system.img').exists())

    def test_twrp_packer_refuses_a_candidate_without_the_recorded_enforcing_repair(self):
        with tempfile.TemporaryDirectory() as temporary:
            candidate, records = Path(temporary) / 'candidate', Path(temporary) / 'records'
            candidate.mkdir()
            records.mkdir()
            (candidate / 'input.json').write_text((BASE / 'input.json').read_text())
            output = Path(temporary) / 'rejected.zip'
            command = ['python3', '-B', str(ROOT / 'scripts/build_s10_twrp.py'), '--candidate', str(candidate),
                       '--kernel', str(candidate), '--boot', str(candidate / 'boot.img'), '--avb', str(candidate),
                       '--output', str(output), '--version', 'v35-family-r31-test', '--records', str(records)]
            result = subprocess.run(command, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('Enforcing init', result.stdout + result.stderr)
            self.assertFalse(output.exists())


if __name__ == '__main__':
    unittest.main()
