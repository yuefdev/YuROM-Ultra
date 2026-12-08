/* SPDX-License-Identifier: GPL-3.0-or-later */
package com.android.server.biometrics.sensors.face.hidl;

import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.ServiceConnection;
import android.content.pm.Signature;
import android.content.pm.SigningDetails;
import android.hardware.biometrics.face.V1_0.IBiometricsFaceClientCallback;
import android.hardware.biometrics.face.V1_0.OptionalBool;
import android.hardware.biometrics.face.V1_0.OptionalUint64;
import android.hardware.SensorPrivacyManager;
import android.hidl.base.V1_0.DebugInfo;
import android.os.Binder;
import android.os.Bundle;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.HwBinder;
import android.os.HwParcel;
import android.os.IBinder;
import android.os.IHwBinder;
import android.os.IHwInterface;
import android.os.Looper;
import android.os.NativeHandle;
import android.os.Parcel;
import android.os.RemoteException;
import android.os.SystemClock;
import android.os.UserHandle;
import android.util.Log;
import android.view.Surface;
import com.android.server.biometrics.sensors.AcquisitionClient;
import com.android.internal.pm.parsing.pkg.ParsedPackage;
import com.android.server.pm.pkg.AndroidPackage;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashMap;
import java.util.LinkedHashSet;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import vendor.samsung.hardware.biometrics.face.V2_0.SehFaceTag;
import vendor.samsung.hardware.biometrics.face.V3_0.ISehBiometricsFace;
import vendor.samsung.hardware.biometrics.face.V3_0.ISehBiometricsFaceClientCallback;

/** Local HIDL facade. Only BioFaceService owns the legacy daemon and camera. */
@SuppressWarnings({"rawtypes", "unchecked"})
public final class S10FaceHal extends HwBinder implements ISehBiometricsFace {
    private static final String TAG = "S10FaceHal";
    private static final String PACKAGE = "com.samsung.android.bio.face.service";
    private static final String SERVICE = "com.samsung.android.bio.face.IFaceService";
    private static final String RECEIVER = "com.samsung.android.bio.face.IFaceServiceReceiver";
    private static final String V3 = "vendor.samsung.hardware.biometrics.face@3.0::ISehBiometricsFace";
    private static final String V2 = "vendor.samsung.hardware.biometrics.face@2.0::ISehBiometricsFace";
    private static final String V1 = "android.hardware.biometrics.face@1.0::IBiometricsFace";
    private static final String BASE = "android.hidl.base@1.0::IBase";
    private static final long BIND_TIMEOUT_MS = 5000;
    private static final int OPERATION_NOT_SUPPORTED = 2;
    private static final long COLD_BIND_TIMEOUT_MS = 45000;
    private static final String PRIVACY = "com.android.server.biometrics.sensors.face.S10CameraPrivacy";
    private static final int QUERY_CAMERA_PRIVACY = 0x534650;
    private static final Map<Integer, S10FaceHal> INSTANCES = new HashMap<>();
    // The hook and HAL entry run on the same face scheduler thread. Do not share
    // a single global Surface between sensors or concurrent Binder callers.
    private static final ThreadLocal<Surface> PENDING_SURFACE = new ThreadLocal<>();

    /** The supplied port key is not Samsung's OEM key. Trust only this system APK. */
    public static void adaptPackageSigning(ParsedPackage parsed, int scanFlags, AndroidPackage platform) {
        if ((scanFlags & 0x10000) == 0 || platform == null || !PACKAGE.equals(parsed.getPackageName())) return;
        String path = parsed.getPath();
        if (!"/system/priv-app/BioFaceService".equals(path)
                && !"/system/priv-app/BioFaceService/BioFaceService.apk".equals(path)) return;
        SigningDetails details = parsed.getSigningDetails();
        Signature[] signatures = details == null ? null : details.getSignatures();
        if (signatures == null || signatures.length != 1 || !isPortCertificate(signatures[0].toByteArray())) return;
        // Same effective identity as the platform, without disabling APK signature
        // verification or trusting the public AOSP key for any other package/path.
        parsed.setSigningDetails(platform.getSigningDetails());
    }

