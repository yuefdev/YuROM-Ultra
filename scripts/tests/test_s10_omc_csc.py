#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for s10_omc_csc."""
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import s10_omc_csc as omc

SAMPLE_FSTAB = """# Android fstab file.
/dev/block/by-name/cache\t/cache\text4\tnoatime,nosuid,nodev,noauto_da_alloc,discard,journal_checksum,data=ordered,errors=panic\twait,check,first_stage_mount
/dev/block/by-name/userdata\t/data\text4\tnoatime,nosuid,nodev,noauto_da_alloc,discard,journal_checksum,data=ordered,errors=panic\twait,check,fileencryption=aes-256-xts:aes-256-cts:v2,quota,reservedsize=128M
/dev/block/by-name/efs\t/mnt/vendor/efs\text4\tnoatime,nosuid,nodev,noauto_da_alloc,discard,journal_checksum,data=ordered,errors=panic\twait,check

# VOLD:fstab.exynos9820
/devices/platform/13d00000.dwmmc2/mmc_host*    auto    auto    default    voldmanaged=sdcard:auto
"""


def _make_tree(root: Path) -> tuple[Path, Path]:
    sys_dir = root / "system"
    ven_dir = root / "vendor"
    (sys_dir / "etc/init").mkdir(parents=True)
    (sys_dir / "system_ext/etc/selinux").mkdir(parents=True)
    (ven_dir / "etc/selinux").mkdir(parents=True)
    (ven_dir / "etc/init").mkdir(parents=True)

    (ven_dir / "etc/fstab.exynos9820").write_text(SAMPLE_FSTAB, encoding="utf-8")
    (ven_dir / "etc/fstab.omr").write_text("/dev/block/by-name/omr /omr ext4 defaults wait\n", encoding="utf-8")
    (ven_dir / "etc/selinux/vendor_sepolicy.cil").write_text("", encoding="utf-8")
    (sys_dir / "system_ext/etc/selinux/system_ext_property_contexts").write_text(
        "ro.csc.sales_code u:object_r:csc_prop:s0\n", encoding="utf-8"
    )
    (sys_dir / "etc/init/s10-csc-sales-code.rc").write_text(
        "on init && property:ro.boot.carrierid=*\n    setprop ro.csc.sales_code ${ro.boot.carrierid}\n",
        encoding="utf-8",
    )
    return sys_dir, ven_dir


