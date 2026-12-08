// SPDX-License-Identifier: GPL-3.0-or-later
package com.artisanrom.compat;

import java.lang.reflect.Field;
import java.lang.reflect.InvocationHandler;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Method;
import java.lang.reflect.Proxy;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Map;

/** Omit Camera 16's high-resolution toggle when its own resource map omits it. */
public final class CameraMenuCompat {
    private static volatile Object unsupportedToggle;

    private CameraMenuCompat() {}

    @SuppressWarnings({"unchecked", "rawtypes"})
    public static void beforeActivity(String packageName, int versionCode, ClassLoader loader) {
        if (!"com.sec.android.app.camera".equals(packageName) || versionCode != 1600066000) return;
        unsupportedToggle = null;
        try {
            Class command = Class.forName("com.sec.android.app.camera.interfaces.CommandId", true, loader);
            Object quick = Enum.valueOf(command, "QUICK_SETTING_MENU");
            Object toggle = Enum.valueOf(command, "BACK_CAMERA_PICTURE_SIZE_TOGGLE_MENU");
            Map menus = (Map) Class.forName("u2.r", true, loader).getField("c").get(null);
            Map resources = (Map) Class.forName("Q2.p", true, loader).getField("f").get(null);
            Object entries = menus.get(quick);
            if (!resources.containsKey(toggle) && entries instanceof List) {
                ((List) entries).remove(toggle);
                unsupportedToggle = toggle;
            }
        } catch (ReflectiveOperationException | RuntimeException | LinkageError error) {
            System.err.println("Camera 16 menu adapter: " + error);
        }
    }

    public static void beforeViewResources(Object view) {
        Object toggle = unsupportedToggle;
        if (toggle == null || view == null || !view.getClass().getName().equals(
                "com.sec.android.app.camera.layer.keyscreen.quicksetting.QuickSettingView")) return;
        try {
            Field field = view.getClass().getDeclaredField("mPresenter");
            field.setAccessible(true);
            Object original = field.get(view);
            if (original == null || (Proxy.isProxyClass(original.getClass())
                    && Proxy.getInvocationHandler(original) instanceof PresenterFilter)) return;
            // This view initialises resources after setPresenter, before its first menu refresh.
            field.set(view, Proxy.newProxyInstance(view.getClass().getClassLoader(),
                    new Class<?>[] {field.getType()}, new PresenterFilter(original, toggle)));
            System.err.println("Camera 16 menu adapter: quick-setting request filter installed");
        } catch (ReflectiveOperationException | RuntimeException | LinkageError error) {
            System.err.println("Camera 16 menu adapter: " + error);
        }
    }

    private static final class PresenterFilter implements InvocationHandler {
        private final Object original;
        private final Object toggle;

        PresenterFilter(Object original, Object toggle) {
            this.original = original;
            this.toggle = toggle;
        }

        @Override
        public Object invoke(Object proxy, Method method, Object[] args) throws Throwable {
            String name = method.getName();
            if (method.getDeclaringClass() == Object.class) {
                if (name.equals("equals")) return proxy == args[0];
                if (name.equals("hashCode")) return System.identityHashCode(proxy);
            }
            if ((name.equals("onRefresh") || name.equals("onRefreshIndicator"))
                    && args != null && args.length > 0 && args[0] instanceof List) {
                List<?> requested = (List<?>) args[0];
                if (requested.contains(toggle)) {
                    List<Object> supported = new ArrayList<>(requested);
                    supported.removeAll(Collections.singleton(toggle));
                    args[0] = supported;
                }
            }
            try {
                return method.invoke(original, args);
            } catch (InvocationTargetException error) {
                throw error.getCause();
            }
        }
    }
}
