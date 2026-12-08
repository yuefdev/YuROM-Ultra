from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import s10_pif_runtime as fix

class PifRuntimeTests(unittest.TestCase):
    def fixture(self):
        return '.class public final '+fix.OWNER+'\n'+''.join('.method private static '+sig+'\n    .registers 4\n    '+fix.OLD+'\n    return-void\n.end method\n' for sig in ('setVersionFieldInt(Ljava/lang/String;I)V','setVersionFieldString(Ljava/lang/String;Ljava/lang/String;)V','setPropValue(Ljava/lang/String;Ljava/lang/Object;)V'))
    def test_only_three_existing_setters_are_redirected(self):
        old=self.fixture();new,changed=fix.patch_hooks(old)
        self.assertTrue(changed)
        self.assertEqual(new.count(fix.NEW),3)
        self.assertEqual(fix.patch_hooks(new),(new,False))
        self.assertIn('if-ne v1, v5, :denied',new)
        self.assertIn('if-ne v5, v6, :denied',new)
        self.assertNotIn('SDK_INT"',new.replace('DEVICE_INITIAL_SDK_INT',''))
    def test_upgrades_known_version_only_writer(self):
        old=self.fixture().replace(fix.OLD,fix.NEW,2)+'\n'+fix.LEGACY_HELPER
        new,changed=fix.patch_hooks(old)
        self.assertTrue(changed)
        self.assertEqual(new.count(fix.NEW),3)
        self.assertEqual(fix.patch_hooks(new),(new,False))
    def test_rejects_partial_and_conflicting_patches(self):
        for bad in (self.fixture().replace(fix.OLD,fix.NEW,1),self.fixture().replace(fix.OLD,'return-void',1)):
            with self.assertRaises(ValueError):fix.patch_hooks(bad)

    def task_fixture(self):
        return (
            '.class public final '+fix.OWNER+'\n'
            '.method public static blacklist shouldBypassTaskPermission(Landroid/content/Context;)Z\n'
            '    .registers 5\n'
            '    const-string v0, "shouldBypassTaskPermission: gmsUid:"\n'
            '    invoke-static {}, Landroid/os/Binder;->getCallingUid()I\n'
            '    move-result v1\n'
            '    const/4 v2, 0x0\n\n'
            '    :try_start_7\n'
            '    invoke-virtual {p0}, Landroid/content/Context;->getPackageManager()Landroid/content/pm/PackageManager;\n\n'
            '    move-result-object p0\n\n'
            '    const-string v3, "com.google.android.gms"\n'
            '    invoke-virtual {p0, v3, v2}, Landroid/content/pm/PackageManager;->getApplicationInfo(Ljava/lang/String;I)Landroid/content/pm/ApplicationInfo;\n'
            '    :try_end_2d\n'
            '    .catch Ljava/lang/Exception; {:try_start_7 .. :try_end_2d} :catch_32\n'
            '    :cond_31\n'
            '    return v2\n\n'
            '    :catch_32\n'
            '    move-exception p0\n\n'
            '    const-string v0, "PlayIntegrityHooks"\n\n'
            '    const-string v1, "shouldBypassTaskPermission: unable to get gms uid"\n\n'
            '    invoke-static {v0, v1, p0}, Landroid/util/Log;->e(Ljava/lang/String;Ljava/lang/String;Ljava/lang/Throwable;)I\n\n'
            '    return v2\n'
            '.end method\n'
        )
    def test_patches_should_bypass_task_permission_and_is_idempotent(self):
        old=self.task_fixture()
        new,changed=fix.patch_task_permission(old)
        self.assertTrue(changed)
        self.assertEqual(fix.patch_task_permission(new),(new,False))
        self.assertIn('if-eqz p0, :cond_31',new)
        self.assertIn('const/16 v3, 0x2710',new)
        self.assertIn('if-lt v1, v3, :cond_31',new)
        self.assertNotIn('Landroid/util/Log;->e(',new)
        self.assertIn('PlayIntegrityHooks;->dlog(Ljava/lang/String;)V',new)
    def test_configure_r8_real_framework_jar_and_secsettings_when_staged(self):
        staged_fw=Path('/tmp/fw_pif_work/files/system/framework/framework.jar')
        staged_ss=Path('/tmp/fw_pif_work/files/system/priv-app/SecSettings/SecSettings.apk')
        if not staged_fw.is_file() or not staged_ss.is_file():
            self.skipTest('Staged R37 r7 framework.jar / SecSettings.apk not present')
        import json,shutil,subprocess,tempfile,zipfile
        checkout=Path(__file__).resolve().parents[2]
        sys.path.insert(0,str(checkout/'scripts'))
        from build_artisan_control import signing_block
        zipalign=checkout/'out/host-tools/android-sdk-36/build-tools/android-16/zipalign'
        with tempfile.TemporaryDirectory(prefix='pif-r8-real-') as td:
            sys_dir=Path(td)/'system'
            dst_fw=sys_dir/'framework/framework.jar'
            dst_ss=sys_dir/'priv-app/SecSettings/SecSettings.apk'
            dst_fw.parent.mkdir(parents=True,exist_ok=True)
            dst_ss.parent.mkdir(parents=True,exist_ok=True)
            shutil.copy2(staged_fw,dst_fw);dst_fw.chmod(0o644)
            shutil.copy2(staged_ss,dst_ss);dst_ss.chmod(0o644)
            orig_sig=signing_block(dst_ss.read_bytes())
            r1=fix.configure_r8(checkout,sys_dir)
            self.assertTrue(r1['framework_jar']['changed'])
            self.assertTrue(r1['sec_settings_apk']['changed'])
            self.assertFalse(r1['google_photos_spoofing'])
            self.assertFalse(r1['microg_blocked_in_hooks'])
            self.assertEqual(subprocess.run([str(zipalign),'-c','-p','4',str(dst_fw)],capture_output=True).returncode,0)
            self.assertEqual(subprocess.run([str(zipalign),'-c','-p','4',str(dst_ss)],capture_output=True).returncode,0)
            self.assertEqual(signing_block(dst_ss.read_bytes()),orig_sig)
            with zipfile.ZipFile(dst_ss) as zf:
                feats=json.loads(zf.read('assets/artisan/features.json'))
                pif=[x for x in feats if x['key']=='persist.sys.unica.pif']
                self.assertEqual(len(pif),1)
                self.assertEqual(pif[0]['namespace'],'sysprop')
                self.assertEqual(pif[0]['default'],'1')
                self.assertIn(b'android.os.SystemProperties',zf.read(r1['sec_settings_apk']['dex']))
            from build_artisan_control import dex_classes
            with zipfile.ZipFile(dst_fw) as zfw:
                fw_cls={c for n in zfw.namelist() if n.endswith('.dex') for c in dex_classes(zfw.read(n))}
                self.assertIn('Lio/mesalabs/unica/CscFeatureHooks;',fw_cls)
            r2=fix.configure_r8(checkout,sys_dir)
            self.assertFalse(r2['framework_jar']['changed'])
            self.assertFalse(r2['framework_jar']['csc_hooks_class_injected'])
            self.assertFalse(r2['sec_settings_apk']['changed'])

if __name__=='__main__':unittest.main()
