#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit and candidate-copy integration tests for s10_security_applock."""
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import s10_security_applock as mod  # noqa: E402
from build_artisan_control import dex_classes, signing_block  # noqa: E402
from prepare_oneui9_s10_candidate import properties  # noqa: E402

CANDIDATES = (
    ROOT / "out/candidates/yurom-sm-g973f-v35-family-r31-pde1",
    ROOT / "out/candidates/yurom-sm-g973f-v35-camera16-enforcing-r32-pde",
)
TOOLS = ROOT / "out/host-tools/android-sdk-36/build-tools/android-16"
SECILC = (
    Path("/opt/selinux-tools/secilc/secilc")
    if Path("/opt/selinux-tools/secilc/secilc").is_file()
    else Path("/usr/bin/secilc")
)
SWARM_TMP = Path("/tmp/swarm_fwsec")

TESTED_COPY_RELPATHS = (
    "build.prop",
    "product/etc/build.prop",
    "etc/floating_feature.xml",
    "etc/public.libraries-wsm.samsung.txt",
    "etc/sysconfig/allowed-system-preload-apps.xml",
    "etc/permissions/privapp-permissions-com.sec.android.app.shealth.xml",
    "etc/selinux",
    "system_ext/etc/selinux",
    "product/etc/selinux",
    "framework/framework.jar",
    "framework/framework-res.apk",
    "framework/knoxsdk.jar",
    "framework/samsungkeystoreutils.jar",
    "framework/services.jar",
    "framework/oat/arm64/samsungkeystoreutils.odex",
    "framework/oat/arm64/samsungkeystoreutils.vdex",
    "priv-app/KmxService",
    "priv-app/SecSettings",
    "lib64/libhal.wsm.samsung.so",
    "lib64/vendor.samsung.hardware.security.wsm.service-V1-ndk.so",
)


def _copy_candidate_to_tmp(candidate_root, temp_parent):
    sys_src = candidate_root / "tree/system"
    vnd_src = candidate_root / "vendor"
    sys_dst = temp_parent / "system"
    vnd_dst = temp_parent / "vendor"
    for rel in TESTED_COPY_RELPATHS:
        sp = sys_src / rel
        dp = sys_dst / rel
        if sp.is_dir():
            shutil.copytree(sp, dp, symlinks=True)
        elif sp.is_file():
            dp.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(sp, dp)
    for rel in ("build.prop", "etc/selinux"):
        sp = vnd_src / rel
        dp = vnd_dst / rel
        if sp.is_dir():
            shutil.copytree(sp, dp, symlinks=True)
        elif sp.is_file():
            dp.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(sp, dp)
    return sys_dst, vnd_dst


def _resolve_property_context(lines, prop_name):
    rules = [ln.split() for ln in lines if ln.strip() and not ln.lstrip().startswith("#")]
    exact = [r for r in rules if r[0] == prop_name and r[2:3] == ["exact"]]
    if exact:
        return exact[-1][1]
    prefixes = [r for r in rules if r[2:3] != ["exact"] and prop_name.startswith(r[0])]
    return max(prefixes, key=lambda r: len(r[0]))[1] if prefixes else "u:object_r:default_prop:s0"


class UnicaSmaliExtractionTests(unittest.TestCase):
    def test_extracts_all_21_classes_and_updates_knox_api_level(self):
        classes = mod.extract_unica_smali(ROOT)
        self.assertEqual(len(classes), 21)
        self.assertIn("io/mesalabs/unica/PlayIntegrityHooks.smali", classes)
        self.assertIn("io/mesalabs/unica/KeyboxImitationHooks.smali", classes)
        self.assertIn("io/mesalabs/unica/KnoxPatchHooks.smali", classes)
        knox = classes["io/mesalabs/unica/KnoxPatchHooks.smali"]
        self.assertIn('const-string v0, "41"', knox)
        self.assertNotIn('const-string v0, "39"', knox)
        pih = classes["io/mesalabs/unica/PlayIntegrityHooks.smali"]
        self.assertIn('"persist.sys.unica.pif"', pih)
        self.assertIn("const/4 v1, 0x1", pih)
        kpm = classes["io/mesalabs/unica/KeyProviderManager.smali"]
        self.assertIn('"persist.sys.unica.keybox"', kpm)
        self.assertIn("const/4 v1, 0x0", kpm)


