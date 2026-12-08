/* SPDX-License-Identifier: GPL-3.0-or-later */
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.util.Objects;

/** Exercises the real platform conversion without making any radio requests. */
public final class RilProfileProbe {
    private static Object set(Object builder, String name, Class<?> type, Object value) throws Exception {
        return builder.getClass().getMethod(name, type).invoke(builder, value);
    }

    public static void main(String[] args) throws Exception {
        Class<?> profileClass = Class.forName("android.telephony.data.DataProfile");
        Class<?> builderClass = Class.forName("android.telephony.data.DataProfile$Builder");
        Class<?> utils = Class.forName("com.android.internal.telephony.RILUtils");
        if (args.length == 1) {
            // The original telephony jar is on BOOTCLASSPATH; explicitly load the candidate for pre-install proof.
            Object loader = Class.forName("dalvik.system.DexClassLoader")
                    .getConstructor(String.class, String.class, String.class, ClassLoader.class)
                    .newInstance(args[0], null, null, RilProfileProbe.class.getClassLoader());
            Method find = Class.forName("dalvik.system.BaseDexClassLoader").getDeclaredMethod("findClass", String.class);
            find.setAccessible(true);
            utils = (Class<?>) find.invoke(loader, "com.android.internal.telephony.RILUtils");
        }
        Method convert = utils.getMethod("convertToHalDataProfileWithCid14", profileClass);
        Method baseline = utils.getMethod("convertToHalDataProfile14", profileClass);
        Method newer = utils.getMethod("convertToHalDataProfileWithCid15", profileClass);
        Method cidSetter = profileClass.getMethod("setCid", int.class);
        int checked = 0;
        for (int profileId : new int[] {2, 0, 5, 1001, -1}) {
            for (int cid : new int[] {2, 1, 0, -1, 15}) {
                Object builder = builderClass.getConstructor().newInstance();
                set(builder, "setProfileId", int.class, profileId);
                set(builder, "setApn", String.class, "ims");
                set(builder, "setProtocolType", int.class, 2);
                set(builder, "setRoamingProtocolType", int.class, 2);
                set(builder, "setAuthType", int.class, 0);
                set(builder, "setUserName", String.class, "");
                set(builder, "setPassword", String.class, "");
                set(builder, "setSupportedApnTypesBitmask", int.class, 64);
                set(builder, "setMtuV4", int.class, 1440);
                set(builder, "setMtuV6", int.class, 1460);
                set(builder, "enable", boolean.class, true);
                set(builder, "setPersistent", boolean.class, true);
                Object profile = builderClass.getMethod("build").invoke(builder);
                cidSetter.invoke(profile, cid);
                Object hal = convert.invoke(null, profile);
                int actual = hal.getClass().getField("profileId").getInt(hal);
                System.out.println("HIDL14 profile=" + profileId + " cid=" + cid + " result=" + actual);
                if (actual != profileId) {
                    throw new AssertionError("Legacy RIL receives encoded profile " + actual + " instead of " + profileId);
                }
                Object reference = baseline.invoke(null, profile);
                for (Field field : hal.getClass().getFields()) {
                    if (!field.getName().equals("profileId") && !Objects.equals(field.get(hal), field.get(reference))) {
                        throw new AssertionError("Unrelated profile field changed: " + field.getName());
                    }
                }
                Object hal15 = newer.invoke(null, profile);
                int expected15 = cid > 0 ? (Math.max(profileId, 0) | (cid << 11) | (profileId < 0 ? 2047 : 0)) : profileId;
                if (hal15.getClass().getField("profileId").getInt(hal15) != expected15) {
                    throw new AssertionError("Unrelated HIDL15 conversion changed");
                }
                checked++;
            }
        }
        System.out.println("PASS_REAL_PLATFORM_RIL_PROFILE_CASES=" + checked);
    }
}
