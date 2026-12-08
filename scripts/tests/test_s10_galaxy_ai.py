#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit & host-JVM tests for Polish localization, Gallery AI staging, and automatic Galaxy S26 hooks."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import xml.etree.ElementTree as ET
import zipfile

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
CHECKOUT = SCRIPTS_DIR.parent
sys.path.insert(0, str(SCRIPTS_DIR))

import s10_galaxy_ai


SAMPLE_KNOX_SMALI = """.class public final Lio/mesalabs/unica/KnoxPatchHooks;
.super Ljava/lang/Object;
.source "KnoxPatchHooks.java"

.field private static volatile blacklist sPackageName:Ljava/lang/String;

.method public static blacklist init(Landroid/content/Context;)V
    .locals 5

    invoke-virtual {p0}, Landroid/content/Context;->getPackageName()Ljava/lang/String;

    move-result-object v0

    invoke-static {v0}, Landroid/text/TextUtils;->isEmpty(Ljava/lang/CharSequence;)Z

    move-result v1

    if-eqz v1, :cond_b

    return-void

    :cond_b
    sput-object v0, Lio/mesalabs/unica/KnoxPatchHooks;->sPackageName:Ljava/lang/String;

    invoke-virtual {p0}, Landroid/content/Context;->getPackageManager()Landroid/content/pm/PackageManager;

    move-result-object p0

    return-void
.end method

.method public static blacklist onSystemPropertiesGet(Ljava/lang/String;)Ljava/lang/String;
    .locals 3

    const-string v0, "ro.build.type"

    invoke-virtual {p0, v0}, Ljava/lang/String;->equals(Ljava/lang/Object;)Z

    move-result v0

    if-eqz v0, :cond_f

    const-string v0, "eng"

    goto :goto_1f

    :cond_f
    const-string v0, "ro.security.keystore.keytype"

    invoke-virtual {p0, v0}, Ljava/lang/String;->equals(Ljava/lang/Object;)Z

    move-result v0

    if-eqz v0, :cond_1e

    const-string v0, ""

    goto :goto_1f

    :cond_1e
    const/4 v0, 0x0

    :goto_1f
    if-eqz v0, :cond_43

    invoke-static {v0}, Lio/mesalabs/unica/KnoxPatchHooks;->dlog(Ljava/lang/String;)V

    :cond_43
    return-object v0
.end method
"""

SAMPLE_SYSPROP_SMALI = """.class public Landroid/os/SystemProperties;
.super Ljava/lang/Object;

.method public static whitelist getInt(Ljava/lang/String;I)I
    .locals 0
    .annotation runtime Landroid/annotation/SystemApi;
    .end annotation

    invoke-static {p0, p1}, Landroid/os/SystemProperties;->native_get_int(Ljava/lang/String;I)I

    move-result p0

    return p0
.end method
"""

SAMPLE_SYSCONFIG_SMALI = """.class public Lcom/android/server/SystemConfig;
.super Ljava/lang/Object;

.method public readPublicLibrariesListFile(Ljava/io/File;)V
    .registers 2
    return-void
.end method

.method public final readPublicNativeLibrariesList()V
    .registers 10

    new-instance v0, Ljava/io/File;

    const-string v1, "/vendor/etc/public.libraries.txt"

    invoke-direct {v0, v1}, Ljava/io/File;-><init>(Ljava/lang/String;)V

    invoke-virtual {p0, v0}, Lcom/android/server/SystemConfig;->readPublicLibrariesListFile(Ljava/io/File;)V

    const-string v0, "/system_ext/etc"

    const-string v1, "/product/etc"

    return-void
.end method
"""

SAMPLE_MIN_PIF_SMALI = """.class public final Lio/mesalabs/unica/PlayIntegrityHooks;
.super Ljava/lang/Object;
"""