    static boolean isPortCertificate(byte[] certificate) {
        try {
            byte[] digest = MessageDigest.getInstance("SHA-256").digest(certificate);
            String expected = "c8a2e9bccf597c2fb6dc66bee293fc13f2fc47ec77bc6b2b0d52c11f51192ab8";
            byte[] pinned = new byte[32];
            for (int i = 0; i < pinned.length; i++) pinned[i] = (byte) Integer.parseInt(expected.substring(i * 2, i * 2 + 2), 16);
            return MessageDigest.isEqual(digest, pinned);
        } catch (NoSuchAlgorithmException impossible) { throw new AssertionError(impossible); }
    }

    public static synchronized S10FaceHal getOrCreate(Context context, int sensorId) {
        S10FaceHal hal = INSTANCES.get(sensorId);
        if (hal == null) {
            hal = new S10FaceHal(context, sensorId);
            INSTANCES.put(sensorId, hal);
        }
        return hal;
    }

    public static void setPendingPreviewSurface(Surface surface) { PENDING_SURFACE.set(surface); }
    public static Surface consumePendingPreviewSurface() {
        Surface surface = PENDING_SURFACE.get();
        PENDING_SURFACE.remove();
        return surface != null && surface.isValid() ? surface : null;
    }

    private final Context mContext;
    private final int mSensorId;
    private final IBinder mClientToken = new Binder();
    private final Handler mWorker;
    private final Handler mDeadlines;
    private final Map<IHwBinder.DeathRecipient, Long> mRecipients = new HashMap<>();
    private volatile IBinder mService;
    private volatile int mServiceUid = -1;
    private volatile int mCurrentUserId;
    private volatile HidlToAidlCallbackConverter mCallback;
    private volatile Operation mOperation;
    private boolean mBinding;
    private long mBindStarted;

    private S10FaceHal(Context context, int sensorId) {
        mContext = context;
        mSensorId = sensorId;
        HandlerThread thread = new HandlerThread(TAG);
        thread.start();
        mWorker = new Handler(thread.getLooper());
        // A blocked vendor Binder transaction must not block its own watchdog.
        HandlerThread deadlines = new HandlerThread(TAG + "Callbacks");
        deadlines.start();
        mDeadlines = new Handler(deadlines.getLooper());
    }

    private final ServiceConnection mConnection = new ServiceConnection() {
        @Override public void onServiceConnected(ComponentName name, IBinder binder) {
            mWorker.post(() -> {
                try {
                    if (!SERVICE.equals(binder.getInterfaceDescriptor())) {
                        throw new SecurityException("Unexpected legacy face Binder descriptor");
                    }
                    mServiceUid = mContext.getPackageManager().getApplicationInfo(PACKAGE, 0).uid;
                    binder.linkToDeath(() -> disconnected(binder), 0);
                    mService = binder;
                } catch (Exception error) {
                    Log.w(TAG, "Cannot connect legacy face service", error);
                    disconnected(binder);
                }
            });
        }
        @Override public void onServiceDisconnected(ComponentName name) { disconnected(mService); }
        @Override public void onNullBinding(ComponentName name) { disconnected(mService); }
        @Override public void onBindingDied(ComponentName name) { disconnected(mService); }
    };

    private void disconnected(IBinder binder) {
        IBinder current = mService;
        if (binder != null && current != null && binder != current) return;
        // Fail promptly on the independent callback thread, even if IPC is stuck.
        // Capture the affected operation now, never a future scheduler client.
        Operation affected = mOperation;
        if (affected != null) affected.error(1);
        mWorker.post(() -> {
            if (binder != null && mService != null && binder != mService) return;
            mService = null;
            mServiceUid = -1;
            if (mBinding) {
                try { mContext.unbindService(mConnection); }
                catch (IllegalArgumentException ignored) { /* A failed bind has no registration. */ }
            }
            mBinding = false;
        });
    }

