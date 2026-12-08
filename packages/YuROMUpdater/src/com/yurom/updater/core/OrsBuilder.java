// SPDX-License-Identifier: GPL-3.0-or-later
package com.yurom.updater.core;

import java.util.ArrayList;
import java.util.Collections;
import java.util.List;

/**
 * Generates FBE-safe TWRP 3.7.0_9-1 OpenRecoveryScript (/cache/recovery/openrecoveryscript)
 * and /cache/recovery/command.
 */
public final class OrsBuilder {
    public static final String ORS_FILE_PATH = "/cache/recovery/openrecoveryscript";
    public static final String RECOVERY_COMMAND_PATH = "/cache/recovery/command";

    public static final String NUKER_KILL_SWITCH =
            "cmd stop nuker; pkill -f nuker.sh 2>/dev/null; umount /vendor 2>/dev/null; umount /system_root 2>/dev/null; true";

    public static final String RECOVERY_COMMAND_CONTENT =
            "boot-recovery\n--openrecoveryscript=/cache/recovery/openrecoveryscript\n";

    private static final String[] FORBIDDEN_FBE_PREFIXES = new String[] {
            "/sdcard",
            "/storage/emulated",
            "/storage/self",
            "/data/media",
            "/data/ota_package",
            "/data/app",
            "/data/user",
            "/data/user_de",
            "/data/data",
            "/mnt/runtime",
            "/mnt/user",
            "/mnt/pass_through"
    };

    private static final String[] ALLOWED_TWRP_PREFIXES = new String[] {
            "/cache/yurom_ota/",
            "/cache/recovery/yurom_ota/",
            "/external_sd/",
            "/usb-otg/",
            "/data/yurom_ota/"
    };

    public enum StagingVolume {
        CACHE("/cache/yurom_ota", null),
        CACHE_RECOVERY("/cache/recovery/yurom_ota", null),
        EXTERNAL_SD("/external_sd", "/external_sd"),
        USB_OTG("/usb-otg", "/usb-otg"),
        DATA_UNENCRYPTED("/data/yurom_ota", "/data");

        public final String twrpRoot;
        public final String mountPoint;

        StagingVolume(String twrpRoot, String mountPoint) {
            this.twrpRoot = twrpRoot;
            this.mountPoint = mountPoint;
        }
    }

    public static final class OrsPlan {
        public final List<String> lines;
        public final String openRecoveryScript;
        public final String recoveryCommand;
        public final String stagedInstallerPath;
        public final StagingVolume volume;
        public final boolean fullRom;

        public OrsPlan(
                List<String> lines,
                String stagedInstallerPath,
                StagingVolume volume,
                boolean fullRom) {
            this.lines = Collections.unmodifiableList(lines);
            StringBuilder sb = new StringBuilder();
            for (String line : lines) {
                sb.append(line).append('\n');
            }
            this.openRecoveryScript = sb.toString();
            this.recoveryCommand = RECOVERY_COMMAND_CONTENT;
            this.stagedInstallerPath = stagedInstallerPath;
            this.volume = volume;
            this.fullRom = fullRom;
        }
    }

    private OrsBuilder() {}

    public static boolean isForbiddenFbePath(String path) {
        if (path == null) return true;
        String p = collapseSlashes(path.trim());
        for (String prefix : FORBIDDEN_FBE_PREFIXES) {
            if (p.equals(prefix) || p.startsWith(prefix + "/")) {
                return true;
            }
        }
        return false;
    }

    public static String validateTwrpInstallPath(String rawPath) {
        if (rawPath == null || rawPath.trim().isEmpty()) {
            throw new IllegalArgumentException("Staged ZIP path must not be empty");
        }
        String path = collapseSlashes(rawPath.trim());
        if (!path.startsWith("/")) {
            throw new IllegalArgumentException("Staged ZIP path must be absolute: " + path);
        }
        for (int i = 0; i < path.length(); i++) {
            char c = path.charAt(i);
            boolean safe = (c >= 'A' && c <= 'Z')
                    || (c >= 'a' && c <= 'z')
                    || (c >= '0' && c <= '9')
                    || c == '/' || c == '.' || c == '_' || c == '-' || c == '+';
            if (c <= 0x20 || c >= 0x7f || !safe) {
                throw new IllegalArgumentException("Illegal character in staged path: " + path);
            }
        }
        for (String seg : path.split("/")) {
            if ("..".equals(seg) || ".".equals(seg)) {
                throw new IllegalArgumentException("Path traversal not allowed: " + path);
            }
        }
        if (isForbiddenFbePath(path)) {
            throw new IllegalArgumentException(
                    "FBE-encrypted path is unreadable in TWRP 3.7.0_9-1: " + path);
        }
        boolean allowed = false;
        for (String root : ALLOWED_TWRP_PREFIXES) {
            if (path.startsWith(root) && path.length() > root.length()) {
                allowed = true;
                break;
            }
        }
        if (!allowed) {
            throw new IllegalArgumentException(
                    "Path is outside allowed TWRP unencrypted staging roots: " + path);
        }
        if (!path.toLowerCase(java.util.Locale.ROOT).endsWith(".zip")) {
            throw new IllegalArgumentException("Staged installer must be a .zip file: " + path);
        }
        return path;
    }

