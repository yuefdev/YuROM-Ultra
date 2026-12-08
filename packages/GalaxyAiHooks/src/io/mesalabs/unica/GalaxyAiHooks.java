// SPDX-License-Identifier: GPL-3.0-or-later
package io.mesalabs.unica;

import android.app.Application;
import android.content.Context;
import android.os.Build;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.util.Collections;
import java.util.HashSet;
import java.util.Set;

/** Targeted per-process Galaxy S26 (SM-S942B) hooks for Samsung Galaxy AI, Store, and Account apps. */
public final class GalaxyAiHooks {
    private static final String SAMSUNG = "samsung";
    private static final String S26_MODEL = "SM-S942B";
    private static final String S26_DEVICE = "essi";
    private static final String S26_PRODUCT = "m1sxxx";
    private static final String S26_FLAVOR = "m1sxxx-user";
    private static final String S26_FINGERPRINT =
            "samsung/m1sxxx/essi:17/CP2A.260605.016/S942BXXU4ZZH6:user/release-keys";
    private static final String S26_PDA = "S942BXXU4ZZH6";
    private static final String S26_BUILD_ID = "CP2A.260605.016";
    private static final String S26_DISPLAY = "CP2A.260605.016.S942BXXU4ZZH6.XGSI";
    private static final int S26_FIRST_API = 36;
    private static final String S26_FIRST_API_STR = "36";

    private static final Set<String> TARGET_PACKAGES;
    private static final Set<String> EXCLUDED_PROCESSES;
    private static final Set<String> MODEL_KEYS;
    private static final Set<String> DEVICE_KEYS;
    private static final Set<String> PRODUCT_KEYS;
    private static final Set<String> FINGERPRINT_KEYS;

    private static final Set<String> PDA_INCREMENTAL_KEYS;
    private static final Set<String> BUILD_ID_KEYS;

    private static volatile boolean sActive = false;

    static {
        HashSet<String> pkgs = new HashSet<String>();
        Collections.addAll(
                pkgs,
                "com.sec.android.app.samsungapps",
                "com.osp.app.signin",
                "com.samsung.android.scloud",
                "com.samsung.android.scpm",
                "com.samsung.android.scs",
                "com.samsung.android.aicore",
                "com.samsung.android.app.interpreter",
                "com.samsung.android.callassistant",
                "com.samsung.android.smartsuggestions",
                "com.samsung.android.honeyboard",
                "com.sec.android.mimage.photoretouching",
                "com.sec.android.gallery3d",
                "com.samsung.android.app.notes",
                "com.sec.android.app.sbrowser",
                "com.sec.android.app.voicenote",
                "com.samsung.SMT",
                "com.samsung.android.app.smartcapture",
                "com.samsung.android.bixby.agent",
                "com.samsung.android.bixbyvision.framework",
                "com.samsung.android.visionintelligence",
                "com.samsung.android.rubin.app",
                "com.samsung.android.app.moments",
                "com.samsung.android.intelligenceservice2",
                "com.samsung.android.intellivoiceservice",
                "com.samsung.android.livetranscribe",
                "com.samsung.android.app.dressroom",
                "com.samsung.android.drawingpad",
                "com.samsung.android.app.aiagent",
                "com.samsung.android.moneta",
                "com.samsung.android.languagepack",
                "com.samsung.android.offline.languagemodel",
                "com.samsung.android.offline.language.model",
                "com.samsung.android.aioskernelservice",
                "com.samsung.android.vision.model",
                "com.samsung.android.vision.model.styler",
                "com.samsung.android.visual.cloudcore",
                "com.samsung.android.app.sketchbook",
                "com.samsung.android.photoremasterservice",
                "com.samsung.android.gallery.plugins",
                "com.samsung.android.vexfwk.service");
        TARGET_PACKAGES = Collections.unmodifiableSet(pkgs);

        HashSet<String> excl = new HashSet<String>();
        Collections.addAll(
                excl,
                "system",
                "system_server",
                "android",
                "com.android.settings",
                "com.android.systemui",
                "com.android.phone",
                "com.google.android.gms",
                "com.android.vending",
                "com.google.android.gsf",
                "com.sec.android.app.camera",
                "com.yurom.updater");
        EXCLUDED_PROCESSES = Collections.unmodifiableSet(excl);

        HashSet<String> modelKeys = new HashSet<String>();
        Collections.addAll(
                modelKeys,
                "ro.product.model",
                "ro.product.system.model",
                "ro.product.vendor.model",
                "ro.product.odm.model",
                "ro.product.product.model",
                "ro.product.system_ext.model",
                "ro.boot.em.model",
                "ro.factory.model");
        MODEL_KEYS = Collections.unmodifiableSet(modelKeys);

        HashSet<String> deviceKeys = new HashSet<String>();
        Collections.addAll(
                deviceKeys,
                "ro.product.device",
                "ro.product.system.device",
                "ro.product.vendor.device",
                "ro.product.odm.device",
                "ro.product.product.device",
                "ro.product.system_ext.device");
        DEVICE_KEYS = Collections.unmodifiableSet(deviceKeys);

        HashSet<String> productKeys = new HashSet<String>();
        Collections.addAll(
                productKeys,
                "ro.product.name",
                "ro.product.system.name",
                "ro.product.vendor.name",
                "ro.product.odm.name",
                "ro.product.product.name",
                "ro.product.system_ext.name",
                "ro.build.product");
        PRODUCT_KEYS = Collections.unmodifiableSet(productKeys);

        HashSet<String> fpKeys = new HashSet<String>();
        Collections.addAll(
                fpKeys,
                "ro.build.fingerprint",
                "ro.system.build.fingerprint",
                "ro.product.build.fingerprint",
                "ro.vendor.build.fingerprint");
        FINGERPRINT_KEYS = Collections.unmodifiableSet(fpKeys);

        HashSet<String> incKeys = new HashSet<String>();
        Collections.addAll(
                incKeys,
                "ro.build.PDA",
                "ro.build.version.incremental",
                "ro.system.build.version.incremental",
                "ro.product.build.version.incremental");
        PDA_INCREMENTAL_KEYS = Collections.unmodifiableSet(incKeys);

        HashSet<String> idKeys = new HashSet<String>();
        Collections.addAll(
                idKeys,
                "ro.build.id",
                "ro.system.build.id",
                "ro.product.build.id");
        BUILD_ID_KEYS = Collections.unmodifiableSet(idKeys);
    }

