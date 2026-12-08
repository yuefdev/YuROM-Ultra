// SPDX-License-Identifier: GPL-3.0-or-later
package com.artisanrom.compat;

import java.lang.reflect.Field;
import java.lang.reflect.InvocationHandler;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Method;
import java.lang.reflect.Proxy;
import java.util.List;
import java.util.Set;

/** Restore HWC1's ultra-wide stream and drain recording buffers before encoder stop. */
public final class CameraStreamCompat {
    private static volatile ClassLoader activeLoader;

    private CameraStreamCompat() {}

    public static void beforeActivity(String packageName, int versionCode, ClassLoader loader) {
        activeLoader = null;
        if (!"com.sec.android.app.camera".equals(packageName) || versionCode != 1600066000) return;
        try {
            Method get = Class.forName("android.os.SemSystemProperties", true, loader).getMethod("get", String.class);
            Object device = get.invoke(null, "ro.product.vendor.device");
            if (("beyond0".equals(device) || "beyond1".equals(device) || "beyond2".equals(device))
                    && "universal9820".equals(get.invoke(null, "ro.board.platform"))) activeLoader = loader;
        } catch (ReflectiveOperationException | RuntimeException | LinkageError error) {
            System.err.println("Camera 16 stream adapter: " + error);
        }
    }

    public static void afterViewInflated(Object view) {
        ClassLoader loader = activeLoader;
        if (loader == null || view == null || view.getClass().getClassLoader() != loader
                || !view.getClass().getName().equals("com.sec.android.app.camera.MainLayout")) return;
        try {
            Object context = view.getClass().getMethod("getContext").invoke(view);
            for (int depth = 0; context != null && depth < 8; depth++) {
                if (context.getClass().getName().equals("com.sec.android.app.camera.Camera")) {
                    Object engine = readField(context, "mEngine");
                    Object queue = readField(engine, "mRequestQueue");
                    Field field = queue.getClass().getDeclaredField("mMakerProvider");
                    field.setAccessible(true);
                    Object original = field.get(queue);
                    if (original == null || (Proxy.isProxyClass(original.getClass())
                            && Proxy.getInvocationHandler(original) instanceof StreamProvider)) return;
                    // MainLayout finishes inflation synchronously before Camera.startEngine().
                    field.set(queue, Proxy.newProxyInstance(loader, new Class<?>[] {field.getType()},
                            new StreamProvider(original, engine, loader)));
                    Field recording = queue.getClass().getDeclaredField("mRecordingManager");
                    recording.setAccessible(true);
                    Object recorder = recording.get(queue);
                    if (recorder != null) recording.set(queue, Proxy.newProxyInstance(loader,
                            new Class<?>[] {recording.getType()}, new RecordingStop(recorder, original, loader)));
                    System.err.println("Camera 16 stream adapter: connection provider installed before engine start");
                    return;
                }
                context = context.getClass().getMethod("getBaseContext").invoke(context);
            }
        } catch (ReflectiveOperationException | RuntimeException | LinkageError error) {
            System.err.println("Camera 16 stream adapter: " + error);
        }
    }

    private static Object readField(Object owner, String name) throws ReflectiveOperationException {
        Field field = owner.getClass().getDeclaredField(name);
        field.setAccessible(true);
        return field.get(owner);
    }

    private static final class RecordingStop implements InvocationHandler {
        private final Object original;
        private final Object provider;
        private final ClassLoader loader;

        RecordingStop(Object original, Object provider, ClassLoader loader) {
            this.original = original;
            this.provider = provider;
            this.loader = loader;
        }

        @Override
        public Object invoke(Object proxy, Method method, Object[] args) throws Throwable {
            if (method.getDeclaringClass() == Object.class) {
                if (method.getName().equals("equals")) return proxy == args[0];
                if (method.getName().equals("hashCode")) return System.identityHashCode(proxy);
            }
            if (method.getName().equals("stopRecording") && method.getParameterTypes().length == 0) {
                try {
                    Class<?> makerProvider = Class.forName("com.sec.android.app.camera.engine.core.interfaces.MakerProvider", false, loader);
                    Object maker = makerProvider.getMethod("getCurrentMaker").invoke(provider);
                    if (Class.forName("com.samsung.android.camera.core2.maker.VideoMakerBase", false, loader).isInstance(maker)) {
                        Field deviceField = Class.forName("com.samsung.android.camera.core2.maker.MakerBase", false, loader).getDeclaredField("mCamDevice");
                        deviceField.setAccessible(true);
                        Object device = deviceField.get(maker);
                        Object state = device.getClass().getMethod("o").invoke(device);
                        Class<?> stateType = Class.forName("com.samsung.android.camera.core2.CamDeviceRepeatingState", false, loader);
                        if (Integer.valueOf(2).equals(stateType.getMethod("getId").invoke(state))) {
                            Object session = readField(device, "J");
                            if (session != null && session.getClass().getName().equals("android.hardware.camera2.impl.CameraCaptureSessionImpl")) {
                                Object camera = readField(session, "mDeviceImpl");
                                Method idle = camera.getClass().getDeclaredMethod("waitUntilIdle");
                                idle.setAccessible(true);
                                Class.forName("android.hardware.camera2.CameraCaptureSession", false, loader).getMethod("stopRepeating").invoke(session);
                                idle.invoke(camera);
                                System.err.println("Camera 16 recording adapter: camera buffers drained before recorder stop");
                            }
                        }
                    }
                } catch (ReflectiveOperationException | RuntimeException | LinkageError error) {
                    // Always let the original recorder finalise the file, including when the drain fails.
                    System.err.println("Camera 16 recording adapter: drain failed: " + (error instanceof InvocationTargetException ? error.getCause() : error));
                }
            }
            try {
                return method.invoke(original, args);
            } catch (InvocationTargetException error) {
                throw error.getCause();
            }
        }
    }

