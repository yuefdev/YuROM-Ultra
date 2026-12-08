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
from s10_models import digest

ROOT = Path(__file__).resolve().parents[2]
REFERENCE = ROOT / 'out/candidates/yurom-sm-g973f-v35-forum-r1'
PACKAGES = ('com.sec.android.app.samsungapps', 'com.sec.android.app.clockpackage',
            'com.sec.android.gallery3d', 'com.sec.android.daemonapp',
            'com.samsung.android.lool', 'com.samsung.android.app.interpreter',
            'com.samsung.android.calendar', 'com.sec.android.app.popupcalculator',
            'com.samsung.android.videolist', 'com.samsung.android.goodlock', 'com.samsung.android.video',
            'com.samsung.android.themestore')


class SamsungAppsTests(unittest.TestCase):
    def fixture(self, temporary):
        self.assertIsNotNone(importlib.util.find_spec('s10_samsung_apps'),
                             'The candidate pipeline must restore the verified Samsung applications')
        module = importlib.import_module('s10_samsung_apps')
        root = Path(temporary)
        system, vendor = root / 'system', root / 'vendor'
        for name in ('build.prop', 'framework/framework-res.apk', 'framework/com.samsung.device.jar',
                     'priv-app/SamsungCalendarProvider/SamsungCalendarProvider.apk',
                     'priv-app/ThemeCenter/ThemeCenter.apk',
                     'lib64/libagifencoder.quram.so', 'etc/public.libraries-quram.txt',
                     'etc/sysconfig/allowed-system-preload-apps.xml',
                     'etc/permissions/com.samsung.device.xml',
                     'etc/permissions/privapp-permissions-com.sec.android.app.samsungapps.xml',
                     'etc/permissions/privapp-permissions-com.sec.android.gallery3d.xml',
                      'etc/permissions/privapp-permissions-com.samsung.android.lool.xml',
                       'etc/permissions/privapp-permissions-com.samsung.android.video.xml',
                       'etc/permissions/privapp-permissions-com.samsung.android.themestore.xml'):
            path = system / name
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(REFERENCE / 'tree/system' / name, path)
        for name in ('build.prop', 'etc/public.libraries.txt', 'lib64/egl/libGLES_mali.so'):
            path = vendor / name
            path.parent.mkdir(parents=True, exist_ok=True)
            os.link(REFERENCE / 'vendor' / name, path)
        (vendor / 'lib64/libOpenCL.so').symlink_to('/vendor/lib64/egl/libGLES_mali.so')
        return module, system, vendor

    def test_real_signed_apks_are_staged_once_with_valid_preload_entries(self):
        with tempfile.TemporaryDirectory() as temporary:
            module, system, vendor = self.fixture(temporary)
            existing = (system / 'etc/sysconfig/allowed-system-preload-apps.xml').read_bytes()
            parent_allowlist = Path(temporary) / 'parent-preloads.xml'
            os.link(system / 'etc/sysconfig/allowed-system-preload-apps.xml', parent_allowlist)
            result = module.configure(ROOT, system, vendor)
            self.assertEqual(parent_allowlist.read_bytes(), existing)
            self.assertEqual({app['package'] for app in result['apps']}, set(PACKAGES))
            self.assertFalse(result['device_apps_tested'])
            for app in result['apps']:
                target = system / app['path']
                self.assertEqual(digest(target), app['sha256'])
                self.assertEqual(target.stat().st_mode & 0o777, 0o644)
                self.assertEqual(os.getxattr(target, 'security.selinux'), b'u:object_r:system_file:s0\0')
            original = ET.fromstring(existing)
            actual = ET.parse(system / 'etc/sysconfig/allowed-system-preload-apps.xml').getroot()
            for node in original:
                self.assertTrue(any(other.tag == node.tag and other.attrib == node.attrib for other in actual))
            for package in PACKAGES:
                self.assertEqual(len([node for node in actual if node.tag == 'allowed-system-preload' and node.get('package') == package]), 1)
            after = (system / 'etc/sysconfig/allowed-system-preload-apps.xml').read_bytes()
            module.configure(ROOT, system, vendor)
            self.assertEqual((system / 'etc/sysconfig/allowed-system-preload-apps.xml').read_bytes(), after)

    def test_video_player_requires_existing_privileged_permission_contract(self):
        with tempfile.TemporaryDirectory() as temporary:
            module, system, vendor = self.fixture(temporary)
            (system / 'etc/permissions/privapp-permissions-com.samsung.android.video.xml').unlink()
            before = (system / 'etc/sysconfig/allowed-system-preload-apps.xml').read_bytes()
            with self.assertRaises(RuntimeError):
                module.configure(ROOT, system, vendor)
            self.assertFalse((system / 'priv-app/SamsungVideoPlayer').exists())
            self.assertEqual((system / 'etc/sysconfig/allowed-system-preload-apps.xml').read_bytes(), before)

    def test_themes_require_the_existing_modify_theme_permission_before_any_apk_write(self):
        for failure in ('permission', 'center'):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as temporary:
                module, system, vendor = self.fixture(temporary)
                if failure == 'permission':
                    path = system / 'etc/permissions/privapp-permissions-com.samsung.android.themestore.xml'
                    text = path.read_text()
                    self.assertIn('com.samsung.android.permission.MODIFY_THEME', text)
                    path.write_text(text.replace('com.samsung.android.permission.MODIFY_THEME', 'wrong.permission'))
                else:
                    (system / 'priv-app/ThemeCenter/ThemeCenter.apk').unlink()
                before = (system / 'etc/sysconfig/allowed-system-preload-apps.xml').read_bytes()
                with self.assertRaises(RuntimeError):
                    module.configure(ROOT, system, vendor)
                self.assertFalse((system / 'priv-app/ThemeStore').exists())
                self.assertFalse((system / 'priv-app/SamsungGallery').exists())
                self.assertEqual((system / 'etc/sysconfig/allowed-system-preload-apps.xml').read_bytes(), before)

    def test_missing_native_dependency_rejects_before_app_writes(self):
        with tempfile.TemporaryDirectory() as temporary:
            module, system, vendor = self.fixture(temporary)
            (vendor / 'lib64/egl/libGLES_mali.so').unlink()
            before = (system / 'etc/sysconfig/allowed-system-preload-apps.xml').read_bytes()
            with self.assertRaises(RuntimeError):
                module.configure(ROOT, system, vendor)
            self.assertFalse(any(system.rglob('*/SamsungApps.apk')))
            self.assertFalse((system / 'priv-app/SamsungGallery').exists())
            self.assertEqual((system / 'etc/sysconfig/allowed-system-preload-apps.xml').read_bytes(), before)

    def test_changed_last_apk_rejects_before_app_writes(self):
        with tempfile.TemporaryDirectory() as temporary:
            module, system, vendor = self.fixture(temporary)
            checkout = Path(temporary) / 'checkout'
            for folder in ('samsung-apps-official-v1', 'samsung-firmware-apps-v1', 'samsung-apps-requested-v1',
                           's10-video-player-hwc1-v1', 'samsung-themes-official-v1'):
                source = ROOT / 'out/inputs' / folder
                shutil.copytree(source, checkout / 'out/inputs' / folder, copy_function=os.link)
            target = checkout / 'out/inputs/samsung-apps-requested-v1/com.samsung.android.goodlock.apk'
            target.unlink()
            target.write_bytes(b'changed APK')
            before = (system / 'etc/sysconfig/allowed-system-preload-apps.xml').read_bytes()
            with self.assertRaises(RuntimeError):
                module.configure(checkout, system, vendor)
            self.assertEqual({path.name for path in (system / 'priv-app').iterdir()}, {'SamsungCalendarProvider', 'ThemeCenter'})
            self.assertFalse((system / 'app').exists())
            self.assertEqual((system / 'etc/sysconfig/allowed-system-preload-apps.xml').read_bytes(), before)

    def test_photos_can_coexist_without_recreating_the_gallery_package_bridge(self):
        from prepare_s10_google_photos import integrate_google_photos
        with tempfile.TemporaryDirectory() as temporary:
            module, system, vendor = self.fixture(temporary)
            bridge = system / 'app/CameraGalleryBridge/CameraGalleryBridge.apk'
            bridge.parent.mkdir(parents=True)
            shutil.copy2(ROOT / 'out/host-tools/s10-gallery-bridge-v4/gallery-bridge.apk', bridge)
            result = module.configure(ROOT, system, vendor)
            self.assertEqual(result['removed_files'], ['app/CameraGalleryBridge/CameraGalleryBridge.apk'])
            self.assertFalse(bridge.exists())
            gallery_sha = digest(system / 'priv-app/SamsungGallery/SamsungGallery.apk')
            photos = integrate_google_photos(system, ROOT / 'out/inputs/google-photos-device-v3',
                                            ROOT / 'out/host-tools/s10-gallery-bridge-v4')
            self.assertIsNone(photos['gallery_adapter'])
            self.assertFalse(bridge.exists())
            self.assertTrue((system / 'app/GooglePhotos/base.apk').is_file())
            self.assertEqual(digest(system / 'priv-app/SamsungGallery/SamsungGallery.apk'), gallery_sha)


if __name__ == '__main__':
    unittest.main()
