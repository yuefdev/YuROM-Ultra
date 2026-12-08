// SPDX-License-Identifier: GPL-3.0-or-later
package com.yurom.updater;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.os.IBinder;
import android.os.PowerManager;
import com.yurom.updater.core.OtaManifest;
import com.yurom.updater.core.RangeUtil;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.RandomAccessFile;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * Resumable foreground OTA downloader with Range/If-Range HTTP 206 validation,
 * mirror fallback across urls[], strict HTTPS enforcement, PARTIAL_WAKE_LOCK,
 * and streaming SHA-256 verification before atomic .part -> final rename.
 */
public final class DownloadService extends Service {
    public static final String CHANNEL_DOWNLOADS = "yurom_updater_downloads";
    public static final String CHANNEL_ALERTS = "yurom_updater_alerts";
    private static final int NOTIF_ID_DOWNLOAD = 1001;

    public static final String ACTION_START = "com.yurom.updater.action.START_DOWNLOAD";
    public static final String ACTION_PAUSE = "com.yurom.updater.action.PAUSE_DOWNLOAD";
    public static final String ACTION_RESUME = "com.yurom.updater.action.RESUME_DOWNLOAD";
    public static final String ACTION_CANCEL = "com.yurom.updater.action.CANCEL_DOWNLOAD";

    public enum Status {
        IDLE, DOWNLOADING, PAUSED, VERIFYING, READY, ERROR
    }

    public static final class DownloadState {
        public final Status status;
        public final String releaseId;
        public final String releaseTitle;
        public final int fileIndex;
        public final int totalFiles;
        public final String currentFileName;
        public final long overallDone;
        public final long overallTotal;
        public final long speedBytesPerSec;
        public final long etaSeconds;
        public final String errorMessage;
        public final File verifiedDir;

        public DownloadState(
                Status status,
                String releaseId,
                String releaseTitle,
                int fileIndex,
                int totalFiles,
                String currentFileName,
                long overallDone,
                long overallTotal,
                long speedBytesPerSec,
                long etaSeconds,
                String errorMessage,
                File verifiedDir) {
            this.status = status;
            this.releaseId = releaseId;
            this.releaseTitle = releaseTitle;
            this.fileIndex = fileIndex;
            this.totalFiles = totalFiles;
            this.currentFileName = currentFileName;
            this.overallDone = overallDone;
            this.overallTotal = overallTotal;
            this.speedBytesPerSec = speedBytesPerSec;
            this.etaSeconds = etaSeconds;
            this.errorMessage = errorMessage;
            this.verifiedDir = verifiedDir;
        }
    }

    public interface Listener {
        void onDownloadStateChanged(DownloadState state);
    }

    private static final CopyOnWriteArrayList<Listener> LISTENERS = new CopyOnWriteArrayList<>();
    private static volatile OtaManifest.Release pendingRelease;
    private static volatile DownloadState currentState = new DownloadState(
            Status.IDLE, "", "", 0, 0, "", 0L, 0L, 0L, -1L, "", null);

    private final ExecutorService executor = Executors.newSingleThreadExecutor();
    private volatile boolean jobRunning;
    private volatile boolean pauseRequested;
    private volatile boolean cancelRequested;

    public static void addListener(Listener listener) {
        if (listener != null) {
            LISTENERS.addIfAbsent(listener);
            listener.onDownloadStateChanged(currentState);
        }
    }

    public static void removeListener(Listener listener) {
        LISTENERS.remove(listener);
    }

    public static DownloadState currentState() {
        return currentState;
    }

    public static OtaManifest.Release activeRelease() {
        return pendingRelease;
    }

    public static File downloadsRoot(Context context) {
        File dir = new File(context.getApplicationContext().getFilesDir(), "downloads");
        if (!dir.exists()) dir.mkdirs();
        return dir;
    }

    public static File releaseDownloadDir(Context context, String releaseId) {
        String safe = OtaManifest.safeDirSegment(releaseId);
        File dir = new File(downloadsRoot(context), safe);
        if (!dir.exists()) dir.mkdirs();
        return dir;
    }

