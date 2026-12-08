# SPDX-License-Identifier: GPL-3.0-or-later
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import prepare_oneui9_s10_candidate as candidate


LE_PROFILES = (
    'bluetooth.profile.bap.broadcast.assist.enabled',
    'bluetooth.profile.bap.broadcast.source.enabled',
    'bluetooth.profile.bap.unicast.client.enabled',
    'bluetooth.profile.csip.set_coordinator.enabled',
    'bluetooth.profile.hap.client.enabled',
    'bluetooth.profile.mcp.server.enabled',
    'bluetooth.profile.ccp.server.enabled',
    'bluetooth.profile.vcp.controller.enabled',
)
CLASSIC = ('bluetooth.profile.a2dp.source.enabled=true\n'
           'bluetooth.profile.hfp.ag.enabled=true\n'
           'bluetooth.profile.hid.host.enabled=true\n'
           'bluetooth.profile.opp.enabled=true\n'
           'bluetooth.profile.bas.client.enabled=true\n'
           'persist.bluetooth.samsung.a2dp.cap=SBC,AAC,APTX,LDAC,SSC,UHQ\n')


class BluetoothTests(unittest.TestCase):
    def configure(self, root, model='SM-G973F', extra='', platform='universal9820'):
        system, vendor = root / 'system', root / 'vendor'
        product = system / 'product/etc/build.prop'
        product.parent.mkdir(parents=True)
        vendor.mkdir()
        product.write_text('# Keep the donor comments and classic profiles.\n' + CLASSIC
                           + ''.join(key + '=true\n' for key in LE_PROFILES) + extra)
        (vendor / 'build.prop').write_text('ro.board.platform=' + platform + '\n'
                                          'ro.product.vendor.model=' + model + '\n')
        configure = getattr(candidate, 'configure_s10_bluetooth', None)
        self.assertIsNotNone(configure, 'S10 Bluetooth must not retain donor LE Audio profiles')
        return system, vendor, product, configure

    def test_legacy_controller_keeps_classic_audio_and_ignores_le_audio(self):
        for model in ('SM-G970F', 'SM-G973F', 'SM-G975F'):
            with self.subTest(model=model), tempfile.TemporaryDirectory() as temporary:
                system, vendor, product, configure = self.configure(Path(temporary), model)
                before_vendor = (vendor / 'build.prop').read_bytes()
                metadata = configure(system, vendor)
                values = candidate.properties(product)
                for key in LE_PROFILES:
                    self.assertEqual(values[key], ['false'])
                self.assertIn(CLASSIC, product.read_text())
                self.assertTrue(product.read_text().startswith('# Keep the donor comments'))
                self.assertEqual((vendor / 'build.prop').read_bytes(), before_vendor)
                self.assertFalse(metadata['device_connection_tested'])
                after = product.read_bytes()
                configure(system, vendor)
                self.assertEqual(product.read_bytes(), after)

    def test_ambiguous_last_profile_rejects_before_any_write(self):
        with tempfile.TemporaryDirectory() as temporary:
            system, vendor, product, configure = self.configure(
                Path(temporary), extra='bluetooth.profile.vcp.controller.enabled=false\n')
            before = product.read_bytes()
            with self.assertRaises(RuntimeError):
                configure(system, vendor)
            self.assertEqual(product.read_bytes(), before)

    def test_other_hardware_is_rejected_before_any_write(self):
        for model, platform in (('SM-S942B', 'universal9820'), ('SM-G973F', 'sm8550')):
            with self.subTest(model=model, platform=platform), tempfile.TemporaryDirectory() as temporary:
                system, vendor, product, configure = self.configure(Path(temporary), model, platform=platform)
                before = product.read_bytes()
                with self.assertRaises(RuntimeError):
                    configure(system, vendor)
                self.assertEqual(product.read_bytes(), before)


if __name__ == '__main__':
    unittest.main()
