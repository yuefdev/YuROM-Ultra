// SPDX-License-Identifier: GPL-3.0-or-later
package com.yurom.updater;

import android.content.Context;
import android.content.pm.PackageManager;
import android.os.PowerManager;
import com.yurom.updater.core.OtaManifest;
import com.yurom.updater.core.OrsBuilder;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.util.List;

/**
 * 4-tier YuROM TWRP staging & recovery reboot executor:
 *   Tier 1: Rootless system priv-app (/cache/recovery/yurom_ota + PowerManager.reboot("recovery"))
 *   Tier 2: KernelSU / Magisk su (/cache/yurom_ota, /external_sd, or unencrypted /data/yurom_ota
 *           via direct byte-copy verified EXT4_ENCRYPT_FL == 0 + su reboot recovery)
 *   Tier 4: Manual TWRP fallback (SAF export to microSD / USB-OTG with explicit FBE warning)
 */
public final class InstallExecutor {
    private static final long CACHE_HEADROOM_BYTES = 40L * 1024L * 1024L;

    public enum CapabilityMode {
        PRIV_APP_ROOTLESS,
        ROOT_SU,
        MANUAL_TWRP
    }

    public static final class StagingTarget {
        public final OrsBuilder.StagingVolume volume;
        public final String androidDirPath;
        public final String twrpDirPath;
        public final long freeBytes;
        public final boolean requiresRootCopy;

        public StagingTarget(
                OrsBuilder.StagingVolume volume,
                String androidDirPath,
                String twrpDirPath,
                long freeBytes,
                boolean requiresRootCopy) {
            this.volume = volume;
            this.androidDirPath = androidDirPath;
            this.twrpDirPath = twrpDirPath;
            this.freeBytes = freeBytes;
            this.requiresRootCopy = requiresRootCopy;
        }
    }

    public interface StageCallback {
        void onStageProgress(String message);
    }

    private InstallExecutor() {}

    public static CapabilityMode detectCapability(Context context) {
        if (hasPrivAppCacheAndReboot(context)) {
            return CapabilityMode.PRIV_APP_ROOTLESS;
        }
        if (probeSuAvailable()) {
            return CapabilityMode.ROOT_SU;
        }
        return CapabilityMode.MANUAL_TWRP;
    }

    public static boolean hasPrivAppCacheAndReboot(Context context) {
        try {
            if (context.checkSelfPermission("android.permission.REBOOT") != PackageManager.PERMISSION_GRANTED) {
                return false;
            }
            File cacheRec = new File("/cache/recovery");
            if (!cacheRec.isDirectory()) return false;
            File probe = new File(cacheRec, ".yurom_probe_" + ProcessHandleSafe.pid());
            try (FileOutputStream fos = new FileOutputStream(probe)) {
                fos.write('1');
                fos.getFD().sync();
            }
            probe.delete();
            return true;
        } catch (Throwable t) {
            return false;
        }
    }

    public static boolean probeSuAvailable() {
        try {
            ProcessResult r = execSu("id");
            return r.exitCode == 0 && r.output.contains("uid=0");
        } catch (Throwable t) {
            return false;
        }
    }