    private void bindIfNecessary() {
        if (mService != null) return;
        if (mBinding && SystemClock.uptimeMillis() - mBindStarted < COLD_BIND_TIMEOUT_MS) return;
        if (mBinding) {
            try { mContext.unbindService(mConnection); }
            catch (IllegalArgumentException ignored) { }
            mBinding = false;
        }
        try {
            Intent intent = new Intent().setComponent(new ComponentName(PACKAGE, PACKAGE + ".FaceService"));
            mBindStarted = SystemClock.uptimeMillis();
            mBinding = mContext.bindServiceAsUser(intent, mConnection,
                    Context.BIND_AUTO_CREATE | Context.BIND_IMPORTANT,
                    UserHandle.getUserHandleForUid(1000));
        } catch (RuntimeException error) {
            // ActivityManager may not be ready during boot. Requests retry, not boot.
            Log.w(TAG, "Legacy face bind not ready", error);
            mBinding = false;
        }
    }

    private interface RemoteCall<T> { T run(IBinder service) throws Exception; }
    private interface Writer { void write(Parcel data); }
    private interface Reader<T> { T read(Parcel reply); }

    private <T> T ipc(IBinder service, int code, Writer writer, Reader<T> reader) throws RemoteException {
        Parcel data = Parcel.obtain();
        Parcel reply = Parcel.obtain();
        try {
            data.writeInterfaceToken(SERVICE);
            writer.write(data);
            if (!service.transact(code, data, reply, 0)) throw new RemoteException("Unsupported face transaction " + code);
            reply.readException();
            return reader.read(reply);
        } finally { data.recycle(); reply.recycle(); }
    }

    private void activeUser(IBinder service, int userId) throws RemoteException {
        // The APK adaptation makes transaction 16 a bounded Handler barrier.
        ipc(service, 16, p -> p.writeInt(userId), p -> null);
    }

    private <T> CompletableFuture<T> submit(int userId, Operation operation, RemoteCall<T> call) {
        CompletableFuture<T> future = new CompletableFuture<>();
        final long budget = mService == null ? COLD_BIND_TIMEOUT_MS : BIND_TIMEOUT_MS;
        final long deadline = SystemClock.uptimeMillis() + budget;
        Runnable expired = () -> {
            if (future.completeExceptionally(new RemoteException("Legacy face IPC/bind deadline")) && operation != null) {
                operation.error(1);
            }
        };
        mDeadlines.postDelayed(expired, budget);
        mWorker.post(new Runnable() {
            @Override public void run() {
                if (future.isDone() || operation != null && (operation.cancelled || operation.done.get())) {
                    future.cancel(false);
                    mDeadlines.removeCallbacks(expired);
                    return;
                }
                if (SystemClock.uptimeMillis() >= deadline) { expired.run(); return; }
                IBinder service = mService;
                if (service == null) {
                    bindIfNecessary();
                    mWorker.postDelayed(this, 100);
                    return;
                }
                try {
                    activeUser(service, userId);
                    if (future.isDone() || operation != null && (operation.cancelled || operation.done.get())) {
                        future.cancel(false);
                        return;
                    }
                    T result = call.run(service);
                    future.complete(result);
                } catch (Exception error) {
                    Log.w(TAG, "Legacy face IPC failed", error);
                    future.completeExceptionally(error);
                    if (operation != null) operation.error(1);
                    if (error instanceof android.os.DeadObjectException) disconnected(service);
                } finally { if (future.isDone()) mDeadlines.removeCallbacks(expired); }
            }
        });
        return future;
    }

    private <T> T synchronous(RemoteCall<T> call) throws RemoteException {
        if (Looper.myLooper() == Looper.getMainLooper() || Looper.myLooper() == mWorker.getLooper()) {
            throw new RemoteException("Synchronous legacy face IPC on a non-blocking thread");
        }
        try { return submit(mCurrentUserId, null, call).get(COLD_BIND_TIMEOUT_MS + 200, TimeUnit.MILLISECONDS); }
        catch (InterruptedException error) {
            Thread.currentThread().interrupt();
            throw new RemoteException("Interrupted legacy face IPC");
        } catch (Exception error) { throw new RemoteException("Legacy face service unavailable: " + error.getClass().getSimpleName()); }
    }

