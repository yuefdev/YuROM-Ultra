# SPDX-License-Identifier: GPL-3.0-or-later
import hashlib
import importlib.util
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))


class CameraIconTests(unittest.TestCase):
    @unittest.skipUnless((ROOT / 'out/host-tools/android-sdk-36/build-tools/android-16/aapt2').is_file()
                         and (ROOT / 'out/inputs/s10-camera-icon-reference-v2/SamsungCamera.apk').is_file()
                         and (ROOT / 'out/candidates/yurom-sm-g973f-v35-twrp/tree/system/priv-app/SamsungCamera/SamsungCamera.apk').is_file(),
                         'The compiled resource contract requires prepared Android tools and pinned Camera APKs')
    def test_compiled_icon_matches_actual_launcher_resource_and_all_configurations(self):
        module = self.module()
        camera = ROOT / 'out/candidates/yurom-sm-g973f-v35-twrp/tree/system/priv-app/SamsungCamera/SamsungCamera.apk'
        self.assertEqual(hashlib.sha256(camera.read_bytes()).hexdigest(),
                         '4a85de6ffa555da48c95ae1cbf262897f11aa72c058a32b41fd3f4955e0ad42a')
        aapt = ROOT / 'out/host-tools/android-sdk-36/build-tools/android-16/aapt2'
        def dump(*args):
            return subprocess.run([str(aapt), 'dump', *map(str, args)], check=True, capture_output=True, text=True).stdout
        manifest = dump('xmltree', camera, '--file', 'AndroidManifest.xml')
        icon = re.search(r':icon\([^)]*\)=@(0x[0-9a-f]+)', manifest).group(1)
        def resource_blocks(apk):
            blocks = {}
            current = None
            for line in dump('resources', apk).splitlines():
                match = re.fullmatch(r'\s*resource (0x[0-9a-f]+) (\S+)', line)
                if match:
                    current = (match.group(1), match.group(2))
                    blocks[current] = set()
                elif current and (config := re.match(r'\s+\(([^)]*)\) \(file\)', line)):
                    blocks[current].add(config.group(1))
            return blocks
        original = resource_blocks(camera)
        resource = next(key for key in original if key[0] == icon)
        overlay = resource_blocks(module.build(ROOT))
        matches = [key for key in overlay if key[1] == resource[1]]
        self.assertEqual(len(matches), 1, 'The overlay must override the actual Camera manifest icon')
        self.assertLessEqual(original[resource], overlay[matches[0]],
                             'Every original day/night density needs an overlay, without AAPT deduplication')

    def module(self):
        spec = importlib.util.find_spec('s10_camera_icon')
        self.assertIsNotNone(spec, 'The new camera icon must have a resource-only integration')
        return importlib.import_module('s10_camera_icon')

    def fixture(self, root):
        system = root / 'system'
        camera = system / 'priv-app/SamsungCamera/SamsungCamera.apk'
        camera.parent.mkdir(parents=True)
        camera.write_bytes(b'Unchanged OEM camera package')
        overlay = system / 'system_ext/overlay'
        (overlay / 'config').mkdir(parents=True)
        reference = overlay / 'S10SettingsSignature.apk'
        reference.write_bytes(b'Existing overlay')
        os.setxattr(reference, 'security.selinux', b'u:object_r:system_file:s0')
        config = overlay / 'config/config.xml'
        config.write_text('<config>\n    <overlay package="existing.overlay" enabled="true"/>\n</config>\n')
        allowlist = system / 'etc/sysconfig/allowed-system-preload-apps.xml'
        allowlist.parent.mkdir(parents=True)
        allowlist.write_text('<config>\n    <allowed-system-preload package="existing.app"/>\n</config>\n')
        built = root / 'S10CameraIcon.apk'
        built.write_bytes(b'Code-free overlay fixture')
        return system, camera, config, allowlist, built

    def test_stages_icon_preserving_oem_apk_and_existing_overlay_entries(self):
        module = self.module()
        with tempfile.TemporaryDirectory() as temporary:
            system, camera, config, allowlist, built = self.fixture(Path(temporary))
            before = camera.read_bytes()
            with patch.object(module, 'build', return_value=built):
                metadata = module.configure(ROOT, system, hashlib.sha256(before).hexdigest())
            self.assertEqual(camera.read_bytes(), before)
            self.assertEqual((system / metadata['path']).read_bytes(), built.read_bytes())
            self.assertEqual([node.get('package') for node in ET.parse(config).getroot()],
                             ['existing.overlay', 'com.artisanrom.s10.camera.icon'])
            self.assertEqual([node.get('package') for node in ET.parse(allowlist).getroot()],
                             ['existing.app', 'com.artisanrom.s10.camera.icon'])
            self.assertTrue(metadata['camera_apk_unchanged'])
            self.assertFalse(metadata['device_icon_display_tested'])

    def test_modified_camera_or_ambiguous_overlay_config_rejects_before_writing(self):
        module = self.module()
        for changed_camera in (True, False):
            with self.subTest(changed_camera=changed_camera), tempfile.TemporaryDirectory() as temporary:
                system, camera, config, allowlist, built = self.fixture(Path(temporary))
                expected = hashlib.sha256(camera.read_bytes()).hexdigest()
                if changed_camera:
                    camera.write_bytes(b'Unknown camera package')
                else:
                    config.write_text('<config></config>\n</config>\n')
                before = (config.read_bytes(), allowlist.read_bytes())
                with self.assertRaises((RuntimeError, ET.ParseError)):
                    module.configure(ROOT, system, expected)
                self.assertEqual((config.read_bytes(), allowlist.read_bytes()), before)
                self.assertFalse((system / 'system_ext/overlay/S10CameraIcon.apk').exists())


if __name__ == '__main__':
    unittest.main()