    public static StagingTarget chooseStagingTarget(
            Context context,
            CapabilityMode mode,
            String stagingPref,
            String releaseId,
            boolean isFullRom,
            long totalBytes) {
        AndroidSystemProbe probe = new AndroidSystemProbe(context);
        String safeId = sanitizeDirToken(releaseId);
        List<AndroidSystemProbe.RemovableVolume> removables = probe.detectRemovableVolumes();

        if (!isFullRom && totalBytes <= OtaManifest.MAX_CACHE_HOTFIX_BYTES) {
            long cacheFree = probe.cacheFreeBytes();
            boolean prefAllowsCache = Prefs.STAGING_AUTO.equals(stagingPref) || Prefs.STAGING_CACHE.equals(stagingPref);
            if (prefAllowsCache && (cacheFree < 0 || cacheFree >= totalBytes + CACHE_HEADROOM_BYTES)) {
                if (mode == CapabilityMode.PRIV_APP_ROOTLESS) {
                    return new StagingTarget(
                            OrsBuilder.StagingVolume.CACHE_RECOVERY,
                            "/cache/recovery/yurom_ota/" + safeId,
                            "/cache/recovery/yurom_ota/" + safeId,
                            cacheFree,
                            false);
                } else if (mode == CapabilityMode.ROOT_SU) {
                    return new StagingTarget(
                            OrsBuilder.StagingVolume.CACHE,
                            "/cache/yurom_ota/" + safeId,
                            "/cache/yurom_ota/" + safeId,
                            cacheFree,
                            true);
                }
            }
        }

        // Removable SD / USB-OTG (safe for full ~5 GiB ROMs and hotfixes)
        boolean preferExternal = Prefs.STAGING_EXTERNAL.equals(stagingPref)
                || (Prefs.STAGING_AUTO.equals(stagingPref) && !removables.isEmpty());
        if (preferExternal && !removables.isEmpty()) {
            AndroidSystemProbe.RemovableVolume best = null;
            for (AndroidSystemProbe.RemovableVolume v : removables) {
                if (best == null || v.freeBytes > best.freeBytes) best = v;
            }
            if (best != null && (best.freeBytes < 0 || best.freeBytes >= totalBytes + CACHE_HEADROOM_BYTES)) {
                OrsBuilder.StagingVolume vol = best.usbOtg
                        ? OrsBuilder.StagingVolume.USB_OTG
                        : OrsBuilder.StagingVolume.EXTERNAL_SD;
                return new StagingTarget(
                        vol,
                        best.androidRootPath + "/YuROM_OTA/" + safeId,
                        best.twrpRootPath + "/YuROM_OTA/" + safeId,
                        best.freeBytes,
                        mode == CapabilityMode.ROOT_SU);
            }
        }

        // Unencrypted /data/yurom_ota (R37 r7+ init.rc encryption=None or su direct byte-copy)
        long dataFree = probe.availableBytes("/data");
        if (mode == CapabilityMode.PRIV_APP_ROOTLESS && canWriteDir(new File("/data/yurom_ota"))) {
            return new StagingTarget(
                    OrsBuilder.StagingVolume.DATA_UNENCRYPTED,
                    "/data/yurom_ota/" + safeId,
                    "/data/yurom_ota/" + safeId,
                    dataFree,
                    false);
        }
        if (mode == CapabilityMode.ROOT_SU) {
            return new StagingTarget(
                    OrsBuilder.StagingVolume.DATA_UNENCRYPTED,
                    "/data/yurom_ota/" + safeId,
                    "/data/yurom_ota/" + safeId,
                    dataFree,
                    true);
        }

        // Fallback for Manual TWRP if removable exists
        if (!removables.isEmpty()) {
            AndroidSystemProbe.RemovableVolume v = removables.get(0);
            OrsBuilder.StagingVolume vol = v.usbOtg
                    ? OrsBuilder.StagingVolume.USB_OTG
                    : OrsBuilder.StagingVolume.EXTERNAL_SD;
            return new StagingTarget(
                    vol,
                    v.androidRootPath + "/YuROM_OTA/" + safeId,
                    v.twrpRootPath + "/YuROM_OTA/" + safeId,
                    v.freeBytes,
                    false);
        }
        return null;
    }

    /**
     * Stages verified files into FBE-safe target, verifies unencrypted inode on /data/yurom_ota,
     * writes /cache/recovery/openrecoveryscript + /cache/recovery/command, and reboots into TWRP.
     */
    public static void stageAndRebootToTwrp(
            Context context,
            CapabilityMode mode,
            StagingTarget target,
            OrsBuilder.OrsPlan plan,
            List<File> verifiedFiles,
            List<String> expectedSha256s,
            StageCallback cb) throws IOException {
        if (mode == CapabilityMode.MANUAL_TWRP) {
            throw new IOException("Automatic TWRP staging requires System (Rootless) or Root mode");
        }
        if (target == null || plan == null) {
            throw new IOException("No valid FBE-safe staging target available");
        }
        // Always re-verify FBE safety right before touching recovery files
        OrsBuilder.validateTwrpInstallPath(plan.stagedInstallerPath);

        if (mode == CapabilityMode.PRIV_APP_ROOTLESS) {
            stagePrivAppAndReboot(context, target, plan, verifiedFiles, expectedSha256s, cb);
        } else {
            stageRootSuAndReboot(target, plan, verifiedFiles, expectedSha256s, cb);
        }
    }

