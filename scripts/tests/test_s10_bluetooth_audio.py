# SPDX-License-Identifier: GPL-3.0-or-later
import importlib
import importlib.util
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from s10_models import ROOT, digest

FILES = ('lib/vendor.samsung.hardware.bluetooth.audio@2.0.so',
         'lib/vendor.samsung.hardware.bluetooth.audio@2.1.so', 'lib/libsehbluetooth_audio_session.so',
         'lib/hw/vendor.samsung.hardware.bluetooth.audio@2.1-impl.so', 'lib/hw/audio.bluetooth.default.so')
PROVIDER = 'vendor.samsung.hardware.bluetooth.audio'
POLICY = 'etc/s10_bluetooth_audio_policy_configuration.xml'
INCLUDE = b'    <xi:include href="s10_bluetooth_audio_policy_configuration.xml" />\n'


class BluetoothAudioTests(unittest.TestCase):
    def fixture(self, root, model='SM-G973F'):
        self.assertIsNotNone(importlib.util.find_spec('s10_bluetooth_audio'),
                             'The migrated 32-bit audio service omits its Samsung Bluetooth provider and PCM module')
        module = importlib.import_module('s10_bluetooth_audio')
        system, vendor = root / 'system', root / 'vendor'
        system.mkdir()
        (system / 'build.prop').write_text('ro.build.version.sdk=37\n')
        candidate = ROOT / 'out/candidates/yurom-sm-g973f-v35-family-r31-test7'
        parent = candidate / 'vendor'
        for layer in ('vendor_overlay', 'product/vendor_overlay'):
            for api in range(28, 35):
                target = system / layer / str(api) / 'etc/audio_policy_configuration_sec.xml'
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(candidate / 'tree/system' / target.relative_to(system), target)
        for name in ('build.prop', 'etc/vintf/manifest.xml', 'etc/a2dp_audio_policy_configuration.xml',
                     'etc/audio_policy_configuration.xml', 'etc/selinux/vendor_hwservice_contexts',
                     'bin/hw/android.hardware.audio.service', 'lib/hw/android.hardware.audio@6.0-impl.so',
                     'lib64/hw/android.hardware.bluetooth@1.0-impl.so', 'lib/hw/audio.primary.default.so'):
            target = vendor / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(parent / name, target)
        (vendor / 'build.prop').write_text('ro.board.platform=universal9820\nro.product.vendor.model=' + model + '\n')
        (vendor / 'etc/vintf/manifest').mkdir()
        return module, system, vendor

    def snapshot(self, vendor):
        return {str(path.relative_to(vendor)): ('link', os.readlink(path)) if path.is_symlink() else ('file', digest(path))
                for path in vendor.rglob('*') if path.is_symlink() or path.is_file()}

    def test_actual_32_bit_provider_and_pcm_module_reach_each_model_without_replacing_hci_or_primary_audio(self):
        for model in ('SM-G970F', 'SM-G973F', 'SM-G975F'):
            with self.subTest(model=model), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                module, system, vendor = self.fixture(root, model)
                before = self.snapshot(vendor)
                system_before = {str(p.relative_to(system)): p.read_bytes() for p in system.rglob('*') if p.is_file()}
                original_policy = (vendor / 'etc/a2dp_audio_policy_configuration.xml').read_bytes()
                original_manifest = (vendor / 'etc/vintf/manifest.xml').read_bytes()
                rollback = root / 'rollback'
                rollback.mkdir()
                for name in ('etc/a2dp_audio_policy_configuration.xml', 'etc/vintf/manifest.xml'):
                    os.link(vendor / name, rollback / Path(name).name)
                result = module.configure(ROOT, system, vendor)
                fragment = 'etc/vintf/manifest/vendor.samsung.hardware.bluetooth.audio.xml'
                self.assertEqual(set(self.snapshot(vendor)) - set(before), set(FILES) | {fragment, POLICY})
                for name, value in before.items():
                    self.assertEqual(self.snapshot(vendor)[name], value, name)
                for name, payload in system_before.items():
                    if name == 'build.prop':
                        self.assertEqual((system / name).read_bytes(), payload)
                    else:
                        patched = (system / name).read_bytes()
                        self.assertEqual(patched.count(INCLUDE), 1)
                        self.assertEqual(patched.replace(INCLUDE, b'', 1), payload)
                policy = ET.parse(vendor / POLICY).getroot()
                self.assertEqual(policy.get('name'), 'bluetooth')
                self.assertEqual([p.get('name') for p in policy.findall('mixPorts/mixPort')], ['a2dp output'])
                self.assertEqual([p.get('type') for p in policy.findall('devicePorts/devicePort')],
                                 ['AUDIO_DEVICE_OUT_BLUETOOTH_A2DP', 'AUDIO_DEVICE_OUT_BLUETOOTH_A2DP_HEADPHONES', 'AUDIO_DEVICE_OUT_BLUETOOTH_A2DP_SPEAKER'])
                self.assertEqual(len(policy.findall('routes/route')), 3)
                self.assertEqual((rollback / 'a2dp_audio_policy_configuration.xml').read_bytes(), original_policy)
                self.assertEqual((rollback / 'manifest.xml').read_bytes(), original_manifest)
                for name in FILES:
                    path = vendor / name
                    self.assertEqual(digest(path), digest(ROOT / 'platform/exynos9820/patches/vendor/vendor' / name))
                    self.assertEqual(path.read_bytes()[:5], b'\x7fELF\x01')
                    self.assertEqual(path.stat().st_mode & 0o777, 0o644)
                self.assertEqual((vendor / 'etc/vintf/manifest.xml').read_bytes(), original_manifest)
                manifest = ET.parse(vendor / fragment).getroot()
                provider, = [hal for hal in manifest.findall('hal') if hal.findtext('name') == PROVIDER]
                self.assertEqual(provider.findtext('version'), '2.1')
                self.assertEqual(provider.findtext('transport'), 'hwbinder')
                self.assertEqual(provider.findtext('interface/name'), 'ISehBluetoothAudioProvidersFactory')
                self.assertEqual(provider.findtext('interface/instance'), 'default')
                self.assertEqual(set(result['vendor_files']), set(FILES) | {fragment, POLICY})
                self.assertEqual(len(result['files']), 14)
                snapshot = self.snapshot(vendor)
                self.assertEqual(module.configure(ROOT, system, vendor), result)
                self.assertEqual(self.snapshot(vendor), snapshot)

    def test_unknown_inputs_destinations_and_service_contract_are_refused_before_any_write(self):
        for failure in ('model', 'source', 'destination', 'symlink', 'service', 'policy', 'security-context', 'provider', 'overlay'):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                module, system, vendor = self.fixture(root)
                checkout = ROOT
                if failure == 'model':
                    (vendor / 'build.prop').write_text('ro.board.platform=universal9820\nro.product.vendor.model=SM-S942B\n')
                elif failure == 'source':
                    checkout = root / 'checkout'
                    for name in FILES:
                        target = checkout / 'platform/exynos9820/patches/vendor/vendor' / name
                        target.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(ROOT / 'platform/exynos9820/patches/vendor/vendor' / name, target)
                    (checkout / 'platform/exynos9820/patches/vendor/vendor' / FILES[-1]).write_bytes(b'unreviewed')
                elif failure == 'destination':
                    (vendor / FILES[-1]).write_bytes(b'conflict')
                elif failure == 'symlink':
                    (vendor / FILES[-1]).symlink_to(vendor / 'lib/hw/audio.primary.default.so')
                elif failure == 'service':
                    (vendor / 'bin/hw/android.hardware.audio.service').write_bytes(b'unknown ABI/service')
                elif failure == 'policy':
                    (vendor / 'etc/a2dp_audio_policy_configuration.xml').write_bytes(b'<module name="unknown"/>')
                elif failure == 'security-context':
                    (vendor / 'etc/selinux/vendor_hwservice_contexts').write_text('')
                elif failure == 'provider':
                    path = vendor / 'etc/vintf/manifest.xml'
                    path.write_text(path.read_text().replace('</manifest>', '<hal format="hidl"><name>' + PROVIDER + '</name><version>2.0</version></hal></manifest>'))
                elif failure == 'overlay':
                    (system / 'product/vendor_overlay/34/etc/audio_policy_configuration_sec.xml').write_bytes(b'unreviewed active overlay')
                before = self.snapshot(vendor)
                system_before = self.snapshot(system)
                with self.assertRaises((RuntimeError, ValueError)):
                    module.configure(checkout, system, vendor)
                self.assertEqual(self.snapshot(vendor), before)
                self.assertEqual(self.snapshot(system), system_before)


if __name__ == '__main__':
    unittest.main()
