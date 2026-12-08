import sys
from pathlib import Path
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import s10_face_visuals_gos as fix


class FaceVisualsGosTests(unittest.TestCase):
    def test_model_geometry_and_unrelated_features_are_preserved(self):
        stock = '<x><' + fix.FEATURE + '>face,pos:0.8991:0.0304,size:0.113:0.0597,type:b1</' + fix.FEATURE + '></x>'
        old = '<x><other>keep</other><' + fix.FEATURE + '>face,pos:0.5:0.0271,size:0.0833:0.0385,type:circle</' + fix.FEATURE + '></x>'
        updated, value = fix.patch_feature(old, stock)
        self.assertIn('<other>keep</other>', updated)
        self.assertIn('pos:0.8991:0.0304', updated)
        self.assertEqual(fix.patch_feature(updated, stock), (updated, value))

    def test_ambiguous_or_missing_geometry_is_rejected(self):
        for xml in ('<x/>', '<x><' + fix.FEATURE + '>garbage</' + fix.FEATURE + '></x>'):
            with self.assertRaises(ValueError):
                fix.patch_feature('<x/>', xml)

    def test_country_is_explicit_idempotent_and_non_destructive(self):
        text = 'ro.other=keep\n'
        updated = fix.patch_country(text, 'TR')
        self.assertTrue(updated.startswith(text))
        self.assertIn('ro.csc.countryiso_code=TR\n', updated)
        self.assertEqual(fix.patch_country(updated, 'TR'), updated)
        self.assertEqual(fix.patch_country('ro.csc.countryiso_code=\n', 'TR'), 'ro.csc.countryiso_code=TR\n')

    def test_country_conflicts_and_invalid_values_fail_closed(self):
        for text, value in (('ro.csc.countryiso_code=GB\n', 'TR'), ('', 'Turkey'), ('', ''),
                            ('ro.csc.countryiso_code=TR\nro.csc.countryiso_code=TR\n', 'TR')):
            with self.assertRaises(ValueError):
                fix.patch_country(text, value)

    def test_reference_candidate_is_read_only(self):
        with self.assertRaisesRegex(ValueError, 'read-only'):
            fix.configure(fix.ROOT, fix.ROOT / fix.READ_ONLY_REL / 'tree/system', '', '', 'TR')


if __name__ == '__main__':
    unittest.main()