    private GalaxyAiHooks() {}

    public static void init(Context context) {
        try {
            if (context == null) {
                sActive = false;
                return;
            }
            String pkg = context.getPackageName();
            if (pkg == null || !TARGET_PACKAGES.contains(pkg)) {
                return;
            }
            String proc = Application.getProcessName();
            if (proc == null || proc.isEmpty() || EXCLUDED_PROCESSES.contains(proc)) {
                return;
            }
            if (!proc.equals(pkg) && !proc.startsWith(pkg + ":")) {
                return;
            }
            sActive = true;
            trySetStaticField(Build.class, "MODEL", S26_MODEL);
            trySetStaticField(Build.class, "DEVICE", S26_DEVICE);
            trySetStaticField(Build.class, "PRODUCT", S26_PRODUCT);
            trySetStaticField(Build.class, "BRAND", SAMSUNG);
            trySetStaticField(Build.class, "MANUFACTURER", SAMSUNG);
            trySetStaticField(Build.class, "FINGERPRINT", S26_FINGERPRINT);
            trySetStaticField(Build.VERSION.class, "DEVICE_INITIAL_SDK_INT", Integer.valueOf(S26_FIRST_API));
            trySetStaticField(Build.class, "ID", S26_BUILD_ID);
            trySetStaticField(Build.class, "DISPLAY", S26_DISPLAY);
            trySetStaticField(Build.VERSION.class, "INCREMENTAL", S26_PDA);
        } catch (Throwable ignored) {
            // Never crash target process if reflection fails.
        }
    }

    public static String onSystemPropertiesGet(String key) {
        if (!sActive || key == null) {
            return null;
        }
        if (MODEL_KEYS.contains(key)) {
            return S26_MODEL;
        }
        if (DEVICE_KEYS.contains(key)) {
            return S26_DEVICE;
        }
        if (PRODUCT_KEYS.contains(key)) {
            return S26_PRODUCT;
        }
        if (FINGERPRINT_KEYS.contains(key)) {
            return S26_FINGERPRINT;
        }
        if (PDA_INCREMENTAL_KEYS.contains(key)) {
            return S26_PDA;
        }
        if (BUILD_ID_KEYS.contains(key)) {
            return S26_BUILD_ID;
        }
        if ("ro.build.display.id".equals(key)) {
            return S26_DISPLAY;
        }
        if ("ro.build.flavor".equals(key)) {
            return S26_FLAVOR;
        }
        if ("ro.product.first_api_level".equals(key)) {
            return S26_FIRST_API_STR;
        }
        return null;
    }

    public static Integer onSystemPropertiesGetInt(String key) {
        if (!sActive || !"ro.product.first_api_level".equals(key)) {
            return null;
        }
        return Integer.valueOf(S26_FIRST_API);
    }

    private static void trySetStaticField(Class<?> cls, String name, Object value) {
        try {
            setStaticField(cls, name, value);
        } catch (Throwable ignored) {
            // Minimal test stubs or framework variants may omit optional Build fields.
        }
    }

    private static void setStaticField(Class<?> cls, String name, Object value) throws Exception {
        Field field = cls.getDeclaredField(name);
        field.setAccessible(true);
        try {
            Method getOffset = Field.class.getDeclaredMethod("getOffset");
            getOffset.setAccessible(true);
            int offset = ((Integer) getOffset.invoke(field)).intValue();
            if (offset > 0) {
                Class<?> unsafeClass = Class.forName("sun.misc.Unsafe");
                Method getUnsafe = unsafeClass.getDeclaredMethod("getUnsafe");
                getUnsafe.setAccessible(true);
                Object unsafe = getUnsafe.invoke(null);
                long off = (long) offset;
                if (value instanceof Integer && field.getType() == Integer.TYPE) {
                    Method getIntVol = unsafeClass.getMethod("getIntVolatile", Object.class, Long.TYPE);
                    int current = field.getInt(null);
                    int unsafeCurrent = ((Integer) getIntVol.invoke(unsafe, cls, Long.valueOf(off))).intValue();
                    if (current == unsafeCurrent) {
                        Method putIntVol = unsafeClass.getMethod("putIntVolatile", Object.class, Long.TYPE, Integer.TYPE);
                        putIntVol.invoke(unsafe, cls, Long.valueOf(off), value);
                        return;
                    }
                } else {
                    Method getObjVol = unsafeClass.getMethod("getObjectVolatile", Object.class, Long.TYPE);
                    Object current = field.get(null);
                    Object unsafeCurrent = getObjVol.invoke(unsafe, cls, Long.valueOf(off));
                    if (current == unsafeCurrent) {
                        Method putObjVol = unsafeClass.getMethod("putObjectVolatile", Object.class, Long.TYPE, Object.class);
                        putObjVol.invoke(unsafe, cls, Long.valueOf(off), value);
                        return;
                    }
                }
            }
        } catch (NoSuchMethodException ignored) {
            // Standard OpenJDK host JVM fallback when Field.getOffset() is absent.
        }
        field.set(null, value);
    }
}
