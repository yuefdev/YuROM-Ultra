from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import s10_legacy_event_api as fix


class LegacyEventApiTests(unittest.TestCase):
    def fixture(self):
        return '.class public '+fix.OWNER+'\n'+''.join('.method public whitelist '+sig+'\n    .registers 8\n    return-void\n.end method\n' for sig in (fix.REGISTER,fix.UNREGISTER))

    def test_adds_real_delegates_without_changing_existing_methods(self):
        old=self.fixture()
        patched,changed=fix.patch_manager(old)
        self.assertTrue(changed)
        self.assertTrue(patched.startswith(old))
        self.assertIn('const/4 v0, 0x0',patched)
        self.assertIn('const/4 v1, 0x0',patched)
        self.assertIn('invoke-virtual {p0, p1, p2, v0, v1}, '+fix.OWNER+'->'+fix.REGISTER,patched)
        self.assertEqual(fix.patch_manager(patched),(patched,False))
        reformatted='\n'.join(line for line in patched.splitlines() if not line.startswith('#')).replace('    const/4','\n    const/4')+'\n'
        self.assertEqual(fix.patch_manager(reformatted),(reformatted,False))

    def test_missing_modern_api_and_partial_old_api_fail_closed(self):
        for bad in (self.fixture().replace(fix.REGISTER,'missing()V'),
                    self.fixture()+'\n.method public registerIntentFilter'+fix.ARGS+'\n.end method\n'):
            with self.assertRaises(ValueError):fix.patch_manager(bad)

    def test_reference_is_read_only(self):
        with self.assertRaisesRegex(ValueError,'read-only'):
            fix.configure(fix.ROOT,fix.ROOT/fix.READ_ONLY_REL/'tree/system')


if __name__=='__main__':unittest.main()
