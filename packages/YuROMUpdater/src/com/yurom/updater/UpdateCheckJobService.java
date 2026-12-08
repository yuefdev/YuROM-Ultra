// SPDX-License-Identifier: GPL-3.0-or-later
package com.yurom.updater;

import android.app.Notification;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.job.JobInfo;
import android.app.job.JobParameters;
import android.app.job.JobScheduler;
import android.app.job.JobService;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import com.yurom.updater.core.DeviceIdentity;
import com.yurom.updater.core.OtaManifest;
import java.util.List;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/** Periodic JobScheduler check for new YuROM hotfixes and full ROM updates. */
public final class UpdateCheckJobService extends JobService {
    private static final int JOB_ID = 37001;
    private static final long INTERVAL_MS = 12L * 60L * 60L * 1000L;
    private final ExecutorService executor = Executors.newSingleThreadExecutor();

    public static void syncSchedule(Context context) {
        JobScheduler scheduler = (JobScheduler) context.getSystemService(Context.JOB_SCHEDULER_SERVICE);
        if (scheduler == null) return;
        Prefs prefs = new Prefs(context);
        if (!prefs.backgroundCheckEnabled()) {
            scheduler.cancel(JOB_ID);
            return;
        }
        int networkType = prefs.wifiOnly() ? JobInfo.NETWORK_TYPE_UNMETERED : JobInfo.NETWORK_TYPE_ANY;
        JobInfo job = new JobInfo.Builder(JOB_ID, new ComponentName(context, UpdateCheckJobService.class))
                .setPeriodic(INTERVAL_MS)
                .setRequiredNetworkType(networkType)
                .setPersisted(true)
                .build();
        scheduler.schedule(job);
    }

    @Override
    public boolean onStartJob(final JobParameters params) {
        executor.execute(() -> {
            try {
                Context ctx = LocaleHelper.wrap(getApplicationContext());
                DownloadService.ensureNotificationChannels(ctx);
                Prefs prefs = new Prefs(ctx);
                AndroidSystemProbe probe = new AndroidSystemProbe(ctx);
                DeviceIdentity.DeviceInfo device = DeviceIdentity.detect(probe);
                OtaManifest manifest = ManifestFetcher.fetch(prefs.manifestUrl(), prefs.allowHttpTestUrl());
                prefs.setLastCheckUtc(System.currentTimeMillis() / 1000L);

                OtaManifest.FilterResult result = manifest.filterForDevice(
                        device, prefs.channel(), prefs.appliedHotfixes(), probe);
                OtaManifest.Release top = result.latestFullRomUpdate();
                if (top == null) {
                    List<OtaManifest.Release> hotfixes = result.pendingHotfixes();
                    if (!hotfixes.isEmpty()) top = hotfixes.get(0);
                }
                if (top != null && !top.id.equals(prefs.lastNotifiedRelease())) {
                    prefs.setLastNotifiedRelease(top.id);
                    NotificationManager nm = (NotificationManager) ctx.getSystemService(Context.NOTIFICATION_SERVICE);
                    if (nm != null) {
                        PendingIntent pi = PendingIntent.getActivity(
                                ctx, 2, new Intent(ctx, MainActivity.class), PendingIntent.FLAG_IMMUTABLE);
                        Notification n = new Notification.Builder(ctx, DownloadService.CHANNEL_ALERTS)
                                .setSmallIcon(R.drawable.ic_notification)
                                .setContentTitle(ctx.getString(R.string.notif_update_found_title))
                                .setContentText(ctx.getString(R.string.notif_update_found_text_fmt, top.displayTitle()))
                                .setContentIntent(pi)
                                .setAutoCancel(true)
                                .build();
                        nm.notify(1003, n);
                    }
                }
            } catch (Throwable ignored) {
            } finally {
                jobFinished(params, false);
            }
        });
        return true;
    }

    @Override
    public boolean onStopJob(JobParameters params) {
        return false;
    }

    @Override
    public void onDestroy() {
        executor.shutdownNow();
        super.onDestroy();
    }
}
