#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Focused adapter-contract and executable wrapper checks."""
import json
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from build_artisan_control import ROOT,wrap_method,dex_classes


class AdapterContract(unittest.TestCase):
    def test_every_presented_hook_setting_has_an_adapter(self):
        catalogue=json.loads((ROOT/"packages/ArtisanControl/features.json").read_text())
        adapter=runpy.run_path(str(ROOT/"packages/ArtisanControl/adapters/oneui9.py"))["ADAPTER"]
        requested={f["key"] for f in catalogue if f["key"].startswith("ac_")}
        self.assertEqual(requested,set(adapter["features"]))
        self.assertEqual(len(catalogue),len({f["key"] for f in catalogue}))
        for target in adapter["targets"].values():
            paths=[(r["class"],r["method"]) for r in target.get("hooks",[])]
            self.assertEqual(len(paths),len(set(paths)))
            self.assertRegex(target["sha256"],r"^[a-f0-9]{64}$")
            self.assertNotIn("..",Path(target["path"]).parts)

    def test_wrapper_preserves_original_and_assembles_typed_returns(self):
        source='''.class public Lfixture/Methods;
.super Ljava/lang/Object;

.method public sample(JZ)J
    .locals 2
    const-wide/16 v0, 0x2a
    return-wide v0
.end method

.method public static title()Ljava/lang/String;
    .locals 1
    const-string v0, "original"
    return-object v0
.end method

.method public done()V
    .locals 0
    return-void
.end method
'''
        changed=wrap_method(source,"sample(JZ)J")
        changed=wrap_method(changed,"title()Ljava/lang/String;")
        changed=wrap_method(changed,"done()V")
        self.assertIn("invoke-virtual/range {p0 .. p3}, Lfixture/Methods;->acOriginal$sample(JZ)J",changed)
        self.assertIn("invoke-static/range {}, Lfixture/Methods;->acOriginal$title()Ljava/lang/String;",changed)
        self.assertIn('const-string v0, "original"',changed)
        self.assertIn("const-wide/16 v0, 0x2a",changed)
        with tempfile.TemporaryDirectory(prefix="artisan-wrapper-") as temporary:
            folder=Path(temporary);(folder/"Methods.smali").write_text(changed)
            dex=folder/"classes.dex"
            subprocess.run(["smali","a","-o",str(dex),str(folder)],check=True,capture_output=True)
            self.assertEqual(dex_classes(dex.read_bytes()),["Lfixture/Methods;"])

    def test_unknown_or_duplicate_methods_are_rejected(self):
        source=".class public Lfixture/Test;\n.super Ljava/lang/Object;\n"
        with self.assertRaises(ValueError):wrap_method(source,"missing()V")
        native=source+".method public native missing()V\n.end method"
        with self.assertRaises(ValueError):wrap_method(native,"missing()V")

    def test_features_catalogue_has_complete_en_and_fr_localizations(self):
        catalogue=json.loads((ROOT/"packages/ArtisanControl/features.json").read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(catalogue),81)
        for item in catalogue:
            key=item["key"]
            for suffix in ("en","fr"):
                self.assertTrue(item.get(f"section_{suffix}"),f"Missing section_{suffix} for {key}")
                self.assertTrue(item.get(f"label_{suffix}"),f"Missing label_{suffix} for {key}")
                if "description" in item:
                    self.assertTrue(item.get(f"description_{suffix}"),f"Missing description_{suffix} for {key}")
                if "choices" in item:
                    localized=item.get(f"choices_{suffix}")
                    self.assertIsInstance(localized,dict,f"Missing choices_{suffix} for {key}")
                    self.assertEqual(set(localized.keys()),set(item["choices"].keys()),f"Choice keys mismatch for {key}")
                    for k,val in localized.items():
                        self.assertTrue(val,f"Empty choice label {k} for {key} ({suffix})")

    def test_artisan_i18n_and_full_source_compile_including_standalone_media_output(self):
        android_jar=ROOT/"out/host-tools/android-sdk-36/platform/android-36-ext19/android.jar"
        d8_jar=ROOT/"out/host-tools/android-sdk-36/build-tools/android-16/lib/d8.jar"
        src_root=ROOT/"packages/ArtisanControl"
        with tempfile.TemporaryDirectory(prefix="artisan-i18n-compile-") as temporary:
            temp=Path(temporary)
            stubs=temp/"stubs";classes=temp/"classes";dex_dir=temp/"dex";probe_dir=temp/"probe";media_dir=temp/"media"
            for d in (stubs,classes,dex_dir,probe_dir,media_dir):d.mkdir()
            stub_sources=sorted((src_root/"stubs").rglob("*.java"))
            subprocess.run(["javac","--release","8","-classpath",str(android_jar),"-d",str(stubs),*map(str,stub_sources)],check=True,capture_output=True)
            all_java=sorted((src_root/"src").rglob("*.java"))
            subprocess.run(["javac","--release","8","-classpath",f"{android_jar}:{stubs}","-d",str(classes),*map(str,all_java)],check=True,capture_output=True)
            settings_classes=sorted((classes/"com/android/settings/artisan").rglob("*.class"))
            broker_classes=sorted((classes/"com/artisanrom/control").glob("RootBroker*.class"))
            self.assertTrue(any(p.name=="ArtisanI18n.class" for p in settings_classes))
            self.assertTrue(any(p.name=="RootBrokerPerformance.class" for p in broker_classes))
            settings_dex=dex_dir/"settings";broker_dex=dex_dir/"broker"
            settings_dex.mkdir();broker_dex.mkdir()
            subprocess.run(["java","-cp",str(d8_jar),"com.android.tools.r8.D8","--min-api","31","--lib",str(android_jar),"--classpath",str(stubs),"--output",str(settings_dex),*map(str,settings_classes)],check=True,capture_output=True)
            subprocess.run(["java","-cp",str(d8_jar),"com.android.tools.r8.D8","--min-api","31","--lib",str(android_jar),"--classpath",str(stubs),"--output",str(broker_dex),*map(str,broker_classes)],check=True,capture_output=True)
            owners=dex_classes((settings_dex/"classes.dex").read_bytes())
            self.assertTrue(all(o.startswith("Lcom/android/settings/artisan/") for o in owners),owners)

            # MediaOutput must still compile standalone without ArtisanI18n (required by MediaOutputProbe).
            subprocess.run([
                "javac","--release","11","-classpath",str(android_jar),"-d",str(media_dir),
                str(src_root/"src/com/android/settings/artisan/MediaOutput.java"),
                str(Path(__file__).parent/"android/artisan-settings/MediaOutputProbe.java"),
            ],check=True,capture_output=True)

            # Host Java check of ArtisanI18n locale mapping and broker message translations.
            i18n_probe=probe_dir/"ArtisanI18nProbe.java"
            i18n_probe.write_text('''package com.android.settings.artisan;
import java.util.Locale;
public final class ArtisanI18nProbe {
    private static void eq(String a, String b) { if (!a.equals(b)) throw new AssertionError(a + " != " + b); }
    public static void main(String[] args) {
        eq(ArtisanI18n.languageForLocale(new Locale("tr", "TR")), "tr");
        eq(ArtisanI18n.languageForLocale(new Locale("fr", "FR")), "fr");
        eq(ArtisanI18n.languageForLocale(new Locale("en", "US")), "en");
        eq(ArtisanI18n.languageForLocale(new Locale("es", "ES")), "en");
        eq(ArtisanI18n.languageForLocale(new Locale("de", "DE")), "en");
        eq(ArtisanI18n.localizeBrokerText("tr", "ROM performans açılış kontrolü bekleniyor"), "ROM performans açılış kontrolü bekleniyor");
        eq(ArtisanI18n.localizeBrokerText("en", "ROM performans açılış kontrolü bekleniyor"), "Waiting for ROM performance boot check");
        eq(ArtisanI18n.localizeBrokerText("fr", "ROM performans açılış kontrolü bekleniyor"), "En attente de la vérification des performances au démarrage");
        eq(ArtisanI18n.localizeBrokerText("en", "OC için doğrulanmış kernel gerekli"), "Verified OC kernel required");
        eq(ArtisanI18n.localizeBrokerText("fr", "OC için doğrulanmış kernel gerekli"), "Noyau OC vérifié requis");
        eq(ArtisanI18n.localizeBrokerText("en", "ROM profili; sensör okunamadı"), "ROM profile; failed to read sensors");
        eq(ArtisanI18n.localizeBrokerText("fr", "Kernel değeri doğrulanamadı: big"), "Impossible de vérifier la valeur du noyau : big");
    }
}
''')
            subprocess.run(["javac","--release","8","-classpath",f"{android_jar}:{classes}","-d",str(probe_dir),str(i18n_probe)],check=True,capture_output=True)
            subprocess.run(["java","-cp",f"{probe_dir}:{classes}","com.android.settings.artisan.ArtisanI18nProbe"],check=True)


if __name__=="__main__":unittest.main()