class GalaxyAiAndPolishTests(unittest.TestCase):
    def test_yurom_updater_polish_strings_parity(self) -> None:
        res_dir = CHECKOUT / "packages/YuROMUpdater/res"
        en_root = ET.parse(res_dir / "values/strings.xml").getroot()
        pl_root = ET.parse(res_dir / "values-pl/strings.xml").getroot()

        en_map = {el.attrib["name"]: (el.text or "") for el in en_root.findall("string")}
        pl_map = {el.attrib["name"]: (el.text or "") for el in pl_root.findall("string")}

        self.assertEqual(set(en_map.keys()), set(pl_map.keys()))
        fmt_re = re.compile(r"%\d+\$[sd]")
        for key, en_val in en_map.items():
            pl_val = pl_map[key]
            self.assertTrue(pl_val.strip(), f"Empty Polish string for {key}")
            self.assertEqual(
                sorted(fmt_re.findall(en_val)),
                sorted(fmt_re.findall(pl_val)),
                f"Placeholder mismatch for {key}: {en_val!r} vs {pl_val!r}",
            )

    def test_artisan_features_json_polish_and_no_ai_toggle(self) -> None:
        features = json.loads((CHECKOUT / "packages/ArtisanControl/features.json").read_text(encoding="utf-8"))
        self.assertIsInstance(features, list)
        self.assertEqual(len(features), 83)
        for item in features:
            self.assertNotEqual(item.get("key"), "persist.sys.yurom.galaxy_ai_profile")
            self.assertTrue(item.get("section_pl", "").strip(), f"Missing section_pl in {item.get('key')}")
            self.assertTrue(item.get("label_pl", "").strip(), f"Missing label_pl in {item.get('key')}")
            if (item.get("description") or "").strip():
                self.assertTrue(item.get("description_pl", "").strip(), f"Missing description_pl in {item.get('key')}")
            if "choices" in item:
                self.assertIn("choices_pl", item, f"Missing choices_pl in {item.get('key')}")
                self.assertEqual(set(item["choices"].keys()), set(item["choices_pl"].keys()))
                for k, v in item["choices_pl"].items():
                    self.assertTrue(str(v).strip(), f"Empty choices_pl[{k}] in {item.get('key')}")

    def test_artisan_i18n_host_jvm_polish(self) -> None:
        src = CHECKOUT / "packages/ArtisanControl/src/com/android/settings/artisan/ArtisanI18n.java"
        with tempfile.TemporaryDirectory(prefix="artisan-i18n-jvm-") as td:
            tmp = Path(td)
            stubs = tmp / "stubs"
            out = tmp / "out"
            out.mkdir()
            (stubs / "android/content/res").mkdir(parents=True)
            (stubs / "android/os").mkdir(parents=True)
            (stubs / "org/json").mkdir(parents=True)
            (stubs / "android/os/LocaleList.java").write_text(
                "package android.os;\nimport java.util.Locale;\npublic final class LocaleList {\n"
                "  private final Locale[] items;\n  public LocaleList(Locale... items) { this.items = items; }\n"
                "  public boolean isEmpty() { return items.length == 0; }\n"
                "  public Locale get(int i) { return items[i]; }\n}\n",
                encoding="utf-8",
            )
            (stubs / "android/content/res/Configuration.java").write_text(
                "package android.content.res;\nimport android.os.LocaleList;\nimport java.util.Locale;\n"
                "public class Configuration {\n  public Locale locale;\n  private LocaleList list;\n"
                "  public void setLocales(LocaleList l) { this.list = l; }\n"
                "  public LocaleList getLocales() { return list; }\n}\n",
                encoding="utf-8",
            )
            (stubs / "android/content/Context.java").write_text(
                "package android.content;\nimport android.content.res.Resources;\npublic class Context {\n"
                "  private final Resources res;\n  public Context(Resources res) { this.res = res; }\n"
                "  public Resources getResources() { return res; }\n}\n",
                encoding="utf-8",
            )
            (stubs / "android/content/res/Resources.java").write_text(
                "package android.content.res;\npublic class Resources {\n"
                "  private final Configuration cfg;\n  public Resources(Configuration cfg) { this.cfg = cfg; }\n"
                "  public Configuration getConfiguration() { return cfg; }\n}\n",
                encoding="utf-8",
            )
            (stubs / "org/json/JSONObject.java").write_text(
                "package org.json;\nimport java.util.*;\npublic class JSONObject {\n"
                "  private final Map<String, Object> m = new HashMap<>();\n"
                "  public void put(String k, Object v) { m.put(k, v); }\n"
                "  public String optString(String k, String d) { Object v = m.get(k); return v instanceof String ? (String) v : d; }\n"
                "  public JSONObject optJSONObject(String k) { Object v = m.get(k); return v instanceof JSONObject ? (JSONObject) v : null; }\n"
                "}\n",
                encoding="utf-8",
            )
            harness = tmp / "TestHarness.java"
            harness.write_text(
                "package com.android.settings.artisan;\n"
                "import android.content.Context;\nimport android.content.res.Configuration;\n"
                "import android.content.res.Resources;\nimport android.os.LocaleList;\n"
                "import java.util.Locale;\nimport org.json.JSONObject;\n"
                "public class TestHarness {\n"
                "  static void req(boolean ok, String m) { if (!ok) throw new AssertionError(m); }\n"
                "  static Context ctxFor(Locale loc) {\n"
                "    Configuration c = new Configuration(); c.setLocales(new LocaleList(loc));\n"
                "    return new Context(new Resources(c));\n"
                "  }\n"
                "  public static void main(String[] args) {\n"
                "    req(\"pl\".equals(ArtisanI18n.languageForLocale(new Locale(\"pl\", \"PL\"))), \"pl locale\");\n"
                "    req(\"pl\".equals(ArtisanI18n.languageForLocale(Locale.forLanguageTag(\"pl\"))), \"pl tag\");\n"
                "    req(\"fr\".equals(ArtisanI18n.languageForLocale(Locale.FRENCH)), \"fr\");\n"
                "    req(\"tr\".equals(ArtisanI18n.languageForLocale(new Locale(\"tr\", \"TR\"))), \"tr\");\n"
                "    req(\"en\".equals(ArtisanI18n.languageForLocale(Locale.GERMAN)), \"fallback en\");\n"
                "    Context plCtx = ctxFor(new Locale(\"pl\", \"PL\"));\n"
                "    req(\"PL\".equals(ArtisanI18n.pick(plCtx, \"TR\", \"EN\", \"FR\", \"PL\")), \"pick pl\");\n"
                "    req(\"EN\".equals(ArtisanI18n.pick(ctxFor(Locale.GERMAN), \"TR\", \"EN\", \"FR\", \"PL\")), \"pick fallback en\");\n"
                "    JSONObject obj = new JSONObject();\n"
                "    obj.put(\"label\", \"ETK\"); obj.put(\"label_en\", \"LBL\"); obj.put(\"label_pl\", \"EtykietaPL\");\n"
                "    JSONObject cPl = new JSONObject(); cPl.put(\"s26\", \"Profil S26\");\n"
                "    obj.put(\"choices_pl\", cPl);\n"
                "    req(\"EtykietaPL\".equals(ArtisanI18n.field(plCtx, obj, \"label\")), \"field pl\");\n"
                "    req(ArtisanI18n.choices(plCtx, obj) == cPl, \"choices pl\");\n"
                "    String b1 = ArtisanI18n.localizeBrokerText(\"pl\", \"ROM profili\");\n"
                "    req(\"Profil ROM\".equals(b1), \"broker exact pl: \" + b1);\n"
                "    String b2 = ArtisanI18n.localizeBrokerText(\"pl\", \"geri y\\u00fckleme: sens\\u00f6r okunamad\\u0131\");\n"
                "    req(\"przywracanie: nie uda\\u0142o si\\u0119 odczyta\\u0107 czujnik\\u00f3w\".equals(b2), \"broker prefix pl: \" + b2);\n"
                "    System.out.println(\"ARTISAN_I18N_JVM_OK\");\n"
                "  }\n}\n",
                encoding="utf-8",
            )
            stub_files = [str(p) for p in stubs.rglob("*.java")]
            subprocess.run(["javac", "--release", "8", "-d", str(out), *stub_files, str(src), str(harness)], check=True)
            res = subprocess.run(
                ["java", "-cp", str(out), "com.android.settings.artisan.TestHarness"],
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertIn("ARTISAN_I18N_JVM_OK", res.stdout)

    def test_compile_galaxy_ai_hooks_smali_single_class(self) -> None:
        smali = s10_galaxy_ai.compile_galaxy_ai_hooks_smali(CHECKOUT)
        self.assertIn(".class public final Lio/mesalabs/unica/GalaxyAiHooks;", smali)
        self.assertIn(".method public static init(Landroid/content/Context;)V", smali)
        self.assertIn(".method public static onSystemPropertiesGet(Ljava/lang/String;)Ljava/lang/String;", smali)
        self.assertIn(".method public static onSystemPropertiesGetInt(Ljava/lang/String;)Ljava/lang/Integer;", smali)
        self.assertNotIn("SM-S926B", smali)
        self.assertNotIn('"m1s"', smali)
        self.assertIn('"essi"', smali)
        self.assertIn("SM-S942B", smali)
        self.assertIn("com.samsung.android.offline.languagemodel", smali)
        self.assertIn("com.samsung.android.offline.language.model", smali)
        self.assertIn("com.samsung.android.aicore", smali)
        self.assertIn("com.samsung.android.intellivoiceservice", smali)
        self.assertIn("com.samsung.android.aioskernelservice", smali)
        self.assertIn("com.samsung.android.visual.cloudcore", smali)
        self.assertIn("com.samsung.android.app.sketchbook", smali)
        self.assertIn("ro.factory.model", smali)
        self.assertIn("ro.build.flavor", smali)
        self.assertIn("ro.build.display.id", smali)

    def test_galaxy_ai_hooks_host_jvm_auto_s26_behavior(self) -> None:
        src = CHECKOUT / s10_galaxy_ai.HOOK_JAVA_REL
        with tempfile.TemporaryDirectory(prefix="galaxy-ai-jvm-") as td:
            tmp = Path(td)
            stubs = tmp / "stubs"
            out = tmp / "out"
            out.mkdir()
            (stubs / "android/app").mkdir(parents=True)
            (stubs / "android/content").mkdir(parents=True)
            (stubs / "android/os").mkdir(parents=True)
            (stubs / "android/app/Application.java").write_text(
                "package android.app;\npublic class Application {\n"
                "  public static String sProc = \"\";\n"
                "  public static String getProcessName() { return sProc; }\n}\n",
                encoding="utf-8",
            )
            (stubs / "android/content/Context.java").write_text(
                "package android.content;\npublic class Context {\n"
                "  private final String pkg;\n  public Context(String pkg) { this.pkg = pkg; }\n"
                "  public String getPackageName() { return pkg; }\n}\n",
                encoding="utf-8",
            )
            (stubs / "android/os/Build.java").write_text(
                "package android.os;\npublic class Build {\n"
                "  public static String MODEL = \"SM-G973F\";\n"
                "  public static String DEVICE = \"beyond1\";\n"
                "  public static String PRODUCT = \"beyond1ltexx\";\n"
                "  public static String BRAND = \"samsung\";\n"
                "  public static String MANUFACTURER = \"samsung\";\n"
                "  public static String ID = \"orig_id\";\n"
                "  public static String DISPLAY = \"orig_display\";\n"
                "  public static String FINGERPRINT = \"orig_fp\";\n"
                "  public static class VERSION {\n"
                "    public static int DEVICE_INITIAL_SDK_INT = 28;\n"
                "    public static String INCREMENTAL = \"orig_inc\";\n"
                "  }\n"
                "  public static void reset() {\n"
                "    MODEL = \"SM-G973F\"; DEVICE = \"beyond1\"; PRODUCT = \"beyond1ltexx\";\n"
                "    ID = \"orig_id\"; DISPLAY = \"orig_display\"; FINGERPRINT = \"orig_fp\";\n"
                "    VERSION.DEVICE_INITIAL_SDK_INT = 28; VERSION.INCREMENTAL = \"orig_inc\";\n"
                "  }\n}\n",
                encoding="utf-8",
            )
            harness = tmp / "HooksTest.java"
            harness.write_text(
                "package io.mesalabs.unica;\nimport android.app.Application;\nimport android.content.Context;\n"
                "import android.os.Build;\n"
                "public class HooksTest {\n"
                "  static void req(boolean ok, String m) { if (!ok) throw new AssertionError(m); }\n"
                "  public static void main(String[] args) {\n"
                "    // Excluded system_server even when constructing Context for target package\n"
                "    Build.reset(); Application.sProc = \"system_server\";\n"
                "    GalaxyAiHooks.init(new Context(\"com.samsung.android.scpm\"));\n"
                "    req(\"SM-G973F\".equals(Build.MODEL), \"system_server untouched\");\n"
                "    req(\"orig_id\".equals(Build.ID), \"system_server id untouched\");\n"
                "    req(GalaxyAiHooks.onSystemPropertiesGet(\"ro.product.model\") == null, \"no get when inactive\");\n"
                "    req(GalaxyAiHooks.onSystemPropertiesGetInt(\"ro.product.first_api_level\") == null, \"no int when inactive\");\n"
                "    // Process/package mismatch must stay inactive\n"
                "    Build.reset(); Application.sProc = \"com.example.other\";\n"
                "    GalaxyAiHooks.init(new Context(\"com.sec.android.app.samsungapps\"));\n"
                "    req(\"SM-G973F\".equals(Build.MODEL), \"mismatch process untouched\");\n"
                "    // Excluded Settings / SystemUI / Camera / GMS / YuROMUpdater\n"
                "    for (String p : new String[]{\"com.android.settings\", \"com.android.systemui\", \"com.sec.android.app.camera\", \"com.google.android.gms\", \"com.yurom.updater\"}) {\n"
                "      Build.reset(); Application.sProc = p; GalaxyAiHooks.init(new Context(p));\n"
                "      req(\"SM-G973F\".equals(Build.MODEL), \"excluded \" + p);\n"
                "      req(\"beyond1\".equals(Build.DEVICE), \"excluded device \" + p);\n"
                "    }\n"
                "    // Targeted packages + subprocesses always auto-spoof S26 (SM-S942B / essi)\n"
                "    String[] cases = new String[]{\n"
                "      \"com.samsung.android.app.interpreter\", \"com.sec.android.app.samsungapps\",\n"
                "      \"com.samsung.android.scpm\", \"com.samsung.android.scs\",\n"
                "      \"com.samsung.android.offline.languagemodel\", \"com.samsung.android.offline.language.model\",\n"
                "      \"com.samsung.android.aicore\", \"com.samsung.android.intellivoiceservice\",\n"
                "      \"com.samsung.android.aioskernelservice\", \"com.samsung.SMT\",\n"
                "      \"com.samsung.android.visual.cloudcore\", \"com.samsung.android.app.sketchbook\",\n"
                "      \"com.sec.android.mimage.photoretouching\", \"com.sec.android.gallery3d\"\n"
                "    };\n"
                "    for (int i = 0; i < cases.length; i++) {\n"
                "      String pkg = cases[i];\n"
                "      String proc = (i == 4) ? (pkg + \":worker\") : pkg;\n"
                "      Build.reset(); GalaxyAiHooks.init(null);\n"
                "      Application.sProc = proc;\n"
                "      GalaxyAiHooks.init(new Context(pkg));\n"
                "      req(\"SM-S942B\".equals(Build.MODEL), \"s26 model \" + pkg);\n"
                "      req(\"essi\".equals(Build.DEVICE), \"s26 device \" + pkg);\n"
                "      req(\"m1sxxx\".equals(Build.PRODUCT), \"s26 product \" + pkg);\n"
                "      req(\"CP2A.260605.016\".equals(Build.ID), \"s26 build id \" + pkg);\n"
                "      req(\"CP2A.260605.016.S942BXXU4ZZH6.XGSI\".equals(Build.DISPLAY), \"s26 display \" + pkg);\n"
                "      req(\"S942BXXU4ZZH6\".equals(Build.VERSION.INCREMENTAL), \"s26 incremental \" + pkg);\n"
                "      req(\"samsung/m1sxxx/essi:17/CP2A.260605.016/S942BXXU4ZZH6:user/release-keys\".equals(Build.FINGERPRINT), \"s26 fp \" + pkg);\n"
                "      req(36 == Build.VERSION.DEVICE_INITIAL_SDK_INT, \"s26 first api \" + pkg);\n"
                "      req(\"SM-S942B\".equals(GalaxyAiHooks.onSystemPropertiesGet(\"ro.product.model\")), \"prop model\");\n"
                "      req(\"SM-S942B\".equals(GalaxyAiHooks.onSystemPropertiesGet(\"ro.factory.model\")), \"prop factory model\");\n"
                "      req(\"essi\".equals(GalaxyAiHooks.onSystemPropertiesGet(\"ro.product.system.device\")), \"prop device\");\n"
                "      req(\"m1sxxx\".equals(GalaxyAiHooks.onSystemPropertiesGet(\"ro.build.product\")), \"prop product\");\n"
                "      req(\"m1sxxx-user\".equals(GalaxyAiHooks.onSystemPropertiesGet(\"ro.build.flavor\")), \"prop flavor\");\n"
                "      req(\"CP2A.260605.016\".equals(GalaxyAiHooks.onSystemPropertiesGet(\"ro.build.id\")), \"prop id\");\n"
                "      req(\"CP2A.260605.016.S942BXXU4ZZH6.XGSI\".equals(GalaxyAiHooks.onSystemPropertiesGet(\"ro.build.display.id\")), \"prop display\");\n"
                "      req(\"S942BXXU4ZZH6\".equals(GalaxyAiHooks.onSystemPropertiesGet(\"ro.build.PDA\")), \"prop PDA\");\n"
                "      req(\"S942BXXU4ZZH6\".equals(GalaxyAiHooks.onSystemPropertiesGet(\"ro.build.version.incremental\")), \"prop inc\");\n"
                "      req(\"36\".equals(GalaxyAiHooks.onSystemPropertiesGet(\"ro.product.first_api_level\")), \"prop api\");\n"
                "      req(Integer.valueOf(36).equals(GalaxyAiHooks.onSystemPropertiesGetInt(\"ro.product.first_api_level\")), \"int api\");\n"
                "      req(GalaxyAiHooks.onSystemPropertiesGet(\"ro.csc.sales_code\") == null, \"no csc\");\n"
                "      req(GalaxyAiHooks.onSystemPropertiesGet(\"persist.sys.anything\") == null, \"no persist\");\n"
                "      req(GalaxyAiHooks.onSystemPropertiesGet(\"ro.config.knox\") == null, \"no knox\");\n"
                "    }\n"
                "    System.out.println(\"GALAXY_AI_AUTO_S26_JVM_OK\");\n"
                "  }\n}\n",
                encoding="utf-8",
            )
            stub_files = [str(p) for p in stubs.rglob("*.java")]
            subprocess.run(["javac", "--release", "8", "-d", str(out), *stub_files, str(src), str(harness)], check=True)
            res = subprocess.run(
                ["java", "-cp", str(out), "io.mesalabs.unica.HooksTest"],
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertIn("GALAXY_AI_AUTO_S26_JVM_OK", res.stdout)

    def test_galaxy_ai_hooks_host_jvm_missing_optional_build_fields_safe(self) -> None:
        src = CHECKOUT / s10_galaxy_ai.HOOK_JAVA_REL
        with tempfile.TemporaryDirectory(prefix="galaxy-ai-minbuild-") as td:
            tmp = Path(td)
            stubs = tmp / "stubs"
            out = tmp / "out"
            out.mkdir()
            (stubs / "android/app").mkdir(parents=True)
            (stubs / "android/content").mkdir(parents=True)
            (stubs / "android/os").mkdir(parents=True)
            (stubs / "android/app/Application.java").write_text(
                "package android.app;\npublic class Application {\n"
                "  public static String getProcessName() { return \"com.samsung.android.offline.languagemodel\"; }\n}\n",
                encoding="utf-8",
            )
            (stubs / "android/content/Context.java").write_text(
                "package android.content;\npublic class Context {\n"
                "  public String getPackageName() { return \"com.samsung.android.offline.languagemodel\"; }\n}\n",
                encoding="utf-8",
            )
            (stubs / "android/os/Build.java").write_text(
                "package android.os;\npublic class Build {\n"
                "  public static String MODEL = \"SM-G973F\";\n"
                "  public static class VERSION { public static int DEVICE_INITIAL_SDK_INT = 28; }\n}\n",
                encoding="utf-8",
            )
            harness = tmp / "MinBuildTest.java"
            harness.write_text(
                "package io.mesalabs.unica;\nimport android.content.Context;\nimport android.os.Build;\n"
                "public class MinBuildTest {\n"
                "  public static void main(String[] args) {\n"
                "    GalaxyAiHooks.init(new Context());\n"
                "    if (!\"SM-S942B\".equals(Build.MODEL)) throw new AssertionError(\"MODEL not updated\");\n"
                "    if (36 != Build.VERSION.DEVICE_INITIAL_SDK_INT) throw new AssertionError(\"API not updated\");\n"
                "  }\n}\n",
                encoding="utf-8",
            )
            stub_files = [str(p) for p in stubs.rglob("*.java")]
            subprocess.run(["javac", "--release", "8", "-d", str(out), *stub_files, str(src), str(harness)], check=True)
            subprocess.run(["java", "-cp", str(out), "io.mesalabs.unica.MinBuildTest"], check=True)

    def test_patch_knox_patch_hooks_and_system_properties_idempotent(self) -> None:
        knox1, ch1 = s10_galaxy_ai.patch_knox_patch_hooks_smali(SAMPLE_KNOX_SMALI)
        self.assertTrue(ch1)
        self.assertIn("invoke-static {p0}, Lio/mesalabs/unica/GalaxyAiHooks;->init(Landroid/content/Context;)V", knox1)
        self.assertIn("invoke-static {p0}, Lio/mesalabs/unica/GalaxyAiHooks;->onSystemPropertiesGet(Ljava/lang/String;)Ljava/lang/String;", knox1)
        self.assertIn(":goto_1f", knox1)
        knox2, ch2 = s10_galaxy_ai.patch_knox_patch_hooks_smali(knox1)
        self.assertFalse(ch2)
        self.assertEqual(knox1, knox2)

        sp1, spch1 = s10_galaxy_ai.patch_system_properties_smali(SAMPLE_SYSPROP_SMALI)
        self.assertTrue(spch1)
        self.assertIn("    .locals 1\n", sp1)
        self.assertIn("GalaxyAiHooks;->onSystemPropertiesGetInt(Ljava/lang/String;)Ljava/lang/Integer;", sp1)
        sp2, spch2 = s10_galaxy_ai.patch_system_properties_smali(sp1)
        self.assertFalse(spch2)
        self.assertEqual(sp1, sp2)

    def test_floating_feature_bixby_idempotent(self) -> None:
        with tempfile.TemporaryDirectory(prefix="galaxy-ai-tree-") as td:
            sys_dir = Path(td) / "system"
            (sys_dir / "etc").mkdir(parents=True)
            (sys_dir / "etc/floating_feature.xml").write_text(
                "<SecFloatingFeatureSet>\n"
                "    <SEC_FLOATING_FEATURE_COMMON_SUPPORT_BIXBY>FALSE</SEC_FLOATING_FEATURE_COMMON_SUPPORT_BIXBY>\n"
                "    <SEC_FLOATING_FEATURE_BIXBY_SUPPORT_LONG_KEY_SERVICE>FALSE</SEC_FLOATING_FEATURE_BIXBY_SUPPORT_LONG_KEY_SERVICE>\n"
                "    <SEC_FLOATING_FEATURE_COMMON_SUPPORT_ULTRA_POWER_SAVING>FALSE</SEC_FLOATING_FEATURE_COMMON_SUPPORT_ULTRA_POWER_SAVING>\n"
                "    <SEC_FLOATING_FEATURE_GENAI_SUPPORT_OFFLINE_LANGUAGEMODEL>FALSE</SEC_FLOATING_FEATURE_GENAI_SUPPORT_OFFLINE_LANGUAGEMODEL>\n"
                "    <SEC_FLOATING_FEATURE_GENAI_SUPPORT_C2PA>FALSE</SEC_FLOATING_FEATURE_GENAI_SUPPORT_C2PA>\n"
                "</SecFloatingFeatureSet>\n",
                encoding="utf-8",
            )
            self.assertTrue(s10_galaxy_ai.patch_floating_feature_bixby(sys_dir)["changed"])
            self.assertFalse(s10_galaxy_ai.patch_floating_feature_bixby(sys_dir)["changed"])
            ff = (sys_dir / "etc/floating_feature.xml").read_text(encoding="utf-8")
            root = ET.fromstring(ff)
            tags = {el.tag: (el.text or "").strip() for el in root}
            self.assertEqual(tags["SEC_FLOATING_FEATURE_COMMON_SUPPORT_BIXBY"], "TRUE")
            self.assertEqual(tags["SEC_FLOATING_FEATURE_GENAI_SUPPORT_C2PA"], "TRUE")
            self.assertEqual(tags["SEC_FLOATING_FEATURE_GALLERY_CONFIG_PBE"], "TRUE")
            self.assertEqual(tags["SEC_FLOATING_FEATURE_GALLERY_CONFIG_BEST_FACE_MODE"], "GENIMAGE")
            self.assertEqual(tags["SEC_FLOATING_FEATURE_BIXBY_SUPPORT_LONG_KEY_SERVICE"], "FALSE")
            self.assertEqual(tags["SEC_FLOATING_FEATURE_GENAI_SUPPORT_OFFLINE_LANGUAGEMODEL"], "FALSE")

    def test_ensure_or_create_privapp_permissions_xml_idempotent(self) -> None:
        with tempfile.TemporaryDirectory(prefix="galaxy-ai-perms-") as td:
            perms_xml = Path(td) / "etc/permissions/privapp-permissions-com.samsung.android.visual.cloudcore.xml"
            perms = (
                "android.permission.READ_PRIVILEGED_PHONE_STATE",
                "android.permission.WRITE_SECURE_SETTINGS",
            )
            added1 = s10_galaxy_ai._ensure_or_create_privapp_permissions_xml(
                perms_xml, "com.samsung.android.visual.cloudcore", perms
            )
            self.assertEqual(added1, list(perms))
            self.assertTrue(perms_xml.is_file())
            self.assertEqual(stat.S_IMODE(perms_xml.stat().st_mode), 0o644)
            content_after_first = perms_xml.read_text(encoding="utf-8")
            root = ET.fromstring(content_after_first)
            pa = root.find("./privapp-permissions[@package='com.samsung.android.visual.cloudcore']")
            self.assertIsNotNone(pa)
            self.assertEqual([el.attrib["name"] for el in pa.findall("permission")], list(perms))

            added2 = s10_galaxy_ai._ensure_or_create_privapp_permissions_xml(
                perms_xml, "com.samsung.android.visual.cloudcore", perms
            )
            self.assertEqual(added2, [])
            self.assertEqual(perms_xml.read_text(encoding="utf-8"), content_after_first)

    def test_sync_arm64_native_libs_idempotent(self) -> None:
        with tempfile.TemporaryDirectory(prefix="galaxy-ai-libs-") as td:
            tmp = Path(td)
            sys_dir = tmp / "system"
            app_dir = sys_dir / "priv-app/SketchBook"
            app_dir.mkdir(parents=True)
            apk_path = tmp / "SketchBook.apk"
            with zipfile.ZipFile(apk_path, "w") as zf:
                zf.writestr("lib/arm64-v8a/libalpha.so", b"alpha-64")
                zf.writestr("lib/arm64-v8a/libbeta.so", b"beta-64")
                zf.writestr("lib/armeabi-v7a/libalpha.so", b"alpha-32")
                zf.writestr("lib/arm64-v8a/ignored.txt", b"not-so")
            stale_dir = app_dir / "lib/arm"
            stale_dir.mkdir(parents=True)
            (stale_dir / "libold.so").write_bytes(b"stale")

            count1 = s10_galaxy_ai._sync_arm64_native_libs(apk_path, app_dir, sys_dir)
            self.assertEqual(count1, 2)
            arm64_dir = app_dir / "lib/arm64"
            self.assertFalse(stale_dir.exists())
            self.assertEqual(sorted(p.name for p in arm64_dir.iterdir()), ["libalpha.so", "libbeta.so"])
            self.assertEqual((arm64_dir / "libalpha.so").read_bytes(), b"alpha-64")
            self.assertEqual((arm64_dir / "libbeta.so").read_bytes(), b"beta-64")
            self.assertEqual(stat.S_IMODE(arm64_dir.stat().st_mode), 0o755)
            self.assertEqual(stat.S_IMODE((arm64_dir / "libalpha.so").stat().st_mode), 0o644)

            alpha_inode = (arm64_dir / "libalpha.so").stat().st_ino
            count2 = s10_galaxy_ai._sync_arm64_native_libs(apk_path, app_dir, sys_dir)
            self.assertEqual(count2, 2)
            self.assertEqual((arm64_dir / "libalpha.so").stat().st_ino, alpha_inode)

    def test_patch_pet_detector_so_real_apks_and_idempotency(self) -> None:
        inputs_dir = CHECKOUT / "out/inputs/r37-r9-galaxy-ai"
        pet_rel = f"lib/arm64-v8a/{s10_galaxy_ai.PET_DETECTOR_LIB_NAME}"
        real_pet_bytes = None

        with tempfile.TemporaryDirectory(prefix="galaxy-ai-pet-elf-") as td:
            tmp = Path(td)
            for apk_name in ("PhotoEditor_Full.apk", "SketchBook.apk", "VisualCloudCore.apk"):
                apk_path = inputs_dir / apk_name
                self.assertTrue(apk_path.is_file(), f"Missing staged APK: {apk_path}")
                with zipfile.ZipFile(apk_path, "r") as zf:
                    raw = zf.read(pet_rel)
                if real_pet_bytes is None:
                    real_pet_bytes = raw

                patched = s10_galaxy_ai.patch_pet_detector_so(raw)
                self.assertEqual(len(patched), len(raw))
                self.assertNotEqual(patched, raw)
                self.assertEqual(s10_galaxy_ai.patch_pet_detector_so(patched), patched)

                so_file = tmp / f"{apk_name}.{s10_galaxy_ai.PET_DETECTOR_LIB_NAME}"
                so_file.write_bytes(patched)

                dis_create = subprocess.check_output(
                    ["aarch64-linux-gnu-objdump", "-d", "--disassemble=PetDetectorWrapper_create", str(so_file)],
                    text=True,
                )
                create_insns = [
                    line for line in dis_create.splitlines()
                    if re.match(r"^\s*[0-9a-f]+:\s+[0-9a-f]+\s+", line)
                ]
                self.assertGreaterEqual(len(create_insns), 2, dis_create)
                self.assertRegex(create_insns[0], r"\bmov\s+x0,\s*xzr\b")
                self.assertRegex(create_insns[1], r"\bret\b")

                dis_init = subprocess.check_output(
                    ["aarch64-linux-gnu-objdump", "-d", "--disassemble=PetDetectorWrapper_initialize_Cb", str(so_file)],
                    text=True,
                )
                init_insns = [
                    line for line in dis_init.splitlines()
                    if re.match(r"^\s*[0-9a-f]+:\s+[0-9a-f]+\s+", line)
                ]
                self.assertGreaterEqual(len(init_insns), 7, dis_init)
                expected_patterns = (
                    r"\bstp\s+x29,\s*x30,\s*\[sp,\s*#-16\]!",
                    r"\bcbz\s+x1,\s*([0-9a-f]+)",
                    r"\bmov\s+w0,\s*wzr\b",
                    r"\bblr\s+x1\b",
                    r"\bmov\s+w0,\s*wzr\b",
                    r"\bldp\s+x29,\s*x30,\s*\[sp\],\s*#16\b",
                    r"\bret\b",
                )
                for idx, pat in enumerate(expected_patterns):
                    self.assertRegex(init_insns[idx], pat, f"{apk_name} init_Cb insn[{idx}]: {init_insns[idx]}")

                cbz_addr_m = re.match(r"^\s*([0-9a-f]+):", init_insns[1])
                cbz_tgt_m = re.search(r"\bcbz\s+x1,\s*([0-9a-f]+)", init_insns[1])
                second_mov_addr_m = re.match(r"^\s*([0-9a-f]+):", init_insns[4])
                self.assertIsNotNone(cbz_addr_m)
                self.assertIsNotNone(cbz_tgt_m)
                self.assertIsNotNone(second_mov_addr_m)
                cbz_addr = int(cbz_addr_m.group(1), 16)
                cbz_tgt = int(cbz_tgt_m.group(1), 16)
                second_mov_addr = int(second_mov_addr_m.group(1), 16)
                self.assertEqual(cbz_tgt - cbz_addr, 12)
                self.assertEqual(cbz_tgt, second_mov_addr)

            # Verify _sync_arm64_native_libs extracts & patches PetDetector and stays idempotent (same inode)
            assert real_pet_bytes is not None
            sys_dir = tmp / "system"
            app_dir = sys_dir / "priv-app/PhotoEditor_Full"
            app_dir.mkdir(parents=True)
            fake_apk = tmp / "fake_pe.apk"
            with zipfile.ZipFile(fake_apk, "w") as zf:
                zf.writestr(pet_rel, real_pet_bytes)
                zf.writestr("lib/arm64-v8a/libother.so", b"other-64")

            count1 = s10_galaxy_ai._sync_arm64_native_libs(fake_apk, app_dir, sys_dir)
            self.assertEqual(count1, 2)
            pet_out = app_dir / "lib/arm64" / s10_galaxy_ai.PET_DETECTOR_LIB_NAME
            self.assertEqual(pet_out.read_bytes(), s10_galaxy_ai.patch_pet_detector_so(real_pet_bytes))
            inode1 = pet_out.stat().st_ino
            count2 = s10_galaxy_ai._sync_arm64_native_libs(fake_apk, app_dir, sys_dir)
            self.assertEqual(count2, 2)
            self.assertEqual(pet_out.stat().st_ino, inode1)

    def test_build_enn_compat_so_exports_and_deterministic(self) -> None:
        self.assertEqual(len(s10_galaxy_ai.ENN_EXPORTED_SYMBOLS), 78)
        so1 = s10_galaxy_ai.build_enn_compat_so()
        so2 = s10_galaxy_ai.build_enn_compat_so()
        self.assertEqual(so1, so2)
        self.assertTrue(so1.startswith(b"\x7fELF\x02\x01\x01"))

        with tempfile.TemporaryDirectory(prefix="galaxy-ai-enn-so-") as td:
            so_path = Path(td) / s10_galaxy_ai.ENN_COMPAT_LIB_NAME
            so_path.write_bytes(so1)
            elf_hdr = subprocess.check_output(["readelf", "-h", str(so_path)], text=True)
            self.assertIn("AArch64", elf_hdr)
            self.assertIn("DYN (Shared object file)", elf_hdr)

            dyn_hdr = subprocess.check_output(["aarch64-linux-gnu-objdump", "-p", str(so_path)], text=True)
            self.assertIn(f"SONAME               {s10_galaxy_ai.ENN_COMPAT_LIB_NAME}", dyn_hdr)
            self.assertNotIn("NEEDED", dyn_hdr)

            nm_out = subprocess.check_output(["nm", "-D", "--defined-only", str(so_path)], text=True)
            exported_text = {
                line.split()[-1]
                for line in nm_out.splitlines()
                if len(line.split()) >= 3 and line.split()[1] == "T"
            }
            self.assertEqual(exported_text, set(s10_galaxy_ai.ENN_EXPORTED_SYMBOLS))

    def test_patch_system_config_smali_idempotent(self) -> None:
        patched, ch1 = s10_galaxy_ai.patch_system_config_smali(SAMPLE_SYSCONFIG_SMALI)
        self.assertTrue(ch1)
        self.assertIn(f'const-string v1, "{s10_galaxy_ai.S10_NATIVE_SHARED_LIBS_DEVICE_PATH}"', patched)
        self.assertEqual(patched.count("->readPublicLibrariesListFile(Ljava/io/File;)V"), 2)
        self.assertLess(
            patched.index('"/vendor/etc/public.libraries.txt"'),
            patched.index(f'"{s10_galaxy_ai.S10_NATIVE_SHARED_LIBS_DEVICE_PATH}"'),
        )
        self.assertLess(
            patched.index(f'"{s10_galaxy_ai.S10_NATIVE_SHARED_LIBS_DEVICE_PATH}"'),
            patched.index('"/system_ext/etc"'),
        )
        patched2, ch2 = s10_galaxy_ai.patch_system_config_smali(patched)
        self.assertFalse(ch2)
        self.assertEqual(patched, patched2)

    def _build_dex_jar(self, jar_path: Path, smali_sources: dict[str, str], work_dir: Path) -> None:
        smali_dir = work_dir / f"smali_{jar_path.stem}"
        for rel, src in smali_sources.items():
            p = smali_dir / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(src, encoding="utf-8")
        out_dex = work_dir / f"{jar_path.stem}.dex"
        subprocess.run(
            ["smali", "a", "-a", "35", "-o", str(out_dex), str(smali_dir)],
            check=True,
            capture_output=True,
            text=True,
        )
        jar_path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(jar_path, "w") as zf:
            zf.write(out_dex, "classes.dex")

    def test_install_enn_compat_lib_and_configure_photo_assist_integration(self) -> None:
        zipalign_bin = CHECKOUT / s10_galaxy_ai.ZIPALIGN_REL
        with tempfile.TemporaryDirectory(prefix="galaxy-ai-cfg-") as td:
            tmp = Path(td)
            sys_dir = tmp / "system"
            (sys_dir / "etc").mkdir(parents=True)
            (sys_dir / "etc/floating_feature.xml").write_text(
                "<SecFloatingFeatureSet>\n"
                "    <SEC_FLOATING_FEATURE_COMMON_SUPPORT_BIXBY>FALSE</SEC_FLOATING_FEATURE_COMMON_SUPPORT_BIXBY>\n"
                "    <SEC_FLOATING_FEATURE_BIXBY_SUPPORT_LONG_KEY_SERVICE>FALSE</SEC_FLOATING_FEATURE_BIXBY_SUPPORT_LONG_KEY_SERVICE>\n"
                "    <SEC_FLOATING_FEATURE_COMMON_SUPPORT_ULTRA_POWER_SAVING>FALSE</SEC_FLOATING_FEATURE_COMMON_SUPPORT_ULTRA_POWER_SAVING>\n"
                "    <SEC_FLOATING_FEATURE_GENAI_SUPPORT_OFFLINE_LANGUAGEMODEL>FALSE</SEC_FLOATING_FEATURE_GENAI_SUPPORT_OFFLINE_LANGUAGEMODEL>\n"
                "    <SEC_FLOATING_FEATURE_GENAI_SUPPORT_C2PA>FALSE</SEC_FLOATING_FEATURE_GENAI_SUPPORT_C2PA>\n"
                "</SecFloatingFeatureSet>\n",
                encoding="utf-8",
            )
            pub_libs = sys_dir / s10_galaxy_ai.PUBLIC_LIBRARIES_REL
            pub_libs.write_text("libc.so\nlibenn_user_lib.so\n", encoding="utf-8")

            fw_jar = sys_dir / s10_galaxy_ai.FRAMEWORK_REL
            svc_jar = sys_dir / s10_galaxy_ai.SERVICES_REL
            self._build_dex_jar(
                fw_jar,
                {
                    "io/mesalabs/unica/PlayIntegrityHooks.smali": SAMPLE_MIN_PIF_SMALI,
                    "io/mesalabs/unica/KnoxPatchHooks.smali": SAMPLE_KNOX_SMALI,
                    "android/os/SystemProperties.smali": SAMPLE_SYSPROP_SMALI,
                },
                tmp,
            )
            self._build_dex_jar(
                svc_jar,
                {"com/android/server/SystemConfig.smali": SAMPLE_SYSCONFIG_SMALI},
                tmp,
            )

            pa_sentinel = {"integrated": True}
            with mock.patch.object(
                s10_galaxy_ai.s10_photo_assist_fix,
                "configure",
                return_value=pa_sentinel,
            ) as pa_mock:
                rep1 = s10_galaxy_ai.configure(CHECKOUT, sys_dir, install_apks=False)
                pa_mock.assert_called_once_with(CHECKOUT, sys_dir, zipalign_bin=zipalign_bin)

            self.assertIs(rep1["photo_assist_fix"], pa_sentinel)
            self.assertTrue(rep1["hooks_class"]["changed"])
            self.assertTrue(rep1["framework_dex"]["changed"])
            self.assertEqual(
                set(rep1["framework_dex"]["applied_owners"]),
                {s10_galaxy_ai.KNOX_OWNER, s10_galaxy_ai.SYSPROP_OWNER},
            )
            enn1 = rep1["enn_compat"]
            self.assertTrue(enn1["so_changed"])
            self.assertTrue(enn1["s10_native_libs_changed"])
            self.assertTrue(enn1["public_libs_changed"])
            self.assertEqual(enn1["exported_symbols"], 78)
            self.assertTrue(enn1["services_dex"]["changed"])
            self.assertEqual(enn1["services_dex"]["applied_owners"], [s10_galaxy_ai.SYSCONFIG_OWNER])

            dst_so = sys_dir / s10_galaxy_ai.ENN_COMPAT_LIB_REL
            s10_native = sys_dir / s10_galaxy_ai.S10_NATIVE_SHARED_LIBS_REL
            self.assertEqual(stat.S_IMODE(dst_so.stat().st_mode), 0o644)
            self.assertEqual(stat.S_IMODE(s10_native.stat().st_mode), 0o644)
            self.assertEqual(stat.S_IMODE(pub_libs.stat().st_mode), 0o644)
            self.assertEqual(
                pub_libs.read_text(encoding="utf-8"),
                f"libc.so\n{s10_galaxy_ai.ENN_COMPAT_PUBLIC_ENTRY}\n",
            )
            self.assertIn(s10_galaxy_ai.ENN_COMPAT_PUBLIC_ENTRY, s10_native.read_text(encoding="utf-8").splitlines())

            subprocess.run([str(zipalign_bin), "-c", "-p", "4", str(fw_jar)], check=True)
            subprocess.run([str(zipalign_bin), "-c", "-p", "4", str(svc_jar)], check=True)

            inodes = {p: p.stat().st_ino for p in (dst_so, s10_native, pub_libs, svc_jar, fw_jar)}
            hashes = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in inodes}

            with mock.patch.object(s10_galaxy_ai.s10_photo_assist_fix, "configure", return_value=pa_sentinel):
                rep2 = s10_galaxy_ai.configure(CHECKOUT, sys_dir, install_apks=False)

            self.assertFalse(rep2["hooks_class"]["changed"])
            self.assertFalse(rep2["framework_dex"]["changed"])
            self.assertEqual(rep2["framework_dex"]["applied_owners"], [])
            self.assertFalse(rep2["floating_feature_bixby"]["changed"])
            enn2 = rep2["enn_compat"]
            self.assertFalse(enn2["so_changed"])
            self.assertFalse(enn2["s10_native_libs_changed"])
            self.assertFalse(enn2["public_libs_changed"])
            self.assertFalse(enn2["services_dex"]["changed"])
            self.assertEqual(enn2["services_dex"]["applied_owners"], [])
            for p, old_ino in inodes.items():
                self.assertEqual(p.stat().st_ino, old_ino, f"Inode changed on idempotent second run: {p}")
                self.assertEqual(hashlib.sha256(p.read_bytes()).hexdigest(), hashes[p])


if __name__ == "__main__":
    unittest.main()