class OmcCscTests(unittest.TestCase):
    def test_configures_mounts_props_rules_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as td:
            sys_dir, ven_dir = _make_tree(Path(td))
            res1 = omc.configure(Path(td), sys_dir, ven_dir)
            self.assertTrue(res1["fstab_updated"])
            self.assertTrue(res1["fstab_omr_removed"])
            self.assertTrue(res1["omr_rc_updated"])
            self.assertTrue(res1["csc_script_updated"])
            self.assertTrue(res1["csc_rc_updated"])
            self.assertEqual(res1["persist_omc_prop_status"], "updated")
            self.assertTrue(res1["vendor_sepolicy_updated"])

            fstab = (ven_dir / "etc/fstab.exynos9820").read_text(encoding="utf-8")
            self.assertIn("fileencryption=aes-256-xts:aes-256-cts:v2,quota,reservedsize=128M", fstab)
            self.assertIn(omc.PRISM_FSTAB_LINE, fstab)
            self.assertIn(omc.OPTICS_FSTAB_LINE, fstab)
            self.assertLess(fstab.index("/prism"), fstab.index("# VOLD:"))
            self.assertFalse((ven_dir / "etc/fstab.omr").exists())

            omr_rc = ven_dir / "etc/init/09-yurom-omc-prism.rc"
            omr_mode = stat.S_IMODE(omr_rc.stat().st_mode)
            self.assertEqual(omr_mode, 0o644)
            omr_rc_txt = omr_rc.read_text(encoding="utf-8")
            self.assertIn("on post-fs", omr_rc_txt)
            self.assertIn("mount ext4 /dev/block/by-name/omr /omr", omr_rc_txt)
            self.assertNotIn("mount_all", omr_rc_txt)

            script_path = sys_dir / "etc/s10-csc-sales-code.sh"
            self.assertEqual(stat.S_IMODE(script_path.stat().st_mode), 0o755)
            script_txt = script_path.read_text(encoding="utf-8")
            rc_txt = (sys_dir / "etc/init/s10-csc-sales-code.rc").read_text(encoding="utf-8")
            for prop in (
                "ro.csc.sales_code",
                "ril.sales_code",
                "mdc.sys.omc_salescode",
                "mdc.matched_code",
                "persist.omc.sales_code",
                "persist.sys.omc_path",
                "persist.sys.omc_etcpath",
                "mdc.system.path",
                "mdc.system.nw_path",
            ):
                self.assertIn(prop, script_txt)
            self.assertIn("/efs/imei/mps_code.dat", script_txt)
            self.assertIn("/optics/configs/carriers/", script_txt)

            # Never set data reset or simbased changetype
            combined = script_txt + rc_txt
            self.assertNotIn("DATA_RESET_ON", combined)
            self.assertNotIn("ro.omc.changetype", combined)
            self.assertNotIn("ro.simbased.changetype", combined)

            # Second run must be an exact no-op
            res2 = omc.configure(Path(td), sys_dir, ven_dir)
            self.assertFalse(res2["fstab_updated"])
            self.assertFalse(res2["fstab_omr_removed"])
            self.assertFalse(res2["omr_rc_updated"])
            self.assertFalse(res2["csc_script_updated"])
            self.assertFalse(res2["csc_rc_updated"])
            self.assertEqual(res2["persist_omc_prop_status"], "unchanged")
            self.assertFalse(res2["vendor_sepolicy_updated"])

    def test_shell_script_logic_for_carrierid_and_mps_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sys_dir, ven_dir = _make_tree(root)
            omc.configure(root, sys_dir, ven_dir)
            script = (sys_dir / "etc/s10-csc-sales-code.sh").read_text(encoding="utf-8")

            # Execute modified copy against a temp directory with stubbed getprop/setprop
            optics_tur = root / "optics/configs/carriers/TUR/conf/system"
            optics_tur.mkdir(parents=True)
            mps = root / "efs/imei/mps_code.dat"
            mps.parent.mkdir(parents=True)
            mps.write_text("TUR\n", encoding="utf-8")
            props_out = root / "props.log"

            harness = script.replace("/efs/imei/mps_code.dat", str(mps))
            harness = harness.replace("/mnt/vendor/efs/imei/mps_code.dat", str(root / "none"))
            harness = harness.replace("/optics/configs/carriers/", f"{root}/optics/configs/carriers/")
            wrapped = (
                'getprop() {\n'
                '    case "$1" in\n'
                '        ro.boot.carrierid) printf "%s" "${TEST_CARRIERID:-}" ;;\n'
                '        ro.csc.sales_code) printf "%s" "${TEST_RO_CSC:-}" ;;\n'
                '    esac\n'
                '}\n'
                f'setprop() {{ printf "%s=%s\\n" "$1" "$2" >> "{props_out}"; }}\n'
                + harness
            )
            test_sh = root / "run_test.sh"
            test_sh.write_text(wrapped, encoding="utf-8")
            res = subprocess.run(["sh", str(test_sh)], capture_output=True, text=True, check=True)
            self.assertEqual(res.returncode, 0)
            recorded = props_out.read_text(encoding="utf-8").splitlines()
            self.assertIn("ro.csc.sales_code=TUR", recorded)
            self.assertIn("ril.sales_code=TUR", recorded)
            self.assertIn("mdc.sys.omc_salescode=TUR", recorded)
            self.assertIn("mdc.matched_code=TUR", recorded)
            self.assertIn("persist.omc.sales_code=TUR", recorded)
            self.assertIn(f"persist.sys.omc_path={root}/optics/configs/carriers/TUR/conf", recorded)
            self.assertIn(f"persist.sys.omc_etcpath={root}/optics/configs/carriers/TUR/conf/system", recorded)
            self.assertIn(f"mdc.system.path={root}/optics/configs/carriers/TUR/conf/system", recorded)
            self.assertIn(f"mdc.system.nw_path={root}/optics/configs/carriers/TUR/conf/system", recorded)

            # Without /optics/configs/carriers/XX (and with ro.csc.sales_code already set by init),
            # only ril.sales_code is set and ro.csc.sales_code is not rewritten.
            props_out.unlink()
            subprocess.run(
                ["sh", str(test_sh)],
                env={"PATH": "/usr/bin:/bin", "TEST_CARRIERID": "XX", "TEST_RO_CSC": "XX"},
                capture_output=True,
                text=True,
                check=True,
            )
            recorded_no_optics = props_out.read_text(encoding="utf-8").splitlines()
            self.assertEqual(recorded_no_optics, ["ril.sales_code=XX"])

    def test_refuses_corrupt_userdata_without_fbe_v2(self):
        with tempfile.TemporaryDirectory() as td:
            sys_dir, ven_dir = _make_tree(Path(td))
            (ven_dir / "etc/fstab.exynos9820").write_text(
                "/dev/block/by-name/userdata\t/data\text4\tdefaults\twait,check\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "FBE v2"):
                omc.configure(Path(td), sys_dir, ven_dir)


if __name__ == "__main__":
    unittest.main()
