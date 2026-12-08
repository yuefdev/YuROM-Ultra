#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Compile the real mixed policy and prove the telephony clients may reach multiclientd."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import s10_multiclientd_policy as multiclientd

BASE = ROOT / "out/candidates/yurom-sm-g973f-v35-camera16-enforcing-r32-pde"


class MulticlientdPolicyTest(unittest.TestCase):
    def compile_rules(self, temp, label, system, vendor):
        tools = Path(os.environ.get("SELINUX_TOOLS_DIR", "/opt/selinux-tools"))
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
        inputs += [vendor / "etc/selinux/plat_pub_versioned.cil", vendor / "etc/selinux/vendor_sepolicy.cil"]
        policy, text = Path(temp) / (label + ".bin"), Path(temp) / (label + ".conf")
        env = {**os.environ, "LD_LIBRARY_PATH": str(tools / "libsepol/src")}
        subprocess.run([str(tools / "secilc/secilc"), "-m", "-M", "true", "-G", "-c", "31", "-N",
                        "-o", str(policy), "-f", "/dev/null", *map(str, inputs)],
                       check=True, capture_output=True, env=env)
        subprocess.run([str(tools / "checkpolicy/checkpolicy"), "-M", "-b", "-F", "-o", str(text), str(policy)],
                       check=True, capture_output=True, env=env)
        return text.read_text().splitlines()

    def test_clients_reach_the_multiclient_socket(self):
        with tempfile.TemporaryDirectory(prefix="s10-multiclientd-") as temp:
            system = BASE / "tree/system"
            vendor = Path(temp) / "vendor"
            shutil.copytree(BASE / "vendor/etc/selinux", vendor / "etc/selinux", copy_function=os.link)
            policy = vendor / multiclientd.POLICY
            original = policy.read_bytes()

            def connects(lines, client):
                return any(line.startswith("allow %s multiclientd:unix_stream_socket " % client)
                           and "connectto" in line.split() for line in lines)

            before = self.compile_rules(temp, "before", system, vendor)
            self.assertFalse([client for client in multiclientd.CLIENTS if connects(before, client)],
                             "The base policy already lets telephony clients connect to multiclientd")
            result = multiclientd.configure(vendor)
            after = self.compile_rules(temp, "after", system, vendor)
            missing = [client for client in multiclientd.CLIENTS if not connects(after, client)]
            self.assertEqual(missing, [], "Clients still cannot connect to multiclientd")
            for rule in ("allow multiclientd hal_telephony_hwservice:hwservice_manager ",
                         "allow multiclientd init:unix_stream_socket ",
                         "allow hal_telephony_server multiclientd:binder "):
                self.assertTrue(any(line.startswith(rule) for line in after), rule)
            self.assertEqual(policy.read_bytes(), original + multiclientd.block())
            self.assertEqual((BASE / "vendor" / multiclientd.POLICY).read_bytes(), original)
            self.assertNotIn("(permissive ", policy.read_text())
            self.assertEqual(result["files"], {})
            self.assertEqual(set(result["vendor_files"]), {multiclientd.POLICY})
            self.assertEqual(len(result["vendor_files"][multiclientd.POLICY]), 64)
            self.assertEqual(result["rules_added"], len(multiclientd.RULES))
            with self.assertRaisesRegex(RuntimeError, "multiclientd"):
                multiclientd.configure(vendor)

    def test_rejects_vendor_policy_without_the_domain(self):
        with tempfile.TemporaryDirectory(prefix="s10-multiclientd-") as temp:
            vendor = Path(temp) / "vendor"
            directory = vendor / "etc/selinux"
            directory.mkdir(parents=True)
            (directory / "vendor_sepolicy.cil").write_text("(type foo)\n")
            (directory / "plat_pub_versioned.cil").write_text("(type bar)\n")
            with self.assertRaisesRegex(RuntimeError, "multiclientd"):
                multiclientd.configure(vendor)


if __name__ == "__main__":
    unittest.main()
