#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Initialise the compositor's requested cpuset without touching the root mask."""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import prepare_oneui9_s10_candidate as prepare


class SurfaceFlingerCpusetTests(unittest.TestCase):
    def test_requested_group_exists_before_start_and_parent_hardlink_survives(self):
        configure = getattr(prepare, "reconcile_s10_surfaceflinger_cpuset", None)
        self.assertIsNotNone(configure, "The service requests /sf, but init never creates that cpuset")
        donor = Path(__file__).resolve().parents[2] / "out/inputs/oneui9-donor/tree/system"
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            system, vendor = root / "system", root / "vendor"
            (system / "etc/init").mkdir(parents=True)
            vendor.mkdir()
            parent = root / "parent.rc"
            shutil.copy2(donor / "etc/init/surfaceflinger.rc", parent)
            original = parent.read_bytes()
            target = system / "etc/init/surfaceflinger.rc"
            os.link(parent, target)
            shutil.copy2(donor / "etc/task_profiles.json", system / "etc/task_profiles.json")
            owner_mode = (target.stat().st_uid, target.stat().st_gid, target.stat().st_mode)
            for board in ("exynos2400", "universal9820"):
                (vendor / "build.prop").write_text(f"ro.board.platform={board}\nro.product.vendor.model=SM-G973F\n")
                if board != "universal9820":
                    with self.assertRaises(RuntimeError):
                        configure(system, vendor)
                    self.assertEqual(target.read_bytes(), original)
            (vendor / "etc").mkdir()
            override = vendor / "etc/task_profiles.json"
            override.write_text(json.dumps({"Profiles": [{"Name": "GpisSfCpusetJoin", "Actions": []}]}))
            with self.assertRaises(RuntimeError):
                configure(system, vendor)
            self.assertEqual(target.read_bytes(), original)
            override.unlink()
            record = configure(system, vendor)
            self.assertEqual(parent.read_bytes(), original)
            self.assertNotEqual(target.stat().st_ino, parent.stat().st_ino)
            self.assertEqual((target.stat().st_uid, target.stat().st_gid, target.stat().st_mode), owner_mode)
            self.assertEqual({name: os.getxattr(target, name) for name in os.listxattr(target)},
                             {name: os.getxattr(parent, name) for name in os.listxattr(parent)})
            self.assertTrue(target.read_bytes().startswith(original))
            actions = [line.split() for line in target.read_text()[len(original):].splitlines() if line.strip() and not line.lstrip().startswith("#")]
            self.assertEqual(actions[0], ["on", "init"])
            self.assertIn(["mkdir", "/dev/cpuset/sf", "0755", "system", "system"], actions)
            for mask in ("cpus", "mems"):
                self.assertIn(["copy", "/dev/cpuset/" + mask, "/dev/cpuset/sf/" + mask], actions)
            for name in ("cpus", "tasks", "cgroup.procs"):
                self.assertIn(["chown", "system", "system", "/dev/cpuset/sf/" + name], actions)
                self.assertIn(["chmod", "0664", "/dev/cpuset/sf/" + name], actions)
            self.assertTrue(all(action[-1].startswith("/dev/cpuset/sf/") for action in actions[2:]))
            self.assertFalse(record["policy_allow_rules_added"])
            self.assertEqual(record["files"]["etc/init/surfaceflinger.rc"], prepare.digest(target))
            with self.assertRaises(RuntimeError):
                configure(system, vendor)


if __name__ == "__main__":
    unittest.main()
