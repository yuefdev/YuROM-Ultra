// SPDX-License-Identifier: GPL-3.0-or-later
package com.yurom.updater.core;

import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.Locale;
import java.util.Map;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Pure-Java device & YuROM build identification with legacy R37 r6 fallback.
 * Reads ro.product.vendor.model first (immune to PIF spoofing) and hashes
 * /system/framework/artisan-control-broker.jar when ro.yurom.release_id is absent.
 */
public final class DeviceIdentity {
    public static final String BROKER_JAR_PATH = "/system/framework/artisan-control-broker.jar";
    public static final String BRAND_JSON_PATH = "/system/etc/yurom-brand.json";

    public static final String MODEL_S10E = "SM-G970F";
    public static final String MODEL_S10 = "SM-G973F";
    public static final String MODEL_S10P = "SM-G975F";

    public static final String CODENAME_S10E = "beyond0lte";
    public static final String CODENAME_S10 = "beyond1lte";
    public static final String CODENAME_S10P = "beyond2lte";

    // Verified R37 r6 SHA-256 digests of /system/framework/artisan-control-broker.jar
    public static final String R37_R6_BROKER_SHA256_G970F =
            "a52d3ec8ddbf06f2057470ca83c34e7c8cc6e312674fd8e703f2b668e3f281c7";
    public static final String R37_R6_BROKER_SHA256_G973F =
            "214f2107749873467b26813d9457017db7bbe0c5513906d5df07c19956ef0332";
    public static final String R37_R6_BROKER_SHA256_G975F =
            "5add08b04488e9196a76aeded3e2ad32117b0ab430efdbaa8dea3f8dbafc9935";

    private static final Map<String, String> MODEL_TO_CODENAME;
    private static final Map<String, String> CODENAME_TO_MODEL;
    private static final Map<String, String> R37_R6_BROKER_HASH_TO_MODEL;
    private static final Pattern RELEASE_REV_PATTERN =
            Pattern.compile("r(\\d+)(?:[-_.]r(\\d+))?", Pattern.CASE_INSENSITIVE);

    static {
        Map<String, String> m2c = new LinkedHashMap<>();
        m2c.put(MODEL_S10E, CODENAME_S10E);
        m2c.put(MODEL_S10, CODENAME_S10);
        m2c.put(MODEL_S10P, CODENAME_S10P);
        MODEL_TO_CODENAME = Collections.unmodifiableMap(m2c);

        Map<String, String> c2m = new LinkedHashMap<>();
        c2m.put("beyond0", MODEL_S10E);
        c2m.put("beyond0lte", MODEL_S10E);
        c2m.put("beyond0ltexx", MODEL_S10E);
        c2m.put("beyond1", MODEL_S10);
        c2m.put("beyond1lte", MODEL_S10);
        c2m.put("beyond1ltexx", MODEL_S10);
        c2m.put("beyond2", MODEL_S10P);
        c2m.put("beyond2lte", MODEL_S10P);
        c2m.put("beyond2ltexx", MODEL_S10P);
        CODENAME_TO_MODEL = Collections.unmodifiableMap(c2m);

        Map<String, String> bh = new LinkedHashMap<>();
        bh.put(R37_R6_BROKER_SHA256_G970F, MODEL_S10E);
        bh.put(R37_R6_BROKER_SHA256_G973F, MODEL_S10);
        bh.put(R37_R6_BROKER_SHA256_G975F, MODEL_S10P);
        R37_R6_BROKER_HASH_TO_MODEL = Collections.unmodifiableMap(bh);
    }

    public interface SystemProbe {
        String getProp(String key);
        String readFileText(String path);
        String sha256File(String path);
        String buildModelFallback();
    }

    public static final class DeviceInfo {
        public final String model;
        public final String codename;
        public final String marketingName;
        public final boolean supportedS10;
        public final String romName;
        public final String romVersion;
        public final String revision;
        public final String releaseId;
        public final int versionCode;
        public final long buildDateUtc;
        public final String androidRelease;
        public final int sdkInt;
        public final String oneUiVersion;
        public final String securityPatch;
        public final String displayId;
        public final boolean detectedViaLegacyBrokerHash;

        public DeviceInfo(
                String model,
                String codename,
                String marketingName,
                boolean supportedS10,
                String romName,
                String romVersion,
                String revision,
                String releaseId,
                int versionCode,
                long buildDateUtc,
                String androidRelease,
                int sdkInt,
                String oneUiVersion,
                String securityPatch,
                String displayId,
                boolean detectedViaLegacyBrokerHash) {
            this.model = model;
            this.codename = codename;
            this.marketingName = marketingName;
            this.supportedS10 = supportedS10;
            this.romName = romName;
            this.romVersion = romVersion;
            this.revision = revision;
            this.releaseId = releaseId;
            this.versionCode = versionCode;
            this.buildDateUtc = buildDateUtc;
            this.androidRelease = androidRelease;
            this.sdkInt = sdkInt;
            this.oneUiVersion = oneUiVersion;
            this.securityPatch = securityPatch;
            this.displayId = displayId;
            this.detectedViaLegacyBrokerHash = detectedViaLegacyBrokerHash;
        }