    private final class Operation {
        final int userId = mCurrentUserId;
        final HidlToAidlCallbackConverter callback = mCallback;
        final int kind;
        final IBinder token = new PrivacyToken(this);
        final AtomicBoolean done = new AtomicBoolean();
        volatile boolean cancelled;
        final Set<Integer> expected = new LinkedHashSet<>();
        final ArrayList<Integer> removed = new ArrayList<>();
        final Receiver receiver = new Receiver(this);
        final Runnable timeout = () -> error(3);
        Operation(int kind, long duration) {
            this.kind = kind;
            mDeadlines.postDelayed(timeout, duration + (mService == null ? COLD_BIND_TIMEOUT_MS : 0));
        }
        boolean finish() {
            if (!done.compareAndSet(false, true)) return false;
            mDeadlines.removeCallbacks(timeout);
            synchronized (S10FaceHal.this) { if (mOperation == this) mOperation = null; }
            return true;
        }
        void error(int error) {
            mDeadlines.post(() -> {
                if (!finish()) return;
                int result = cancelled ? 5 : error;
                if (result == 3 || result == 1) stopRemote(this);
                if (callback == null) return;
                if (result == 10001) callback.mAidlResponseHandler.onLockoutTimed(30000);
                else if (result == 10002) callback.mAidlResponseHandler.onLockoutPermanent();
                else callback.onError(userId, frameworkError(result), vendorError(result));
            });
        }
    }

    static boolean canQueryCameraPrivacy(int callerUid, int serviceUid, boolean active) {
        return active && serviceUid >= 0 && callerUid == serviceUid;
    }

    static boolean cameraPrivacyBlocked(SensorPrivacyManager privacy) {
        return privacy == null || privacy.isAllSensorPrivacyEnabled()
                || privacy.areAnySensorPrivacyTogglesEnabled(2);
    }

    /** Operation-scoped read-only capability; never published in ServiceManager. */
    private final class PrivacyToken extends Binder {
        private final Operation operation;
        PrivacyToken(Operation operation) { this.operation = operation; attachInterface(null, PRIVACY); }
        @Override protected boolean onTransact(int code, Parcel data, Parcel reply, int flags) throws RemoteException {
            if (code != QUERY_CAMERA_PRIVACY) return super.onTransact(code, data, reply, flags);
            if (reply == null || (flags & IBinder.FLAG_ONEWAY) != 0) return false;
            if (!canQueryCameraPrivacy(Binder.getCallingUid(), mServiceUid,
                    mOperation == operation && !operation.cancelled && !operation.done.get())) {
                throw new SecurityException("Untrusted or expired face privacy capability");
            }
            data.enforceInterface(PRIVACY);
            long identity = Binder.clearCallingIdentity();
            boolean blocked = true;
            try {
                blocked = cameraPrivacyBlocked(mContext.getSystemService(SensorPrivacyManager.class));
            } catch (RuntimeException error) {
                Log.w(TAG, "Camera privacy unavailable; blocking face operation", error);
            } finally { Binder.restoreCallingIdentity(identity); }
            reply.writeNoException();
            reply.writeInt(blocked ? 1 : 0);
            Log.i(TAG, "Camera privacy checked for face operation: blocked=" + blocked);
            return true;
        }
    }

    private synchronized Operation operation(int kind, long duration) {
        Operation previous = mOperation;
        if (previous != null && !previous.done.get()) {
            previous.cancelled = true;
            previous.error(5);
            stopRemote(previous);
        }
        Operation operation = new Operation(kind, duration);
        mOperation = operation;
        return operation;
    }