    public static void startReleaseDownload(Context context, OtaManifest.Release release) {
        pendingRelease = release;
        Intent intent = new Intent(context, DownloadService.class).setAction(ACTION_START);
        context.startForegroundService(intent);
    }

    public static void sendControl(Context context, String action) {
        Intent intent = new Intent(context, DownloadService.class).setAction(action);
        if (ACTION_START.equals(action) || ACTION_RESUME.equals(action)) {
            context.startForegroundService(intent);
        } else {
            context.startService(intent);
        }
    }

    public static void ensureNotificationChannels(Context context) {
        NotificationManager nm = (NotificationManager) context.getSystemService(Context.NOTIFICATION_SERVICE);
        if (nm == null) return;
        NotificationChannel dl = new NotificationChannel(
                CHANNEL_DOWNLOADS,
                context.getString(R.string.notif_channel_downloads),
                NotificationManager.IMPORTANCE_LOW);
        NotificationChannel alerts = new NotificationChannel(
                CHANNEL_ALERTS,
                context.getString(R.string.notif_channel_alerts),
                NotificationManager.IMPORTANCE_DEFAULT);
        nm.createNotificationChannel(dl);
        nm.createNotificationChannel(alerts);
    }

    @Override
    protected void attachBaseContext(Context newBase) {
        super.attachBaseContext(LocaleHelper.wrap(newBase));
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    @Override
    public void onCreate() {
        super.onCreate();
        ensureNotificationChannels(this);
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        String action = intent == null ? ACTION_START : intent.getAction();
        if (ACTION_PAUSE.equals(action)) {
            pauseRequested = true;
            if (!jobRunning) {
                stopSelf();
            }
            return START_NOT_STICKY;
        }
        if (ACTION_CANCEL.equals(action)) {
            cancelRequested = true;
            pauseRequested = false;
            if (!jobRunning) {
                OtaManifest.Release rel = pendingRelease;
                if (rel != null) {
                    cleanupReleaseDir(releaseDownloadDir(this, rel.id));
                }
                publishState(new DownloadState(Status.IDLE, "", "", 0, 0, "", 0L, 0L, 0L, -1L, "", null));
                stopSelf();
            }
            return START_NOT_STICKY;
        }
        if (ACTION_START.equals(action) || ACTION_RESUME.equals(action)) {
            OtaManifest.Release rel = pendingRelease;
            if (rel == null) {
                stopSelf();
                return START_NOT_STICKY;
            }
            if (jobRunning) {
                return START_NOT_STICKY;
            }
            pauseRequested = false;
            cancelRequested = false;
            jobRunning = true;
            startForeground(
                    NOTIF_ID_DOWNLOAD,
                    buildNotification(rel.displayTitle(), getString(R.string.status_downloading), 0, true),
                    ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC);
            executor.execute(() -> runDownloadJob(rel));
        }
        return START_NOT_STICKY;
    }

    private void runDownloadJob(OtaManifest.Release release) {
        Prefs prefs = new Prefs(this);
        AndroidSystemProbe probe = new AndroidSystemProbe(this);
        if (prefs.wifiOnly() && !probe.isOnWifi()) {
            publishError(release, getString(R.string.err_wifi_required));
            jobRunning = false;
            stopForeground(STOP_FOREGROUND_REMOVE);
            stopSelf();
            return;
        }

        PowerManager pm = (PowerManager) getSystemService(Context.POWER_SERVICE);
        PowerManager.WakeLock wakeLock = pm != null
                ? pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "YuROMUpdater:DownloadWakeLock")
                : null;
        if (wakeLock != null) {
            wakeLock.acquire(4L * 60L * 60L * 1000L);
        }

        File workDir = releaseDownloadDir(this, release.id);
        long totalAll = release.totalBytes();
        long completedPrevious = 0L;
        boolean allowHttp = prefs.allowHttpTestUrl();

        try {
            List<OtaManifest.ReleaseFile> files = release.files;
            for (int idx = 0; idx < files.size(); idx++) {
                if (cancelRequested) {
                    cleanupReleaseDir(workDir);
                    publishState(new DownloadState(Status.IDLE, "", "", 0, 0, "", 0L, 0L, 0L, -1L, "", null));
                    return;
                }
                OtaManifest.ReleaseFile rf = files.get(idx);
                File finalFile = new File(workDir, rf.name);
                File partFile = new File(workDir, rf.name + ".part");
                File etagFile = new File(workDir, rf.name + ".etag");

                // Skip re-downloading already verified file
                if (finalFile.isFile() && finalFile.length() == rf.bytes) {
                    publishState(new DownloadState(Status.VERIFYING, release.id, release.displayTitle(),
                            idx + 1, files.size(), rf.name, completedPrevious + rf.bytes, totalAll, 0L, 0L, "", null));
                    if (rf.sha256.equalsIgnoreCase(FormatUtil.sha256(finalFile))) {
                        completedPrevious += rf.bytes;
                        continue;
                    }
                    finalFile.delete();
                }

                boolean downloaded = downloadFileWithMirrors(
                        release, rf, idx + 1, files.size(), partFile, etagFile,
                        completedPrevious, totalAll, allowHttp);
                if (!downloaded) {
                    if (cancelRequested) {
                        cleanupReleaseDir(workDir);
                        publishState(new DownloadState(Status.IDLE, "", "", 0, 0, "", 0L, 0L, 0L, -1L, "", null));
                    } else if (pauseRequested) {
                        long partLen = partFile.isFile() ? partFile.length() : 0L;
                        publishState(new DownloadState(Status.PAUSED, release.id, release.displayTitle(),
                                idx + 1, files.size(), rf.name, completedPrevious + partLen, totalAll, 0L, -1L, "", null));
                    }
                    return;
                }

                // Verify exact byte size and SHA-256 before atomic rename .part -> final
                publishState(new DownloadState(Status.VERIFYING, release.id, release.displayTitle(),
                        idx + 1, files.size(), rf.name, completedPrevious + rf.bytes, totalAll, 0L, 0L, "", null));
                updateNotification(release.displayTitle(), getString(R.string.status_verifying), 1000, true);

                long actualLen = partFile.length();
                if (actualLen != rf.bytes) {
                    partFile.delete();
                    throw new IOException("Size mismatch for " + rf.name + ": got " + actualLen + ", expected " + rf.bytes);
                }
                String actualSha = FormatUtil.sha256(partFile);
                if (!rf.sha256.equalsIgnoreCase(actualSha)) {
                    partFile.delete();
                    etagFile.delete();
                    throw new IOException(getString(R.string.verify_failed_fmt, rf.name));
                }
                if (finalFile.exists()) finalFile.delete();
                if (!partFile.renameTo(finalFile)) {
                    throw new IOException("Failed atomic rename for " + rf.name);
                }
                etagFile.delete();
                completedPrevious += rf.bytes;
            }

            publishState(new DownloadState(Status.READY, release.id, release.displayTitle(),
                    files.size(), files.size(), release.installerFile, totalAll, totalAll, 0L, 0L, "", workDir));
            notifyCompleted(release.displayTitle());
        } catch (Throwable t) {
            publishError(release, t.getMessage() == null ? t.toString() : t.getMessage());
        } finally {
            jobRunning = false;
            if (wakeLock != null && wakeLock.isHeld()) {
                wakeLock.release();
            }
            stopForeground(STOP_FOREGROUND_REMOVE);
            stopSelf();
        }
    }

