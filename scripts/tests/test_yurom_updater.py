#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for YuROMUpdater pure-Java core modules + built APK verification."""
import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import build_yurom_updater as builder

SDK_ROOT = ROOT / "out/host-tools/android-sdk-36"
BUILD_TOOLS = SDK_ROOT / "build-tools/android-16"
AAPT2 = BUILD_TOOLS / "aapt2"
ZIPALIGN = BUILD_TOOLS / "zipalign"
APKSIGNER_JAR = BUILD_TOOLS / "lib/apksigner.jar"
CORE_SRC_DIR = ROOT / "packages/YuROMUpdater/src/com/yurom/updater/core"

JAVA_CORE_TESTS = r"""
import com.yurom.updater.core.DeviceIdentity;
import com.yurom.updater.core.MiniJson;
import com.yurom.updater.core.OtaManifest;
import com.yurom.updater.core.OrsBuilder;
import com.yurom.updater.core.RangeUtil;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

public final class YuROMUpdaterCoreTests {
    private static int passed = 0;

    private static void check(boolean cond, String msg) {
        if (!cond) throw new AssertionError("FAILED: " + msg);
        passed++;
    }

    private static void eq(Object actual, Object expected, String msg) {
        if (actual == null ? expected != null : !actual.equals(expected)) {
            throw new AssertionError("FAILED (" + msg + "): expected=<" + expected + "> actual=<" + actual + ">");
        }
        passed++;
    }

    private static final class MockProbe implements DeviceIdentity.SystemProbe, OtaManifest.AppliedCheckEvaluator {
        final Map<String, String> props = new HashMap<>();
        final Map<String, String> files = new HashMap<>();
        final Map<String, String> hashes = new HashMap<>();
        String buildModel = "";

        @Override public String getProp(String key) { return props.getOrDefault(key, ""); }
        @Override public String readFileText(String path) { return files.get(path); }
        @Override public String sha256File(String path) { return hashes.get(path); }
        @Override public String buildModelFallback() { return buildModel; }
    }

    private static void testMiniJson() {
        Map<String, Object> obj = MiniJson.parseObject(
                "{\"a\":1,\"b\":\"merhaba \\u00fc\",\"c\":[true,false,null,-42,3.5],\"d\":{\"k\":\"v\"}}");
        eq(MiniJson.optInt(obj, "a", 0), 1, "json int");
        eq(MiniJson.optString(obj, "b", ""), "merhaba \u00fc", "json unicode escape");
        List<Object> arr = MiniJson.optArray(obj, "c");
        eq(arr.size(), 5, "json array size");
        eq(arr.get(0), Boolean.TRUE, "json bool true");
        eq(arr.get(2), null, "json null");
        eq(((Number) arr.get(3)).longValue(), -42L, "json negative int");
        boolean threw = false;
        try { MiniJson.parseObject("{\"unterminated\": [1, 2"); } catch (IllegalArgumentException e) { threw = true; }
        check(threw, "malformed JSON must throw");
    }

    private static void testDeviceIdentityR37R6Fallbacks() {
        // 1. SM-G973F R37 r6 with stale ro.yurom.version=v35-family-r31-test5 + broker SHA-256 fallback
        MockProbe g973 = new MockProbe();
        g973.props.put("ro.product.vendor.model", "SM-G973F");
        g973.props.put("ro.product.system.model", "Pixel 9 Pro"); // spoofed PIF ignored
        g973.props.put("ro.yurom.name", "YuROM Ultra");
        g973.props.put("ro.yurom.version", "v35-family-r31-test5");
        g973.props.put("ro.build.version.release", "17");
        g973.props.put("ro.build.version.sdk", "37");
        g973.props.put("ro.build.version.oneui", "90000");
        g973.props.put("ro.build.version.security_patch", "2026-08-05");
        g973.hashes.put(DeviceIdentity.BROKER_JAR_PATH, DeviceIdentity.R37_R6_BROKER_SHA256_G973F);
        g973.buildModel = "SPOOFED";

        DeviceIdentity.DeviceInfo info973 = DeviceIdentity.detect(g973);
        eq(info973.model, "SM-G973F", "G973F vendor model wins over spoofed system/Build.MODEL");
        eq(info973.codename, "beyond1lte", "G973F codename");
        eq(info973.releaseId, "v35-r37-r6", "G973F stale prop resolves via broker hash to v35-r37-r6");
        eq(info973.versionCode, 37006, "G973F versionCode 37006");
        eq(info973.romVersion, "v35-r37", "G973F normalized version");
        eq(info973.revision, "r6", "G973F revision r6");
        eq(info973.oneUiVersion, "9.0", "One UI 90000 -> 9.0");
        check(info973.detectedViaLegacyBrokerHash, "detectedViaLegacyBrokerHash true");

        // 2. SM-G970F & SM-G975F broker hashes + non-matching hash -> r1
        MockProbe g970 = new MockProbe();
        g970.props.put("ro.product.system.model", "SM-G970F");
        g970.props.put("ro.yurom.version", "v35-r37");
        g970.props.put("ro.build.version.sdk", "37");
        g970.hashes.put(DeviceIdentity.BROKER_JAR_PATH, DeviceIdentity.R37_R6_BROKER_SHA256_G970F);
        DeviceIdentity.DeviceInfo info970 = DeviceIdentity.detect(g970);
        eq(info970.codename, "beyond0lte", "G970F codename");
        eq(info970.releaseId, "v35-r37-r6", "G970F r6 via broker hash");

        MockProbe g975r1 = new MockProbe();
        g975r1.files.put(DeviceIdentity.BRAND_JSON_PATH, "{\"model\":\"SM-G975F\",\"version\":\"v35-r37\"}");
        g975r1.props.put("ro.build.version.sdk", "37");
        g975r1.hashes.put(DeviceIdentity.BROKER_JAR_PATH, "0000000000000000000000000000000000000000000000000000000000000000");
        DeviceIdentity.DeviceInfo info975r1 = DeviceIdentity.detect(g975r1);
        eq(info975r1.model, "SM-G975F", "G975F fallback from yurom-brand.json");
        eq(info975r1.codename, "beyond2lte", "G975F codename");
        eq(info975r1.releaseId, "v35-r37-r1", "G975F unknown broker hash -> r1");
        eq(info975r1.versionCode, 37001, "G975F r1 versionCode");

        // 3. Standardized R37 r7+ props
        MockProbe r7 = new MockProbe();
        r7.props.put("ro.product.vendor.device", "beyond2");
        r7.props.put("ro.yurom.version", "v35-r37");
        r7.props.put("ro.yurom.revision", "r7");
        r7.props.put("ro.yurom.version_code", "37007");
        r7.props.put("ro.yurom.release_id", "v35-r37-r7");
        r7.props.put("ro.build.version.sdk", "37");
        DeviceIdentity.DeviceInfo infoR7 = DeviceIdentity.detect(r7);
        eq(infoR7.model, "SM-G975F", "beyond2 -> SM-G975F");
        eq(infoR7.releaseId, "v35-r37-r7", "r7 releaseId");
        eq(infoR7.versionCode, 37007, "r7 versionCode");
        check(!infoR7.detectedViaLegacyBrokerHash, "r7 does not need legacy broker hash");
    }

    private static String sampleManifestJson() {
        String h1 = "8af9e8ae182eeda4e710563b86911337e7a845cbd07abd84c2fb162e917f7236";
        String h2 = "1111111111111111111111111111111111111111111111111111111111111111";
        String h3 = "2222222222222222222222222222222222222222222222222222222222222222";
        String h4 = "3333333333333333333333333333333333333333333333333333333333333333";
        String h5 = "4444444444444444444444444444444444444444444444444444444444444444";
        return "{\n"
            + "  \"schema\": 1,\n"
            + "  \"generated_utc\": 1786200000,\n"
            + "  \"devices\": {\n"
            + "    \"SM-G973F\": {\n"
            + "      \"codename\": \"beyond1lte\",\n"
            + "      \"releases\": [\n"
            + "        {\n"
            + "          \"id\": \"r37-tethering-hotfix-r1\",\n"
            + "          \"version_code\": 37006,\n"
            + "          \"kind\": \"hotfix-single\",\n"
            + "          \"channel\": \"stable\",\n"
            + "          \"rom\": \"YuROM Ultra\",\n"
            + "          \"version\": \"v35-r37\",\n"
            + "          \"revision\": \"hotfix-r1\",\n"
            + "          \"build_date_utc\": 1786150000,\n"
            + "          \"security_patch\": \"2026-08-05\",\n"
            + "          \"compatible_upgrade_sources\": [\"v35-r37-r6\"],\n"
            + "          \"format_data_required\": false,\n"
            + "          \"recommended_staging\": \"cache\",\n"
            + "          \"ors_post_wipe_cache\": false,\n"
            + "          \"installer_file\": \"YuROM_Ultra_V35_R37_Hotspot_USB_Tether_Fix_r1.zip\",\n"
            + "          \"applied_check\": {\n"
            + "            \"path\": \"/vendor/etc/selinux/vendor_sepolicy.cil\",\n"
            + "            \"sha256\": \"8a4d1af2ec5ed436d6fc39f9b37de04d730776c5a15af174f4bddeb41c6af153\"\n"
            + "          },\n"
            + "          \"files\": [\n"
            + "            {\"name\": \"YuROM_Ultra_V35_R37_Hotspot_USB_Tether_Fix_r1.zip\", \"role\": \"hotfix\", \"bytes\": 3223095, \"sha256\": \"" + h1 + "\", \"urls\": [\"https://github.com/yuefdev/yurom-ota/releases/download/r37/hotfix.zip\"]}\n"
            + "          ],\n"
            + "          \"changelog\": {\"tr\": \"- Hotspot ve USB tethering duzeltmesi\", \"en\": \"- Hotspot and USB tethering fix\"}\n"
            + "        },\n"
            + "        {\n"
            + "          \"id\": \"v35-r37-r7\",\n"
            + "          \"version_code\": 37007,\n"
            + "          \"kind\": \"full-multipart\",\n"
            + "          \"channel\": \"stable\",\n"
            + "          \"rom\": \"YuROM Ultra\",\n"
            + "          \"version\": \"v35-r37\",\n"
            + "          \"revision\": \"r7\",\n"
            + "          \"build_date_utc\": 1786200000,\n"
            + "          \"security_patch\": \"2026-08-05\",\n"
            + "          \"min_installed_versions\": [\"v35-beta\", \"v35-r37-r1\", \"v35-r37-r6\"],\n"
            + "          \"compatible_upgrade_sources\": [\"v35-beta\", \"v35-r37-r1\", \"v35-r37-r6\"],\n"
            + "          \"format_data_required\": false,\n"
            + "          \"recommended_staging\": \"external_or_unencrypted_data\",\n"
            + "          \"ors_post_wipe_cache\": true,\n"
            + "          \"installer_file\": \"YuROM_Ultra_V35_R37_SM-G973F_r7_INSTALLER.zip\",\n"
            + "          \"files\": [\n"
            + "            {\"name\": \"YuROM_Ultra_V35_R37_SM-G973F_r7_INSTALLER.zip\", \"role\": \"installer\", \"bytes\": 9216, \"sha256\": \"" + h2 + "\", \"urls\": [\"https://example.com/inst.zip\"]},\n"
            + "            {\"name\": \"YuROM_Ultra_V35_R37_SM-G973F_r7_DATA_1of6.zip\", \"role\": \"data_part\", \"bytes\": 1048576000, \"sha256\": \"" + h3 + "\", \"urls\": [\"https://example.com/d1.zip\"]}\n"
            + "          ],\n"
            + "          \"changelog\": {\"tr\": \"- Veri silmeden yukseltme\", \"en\": \"- No-format-data upgrade\"}\n"
            + "        },\n"
            + "        {\n"
            + "          \"id\": \"v35-r37-r8-beta1\",\n"
            + "          \"version_code\": 37008,\n"
            + "          \"kind\": \"full-zip64-bootstrap\",\n"
            + "          \"channel\": \"beta\",\n"
            + "          \"rom\": \"YuROM Ultra\",\n"
            + "          \"version\": \"v35-r37\",\n"
            + "          \"revision\": \"r8-beta1\",\n"
            + "          \"build_date_utc\": 1786300000,\n"
            + "          \"security_patch\": \"2026-09-05\",\n"
            + "          \"format_data_required\": false,\n"
            + "          \"installer_file\": \"YuROM_r8_INSTALLER.zip\",\n"
            + "          \"files\": [\n"
            + "            {\"name\": \"YuROM_r8_INSTALLER.zip\", \"role\": \"installer\", \"bytes\": 10240, \"sha256\": \"" + h4 + "\", \"urls\": [\"https://example.com/b_inst.zip\"]},\n"
            + "            {\"name\": \"YuROM_r8_TWRP.zip\", \"role\": \"payload\", \"bytes\": 5200000000, \"sha256\": \"" + h5 + "\", \"urls\": [\"https://example.com/b_twrp.zip\"]}\n"
            + "          ],\n"
            + "          \"changelog\": {\"en\": \"- Beta test build\"}\n"
            + "        }\n"
            + "      ]\n"
            + "    }\n"
            + "  }\n"
            + "}";
    }

    private static void testOtaManifestAndFiltering() {
        OtaManifest manifest = OtaManifest.parse(sampleManifestJson());
        eq(manifest.schema, 1, "manifest schema");
        OtaManifest.DeviceEntry dev = manifest.devices.get("SM-G973F");
        check(dev != null, "SM-G973F device entry");
        eq(dev.releases.size(), 3, "3 releases parsed");

        MockProbe probe = new MockProbe();
        probe.props.put("ro.product.vendor.model", "SM-G973F");
        probe.props.put("ro.yurom.version", "v35-r37");
        probe.props.put("ro.build.version.sdk", "37");
        probe.hashes.put(DeviceIdentity.BROKER_JAR_PATH, DeviceIdentity.R37_R6_BROKER_SHA256_G973F);
        DeviceIdentity.DeviceInfo r6Device = DeviceIdentity.detect(probe);

        // Stable channel on R37 r6 -> sees 1 pending hotfix + 1 stable full ROM (r7), hides r8-beta1
        OtaManifest.FilterResult stableRes = manifest.filterForDevice(r6Device, "stable", Collections.<String>emptySet(), probe);
        eq(stableRes.hotfixes.size(), 1, "stable hotfixes count");
        eq(stableRes.pendingHotfixes().size(), 1, "pending hotfix count before apply");
        eq(stableRes.availableFullRoms.size(), 1, "stable full rom count");
        eq(stableRes.latestFullRomUpdate().id, "v35-r37-r7", "latest stable full rom");
        check(!stableRes.latestFullRomUpdate().formatDataRequired, "r7 format_data_required=false");
        eq(stableRes.latestFullRomUpdate().changelogFor("tr"), "- Veri silmeden yukseltme", "TR changelog");
        eq(stableRes.latestFullRomUpdate().changelogFor("en"), "- No-format-data upgrade", "EN changelog");

        // Beta channel includes both r8-beta1 (newest first!) and r7
        OtaManifest.FilterResult betaRes = manifest.filterForDevice(r6Device, "beta", Collections.<String>emptySet(), probe);
        eq(betaRes.availableFullRoms.size(), 2, "beta includes stable+beta");
        eq(betaRes.availableFullRoms.get(0).id, "v35-r37-r8-beta1", "newest versionCode sorted first");
        eq(betaRes.availableFullRoms.get(0).changelogFor("tr"), "- Beta test build", "fallback to EN when TR absent");

        // Applied check detection via vendor_sepolicy.cil SHA-256 marks hotfix as applied
        probe.hashes.put("/vendor/etc/selinux/vendor_sepolicy.cil", "8a4d1af2ec5ed436d6fc39f9b37de04d730776c5a15af174f4bddeb41c6af153");
        OtaManifest.FilterResult afterHotfix = manifest.filterForDevice(r6Device, "stable", Collections.<String>emptySet(), probe);
        eq(afterHotfix.pendingHotfixes().size(), 0, "hotfix marked applied via applied_check");
        check(afterHotfix.hotfixes.get(0).applied, "hotfix applied flag true");

        // Applied via SharedPreferences ID tracking
        probe.hashes.remove("/vendor/etc/selinux/vendor_sepolicy.cil");
        Set<String> appliedIds = new HashSet<>(Arrays.asList("r37-tethering-hotfix-r1"));
        OtaManifest.FilterResult afterPref = manifest.filterForDevice(r6Device, "stable", appliedIds, probe);
        eq(afterPref.pendingHotfixes().size(), 0, "hotfix marked applied via prefs ID");

        // Validation rejections
        String[] badManifests = new String[] {
            sampleManifestJson().replace("\"schema\": 1", "\"schema\": 2"),
            sampleManifestJson().replace("8af9e8ae182eeda4e710563b86911337e7a845cbd07abd84c2fb162e917f7236", "badsha"),
            sampleManifestJson().replace("YuROM_r8_INSTALLER.zip", "../escape.zip"),
        };
        for (int i = 0; i < badManifests.length; i++) {
            boolean threw = false;
            try { OtaManifest.parse(badManifests[i]); } catch (IllegalArgumentException e) { threw = true; }
            check(threw, "invalid manifest case " + i + " must throw");
        }
    }

    private static void testOrsBuilderSafetyAndScripts() {
        OtaManifest manifest = OtaManifest.parse(sampleManifestJson());
        List<OtaManifest.Release> rels = manifest.devices.get("SM-G973F").releases;
        OtaManifest.Release hotfix = rels.get(0);
        OtaManifest.Release fullMultipart = rels.get(1);
        OtaManifest.Release fullZip64 = rels.get(2);

        // 1. Hotfix in /cache/recovery/yurom_ota (Tier 1 rootless)
        OrsBuilder.OrsPlan hfPlan = OrsBuilder.buildForRelease(
                hotfix, "/cache/recovery/yurom_ota/r37-tethering-hotfix-r1/YuROM_Ultra_V35_R37_Hotspot_USB_Tether_Fix_r1.zip");
        eq(hfPlan.lines.get(0), OrsBuilder.NUKER_KILL_SWITCH, "hotfix line 1 must be nuker kill-switch");
        eq(hfPlan.lines.get(1), "install /cache/recovery/yurom_ota/r37-tethering-hotfix-r1/YuROM_Ultra_V35_R37_Hotspot_USB_Tether_Fix_r1.zip", "hotfix install line");
        eq(hfPlan.lines.get(2), "cmd rm -rf /cache/yurom_ota /cache/recovery/yurom_ota", "hotfix cleanup");
        eq(hfPlan.lines.get(3), "reboot system", "hotfix reboot");
        eq(hfPlan.recoveryCommand, "boot-recovery\n--openrecoveryscript=/cache/recovery/openrecoveryscript\n", "recovery command");
        check(!hfPlan.openRecoveryScript.contains("wipe data"), "never wipes data");
        check(!hfPlan.openRecoveryScript.contains("format data"), "never formats data");

        // 2. Full multipart on /external_sd
        OrsBuilder.OrsPlan sdPlan = OrsBuilder.buildForRelease(
                fullMultipart, "/external_sd/YuROM_OTA/v35-r37-r7/YuROM_Ultra_V35_R37_SM-G973F_r7_INSTALLER.zip");
        eq(sdPlan.lines.get(0), OrsBuilder.NUKER_KILL_SWITCH, "sd full line 1 nuker kill-switch");
        eq(sdPlan.lines.get(1), "mount /external_sd", "sd full mounts /external_sd");
        eq(sdPlan.lines.get(2), "mount /data", "sd full mounts /data for update-binary upgrade mode");
        eq(sdPlan.lines.get(3), "install /external_sd/YuROM_OTA/v35-r37-r7/YuROM_Ultra_V35_R37_SM-G973F_r7_INSTALLER.zip", "sd full install");
        eq(sdPlan.lines.get(4), "cmd rm -rf /cache/yurom_ota /cache/recovery/yurom_ota /data/yurom_ota", "sd full cleanup");
        eq(sdPlan.lines.get(5), "reboot system", "sd full reboot");

        // 3. Full zip64-bootstrap on /usb-otg
        OrsBuilder.OrsPlan otgPlan = OrsBuilder.buildForRelease(
                fullZip64, "/usb-otg/YuROM_OTA/v35-r37-r8-beta1/YuROM_r8_INSTALLER.zip");
        eq(otgPlan.lines.get(0), OrsBuilder.NUKER_KILL_SWITCH, "otg line 1 nuker");
        eq(otgPlan.lines.get(1), "mount /usb-otg", "otg mounts /usb-otg");
        eq(otgPlan.lines.get(2), "mount /data", "otg mounts /data");

        // 4. Full multipart in unencrypted /data/yurom_ota
        OrsBuilder.OrsPlan dataPlan = OrsBuilder.buildForRelease(
                fullMultipart, "/data/yurom_ota/v35-r37-r7/YuROM_Ultra_V35_R37_SM-G973F_r7_INSTALLER.zip");
        eq(dataPlan.lines.get(0), OrsBuilder.NUKER_KILL_SWITCH, "data_ota line 1 nuker");
        eq(dataPlan.lines.get(1), "mount /data", "data_ota mounts /data");
        eq(dataPlan.lines.get(2), "install /data/yurom_ota/v35-r37-r7/YuROM_Ultra_V35_R37_SM-G973F_r7_INSTALLER.zip", "data_ota install");

        // 5. Reject full ROM inside 600 MiB /cache
        boolean rejectedCacheFull = false;
        try {
            OrsBuilder.buildForRelease(fullMultipart, "/cache/yurom_ota/v35-r37-r7/YuROM_Ultra_V35_R37_SM-G973F_r7_INSTALLER.zip");
        } catch (IllegalArgumentException e) { rejectedCacheFull = true; }
        check(rejectedCacheFull, "full ROM must be rejected in /cache");

        // 6. HARD-REJECT ALL FBE-encrypted paths and injections!
        String[] forbidden = new String[] {
            "/sdcard/YuROM/hotfix.zip",
            "/sdcard/Download/hotfix.zip",
            "/storage/emulated/0/Download/hotfix.zip",
            "/storage/self/primary/hotfix.zip",
            "/data/media/0/YuROM/hotfix.zip",
            "/data/ota_package/update.zip",
            "/data/app/fake.zip",
            "/data/user/0/com.yurom.updater/files/hotfix.zip",
            "/mnt/runtime/default/emulated/0/hotfix.zip",
            "cache/yurom_ota/relative.zip",
            "/cache/yurom_ota/../../sdcard/hotfix.zip",
            "/cache/yurom_ota/bad;rm -rf /data.zip",
            "/cache/yurom_ota/foo bar.zip",
            "/cache/yurom_ota/a#comment.zip",
            "/cache/yurom_ota/a*.zip",
            "/cache/yurom_ota/a(1).zip",
            "/cache/yurom_ota/a[0].zip",
            "/cache/yurom_ota/a!b.zip",
            "/cache/yurom_ota/a~b.zip",
            "/cache/yurom_ota/a\u007fb.zip",
            "/cache/yurom_ota/not_a_zip.txt",
            "/tmp/random.zip"
        };
        for (String bad : forbidden) {
            boolean threw = false;
            try {
                OrsBuilder.validateTwrpInstallPath(bad);
            } catch (IllegalArgumentException e) {
                threw = true;
            }
            check(threw, "Must hard-reject forbidden/FBE path: " + bad);
        }

        // 7. Android removable path mapping
        eq(OrsBuilder.mapAndroidRemovablePathToTwrp("/storage/9C33-6BBD/YuROM_OTA/r7/inst.zip", false),
                "/external_sd/YuROM_OTA/r7/inst.zip", "map microSD path");
        eq(OrsBuilder.mapAndroidRemovablePathToTwrp("/storage/1234-5678/YuROM_OTA/r7/inst.zip", true),
                "/usb-otg/YuROM_OTA/r7/inst.zip", "map USB-OTG path");
        boolean rejectedEmulatedMap = false;
        try {
            OrsBuilder.mapAndroidRemovablePathToTwrp("/storage/emulated/0/YuROM/inst.zip", false);
        } catch (IllegalArgumentException e) { rejectedEmulatedMap = true; }
        check(rejectedEmulatedMap, "reject mapping /storage/emulated/0");
    }

    private static void testVerifierRegressions() {
        // 1. applied_check prop with "value" key (pipeline-dev schema)
        String h1 = "8af9e8ae182eeda4e710563b86911337e7a845cbd07abd84c2fb162e917f7236";
        String manifestWithValue = "{\"schema\":1,\"devices\":{\"SM-G973F\":{\"codename\":\"beyond1lte\",\"releases\":[{\"id\":\"hf-prop-1\",\"kind\":\"hotfix-single\",\"channel\":\"stable\",\"installer_file\":\"hf.zip\",\"applied_check\":{\"prop\":\"ro.yurom.hotfix\",\"value\":\"applied\"},\"files\":[{\"name\":\"hf.zip\",\"role\":\"hotfix\",\"bytes\":1234,\"sha256\":\"" + h1 + "\",\"urls\":[\"https://example.com/hf.zip\"]}]}]}}}";
        OtaManifest parsed = OtaManifest.parse(manifestWithValue);
        OtaManifest.Release rel = parsed.devices.get("SM-G973F").releases.get(0);
        check(rel.appliedCheck != null, "appliedCheck parsed");
        eq(rel.appliedCheck.propEquals, "applied", "applied_check 'value' mapped to propEquals");
        MockProbe p = new MockProbe();
        p.props.put("ro.yurom.hotfix", "applied");
        check(OtaManifest.evaluateAppliedCheck(rel.appliedCheck, p), "applied_check 'value' evaluates true");

        // 2. release.id traversal rejection & safeDirSegment
        String[] badIds = new String[] { "..", ".", "../evil", "a..b", "-leading", ".hidden", "has space", "a/b" };
        for (String badId : badIds) {
            check(!OtaManifest.isValidReleaseId(badId), "isValidReleaseId rejects: " + badId);
            String badJson = manifestWithValue.replace("hf-prop-1", badId);
            boolean threw = false;
            try { OtaManifest.parse(badJson); } catch (IllegalArgumentException e) { threw = true; }
            check(threw, "OtaManifest.parse rejects unsafe release.id: " + badId);
            String safe = OtaManifest.safeDirSegment(badId);
            check(OtaManifest.isValidReleaseId(safe) && !safe.contains(".."), "safeDirSegment yields safe token: " + safe);
        }

        // 3. HTTP 206 Content-Range validation
        check(RangeUtil.isValidPartialContentRange("bytes 100-199/200", 100, 200), "valid exact 206 range");
        check(RangeUtil.isValidPartialContentRange("bytes 100-199/*", 100, 200), "valid wildcard total 206 range");
        check(!RangeUtil.isValidPartialContentRange("bytes 0-199/200", 100, 200), "wrong start offset rejected");
        check(!RangeUtil.isValidPartialContentRange("bytes 100-199/999", 100, 200), "mismatched total rejected");
        check(!RangeUtil.isValidPartialContentRange("bytes 100-200/200", 100, 200), "end >= total rejected");
        check(!RangeUtil.isValidPartialContentRange("bytes 100-50/200", 100, 200), "end < start rejected");
        check(!RangeUtil.isValidPartialContentRange(null, 100, 200), "null Content-Range rejected");
        check(!RangeUtil.isValidPartialContentRange("items 100-199/200", 100, 200), "non-bytes unit rejected");
    }

    public static void main(String[] args) {
        testMiniJson();
        testDeviceIdentityR37R6Fallbacks();
        testOtaManifestAndFiltering();
        testOrsBuilderSafetyAndScripts();
        testVerifierRegressions();
        System.out.println("ALL_JAVA_CORE_TESTS_PASSED checks=" + passed);
    }
}
"""


