#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Compile the real mixed policy and prove the stock IMS socket permission resolves."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import prepare_oneui9_s10_candidate as candidate


class ImsPolicyTest(unittest.TestCase):
    def test_original_vendor_connect_rule_reaches_current_imsd(self):
        base = ROOT / "out/candidates/yurom-sm-g973f-v35-camera16-enforcing-r24"
        tools = Path(os.environ.get("SELINUX_TOOLS_DIR", "/opt/selinux-tools"))
        with tempfile.TemporaryDirectory(prefix="s10-ims-policy-") as temp:
            system = Path(temp) / "system"
            for relative in ("etc/selinux", "system_ext/etc/selinux", "product/etc/selinux"):
                target = system / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copytree(base / "tree/system" / relative, target, copy_function=os.link)
            before = {str(path.relative_to(system)): path.read_bytes()
                      for path in system.rglob("*") if path.is_file()}
            candidate.reconcile_s10_ims_mapping(system)
            mapping = system / "system_ext/etc/selinux/mapping/31.0.cil"
            vendor = base / "vendor/etc/selinux"
            inputs = [system / "etc/selinux/plat_sepolicy.cil", system / "etc/selinux/mapping/31.0.cil"]
            compat = system / "etc/selinux/mapping/31.0.compat.cil"
            if compat.exists():
                inputs.append(compat)
            for partition in ("system_ext", "product"):
                directory = system / partition / "etc/selinux"
                inputs.append(directory / (partition + "_sepolicy.cil"))
                for suffix in (".cil", ".compat.cil"):
                    path = directory / "mapping" / ("31.0" + suffix)
                    if path.exists():
                        inputs.append(path)
            inputs += [vendor / "plat_pub_versioned.cil", vendor / "vendor_sepolicy.cil"]
            policy, text = Path(temp) / "policy.bin", Path(temp) / "policy.conf"
            env = {**os.environ, "LD_LIBRARY_PATH": str(tools / "libsepol/src")}
            subprocess.run([str(tools / "secilc/secilc"), "-m", "-M", "true", "-G", "-c", "31", "-N",
                            "-o", str(policy), "-f", "/dev/null", *map(str, inputs)],
                           check=True, capture_output=True, env=env)
            subprocess.run([str(tools / "checkpolicy/checkpolicy"), "-M", "-b", "-F", "-o", str(text), str(policy)],
                           check=True, capture_output=True, env=env)
            rules = [line for line in text.read_text().splitlines()
                     if line.startswith("allow system_app imsd:unix_stream_socket ")]
            self.assertTrue(any("connectto" in line.split() for line in rules),
                            "The original vendor IMS connect permission is unresolved: " + repr(rules))
            self.assertEqual(mapping.read_text(), "(expandtypeattribute (imsd_31_0) true)\n(typeattributeset imsd_31_0 (imsd))\n")
            self.assertNotIn("(allow ", mapping.read_text())
            checksum = "system_ext/etc/selinux/system_ext_sepolicy_and_mapping.sha256"
            for relative, data in before.items():
                if relative != checksum:
                    self.assertEqual((system / relative).read_bytes(), data, relative)
            self.assertNotEqual((system / checksum).read_bytes(), before[checksum])
            with self.assertRaisesRegex(RuntimeError, "mapping"):
                candidate.reconcile_s10_ims_mapping(system)


if __name__ == "__main__":
    unittest.main()
