/* SPDX-License-Identifier: GPL-3.0-or-later */
import android.graphics.Bitmap;
import android.media.MediaMetadataRetriever;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Method;

/** Exercise explicit frame colour selection and its legacy Samsung Java API. */
public final class MediaRetrieverCompatProbe {
    public static void main(String[] args) throws Exception {
        android.os.Looper.prepareMainLooper();
        Class.forName("android.app.ActivityThread").getMethod("systemMain").invoke(null);
        boolean nativeOnly = args.length == 2 && args[1].equals("native");
        Method method = nativeOnly
                ? MediaMetadataRetriever.class.getMethod("getFrameAtTime", long.class,
                        int.class, MediaMetadataRetriever.BitmapParams.class)
                : MediaMetadataRetriever.class.getMethod("semGetFrameAtTime", long.class, int.class, int.class);
        method.setAccessible(true);
        try (MediaMetadataRetriever retriever = new MediaMetadataRetriever()) {
            retriever.setDataSource(args[0]);
            for (int option = 0; option <= 3; option++) {
                for (int colour = 0; colour <= 1; colour++) {
                    Bitmap.Config expected = colour == 0 ? Bitmap.Config.RGB_565 : Bitmap.Config.ARGB_8888;
                    MediaMetadataRetriever.BitmapParams params = new MediaMetadataRetriever.BitmapParams();
                    params.setPreferredConfig(expected);
                    Bitmap bitmap = (Bitmap) (nativeOnly
                            ? method.invoke(retriever, 1000000L, option, params)
                            : method.invoke(retriever, 1000000L, option, colour));
                    if (bitmap == null || bitmap.getWidth() <= 0 || bitmap.getHeight() <= 0)
                        throw new AssertionError("Frame was not decoded");
                    if (bitmap.getConfig() != expected)
                        throw new AssertionError("Unexpected colour format: " + bitmap.getConfig() + " vs " + expected);
                    System.out.println("frame option=" + option + " colour=" + colour + " size="
                            + bitmap.getWidth() + "x" + bitmap.getHeight() + " config=" + bitmap.getConfig());
                    bitmap.recycle();
                }
            }
            if (!nativeOnly) {
                for (int[] invalid : new int[][] {{-1, 0}, {4, 0}, {2, -1}, {2, 2}}) {
                    try {
                        method.invoke(retriever, 1000000L, invalid[0], invalid[1]);
                        throw new AssertionError("Invalid arguments accepted");
                    } catch (InvocationTargetException failure) {
                        if (!(failure.getCause() instanceof IllegalArgumentException)) throw failure;
                    }
                }
            }
        }
        System.out.println(nativeOnly ? "MEDIA_RETRIEVER_MODERN_CONTRACT_PASS" : "MEDIA_RETRIEVER_COMPAT_PASS");
    }
}