class YuROMUpdaterTestSuite(unittest.TestCase):
    def test_pure_java_core_modules_on_host_jvm(self):
        core_files = sorted(CORE_SRC_DIR.glob("*.java"))
        self.assertGreaterEqual(len(core_files), 4, "Expected core Java modules")
        with tempfile.TemporaryDirectory(prefix="yurom-core-jvm-test-") as td:
            tmp = Path(td)
            classes = tmp / "classes"
            classes.mkdir()
            runner_java = tmp / "YuROMUpdaterCoreTests.java"
            runner_java.write_text(JAVA_CORE_TESTS, encoding="utf-8")

            # Compile pure-Java core WITHOUT android.jar to guarantee zero Android UI coupling!
            res_c = subprocess.run(
                ["javac", "--release", "8", "-encoding", "UTF-8", "-d", str(classes), *map(str, core_files), str(runner_java)],
                capture_output=True, text=True,
            )
            self.assertEqual(res_c.returncode, 0, f"Pure-Java compile failed:\n{res_c.stderr}")

            res_r = subprocess.run(
                ["java", "-cp", str(classes), "YuROMUpdaterCoreTests"],
                capture_output=True, text=True,
            )
            self.assertEqual(res_r.returncode, 0, f"JVM core test runner failed:\n{res_r.stdout}\n{res_r.stderr}")
            self.assertIn("ALL_JAVA_CORE_TESTS_PASSED", res_r.stdout)

    def test_build_and_verify_standalone_apk(self):
        with tempfile.TemporaryDirectory(prefix="yurom-apk-verify-") as td:
            apk = Path(td) / "YuROM_Updater_v1.0.0.apk"
            info = builder.build_apk(apk, version_code=10000, version_name="1.0.0")
            self.assertTrue(apk.is_file())
            self.assertGreater(info["bytes"], 20000)

            # Check SHA-256 sidecar
            sidecar = Path(str(apk) + ".sha256")
            self.assertTrue(sidecar.is_file())
            expected_line = f"{info['sha256']}  {apk.name}"
            self.assertEqual(sidecar.read_text(encoding="utf-8").strip(), expected_line)
            h = hashlib.sha256(apk.read_bytes()).hexdigest()
            self.assertEqual(h, info["sha256"])

            # Verify aapt2 dump badging
            badging = subprocess.run([str(AAPT2), "dump", "badging", str(apk)], check=True, capture_output=True, text=True).stdout
            self.assertIn("package: name='com.yurom.updater'", badging)
            self.assertTrue("minSdkVersion:'31'" in badging or "sdkVersion:'31'" in badging, badging)
            self.assertIn("locales: '--_--' 'pl' 'tr'", badging)
            self.assertIn("application-label-pl:'Aktualizator YuROM'", badging)
            self.assertIn("targetSdkVersion:'36'", badging)
            self.assertIn("launchable-activity: name='com.yurom.updater.MainActivity'", badging)
            self.assertIn("application-label:'YuROM Updater'", badging)
            self.assertIn("application-label-tr:'YuROM Güncelleyici'", badging)

            # Verify Turkish & English strings compiled in resources
            res_dump = subprocess.run([str(AAPT2), "dump", "resources", str(apk)], check=True, capture_output=True, text=True).stdout
            self.assertIn("Veri silinmez (No Format Data)", res_dump)
            self.assertIn("No Format Data", res_dump)
            self.assertIn("Sistem (Rootsuz)", res_dump)
            self.assertIn("KernelSU / Root", res_dump)
            self.assertIn("Manuel TWRP", res_dump)

            # Verify zipalign -c -p 4 and apksigner verify --verbose
            subprocess.run([str(ZIPALIGN), "-c", "-p", "4", str(apk)], check=True, capture_output=True)
            v = subprocess.run(["java", "-jar", str(APKSIGNER_JAR), "verify", "--verbose", str(apk)], check=True, capture_output=True, text=True)
            self.assertIn("Verifies", v.stdout)

    def test_exported_release_apks_exist_and_match_sha256(self):
        targets = [
            Path("/mnt/d/WSL/S10Port-Ubuntu24.04/releases/r37/YuROM_Updater_v1.0.0.apk"),
            Path("/var/tmp/yurom-updater-build/YuROMUpdater.apk"),
        ]
        for apk in targets:
            self.assertTrue(apk.is_file(), f"Missing exported APK: {apk}")
            sidecar = Path(str(apk) + ".sha256")
            self.assertTrue(sidecar.is_file(), f"Missing sidecar: {sidecar}")
            sha_expected = sidecar.read_text(encoding="utf-8").strip().split()[0]
            sha_actual = hashlib.sha256(apk.read_bytes()).hexdigest()
            self.assertEqual(sha_actual, sha_expected, f"SHA-256 mismatch for {apk}")
            subprocess.run([str(ZIPALIGN), "-c", "-p", "4", str(apk)], check=True, capture_output=True)
            subprocess.run(["java", "-jar", str(APKSIGNER_JAR), "verify", str(apk)], check=True, capture_output=True)
            subprocess.run(["sha256sum", "-c", sidecar.name], cwd=str(apk.parent), check=True, capture_output=True)

    def test_default_manifest_url_uses_canonical_yurom_ultra_repo(self):
        prefs_src = (ROOT / "packages/YuROMUpdater/src/com/yurom/updater/Prefs.java").read_text(encoding="utf-8")
        self.assertIn("https://raw.githubusercontent.com/yuefdev/YuROM-Ultra/HEAD/yurom-ota-manifest.json", prefs_src)
        self.assertIn("https://github.com/yuefdev/YuROM-Ultra/releases/latest/download/yurom-ota-manifest.json", prefs_src)
        self.assertNotIn("YuROM-S10-OneUI9", prefs_src)
        fetcher_src = (ROOT / "packages/YuROMUpdater/src/com/yurom/updater/ManifestFetcher.java").read_text(encoding="utf-8")
        self.assertIn("Prefs.FALLBACK_MANIFEST_URL", fetcher_src)

    def test_root_broker_reboot_fix_uses_no_svc_shell_and_no_optimistic_ack(self):
        rb = (ROOT / "packages/ArtisanControl/src/com/artisanrom/control/RootBroker.java").read_text(encoding="utf-8")
        self.assertNotIn('execute("svc"', rb, "RootBroker must not shell out to /system/bin/svc (shell_exec denied in zygote)")
        self.assertIn('Class.forName("android.os.IPowerManager")', rb, "RootBroker must reflect via public android.os.IPowerManager interface")
        self.assertNotIn('pm.getClass().getMethod(', rb, "Must not reflect via non-public IPowerManager$Stub$Proxy class")
        self.assertIn("/system/bin/setprop", rb, "RootBroker must provide ELF /system/bin/setprop sys.powerctl fallback")
        self.assertIn("sys.powerctl", rb)

        # Cross-package reflection regression test proving interface reflection works on non-public Stub$Proxy
        ipm_src = """package android.os;
public interface IPowerManager {
    void reboot(boolean confirm, String reason, boolean wait);
    void shutdown(boolean confirm, String reason, boolean wait);
    public abstract class Stub {
        public static IPowerManager asInterface(Object binder) { return new Proxy(); }
        private static final class Proxy implements IPowerManager {
            public static String lastCall = "";
            @Override public void reboot(boolean c, String r, boolean w) { lastCall = "reboot:" + r; }
            @Override public void shutdown(boolean c, String r, boolean w) { lastCall = "shutdown:" + r; }
        }
    }
}
"""
        caller_src = """package com.artisanrom.control;
public class ProxyReflectCheck {
    public static void main(String[] args) throws Exception {
        Class<?> ipm = Class.forName("android.os.IPowerManager");
        Class<?> stub = Class.forName("android.os.IPowerManager$Stub");
        Object pm = stub.getMethod("asInterface", Object.class).invoke(null, new Object());
        boolean proxyThrew = false;
        try {
            pm.getClass().getMethod("reboot", boolean.class, String.class, boolean.class)
                .invoke(pm, false, "recovery", false);
        } catch (IllegalAccessException expected) {
            proxyThrew = true;
        }
        if (!proxyThrew) throw new AssertionError("Expected IllegalAccessException on private Proxy");
        ipm.getMethod("reboot", boolean.class, String.class, boolean.class).invoke(pm, false, "recovery", false);
        ipm.getMethod("shutdown", boolean.class, String.class, boolean.class).invoke(pm, false, "userrequested", false);
        System.out.println("IPM_INTERFACE_REFLECTION_OK");
    }
}
"""
        with tempfile.TemporaryDirectory(prefix="rootbroker-ipm-test-") as td:
            tmp = Path(td)
            (tmp / "android/os").mkdir(parents=True)
            (tmp / "com/artisanrom/control").mkdir(parents=True)
            (tmp / "android/os/IPowerManager.java").write_text(ipm_src, encoding="utf-8")
            (tmp / "com/artisanrom/control/ProxyReflectCheck.java").write_text(caller_src, encoding="utf-8")
            classes = tmp / "classes"
            classes.mkdir()
            subprocess.run(
                ["javac", "--release", "8", "-d", str(classes),
                 str(tmp / "android/os/IPowerManager.java"),
                 str(tmp / "com/artisanrom/control/ProxyReflectCheck.java")],
                check=True, capture_output=True, text=True,
            )
            res = subprocess.run(
                ["java", "-cp", str(classes), "com.artisanrom.control.ProxyReflectCheck"],
                check=True, capture_output=True, text=True,
            )
            self.assertIn("IPM_INTERFACE_REFLECTION_OK", res.stdout)

if __name__ == "__main__":
    unittest.main()