    private boolean downloadFileWithMirrors(
            OtaManifest.Release release,
            OtaManifest.ReleaseFile rf,
            int fileNumber,
            int totalFiles,
            File partFile,
            File etagFile,
            long completedPrevious,
            long totalAll,
            boolean allowHttp) throws IOException {
        IOException lastError = null;
        for (String mirrorUrl : rf.urls) {
            if (pauseRequested || cancelRequested) return false;
            try {
                boolean ok = downloadSingleUrl(
                        release, rf, mirrorUrl, fileNumber, totalFiles,
                        partFile, etagFile, completedPrevious, totalAll, allowHttp);
                if (ok || pauseRequested || cancelRequested) return ok;
            } catch (IOException e) {
                lastError = e;
            }
        }
        throw lastError != null ? lastError : new IOException("All download mirrors failed for " + rf.name);
    }

    private boolean downloadSingleUrl(
            OtaManifest.Release release,
            OtaManifest.ReleaseFile rf,
            String urlStr,
            int fileNumber,
            int totalFiles,
            File partFile,
            File etagFile,
            long completedPrevious,
            long totalAll,
            boolean allowHttp) throws IOException {
        ManifestFetcher.enforceScheme(urlStr, allowHttp);

        long existing = partFile.isFile() ? partFile.length() : 0L;
        if (existing > rf.bytes) {
            partFile.delete();
            etagFile.delete();
            existing = 0L;
        }
        if (existing == rf.bytes) {
            return true;
        }

        String savedIfRange = readSmallText(etagFile);
        String currentUrl = urlStr.trim();

        int redirects = 0;
        int rangeResets = 0;
        for (int attempt = 0; attempt < 8; attempt++) {
            ManifestFetcher.enforceScheme(currentUrl, allowHttp);
            HttpURLConnection conn = (HttpURLConnection) new URL(currentUrl).openConnection();
            conn.setInstanceFollowRedirects(false);
            conn.setConnectTimeout(20000);
            conn.setReadTimeout(30000);
            conn.setRequestProperty("User-Agent", "YuROMUpdater/1.0");
            if (existing > 0) {
                conn.setRequestProperty("Range", "bytes=" + existing + "-");
                if (savedIfRange != null && !savedIfRange.isEmpty()) {
                    conn.setRequestProperty("If-Range", savedIfRange);
                }
            }
            try {
                int code = conn.getResponseCode();
                if (code == 301 || code == 302 || code == 303 || code == 307 || code == 308) {
                    if (++redirects > 5) throw new IOException("Too many redirects downloading " + rf.name);
                    String loc = conn.getHeaderField("Location");
                    if (loc == null || loc.trim().isEmpty()) throw new IOException("Empty redirect Location");
                    currentUrl = new URL(new URL(currentUrl), loc).toString();
                    continue;
                }
                if (code == 416) {
                    if (partFile.length() == rf.bytes) return true;
                    if (++rangeResets > 1) throw new IOException("Repeated HTTP 416 for " + rf.name);
                    partFile.delete();
                    etagFile.delete();
                    existing = 0L;
                    savedIfRange = null;
                    continue;
                }

                boolean append;
                if (existing > 0 && code == 206) {
                    String cr = conn.getHeaderField("Content-Range");
                    if (RangeUtil.isValidPartialContentRange(cr, existing, rf.bytes)) {
                        append = true;
                    } else {
                        if (++rangeResets > 1) {
                            throw new IOException("Invalid HTTP 206 Content-Range for " + rf.name + ": " + cr);
                        }
                        partFile.delete();
                        etagFile.delete();
                        existing = 0L;
                        savedIfRange = null;
                        continue;
                    }
                } else if (code == 200) {
                    existing = 0L;
                    append = false;
                } else {
                    throw new IOException("HTTP " + code + " downloading " + rf.name);
                }

                String etag = conn.getHeaderField("ETag");
                if (etag == null || etag.trim().isEmpty()) {
                    etag = conn.getHeaderField("Last-Modified");
                }
                if (etag != null && !etag.trim().isEmpty()) {
                    writeSmallText(etagFile, etag.trim());
                }

                try (InputStream in = conn.getInputStream();
                     RandomAccessFile raf = new RandomAccessFile(partFile, "rw")) {
                    if (append) {
                        raf.seek(existing);
                    } else {
                        raf.setLength(0L);
                    }
                    byte[] buf = new byte[64 * 1024];
                    long fileDone = existing;
                    long lastTickMs = System.currentTimeMillis();
                    long bytesSinceTick = 0L;
                    int n;
                    while ((n = in.read(buf)) != -1) {
                        if (cancelRequested || pauseRequested) {
                            return false;
                        }
                        raf.write(buf, 0, n);
                        fileDone += n;
                        bytesSinceTick += n;

                        long now = System.currentTimeMillis();
                        long dt = now - lastTickMs;
                        if (dt >= 400) {
                            long speed = (bytesSinceTick * 1000L) / Math.max(1L, dt);
                            long overallDone = completedPrevious + fileDone;
                            long remaining = Math.max(0L, totalAll - overallDone);
                            long eta = speed > 0 ? (remaining / speed) : -1L;
                            publishState(new DownloadState(
                                    Status.DOWNLOADING, release.id, release.displayTitle(),
                                    fileNumber, totalFiles, rf.name,
                                    overallDone, totalAll, speed, eta, "", null));
                            int permille = totalAll > 0 ? (int) ((overallDone * 1000L) / totalAll) : 0;
                            String detail = FormatUtil.formatBytes(overallDone) + " / " + FormatUtil.formatBytes(totalAll)
                                    + " · " + FormatUtil.formatSpeed(speed);
                            updateNotification(release.displayTitle(), detail, permille, false);
                            lastTickMs = now;
                            bytesSinceTick = 0L;
                        }
                    }
                    raf.getFD().sync();
                }
                return true;
            } finally {
                conn.disconnect();
            }
        }
        throw new IOException("Too many redirects downloading " + rf.name);
    }