        public String formattedRomLine() {
            StringBuilder sb = new StringBuilder();
            sb.append(romName);
            if (!romVersion.isEmpty()) {
                sb.append(' ').append(romVersion.toUpperCase(Locale.ROOT).replace('-', ' '));
            }
            if (!revision.isEmpty() && !romVersion.toLowerCase(Locale.ROOT).endsWith(revision.toLowerCase(Locale.ROOT))) {
                sb.append(' ').append(revision);
            }
            return sb.toString().trim();
        }
    }

    private DeviceIdentity() {}

    public static String modelToCodename(String model) {
        if (model == null) return "";
        String norm = model.trim().toUpperCase(Locale.ROOT);
        String c = MODEL_TO_CODENAME.get(norm);
        return c != null ? c : "";
    }

    public static String codenameToModel(String codename) {
        if (codename == null) return "";
        String norm = codename.trim().toLowerCase(Locale.ROOT);
        String m = CODENAME_TO_MODEL.get(norm);
        return m != null ? m : "";
    }

    public static String marketingNameForModel(String model) {
        if (MODEL_S10E.equals(model)) return "Galaxy S10e";
        if (MODEL_S10.equals(model)) return "Galaxy S10";
        if (MODEL_S10P.equals(model)) return "Galaxy S10+";
        return model == null ? "" : model;
    }

    public static String normalizeModelCandidate(String candidate) {
        if (candidate == null) return "";
        String trimmed = candidate.trim();
        if (trimmed.isEmpty()) return "";
        String upper = trimmed.toUpperCase(Locale.ROOT);
        if (MODEL_TO_CODENAME.containsKey(upper)) {
            return upper;
        }
        String fromCode = codenameToModel(trimmed);
        if (!fromCode.isEmpty()) {
            return fromCode;
        }
        return "";
    }

    public static int parseVersionCode(String versionCodeProp, String releaseId, String version, String revision) {
        if (versionCodeProp != null && !versionCodeProp.trim().isEmpty()) {
            try {
                int parsed = Integer.parseInt(versionCodeProp.trim());
                if (parsed > 0) return parsed;
            } catch (NumberFormatException ignored) {}
        }
        String combined = (releaseId != null && !releaseId.isEmpty())
                ? releaseId
                : ((version == null ? "" : version) + "-" + (revision == null ? "" : revision));
        String lower = combined.toLowerCase(Locale.ROOT);
        if (lower.contains("v35-beta")) {
            return 35000;
        }
        Matcher m = RELEASE_REV_PATTERN.matcher(lower);
        if (m.find()) {
            int majorR = Integer.parseInt(m.group(1));
            int minorR = m.group(2) != null ? Integer.parseInt(m.group(2)) : 0;
            if (minorR == 0 && revision != null && revision.toLowerCase(Locale.ROOT).startsWith("r")) {
                try {
                    minorR = Integer.parseInt(revision.substring(1).trim());
                } catch (NumberFormatException ignored) {}
            }
            return majorR * 1000 + minorR;
        }
        return 0;
    }

    private static String formatOneUi(String raw) {
        if (raw == null || raw.trim().isEmpty()) return "";
        String t = raw.trim();
        try {
            int num = Integer.parseInt(t);
            if (num >= 10000) {
                int major = num / 10000;
                int minor = (num % 10000) / 100;
                return major + "." + minor;
            }
        } catch (NumberFormatException ignored) {}
        return t;
    }

    private static String safeProp(SystemProbe probe, String key) {
        String v = probe.getProp(key);
        return v == null ? "" : v.trim();
    }