class SmaliPatcherTests(unittest.TestCase):
    def test_instrumentation_preserves_artisan_control_wrapper_and_is_idempotent(self):
        sample = """.class public Landroid/app/Instrumentation;
.method public static whitelist acOriginal$newApplication(Ljava/lang/Class;Landroid/content/Context;)Landroid/app/Application;
    .registers 2
    return-object p0
.end method
.method public static whitelist newApplication(Ljava/lang/Class;Landroid/content/Context;)Landroid/app/Application;
    .registers 8
    invoke-static/range {p0 .. p1}, Landroid/app/Instrumentation;->acOriginal$newApplication(Ljava/lang/Class;Landroid/content/Context;)Landroid/app/Application;
    move-result-object v0
    invoke-static {p1}, Lcom/artisanrom/control/FrameworkHooks;->application(Landroid/content/Context;)V
    return-object v0
.end method
.method public whitelist newApplication(Ljava/lang/ClassLoader;Ljava/lang/String;Landroid/content/Context;)Landroid/app/Application;
    .registers 10
    invoke-virtual/range {p0 .. p3}, Landroid/app/Instrumentation;->acOriginal$newApplication(Ljava/lang/ClassLoader;Ljava/lang/String;Landroid/content/Context;)Landroid/app/Application;
    move-result-object v0
    invoke-static {p3}, Lcom/artisanrom/control/FrameworkHooks;->application(Landroid/content/Context;)V
    return-object v0
.end method
"""
        patched, changed = mod.patch_instrumentation_smali(sample)
        self.assertTrue(changed)
        self.assertIn("PlayIntegrityHooks;->setProps(Landroid/content/Context;)V", patched)
        self.assertIn("KnoxPatchHooks;->init(Landroid/content/Context;)V", patched)
        self.assertIn("invoke-static {p1}, Lcom/artisanrom/control/FrameworkHooks;->application", patched)
        self.assertIn("invoke-static {p3}, Lcom/artisanrom/control/FrameworkHooks;->application", patched)
        # Ensure acOriginal$newApplication was left untouched
        orig_block = patched.split(".end method")[0]
        self.assertNotIn("PlayIntegrityHooks", orig_block)
        patched2, changed2 = mod.patch_instrumentation_smali(patched)
        self.assertFalse(changed2)
        self.assertEqual(patched, patched2)

    def test_corerune_handles_line_directives_and_v2_register_idempotently(self):
        sample = """.method static constructor <clinit>()V
    .registers 12
    const-string v9, "com.samsung.android.sm_cn"

    invoke-virtual {v2, v9}, Ljava/lang/String;->equals(Ljava/lang/Object;)Z

    move-result v2

    sput-boolean v2, Lcom/samsung/android/rune/CoreRune;->FW_SUPPORT_APPLOCK:Z

    .line 1914
    sput-boolean v2, Lcom/samsung/android/rune/CoreRune;->FW_APPLOCK:Z
    return-void
.end method
"""
        patched, changed = mod.patch_corerune_smali(sample)
        self.assertTrue(changed)
        self.assertIn("move-result v2\n\n    const/4 v2, 0x1\n", patched)
        patched2, changed2 = mod.patch_corerune_smali(patched)
        self.assertFalse(changed2)
        self.assertEqual(patched, patched2)
        with self.assertRaisesRegex(RuntimeError, "CoreRune AppLock block"):
            mod.patch_corerune_smali(".method static constructor <clinit>()V\n.end method\n")

    def test_system_properties_and_keystore2_register_bumps(self):
        sp = """.method public static whitelist get(Ljava/lang/String;)Ljava/lang/String;
    .registers 1
    .annotation runtime Landroid/annotation/SystemApi;
    .end annotation

    invoke-static {p0}, Landroid/os/SystemProperties;->native_get(Ljava/lang/String;)Ljava/lang/String;
    move-result-object p0
    return-object p0
.end method
.method public static whitelist get(Ljava/lang/String;Ljava/lang/String;)Ljava/lang/String;
    .registers 2
    invoke-static {p0, p1}, Landroid/os/SystemProperties;->native_get(Ljava/lang/String;Ljava/lang/String;)Ljava/lang/String;
    move-result-object p0
    return-object p0
.end method
"""
        patched_sp, changed = mod.patch_system_properties_smali(sp)
        self.assertTrue(changed)
        self.assertIn(".registers 2", patched_sp)
        self.assertIn(".registers 3", patched_sp)
        self.assertEqual(patched_sp.count("KnoxPatchHooks;->onSystemPropertiesGet"), 2)
        self.assertEqual(mod.patch_system_properties_smali(patched_sp), (patched_sp, False))

        ks2 = """.method static synthetic blacklist lambda$getSecurityLevel$6(ILandroid/system/keystore2/IKeystoreService;)Landroid/security/KeyStoreSecurityLevel;
    .registers 3
    new-instance v0, Landroid/security/KeyStoreSecurityLevel;

    invoke-interface {p1, p0}, Landroid/system/keystore2/IKeystoreService;->getSecurityLevel(I)Landroid/system/keystore2/IKeystoreSecurityLevel;

    move-result-object p0

    invoke-direct {v0, p0}, Landroid/security/KeyStoreSecurityLevel;-><init>(Landroid/system/keystore2/IKeystoreSecurityLevel;)V

    return-object v0
.end method
"""
        patched_ks2, changed = mod.patch_keystore2_smali(ks2)
        self.assertTrue(changed)
        self.assertIn(".registers 4", patched_ks2)
        self.assertIn("move-result-object v1", patched_ks2)
        self.assertIn("invoke-static {v1, p0}, Lio/mesalabs/unica/KeyboxImitationHooks;->setSecurityLevel", patched_ks2)
        self.assertEqual(mod.patch_keystore2_smali(patched_ks2), (patched_ks2, False))

    def test_applock_controller_and_edm_utils_api_check(self):
        ctrl = """.method public getAvailabilityStatus()I
    .registers 1
    sget-boolean p0, Lcom/samsung/android/settings/Rune;->SUPPORT_SMARTMANAGER_CN:Z
    if-eqz p0, :cond_e
    invoke-static {}, Landroid/os/UserHandle;->myUserId()I
    move-result p0
    if-nez p0, :cond_e
    const/4 p0, 0x0
    return p0
    :cond_e
    const/4 p0, 0x3
    return p0
.end method
"""
        patched, changed = mod.patch_applock_controller_smali(ctrl)
        self.assertTrue(changed)
        self.assertNotIn("SUPPORT_SMARTMANAGER_CN", patched)
        self.assertIn("UserHandle;->myUserId()I", patched)
        self.assertEqual(mod.patch_applock_controller_smali(patched), (patched, False))

        with self.assertRaisesRegex(RuntimeError, "API level 41"):
            mod.patch_edm_utils_verify('.method public static greylist getAPILevelForInternal()I\n    const-string v0, "39"\n    return v0\n.end method\n')


