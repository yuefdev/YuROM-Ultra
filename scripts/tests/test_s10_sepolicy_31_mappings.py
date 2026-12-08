#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for s10_sepolicy_31_mappings."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import s10_sepolicy_31_mappings as sepol31


def _build_synthetic_tree(root: Path, *, with_preexisting_remotedisplay: bool = False) -> tuple[Path, Path]:
    sys_dir = root / "system"
    ven_dir = root / "vendor"
    (sys_dir / "etc/selinux/mapping").mkdir(parents=True)
    (sys_dir / "system_ext/etc/selinux/mapping").mkdir(parents=True)
    (sys_dir / "product/etc/selinux").mkdir(parents=True)
    (ven_dir / "etc/selinux").mkdir(parents=True)

    (sys_dir / "etc/selinux/plat_sepolicy.cil").write_text(
        "(type exported_wifi_prop)\n"
        "(type lpm)\n"
        "(type remotedisplay)\n"
        "(type remotedisplay_service)\n"
        "(type charon)\n"
        "(type fsck)\n",
        encoding="utf-8",
    )
    (sys_dir / "system_ext/etc/selinux/system_ext_sepolicy.cil").write_text(
        "(type dex_service)\n"
        "(type multidisplay_service)\n",
        encoding="utf-8",
    )
    (sys_dir / "product/etc/selinux/product_sepolicy.cil").write_text("", encoding="utf-8")
    (sys_dir / "etc/selinux/mapping/31.0.cil").write_text(
        "(typeattribute fsck_31_0)\n"
        "(typeattributeset fsck_31_0 (fsck))\n",
        encoding="utf-8",
    )
    (sys_dir / "etc/selinux/plat_property_contexts").write_text(
        "persist.sys.            u:object_r:system_prop:s0\n"
        "persist.sys.unica.pif u:object_r:exported_system_prop:s0 exact bool\n",
        encoding="utf-8",
    )
    (ven_dir / "etc/selinux/plat_pub_versioned.cil").write_text(
        "(typeattribute exported_wifi_prop_31_0)\n"
        "(typeattribute lpm_31_0)\n"
        "(typeattribute dex_service_31_0)\n"
        "(typeattribute multidisplay_service_31_0)\n"
        "(typeattribute remotedisplay_31_0)\n"
        "(typeattribute remotedisplay_service_31_0)\n"
        "(typeattribute charon_31_0)\n"
        "(typeattribute ghost_missing_31_0)\n",
        encoding="utf-8",
    )
    extra = "(typeattributeset remotedisplay_31_0 (remotedisplay))\n" if with_preexisting_remotedisplay else ""
    (ven_dir / "etc/selinux/vendor_sepolicy.cil").write_text(
        "(allow lpm_31_0 graphics_device (chr_file (read write)))\n"
        "(allow macloader exported_wifi_prop_31_0 (property_service (set)))\n"
        + extra,
        encoding="utf-8",
    )
    return sys_dir, ven_dir


class Sepolicy31MappingsTests(unittest.TestCase):
    def test_restores_safe_types_excludes_conflicts_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as td:
            sys_dir, ven_dir = _build_synthetic_tree(Path(td))
            res1 = sepol31.configure(Path(td), sys_dir, ven_dir, recompile_sepolicy=False)
            self.assertTrue(res1["vendor_sepolicy_updated"])
            self.assertEqual(res1["accepted_count"], 4)
            self.assertEqual(
                res1["excluded_types"],
                ["charon", "remotedisplay", "remotedisplay_service"],
            )
            self.assertEqual(res1["sidekey_prop_status"], "updated")

            cil_text = (ven_dir / "etc/selinux/vendor_sepolicy.cil").read_text(encoding="utf-8")
            self.assertIn(sepol31.BLOCK_START, cil_text)
            self.assertIn(sepol31.BLOCK_END, cil_text)
            for mapped in ("lpm", "exported_wifi_prop", "dex_service", "multidisplay_service"):
                self.assertIn(f"(typeattributeset {mapped}_31_0 ({mapped}))", cil_text)
            self.assertNotIn("(typeattributeset charon_31_0", cil_text)
            self.assertNotIn("(typeattributeset remotedisplay_31_0", cil_text)
            self.assertNotIn("ghost_missing_31_0", cil_text)
            self.assertNotIn("(typeattributeset fsck_31_0", cil_text)
            self.assertIn("; excluded charon_31_0: bpfloader.te:89", cil_text)
            self.assertIn("; excluded remotedisplay_31_0: vold.te:416", cil_text)

            prop_ctx = (sys_dir / "etc/selinux/plat_property_contexts").read_text(encoding="utf-8")
            self.assertIn(sepol31.SIDEKEY_PROP_LINE, prop_ctx)

            # Second run must be a no-op
            res2 = sepol31.configure(Path(td), sys_dir, ven_dir, recompile_sepolicy=False)
            self.assertFalse(res2["vendor_sepolicy_updated"])
            self.assertEqual(res2["sidekey_prop_status"], "unchanged")
            self.assertEqual((ven_dir / "etc/selinux/vendor_sepolicy.cil").read_text(encoding="utf-8"), cil_text)

    def test_replaces_stale_block_without_touching_subsequent_rules(self):
        with tempfile.TemporaryDirectory() as td:
            sys_dir, ven_dir = _build_synthetic_tree(Path(td))
            cil = ven_dir / "etc/selinux/vendor_sepolicy.cil"
            cil.write_text(
                cil.read_text(encoding="utf-8")
                + f"{sepol31.BLOCK_START}\n(typeattributeset lpm_31_0 (lpm))\n{sepol31.BLOCK_END}\n"
                + "; post-block marker\n(allow init self (process (fork)))\n",
                encoding="utf-8",
            )
            sepol31.configure(Path(td), sys_dir, ven_dir, recompile_sepolicy=False)
            updated = cil.read_text(encoding="utf-8")
            self.assertEqual(updated.count(sepol31.BLOCK_START), 1)
            self.assertIn("; post-block marker\n(allow init self (process (fork)))\n", updated)
            self.assertLess(updated.index(sepol31.BLOCK_END), updated.index("; post-block marker"))
            res_noop = sepol31.configure(Path(td), sys_dir, ven_dir, recompile_sepolicy=False)
            self.assertFalse(res_noop["vendor_sepolicy_updated"])

    def test_updates_stale_sidekey_context_and_supports_sar_root(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "sar"
            (root / "system").mkdir(parents=True)
            sys_dir, ven_dir = _build_synthetic_tree(root / "sar_inner")
            sar_sys = root / "system"
            (root / "sar_inner/system").rename(sar_sys)
            (root / "etc").symlink_to("system/etc")
            prop_ctx = sar_sys / "etc/selinux/plat_property_contexts"
            prop_ctx.write_text(
                prop_ctx.read_text(encoding="utf-8")
                + "persist.sys.yurom.sidekey_fix_r8 u:object_r:system_prop:s0\n",
                encoding="utf-8",
            )
            res = sepol31.configure(root, root, ven_dir, recompile_sepolicy=False)
            self.assertEqual(res["sidekey_prop_status"], "updated")
            lines = prop_ctx.read_text(encoding="utf-8").splitlines()
            matches = [l for l in lines if l.startswith("persist.sys.yurom.sidekey_fix_r8 ")]
            self.assertEqual(matches, [sepol31.SIDEKEY_PROP_LINE])


if __name__ == "__main__":
    unittest.main()
