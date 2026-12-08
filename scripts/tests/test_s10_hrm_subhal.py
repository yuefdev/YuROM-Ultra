#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit, SELinux neverallow, and live qemu-aarch64 runtime tests for S10/S10+ HRM MultiHAL wrapper."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import s10_hrm_subhal as hrm

R37_CAND = ROOT / "out/candidates/yurom-sm-g975f-v35-r37-family"


class HrmSubHalUnitTests(unittest.TestCase):
    def test_hals_conf_and_cil_patchers_are_idempotent(self):
        conf = "/system/vendor/lib64/sensors.sensorhub.so\n/system/vendor/lib64/sensors.bio.so\n/system/vendor/lib64/sensors.grip.so\n"
        out, changed = hrm.patch_hals_conf(conf, enable_hrm=True)
        self.assertTrue(changed)
        self.assertIn(hrm.HALS_CONF_HRM_LINE, out)
        self.assertNotIn(hrm.HALS_CONF_BIO_LINE, out)
        self.assertEqual(hrm.patch_hals_conf(out, enable_hrm=True), (out, False))

        reverted, rev_changed = hrm.patch_hals_conf(out, enable_hrm=False)
        self.assertTrue(rev_changed)
        self.assertEqual(reverted, conf)
        self.assertEqual(hrm.patch_hals_conf(reverted, enable_hrm=False), (reverted, False))

        with self.assertRaises(ValueError):
            hrm.patch_hals_conf(f"{hrm.HALS_CONF_BIO_LINE}\n{hrm.HALS_CONF_HRM_LINE}\n", enable_hrm=True)

        cil = "(allow hal_sensors_default hrm_device (chr_file (read)))\n"
        cil_out, cil_changed = hrm.patch_vendor_sepolicy_cil(cil)
        self.assertTrue(cil_changed)
        self.assertEqual(hrm.patch_vendor_sepolicy_cil(cil_out), (cil_out, False))
        with self.assertRaises(ValueError):
            hrm.patch_vendor_sepolicy_cil(f"{cil}{hrm.CIL_MARKER}\n{hrm.CIL_LINES[0]}\n")

    def test_production_build_and_qemu_aarch64_real_libhr_runtime(self):
        if not (R37_CAND / "vendor/lib64/sensors.bio.so").is_file():
            self.skipTest("R37 candidate libraries unavailable")
        if not shutil.which("qemu-aarch64"):
            self.skipTest("qemu-aarch64 unavailable")

        sys_ref = R37_CAND / "tree/system"
        vnd_ref = R37_CAND / "vendor"

        # 1. Verify production stripped sensors.hrm.so build + vendored libhr.so.
        prod_so = hrm.build_hrm_subhal_so(ROOT, sys_ref, vnd_ref, host_test=False, strip=True)
        self.assertLess(len(prod_so), 64 * 1024)
        self.assertNotIn(b"S10_HRM_BIO_SO", prod_so)
        self.assertNotIn(b"S10_HRM_LIBHR_SO", prod_so)

        vendor_libhr = hrm.prepare_vendor_libhr_so(ROOT)
        self.assertLess(len(vendor_libhr), 64 * 1024)

        # 2. Build host-test sensors.hrm.so + mock bio + Bionic test runner and run under qemu-aarch64.
        test_so = hrm.build_hrm_subhal_so(ROOT, sys_ref, vnd_ref, host_test=True, strip=False)
        src_dir = ROOT / hrm.SUBHAL_SRC_DIR
        clang_inc = hrm._clang_resource_include()
        link_libs = hrm._resolve_link_libs(sys_ref, vnd_ref)

        with tempfile.TemporaryDirectory(prefix="s10-hrm-qemu-test-") as td:
            tmp = Path(td)
            (tmp / "sensors.hrm.so").write_bytes(test_so)
            (tmp / "libhr.so").write_bytes(vendor_libhr)

            cflags = [
                "--target=aarch64-linux-android31", "-std=c++20", "-O2", "-Wall", "-Wextra",
                "-fPIC", "-ffreestanding", "-fno-exceptions", "-fno-rtti", "-nostdlibinc",
                "-fvisibility=hidden", "-isystem", str(clang_inc), f"-I{src_dir}",
            ]
            # Preload shim providing ro.product.device="beyond2" inside qemu-aarch64 (no /dev/__properties__).
            preload_c = tmp / "qemu_env.c"
            preload_c.write_text(
                '#include <stddef.h>\n'
                'int strcmp(const char*, const char*);\n'
                'void* memcpy(void*, const void*, size_t);\n'
                '__attribute__((visibility("default"))) int __system_property_get(const char* name, char* val) {\n'
                '    if (name && strcmp(name, "ro.product.device") == 0) { memcpy(val, "beyond2", 8); return 7; }\n'
                '    if (val) val[0] = 0; return 0;\n'
                '}\n',
                encoding="utf-8",
            )
            subprocess.run(
                ["clang", "--target=aarch64-linux-android31", "-O2", "-fPIC", "-ffreestanding",
                 "-nostdlibinc", "-isystem", str(clang_inc), "-c", str(preload_c), "-o", str(tmp / "qemu_env.o")],
                check=True,
            )
            subprocess.run(
                ["aarch64-linux-gnu-ld", "-shared", "-soname", "libqemu_env.so", "--build-id=none",
                 str(tmp / "qemu_env.o"), str(sys_ref / "lib64/bootstrap/libc.so"), "-o", str(tmp / "libqemu_env.so")],
                check=True,
            )

            test_cpp = src_dir / "test_hrm_subhal_aarch64.cpp"
            subprocess.run(["clang++", *cflags, "-DBUILD_MOCK_BIO", "-c", str(test_cpp), "-o", str(tmp / "mock.o")], check=True)
            subprocess.run(
                ["aarch64-linux-gnu-ld", "-shared", "-soname", "mock_bio.so", "--build-id=none", "--no-undefined",
                 str(tmp / "mock.o"), *map(str, link_libs), "-o", str(tmp / "mock_bio.so")],
                check=True,
            )
            subprocess.run(["clang++", *cflags, "-c", str(test_cpp), "-o", str(tmp / "runner.o")], check=True)
            start_s = tmp / "start.S"
            start_s.write_text(".global _start\n_start:\n    ldr x0, [sp]\n    add x1, sp, #8\n    bl test_main\n    bl _exit\n")
            subprocess.run(["clang", "--target=aarch64-linux-android31", "-fPIC", "-c", str(start_s), "-o", str(tmp / "start.o")], check=True)
            subprocess.run(
                ["aarch64-linux-gnu-ld", "-pie", "-dynamic-linker", "/system/bin/linker64", "--build-id=none",
                 "--allow-shlib-undefined", "-e", "_start", str(tmp / "start.o"), str(tmp / "runner.o"),
                 *map(str, link_libs), "-o", str(tmp / "test_runner")],
                check=True,
            )

            rootfs = tmp / "rootfs"
            (rootfs / "system/bin").mkdir(parents=True)
            (rootfs / "system/lib64").mkdir(parents=True)
            (rootfs / "vendor/lib64").mkdir(parents=True)
            hrm_sysfs = rootfs / "sys/class/sensors/hrm_sensor"
            hrm_sysfs.mkdir(parents=True)
            (hrm_sysfs / "name").write_text("MAX86915\n")
            (hrm_sysfs / "threshold").write_text("-70000\n")
            (hrm_sysfs / "lib_ver").write_text("")

            shutil.copy2(sys_ref / "bin/bootstrap/linker64", rootfs / "system/bin/linker64")
            for src_dir_libs in (sys_ref / "lib64", sys_ref / "lib64/bootstrap"):
                for f in src_dir_libs.glob("*.so"):
                    dst = rootfs / "system/lib64" / f.name
                    if dst.exists() or dst.is_symlink():
                        dst.unlink()
                    dst.symlink_to(f)
            for f in (vnd_ref / "lib64").glob("*.so"):
                (rootfs / "vendor/lib64" / f.name).symlink_to(f)
            for name in ("sensors.hrm.so", "mock_bio.so", "libhr.so", "libqemu_env.so"):
                (rootfs / "vendor/lib64" / name).symlink_to(tmp / name)

            res = subprocess.run(
                [
                    "qemu-aarch64", "-L", str(rootfs),
                    "-E", "LD_LIBRARY_PATH=/vendor/lib64:/system/lib64",
                    "-E", "LD_PRELOAD=/vendor/lib64/libqemu_env.so",
                    "-E", "S10_HRM_BIO_SO=/vendor/lib64/mock_bio.so",
                    "-E", "S10_HRM_LIBHR_SO=/vendor/lib64/libhr.so",
                    str(tmp / "test_runner"), "/vendor/lib64/sensors.hrm.so", "/vendor/lib64/mock_bio.so",
                ],
                capture_output=True, text=True, check=True,
            )
            self.assertIn("ALL AARCH64 QEMU HRM SUBHAL TESTS PASSED!", res.stdout)
            m = re.search(r"last_hrm=([0-9.]+).*last_hr=([0-9.]+).*status=(\d+)", res.stdout)
            self.assertIsNotNone(m, res.stdout)
            self.assertTrue(68.0 <= float(m.group(1)) <= 78.0, f"Unexpected BPM from real libhr.so: {res.stdout}")
            self.assertEqual(int(m.group(3)), 3)

    def test_configure_g975f_zero_neverallows_and_g970f_cleanup(self):
        if not (R37_CAND / "vendor/lib64/sensors.bio.so").is_file():
            self.skipTest("R37 candidate unavailable")
        sys_ref = R37_CAND / "tree/system"
        vnd_ref = R37_CAND / "vendor"

        with tempfile.TemporaryDirectory(prefix="s10-hrm-cfg-") as td:
            tmp = Path(td)
            system = tmp / "system"
            vendor = tmp / "vendor"
            for rel in (
                "etc/selinux/plat_sepolicy.cil",
                "etc/selinux/mapping/31.0.cil",
                "etc/selinux/plat_sepolicy_and_mapping.sha256",
                "system_ext/etc/selinux/system_ext_sepolicy.cil",
                "system_ext/etc/selinux/mapping/31.0.cil",
                "system_ext/etc/selinux/system_ext_sepolicy_and_mapping.sha256",
                "product/etc/selinux/product_sepolicy.cil",
                "product/etc/selinux/product_sepolicy_and_mapping.sha256",
                "lib64/libhidlbase.so",
                "lib64/libutils.so",
                "lib64/liblog.so",
                "lib64/bootstrap/libc.so",
                "lib64/bootstrap/libdl.so",
                "lib64/bootstrap/libm.so",
            ):
                src = sys_ref / rel
                dst = system / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
            for opt in (
                "etc/selinux/mapping/31.0.compat.cil",
                "system_ext/etc/selinux/mapping/31.0.compat.cil",
                "product/etc/selinux/mapping/31.0.cil",
                "product/etc/selinux/mapping/31.0.compat.cil",
            ):
                if (sys_ref / opt).is_file():
                    dst = system / opt
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(sys_ref / opt, dst)
            for rel in (
                "build.prop",
                "lib64/sensors.bio.so",
                "lib64/android.hardware.sensors@2.0-ScopedWakelock.so",
                "etc/sensors/hals.conf",
                "etc/selinux/vendor_sepolicy.cil",
                "etc/selinux/plat_pub_versioned.cil",
                "etc/selinux/precompiled_sepolicy",
            ):
                src = vnd_ref / rel
                dst = vendor / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)

            res = hrm.configure(ROOT, system, vendor, model="SM-G975F", recompile_sepolicy=True)
            self.assertTrue(res["hrm_enabled"])
            self.assertEqual(res["sepolicy"]["secilc_n_rc"], 0)
            self.assertEqual(res["sepolicy"]["strict_new_neverallow_count"], 0)
            self.assertTrue((vendor / hrm.VENDOR_HRM_SO).is_file())
            self.assertTrue((vendor / hrm.VENDOR_LIBHR_SO).is_file())
            self.assertIn(hrm.HALS_CONF_HRM_LINE, (vendor / hrm.VENDOR_HALS_CONF).read_text())

            # Second run must be completely idempotent.
            res2 = hrm.configure(ROOT, system, vendor, model="SM-G975F", recompile_sepolicy=True)
            self.assertEqual(res2["changed"], [])
            self.assertIsNone(res2["sepolicy"])

            # SM-G970F must strip HRM sub-HAL files and revert hals.conf cleanly.
            res_e = hrm.configure(ROOT, system, vendor, model="SM-G970F", recompile_sepolicy=False)
            self.assertFalse(res_e["hrm_enabled"])
            self.assertFalse((vendor / hrm.VENDOR_HRM_SO).exists())
            self.assertFalse((vendor / hrm.VENDOR_LIBHR_SO).exists())
            self.assertIn(hrm.HALS_CONF_BIO_LINE, (vendor / hrm.VENDOR_HALS_CONF).read_text())

    def test_refuses_read_only_reference(self):
        with self.assertRaisesRegex(ValueError, "read-only"):
            hrm.configure(ROOT, ROOT / hrm.READ_ONLY_REL / "tree/system", Path("/invalid"))


if __name__ == "__main__":
    unittest.main()
