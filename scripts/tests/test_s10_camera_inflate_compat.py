#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Prevent the base-view hook from dispatching into an OEM subclass alias."""
import importlib.util
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
spec = importlib.util.spec_from_file_location("camera_framework_builder", ROOT / "scripts/build_s10_camera_version_compat.py")
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)
BASE_VIEW = """.class public Landroid/view/View;
.super Ljava/lang/Object;

.method protected whitelist onFinishInflate()V
    .locals 0

    return-void
.end method

.method public retained()V
    .locals 0

    return-void
.end method
"""


class CameraInflationCompatibilityTest(unittest.TestCase):
    def test_base_view_hook_never_creates_a_virtual_original_alias(self):
        patch = getattr(builder, "patch_inflate_method", None)
        self.assertTrue(callable(patch), "Base View hook needs a non-virtual no-op insertion; acOriginal collides with SystemUI")
        updated = patch(BASE_VIEW)
        self.assertNotIn("acOriginal$onFinishInflate", updated)
        self.assertNotIn("invoke-virtual", updated)
        self.assertEqual(updated.count("CameraStreamCompat;->afterViewInflated"), 1)
        self.assertIn(BASE_VIEW.split(".method public retained")[1], updated)
        self.assertEqual(updated.count("return-void"), BASE_VIEW.count("return-void"))

    def test_changed_or_repeated_inflation_contract_is_rejected(self):
        patch = getattr(builder, "patch_inflate_method", None)
        self.assertTrue(callable(patch), "The guarded no-op insertion is missing")
        for invalid in (BASE_VIEW.replace(".locals 0", ".locals 1", 1),
                        BASE_VIEW.replace("    return-void", "    const/4 v0, 0x0\n    return-void", 1),
                        BASE_VIEW + BASE_VIEW, patch(BASE_VIEW)):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    patch(invalid)


if __name__ == "__main__":
    unittest.main()
