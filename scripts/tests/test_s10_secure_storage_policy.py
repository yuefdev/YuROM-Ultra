#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Prove the stock TEE daemon's device-directory rule resolves in the real mixed policy."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))
import prepare_oneui9_s10_candidate as candidate


class SecureStoragePolicyTest(unittest.TestCase):
    def test_original_rule_resolves_without_adding_an_allow(self):
        base = ROOT / 'out/candidates/yurom-sm-g973f-v35-camera16-enforcing-r24'
        tools = Path(os.environ.get('SELINUX_TOOLS_DIR', '/opt/selinux-tools'))
        with tempfile.TemporaryDirectory(prefix='s10-secure-storage-') as temp:
            system = Path(temp) / 'system'
            for relative in ('etc/selinux', 'system_ext/etc/selinux', 'product/etc/selinux'):
                target = system / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copytree(base / 'tree/system' / relative, target, copy_function=os.link)
            candidate.reconcile_s10_ims_mapping(system)
            vendor = base / 'vendor'
            self.assertIn('(typeattributeset hal_secure_storage_daemon (hal_secure_storage_daemon_default))',
                          (vendor / 'etc/selinux/vendor_sepolicy.cil').read_text())
            inputs = [system / 'etc/selinux/plat_sepolicy.cil']
            for partition in ('', 'system_ext/', 'product/'):
                directory = system / partition / 'etc/selinux'
                if partition:
                    inputs.append(directory / (partition.rstrip('/') + '_sepolicy.cil'))
                for suffix in ('.cil', '.compat.cil'):
                    path = directory / 'mapping' / ('31.0' + suffix)
                    if path.exists():
                        inputs.append(path)
            inputs += [vendor / 'etc/selinux/plat_pub_versioned.cil', vendor / 'etc/selinux/vendor_sepolicy.cil']
            before = {str(path.relative_to(system)): path.read_bytes() for path in system.rglob('*') if path.is_file()}

            def compile_rules(label):
                policy, text = Path(temp) / (label + '.bin'), Path(temp) / (label + '.conf')
                env = {**os.environ, 'LD_LIBRARY_PATH': str(tools / 'libsepol/src')}
                subprocess.run([str(tools / 'secilc/secilc'), '-m', '-M', 'true', '-G', '-c', '31', '-N',
                                '-o', str(policy), '-f', '/dev/null', *map(str, inputs)], check=True, capture_output=True, env=env)
                subprocess.run([str(tools / 'checkpolicy/checkpolicy'), '-M', '-b', '-F', '-o', str(text), str(policy)],
                               check=True, capture_output=True, env=env)
                return [line for line in text.read_text().splitlines() if line.startswith((
                    'allow hal_secure_storage_daemon_default secure_storage_device:dir ',
                    'allow hal_secure_storage_daemon secure_storage_device:dir '))]

            self.assertEqual(compile_rules('original'), [])
            result = candidate.reconcile_s10_secure_storage_mapping(system, vendor)
            rules = compile_rules('restored')
            self.assertTrue(any('search' in line.split() and 'add_name' in line.split() for line in rules), rules)
            self.assertFalse(result['policy_allow_rules_added'])
            mapping = 'system_ext/etc/selinux/mapping/31.0.cil'
            checksum = 'system_ext/etc/selinux/system_ext_sepolicy_and_mapping.sha256'
            self.assertNotIn('(allow ', (system / mapping).read_text())
            for relative, data in before.items():
                if relative not in (mapping, checksum):
                    self.assertEqual((system / relative).read_bytes(), data, relative)
            self.assertNotEqual((system / checksum).read_bytes(), before[checksum])
            with self.assertRaisesRegex(RuntimeError, 'secure-storage mapping'):
                candidate.reconcile_s10_secure_storage_mapping(system, vendor)


if __name__ == '__main__':
    unittest.main()