    private static void stagePrivAppAndReboot(
            Context context,
            StagingTarget target,
            OrsBuilder.OrsPlan plan,
            List<File> verifiedFiles,
            List<String> expectedSha256s,
            StageCallback cb) throws IOException {
        File dstDir = new File(target.androidDirPath);
        if (!dstDir.exists() && !dstDir.mkdirs()) {
            throw new IOException("Failed to create staging directory: " + dstDir);
        }
        if (target.volume == OrsBuilder.StagingVolume.DATA_UNENCRYPTED) {
            verifyUnencryptedFile("/data/yurom_ota", false);
            verifyUnencryptedFile(dstDir.getAbsolutePath(), false);
        }
        for (int i = 0; i < verifiedFiles.size(); i++) {
            File src = verifiedFiles.get(i);
            File dst = new File(dstDir, src.getName());
            if (cb != null) cb.onStageProgress("Copying " + src.getName() + " (" + (i + 1) + "/" + verifiedFiles.size() + ")");
            // Direct byte stream copy (NEVER rename from FBE /sdcard!)
            directByteCopy(src, dst);
            dst.setReadable(true, false);
            if (expectedSha256s != null && i < expectedSha256s.size()) {
                String expected = expectedSha256s.get(i);
                if (expected != null && !expected.isEmpty()) {
                    String actual = FormatUtil.sha256(dst);
                    if (!expected.equalsIgnoreCase(actual)) {
                        dst.delete();
                        throw new IOException("Staged SHA-256 mismatch for " + dst.getName());
                    }
                }
            }
            if (target.volume == OrsBuilder.StagingVolume.DATA_UNENCRYPTED) {
                verifyUnencryptedFile(dst.getAbsolutePath(), false);
            }
        }
        if (cb != null) cb.onStageProgress("Writing OpenRecoveryScript...");
        writeFileFsync(new File(OrsBuilder.ORS_FILE_PATH), plan.openRecoveryScript);
        writeFileFsync(new File(OrsBuilder.RECOVERY_COMMAND_PATH), plan.recoveryCommand);

        if (cb != null) cb.onStageProgress("Rebooting into TWRP...");
        PowerManager pm = (PowerManager) context.getSystemService(Context.POWER_SERVICE);
        if (pm == null) {
            throw new IOException("PowerManager unavailable");
        }
        pm.reboot("recovery");
    }

    private static void stageRootSuAndReboot(
            StagingTarget target,
            OrsBuilder.OrsPlan plan,
            List<File> verifiedFiles,
            List<String> expectedSha256s,
            StageCallback cb) throws IOException {
        String dstDir = target.androidDirPath;
        assertSafeShellArg(dstDir);
        execSuChecked("mkdir -p " + shQuote(dstDir) + " && chmod 0770 " + shQuote(dstDir));

        if (target.volume == OrsBuilder.StagingVolume.DATA_UNENCRYPTED) {
            verifyUnencryptedFile("/data/yurom_ota", true);
            verifyUnencryptedFile(dstDir, true);
        }

        for (int i = 0; i < verifiedFiles.size(); i++) {
            File src = verifiedFiles.get(i);
            String srcPath = src.getAbsolutePath();
            String dstPath = dstDir + "/" + src.getName();
            assertSafeShellArg(srcPath);
            assertSafeShellArg(dstPath);
            if (cb != null) cb.onStageProgress("Staging " + src.getName() + " (" + (i + 1) + "/" + verifiedFiles.size() + ")");
            // Direct byte-stream copy via cat > dst (NEVER mv/rename from FBE!)
            execSuChecked("cat " + shQuote(srcPath) + " > " + shQuote(dstPath) + " && chmod 0644 " + shQuote(dstPath));
            if (target.volume == OrsBuilder.StagingVolume.DATA_UNENCRYPTED) {
                verifyUnencryptedFile(dstPath, true);
            }
            if (expectedSha256s != null && i < expectedSha256s.size()) {
                String expected = expectedSha256s.get(i);
                if (expected != null && !expected.isEmpty()) {
                    ProcessResult shaRes = execSu("sha256sum " + shQuote(dstPath));
                    if (shaRes.exitCode != 0 || !shaRes.output.toLowerCase(java.util.Locale.ROOT).startsWith(expected.toLowerCase(java.util.Locale.ROOT))) {
                        execSu("rm -f " + shQuote(dstPath));
                        throw new IOException("Staged SHA-256 verification failed for " + src.getName());
                    }
                }
            }
        }

        if (cb != null) cb.onStageProgress("Writing OpenRecoveryScript...");
        writeRootFile(OrsBuilder.ORS_FILE_PATH, plan.openRecoveryScript);
        writeRootFile(OrsBuilder.RECOVERY_COMMAND_PATH, plan.recoveryCommand);
        execSuChecked("sync");

        if (cb != null) cb.onStageProgress("Rebooting into TWRP...");
        ProcessResult rebootRes = execSu("reboot recovery");
        if (rebootRes.exitCode != 0) {
            ProcessResult propRes = execSu("setprop sys.powerctl reboot,recovery");
            if (propRes.exitCode != 0) {
                throw new IOException("Recovery reboot failed: " + rebootRes.output + " / " + propRes.output);
            }
        }
    }

    /**
     * Verifies EXT4_ENCRYPT_FL == 0 (no 'E' attribute in lsattr) before trusting any path
     * under /data/yurom_ota to be readable in TWRP 3.7.0_9-1.
     */
    public static void verifyUnencryptedFile(String path, boolean useRoot) throws IOException {
        assertSafeShellArg(path);
        ProcessResult res;
        if (useRoot) {
            res = execSu("lsattr -d " + shQuote(path));
        } else {
            res = execDirect("lsattr", "-d", path);
        }
        if (res.exitCode != 0) {
            throw new IOException("Cannot verify EXT4_ENCRYPT_FL via lsattr on " + path + ": " + res.output);
        }
        String firstLine = res.output.trim().split("\\r?\\n")[0].trim();
        int space = firstLine.indexOf(' ');
        String flags = space > 0 ? firstLine.substring(0, space) : firstLine;
        if (flags.indexOf('E') >= 0) {
            throw new IOException("ABORTED: " + path + " has EXT4_ENCRYPT_FL ('E') set — unreadable in TWRP 3.7.0_9-1!");
        }
    }