    private final class Receiver extends Binder {
        final Operation operation;
        Receiver(Operation operation) { this.operation = operation; attachInterface(null, RECEIVER); }
        @Override protected boolean onTransact(int code, Parcel data, Parcel reply, int flags) throws RemoteException {
            if (code == INTERFACE_TRANSACTION) { if (reply != null) reply.writeString(RECEIVER); return true; }
            if (code < 1 || code > 7) return super.onTransact(code, data, reply, flags);
            if (Binder.getCallingUid() != mServiceUid) throw new SecurityException("Untrusted legacy face callback");
            data.enforceInterface(RECEIVER);
            if (code == 7) { data.readInt(); data.readString(); return true; }
            long deviceId = data.readLong();
            switch (code) {
                case 1: {
                    int faceId = data.readInt(); data.readInt(); int progress = data.readInt();
                    mDeadlines.post(() -> {
                        if (operation.cancelled || operation.done.get() || operation.callback == null) return;
                        // Stock IFaceServiceReceiver reports completed percent; AIDL expects remaining.
                        if (progress < 0 || progress > 100) { operation.error(2); return; }
                        int remaining = 100 - progress;
                        if (remaining == 0 && !operation.finish()) return;
                        operation.callback.mAidlResponseHandler.onEnrollmentProgress(faceId, remaining);
                    });
                    break;
                }
                case 2: {
                    int acquired = data.readInt(); data.readString();
                    mDeadlines.post(() -> acquired(operation, acquired));
                    break;
                }
                case 3: {
                    int user = data.readInt(); data.readInt(); // userId, isStrongBiometric (legacy API)
                    int faceId = 0;
                    if (data.readInt() != 0) {
                        data.readString(); data.readInt(); faceId = data.readInt(); data.readLong();
                    }
                    byte[] token = data.createByteArray();
                    final int id = faceId;
                    final ArrayList<Byte> hat = bytes(token != null && token.length == 69 ? token : new byte[0]);
                    mDeadlines.post(() -> {
                        if (operation.cancelled) return;
                        if (user != operation.userId || id <= 0) { operation.error(2); return; }
                        if (operation.callback == null || !operation.finish()) return;
                        // Never manufacture a HAT. The S10 sensor remains a weak biometric.
                        operation.callback.onAuthenticated(deviceId, id, user, hat);
                    });
                    break;
                }
                case 4:
                    mDeadlines.post(() -> {
                        if (!operation.cancelled && !operation.done.get() && operation.callback != null) {
                            operation.callback.onAuthenticated(deviceId, 0, operation.userId, new ArrayList<Byte>());
                        }
                    });
                    break;
                case 5: { int error = data.readInt(); data.readString(); operation.error(error); break; }
                case 6: {
                    int faceId = data.readInt(); data.readInt();
                    mDeadlines.post(() -> {
                        if (operation.cancelled || operation.done.get() || !operation.expected.remove(faceId)) return;
                        operation.removed.add(faceId);
                        if (operation.expected.isEmpty() && operation.finish() && operation.callback != null) {
                            operation.callback.onRemoved(operation.userId, operation.removed);
                        } else if (!operation.done.get()) removeNext(operation);
                    });
                    break;
                }
                default: return false;
            }
            return true; // Receiver transactions are one-way in the stock AIDL.
        }
    }

    static int frameworkError(int error) {
        if (error == 10003 || error == 10005 || error == 100003) return 1;
        if (error == 10) return 10;
        return error >= 1 && error <= 9 ? error : 8;
    }
    static int vendorError(int error) { return frameworkError(error) == 8 && error != 8 ? error : 0; }
    static int frameworkAcquired(int acquired) {
        switch (acquired) {
            case 0: return 0;
            case 1: case 3: return 1;
            case 2: return 11;
            case 5: return 4; // Legacy TOO_BIG -> AOSP TOO_CLOSE.
            case 6: return 5; // Legacy TOO_SMALL -> AOSP TOO_FAR.
            case 7: return 10;
            case 1015: return 3;
            default: return 22;
        }
    }
    private void acquired(Operation operation, int acquired) {
        if (operation.cancelled || operation.done.get() || operation.callback == null || acquired == 2001) return;
        final int standard = frameworkAcquired(acquired);
        final int vendor = standard == 22 ? acquired : 0;
        operation.callback.mAidlResponseHandler.handleResponse(AcquisitionClient.class,
                client -> ((AcquisitionClient) client).onAcquired(standard, vendor), null);
    }
    private static ArrayList<Byte> bytes(byte[] bytes) {
        ArrayList<Byte> result = new ArrayList<>(bytes.length);
        for (byte value : bytes) result.add(value);
        return result;
    }
    private static byte[] byteArray(ArrayList bytes) {
        byte[] result = new byte[bytes == null ? 0 : bytes.size()];
        for (int i = 0; i < result.length; i++) result[i] = (Byte) bytes.get(i);
        return result;
    }
    private static OptionalUint64 optional(long value, int status) {
        OptionalUint64 result = new OptionalUint64(); result.value = value; result.status = status; return result;
    }
    private Bundle attributes(Surface surface, int mode) {
        Bundle result = new Bundle();
        result.putBoolean("s10_headless", true);
        result.putInt("security_level", mode);
        if (surface != null) result.putParcelable("s10_preview_surface", surface);
        return result;
    }
    private ArrayList<Integer> enrolled(IBinder service, int userId) throws RemoteException {
        return ipc(service, 7, p -> { p.writeInt(userId); p.writeString("android"); }, p -> {
            int count = p.readInt();
            if (count < -1 || count > 64) throw new IllegalArgumentException("Invalid face list length");
            ArrayList<Integer> ids = new ArrayList<>();
            for (int i = 0; i < count; i++) {
                if (p.readInt() == 0) continue;
                p.readString(); p.readInt(); int id = p.readInt(); p.readLong();
                if (id > 0) ids.add(id);
            }
            return ids;
        });
    }

