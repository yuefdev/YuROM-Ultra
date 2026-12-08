from pathlib import Path
import sys
import unittest
import xml.etree.ElementTree as ET
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import s10_addon_apps as fix


class AddonAppsTests(unittest.TestCase):
    def test_allowlist_is_narrow_and_idempotent(self):
        source='<config>\n    <allowed-system-preload package="existing.app"/>\n</config>\n'
        updated=fix.addon_allowlist(source)
        self.assertEqual(fix.addon_allowlist(updated),updated)
        self.assertEqual([item.get('package') for item in ET.fromstring(updated)],
                         ['existing.app',fix.V4A_PACKAGE,fix.HEALTH_PACKAGE])

    def test_reference_is_read_only(self):
        with self.assertRaisesRegex(ValueError,'read-only'):
            fix.configure(fix.ROOT,fix.ROOT/fix.READ_ONLY_REL/'tree/system',Path('/invalid'),Path('/invalid'))


if __name__=='__main__':unittest.main()