class PropertyContextAndKsuTests(unittest.TestCase):
    def test_exported_property_contexts_specificity(self):
        if not CANDIDATES[0].is_dir():
            self.skipTest("requires r31 candidate fixture")
        SWARM_TMP.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=SWARM_TMP) as tmp:
            system = Path(tmp)
            pc_dst = system / "etc/selinux/plat_property_contexts"
            pc_dst.parent.mkdir(parents=True)
            shutil.copy2(CANDIDATES[0] / "tree/system/etc/selinux/plat_property_contexts", pc_dst)
            mod._update_property_contexts(system)
            lines = pc_dst.read_text(encoding="utf-8").splitlines()
            for key, _spec in mod.EXPORTED_PROPERTY_CONTEXTS:
                self.assertEqual(
                    _resolve_property_context(lines, key),
                    "u:object_r:exported_system_prop:s0",
                    f"{key} must be readable by gmscore_app/appdomain",
                )
            self.assertEqual(
                _resolve_property_context(lines, "persist.sys.unreviewed_prop"),
                "u:object_r:system_prop:s0",
            )

    def test_ksu_release_guard_rejects_debuggable_or_su(self):
        with tempfile.TemporaryDirectory() as tmp:
            system = Path(tmp)
            (system / "build.prop").write_text(
                "ro.build.type=user\nro.build.tags=release-keys\nro.secure=1\nro.debuggable=1\n"
            )
            with self.assertRaisesRegex(RuntimeError, "ro.debuggable"):
                mod._verify_ksu_release_baseline(system)
            (system / "build.prop").write_text(
                "ro.build.type=user\nro.build.tags=release-keys\nro.secure=1\nro.debuggable=0\n"
            )
            (system / "xbin").mkdir()
            (system / "xbin/su").write_text("bad")
            with self.assertRaisesRegex(RuntimeError, "Unexpected su binary"):
                mod._verify_ksu_release_baseline(system)

    def test_update_build_prop_sets_pif_security_patch(self):
        with tempfile.TemporaryDirectory() as tmp:
            system = Path(tmp)
            prop = system / "build.prop"
            prop.write_text("ro.build.version.sdk=37\npersist.sys.unica.pif=false\n", encoding="utf-8")
            first_sha = mod._update_build_prop(system)
            second_sha = mod._update_build_prop(system)
            self.assertEqual(first_sha, second_sha)
            props = properties(prop)
            self.assertEqual(props["persist.sys.unica.pif"], ["true"])
            self.assertEqual(props["persist.sys.pif.security_patch"], ["2026-08-05"])
            self.assertEqual(props["persist.sys.pif.first_api_level"], ["32"])


