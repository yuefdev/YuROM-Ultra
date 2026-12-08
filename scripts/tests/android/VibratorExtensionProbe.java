import android.os.IBinder;
import android.os.Parcel;

public final class VibratorExtensionProbe {
    private static int query(IBinder service, int transaction) throws Exception {
        Parcel data = Parcel.obtain();
        Parcel reply = Parcel.obtain();
        try {
            data.writeInterfaceToken(service.getInterfaceDescriptor());
            if (!service.transact(transaction, data, reply, 0)) throw new AssertionError("Unsupported transaction " + transaction);
            reply.readException();
            return reply.readInt();
        } finally {
            data.recycle();
            reply.recycle();
        }
    }

    public static void main(String[] args) throws Exception {
        IBinder vibrator = (IBinder) Class.forName("android.os.ServiceManager")
                .getMethod("getService", String.class).invoke(null, "android.hardware.vibrator.IVibrator/default");
        if (vibrator == null) throw new AssertionError("No AIDL vibrator");
        IBinder extension = (IBinder) IBinder.class.getMethod("getExtension").invoke(vibrator);
        if (extension == null) throw new AssertionError("No Samsung extension");
        String descriptor = extension.getInterfaceDescriptor();
        if (!descriptor.equals("vendor.samsung.hardware.vibrator.ISehVibrator")) throw new AssertionError(descriptor);
        int version = query(extension, 0x00ffffff);
        if (version != 5) throw new AssertionError("Samsung extension version=" + version);
        // Transaction 4 is the shipped V5 interface's read-only supportsHapticEngine query.
        System.out.println("VIBRATOR_EXTENSION_PROBE version=" + version + " hapticEngine=" + (query(extension, 4) != 0));
    }
}
