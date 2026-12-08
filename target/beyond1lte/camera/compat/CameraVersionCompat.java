// SPDX-License-Identifier: GPL-3.0-or-later
package com.artisanrom.compat;

/** Preserve the signed Camera 16 application's last supported version enum. */
public final class CameraVersionCompat {
    private CameraVersionCompat() {}

    public static int getInt(String packageName, String key, int original) {
        return original == 90000 && "ro.build.version.oneui".equals(key)
                && "com.sec.android.app.camera".equals(packageName) ? 80000 : original;
    }
}