    private static void writeRootFile(String targetPath, String content) throws IOException {
        assertSafeShellArg(targetPath);
        String tmpPath = targetPath + ".tmp";
        ProcessBuilder pb = new ProcessBuilder("su", "-c",
                "mkdir -p /cache/recovery && cat > " + shQuote(tmpPath)
                        + " && chmod 0644 " + shQuote(tmpPath)
                        + " && mv " + shQuote(tmpPath) + " " + shQuote(targetPath));
        pb.redirectErrorStream(true);
        Process p = pb.start();
        try {
            p.getOutputStream().write(content.getBytes(StandardCharsets.UTF_8));
            p.getOutputStream().flush();
            p.getOutputStream().close();
            String out = readAll(p.getInputStream());
            int rc = p.waitFor();
            if (rc != 0) {
                throw new IOException("Failed writing " + targetPath + " (rc=" + rc + "): " + out);
            }
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new IOException("Interrupted writing " + targetPath, e);
        }
    }

    private static void writeFileFsync(File target, String content) throws IOException {
        File parent = target.getParentFile();
        if (parent != null && !parent.exists()) parent.mkdirs();
        File tmp = new File(target.getAbsolutePath() + ".tmp");
        try (FileOutputStream fos = new FileOutputStream(tmp)) {
            fos.write(content.getBytes(StandardCharsets.UTF_8));
            fos.flush();
            fos.getFD().sync();
        }
        tmp.setReadable(true, false);
        if (!tmp.renameTo(target)) {
            tmp.delete();
            throw new IOException("Atomic rename failed for " + target);
        }
    }

    private static void directByteCopy(File src, File dst) throws IOException {
        File tmp = new File(dst.getAbsolutePath() + ".part");
        try (InputStream in = new FileInputStream(src);
             FileOutputStream out = new FileOutputStream(tmp)) {
            byte[] buf = new byte[128 * 1024];
            int n;
            while ((n = in.read(buf)) != -1) {
                out.write(buf, 0, n);
            }
            out.flush();
            out.getFD().sync();
        }
        if (dst.exists()) dst.delete();
        if (!tmp.renameTo(dst)) {
            tmp.delete();
            throw new IOException("Failed to rename staged file " + dst.getName());
        }
    }

    private static boolean canWriteDir(File dir) {
        if (!dir.isDirectory()) return false;
        try {
            File probe = new File(dir, ".yurom_probe_" + ProcessHandleSafe.pid());
            try (FileOutputStream fos = new FileOutputStream(probe)) {
                fos.write('1');
            }
            probe.delete();
            return true;
        } catch (Throwable t) {
            return false;
        }
    }

    private static String sanitizeDirToken(String token) {
        return OtaManifest.safeDirSegment(token);
    }

    private static void assertSafeShellArg(String path) throws IOException {
        if (path == null || path.isEmpty() || path.contains("'") || path.contains("\n") || path.contains("\r") || path.contains("\0")) {
            throw new IOException("Unsafe shell path rejected: " + path);
        }
    }

    private static String shQuote(String s) {
        return "'" + s + "'";
    }

    private static final class ProcessResult {
        final int exitCode;
        final String output;
        ProcessResult(int exitCode, String output) {
            this.exitCode = exitCode;
            this.output = output;
        }
    }

    private static ProcessResult execSu(String cmd) throws IOException {
        return execDirect("su", "-c", cmd);
    }

    private static void execSuChecked(String cmd) throws IOException {
        ProcessResult r = execSu(cmd);
        if (r.exitCode != 0) {
            throw new IOException("su command failed (rc=" + r.exitCode + "): " + r.output);
        }
    }

    private static ProcessResult execDirect(String... argv) throws IOException {
        Process p = new ProcessBuilder(argv).redirectErrorStream(true).start();
        String out = readAll(p.getInputStream());
        try {
            int rc = p.waitFor();
            return new ProcessResult(rc, out);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new IOException("Process interrupted", e);
        }
    }

    private static String readAll(InputStream in) throws IOException {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        byte[] buf = new byte[4096];
        int n;
        while ((n = in.read(buf)) != -1) {
            out.write(buf, 0, n);
            if (out.size() > 256 * 1024) break;
        }
        return new String(out.toByteArray(), StandardCharsets.UTF_8);
    }

    private static final class ProcessHandleSafe {
        static int pid() {
            return android.os.Process.myPid();
        }
    }
}
