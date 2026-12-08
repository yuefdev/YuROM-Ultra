#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from s10_security_applock import patch_rkp_product_prop


class RkpCompatibilityTests(unittest.TestCase):
    def test_only_tee_provisioning_policy_changes(self):
        before = ("ro.product.first_api_level=28\n"
                  "remote_provisioning.tee.rkp_only=1\n"
                  "remote_provisioning.strongbox.rkp_only=true\n"
                  "persist.sys.unica.keybox=false\n")
        after = patch_rkp_product_prop(before)
        self.assertEqual(after, before.replace("tee.rkp_only=1", "tee.rkp_only=false"))
        self.assertEqual(patch_rkp_product_prop(after), after)

    def test_known_boolean_encodings(self):
        for value in ("0", "1", "true", "false"):
            self.assertEqual(patch_rkp_product_prop("remote_provisioning.tee.rkp_only=" + value + "\n"),
                             "remote_provisioning.tee.rkp_only=false\n")

    def test_unexpected_and_duplicate_input_rejected(self):
        for text in ("", "# remote_provisioning.tee.rkp_only=1\n",
                     "remote_provisioning.tee.rkp_only=unknown\n",
                     "remote_provisioning.tee.rkp_only=1\nremote_provisioning.tee.rkp_only=0\n"):
            with self.assertRaises(ValueError):
                patch_rkp_product_prop(text)


if __name__ == "__main__":
    unittest.main()
