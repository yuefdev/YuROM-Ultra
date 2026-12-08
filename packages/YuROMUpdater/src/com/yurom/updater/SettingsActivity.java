// SPDX-License-Identifier: GPL-3.0-or-later
package com.yurom.updater;

import android.app.Activity;
import android.content.Context;
import android.os.Bundle;
import android.widget.ArrayAdapter;
import android.widget.Button;
import android.widget.EditText;
import android.widget.Spinner;
import android.widget.Switch;
import android.widget.Toast;
import java.io.File;

/** Updater Settings screen: manifest URL, channel, Wi-Fi-only, JobScheduler, staging, language, clear downloads. */
public final class SettingsActivity extends Activity {
    private Prefs prefs;
    private EditText etManifestUrl;
    private Switch swAllowHttp;
    private Switch swWifiOnly;
    private Switch swBgCheck;
    private Spinner spChannel;
    private Spinner spStaging;
    private Spinner spLanguage;
    private String initialLanguage;

    private static final String[] CHANNEL_VALUES = new String[] { "stable", "beta" };
    private static final String[] STAGING_VALUES = new String[] {
            Prefs.STAGING_AUTO, Prefs.STAGING_CACHE, Prefs.STAGING_EXTERNAL, Prefs.STAGING_DATA
    };
    private static final String[] LANG_VALUES = new String[] {
            Prefs.LANG_SYSTEM, Prefs.LANG_TR, Prefs.LANG_EN
    };

    @Override
    protected void attachBaseContext(Context newBase) {
        super.attachBaseContext(LocaleHelper.wrap(newBase));
    }

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_settings);
        prefs = new Prefs(this);
        initialLanguage = prefs.language();

        Button btnBack = findViewById(R.id.btn_back);
        btnBack.setOnClickListener(v -> finish());

        etManifestUrl = findViewById(R.id.et_manifest_url);
        swAllowHttp = findViewById(R.id.sw_allow_http);
        swWifiOnly = findViewById(R.id.sw_wifi_only);
        swBgCheck = findViewById(R.id.sw_bg_check);
        spChannel = findViewById(R.id.sp_channel);
        spStaging = findViewById(R.id.sp_staging);
        spLanguage = findViewById(R.id.sp_language);

        etManifestUrl.setText(prefs.manifestUrl());
        swAllowHttp.setChecked(prefs.allowHttpTestUrl());
        swWifiOnly.setChecked(prefs.wifiOnly());
        swBgCheck.setChecked(prefs.backgroundCheckEnabled());

        findViewById(R.id.btn_reset_url).setOnClickListener(v ->
                etManifestUrl.setText(Prefs.DEFAULT_MANIFEST_URL));

        ArrayAdapter<String> channelAdapter = new ArrayAdapter<>(
                this, android.R.layout.simple_spinner_dropdown_item,
                new String[] { getString(R.string.channel_stable), getString(R.string.channel_beta) });
        spChannel.setAdapter(channelAdapter);
        spChannel.setSelection(indexOf(CHANNEL_VALUES, prefs.channel()));

        ArrayAdapter<String> stagingAdapter = new ArrayAdapter<>(
                this, android.R.layout.simple_spinner_dropdown_item,
                new String[] {
                        getString(R.string.staging_auto),
                        getString(R.string.staging_cache),
                        getString(R.string.staging_external),
                        getString(R.string.staging_data)
                });
        spStaging.setAdapter(stagingAdapter);
        spStaging.setSelection(indexOf(STAGING_VALUES, prefs.stagingPref()));

        ArrayAdapter<String> langAdapter = new ArrayAdapter<>(
                this, android.R.layout.simple_spinner_dropdown_item,
                new String[] {
                        getString(R.string.lang_system),
                        getString(R.string.lang_tr),
                        getString(R.string.lang_en)
                });
        spLanguage.setAdapter(langAdapter);
        spLanguage.setSelection(indexOf(LANG_VALUES, prefs.language()));

        findViewById(R.id.btn_save_settings).setOnClickListener(v -> saveAndExit());
        findViewById(R.id.btn_clear_downloads).setOnClickListener(v -> clearDownloads());
    }

    private void saveAndExit() {
        String url = etManifestUrl.getText().toString().trim();
        if (url.isEmpty()) url = Prefs.DEFAULT_MANIFEST_URL;
        boolean allowHttp = swAllowHttp.isChecked();
        if (!url.toLowerCase(java.util.Locale.ROOT).startsWith("https://") && !allowHttp) {
            Toast.makeText(this, R.string.err_https_required, Toast.LENGTH_LONG).show();
            return;
        }
        prefs.setManifestUrl(url);
        prefs.setAllowHttpTestUrl(allowHttp);
        prefs.setWifiOnly(swWifiOnly.isChecked());
        prefs.setBackgroundCheckEnabled(swBgCheck.isChecked());
        prefs.setChannel(CHANNEL_VALUES[Math.max(0, spChannel.getSelectedItemPosition())]);
        prefs.setStagingPref(STAGING_VALUES[Math.max(0, spStaging.getSelectedItemPosition())]);
        String newLang = LANG_VALUES[Math.max(0, spLanguage.getSelectedItemPosition())];
        prefs.setLanguage(newLang);

        UpdateCheckJobService.syncSchedule(this);
        Toast.makeText(this, R.string.settings_saved, Toast.LENGTH_SHORT).show();
        setResult(!newLang.equals(initialLanguage) ? RESULT_OK : RESULT_CANCELED);
        finish();
    }

    private void clearDownloads() {
        File dir = DownloadService.downloadsRoot(this);
        long bytes = FormatUtil.directorySize(dir);
        File[] children = dir.listFiles();
        if (children != null) {
            for (File c : children) {
                FormatUtil.deleteRecursively(c);
            }
        }
        Toast.makeText(this,
                getString(R.string.settings_clear_done_fmt, FormatUtil.formatBytes(bytes)),
                Toast.LENGTH_LONG).show();
    }

    private static int indexOf(String[] arr, String val) {
        for (int i = 0; i < arr.length; i++) {
            if (arr[i].equals(val)) return i;
        }
        return 0;
    }
}
