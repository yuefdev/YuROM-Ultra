# SPDX-License-Identifier: GPL-3.0-or-later
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from prepare_s10_family_candidate import vendor_delta
from s10_models import ROOT

ORIGINAL = ROOT / 'out/inputs/s10-hwc1/vendor'
BASELINE = ROOT / 'out/candidates/yurom-sm-g973f-v35-forum-r1/vendor'


class FamilyVendorDeltaTests(unittest.TestCase):
    def test_already_matching_hwc2_blobs_are_retained_and_s10e_has_no_telephoto_blob(self):
        for model in ('SM-G970F', 'SM-G975F'):
            with self.subTest(model=model):
                stock = ROOT / 'out/inputs' / (model.lower() + '-hwc2/vendor')
                rows = vendor_delta(ORIGINAL, BASELINE, stock)
                self.assertEqual(len(rows), 41)
                self.assertNotIn('bin/cbd', rows)
                self.assertNotIn('lib64/libril_sem.so', rows)
                self.assertNotIn('lib64/libdualcam_optical_zoom.so', rows)
                self.assertIn('etc/fstab.exynos9820', rows)
                self.assertIn('etc/init/02-s10-performance.rc', rows)
                if model == 'SM-G970F':
                    self.assertFalse((stock / 'lib64/libdualcam_optical_zoom.so').exists())

    def test_unreviewed_model_blob_is_rejected_without_modifying_inputs(self):
        with tempfile.TemporaryDirectory() as temporary:
            vendor = Path(temporary) / 'vendor'
            subprocess.run(['cp', '-al', str(ROOT / 'out/inputs/sm-g975f-hwc2/vendor'), str(vendor)], check=True)
            target = vendor / 'lib64/libril_sem.so'
            target.unlink()
            target.write_bytes(b'unreviewed modem input')
            with self.assertRaisesRegex(ValueError, 'lib64/libril_sem.so'):
                vendor_delta(ORIGINAL, BASELINE, vendor)
            self.assertEqual(target.read_bytes(), b'unreviewed modem input')


if __name__ == '__main__':
    unittest.main()