    public static StagingVolume detectVolumeFromTwrpPath(String twrpPath) {
        String p = validateTwrpInstallPath(twrpPath);
        if (p.startsWith("/cache/recovery/yurom_ota/")) return StagingVolume.CACHE_RECOVERY;
        if (p.startsWith("/cache/yurom_ota/")) return StagingVolume.CACHE;
        if (p.startsWith("/external_sd/")) return StagingVolume.EXTERNAL_SD;
        if (p.startsWith("/usb-otg/")) return StagingVolume.USB_OTG;
        if (p.startsWith("/data/yurom_ota/")) return StagingVolume.DATA_UNENCRYPTED;
        throw new IllegalArgumentException("Unsupported staging volume for path: " + p);
    }

    public static String mapAndroidRemovablePathToTwrp(String androidPath, boolean isUsbOtg) {
        if (androidPath == null || androidPath.trim().isEmpty()) {
            throw new IllegalArgumentException("Empty storage path");
        }
        String p = collapseSlashes(androidPath.trim());
        if (isForbiddenFbePath(p)) {
            throw new IllegalArgumentException("Internal FBE path cannot be mapped to TWRP: " + p);
        }
        if (p.startsWith("/external_sd/") || p.startsWith("/usb-otg/")
                || p.startsWith("/cache/yurom_ota/") || p.startsWith("/cache/recovery/yurom_ota/")
                || p.startsWith("/data/yurom_ota/")) {
            return validateTwrpInstallPath(p);
        }
        if (p.startsWith("/storage/")) {
            String rest = p.substring("/storage/".length());
            int slash = rest.indexOf('/');
            if (slash <= 0 || slash == rest.length() - 1) {
                throw new IllegalArgumentException("Invalid removable storage path: " + p);
            }
            String volId = rest.substring(0, slash);
            if ("emulated".equals(volId) || "self".equals(volId)) {
                throw new IllegalArgumentException("Internal FBE storage rejected: " + p);
            }
            String rel = rest.substring(slash + 1);
            String mapped = (isUsbOtg ? "/usb-otg/" : "/external_sd/") + rel;
            return validateTwrpInstallPath(mapped);
        }
        throw new IllegalArgumentException("Cannot map path to TWRP volume: " + p);
    }

    public static OrsPlan buildForRelease(OtaManifest.Release release, String stagedInstallerPath) {
        if (release == null) {
            throw new IllegalArgumentException("Release must not be null");
        }
        StagingVolume volume = detectVolumeFromTwrpPath(stagedInstallerPath);
        if (release.isFullRom() && (volume == StagingVolume.CACHE || volume == StagingVolume.CACHE_RECOVERY)) {
            throw new IllegalArgumentException("Full ROM (~5 GiB) cannot be staged in 600 MiB /cache");
        }
        return build(stagedInstallerPath, volume, release.isFullRom(), true);
    }

    public static OrsPlan buildForLocalZip(String stagedZipPath, boolean isFullRom, boolean cleanupTempDirs) {
        StagingVolume volume = detectVolumeFromTwrpPath(stagedZipPath);
        return build(stagedZipPath, volume, isFullRom, cleanupTempDirs);
    }

    public static OrsPlan build(
            String stagedInstallerPath,
            StagingVolume volume,
            boolean isFullRom,
            boolean cleanupTempDirs) {
        String safePath = validateTwrpInstallPath(stagedInstallerPath);
        if (volume == null) {
            volume = detectVolumeFromTwrpPath(safePath);
        }
        if (!safePath.startsWith(volume.twrpRoot + "/")) {
            throw new IllegalArgumentException(
                    "Path " + safePath + " does not match volume " + volume + " (" + volume.twrpRoot + ")");
        }

        List<String> lines = new ArrayList<>();
        // Line 1: Mandatory kill-switch against official TWRP 3.7.0_9-1 sbin/nuker.sh
        lines.add(NUKER_KILL_SWITCH);

        if (volume == StagingVolume.EXTERNAL_SD) {
            lines.add("mount /external_sd");
        } else if (volume == StagingVolume.USB_OTG) {
            lines.add("mount /usb-otg");
        }

        if (isFullRom || volume == StagingVolume.DATA_UNENCRYPTED) {
            // Required so update-binary confirms ext4 /data and chooses INSTALL_MODE=upgrade
            lines.add("mount /data");
        }

        lines.add("install " + safePath);

        if (cleanupTempDirs) {
            if (isFullRom || volume == StagingVolume.DATA_UNENCRYPTED) {
                lines.add("cmd rm -rf /cache/yurom_ota /cache/recovery/yurom_ota /data/yurom_ota");
            } else {
                lines.add("cmd rm -rf /cache/yurom_ota /cache/recovery/yurom_ota");
            }
        }

        lines.add("reboot system");
        return new OrsPlan(lines, safePath, volume, isFullRom);
    }

    private static String collapseSlashes(String s) {
        StringBuilder sb = new StringBuilder(s.length());
        boolean prevSlash = false;
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (c == '/') {
                if (!prevSlash) sb.append(c);
                prevSlash = true;
            } else {
                sb.append(c);
                prevSlash = false;
            }
        }
        return sb.toString();
    }
}
