import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import s10_stability_assistant as fix

R37_CAND = fix.ROOT / 'out/candidates/yurom-sm-g973f-v35-r37-face'


class StabilityAssistantTests(unittest.TestCase):
    def test_exact_real_bluetooth_input_and_idempotency(self):
        path = R37_CAND / 'vendor' / fix.BT_INPUT
        if not path.is_file():
            self.skipTest('Registered r8 binary unavailable')
        original = path.read_bytes()
        patched, changed = fix.patch_bluetooth(original)
        self.assertTrue(changed)
        self.assertEqual(len(original), len(patched))
        differences = [i for i, (a, b) in enumerate(zip(original, patched)) if a != b]
        self.assertEqual(differences, [0x7abae8, 0x7abae9, 0x7abaeb])
        self.assertEqual(fix.patch_bluetooth(patched), (patched, False))
        with self.assertRaises(ValueError):
            fix.patch_bluetooth(original[:-1] + bytes([original[-1] ^ 1]))

    def test_unknown_and_ambiguous_libraries_are_rejected(self):
        for blob in (b'', fix.PRE, fix.PRE * 2, fix.POST):
            with self.assertRaises(ValueError):
                fix.patch_bluetooth(blob)

    def test_bixby_preserves_all_other_keys_and_is_idempotent(self):
        original = 'key 116 POWER\nkey 115 VOLUME_UP\n'
        updated = fix.patch_keys(original)
        self.assertTrue(updated.startswith(original))
        self.assertEqual(fix.patch_keys(updated), updated)
        for bad in ('key 703 VOICE_ASSIST\n', 'key 703 ASSIST\nkey 703 ASSIST\n'):
            with self.assertRaises(ValueError):
                fix.patch_keys(bad)

    def test_hdr_map_identity_and_safe_s10_486_ceiling(self):
        values = list(range(1, 501)) + [1500, 2500]
        dump = 'array/config_sdrHdrMapSdrNits\n () (array) size=502\n [' + ', '.join(map(str, values)) + ']'
        parsed = fix.read_sdr_values(dump)
        root = ET.fromstring(fix.overlay_resources(parsed))
        self.assertEqual([n.text for n in root[0]], [n.text for n in root[1]])
        self.assertEqual(root.find("integer[@name='config_screenBrightnessExtendedMaximum']").text, '486')
        self.assertEqual(root.find("integer[@name='config_autoBrightnessHbmAmbientLux']").text, '5000')
        self.assertEqual(
            [n.text for n in root.find("string-array[@name='config_Extra_Brightness_Display_Solution_Brightness_Value']")],
            ['1.6'],
        )
        with self.assertRaises(ValueError):
            fix.read_sdr_values(dump.replace('size=502', 'size=501'))

    def test_real_stock_vendor_profile_compiles_and_upgrades_cleanly(self):
        if not (R37_CAND / 'tree/system/framework/framework-res.apk').is_file():
            self.skipTest('R37 reference candidate unavailable')
        with tempfile.TemporaryDirectory(prefix='s10-display-safe-test-') as td:
            tmp = Path(td)
            system = tmp / 'system'
            vendor = tmp / 'vendor'
            for rel in (
                'framework/framework-res.apk',
                fix.DONOR_DISPLAY_RRO,
                fix.KEYS,
                fix.ALLOWLIST,
                'lib64/libFaceService.so',
                'etc/init/artisan-control.rc',
            ):
                src = R37_CAND / 'tree/system' / rel
                dst = system / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
            for rel in ('build.prop', fix.BT_INPUT, fix.VENDOR_DISPLAY_RRO):
                src = R37_CAND / 'vendor' / rel
                dst = vendor / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)

            # Seed an older pinned overlay (like R37 r1-r6) to confirm smooth upgrade.
            old_ov = system / fix.OVERLAY
            old_ov.parent.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(old_ov, 'w') as zf:
                zf.writestr(fix.PIN, 'stale-r1-r6-fingerprint')

            res = fix.configure(fix.ROOT, system, vendor)
            self.assertEqual(res['hdr_sdr_ratio'], 1)
            self.assertEqual(res['brightness_extended_maximum'], 486)
            self.assertEqual(res['sunlight_hbm_threshold_lux'], 5000)
            self.assertEqual(res['backlight_curve_entries'], 272)
            self.assertIn(fix.OVERLAY, res['changed_files'])

            tools = fix.ROOT / 'out/host-tools/android-sdk-36/build-tools/android-16'
            ov_dump = subprocess.check_output([str(tools / 'aapt2'), 'dump', 'resources', str(old_ov)], text=True)
            self.assertIn('integer/config_screenBrightnessExtendedMaximum', ov_dump)
            self.assertIn('486', ov_dump)
            self.assertIn('array/config_screenBrightnessBacklight', ov_dump)
            self.assertIn('size=272', ov_dump)
            self.assertIn('array/config_High_Brightness_Mode_Plus_Value', ov_dump)
            self.assertNotIn('663', ov_dump)
            self.assertNotIn('561', ov_dump)
            self.assertIn('486,486', ov_dump)

            # Second run must be completely idempotent.
            res2 = fix.configure(fix.ROOT, system, vendor)
            self.assertEqual(res2['changed_files'], [])

    def test_reference_is_read_only(self):
        with self.assertRaisesRegex(ValueError, 'read-only'):
            fix.configure(fix.ROOT, fix.ROOT / fix.READ_ONLY_REL / 'tree/system', Path('/invalid'))


if __name__ == '__main__':
    unittest.main()
