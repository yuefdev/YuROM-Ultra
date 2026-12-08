#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Run the real reflective menu adapter against the reviewed application contract."""
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "target/beyond1lte/camera/compat/CameraMenuCompat.java"


class CameraMenuCompatibilityTest(unittest.TestCase):
    def test_unsupported_high_resolution_commands_never_reach_menu_presenter(self):
        self.assertTrue(SOURCE.is_file(), "The unsupported Camera menu adapter is missing")
        with tempfile.TemporaryDirectory(prefix="s10-camera-menu-") as temporary:
            folder = Path(temporary)
            fixtures = {
                "com/sec/android/app/camera/interfaces/CommandId.java": '''package com.sec.android.app.camera.interfaces;
public enum CommandId { QUICK_SETTING_MENU, BACK_CAMERA_PICTURE_SIZE_TOGGLE_MENU, BACK_CAMERA_PICTURE_RATIO_MENU }
''',
                "u2/r.java": '''package u2;
import java.util.*;
import com.sec.android.app.camera.interfaces.CommandId;
public abstract class r {
    public static final EnumMap<CommandId, List<CommandId>> c = new EnumMap<>(CommandId.class);
}
''',
                "Q2/p.java": '''package Q2;
import java.util.*;
import com.sec.android.app.camera.interfaces.CommandId;
public abstract class p {
    public static final EnumMap<CommandId, Object> f = new EnumMap<>(CommandId.class);
}
''',
                "com/sec/android/app/camera/layer/keyscreen/quicksetting/QuickSettingView.java": '''package com.sec.android.app.camera.layer.keyscreen.quicksetting;
import java.lang.reflect.*;
import java.util.*;
import com.sec.android.app.camera.interfaces.CommandId;
public final class QuickSettingView {
    public interface Presenter {
        void onRefresh(List<CommandId> commands, boolean show);
        void onRefreshIndicator(List<CommandId> commands);
        String identity();
        void fail();
    }
    private Presenter mPresenter;
    public void setPresenter(Presenter presenter) { mPresenter = presenter; }
    public Presenter presenter() { return mPresenter; }
    public void initializeResources() throws Exception {
        try {
            Class.forName("com.artisanrom.compat.CameraMenuCompat")
                .getMethod("beforeViewResources", Object.class).invoke(null, this);
        } catch (NoSuchMethodException absentInOldAdapter) { }
    }
}
''',
                "Probe.java": '''import com.artisanrom.compat.CameraMenuCompat;
import com.sec.android.app.camera.interfaces.CommandId;
import com.sec.android.app.camera.layer.keyscreen.quicksetting.QuickSettingView;
import java.util.*;
public final class Probe {
    private static final CommandId TOGGLE = CommandId.BACK_CAMERA_PICTURE_SIZE_TOGGLE_MENU;
    private static final CommandId RATIO = CommandId.BACK_CAMERA_PICTURE_RATIO_MENU;
    private static final class Item { int imageLevel; }
    public static final class Original implements QuickSettingView.Presenter {
        private final Map<CommandId, Item> items = new EnumMap<>(CommandId.class);
        final RuntimeException failure = new IllegalStateException("delegate failure");
        List<CommandId> last;
        boolean show;
        Original() {
            for (CommandId command : u2.r.c.get(CommandId.QUICK_SETTING_MENU)) items.put(command, new Item());
        }
        public void onRefresh(List<CommandId> commands, boolean show) {
            for (CommandId command : commands) items.get(command).imageLevel = 0;
            last = commands;
            this.show = show;
        }
        public void onRefreshIndicator(List<CommandId> commands) { onRefresh(commands, false); }
        public String identity() { return "original"; }
        public void fail() { throw failure; }
    }
    private static List<CommandId> reset() {
        List<CommandId> entries = new ArrayList<>(Arrays.asList(RATIO, TOGGLE));
        u2.r.c.put(CommandId.QUICK_SETTING_MENU, entries);
        Q2.p.f.clear();
        Q2.p.f.put(RATIO, new Object());
        return entries;
    }
    private static void check(boolean result) { if (!result) throw new AssertionError(); }
    public static void main(String[] args) throws Exception {
        ClassLoader loader = Probe.class.getClassLoader();
        List<CommandId> entries = reset();
        QuickSettingView view = new QuickSettingView();
        Original original = new Original();
        view.setPresenter(original);
        CameraMenuCompat.beforeActivity("com.android.settings", 1600066000, loader);
        view.initializeResources();
        check(view.presenter() == original);
        check(entries.equals(Arrays.asList(RATIO, TOGGLE)));
        CameraMenuCompat.beforeActivity("com.sec.android.app.camera", 1700000000, loader);
        view.initializeResources();
        check(view.presenter() == original);
        check(entries.equals(Arrays.asList(RATIO, TOGGLE)));
        CameraMenuCompat.beforeActivity("com.sec.android.app.camera", 1600066000, loader);
        check(entries.equals(Arrays.asList(RATIO)));
        check(!Q2.p.f.containsKey(TOGGLE) && Q2.p.f.size() == 1);
        original = new Original();
        view.setPresenter(null);
        view.initializeResources();
        view.setPresenter(original);
        view.initializeResources();
        List<CommandId> requested = Collections.unmodifiableList(Arrays.asList(RATIO, TOGGLE, TOGGLE, RATIO));
        view.presenter().onRefresh(requested, true);
        check(original.last.equals(Arrays.asList(RATIO, RATIO)) && original.show);
        check(requested.equals(Arrays.asList(RATIO, TOGGLE, TOGGLE, RATIO)));
        view.presenter().onRefreshIndicator(requested);
        check(original.last.equals(Arrays.asList(RATIO, RATIO)) && !original.show);
        List<CommandId> valid = Collections.singletonList(RATIO);
        view.presenter().onRefresh(valid, false);
        check(original.last == valid && view.presenter().identity().equals("original"));
        try { view.presenter().fail(); throw new AssertionError("Delegate exception was lost"); }
        catch (RuntimeException expected) { check(expected == original.failure); }
        Object installed = view.presenter();
        check(installed.equals(installed));
        view.initializeResources();
        check(view.presenter() == installed);
        CameraMenuCompat.beforeActivity("com.sec.android.app.camera", 1600066000, loader);
        check(entries.equals(Arrays.asList(RATIO)));
        entries = reset();
        Object supported = new Object();
        Q2.p.f.put(TOGGLE, supported);
        CameraMenuCompat.beforeActivity("com.sec.android.app.camera", 1600066000, loader);
        original = new Original();
        view.setPresenter(original);
        view.initializeResources();
        check(view.presenter() == original);
        check(entries.equals(Arrays.asList(RATIO, TOGGLE)) && Q2.p.f.get(TOGGLE) == supported);
        System.out.println("CAMERA_MENU_SCOPE_PASSED");
    }
}
''',
            }
            paths = []
            for name, text in fixtures.items():
                path = folder / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
                paths.append(str(path))
            subprocess.run(["javac", "--release", "8", "-d", str(folder), str(SOURCE), *paths],
                           check=True, capture_output=True)
            result = subprocess.run(["java", "-cp", str(folder), "Probe"], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "CAMERA_MENU_SCOPE_PASSED")


if __name__ == "__main__":
    unittest.main()
