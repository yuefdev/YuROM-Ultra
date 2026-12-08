import java.lang.reflect.Method;

public final class DisplayFeatureProbe {
    public static void main(String[] args) throws Exception {
        if (args.length != 2) throw new IllegalArgumentException("Expected HFR mode and refresh-rate values");
        int expectedMode = Integer.parseInt(args[0]);
        Class<?> display = Class.forName("com.samsung.android.settings.display.SecDisplayUtils");
        Method mode = display.getMethod("getHighRefreshRateSeamlessType", int.class);
        Method rates = display.getMethod("getHighRefreshRateSupportedValues", int.class);
        for (int id : new int[] {-1, 0, 999}) {
            int actualMode = (Integer) mode.invoke(null, id);
            String actualRates = String.join(",", (String[]) rates.invoke(null, id));
            if (actualMode != expectedMode || !actualRates.equals(args[1])) {
                throw new AssertionError("display=" + id + " mode=" + actualMode + " rates=" + actualRates);
            }
        }
        if ((Integer) mode.invoke(null, 1) != 0) throw new AssertionError("Sub-display mode changed");
        System.out.println("DISPLAY_FEATURE_PROBE_PASS main-display-cases=3 sub-display-mode=0");
    }
}