    @Override public OptionalUint64 generateChallenge() throws RemoteException {
        try { return optional(synchronous(s -> ipc(s, 9, p -> p.writeStrongBinder(mClientToken), Parcel::readLong)), 0); }
        catch (RemoteException error) { failCurrent(1); throw error; }
    }
    @Override public int revokeChallenge() throws RemoteException {
        return synchronous(s -> ipc(s, 10, p -> p.writeStrongBinder(mClientToken), Parcel::readInt));
    }
    @Override public int setActiveUser(int userId, String ignoredStorePath) {
        if (userId < 0) return 1;
        mCurrentUserId = userId;
        return 0; // Each subsequent request executes transaction 16 before its own IPC.
    }
    @Override public int enumerate() {
        Operation op = operation(4, 6000);
        submit(op.userId, op, s -> {
            ArrayList<Integer> ids = enrolled(s, op.userId);
            mDeadlines.post(() -> { if (op.finish() && op.callback != null) op.callback.onEnumerate(op.userId, ids); });
            return null;
        });
        return 0;
    }
    @Override public int enroll(ArrayList hat, ArrayList disabledFeatures) {
        Operation op = operation(1, 90000);
        byte[] token = byteArray(hat);
        Surface surface = consumePendingPreviewSurface();
        if (token.length != 69) { op.error(2); return 0; }
        // The legacy HAL cannot honour modern attention/diversity feature requests.
        if (disabledFeatures != null && !disabledFeatures.isEmpty()) {
            Log.i(TAG, "Legacy face enrolment has no configurable attention/diversity feature");
        }
        Bundle attr = attributes(surface, 0);
        submit(op.userId, op, s -> ipc(s, 3, p -> {
            p.writeStrongBinder(op.token); p.writeStrongBinder(null);
            p.writeInt(0); p.writeInt(0); p.writeInt(0); p.writeInt(0);
            p.writeByteArray(token); p.writeInt(op.userId); p.writeStrongBinder(op.receiver);
            p.writeInt(0); p.writeString("android"); p.writeInt(1); attr.writeToParcel(p, 0);
        }, p -> null));
        return 0;
    }
    @Override public int authenticate(long operationId) { return authenticate(operationId, 0, new ArrayList()); }
    @Override public int sehAuthenticate(long operationId, int mode, ArrayList data) { return authenticate(operationId, mode, data); }
    @Override public int sehAuthenticateForIssuance(long operationId, int mode, ArrayList data, boolean preview) {
        return authenticate(operationId, mode, data);
    }
    private int authenticate(long operationId, int mode, ArrayList data) {
        Operation op = operation(2, 65000);
        Bundle attr = attributes(consumePendingPreviewSurface(), mode);
        byte[] fido = byteArray(data);
        submit(op.userId, op, s -> ipc(s, 1, p -> {
            p.writeStrongBinder(op.token); p.writeStrongBinder(null);
            p.writeInt(0); p.writeInt(0); p.writeInt(0); p.writeInt(0);
            p.writeLong(operationId); p.writeInt(op.userId); p.writeStrongBinder(op.receiver);
            p.writeInt(0); p.writeString("android"); p.writeInt(1); attr.writeToParcel(p, 0); p.writeByteArray(fido);
        }, p -> null));
        return 0;
    }
    @Override public int remove(int faceId) {
        Operation op = operation(3, 15000);
        submit(op.userId, op, s -> {
            ArrayList<Integer> ids = faceId == 0 ? enrolled(s, op.userId) : new ArrayList<>(Arrays.asList(faceId));
            mDeadlines.post(() -> {
                if (op.done.get()) return;
                op.expected.addAll(ids);
                if (ids.isEmpty()) {
                    if (op.finish() && op.callback != null) op.callback.onRemoved(op.userId, ids);
                } else removeNext(op);
            });
            return null;
        });
        return 0;
    }
    private void removeNext(Operation op) {
        int id = op.expected.iterator().next();
        // The legacy service has a single current ClientMonitor. Do not replace
        // a removal with the next one before its callback has acknowledged it.
        submit(op.userId, op, s -> ipc(s, 5, p -> {
            p.writeStrongBinder(op.token); p.writeInt(id); p.writeInt(op.userId); p.writeInt(op.userId);
            p.writeStrongBinder(op.receiver);
        }, p -> null));
    }
    private void stopRemote(Operation op) {
        if (op.kind != 1 && op.kind != 2) return;
        mWorker.post(() -> {
            IBinder service = mService;
            if (service == null) return;
            try {
                ipc(service, op.kind == 1 ? 4 : 2, p -> {
                    p.writeStrongBinder(op.token);
                    if (op.kind != 1) p.writeString("android");
                }, p -> null);
            } catch (Exception error) { Log.w(TAG, "Legacy face cancellation unavailable", error); }
        });
    }
    @Override public int cancel() {
        Operation op = mOperation;
        PENDING_SURFACE.remove();
        if (op == null) return 0;
        op.cancelled = true;
        // Do not make acknowledgement depend on the app's cancellation/wait loop.
        mDeadlines.postDelayed(() -> op.error(5), 100);
        stopRemote(op);
        return 0;
    }
    private void failCurrent(int error) {
        HidlToAidlCallbackConverter cb = mCallback;
        int userId = mCurrentUserId;
        if (cb != null) mDeadlines.post(() -> cb.onError(userId, error, 0));
    }
    @Override public OptionalUint64 getAuthenticatorId() throws RemoteException {
        return optional(synchronous(s -> ipc(s, 13, p -> p.writeString("android"), Parcel::readLong)), 0);
    }
    @Override public int resetLockout(ArrayList hat) {
        byte[] token = byteArray(hat);
        if (token.length != 69) return 1;
        HidlToAidlCallbackConverter cb = mCallback;
        submit(mCurrentUserId, null, s -> ipc(s, 15, p -> p.writeByteArray(token), p -> {
            if (cb != null) mDeadlines.post(() -> cb.mAidlResponseHandler.onLockoutCleared()); return null;
        })).exceptionally(error -> { failCurrent(1); return null; });
        return 0;
    }
    @Override public int setFeature(int feature, boolean enabled, ArrayList hat, int faceId) { return OPERATION_NOT_SUPPORTED; }
    @Override public OptionalBool getFeature(int feature, int faceId) {
        OptionalBool result = new OptionalBool(); result.status = OPERATION_NOT_SUPPORTED; result.value = false; return result;
    }
    @Override public void userActivity() {
        submit(mCurrentUserId, null, s -> ipc(s, 22, p -> {}, p -> p.readInt() != 0))
                .exceptionally(error -> { Log.w(TAG, "Cannot extend legacy authentication", error); return false; });
    }
    @Override public int sehSetRotation(int rotation) {
        // FrCamCtrl derives frame rotation from the display and sensor orientation
        // on every frame; no separate legacy IFaceService rotation transaction exists.
        return rotation >= 0 && rotation < 4 ? 0 : 1;
    }
    @Override public int sehPauseEnrollment() { return request(23); }
    @Override public int sehResumeEnrollment() { return request(24); }
    @Override public void sehOpenTaSession() { request(17); }
    @Override public void sehCloseTaSession() { request(18); }
    @Override public boolean sehIsTaSessionClosed() {
        try { return synchronous(s -> ipc(s, 19, p -> {}, p -> p.readInt() != 0)); }
        catch (RemoteException error) { return true; }
    }
    private int request(int code) {
        try { synchronous(s -> ipc(s, code, p -> {}, p -> null)); return 0; }
        catch (RemoteException error) { Log.w(TAG, "Legacy face control unavailable", error); return 1; }
    }
    @Override public String sehGetEngineVersion() { return "S10 legacy IFaceDaemon"; }
    @Override public String sehGetTaInfo() {
        try { return synchronous(s -> ipc(s, 25, p -> {}, Parcel::readString)); }
        catch (RemoteException error) { return ""; }
    }
    @Override public void sehGetSecurityLevel(vendor.samsung.hardware.biometrics.face.V2_0.ISehBiometricsFace.sehGetSecurityLevelCallback callback) throws RemoteException {
        // Level 2 is the stock S10 weak-face classification. Never advertise strong.
        callback.onValues(0, 2);
    }
    @Override public int sehSetFaceTag(ArrayList data) { return OPERATION_NOT_SUPPORTED; }
    @Override public void sehGetFaceTag(vendor.samsung.hardware.biometrics.face.V2_0.ISehBiometricsFace.sehGetFaceTagCallback callback) throws RemoteException {
        // R8 removed onValues from this build's callback interface; its concrete
        // consumer still has it. Report unsupported, not a fabricated face tag.
        try { callback.getClass().getMethod("onValues", int.class, SehFaceTag.class).invoke(callback, OPERATION_NOT_SUPPORTED, new SehFaceTag()); }
        catch (ReflectiveOperationException error) { throw new RemoteException("Unsupported face tag callback"); }
    }
    @Override public OptionalUint64 setCallback(IBiometricsFaceClientCallback callback) {
        if (!(callback instanceof HidlToAidlCallbackConverter)) return optional(0, 1);
        mCallback = (HidlToAidlCallbackConverter) callback;
        return optional(mSensorId + 1L, 0);
    }
    @Override public OptionalUint64 sehSetCallback(vendor.samsung.hardware.biometrics.face.V2_0.ISehBiometricsFaceClientCallback callback) { return setCallback(callback); }
    @Override public OptionalUint64 sehSetCallbackEx(ISehBiometricsFaceClientCallback callback) { return setCallback(callback); }
    @Override public IHwBinder asBinder() { return this; }
    @Override public IHwInterface queryLocalInterface(String descriptor) { return interfaceChain().contains(descriptor) ? this : null; }
    @Override public ArrayList<String> interfaceChain() { return new ArrayList<>(Arrays.asList(V3, V2, V1, BASE)); }
    @Override public String interfaceDescriptor() { return V3; }
    @Override public void debug(NativeHandle handle, ArrayList options) { }
    @Override public DebugInfo getDebugInfo() {
        DebugInfo result = new DebugInfo(); result.pid = android.os.Process.myPid(); result.ptr = 0; result.arch = 0; return result;
    }
    @Override public ArrayList<byte[]> getHashChain() {
        String[] hashes = {
            "c32e54f8ed166da9fcedffd7aed62633ef1008053707d45d923c73ae6d4da981",
            "081c60bc9bf7b05f35d5478bc26bc16da180fddf77874036760c4f6cf27eea44",
            "e18ff318f3fc43db37f554696dc4e551abb9b119bde53950f73e28ce33a97a40",
            "ec7fd79ed02dfa85bc499426adae3ebe23ef0524f3cd6957139324b83b18ca4c"};
        ArrayList<byte[]> result = new ArrayList<>();
        for (String hash : hashes) {
            byte[] value = new byte[32];
            for (int i = 0; i < 32; i++) value[i] = (byte) Integer.parseInt(hash.substring(i * 2, i * 2 + 2), 16);
            result.add(value);
        }
        return result;
    }
    @Override public void setHALInstrumentation() { }
    @Override public void ping() { }
    @Override public void notifySyspropsChanged() { HwBinder.enableInstrumentation(); }
    @Override public synchronized boolean linkToDeath(IHwBinder.DeathRecipient recipient, long cookie) { mRecipients.put(recipient, cookie); return true; }
    @Override public synchronized boolean unlinkToDeath(IHwBinder.DeathRecipient recipient) { return mRecipients.remove(recipient) != null; }
    @Override public void onTransact(int code, HwParcel request, HwParcel reply, int flags) {
        // This object is a local system_server adapter, not an exported vendor HAL.
        if ((flags & 1) == 0) { reply.writeStatus(-32); reply.send(); }
    }
}
