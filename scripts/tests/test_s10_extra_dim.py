#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for standalone Extra Dim (ReduceBrightColors) smali and APK helpers."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from build_artisan_control import dex_classes, signing_block
import s10_extra_dim as ed

R37_CAND = ROOT / "out/candidates/yurom-sm-g973f-v35-r37-face"

SEC_SAMPLE = """.class public abstract Lcom/samsung/android/settings/accessibility/SecAccessibilityUtils;
.super Ljava/lang/Object;

.method public static isSupportReduceBrightness(Landroid/content/Context;)Z
    .registers 7

    invoke-virtual {p0}, Landroid/content/Context;->getResources()Landroid/content/res/Resources;
    move-result-object p0
    invoke-static {}, Landroid/content/res/Resources;->getSystem()Landroid/content/res/Resources;
    move-result-object v0
    const-string v1, "bool"
    const-string v2, "android"
    const-string v3, "config_setColorTransformAccelerated"
    invoke-virtual {v0, v3, v1, v2}, Landroid/content/res/Resources;->getIdentifier(Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;)I
    move-result v0
    const-string v1, "ro.surface_flinger.protected_contents"
    const/4 v2, 0x0
    invoke-static {v1, v2}, Landroid/os/SystemProperties;->getBoolean(Ljava/lang/String;Z)Z
    move-result v1
    const/4 v3, 0x1
    if-eqz v1, :cond_40
    const-string v1, "ro.product.vendor.device"
    invoke-static {v1}, Landroid/os/SystemProperties;->get(Ljava/lang/String;)Ljava/lang/String;
    move-result-object v1
    if-nez v1, :cond_25
    goto :goto_3e
    :cond_25
    sget-object v4, Lcom/samsung/android/settings/accessibility/SecAccessibilityUtils;->excludeDeviceNameSet:Ljava/util/HashSet;
    invoke-virtual {v4}, Ljava/util/HashSet;->iterator()Ljava/util/Iterator;
    move-result-object v4
    :cond_2b
    invoke-interface {v4}, Ljava/util/Iterator;->hasNext()Z
    move-result v5
    if-eqz v5, :cond_3e
    invoke-interface {v4}, Ljava/util/Iterator;->next()Ljava/lang/Object;
    move-result-object v5
    check-cast v5, Ljava/lang/String;
    invoke-virtual {v1, v5}, Ljava/lang/String;->startsWith(Ljava/lang/String;)Z
    move-result v5
    if-eqz v5, :cond_2b
    goto :goto_40
    :cond_3e
    :goto_3e
    move v1, v3
    goto :goto_41
    :cond_40
    :goto_40
    move v1, v2
    :goto_41
    if-lez v0, :cond_4c
    invoke-virtual {p0, v0}, Landroid/content/res/Resources;->getBoolean(I)Z
    move-result p0
    if-eqz p0, :cond_4c
    if-eqz v1, :cond_4c
    return v3
    :cond_4c
    return v2
.end method
"""

TILE_SAMPLE = """.class public final Lcom/android/systemui/qs/tiles/ReduceBrightColorsTile;
.super Lcom/android/systemui/qs/tileimpl/QSTileImpl;

.field public final mIsAvailable:Z

.method public final isAvailable()Z
    .registers 7

    iget-boolean v0, p0, Lcom/android/systemui/qs/tiles/ReduceBrightColorsTile;->mIsAvailable:Z
    const/4 v1, 0x0
    if-eqz v0, :cond_54
    iget-object p0, p0, Lcom/android/systemui/qs/tileimpl/QSTileImpl;->mContext:Landroid/content/Context;
    invoke-virtual {p0}, Landroid/content/Context;->getResources()Landroid/content/res/Resources;
    move-result-object p0
    invoke-static {}, Landroid/content/res/Resources;->getSystem()Landroid/content/res/Resources;
    move-result-object v0
    const-string v2, "bool"
    const-string v3, "android"
    const-string v4, "config_setColorTransformAccelerated"
    invoke-virtual {v0, v4, v2, v3}, Landroid/content/res/Resources;->getIdentifier(Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;)I
    move-result v0
    const-string/jumbo v2, "ro.surface_flinger.protected_contents"
    invoke-static {v2, v1}, Landroid/os/SystemProperties;->getBoolean(Ljava/lang/String;Z)Z
    move-result v2
    const/4 v3, 0x1
    if-eqz v2, :cond_48
    const-string/jumbo v2, "ro.product.vendor.device"
    invoke-static {v2}, Landroid/os/SystemProperties;->get(Ljava/lang/String;)Ljava/lang/String;
    move-result-object v2
    if-nez v2, :cond_2d
    goto :goto_46
    :cond_2d
    sget-object v4, Lcom/android/systemui/qs/tiles/ReduceBrightColorsTile;->excludeDeviceNameSet:Ljava/util/HashSet;
    invoke-virtual {v4}, Ljava/util/HashSet;->iterator()Ljava/util/Iterator;
    move-result-object v4
    :cond_33
    invoke-interface {v4}, Ljava/util/Iterator;->hasNext()Z
    move-result v5
    if-eqz v5, :cond_46
    invoke-interface {v4}, Ljava/util/Iterator;->next()Ljava/lang/Object;
    move-result-object v5
    check-cast v5, Ljava/lang/String;
    invoke-virtual {v2, v5}, Ljava/lang/String;->startsWith(Ljava/lang/String;)Z
    move-result v5
    if-eqz v5, :cond_33
    goto :goto_48
    :cond_46
    :goto_46
    move v2, v3
    goto :goto_49
    :cond_48
    :goto_48
    move v2, v1
    :goto_49
    if-lez v0, :cond_54
    invoke-virtual {p0, v0}, Landroid/content/res/Resources;->getBoolean(I)Z
    move-result p0
    if-eqz p0, :cond_54
    if-eqz v2, :cond_54
    return v3
    :cond_54
    return v1
.end method
"""


