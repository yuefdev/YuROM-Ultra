#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise the real stream adapter against the reviewed Camera 16 connection API."""
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "target/beyond1lte/camera/compat/CameraStreamCompat.java"


class CameraStreamCompatibilityTest(unittest.TestCase):
    def test_legacy_ultrawide_stream_preserves_the_main_stream_and_provider_contract(self):
        with tempfile.TemporaryDirectory(prefix="s10-camera-stream-") as temporary:
            folder = Path(temporary)
            fixtures = {
                "android/os/SemSystemProperties.java": '''package android.os;
public final class SemSystemProperties {
    public static String device = "beyond1";
    public static String get(String key) {
        if (key.equals("ro.product.vendor.device")) return device;
        if (key.equals("ro.board.platform")) return "universal9820";
        return "";
    }
}
''',
                "android/util/Size.java": '''package android.util;
public final class Size {
    private final int width, height;
    public Size(int width, int height) { this.width = width; this.height = height; }
    public int getWidth() { return width; }
    public int getHeight() { return height; }
    public boolean equals(Object other) {
        return other instanceof Size && ((Size) other).width == width && ((Size) other).height == height;
    }
    public int hashCode() { return width * 31 + height; }
    public String toString() { return width + "x" + height; }
}
''',
                "android/util/Pair.java": '''package android.util;
public final class Pair<F, S> {
    public final F first; public final S second;
    public Pair(F first, S second) { this.first = first; this.second = second; }
}
''',
                "com/sec/android/app/camera/interfaces/CameraId.java": '''package com.sec.android.app.camera.interfaces;
public enum CameraId {
    BACK(0), FRONT(1), BACK_SEAMLESS_ZOOM(20), BACK_WIDE(101);
    public int id;
    public static int wideDeviceId = 50;
    CameraId(int id) { this.id = id; }
    public int getId() { return id; }
    public static int getDeviceId(CameraId cameraId) { return cameraId == BACK_WIDE ? wideDeviceId : cameraId.id; }
}
''',
                "com/samsung/android/camera/core2/local/capability/FeatureCapability.java": '''package com.samsung.android.camera.core2.local.capability;
public final class FeatureCapability {
    public int[] features = {0, 1, 9, 21, 35, 23, 2, 10, 13, 3, 100, 101, 102, 103, 4, 12, 5, 7, 11, 27, 6, 18, 201, 202, 22, 20, 7};
    public int[] a() { return features; }
}
''',
                "com/samsung/android/camera/core2/CamCapability.java": '''package com.samsung.android.camera.core2;
import java.util.*;
import com.samsung.android.camera.core2.local.capability.FeatureCapability;
public final class CamCapability {
    public final FeatureCapability e = new FeatureCapability();
    public final Set<String> physicalIds = new HashSet<>(Arrays.asList("0", "52", "50"));
    public Set<String> f() { return physicalIds; }
}
''',
                "com/samsung/android/camera/core2/MakerInterface.java": '''package com.samsung.android.camera.core2;
public interface MakerInterface { int getMakerType(); }
''',
                "com/sec/android/app/camera/engine/interfaces/Capability.java": '''package com.sec.android.app.camera.engine.interfaces;
import java.util.List;
import android.util.Size;
public interface Capability { List<Size> getAvailableJpegPictureSizes(boolean sensorCrop); }
''',
                "com/sec/android/app/camera/engine/core/CapabilityImpl.java": '''package com.sec.android.app.camera.engine.core;
import java.util.*;
import android.util.Size;
import com.samsung.android.camera.core2.CamCapability;
import com.sec.android.app.camera.engine.interfaces.Capability;
public final class CapabilityImpl implements Capability {
    private final CamCapability mCamCapability = new CamCapability();
    public List<Size> sizes;
    public CapabilityImpl(Size... sizes) { this.sizes = Collections.unmodifiableList(Arrays.asList(sizes)); }
    public List<Size> getAvailableJpegPictureSizes(boolean sensorCrop) {
        if (sensorCrop) throw new AssertionError("Unexpected sensor-crop request");
        return sizes;
    }
    public CamCapability nativeCapability() { return mCamCapability; }
}
''',
                "com/sec/android/app/camera/engine/core/request/MakerConnectionInfo.java": '''package com.sec.android.app.camera.engine.core.request;
import android.util.*;
public final class MakerConnectionInfo {
    private final Size mPictureSize;
    private Pair<Size, String> mExtraPictureSize;
    public int updates;
    public MakerConnectionInfo(Size pictureSize) { mPictureSize = pictureSize; }
    public Size getPictureSize() { return mPictureSize; }
    public Pair<Size, String> getExtraPictureSize() { return mExtraPictureSize; }
    public void setExtraPictureSize(Size size, String id) { mExtraPictureSize = new Pair<>(size, id); updates++; }
}
''',
                "com/sec/android/app/camera/engine/core/interfaces/MakerProvider.java": '''package com.sec.android.app.camera.engine.core.interfaces;
import com.sec.android.app.camera.interfaces.CameraId;
import com.sec.android.app.camera.engine.core.request.MakerConnectionInfo;
import com.samsung.android.camera.core2.MakerInterface;
public interface MakerProvider {
    MakerConnectionInfo getConnectionInfo(CameraId id);
    MakerInterface getCurrentMaker(CameraId id);
    MakerInterface getCurrentMaker();
    String identity();
}
''',
                "com/sec/android/app/camera/engine/core/MakerHolder.java": '''package com.sec.android.app.camera.engine.core;
import com.sec.android.app.camera.interfaces.CameraId;
import com.sec.android.app.camera.engine.core.interfaces.MakerProvider;
import com.sec.android.app.camera.engine.core.request.MakerConnectionInfo;
import com.samsung.android.camera.core2.MakerInterface;
public final class MakerHolder implements MakerProvider {
    public MakerConnectionInfo info;
    public RuntimeException failure;
    public int makerType = 1, reads;
    public CameraId lastId;
    public MakerInterface currentMaker = new com.samsung.android.camera.core2.maker.VideoMakerBase();
    public MakerConnectionInfo getConnectionInfo(CameraId id) {
        reads++; lastId = id;
        if (failure != null) throw failure;
        return info;
    }
    public MakerInterface getCurrentMaker(CameraId id) { return () -> makerType; }
    public MakerInterface getCurrentMaker() { return currentMaker; }
    public String identity() { return "original"; }
}
''',
                "com/sec/android/app/camera/engine/core/request/RequestQueueImpl.java": '''package com.sec.android.app.camera.engine.core.request;
import com.sec.android.app.camera.engine.core.interfaces.MakerProvider;
public final class RequestQueueImpl {
    private final MakerProvider mMakerProvider;
    private final com.sec.android.app.camera.engine.interfaces.InternalRecordingManager mRecordingManager = new com.sec.android.app.camera.engine.RecordingManager();
    public RequestQueueImpl(MakerProvider provider) { mMakerProvider = provider; }
    public MakerProvider provider() { return mMakerProvider; }
    public com.sec.android.app.camera.engine.interfaces.InternalRecordingManager recording() { return mRecordingManager; }
}
''',
                "android/hardware/camera2/impl/CameraDeviceImpl.java": '''package android.hardware.camera2.impl;
import java.util.*;
public final class CameraDeviceImpl {
    public static final List<String> events = new ArrayList<>();
    public static boolean draining, failDrain;
    private void waitUntilIdle() {
        if (!draining) throw new AssertionError("Idle wait must follow stopRepeating");
        events.add("camera-idle");
        if (failDrain) throw new IllegalStateException("camera drain failed");
    }
}
''',
                "android/hardware/camera2/CameraCaptureSession.java": '''package android.hardware.camera2;
public abstract class CameraCaptureSession { public abstract void stopRepeating(); }
''',
                "android/hardware/camera2/impl/CameraCaptureSessionImpl.java": '''package android.hardware.camera2.impl;
public final class CameraCaptureSessionImpl extends android.hardware.camera2.CameraCaptureSession {
    private final CameraDeviceImpl mDeviceImpl = new CameraDeviceImpl();
    public void stopRepeating() {
        CameraDeviceImpl.events.add("camera-stop");
        CameraDeviceImpl.draining = true;
    }
}
''',
                "com/samsung/android/camera/core2/device/CamDeviceImpl.java": '''package com.samsung.android.camera.core2.device;
public final class CamDeviceImpl {
    public final android.hardware.camera2.CameraCaptureSession J = new android.hardware.camera2.impl.CameraCaptureSessionImpl();
    public com.samsung.android.camera.core2.CamDeviceRepeatingState o() { return () -> 2; }
}
''',
                "com/samsung/android/camera/core2/CamDeviceRepeatingState.java": '''package com.samsung.android.camera.core2;
public interface CamDeviceRepeatingState { int getId(); }
''',
                "com/samsung/android/camera/core2/maker/MakerBase.java": '''package com.samsung.android.camera.core2.maker;
public abstract class MakerBase {
    protected final com.samsung.android.camera.core2.device.CamDeviceImpl mCamDevice = new com.samsung.android.camera.core2.device.CamDeviceImpl();
}
''',
                "com/samsung/android/camera/core2/maker/VideoMakerBase.java": '''package com.samsung.android.camera.core2.maker;
public final class VideoMakerBase extends MakerBase implements com.samsung.android.camera.core2.MakerInterface {
    public int getMakerType() { return 2; }
}
''',
                "com/sec/android/app/camera/engine/interfaces/InternalRecordingManager.java": '''package com.sec.android.app.camera.engine.interfaces;
public interface InternalRecordingManager { void stopRecording(); String identity(); }
''',
                "com/sec/android/app/camera/engine/RecordingManager.java": '''package com.sec.android.app.camera.engine;
import android.hardware.camera2.impl.CameraDeviceImpl;
public final class RecordingManager implements com.sec.android.app.camera.engine.interfaces.InternalRecordingManager {
    public static RuntimeException failure;
    public void stopRecording() {
        CameraDeviceImpl.events.add("recorder-stop");
        if (failure != null) throw failure;
        if (!CameraDeviceImpl.draining) throw new AssertionError("Encoder stopped with pending capture buffers");
    }
    public String identity() { return "original-recorder"; }
}
''',
                "com/sec/android/app/camera/engine/CommonEngine.java": '''package com.sec.android.app.camera.engine;
import android.util.Size;
import com.sec.android.app.camera.interfaces.CameraId;
import com.sec.android.app.camera.engine.core.*;
import com.sec.android.app.camera.engine.core.request.RequestQueueImpl;
public final class CommonEngine {
    private final RequestQueueImpl mRequestQueue;
    public final CapabilityImpl main = new CapabilityImpl(new Size(4032,3024), new Size(4032,2268), new Size(3024,3024));
    public final CapabilityImpl wide = new CapabilityImpl(new Size(4032,3024), new Size(4608,2592), new Size(3456,3456), new Size(4608,3456));
    public CommonEngine(MakerHolder provider) { mRequestQueue = new RequestQueueImpl(provider); }
    public CapabilityImpl getCapability(CameraId id) {
        if (id == CameraId.BACK_SEAMLESS_ZOOM) return main;
        if (id == CameraId.BACK_WIDE) return wide;
        throw new AssertionError("Unexpected capability lookup: " + id);
    }
    public RequestQueueImpl queue() { return mRequestQueue; }
}
''',
                "com/sec/android/app/camera/Camera.java": '''package com.sec.android.app.camera;
import com.sec.android.app.camera.engine.CommonEngine;
import com.sec.android.app.camera.engine.core.MakerHolder;
public final class Camera {
    private final CommonEngine mEngine;
    public Camera(MakerHolder provider) { mEngine = new CommonEngine(provider); }
    public CommonEngine engine() { return mEngine; }
}
''',
                "com/sec/android/app/camera/MainLayout.java": '''package com.sec.android.app.camera;
public final class MainLayout {
    private final Object context;
    public MainLayout(Object context) { this.context = context; }
    public Object getContext() { return context; }
}
''',
                "Probe.java": '''import android.util.*;
import com.sec.android.app.camera.*;
import com.sec.android.app.camera.engine.core.*;
import com.sec.android.app.camera.engine.core.interfaces.MakerProvider;
import com.sec.android.app.camera.engine.core.request.MakerConnectionInfo;
import com.sec.android.app.camera.interfaces.CameraId;
import java.lang.reflect.*;
import java.util.*;
public final class Probe {
    static Class<?> adapter;
    static void activate(String pkg, int version) throws Exception {
        if (adapter != null) adapter.getMethod("beforeActivity", String.class, int.class, ClassLoader.class)
            .invoke(null, pkg, version, Probe.class.getClassLoader());
    }
    static void inflate(Object view) throws Exception {
        if (adapter != null) adapter.getMethod("afterViewInflated", Object.class).invoke(null, view);
    }
    static void check(boolean ok, String reason) { if (!ok) throw new AssertionError(reason); }
    public static void main(String[] args) throws Exception {
        try { adapter = Class.forName("com.artisanrom.compat.CameraStreamCompat"); }
        catch (ClassNotFoundException unadaptedFramework) { }
        MakerHolder original = new MakerHolder();
        Camera camera = new Camera(original);
        MainLayout view = new MainLayout(camera);
        activate("com.android.settings", 1600066000);
        inflate(view);
        check(camera.engine().queue().provider() == original, "Wrong package was adapted");
        activate("com.sec.android.app.camera", 1700000000);
        inflate(view);
        check(camera.engine().queue().provider() == original, "Wrong version was adapted");
        for (String bad : Arrays.asList("donor", "beyondx")) {
            android.os.SemSystemProperties.device = bad;
            activate("com.sec.android.app.camera", 1600066000);
            inflate(view);
            check(camera.engine().queue().provider() == original, "Wrong vendor device was adapted: " + bad);
        }
        for (String modelDev : Arrays.asList("beyond0", "beyond2")) {
            MakerHolder modelOrig = new MakerHolder();
            Camera modelCam = new Camera(modelOrig);
            Object origRec = modelCam.engine().queue().recording();
            MainLayout modelView = new MainLayout(modelCam);
            android.os.SemSystemProperties.device = modelDev;
            activate("com.sec.android.app.camera", 1600066000);
            inflate(modelView);
            check(modelCam.engine().queue().provider() != modelOrig, "S10 family device was not adapted: " + modelDev);
            check(modelCam.engine().queue().recording() != origRec,
                "S10 family recorder drain was not adapted: " + modelDev);
        }
        android.os.SemSystemProperties.device = "beyond1";
        activate("com.sec.android.app.camera", 1600066000);
        inflate(null);
        inflate(new Object());
        inflate(view);
        MakerProvider installed = camera.engine().queue().provider();
        com.sec.android.app.camera.engine.interfaces.InternalRecordingManager recorder = camera.engine().queue().recording();
        recorder.stopRecording();
        check(android.hardware.camera2.impl.CameraDeviceImpl.events.equals(Arrays.asList("camera-stop", "camera-idle", "recorder-stop")),
              "The encoder must remain alive until pending camera buffers are drained");
        check(recorder.identity().equals("original-recorder"), "Recording manager delegation changed");
        inflate(view);
        check(camera.engine().queue().recording() == recorder, "Recorder proxy installed twice");
        RuntimeException recordFailure = new IllegalStateException("original recorder failure");
        com.sec.android.app.camera.engine.RecordingManager.failure = recordFailure;
        try { recorder.stopRecording(); throw new AssertionError("Recorder exception lost"); }
        catch (RuntimeException expected) { check(expected == recordFailure, "Recorder exception identity changed"); }
        com.sec.android.app.camera.engine.RecordingManager.failure = null;
        android.hardware.camera2.impl.CameraDeviceImpl.failDrain = true;
        int beforeDrainFailure = android.hardware.camera2.impl.CameraDeviceImpl.events.size();
        recorder.stopRecording();
        check(android.hardware.camera2.impl.CameraDeviceImpl.events.subList(beforeDrainFailure,
              android.hardware.camera2.impl.CameraDeviceImpl.events.size()).equals(Arrays.asList("camera-stop", "camera-idle", "recorder-stop")),
              "A failed drain must still let the original recorder finalise its file");
        android.hardware.camera2.impl.CameraDeviceImpl.failDrain = false;
        Size main = new Size(4032,3024);
        original.info = new MakerConnectionInfo(main);
        check(installed.getConnectionInfo(CameraId.BACK_SEAMLESS_ZOOM) == original.info, "Connection identity changed");
        Pair<Size,String> extra = original.info.getExtraPictureSize();
        check(extra != null, "Ultra-wide capture has no second stream: a 12MP buffer reaches the 16MP node");
        check(extra.first.equals(new Size(4608,3456)) && extra.second.equals("50"), "Wrong ultra-wide size or OEM physical ID");
        check(original.info.getPictureSize() == main && original.info.updates == 1, "Main stream changed or duplicate update");
        installed.getConnectionInfo(CameraId.BACK_SEAMLESS_ZOOM);
        inflate(view);
        check(camera.engine().queue().provider() == installed && original.info.updates == 1, "Hook is not idempotent");
        check(installed.equals(installed) && !installed.equals(original), "Proxy identity is broken");
        check(installed.identity().equals("original"), "Provider return value changed");
        for (CameraId id : Arrays.asList(CameraId.BACK, CameraId.FRONT, CameraId.BACK_WIDE)) {
            original.info = new MakerConnectionInfo(main);
            int reads = original.reads;
            installed.getConnectionInfo(id);
            check(original.info.updates == 0 && original.lastId == id && original.reads == reads + 1, "Unrelated camera changed");
        }
        original.info = new MakerConnectionInfo(main);
        original.makerType = 2;
        installed.getConnectionInfo(CameraId.BACK_SEAMLESS_ZOOM);
        check(original.info.updates == 0, "Video connection changed");
        original.makerType = 1;
        original.info.setExtraPictureSize(new Size(3024,3024), null);
        Object existing = original.info.getExtraPictureSize();
        installed.getConnectionInfo(CameraId.BACK_SEAMLESS_ZOOM);
        check(original.info.getExtraPictureSize() == existing && original.info.updates == 1, "Existing second stream overwritten");
        for (Size picture : Arrays.asList(new Size(4032,2268), new Size(3024,3024))) {
            original.info = new MakerConnectionInfo(picture);
            installed.getConnectionInfo(CameraId.BACK_SEAMLESS_ZOOM);
            Size expected = picture.getWidth() == 4032 ? new Size(4608,2592) : new Size(3456,3456);
            check(original.info.getExtraPictureSize().first.equals(expected), "Selected ratio was not preserved");
        }
        original.info = new MakerConnectionInfo(main);
        camera.engine().main.nativeCapability().e.features = new int[] {0,1,21};
        installed.getConnectionInfo(CameraId.BACK_SEAMLESS_ZOOM);
        check(original.info.updates == 0, "Second-stream support was invented");
        camera.engine().main.nativeCapability().e.features = new int[] {20};
        camera.engine().main.nativeCapability().physicalIds.remove("50");
        installed.getConnectionInfo(CameraId.BACK_SEAMLESS_ZOOM);
        check(original.info.updates == 0, "Unadvertised physical camera was selected");
        camera.engine().main.nativeCapability().physicalIds.add("50");
        CameraId.wideDeviceId = 2;
        installed.getConnectionInfo(CameraId.BACK_SEAMLESS_ZOOM);
        check(original.info.updates == 0, "Unexpected camera mapping was accepted");
        CameraId.wideDeviceId = 50;
        List<Size> sizes = camera.engine().wide.sizes;
        camera.engine().wide.sizes = Collections.singletonList(new Size(4608,2592));
        installed.getConnectionInfo(CameraId.BACK_SEAMLESS_ZOOM);
        check(original.info.updates == 0, "Unsupported aspect ratio was invented");
        camera.engine().wide.sizes = sizes;
        original.info = new MakerConnectionInfo(new Size(8000,6000));
        installed.getConnectionInfo(CameraId.BACK_SEAMLESS_ZOOM);
        check(original.info.updates == 0, "Unsupported main resolution was accepted");
        original.info = null;
        check(installed.getConnectionInfo(CameraId.BACK_SEAMLESS_ZOOM) == null, "Null connection changed");
        original.failure = new IllegalArgumentException("provider failure");
        try { installed.getConnectionInfo(CameraId.BACK_SEAMLESS_ZOOM); throw new AssertionError("Provider error lost"); }
        catch (RuntimeException expected) { check(expected == original.failure, "Provider exception identity changed"); }
        System.out.println("CAMERA_LEGACY_SECOND_STREAM_CONTRACT_PASSED");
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
            sources = [str(SOURCE)] if SOURCE.is_file() else []
            result = subprocess.run(["javac", "--release", "8", "-d", str(folder), *sources, *paths],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            result = subprocess.run(["java", "-cp", str(folder), "Probe"], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "CAMERA_LEGACY_SECOND_STREAM_CONTRACT_PASSED")


if __name__ == "__main__":
    unittest.main()
