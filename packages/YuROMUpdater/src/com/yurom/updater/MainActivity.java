// SPDX-License-Identifier: GPL-3.0-or-later
package com.yurom.updater;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.database.Cursor;
import android.graphics.Typeface;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.provider.DocumentsContract;
import android.provider.OpenableColumns;
import android.util.TypedValue;
import android.view.View;
import android.widget.Button;
import android.widget.CheckBox;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;
import com.yurom.updater.core.DeviceIdentity;
import com.yurom.updater.core.OtaManifest;
import com.yurom.updater.core.OrsBuilder;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * Main screen of YuROM Updater:
 *  - Device & Installed ROM Card (+ install capability badge + /cache & SD/OTG readiness)
 *  - Update Status Card (Hotfixes vs Full ROM, No Format Data badge, TR/EN changelog,
 *    resumable download progress + speed/ETA + Pause/Resume/Cancel, SHA-256 verification)
 *  - Pre-flight Install Confirmation Dialog (battery >= 25%, free space, root boot.img warning,
 *    expandable OpenRecoveryScript preview)
 *  - Local ZIP Flasher (+ optional SHA-256)
 *  - Manual TWRP Guide (SAF microSD/USB-OTG export + FBE warning + copy-path)
 */
public final class MainActivity extends Activity implements DownloadService.Listener {
    private static final int REQ_SETTINGS = 101;
    private static final int REQ_LOCAL_ZIP = 102;
    private static final int REQ_SAF_TREE = 103;
    private static final int REQ_NOTIF_PERM = 104;

    private final ExecutorService worker = Executors.newSingleThreadExecutor();

    private Prefs prefs;
    private AndroidSystemProbe probe;
    private DeviceIdentity.DeviceInfo deviceInfo;
    private InstallExecutor.CapabilityMode capabilityMode = InstallExecutor.CapabilityMode.MANUAL_TWRP;
    private OtaManifest.FilterResult lastFilterResult;
    private OtaManifest.Release pendingSafExportRelease;

    private TextView tvCapabilityBadge;
    private TextView tvRomTitle;
    private TextView tvDeviceModel;
    private TextView tvOsInfo;
    private TextView tvReleaseId;
    private TextView tvStorageInfo;
    private TextView tvLastChecked;
    private TextView tvUpdateStatus;
    private ProgressBar progressChecking;
    private Button btnCheckUpdates;

    private LinearLayout boxDownloadProgress;
    private TextView tvDlTitle;
    private ProgressBar progressDownload;
    private TextView tvDlDetail;
    private TextView tvDlVerifyStatus;
    private Button btnDlPauseResume;
    private Button btnDlCancel;

    private LinearLayout sectionHotfixesContainer;
    private LinearLayout listHotfixes;
    private LinearLayout sectionFullRomContainer;
    private LinearLayout listFullRoms;
    private TextView tvSafFolderStatus;

