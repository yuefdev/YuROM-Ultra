#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit and real-archive tests for scripts/s10_power_upsm.py."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
import zipfile

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
CHECKOUT = SCRIPTS_DIR.parent
sys.path.insert(0, str(SCRIPTS_DIR))

import s10_bixby_key
import s10_power_upsm
from s10_services_display_frp import ZIPALIGN_REL

STAGED_SYSTEM = Path("/tmp/fw_pif_work/files/system")


class PowerUpsmUnitTests(unittest.TestCase):
    def test_patch_floating_feature_xml_and_idempotency(self) -> None:
        sample = (
            "<SamsungMobileFeature>\n"
            "    <SEC_FLOATING_FEATURE_COMMON_SUPPORT_BIXBY>TRUE</SEC_FLOATING_FEATURE_COMMON_SUPPORT_BIXBY>\n"
            "    <SEC_FLOATING_FEATURE_BIXBY_SUPPORT_LONG_KEY_SERVICE>TRUE</SEC_FLOATING_FEATURE_BIXBY_SUPPORT_LONG_KEY_SERVICE>\n"
            "    <SEC_FLOATING_FEATURE_COMMON_SUPPORT_ULTRA_POWER_SAVING>TRUE</SEC_FLOATING_FEATURE_COMMON_SUPPORT_ULTRA_POWER_SAVING>\n"
            "</SamsungMobileFeature>\n"
        )
        updated, changed = s10_power_upsm.patch_floating_feature_xml(sample)
        self.assertTrue(changed)
        self.assertIn(
            "<SEC_FLOATING_FEATURE_COMMON_SUPPORT_BIXBY>TRUE</SEC_FLOATING_FEATURE_COMMON_SUPPORT_BIXBY>",
            updated,
        )
        for tag in s10_power_upsm.FLOATING_FALSE_TAGS:
            self.assertIn(f"<{tag}>FALSE</{tag}>", updated)
        again, changed_again = s10_power_upsm.patch_floating_feature_xml(updated)
        self.assertFalse(changed_again)
        self.assertEqual(updated, again)

    def test_patch_floating_feature_xml_missing_tag_raises(self) -> None:
        with self.assertRaises(ValueError):
            s10_power_upsm.patch_floating_feature_xml("<SamsungMobileFeature></SamsungMobileFeature>")

    def test_display_defaults_sidekey_migration_dirty_upgrade_shell(self) -> None:
        base_sh = CHECKOUT / "target/beyond1lte/oneui9/display/s10-display-defaults.sh"
        patched_sh, changed = s10_power_upsm.patch_display_defaults_sh(base_sh.read_text(encoding="utf-8"))
        self.assertTrue(changed)
        again, changed_again = s10_power_upsm.patch_display_defaults_sh(patched_sh)
        self.assertFalse(changed_again)
        self.assertEqual(patched_sh, again)

        with tempfile.TemporaryDirectory(prefix="sidekey-sh-test-") as td:
            root = Path(td)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            data_dir = root / "data/local/tmp/s10-display-defaults"
            data_dir.mkdir(parents=True)
            (data_dir / "applied-v2").write_text("s10-display-defaults-v2\n", encoding="utf-8")
            (root / "floating_feature.xml").write_text(
                "<SEC_FLOATING_FEATURE_LCD_CONFIG_NIGHT_DIM>0</SEC_FLOATING_FEATURE_LCD_CONFIG_NIGHT_DIM>\n",
                encoding="utf-8",
            )
            state_dir = root / "settings_db"
            state_dir.mkdir()
            (state_dir / "global_function_key_config_longpress_type").write_text("0\n", encoding="utf-8")
            (state_dir / "global_function_key_config_longpress_selected_item").write_text(
                "wake_bixby\n", encoding="utf-8"
            )
            log_file = root / "calls.log"

            def write_tool(name: str, body: str) -> None:
                tool = bin_dir / name
                tool.write_text("#!/bin/sh\n" + body, encoding="utf-8")
                tool.chmod(0o755)

            write_tool(
                "getprop",
                'case "$1" in\n'
                '  ro.product.model) echo SM-G973F ;;\n'
                '  ro.product.device) echo beyond1lte ;;\n'
                '  ro.build.version.sdk) echo 37 ;;\n'
                '  persist.sys.yurom.sidekey_fix_r8) echo "" ;;\n'
                "esac\n",
            )
            write_tool(
                "setprop",
                f'echo "setprop:$1=$2" >> {log_file}\nexit 1\n',
            )
            write_tool(
                "settings",
                f'echo "settings:$*" >> {log_file}\n'
                'if [ "$1" = "--user" ]; then shift 2; fi\n'
                'op="$1"; ns="$2"; key="$3"; val="${4:-}"\n'
                f'file="{state_dir}/${{ns}}_${{key}}"\n'
                'if [ "$op" = "get" ]; then\n'
                '  [ -f "$file" ] && cat "$file" || echo "null"\n'
                'elif [ "$op" = "put" ]; then\n'
                '  printf "%s\\n" "$val" > "$file"\n'
                "fi\n",
            )
            test_sh = patched_sh.replace(
                "/system/etc/floating_feature.xml", str(root / "floating_feature.xml")
            ).replace("/data/local/tmp/s10-display-defaults", str(data_dir))
            sh_file = root / "s10-display-defaults.sh"
            sh_file.write_text(test_sh, encoding="utf-8")
            sh_file.chmod(0o755)

            env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}
            subprocess.run(["/bin/sh", str(sh_file)], check=True, env=env)
            self.assertEqual(
                (state_dir / "global_function_key_config_longpress_type").read_text(encoding="utf-8").strip(),
                "1",
            )
            self.assertEqual(
                (state_dir / "global_function_key_config_longpress_selected_item")
                .read_text(encoding="utf-8")
                .strip(),
                "long_press_power_off",
            )
            self.assertEqual(
                (state_dir / "global_power_button_long_press").read_text(encoding="utf-8").strip(),
                "1",
            )
            self.assertTrue((data_dir / "sidekey-fix-r8").is_file())
            first_calls = log_file.read_text(encoding="utf-8")
            self.assertIn("put global function_key_config_longpress_type 1", first_calls)

            # Second boot with marker present should not touch settings again.
            (state_dir / "global_function_key_config_longpress_type").write_text("2\n", encoding="utf-8")
            subprocess.run(["/bin/sh", str(sh_file)], check=True, env=env)
            self.assertEqual(
                (state_dir / "global_function_key_config_longpress_type").read_text(encoding="utf-8").strip(),
                "2",
            )

    def test_patch_display_defaults_rc_and_idempotency(self) -> None:
        rc_src = CHECKOUT / "target/beyond1lte/oneui9/display/s10-display-defaults.rc"
        patched, changed = s10_power_upsm.patch_display_defaults_rc(rc_src.read_text(encoding="utf-8"))
        self.assertTrue(changed)
        self.assertIn("    user root\n    group root shell\n", patched)
        self.assertNotIn("    group root\n", patched)
        again, changed_again = s10_power_upsm.patch_display_defaults_rc(patched)
        self.assertFalse(changed_again)
        self.assertEqual(patched, again)
        with self.assertRaises(ValueError):
            s10_power_upsm.patch_display_defaults_rc("service x /system/bin/sh\n")

    def test_display_defaults_mkdir_failure_does_not_abort_script(self) -> None:
        base_sh = CHECKOUT / "target/beyond1lte/oneui9/display/s10-display-defaults.sh"
        patched_sh, changed = s10_power_upsm.patch_display_defaults_sh(base_sh.read_text(encoding="utf-8"))
        self.assertTrue(changed)

        with tempfile.TemporaryDirectory(prefix="sidekey-mkdir-fail-") as td:
            root = Path(td)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            data_dir = root / "data/local/tmp/s10-display-defaults"
            (root / "floating_feature.xml").write_text(
                "<SEC_FLOATING_FEATURE_LCD_CONFIG_NIGHT_DIM>0</SEC_FLOATING_FEATURE_LCD_CONFIG_NIGHT_DIM>\n",
                encoding="utf-8",
            )
            state_dir = root / "settings_db"
            state_dir.mkdir()
            (state_dir / "global_function_key_config_longpress_type").write_text("0\n", encoding="utf-8")
            (state_dir / "global_function_key_config_longpress_selected_item").write_text(
                "wake_bixby\n", encoding="utf-8"
            )
            log_file = root / "calls.log"

            def write_tool(name: str, body: str) -> None:
                tool = bin_dir / name
                tool.write_text("#!/bin/sh\n" + body, encoding="utf-8")
                tool.chmod(0o755)

            write_tool("mkdir", f'echo "mkdir:$*" >> {log_file}\nexit 1\n')
            write_tool(
                "getprop",
                'case "$1" in\n'
                '  ro.product.model) echo SM-G973F ;;\n'
                '  ro.product.device) echo beyond1lte ;;\n'
                '  ro.build.version.sdk) echo 37 ;;\n'
                '  persist.sys.yurom.sidekey_fix_r8) echo "" ;;\n'
                "esac\n",
            )
            write_tool("setprop", f'echo "setprop:$1=$2" >> {log_file}\nexit 0\n')
            write_tool("app_process", f'echo "app_process:$*" >> {log_file}\nexit 0\n')
            write_tool(
                "cmd",
                f'echo "cmd:$*" >> {log_file}\n'
                'case "$2" in\n'
                '  get-user-preferred-display-mode)\n'
                f'    if [ -f "{root}/preferred" ]; then cat "{root}/preferred"; else echo "User preferred display mode: -1 -1 0.0"; fi ;;\n'
                '  set-user-preferred-display-mode)\n'
                f'    echo "User preferred display mode: 1080 2280 60.000004" > "{root}/preferred" ;;\n'
                'esac\n',
            )
            write_tool(
                "settings",
                f'echo "settings:$*" >> {log_file}\n'
                'if [ "$1" = "--user" ]; then shift 2; fi\n'
                'op="$1"; ns="$2"; key="$3"; val="${4:-}"\n'
                f'file="{state_dir}/${{ns}}_${{key}}"\n'
                'if [ "$op" = "get" ]; then\n'
                '  [ -f "$file" ] && cat "$file" || echo "null"\n'
                'elif [ "$op" = "put" ]; then\n'
                '  printf "%s\\n" "$val" > "$file"\n'
                "fi\n",
            )
            test_sh = patched_sh.replace(
                "/system/etc/floating_feature.xml", str(root / "floating_feature.xml")
            ).replace("/data/local/tmp/s10-display-defaults", str(data_dir))
            sh_file = root / "s10-display-defaults.sh"
            sh_file.write_text(test_sh, encoding="utf-8")
            sh_file.chmod(0o755)

            env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}
            subprocess.run(["/bin/sh", str(sh_file)], check=False, env=env)
            calls = log_file.read_text(encoding="utf-8")
            self.assertIn("setprop:persist.sys.yurom.sidekey_fix_r8=1", calls)
            self.assertIn("app_process:/system/bin S10DisplayOverlay", calls)
            self.assertIn("cmd:display set-user-preferred-display-mode 1080 2280 60.000004 0", calls)