def _roundtrip(rel_path: str, smali_text: str) -> tuple[bytes, str]:
    with tempfile.TemporaryDirectory(prefix="s10-ed-rt-") as td:
        tmp = Path(td)
        src = tmp / "in" / rel_path
        src.parent.mkdir(parents=True)
        src.write_text(smali_text, encoding="utf-8")
        dex = tmp / "out.dex"
        out = tmp / "out"
        subprocess.run(["smali", "a", str(tmp / "in"), "-o", str(dex)], check=True, capture_output=True)
        subprocess.run(["baksmali", "d", str(dex), "-o", str(out)], check=True, capture_output=True)
        return dex.read_bytes(), (out / rel_path).read_text(encoding="utf-8")


class ExtraDimTests(unittest.TestCase):
    def test_sec_accessibility_utils_smali_compiles_and_is_idempotent(self):
        patched, changed = ed.patch_sec_accessibility_utils_smali(SEC_SAMPLE)
        self.assertTrue(changed)
        self.assertIn("config_setColorTransformAccelerated", patched)
        self.assertNotIn("protected_contents", patched)
        self.assertNotIn("excludeDeviceNameSet", patched)
        dex, rt = _roundtrip("com/samsung/android/settings/accessibility/SecAccessibilityUtils.smali", patched)
        self.assertEqual(dex_classes(dex), [ed.OWNER_SEC_ACCESSIBILITY])
        self.assertEqual(ed.patch_sec_accessibility_utils_smali(patched), (patched, False))
        self.assertEqual(ed.patch_sec_accessibility_utils_smali(rt), (rt, False))

    def test_reduce_bright_colors_tile_smali_compiles_and_is_idempotent(self):
        patched, changed = ed.patch_reduce_bright_colors_tile_smali(TILE_SAMPLE)
        self.assertTrue(changed)
        self.assertIn("config_setColorTransformAccelerated", patched)
        self.assertIn("ReduceBrightColorsTile;->mIsAvailable:Z", patched)
        self.assertNotIn("protected_contents", patched)
        self.assertNotIn("excludeDeviceNameSet", patched)
        dex, rt = _roundtrip("com/android/systemui/qs/tiles/ReduceBrightColorsTile.smali", patched)
        self.assertEqual(dex_classes(dex), [ed.OWNER_REDUCE_TILE])
        self.assertEqual(ed.patch_reduce_bright_colors_tile_smali(patched), (patched, False))
        self.assertEqual(ed.patch_reduce_bright_colors_tile_smali(rt), (rt, False))

    def test_real_apks_in_temp_copy_retain_oem_sig_and_are_idempotent(self):
        sec_src = R37_CAND / "tree/system" / ed.SEC_SETTINGS_REL
        ui_src = R37_CAND / "tree/system" / ed.SYSTEMUI_REL
        if not (sec_src.is_file() and ui_src.is_file()):
            self.skipTest("R37 reference APKs unavailable")
        with tempfile.TemporaryDirectory(prefix="s10-ed-apk-") as td:
            sys_tmp = Path(td) / "system"
            for src, rel in ((sec_src, ed.SEC_SETTINGS_REL), (ui_src, ed.SYSTEMUI_REL)):
                dst = sys_tmp / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)

            sec_orig_sig = signing_block(sec_src.read_bytes())
            ui_orig_sig = signing_block(ui_src.read_bytes())

            res = ed.configure(ROOT, sys_tmp)
            self.assertEqual(res["changed_files"], [ed.SEC_SETTINGS_REL, ed.SYSTEMUI_REL])
            self.assertEqual(signing_block((sys_tmp / ed.SEC_SETTINGS_REL).read_bytes()), sec_orig_sig)
            self.assertEqual(signing_block((sys_tmp / ed.SYSTEMUI_REL).read_bytes()), ui_orig_sig)

            res2 = ed.configure(ROOT, sys_tmp)
            self.assertEqual(res2["changed_files"], [])

    def test_refuses_read_only_reference(self):
        with self.assertRaisesRegex(ValueError, "read-only"):
            ed.configure(ROOT, ROOT / ed.READ_ONLY_REL / "tree/system")


if __name__ == "__main__":
    unittest.main()
