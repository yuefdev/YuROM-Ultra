/** Read-only checks for the pinned Camera 16 queue and framework drain APIs. */
public final class CameraRecordingContractProbe {
    public static void main(String[] args) {
        try {
            ClassLoader loader = CameraRecordingContractProbe.class.getClassLoader();
            Class<?> queue = Class.forName("com.sec.android.app.camera.engine.core.request.RequestQueueImpl", false, loader);
            Class<?> recording = queue.getDeclaredField("mRecordingManager").getType();
            if (!recording.isInterface() || recording.getMethod("stopRecording").getReturnType() != void.class)
                throw new AssertionError("Recording manager contract differs");
            Class<?> provider = queue.getDeclaredField("mMakerProvider").getType();
            provider.getMethod("getCurrentMaker");
            Class<?> maker = Class.forName("com.samsung.android.camera.core2.maker.MakerBase", false, loader);
            maker.getDeclaredField("mCamDevice");
            Class<?> device = Class.forName("com.samsung.android.camera.core2.device.CamDeviceImpl", false, loader);
            if (!device.getDeclaredField("J").getType().getName().equals("android.hardware.camera2.CameraCaptureSession"))
                throw new AssertionError("Camera session field differs");
            Class<?> session = Class.forName("android.hardware.camera2.impl.CameraCaptureSessionImpl", false, loader);
            Class<?> camera = session.getDeclaredField("mDeviceImpl").getType();
            camera.getDeclaredMethod("waitUntilIdle");
            session.getMethod("stopRepeating");
            System.out.println("CAMERA_RECORDING_CONTRACT_PROBE_PASS");
        } catch (Throwable error) {
            error.printStackTrace();
            System.exit(1);
        }
    }
}