@unittest.skipUnless(
    (STAGED_SYSTEM / "framework/services.jar").is_file()
    and (STAGED_SYSTEM / "framework/framework.jar").is_file()
    and (STAGED_SYSTEM / "priv-app/SmartManager_v5/SmartManager_v5.apk").is_file()
    and (STAGED_SYSTEM / "etc/floating_feature.xml").is_file()
    and (STAGED_SYSTEM / "etc/s10-display-defaults.sh").is_file()
    and (STAGED_SYSTEM / "etc/init/s10-display-defaults.rc").is_file(),
    "Staged R37 r7 system tree not present in /tmp/fw_pif_work/files/system",
)
class PowerUpsmRealArchiveTests(unittest.TestCase):
    def test_configure_real_r37_r7_archives_bixby_key_and_idempotency(self) -> None:
        with tempfile.TemporaryDirectory(prefix="r8-power-upsm-real-") as td:
            sys_dir = Path(td) / "system"
            for rel in (
                s10_power_upsm.FLOATING_FEATURE_REL,
                s10_power_upsm.DISPLAY_DEFAULTS_SH_REL,
                s10_power_upsm.DISPLAY_DEFAULTS_RC_REL,
                s10_power_upsm.FRAMEWORK_REL,
                s10_power_upsm.SERVICES_REL,
                s10_power_upsm.SMARTMANAGER_REL,
            ):
                src = STAGED_SYSTEM / rel
                dst = sys_dir / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                dst.chmod(stat.S_IMODE(src.stat().st_mode) | 0o200)

            sm_orig_sig = _read_apk_sig_block(sys_dir / s10_power_upsm.SMARTMANAGER_REL)
            self.assertIsNotNone(sm_orig_sig)

            report1 = s10_power_upsm.configure(CHECKOUT, sys_dir)
            self.assertTrue(report1["floating_feature"]["changed"])
            self.assertTrue(report1["display_defaults_sh"]["changed"])
            self.assertTrue(report1["display_defaults_rc"]["changed"])
            self.assertTrue(report1["services_jar"]["changed"])
            self.assertTrue(report1["framework_jar"]["changed"])
            self.assertTrue(report1["smartmanager_apk"]["changed"])

            zipalign = CHECKOUT / ZIPALIGN_REL
            for rel in (
                s10_power_upsm.SERVICES_REL,
                s10_power_upsm.FRAMEWORK_REL,
                s10_power_upsm.SMARTMANAGER_REL,
            ):
                check = subprocess.run(
                    [str(zipalign), "-c", "-p", "4", str(sys_dir / rel)],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(check.returncode, 0, f"zipalign check failed for {rel}: {check.stderr}")

            # Verify OEM v2/v3 signing block is preserved byte-for-byte on SmartManager_v5.apk.
            self.assertEqual(_read_apk_sig_block(sys_dir / s10_power_upsm.SMARTMANAGER_REL), sm_orig_sig)

            # Verify physical Bixby ASSIST key compatibility (already present in R37 services.jar).
            bixby_report = s10_bixby_key.configure(sys_dir)
            self.assertFalse(bixby_report["changed"])

            # Inspect reassembled DEX contents for key guards.
            smali_out = Path(td) / "verify_smali"
            subprocess.run(
                [
                    "baksmali",
                    "d",
                    "-l",
                    "-o",
                    str(smali_out / "svc2"),
                    f"{sys_dir / s10_power_upsm.SERVICES_REL}/classes2.dex",
                ],
                check=True,
            )
            bixby_text = (smali_out / "svc2/com/android/server/policy/BixbyService.smali").read_text(
                encoding="utf-8"
            )
            self.assertIn(".catch Ljava/lang/Exception; {:try_start_", bixby_text)
            self.assertNotIn("Landroid/os/RemoteException;", bixby_text)
            self.assertIn("bixbyPackageNotInstalled", bixby_text)
            pwm_text = (smali_out / "svc2/com/android/server/policy/PhoneWindowManager.smali").read_text(
                encoding="utf-8"
            )
            self.assertIn("s10IsBixbyAgentInstalled", pwm_text)
            self.assertIn("s10OpenAssistantSettings", pwm_text)

            # Verify idempotency on second run.
            report2 = s10_power_upsm.configure(CHECKOUT, sys_dir)
            self.assertFalse(report2["floating_feature"]["changed"])
            self.assertFalse(report2["display_defaults_sh"]["changed"])
            self.assertFalse(report2["display_defaults_rc"]["changed"])
            self.assertFalse(report2["services_jar"]["changed"])
            self.assertFalse(report2["framework_jar"]["changed"])
            self.assertFalse(report2["smartmanager_apk"]["changed"])


def _read_apk_sig_block(apk_path: Path) -> bytes | None:
    data = apk_path.read_bytes()
    eocd = data.rfind(b"PK\x05\x06")
    if eocd < 0:
        return None
    cd_off = int.from_bytes(data[eocd + 16 : eocd + 20], "little")
    if cd_off < 24 or data[cd_off - 16 : cd_off] != b"APK Sig Block 42":
        return None
    block_size = int.from_bytes(data[cd_off - 24 : cd_off - 16], "little")
    return data[cd_off - block_size - 8 : cd_off]


if __name__ == "__main__":
    unittest.main()