    private void publishError(OtaManifest.Release release, String msg) {
        publishState(new DownloadState(Status.ERROR, release.id, release.displayTitle(),
                0, release.files.size(), "", 0L, release.totalBytes(), 0L, -1L, msg, null));
    }

    private void publishState(DownloadState state) {
        currentState = state;
        for (Listener l : LISTENERS) {
            l.onDownloadStateChanged(state);
        }
    }

    private void updateNotification(String title, String text, int permille, boolean indeterminate) {
        NotificationManager nm = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
        if (nm != null) {
            nm.notify(NOTIF_ID_DOWNLOAD, buildNotification(title, text, permille, indeterminate));
        }
    }

    private Notification buildNotification(String title, String text, int permille, boolean indeterminate) {
        Intent openIntent = new Intent(this, MainActivity.class);
        PendingIntent pi = PendingIntent.getActivity(this, 0, openIntent, PendingIntent.FLAG_IMMUTABLE);
        return new Notification.Builder(this, CHANNEL_DOWNLOADS)
                .setSmallIcon(R.drawable.ic_notification)
                .setContentTitle(title)
                .setContentText(text)
                .setContentIntent(pi)
                .setOngoing(true)
                .setProgress(1000, Math.max(0, Math.min(1000, permille)), indeterminate)
                .build();
    }