    @Override
    protected void attachBaseContext(Context newBase) {
        super.attachBaseContext(LocaleHelper.wrap(newBase));
    }

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);
        prefs = new Prefs(this);
        probe = new AndroidSystemProbe(this);
        DownloadService.ensureNotificationChannels(this);
        UpdateCheckJobService.syncSchedule(this);

        if (Build.VERSION.SDK_INT >= 33
                && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[] { Manifest.permission.POST_NOTIFICATIONS }, REQ_NOTIF_PERM);
        }

        bindViews();
        refreshDeviceCardAsync();
        updateSafFolderLabel();
    }

    @Override
    protected void onStart() {
        super.onStart();
        DownloadService.addListener(this);
    }

    @Override
    protected void onStop() {
        DownloadService.removeListener(this);
        super.onStop();
    }

    @Override
    protected void onDestroy() {
        worker.shutdown();
        super.onDestroy();
    }

    private void bindViews() {
        tvCapabilityBadge = findViewById(R.id.tv_capability_badge);
        tvRomTitle = findViewById(R.id.tv_rom_title);
        tvDeviceModel = findViewById(R.id.tv_device_model);
        tvOsInfo = findViewById(R.id.tv_os_info);
        tvReleaseId = findViewById(R.id.tv_release_id);
        tvStorageInfo = findViewById(R.id.tv_storage_info);
        tvLastChecked = findViewById(R.id.tv_last_checked);
        tvUpdateStatus = findViewById(R.id.tv_update_status);
        progressChecking = findViewById(R.id.progress_checking);
        btnCheckUpdates = findViewById(R.id.btn_check_updates);

        boxDownloadProgress = findViewById(R.id.box_download_progress);
        tvDlTitle = findViewById(R.id.tv_dl_title);
        progressDownload = findViewById(R.id.progress_download);
        tvDlDetail = findViewById(R.id.tv_dl_detail);
        tvDlVerifyStatus = findViewById(R.id.tv_dl_verify_status);
        btnDlPauseResume = findViewById(R.id.btn_dl_pause_resume);
        btnDlCancel = findViewById(R.id.btn_dl_cancel);

        sectionHotfixesContainer = findViewById(R.id.section_hotfixes_container);
        listHotfixes = findViewById(R.id.list_hotfixes);
        sectionFullRomContainer = findViewById(R.id.section_full_rom_container);
        listFullRoms = findViewById(R.id.list_full_roms);
        tvSafFolderStatus = findViewById(R.id.tv_saf_folder_status);

        findViewById(R.id.btn_settings).setOnClickListener(v ->
                startActivityForResult(new Intent(this, SettingsActivity.class), REQ_SETTINGS));

        btnCheckUpdates.setOnClickListener(v -> checkForUpdates());

        btnDlPauseResume.setOnClickListener(v -> {
            DownloadService.DownloadState st = DownloadService.currentState();
            if (st.status == DownloadService.Status.DOWNLOADING) {
                DownloadService.sendControl(this, DownloadService.ACTION_PAUSE);
            } else if (st.status == DownloadService.Status.PAUSED || st.status == DownloadService.Status.ERROR) {
                if (DownloadService.activeRelease() != null) {
                    DownloadService.sendControl(this, DownloadService.ACTION_RESUME);
                }
            }
        });

        btnDlCancel.setOnClickListener(v ->
                DownloadService.sendControl(this, DownloadService.ACTION_CANCEL));

        findViewById(R.id.btn_pick_local_zip).setOnClickListener(v -> {
            Intent pick = new Intent(Intent.ACTION_OPEN_DOCUMENT)
                    .addCategory(Intent.CATEGORY_OPENABLE)
                    .setType("application/zip");
            startActivityForResult(pick, REQ_LOCAL_ZIP);
        });

        findViewById(R.id.btn_select_saf_folder).setOnClickListener(v -> {
            pendingSafExportRelease = null;
            openSafTreePicker();
        });

        findViewById(R.id.btn_manual_guide).setOnClickListener(v -> showManualTwrpGuideDialog(null));

        updateLastCheckedText();
    }

    private void refreshDeviceCardAsync() {
        worker.execute(() -> {
            final DeviceIdentity.DeviceInfo info = DeviceIdentity.detect(probe);
            final InstallExecutor.CapabilityMode mode = InstallExecutor.detectCapability(this);
            final long cacheFree = probe.cacheFreeBytes();
            final List<AndroidSystemProbe.RemovableVolume> removables = probe.detectRemovableVolumes();

            runOnUiThread(() -> {
                deviceInfo = info;
                capabilityMode = mode;

                tvRomTitle.setText(info.formattedRomLine());
                tvDeviceModel.setText(getString(R.string.label_model_fmt,
                        info.model,
                        info.codename.isEmpty() ? "--" : info.codename,
                        info.marketingName));
                tvOsInfo.setText(getString(R.string.label_os_fmt,
                        info.androidRelease.isEmpty() ? String.valueOf(Build.VERSION.RELEASE) : info.androidRelease,
                        info.oneUiVersion.isEmpty() ? "9.0" : info.oneUiVersion,
                        info.securityPatch.isEmpty() ? Build.VERSION.SECURITY_PATCH : info.securityPatch));
                tvReleaseId.setText(getString(R.string.label_release_id_fmt,
                        info.releaseId.isEmpty() ? "--" : info.releaseId,
                        info.versionCode));

                String extLabel;
                if (removables.isEmpty()) {
                    extLabel = getString(R.string.storage_none);
                } else {
                    StringBuilder sb = new StringBuilder();
                    for (int i = 0; i < removables.size(); i++) {
                        if (i > 0) sb.append(", ");
                        AndroidSystemProbe.RemovableVolume rv = removables.get(i);
                        sb.append(rv.label).append(" (").append(FormatUtil.formatBytes(rv.freeBytes)).append(")");
                    }
                    extLabel = sb.toString();
                }
                String cacheStr = cacheFree >= 0 ? FormatUtil.formatBytes(cacheFree) : "--";
                tvStorageInfo.setText(getString(R.string.label_storage_fmt, cacheStr, extLabel));

                if (!info.supportedS10) {
                    tvCapabilityBadge.setText(R.string.cap_unsupported_device);
                    tvCapabilityBadge.setBackgroundResource(R.drawable.bg_badge_red);
                    tvCapabilityBadge.setTextColor(getColor(R.color.badge_red_fg));
                } else if (mode == InstallExecutor.CapabilityMode.PRIV_APP_ROOTLESS) {
                    tvCapabilityBadge.setText(R.string.cap_priv_app);
                    tvCapabilityBadge.setBackgroundResource(R.drawable.bg_badge_green);
                    tvCapabilityBadge.setTextColor(getColor(R.color.badge_green_fg));
                } else if (mode == InstallExecutor.CapabilityMode.ROOT_SU) {
                    tvCapabilityBadge.setText(R.string.cap_root_su);
                    tvCapabilityBadge.setBackgroundResource(R.drawable.bg_badge_blue);
                    tvCapabilityBadge.setTextColor(getColor(R.color.badge_blue_fg));
                } else {
                    tvCapabilityBadge.setText(R.string.cap_manual_twrp);
                    tvCapabilityBadge.setBackgroundResource(R.drawable.bg_badge_amber);
                    tvCapabilityBadge.setTextColor(getColor(R.color.badge_amber_fg));
                }
            });
        });
    }

    private void updateLastCheckedText() {
        long ts = prefs.lastCheckUtc();
        if (ts > 0) {
            tvLastChecked.setText(getString(R.string.last_checked_fmt, FormatUtil.formatUtcTimestamp(ts)));
            tvLastChecked.setVisibility(View.VISIBLE);
        } else {
            tvLastChecked.setVisibility(View.GONE);
        }
    }

    private void updateSafFolderLabel() {
        String label = prefs.safTreeLabel();
        if (label != null && !label.isEmpty()) {
            tvSafFolderStatus.setText(getString(R.string.saf_folder_selected_fmt, label));
            tvSafFolderStatus.setVisibility(View.VISIBLE);
        } else {
            tvSafFolderStatus.setVisibility(View.GONE);
        }
    }

    private void checkForUpdates() {
        progressChecking.setVisibility(View.VISIBLE);
        btnCheckUpdates.setEnabled(false);
        tvUpdateStatus.setText(R.string.status_checking);

        worker.execute(() -> {
            try {
                if (deviceInfo == null) {
                    deviceInfo = DeviceIdentity.detect(probe);
                }
                OtaManifest manifest = ManifestFetcher.fetch(prefs.manifestUrl(), prefs.allowHttpTestUrl());
                prefs.setLastCheckUtc(System.currentTimeMillis() / 1000L);
                final OtaManifest.FilterResult result = manifest.filterForDevice(
                        deviceInfo, prefs.channel(), prefs.appliedHotfixes(), probe);

                runOnUiThread(() -> {
                    progressChecking.setVisibility(View.GONE);
                    btnCheckUpdates.setEnabled(true);
                    lastFilterResult = result;
                    updateLastCheckedText();
                    renderFilterResult(result);
                });
            } catch (Throwable t) {
                final String msg = t.getMessage() == null ? t.toString() : t.getMessage();
                runOnUiThread(() -> {
                    progressChecking.setVisibility(View.GONE);
                    btnCheckUpdates.setEnabled(true);
                    tvUpdateStatus.setText(getString(R.string.status_error_fmt, msg));
                });
            }
        });
    }

    private void renderFilterResult(OtaManifest.FilterResult result) {
        listHotfixes.removeAllViews();
        listFullRoms.removeAllViews();

        if (result == null || result.deviceEntry == null) {
            sectionHotfixesContainer.setVisibility(View.GONE);
            sectionFullRomContainer.setVisibility(View.GONE);
            tvUpdateStatus.setText(R.string.cap_unsupported_device);
            return;
        }

        if (result.hasAnyUpdate()) {
            tvUpdateStatus.setText(R.string.status_update_available);
        } else {
            tvUpdateStatus.setText(R.string.status_up_to_date);
        }

        // Hotfixes section
        sectionHotfixesContainer.setVisibility(View.VISIBLE);
        if (result.hotfixes.isEmpty()) {
            listHotfixes.addView(makeSubtleLabel(getString(R.string.no_hotfixes)));
        } else {
            for (OtaManifest.HotfixStatus hs : result.hotfixes) {
                listHotfixes.addView(buildReleaseItemView(hs.release, hs.applied, hs.compatible));
            }
        }

        // Full ROMs section
        sectionFullRomContainer.setVisibility(View.VISIBLE);
        if (result.availableFullRoms.isEmpty()) {
            listFullRoms.addView(makeSubtleLabel(getString(R.string.no_full_rom)));
        } else {
            for (OtaManifest.Release r : result.availableFullRoms) {
                listFullRoms.addView(buildReleaseItemView(r, false, r.isCompatibleWith(deviceInfo)));
            }
        }
    }

    private View buildReleaseItemView(final OtaManifest.Release release, boolean applied, boolean compatible) {
        LinearLayout card = new LinearLayout(this);
        card.setOrientation(LinearLayout.VERTICAL);
        card.setBackgroundResource(R.drawable.bg_card);
        int pad = dp(14);
        card.setPadding(pad, pad, pad, pad);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        lp.bottomMargin = dp(10);
        card.setLayoutParams(lp);

        // Title + Channel
        TextView title = new TextView(this);
        title.setText(release.displayTitle() + "  [" + release.channel + "]");
        title.setTextColor(getColor(R.color.text_primary));
        title.setTextSize(TypedValue.COMPLEX_UNIT_SP, 15);
        title.setTypeface(null, Typeface.BOLD);
        card.addView(title);

        // Data safety badge (Green No Format Data vs Red Format Data Required)
        TextView dataBadge = new TextView(this);
        LinearLayout.LayoutParams badgeLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        badgeLp.topMargin = dp(6);
        dataBadge.setLayoutParams(badgeLp);
        dataBadge.setPadding(dp(10), dp(4), dp(10), dp(4));
        dataBadge.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11);
        dataBadge.setTypeface(null, Typeface.BOLD);
        if (!release.formatDataRequired) {
            dataBadge.setText(R.string.badge_no_format_data);
            dataBadge.setBackgroundResource(R.drawable.bg_badge_green);
            dataBadge.setTextColor(getColor(R.color.badge_green_fg));
        } else {
            dataBadge.setText(R.string.badge_format_data_required);
            dataBadge.setBackgroundResource(R.drawable.bg_badge_red);
            dataBadge.setTextColor(getColor(R.color.badge_red_fg));
        }
        card.addView(dataBadge);

        if (applied) {
            TextView appliedBadge = makePillBadge(getString(R.string.badge_hotfix_applied),
                    R.drawable.bg_badge_blue, R.color.badge_blue_fg);
            card.addView(appliedBadge);
        } else if (!compatible) {
            TextView incompat = makePillBadge(getString(R.string.badge_incompatible_source),
                    R.drawable.bg_badge_amber, R.color.badge_amber_fg);
            card.addView(incompat);
        }

        // File count, total size, staging hint
        TextView meta = new TextView(this);
        meta.setText(getString(R.string.release_meta_fmt,
                release.files.size(),
                FormatUtil.formatBytes(release.totalBytes()),
                release.recommendedStaging));
        meta.setTextColor(getColor(R.color.text_secondary));
        meta.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        LinearLayout.LayoutParams metaLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        metaLp.topMargin = dp(6);
        meta.setLayoutParams(metaLp);
        card.addView(meta);

        // Localized TR / EN changelog
        String lang = LocaleHelper.activeLanguageCode(this);
        String cl = release.changelogFor(lang);
        TextView clView = new TextView(this);
        clView.setText(getString(R.string.changelog_header) + ":\n"
                + (cl.isEmpty() ? getString(R.string.no_changelog) : cl));
        clView.setTextColor(getColor(R.color.text_primary));
        clView.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12.5f);
        clView.setPadding(dp(10), dp(8), dp(10), dp(8));
        clView.setBackgroundColor(getColor(R.color.code_bg));
        LinearLayout.LayoutParams clLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        clLp.topMargin = dp(8);
        clView.setLayoutParams(clLp);
        card.addView(clView);

        // Action row
        boolean alreadyDownloaded = areAllReleaseFilesPresent(release);
        LinearLayout actions = new LinearLayout(this);
        actions.setOrientation(LinearLayout.HORIZONTAL);
        LinearLayout.LayoutParams actLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        actLp.topMargin = dp(10);
        actions.setLayoutParams(actLp);

        Button primaryBtn = new Button(this);
        primaryBtn.setAllCaps(false);
        primaryBtn.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        primaryBtn.setTypeface(null, Typeface.BOLD);
        LinearLayout.LayoutParams pLp = new LinearLayout.LayoutParams(0, dp(42), 1f);
        primaryBtn.setLayoutParams(pLp);

        if (!alreadyDownloaded) {
            primaryBtn.setBackgroundResource(R.drawable.bg_button_primary);
            primaryBtn.setTextColor(0xFFFFFFFF);
            primaryBtn.setText(R.string.btn_download);
            primaryBtn.setOnClickListener(v -> DownloadService.startReleaseDownload(this, release));
        } else {
            primaryBtn.setBackgroundResource(R.drawable.bg_button_primary);
            primaryBtn.setTextColor(0xFFFFFFFF);
            primaryBtn.setText(release.formatDataRequired
                    ? R.string.btn_install_twrp_format
                    : R.string.btn_install_twrp_keep_data);
            primaryBtn.setOnClickListener(v -> verifyAndOpenPreflightForRelease(release));
        }
        actions.addView(primaryBtn);

        if (alreadyDownloaded) {
            Button exportBtn = new Button(this);
            exportBtn.setAllCaps(false);
            exportBtn.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
            exportBtn.setBackgroundResource(R.drawable.bg_button_secondary);
            exportBtn.setTextColor(getColor(R.color.text_primary));
            exportBtn.setText(R.string.btn_export_saf);
            LinearLayout.LayoutParams eLp = new LinearLayout.LayoutParams(0, dp(42), 1f);
            eLp.leftMargin = dp(8);
            exportBtn.setLayoutParams(eLp);
            exportBtn.setOnClickListener(v -> exportReleaseToSaf(release));
            actions.addView(exportBtn);
        }

        card.addView(actions);
        return card;
    }

    private boolean areAllReleaseFilesPresent(OtaManifest.Release release) {
        File dir = DownloadService.releaseDownloadDir(this, release.id);
        for (OtaManifest.ReleaseFile rf : release.files) {
            File f = new File(dir, rf.name);
            if (!f.isFile() || f.length() != rf.bytes) return false;
        }
        return true;
    }

    private void verifyAndOpenPreflightForRelease(final OtaManifest.Release release) {
        tvUpdateStatus.setText(R.string.status_verifying);
        progressChecking.setVisibility(View.VISIBLE);
        worker.execute(() -> {
            try {
                File dir = DownloadService.releaseDownloadDir(this, release.id);
                List<File> files = new ArrayList<>();
                List<String> shas = new ArrayList<>();
                for (OtaManifest.ReleaseFile rf : release.files) {
                    File f = new File(dir, rf.name);
                    if (!f.isFile() || f.length() != rf.bytes) {
                        throw new IOException("Missing or incomplete file: " + rf.name);
                    }
                    String actual = FormatUtil.sha256(f);
                    if (!rf.sha256.equalsIgnoreCase(actual)) {
                        throw new IOException(getString(R.string.verify_failed_fmt, rf.name));
                    }
                    files.add(f);
                    shas.add(rf.sha256);
                }

                InstallExecutor.StagingTarget target = InstallExecutor.chooseStagingTarget(
                        this, capabilityMode, prefs.stagingPref(), release.id, release.isFullRom(), release.totalBytes());
                OrsBuilder.OrsPlan plan = null;
                if (target != null) {
                    String installerTwrpPath = target.twrpDirPath + "/" + release.installerFile;
                    plan = OrsBuilder.buildForRelease(release, installerTwrpPath);
                }
                final InstallExecutor.StagingTarget finalTarget = target;
                final OrsBuilder.OrsPlan finalPlan = plan;

                runOnUiThread(() -> {
                    progressChecking.setVisibility(View.GONE);
                    tvUpdateStatus.setText(R.string.status_ready);
                    if (capabilityMode == InstallExecutor.CapabilityMode.MANUAL_TWRP || finalTarget == null || finalPlan == null) {
                        showManualTwrpGuideDialog(dir.getAbsolutePath() + "/" + release.installerFile);
                    } else {
                        showPreflightInstallDialog(
                                release.displayTitle(),
                                release.id,
                                release.isFullRom(),
                                release.totalBytes(),
                                finalTarget,
                                finalPlan,
                                files,
                                shas);
                    }
                });
            } catch (Throwable t) {
                final String msg = t.getMessage() == null ? t.toString() : t.getMessage();
                runOnUiThread(() -> {
                    progressChecking.setVisibility(View.GONE);
                    tvUpdateStatus.setText(getString(R.string.status_error_fmt, msg));
                    showErrorDialog(msg);
                });
            }
        });
    }

    private void showPreflightInstallDialog(
            final String title,
            final String releaseId,
            final boolean isFullRom,
            final long requiredBytes,
            final InstallExecutor.StagingTarget target,
            final OrsBuilder.OrsPlan plan,
            final List<File> verifiedFiles,
            final List<String> expectedShas) {
        int battery = probe.batteryPercent();
        boolean charging = probe.isCharging();
        boolean batteryLow = battery < 25 && !charging;
        boolean spaceLow = target.freeBytes >= 0 && target.freeBytes < requiredBytes;
        boolean rootedHint = isFullRom && probe.isRootedDeviceHint();

        ScrollView scroll = new ScrollView(this);
        LinearLayout body = new LinearLayout(this);
        body.setOrientation(LinearLayout.VERTICAL);
        body.setPadding(dp(20), dp(14), dp(20), dp(10));
        scroll.addView(body);

        TextView head = new TextView(this);
        head.setText(title);
        head.setTextColor(getColor(R.color.text_primary));
        head.setTextSize(TypedValue.COMPLEX_UNIT_SP, 16);
        head.setTypeface(null, Typeface.BOLD);
        body.addView(head);

        // Battery status
        TextView batView = new TextView(this);
        batView.setPadding(0, dp(10), 0, 0);
        if (batteryLow) {
            batView.setText(getString(R.string.preflight_battery_low_fmt, battery));
            batView.setTextColor(getColor(R.color.badge_red_fg));
        } else {
            batView.setText(getString(R.string.preflight_battery_ok_fmt, battery));
            batView.setTextColor(getColor(R.color.badge_green_fg));
        }
        body.addView(batView);

        final CheckBox overrideBattery = new CheckBox(this);
        overrideBattery.setText(R.string.preflight_override_battery);
        overrideBattery.setVisibility(batteryLow ? View.VISIBLE : View.GONE);
        body.addView(overrideBattery);

        // Free space status
        TextView spaceView = new TextView(this);
        spaceView.setPadding(0, dp(8), 0, 0);
        spaceView.setText(getString(R.string.preflight_space_fmt,
                plan.stagedInstallerPath,
                target.freeBytes >= 0 ? FormatUtil.formatBytes(target.freeBytes) : "--",
                FormatUtil.formatBytes(requiredBytes)));
        spaceView.setTextColor(spaceLow ? getColor(R.color.badge_red_fg) : getColor(R.color.text_secondary));
        body.addView(spaceView);

        if (spaceLow) {
            TextView warnSpace = new TextView(this);
            warnSpace.setText(R.string.preflight_space_low);
            warnSpace.setTextColor(getColor(R.color.badge_red_fg));
            warnSpace.setTypeface(null, Typeface.BOLD);
            body.addView(warnSpace);
        }

        // Root boot.img warning on full ROM updates
        if (rootedHint) {
            TextView rootWarn = new TextView(this);
            LinearLayout.LayoutParams rwLp = new LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
            rwLp.topMargin = dp(10);
            rootWarn.setLayoutParams(rwLp);
            rootWarn.setBackgroundResource(R.drawable.bg_badge_amber);
            rootWarn.setPadding(dp(10), dp(8), dp(10), dp(8));
            rootWarn.setText(R.string.preflight_root_boot_warning);
            rootWarn.setTextColor(getColor(R.color.badge_amber_fg));
            rootWarn.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
            body.addView(rootWarn);
        }

        // Expandable OpenRecoveryScript preview
        final TextView orsPreview = new TextView(this);
        orsPreview.setText(plan.openRecoveryScript.trim());
        orsPreview.setTypeface(Typeface.MONOSPACE);
        orsPreview.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11);
        orsPreview.setTextColor(getColor(R.color.text_primary));
        orsPreview.setBackgroundColor(getColor(R.color.code_bg));
        orsPreview.setPadding(dp(10), dp(10), dp(10), dp(10));
        orsPreview.setVisibility(View.GONE);

        final Button toggleOrs = new Button(this);
        toggleOrs.setText(R.string.preflight_show_ors);
        toggleOrs.setAllCaps(false);
        toggleOrs.setBackgroundResource(R.drawable.bg_button_secondary);
        toggleOrs.setTextColor(getColor(R.color.accent_blue));
        LinearLayout.LayoutParams tLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(38));
        tLp.topMargin = dp(12);
        toggleOrs.setLayoutParams(tLp);
        toggleOrs.setOnClickListener(v -> {
            boolean show = orsPreview.getVisibility() != View.VISIBLE;
            orsPreview.setVisibility(show ? View.VISIBLE : View.GONE);
            toggleOrs.setText(show ? R.string.preflight_hide_ors : R.string.preflight_show_ors);
        });
        body.addView(toggleOrs);
        body.addView(orsPreview);

        AlertDialog dialog = new AlertDialog.Builder(this)
                .setTitle(R.string.preflight_title)
                .setView(scroll)
                .setNegativeButton(R.string.btn_cancel, null)
                .setPositiveButton(R.string.preflight_confirm_reboot, null)
                .create();

        dialog.setOnShowListener(d -> {
            Button ok = dialog.getButton(AlertDialog.BUTTON_POSITIVE);
            ok.setEnabled(!spaceLow);
            ok.setOnClickListener(v -> {
                if (batteryLow && !overrideBattery.isChecked()) {
                    Toast.makeText(this, getString(R.string.preflight_battery_low_fmt, battery), Toast.LENGTH_LONG).show();
                    return;
                }
                dialog.dismiss();
                executeStageAndReboot(releaseId, isFullRom, target, plan, verifiedFiles, expectedShas);
            });
        });
        dialog.show();
    }

    private void executeStageAndReboot(
            final String releaseId,
            final boolean isFullRom,
            final InstallExecutor.StagingTarget target,
            final OrsBuilder.OrsPlan plan,
            final List<File> verifiedFiles,
            final List<String> expectedShas) {
        tvUpdateStatus.setText(R.string.staging_in_progress);
        progressChecking.setVisibility(View.VISIBLE);

        worker.execute(() -> {
            try {
                InstallExecutor.stageAndRebootToTwrp(
                        this, capabilityMode, target, plan, verifiedFiles, expectedShas,
                        msg -> runOnUiThread(() -> tvUpdateStatus.setText(msg)));
                if (!isFullRom && releaseId != null && !releaseId.isEmpty()) {
                    prefs.markHotfixApplied(releaseId);
                }
                runOnUiThread(() -> {
                    progressChecking.setVisibility(View.GONE);
                    tvUpdateStatus.setText(R.string.staging_rebooting);
                });
            } catch (Throwable t) {
                final String msg = t.getMessage() == null ? t.toString() : t.getMessage();
                runOnUiThread(() -> {
                    progressChecking.setVisibility(View.GONE);
                    tvUpdateStatus.setText(getString(R.string.status_error_fmt, msg));
                    showErrorDialog(msg);
                });
            }
        });
    }

    private void handleLocalZipPicked(final Uri uri) {
        final String displayName = queryDisplayName(uri);
        final boolean looksFullRom = displayName.toUpperCase(java.util.Locale.ROOT).contains("INSTALLER");

        LinearLayout panel = new LinearLayout(this);
        panel.setOrientation(LinearLayout.VERTICAL);
        panel.setPadding(dp(20), dp(12), dp(20), dp(8));

        TextView nameView = new TextView(this);
        nameView.setText(displayName);
        nameView.setTypeface(null, Typeface.BOLD);
        nameView.setTextColor(getColor(R.color.text_primary));
        panel.addView(nameView);

        final EditText shaInput = new EditText(this);
        shaInput.setHint(R.string.local_zip_sha_hint);
        shaInput.setSingleLine(true);
        panel.addView(shaInput);

        final CheckBox fullRomBox = new CheckBox(this);
        fullRomBox.setText(R.string.local_zip_full_rom_check);
        fullRomBox.setChecked(looksFullRom);
        panel.addView(fullRomBox);

        new AlertDialog.Builder(this)
                .setTitle(R.string.local_zip_dialog_title)
                .setView(panel)
                .setNegativeButton(R.string.btn_cancel, null)
                .setPositiveButton(R.string.ok, (d, w) -> {
                    String expectedSha = shaInput.getText().toString().trim();
                    boolean isFull = fullRomBox.isChecked();
                    prepareLocalZipForFlash(uri, displayName, expectedSha, isFull);
                })
                .show();
    }

    private void prepareLocalZipForFlash(
            final Uri uri,
            final String displayName,
            final String expectedSha,
            final boolean isFullRom) {
        progressChecking.setVisibility(View.VISIBLE);
        tvUpdateStatus.setText(R.string.status_verifying);
        worker.execute(() -> {
            try {
                File localDir = new File(DownloadService.downloadsRoot(this), "local_zip");
                FormatUtil.deleteRecursively(localDir);
                localDir.mkdirs();
                String safeName = displayName.replaceAll("[^A-Za-z0-9._-]", "_");
                if (!safeName.toLowerCase(java.util.Locale.ROOT).endsWith(".zip")) {
                    safeName = safeName + ".zip";
                }
                File copied = new File(localDir, safeName);
                try (InputStream in = getContentResolver().openInputStream(uri);
                     OutputStream out = new FileOutputStream(copied)) {
                    if (in == null) throw new IOException("Cannot open selected ZIP");
                    byte[] buf = new byte[64 * 1024];
                    int n;
                    while ((n = in.read(buf)) != -1) out.write(buf, 0, n);
                }
                String actualSha = FormatUtil.sha256(copied);
                if (!expectedSha.isEmpty() && !expectedSha.equalsIgnoreCase(actualSha)) {
                    copied.delete();
                    throw new IOException(getString(R.string.local_zip_sha_mismatch));
                }

                InstallExecutor.StagingTarget target = InstallExecutor.chooseStagingTarget(
                        this, capabilityMode, prefs.stagingPref(), "local", isFullRom, copied.length());
                OrsBuilder.OrsPlan plan = null;
                if (target != null) {
                    String twrpPath = target.twrpDirPath + "/" + copied.getName();
                    plan = OrsBuilder.buildForLocalZip(twrpPath, isFullRom, true);
                }
                final InstallExecutor.StagingTarget finalTarget = target;
                final OrsBuilder.OrsPlan finalPlan = plan;

                runOnUiThread(() -> {
                    progressChecking.setVisibility(View.GONE);
                    tvUpdateStatus.setText(R.string.status_ready);
                    if (capabilityMode == InstallExecutor.CapabilityMode.MANUAL_TWRP || finalTarget == null || finalPlan == null) {
                        showManualTwrpGuideDialog(copied.getAbsolutePath());
                    } else {
                        showPreflightInstallDialog(
                                copied.getName(),
                                "",
                                isFullRom,
                                copied.length(),
                                finalTarget,
                                finalPlan,
                                Collections.singletonList(copied),
                                Collections.singletonList(actualSha));
                    }
                });
            } catch (Throwable t) {
                final String msg = t.getMessage() == null ? t.toString() : t.getMessage();
                runOnUiThread(() -> {
                    progressChecking.setVisibility(View.GONE);
                    tvUpdateStatus.setText(getString(R.string.status_error_fmt, msg));
                    showErrorDialog(msg);
                });
            }
        });
    }

    private void exportReleaseToSaf(final OtaManifest.Release release) {
        String treeUriStr = prefs.safTreeUri();
        if (treeUriStr == null || treeUriStr.isEmpty()) {
            pendingSafExportRelease = release;
            openSafTreePicker();
            return;
        }
        runSafExport(release, Uri.parse(treeUriStr));
    }

    private void openSafTreePicker() {
        Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT_TREE);
        intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION
                | Intent.FLAG_GRANT_WRITE_URI_PERMISSION
                | Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION);
        startActivityForResult(intent, REQ_SAF_TREE);
    }

    private void runSafExport(final OtaManifest.Release release, final Uri treeUri) {
        progressChecking.setVisibility(View.VISIBLE);
        tvUpdateStatus.setText(R.string.staging_in_progress);
        worker.execute(() -> {
            try {
                String docId = DocumentsContract.getTreeDocumentId(treeUri);
                Uri parentDocUri = DocumentsContract.buildDocumentUriUsingTree(treeUri, docId);
                File srcDir = DownloadService.releaseDownloadDir(this, release.id);
                int count = 0;
                for (OtaManifest.ReleaseFile rf : release.files) {
                    File src = new File(srcDir, rf.name);
                    if (!src.isFile()) throw new IOException("Missing file: " + rf.name);
                    Uri created = DocumentsContract.createDocument(
                            getContentResolver(), parentDocUri, "application/zip", rf.name);
                    if (created == null) throw new IOException("Could not create SAF file: " + rf.name);
                    try (InputStream in = new FileInputStream(src);
                         OutputStream out = getContentResolver().openOutputStream(created, "w")) {
                        if (out == null) throw new IOException("Could not open SAF output for " + rf.name);
                        byte[] buf = new byte[128 * 1024];
                        int n;
                        while ((n = in.read(buf)) != -1) out.write(buf, 0, n);
                    }
                    count++;
                }
                final int exported = count;
                runOnUiThread(() -> {
                    progressChecking.setVisibility(View.GONE);
                    tvUpdateStatus.setText(getString(R.string.saf_export_done_fmt, exported));
                    showManualTwrpGuideDialog(prefs.safTreeLabel() + "/" + release.installerFile);
                });
            } catch (Throwable t) {
                final String msg = t.getMessage() == null ? t.toString() : t.getMessage();
                runOnUiThread(() -> {
                    progressChecking.setVisibility(View.GONE);
                    showErrorDialog(msg);
                });
            }
        });
    }

    private void showManualTwrpGuideDialog(final String pathHint) {
        ScrollView scroll = new ScrollView(this);
        LinearLayout body = new LinearLayout(this);
        body.setOrientation(LinearLayout.VERTICAL);
        body.setPadding(dp(20), dp(14), dp(20), dp(10));
        scroll.addView(body);

        TextView fbeWarn = new TextView(this);
        fbeWarn.setBackgroundResource(R.drawable.bg_badge_amber);
        fbeWarn.setPadding(dp(12), dp(10), dp(12), dp(10));
        fbeWarn.setText(R.string.fbe_warning_banner);
        fbeWarn.setTextColor(getColor(R.color.badge_amber_fg));
        fbeWarn.setTypeface(null, Typeface.BOLD);
        fbeWarn.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        body.addView(fbeWarn);

        if (pathHint != null && !pathHint.isEmpty()) {
            TextView pathView = new TextView(this);
            LinearLayout.LayoutParams plp = new LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
            plp.topMargin = dp(10);
            pathView.setLayoutParams(plp);
            pathView.setBackgroundColor(getColor(R.color.code_bg));
            pathView.setPadding(dp(10), dp(8), dp(10), dp(8));
            pathView.setTypeface(Typeface.MONOSPACE);
            pathView.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11.5f);
            pathView.setText(pathHint);
            body.addView(pathView);
        }

        TextView steps = new TextView(this);
        LinearLayout.LayoutParams slp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        slp.topMargin = dp(12);
        steps.setLayoutParams(slp);
        steps.setText(R.string.manual_twrp_steps);
        steps.setTextColor(getColor(R.color.text_primary));
        steps.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13.5f);
        body.addView(steps);

        AlertDialog.Builder builder = new AlertDialog.Builder(this)
                .setTitle(R.string.section_manual_twrp)
                .setView(scroll)
                .setPositiveButton(R.string.close, null);

        if (pathHint != null && !pathHint.isEmpty()) {
            builder.setNeutralButton(R.string.btn_copy_path, (d, w) -> {
                ClipboardManager cm = (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
                if (cm != null) {
                    cm.setPrimaryClip(ClipData.newPlainText("YuROM OTA Path", pathHint));
                    Toast.makeText(this, R.string.copied_to_clipboard, Toast.LENGTH_SHORT).show();
                }
            });
        }
        builder.show();
    }

    @Override
    public void onDownloadStateChanged(final DownloadService.DownloadState state) {
        runOnUiThread(() -> {
            if (state.status == DownloadService.Status.IDLE) {
                boxDownloadProgress.setVisibility(View.GONE);
                return;
            }
            boxDownloadProgress.setVisibility(View.VISIBLE);
            tvDlTitle.setText(state.releaseTitle + (state.currentFileName.isEmpty() ? "" : " · " + state.currentFileName));
            int permille = state.overallTotal > 0 ? (int) ((state.overallDone * 1000L) / state.overallTotal) : 0;
            progressDownload.setIndeterminate(state.status == DownloadService.Status.VERIFYING);
            progressDownload.setProgress(Math.max(0, Math.min(1000, permille)));

            if (state.status == DownloadService.Status.DOWNLOADING) {
                tvUpdateStatus.setText(R.string.status_downloading);
                tvDlDetail.setText(getString(R.string.progress_detail_fmt,
                        state.fileIndex, state.totalFiles,
                        FormatUtil.formatBytes(state.overallDone),
                        FormatUtil.formatBytes(state.overallTotal),
                        FormatUtil.formatSpeed(state.speedBytesPerSec),
                        FormatUtil.formatEta(state.etaSeconds)));
                tvDlVerifyStatus.setVisibility(View.GONE);
                btnDlPauseResume.setVisibility(View.VISIBLE);
                btnDlPauseResume.setText(R.string.btn_pause);
                btnDlCancel.setVisibility(View.VISIBLE);
            } else if (state.status == DownloadService.Status.PAUSED) {
                tvUpdateStatus.setText(R.string.status_paused);
                tvDlDetail.setText(FormatUtil.formatBytes(state.overallDone) + " / " + FormatUtil.formatBytes(state.overallTotal));
                btnDlPauseResume.setVisibility(View.VISIBLE);
                btnDlPauseResume.setText(R.string.btn_resume);
                btnDlCancel.setVisibility(View.VISIBLE);
            } else if (state.status == DownloadService.Status.VERIFYING) {
                tvUpdateStatus.setText(R.string.status_verifying);
                tvDlDetail.setText(R.string.status_verifying);
                btnDlPauseResume.setVisibility(View.GONE);
                btnDlCancel.setVisibility(View.GONE);
            } else if (state.status == DownloadService.Status.READY) {
                tvUpdateStatus.setText(R.string.status_ready);
                tvDlDetail.setText(FormatUtil.formatBytes(state.overallTotal));
                tvDlVerifyStatus.setText(R.string.verify_ok);
                tvDlVerifyStatus.setTextColor(getColor(R.color.badge_green_fg));
                tvDlVerifyStatus.setVisibility(View.VISIBLE);
                btnDlPauseResume.setVisibility(View.GONE);
                btnDlCancel.setVisibility(View.GONE);
                if (lastFilterResult != null) {
                    renderFilterResult(lastFilterResult);
                }
            } else if (state.status == DownloadService.Status.ERROR) {
                tvUpdateStatus.setText(getString(R.string.status_error_fmt, state.errorMessage));
                tvDlDetail.setText(state.errorMessage);
                tvDlVerifyStatus.setVisibility(View.GONE);
                btnDlPauseResume.setVisibility(View.VISIBLE);
                btnDlPauseResume.setText(R.string.btn_resume);
                btnDlCancel.setVisibility(View.VISIBLE);
            }
        });
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == REQ_SETTINGS && resultCode == RESULT_OK) {
            recreate();
            return;
        }
        if (resultCode != RESULT_OK || data == null || data.getData() == null) {
            return;
        }
        Uri uri = data.getData();
        if (requestCode == REQ_LOCAL_ZIP) {
            handleLocalZipPicked(uri);
        } else if (requestCode == REQ_SAF_TREE) {
            try {
                getContentResolver().takePersistableUriPermission(
                        uri, Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_GRANT_WRITE_URI_PERMISSION);
            } catch (SecurityException ignored) {}
            String label = uri.getLastPathSegment() == null ? uri.toString() : uri.getLastPathSegment();
            prefs.setSafTree(uri.toString(), label);
            updateSafFolderLabel();
            if (pendingSafExportRelease != null) {
                OtaManifest.Release r = pendingSafExportRelease;
                pendingSafExportRelease = null;
                runSafExport(r, uri);
            }
        }
    }

    private String queryDisplayName(Uri uri) {
        try (Cursor c = getContentResolver().query(uri, new String[] { OpenableColumns.DISPLAY_NAME }, null, null, null)) {
            if (c != null && c.moveToFirst()) {
                String n = c.getString(0);
                if (n != null && !n.trim().isEmpty()) return n.trim();
            }
        } catch (Throwable ignored) {}
        String seg = uri.getLastPathSegment();
        return seg == null ? "local_update.zip" : seg;
    }

    private TextView makeSubtleLabel(String text) {
        TextView tv = new TextView(this);
        tv.setText(text);
        tv.setTextColor(getColor(R.color.text_secondary));
        tv.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        tv.setPadding(0, dp(4), 0, dp(4));
        return tv;
    }

    private TextView makePillBadge(String text, int bgRes, int fgColorRes) {
        TextView tv = new TextView(this);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        lp.topMargin = dp(6);
        tv.setLayoutParams(lp);
        tv.setBackgroundResource(bgRes);
        tv.setTextColor(getColor(fgColorRes));
        tv.setPadding(dp(10), dp(4), dp(10), dp(4));
        tv.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11);
        tv.setTypeface(null, Typeface.BOLD);
        tv.setText(text);
        return tv;
    }

    private void showErrorDialog(String message) {
        new AlertDialog.Builder(this)
                .setTitle(R.string.app_name)
                .setMessage(message)
                .setPositiveButton(R.string.ok, null)
                .show();
    }

    private int dp(int n) {
        return Math.round(n * getResources().getDisplayMetrics().density);
    }
}
