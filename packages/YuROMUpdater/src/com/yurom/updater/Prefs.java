// SPDX-License-Identifier: GPL-3.0-or-later
package com.yurom.updater;

import android.content.Context;
import android.content.SharedPreferences;
import java.util.Collections;
import java.util.HashSet;
import java.util.Set;

/** SharedPreferences wrapper for YuROM Updater configuration & applied hotfix tracking. */
public final class Prefs {
    public static final String DEFAULT_MANIFEST_URL =
            "https://raw.githubusercontent.com/yuefdev/YuROM-Ultra/HEAD/yurom-ota-manifest.json";
    public static final String FALLBACK_MANIFEST_URL =
            "https://github.com/yuefdev/YuROM-Ultra/releases/latest/download/yurom-ota-manifest.json";
    private static final String LEGACY_BROKEN_MANIFEST_URL =
            "https://raw.githubusercontent.com/yuefdev/yurom-ota/main/yurom-ota-manifest.json";

    public static final String STAGING_AUTO = "auto";
    public static final String STAGING_CACHE = "cache";
    public static final String STAGING_EXTERNAL = "external";
    public static final String STAGING_DATA = "data";

    public static final String LANG_SYSTEM = "system";
    public static final String LANG_TR = "tr";
    public static final String LANG_EN = "en";

    private static final String FILE_NAME = "yurom_updater_prefs";
    private static final String KEY_MANIFEST_URL = "manifest_url";
    private static final String KEY_ALLOW_HTTP = "allow_http_test_url";
    private static final String KEY_CHANNEL = "channel";
    private static final String KEY_WIFI_ONLY = "wifi_only";
    private static final String KEY_BG_CHECK = "bg_check_enabled";
    private static final String KEY_STAGING = "staging_pref";
    private static final String KEY_LANGUAGE = "language";
    private static final String KEY_APPLIED_HOTFIXES = "applied_hotfixes";
    private static final String KEY_LAST_CHECK_UTC = "last_check_utc";
    private static final String KEY_SAF_TREE_URI = "saf_tree_uri";
    private static final String KEY_SAF_TREE_LABEL = "saf_tree_label";
    private static final String KEY_LAST_NOTIFIED_RELEASE = "last_notified_release";

    private final SharedPreferences sp;

    public Prefs(Context context) {
        this.sp = context.getApplicationContext().getSharedPreferences(FILE_NAME, Context.MODE_PRIVATE);
    }

    public String manifestUrl() {
        String u = sp.getString(KEY_MANIFEST_URL, DEFAULT_MANIFEST_URL);
        if (u == null || u.trim().isEmpty() || LEGACY_BROKEN_MANIFEST_URL.equals(u.trim())) {
            return DEFAULT_MANIFEST_URL;
        }
        return u.trim();
    }

    public void setManifestUrl(String url) {
        sp.edit().putString(KEY_MANIFEST_URL, url == null ? DEFAULT_MANIFEST_URL : url.trim()).apply();
    }

    public boolean allowHttpTestUrl() {
        return sp.getBoolean(KEY_ALLOW_HTTP, false);
    }

    public void setAllowHttpTestUrl(boolean allow) {
        sp.edit().putBoolean(KEY_ALLOW_HTTP, allow).apply();
    }

    public String channel() {
        return sp.getString(KEY_CHANNEL, "stable");
    }

    public void setChannel(String channel) {
        sp.edit().putString(KEY_CHANNEL, "beta".equals(channel) ? "beta" : "stable").apply();
    }

    public boolean wifiOnly() {
        return sp.getBoolean(KEY_WIFI_ONLY, true);
    }

    public void setWifiOnly(boolean wifiOnly) {
        sp.edit().putBoolean(KEY_WIFI_ONLY, wifiOnly).apply();
    }

    public boolean backgroundCheckEnabled() {
        return sp.getBoolean(KEY_BG_CHECK, true);
    }

    public void setBackgroundCheckEnabled(boolean enabled) {
        sp.edit().putBoolean(KEY_BG_CHECK, enabled).apply();
    }

    public String stagingPref() {
        return sp.getString(KEY_STAGING, STAGING_AUTO);
    }

    public void setStagingPref(String pref) {
        sp.edit().putString(KEY_STAGING, pref == null ? STAGING_AUTO : pref).apply();
    }

    public String language() {
        return sp.getString(KEY_LANGUAGE, LANG_SYSTEM);
    }

    public void setLanguage(String lang) {
        sp.edit().putString(KEY_LANGUAGE, lang == null ? LANG_SYSTEM : lang).apply();
    }

    public Set<String> appliedHotfixes() {
        Set<String> raw = sp.getStringSet(KEY_APPLIED_HOTFIXES, Collections.<String>emptySet());
        return raw == null ? new HashSet<String>() : new HashSet<String>(raw);
    }

    public void markHotfixApplied(String releaseId) {
        if (releaseId == null || releaseId.trim().isEmpty()) return;
        Set<String> set = appliedHotfixes();
        set.add(releaseId.trim());
        sp.edit().putStringSet(KEY_APPLIED_HOTFIXES, set).apply();
    }

    public long lastCheckUtc() {
        return sp.getLong(KEY_LAST_CHECK_UTC, 0L);
    }

    public void setLastCheckUtc(long epochSeconds) {
        sp.edit().putLong(KEY_LAST_CHECK_UTC, epochSeconds).apply();
    }

    public String safTreeUri() {
        return sp.getString(KEY_SAF_TREE_URI, "");
    }

    public String safTreeLabel() {
        return sp.getString(KEY_SAF_TREE_LABEL, "");
    }

    public void setSafTree(String uri, String label) {
        sp.edit().putString(KEY_SAF_TREE_URI, uri == null ? "" : uri)
                .putString(KEY_SAF_TREE_LABEL, label == null ? "" : label).apply();
    }

    public String lastNotifiedRelease() {
        return sp.getString(KEY_LAST_NOTIFIED_RELEASE, "");
    }

    public void setLastNotifiedRelease(String id) {
        sp.edit().putString(KEY_LAST_NOTIFIED_RELEASE, id == null ? "" : id).apply();
    }
}