class HealthModelGatingTests(unittest.TestCase):
    def test_sm_g970f_omits_hrm_and_spo2_features_while_installing_health_service(self):
        if not CANDIDATES[0].is_dir():
            self.skipTest("requires r31 candidate fixture")
        SWARM_TMP.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=SWARM_TMP) as tmp:
            system = Path(tmp) / "system"
            perm_src = CANDIDATES[0] / "tree/system/etc/permissions/privapp-permissions-com.sec.android.app.shealth.xml"
            perm_dst = system / "etc/permissions/privapp-permissions-com.sec.android.app.shealth.xml"
            perm_dst.parent.mkdir(parents=True)
            shutil.copy2(perm_src, perm_dst)
            allowlist = system / "etc/sysconfig/allowed-system-preload-apps.xml"
            allowlist.parent.mkdir(parents=True)
            shutil.copy2(CANDIDATES[0] / "tree/system/etc/sysconfig/allowed-system-preload-apps.xml", allowlist)

            # Seed stale inherited HRM assets (simulating an SM-G970F tree copied from G973F/G975F)
            # and verify SM-G970F actively removes them while installing genuine 32-bit/64-bit Health libs.
            for rel, _sha, _mode in mod.HRM_FEATURE_FILES:
                stale = system / rel
                stale.parent.mkdir(parents=True, exist_ok=True)
                stale.write_bytes(b"stale-inherited-hrm")

            installed_g970 = mod._install_health_assets(ROOT, system, "SM-G970F")
            self.assertIn("priv-app/HealthServicePAR/HealthServicePAR.apk", installed_g970)
            self.assertIn("etc/permissions/privapp-permissions-com.sec.android.service.health.xml", installed_g970)
            self.assertEqual(installed_g970[mod.HEALTH_ARM32_LIB_REL], mod.HEALTH_ARM32_LIB_SHA256)
            arm32 = (system / mod.HEALTH_ARM32_LIB_REL).read_bytes()
            self.assertEqual(arm32[:6], b"\x7fELF\x01\x01")
            self.assertEqual(struct.unpack_from("<H", arm32, 18)[0], 40)
            arm64 = (system / "priv-app/HealthServicePAR/lib/arm64/libPlatformStrings.so").read_bytes()
            self.assertEqual(arm64[:6], b"\x7fELF\x02\x01")
            self.assertEqual(struct.unpack_from("<H", arm64, 18)[0], 183)
            for rel, _sha, _mode in mod.HRM_FEATURE_FILES:
                self.assertFalse((system / rel).exists(), f"SM-G970F must remove inherited {rel}")

            installed_g973 = mod._install_health_assets(ROOT, system, "SM-G973F")
            self.assertIn("etc/permissions/android.hardware.sensor.heartrate.xml", installed_g973)
            self.assertIn("etc/permissions/com.sec.feature.spo2.xml", installed_g973)
            self.assertIn("lib64/libhr.so", installed_g973)
            libhr = (system / "lib64/libhr.so").read_bytes()
            self.assertEqual(libhr[:6], b"\x7fELF\x02\x01")
            self.assertEqual(struct.unpack_from("<H", libhr, 18)[0], 183)
            entries = ET.fromstring(allowlist.read_text()).findall("allowed-system-preload")
            self.assertEqual(sum(item.get("package") == mod.HEALTH_SERVICE_PACKAGE for item in entries), 1)

            # Re-running SM-G970F after G973F strips all three HRM files cleanly; symlinks fail closed.
            mod._install_health_assets(ROOT, system, "SM-G970F")
            for rel, _sha, _mode in mod.HRM_FEATURE_FILES:
                self.assertFalse((system / rel).exists())
            (system / "lib64/libhr.so").symlink_to("/etc/hosts")
            with self.assertRaisesRegex(RuntimeError, "symlink"):
                mod._install_health_assets(ROOT, system, "SM-G970F")


