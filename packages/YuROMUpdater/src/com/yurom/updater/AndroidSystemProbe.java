// SPDX-License-Identifier: GPL-3.0-or-later
package com.yurom.updater;

import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.os.BatteryManager;
import android.os.Build;
import android.os.StatFs;
import android.os.storage.StorageManager;
import android.os.storage.StorageVolume;
import com.yurom.updater.core.DeviceIdentity;
import com.yurom.updater.core.OtaManifest;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.InputStream;
import java.lang.reflect.Method;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;

/** Android runtime probe for SystemProperties, storage volumes, battery, Wi-Fi, and root. */
public final class AndroidSystemProbe implements DeviceIdentity.SystemProbe, OtaManifest.AppliedCheckEvaluator {
    private final Context context;

    public static final class RemovableVolume {
        public final String label;
        public final String androidRootPath;
        public final String twrpRootPath;
        public final boolean usbOtg;
        public final long freeBytes;

        public RemovableVolume(String label, String androidRootPath, String twrpRootPath, boolean usbOtg, long freeBytes) {
            this.label = label;
            this.androidRootPath = androidRootPath;
            this.twrpRootPath = twrpRootPath;
            this.usbOtg = usbOtg;
            this.freeBytes = freeBytes;
        }
    }

    public AndroidSystemProbe(Context context) {
        this.context = context.getApplicationContext();
    }

    @Override
    public String getProp(String key) {
        try {
            Class<?> sp = Class.forName("android.os.SystemProperties");
            Method get = sp.getMethod("get", String.class, String.class);
            Object val = get.invoke(null, key, "");
            return val == null ? "" : val.toString();
        } catch (Throwable t) {
            return "";
        }
    }

    @Override
    public String readFileText(String path) {
        try (InputStream in = new FileInputStream(new File(path))) {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] buf = new byte[4096];
            int n;
            while ((n = in.read(buf)) != -1) {
                out.write(buf, 0, n);
                if (out.size() > 256 * 1024) break;
            }
            return new String(out.toByteArray(), StandardCharsets.UTF_8);
        } catch (Throwable t) {
            return null;
        }
    }

    @Override
    public String sha256File(String path) {
        try {
            File f = new File(path);
            if (!f.isFile() || !f.canRead()) return null;
            return FormatUtil.sha256(f);
        } catch (Throwable t) {
            return null;
        }
    }

    @Override
    public String buildModelFallback() {
        return Build.MODEL == null ? "" : Build.MODEL;
    }

    public long availableBytes(String path) {
        try {
            File f = new File(path);
            if (!f.exists()) return -1L;
            StatFs stat = new StatFs(f.getAbsolutePath());
            return stat.getAvailableBytes();
        } catch (Throwable t) {
            return -1L;
        }
    }

    public long cacheFreeBytes() {
        long b = availableBytes("/cache");
        if (b < 0) b = availableBytes("/cache/recovery");
        return b;
    }

    public List<RemovableVolume> detectRemovableVolumes() {
        List<RemovableVolume> out = new ArrayList<>();
        try {
            StorageManager sm = (StorageManager) context.getSystemService(Context.STORAGE_SERVICE);
            if (sm == null) return out;
            List<StorageVolume> volumes = sm.getStorageVolumes();
            for (StorageVolume vol : volumes) {
                if (vol.isPrimary() || !vol.isRemovable()) continue;
                File dir = vol.getDirectory();
                if (dir == null || !dir.exists()) continue;
                String desc = vol.getDescription(context);
                if (desc == null) desc = dir.getName();
                String lower = (desc + " " + dir.getAbsolutePath()).toLowerCase(Locale.ROOT);
                boolean usb = lower.contains("usb") || lower.contains("otg") || lower.contains("mass");
                String twrpRoot = usb ? "/usb-otg" : "/external_sd";
                long free = availableBytes(dir.getAbsolutePath());
                out.add(new RemovableVolume(desc, dir.getAbsolutePath(), twrpRoot, usb, free));
            }
        } catch (Throwable ignored) {}
        return out;
    }

    public int batteryPercent() {
        try {
            Intent status = context.registerReceiver(null, new IntentFilter(Intent.ACTION_BATTERY_CHANGED));
            if (status == null) return 100;
            int level = status.getIntExtra(BatteryManager.EXTRA_LEVEL, -1);
            int scale = status.getIntExtra(BatteryManager.EXTRA_SCALE, -1);
            if (level >= 0 && scale > 0) {
                return (int) Math.round((level * 100.0) / scale);
            }
        } catch (Throwable ignored) {}
        return 100;
    }

    public boolean isCharging() {
        try {
            Intent status = context.registerReceiver(null, new IntentFilter(Intent.ACTION_BATTERY_CHANGED));
            if (status == null) return false;
            return status.getIntExtra(BatteryManager.EXTRA_PLUGGED, 0) != 0;
        } catch (Throwable ignored) {
            return false;
        }
    }

    public boolean isOnWifi() {
        try {
            ConnectivityManager cm = (ConnectivityManager) context.getSystemService(Context.CONNECTIVITY_SERVICE);
            if (cm == null) return false;
            Network active = cm.getActiveNetwork();
            if (active == null) return false;
            NetworkCapabilities caps = cm.getNetworkCapabilities(active);
            return caps != null && (caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)
                    || caps.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET));
        } catch (Throwable t) {
            return false;
        }
    }

    public boolean isRootedDeviceHint() {
        String[] suPaths = new String[] {
            "/system/bin/su", "/system/xbin/su", "/sbin/su",
            "/data/adb/ksu/bin/su", "/data/adb/magisk/magisk"
        };
        for (String p : suPaths) {
            if (new File(p).exists()) return true;
        }
        return InstallExecutor.probeSuAvailable();
    }
}