    public static DeviceInfo detect(SystemProbe probe) {
        Map<String, Object> brandJson = null;
        String brandRaw = probe.readFileText(BRAND_JSON_PATH);
        if (brandRaw != null && !brandRaw.trim().isEmpty()) {
            try {
                brandJson = MiniJson.parseObject(brandRaw);
            } catch (RuntimeException ignored) {
                brandJson = null;
            }
        }

        String[] modelSources = new String[] {
            safeProp(probe, "ro.product.vendor.model"),
            safeProp(probe, "ro.product.system.model"),
            MiniJson.optString(brandJson, "model", ""),
            safeProp(probe, "ro.product.vendor.device"),
            safeProp(probe, "ro.product.vendor.name"),
            safeProp(probe, "ro.product.system.device"),
            probe.buildModelFallback()
        };

        String resolvedModel = "";
        for (String cand : modelSources) {
            String norm = normalizeModelCandidate(cand);
            if (!norm.isEmpty()) {
                resolvedModel = norm;
                break;
            }
        }
        boolean supportedS10 = !resolvedModel.isEmpty();
        if (!supportedS10) {
            for (String cand : modelSources) {
                if (cand != null && !cand.trim().isEmpty()) {
                    resolvedModel = cand.trim();
                    break;
                }
            }
            if (resolvedModel.isEmpty()) resolvedModel = "UNKNOWN";
        }
        String codename = modelToCodename(resolvedModel);
        if (codename.isEmpty()) {
            codename = safeProp(probe, "ro.product.vendor.device");
            if (codename.isEmpty()) codename = safeProp(probe, "ro.product.system.device");
        }

        String romName = safeProp(probe, "ro.yurom.name");
        if (romName.isEmpty()) romName = MiniJson.optString(brandJson, "name", "YuROM Ultra");

        String romVersion = safeProp(probe, "ro.yurom.version");
        if (romVersion.isEmpty()) romVersion = MiniJson.optString(brandJson, "version", "");

        String revision = safeProp(probe, "ro.yurom.revision");
        if (revision.isEmpty()) revision = MiniJson.optString(brandJson, "revision", "");

        String releaseId = safeProp(probe, "ro.yurom.release_id");
        if (releaseId.isEmpty()) releaseId = MiniJson.optString(brandJson, "release_id", "");

        String versionCodeProp = safeProp(probe, "ro.yurom.version_code");
        if (versionCodeProp.isEmpty() && brandJson != null && brandJson.containsKey("version_code")) {
            long vc = MiniJson.optLong(brandJson, "version_code", 0L);
            if (vc > 0) versionCodeProp = String.valueOf(vc);
        }

        String androidRelease = safeProp(probe, "ro.build.version.release");
        int sdkInt = 0;
        String sdkStr = safeProp(probe, "ro.build.version.sdk");
        try { if (!sdkStr.isEmpty()) sdkInt = Integer.parseInt(sdkStr); } catch (NumberFormatException ignored) {}

        String oneUi = formatOneUi(safeProp(probe, "ro.build.version.oneui"));
        String securityPatch = safeProp(probe, "ro.build.version.security_patch");
        String displayId = safeProp(probe, "ro.build.display.id");

        long buildDateUtc = 0L;
        String yuromDate = safeProp(probe, "ro.yurom.build_date_utc");
        if (yuromDate.isEmpty()) yuromDate = safeProp(probe, "ro.build.date.utc");
        try { if (!yuromDate.isEmpty()) buildDateUtc = Long.parseLong(yuromDate); } catch (NumberFormatException ignored) {}

        int versionCode;
        boolean detectedViaBrokerHash = false;

        if (!releaseId.isEmpty()) {
            versionCode = parseVersionCode(versionCodeProp, releaseId, romVersion, revision);
        } else {
            boolean isLegacyR37 = sdkInt == 37
                    && ("v35-r37".equals(romVersion) || "v35-family-r31-test5".equals(romVersion));
            if (isLegacyR37) {
                romVersion = "v35-r37";
                String brokerHash = probe.sha256File(BROKER_JAR_PATH);
                if (brokerHash != null) {
                    brokerHash = brokerHash.trim().toLowerCase(Locale.ROOT);
                }
                if (brokerHash != null && R37_R6_BROKER_HASH_TO_MODEL.containsKey(brokerHash)) {
                    revision = "r6";
                    releaseId = "v35-r37-r6";
                    versionCode = 37006;
                    detectedViaBrokerHash = true;
                } else {
                    revision = "r1";
                    releaseId = "v35-r37-r1";
                    versionCode = 37001;
                }
            } else if ("v35-beta".equalsIgnoreCase(romVersion)
                    || displayId.toLowerCase(Locale.ROOT).contains("v35-beta")) {
                romVersion = "v35-beta";
                releaseId = "v35-beta";
                versionCode = 35000;
            } else {
                versionCode = parseVersionCode(versionCodeProp, releaseId, romVersion, revision);
                if (releaseId.isEmpty() && !romVersion.isEmpty()) {
                    releaseId = revision.isEmpty() ? romVersion : (romVersion + "-" + revision);
                }
            }
        }

        return new DeviceInfo(
                resolvedModel,
                codename,
                marketingNameForModel(resolvedModel),
                supportedS10,
                romName,
                romVersion,
                revision,
                releaseId,
                versionCode,
                buildDateUtc,
                androidRelease,
                sdkInt,
                oneUi,
                securityPatch,
                displayId,
                detectedViaBrokerHash);
    }
}