    private void notifyCompleted(String releaseTitle) {
        NotificationManager nm = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
        if (nm == null) return;
        Intent openIntent = new Intent(this, MainActivity.class);
        PendingIntent pi = PendingIntent.getActivity(this, 1, openIntent, PendingIntent.FLAG_IMMUTABLE);
        Notification notif = new Notification.Builder(this, CHANNEL_ALERTS)
                .setSmallIcon(R.drawable.ic_notification)
                .setContentTitle(getString(R.string.notif_download_complete_title))
                .setContentText(releaseTitle + " — " + getString(R.string.notif_download_complete_text))
                .setContentIntent(pi)
                .setAutoCancel(true)
                .build();
        nm.notify(1002, notif);
    }

    private static void cleanupReleaseDir(File dir) {
        FormatUtil.deleteRecursively(dir);
    }

    private static String readSmallText(File file) {
        if (!file.isFile()) return null;
        try (InputStream in = new java.io.FileInputStream(file)) {
            byte[] buf = new byte[512];
            int n = in.read(buf);
            return n > 0 ? new String(buf, 0, n, java.nio.charset.StandardCharsets.UTF_8).trim() : null;
        } catch (IOException ignored) {
            return null;
        }
    }

    private static void writeSmallText(File file, String value) {
        try (FileOutputStream fos = new FileOutputStream(file)) {
            fos.write(value.getBytes(java.nio.charset.StandardCharsets.UTF_8));
        } catch (IOException ignored) {}
    }

    @Override
    public void onDestroy() {
        executor.shutdownNow();
        super.onDestroy();
    }
}