    private static final class StreamProvider implements InvocationHandler {
        private final Object original;
        private final Object engine;
        private final ClassLoader loader;

        StreamProvider(Object original, Object engine, ClassLoader loader) {
            this.original = original;
            this.engine = engine;
            this.loader = loader;
        }

        @Override
        public Object invoke(Object proxy, Method method, Object[] args) throws Throwable {
            String name = method.getName();
            if (method.getDeclaringClass() == Object.class) {
                if (name.equals("equals")) return proxy == args[0];
                if (name.equals("hashCode")) return System.identityHashCode(proxy);
            }
            Object result;
            try {
                result = method.invoke(original, args);
            } catch (InvocationTargetException error) {
                throw error.getCause();
            }
            if (name.equals("getConnectionInfo") && result != null && args != null && args.length == 1) {
                try {
                    restoreSecondStream(args[0], result);
                } catch (ReflectiveOperationException | RuntimeException | LinkageError error) {
                    System.err.println("Camera 16 stream adapter: " + error);
                }
            }
            return result;
        }

        @SuppressWarnings({"unchecked", "rawtypes"})
        private void restoreSecondStream(Object cameraId, Object connection) throws ReflectiveOperationException {
            Class idClass = Class.forName("com.sec.android.app.camera.interfaces.CameraId", false, loader);
            Object logical = Enum.valueOf(idClass, "BACK_SEAMLESS_ZOOM");
            if (cameraId != logical || connection.getClass().getMethod("getExtraPictureSize").invoke(connection) != null) return;
            Object wide = Enum.valueOf(idClass, "BACK_WIDE");
            Method getDeviceId = idClass.getMethod("getDeviceId", idClass);
            if (!Integer.valueOf(20).equals(getDeviceId.invoke(null, logical))
                    || !Integer.valueOf(50).equals(getDeviceId.invoke(null, wide))) return;
            Class provider = Class.forName("com.sec.android.app.camera.engine.core.interfaces.MakerProvider", false, loader);
            Object maker = provider.getMethod("getCurrentMaker", idClass).invoke(original, cameraId);
            Class makerInterface = Class.forName("com.samsung.android.camera.core2.MakerInterface", false, loader);
            if (maker == null || !Integer.valueOf(1).equals(makerInterface.getMethod("getMakerType").invoke(maker))) return;
            Method capability = engine.getClass().getMethod("getCapability", idClass);
            Object mainCapability = capability.invoke(engine, logical);
            Object nativeCapability = readField(mainCapability, "mCamCapability");
            Object features = nativeCapability.getClass().getField("e").get(nativeCapability);
            int[] available = (int[]) features.getClass().getMethod("a").invoke(features);
            boolean secondSupported = false;
            if (available != null) for (int feature : available) if (feature == 20) secondSupported = true;
            if (!secondSupported || !((Set<?>) nativeCapability.getClass().getMethod("f").invoke(nativeCapability)).contains("50")) return;
            Object main = connection.getClass().getMethod("getPictureSize").invoke(connection);
            if (main == null) return;
            Method sizes = mainCapability.getClass().getMethod("getAvailableJpegPictureSizes", boolean.class);
            if (!((List<?>) sizes.invoke(mainCapability, false)).contains(main)) return;
            Object wideCapability = capability.invoke(engine, wide);
            List<?> wideSizes = (List<?>) sizes.invoke(wideCapability, false);
            Method width = main.getClass().getMethod("getWidth");
            Method height = main.getClass().getMethod("getHeight");
            int mainWidth = (Integer) width.invoke(main), mainHeight = (Integer) height.invoke(main);
            if (mainWidth <= 0 || mainHeight <= 0) return;
            Object maximum = null;
            long maximumArea = 0;
            for (Object size : wideSizes) {
                int w = (Integer) width.invoke(size), h = (Integer) height.invoke(size);
                long area = (long) w * h;
                if (w > 0 && h > 0 && (long) w * mainHeight == (long) h * mainWidth && area > maximumArea) {
                    maximum = size;
                    maximumArea = area;
                }
            }
            if (maximum == null) return;
            connection.getClass().getMethod("setExtraPictureSize", main.getClass(), String.class).invoke(connection, maximum, "50");
            System.err.println("Camera 16 stream adapter: restored second picture stream " + maximum + " for physical camera 50");
        }
    }
}