class CandidateEndToEndTests(unittest.TestCase):
    def _inspect_smali(self, archive_path, dex_name, smali_rel):
        with tempfile.TemporaryDirectory() as tmp:
            dex_file = Path(tmp) / dex_name
            out_dir = Path(tmp) / "out"
            with zipfile.ZipFile(archive_path) as zf:
                dex_file.write_bytes(zf.read(dex_name))
            subprocess.run(["/usr/bin/baksmali", "d", "-o", str(out_dir), str(dex_file)], check=True)
            return (out_dir / smali_rel).read_text(encoding="utf-8")

    def _inspect_method(self, smali_text, method_sig):
        match = re.search(
            r"^\.method [^\n]*? " + re.escape(method_sig) + r"\n.*?^\.end method",
            smali_text,
            re.M | re.S,
        )
        self.assertIsNotNone(match, f"Missing method {method_sig}")
        return match.group(0)

    def test_refuses_corrupt_archive_before_mutating_tree(self):
        if not CANDIDATES[0].is_dir():
            self.skipTest("missing r31 g973f fixture")
        SWARM_TMP.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=SWARM_TMP, prefix="test_corrupt_preflight_") as tmp:
            sys_d, vnd_d = _copy_candidate_to_tmp(CANDIDATES[0], Path(tmp))
            apk_copy = sys_d / "priv-app/SecSettings/SecSettings.apk"
            with zipfile.ZipFile(apk_copy) as zf:
                payload_offset = zf.getinfo("resources.arsc").header_offset + 128
            corrupted = bytearray(apk_copy.read_bytes())
            corrupted[payload_offset] ^= 0xFF
            apk_copy.write_bytes(corrupted)

            fw_sha = mod.digest(sys_d / "framework/framework.jar")
            bp_sha = mod.digest(sys_d / "build.prop")
            with self.assertRaisesRegex(RuntimeError, r"Corrupt input archive.*SecSettings\.apk"):
                mod.configure(ROOT, sys_d, vnd_d)
            self.assertEqual(mod.digest(sys_d / "framework/framework.jar"), fw_sha)
            self.assertEqual(mod.digest(sys_d / "build.prop"), bp_sha)

    def test_end_to_end_on_r31_and_r32_copies(self):
        SWARM_TMP.mkdir(parents=True, exist_ok=True)
        for cand in CANDIDATES:
            if not cand.is_dir():
                self.skipTest(f"missing baseline candidate: {cand.name}")
            with self.subTest(candidate=cand.name), tempfile.TemporaryDirectory(dir=SWARM_TMP, prefix=f"test_{cand.name}_") as tmp:
                tmp_path = Path(tmp)
                sys_d, vnd_d = _copy_candidate_to_tmp(cand, tmp_path)

                services_sha_before = mod.digest(sys_d / "framework/services.jar")
                settings_block_before = signing_block((sys_d / "priv-app/SecSettings/SecSettings.apk").read_bytes())
                kmx_block_before = signing_block((sys_d / "priv-app/KmxService/KmxService.apk").read_bytes())

                first = mod.configure(ROOT, sys_d, vnd_d)
                second = mod.configure(ROOT, sys_d, vnd_d)
                self.assertEqual(
                    {k: v for k, v in first.items() if k != "removed_files"},
                    {k: v for k, v in second.items() if k != "removed_files"},
                )
                self.assertGreater(len(first["removed_files"]), 0)
                self.assertEqual(second["removed_files"], [])
                self.assertFalse(first["services_jar_modified"])
                self.assertFalse(first["policy_allow_rules_added"])
                self.assertEqual(properties(sys_d / "product/etc/build.prop")["remote_provisioning.tee.rkp_only"], ["false"])
                self.assertEqual(mod.digest(sys_d / "framework/services.jar"), services_sha_before)

                # Zipalign + OEM certificate preservation + apksigner on new APKs
                for rel in (
                    "framework/framework.jar",
                    "framework/knoxsdk.jar",
                    "framework/samsungkeystoreutils.jar",
                    "priv-app/KmxService/KmxService.apk",
                    "priv-app/SecSettings/SecSettings.apk",
                    "priv-app/SAppLock/SAppLock.apk",
                    "priv-app/HealthServicePAR/HealthServicePAR.apk",
                ):
                    subprocess.run([str(TOOLS / "zipalign"), "-c", "4", str(sys_d / rel)], check=True)

                self.assertEqual(signing_block((sys_d / "priv-app/SecSettings/SecSettings.apk").read_bytes()), settings_block_before)
                self.assertEqual(signing_block((sys_d / "priv-app/KmxService/KmxService.apk").read_bytes()), kmx_block_before)
                for unmodified_apk in ("priv-app/SAppLock/SAppLock.apk", "priv-app/HealthServicePAR/HealthServicePAR.apk"):
                    sig_out = subprocess.run(
                        ["java", "-jar", str(TOOLS / "lib/apksigner.jar"), "verify", "--print-certs", str(sys_d / unmodified_apk)],
                        check=True, capture_output=True, text=True,
                    ).stdout
                    signers = re.findall(r"(?m)^Signer #\d+ certificate SHA-256 digest: ([0-9a-f]+)$", sig_out)
                    self.assertEqual(signers, [mod.PLATFORM_SIGNER])

                # Preserve SELinux labels and root ownership on modified/installed targets
                for sys_file in (
                    "framework/framework.jar",
                    "priv-app/SecSettings/SecSettings.apk",
                    "priv-app/SAppLock/SAppLock.apk",
                    mod.APPLOCK_PERMISSION_PATH,
                    "priv-app/HealthServicePAR/HealthServicePAR.apk",
                    "priv-app/HealthServicePAR/lib/arm64/libPlatformStrings.so",
                    "etc/permissions/privapp-permissions-com.sec.android.service.health.xml",
                ):
                    target = sys_d / sys_file
                    self.assertEqual(os.getxattr(target, "security.selinux"), b"u:object_r:system_file:s0\x00")
                    self.assertEqual((target.stat().st_uid, target.stat().st_gid), (0, 0))
                self.assertEqual(
                    os.getxattr(sys_d / "etc/selinux/plat_property_contexts", "security.selinux"),
                    b"u:object_r:property_contexts_file:s0\x00",
                )

                # Verify DEX class inventory & UN1CA classes10.dex
                with zipfile.ZipFile(sys_d / "framework/framework.jar") as zf:
                    c10 = set(dex_classes(zf.read("classes10.dex")))
                    self.assertEqual(len(c10), 21)
                    self.assertIn("Lio/mesalabs/unica/PlayIntegrityHooks;", c10)
                    self.assertIn("Lio/mesalabs/unica/KeyboxImitationHooks;", c10)
                    self.assertIn("Lio/mesalabs/unica/KnoxPatchHooks;", c10)

                # Spot-check patched bytecode in target archives
                corerune = self._inspect_smali(sys_d / "framework/framework.jar", "classes6.dex", "com/samsung/android/rune/CoreRune.smali")
                self.assertIn("const/4 v2, 0x1", corerune)
                inst = self._inspect_smali(sys_d / "framework/framework.jar", "classes.dex", "android/app/Instrumentation.smali")
                self.assertIn("PlayIntegrityHooks;->setProps", inst)
                self.assertIn("KnoxPatchHooks;->init", inst)
                aksp = self._inspect_smali(sys_d / "framework/framework.jar", "classes2.dex", "android/security/keystore2/AndroidKeyStoreSpi.smali")
                self.assertIn("PlayIntegrityHooks;->onEngineGetCertificateChain()V", self._inspect_method(aksp, "engineGetCertificateChain(Ljava/lang/String;)[Ljava/security/cert/Certificate;"))
                kmu = self._inspect_smali(sys_d / "framework/framework.jar", "classes2.dex", "android/security/keystore2/KeymasterUtils.smali")
                self.assertIn("persist.sys.unica.keybox", self._inspect_method(kmu, "isKeyMintDevice(I)Z"))
                sp = self._inspect_smali(sys_d / "framework/framework.jar", "classes3.dex", "android/os/SystemProperties.smali")
                self.assertIn("KnoxPatchHooks;->onSystemPropertiesGet", self._inspect_method(sp, "get(Ljava/lang/String;)Ljava/lang/String;"))
                ks2 = self._inspect_smali(sys_d / "framework/framework.jar", "classes3.dex", "android/security/KeyStore2.smali")
                self.assertIn("KeyboxImitationHooks;->setSecurityLevel", self._inspect_method(ks2, "lambda$getSecurityLevel$6(ILandroid/system/keystore2/IKeystoreService;)Landroid/security/KeyStoreSecurityLevel;"))
                ec = self._inspect_smali(sys_d / "framework/framework.jar", "classes5.dex", "com/android/internal/org/bouncycastle/jcajce/provider/asymmetric/EC$Mappings.smali")
                self.assertIn("KeyPairGenerator.ECDSA", self._inspect_method(ec, "configure(Lcom/android/internal/org/bouncycastle/jcajce/provider/config/ConfigurableProvider;)V"))

                ctrl = self._inspect_smali(sys_d / "priv-app/SecSettings/SecSettings.apk", "classes3.dex", "com/samsung/android/settings/usefulfeature/applock/AppLockPreferenceController.smali")
                self.assertNotIn("SUPPORT_SMARTMANAGER_CN", self._inspect_method(ctrl, "getAvailabilityStatus()I"))
                edm = self._inspect_smali(sys_d / "framework/knoxsdk.jar", "classes.dex", "com/samsung/android/knox/EnterpriseDeviceManager.smali")
                self.assertIn("KnoxPatchHooks;->onEDMGetAPILevel()I", self._inspect_method(edm, "getAPILevel()I"))
                attest = self._inspect_smali(sys_d / "framework/samsungkeystoreutils.jar", "classes.dex", "com/samsung/android/security/keystore/AttestParameterSpec.smali")
                attest_m = self._inspect_method(attest, "isVerifiableIntegrity()Z")
                self.assertIn("const/4 v0, 0x1", attest_m)
                self.assertNotIn("mVerifiableIntegrity", attest_m)
                kmx_rot = self._inspect_smali(sys_d / "priv-app/KmxService/KmxService.apk", "classes2.dex", "com/samsung/android/kmxservice/common/util/RootOfTrust.smali")
                self.assertIn("const/4 v0, 0x0", self._inspect_method(kmx_rot, "getVerifiedBootState()I"))
                self.assertIn("const/4 v0, 0x1", self._inspect_method(kmx_rot, "isDeviceLocked()Z"))
                kmx_status = self._inspect_smali(sys_d / "priv-app/KmxService/KmxService.apk", "classes2.dex", "com/samsung/android/kmxservice/common/util/IntegrityStatus.smali")
                self.assertIn("const/4 v0, 0x0", self._inspect_method(kmx_status, "getStatus()I"))
                self.assertIn("const/4 v0, 0x1", self._inspect_method(kmx_status, "isNormal()Z"))

                # WSM & stale OAT cleanup
                for removed in mod.WSM_SYSTEM_FILES + mod.STALE_OAT_FILES:
                    self.assertFalse((sys_d / removed).exists())

                # Properties + AppLock permissions XML + Health XMLs
                props = properties(sys_d / "build.prop")
                self.assertEqual(props["ro.config.iccc_version"], [""])
                self.assertEqual(props["ro.config.knox"], ["false"])
                self.assertEqual(props["wlan.wfd.hdcp"], ["disable"])
                self.assertEqual(props["persist.sys.unica.pif"], ["true"])
                self.assertEqual(props["persist.sys.unica.keybox"], ["false"])
                self.assertEqual(props["persist.sys.pif.security_patch"], ["2026-08-05"])

                applock_root = ET.fromstring((sys_d / mod.APPLOCK_PERMISSION_PATH).read_text(encoding="utf-8"))
                granted = {n.get("name") for n in applock_root.find("privapp-permissions").findall("permission")}
                self.assertIn("android.permission.FORCE_STOP_PACKAGES", granted)
                self.assertEqual(len(granted), 9)

                # secilc compilation with -M true -N
                policy = vnd_d / "etc/selinux"
                cil_inputs = [
                    sys_d / "etc/selinux/plat_sepolicy.cil",
                    sys_d / "etc/selinux/mapping/31.0.cil",
                    sys_d / "etc/selinux/mapping/31.0.compat.cil",
                    sys_d / "system_ext/etc/selinux/system_ext_sepolicy.cil",
                    sys_d / "system_ext/etc/selinux/mapping/31.0.cil",
                    sys_d / "product/etc/selinux/product_sepolicy.cil",
                    policy / "plat_pub_versioned.cil",
                    policy / "vendor_sepolicy.cil",
                ]
                cil_inputs = [p for p in cil_inputs if p.exists()]
                subprocess.run(
                    [str(SECILC), "-m", "-M", "true", "-G", "-c", "31", "-f", "/dev/null", "-N",
                     "-o", str(tmp_path / "sepolicy.bin")] + [str(p) for p in cil_inputs],
                    check=True,
                )


if __name__ == "__main__":
    unittest.main()
