// SPDX-License-Identifier: GPL-3.0-or-later
package com.yurom.updater.core;

import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.regex.Pattern;

/**
 * Schema-1 YuROM OTA manifest parser, validator, version comparator, and release filter.
 * Zero Android dependencies so host JVM tests verify exact parsing behavior directly.
 */
public final class OtaManifest {
    public static final int SCHEMA_VERSION = 1;
    public static final String KIND_HOTFIX_SINGLE = "hotfix-single";
    public static final String KIND_FULL_MULTIPART = "full-multipart";
    public static final String KIND_FULL_ZIP64_BOOTSTRAP = "full-zip64-bootstrap";

    public static final String STAGING_CACHE = "cache";
    public static final String STAGING_EXTERNAL_OR_DATA = "external_or_unencrypted_data";
    public static final long MAX_CACHE_HOTFIX_BYTES = 400L * 1024L * 1024L;

    public static final String CHANNEL_STABLE = "stable";
    public static final String CHANNEL_BETA = "beta";

    private static final Pattern HEX64 = Pattern.compile("^[0-9a-fA-F]{64}$");
    private static final Pattern SAFE_FILENAME = Pattern.compile("^[A-Za-z0-9._-]+$");
    private static final Pattern SAFE_RELEASE_ID = Pattern.compile("^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$");

    public static boolean isValidReleaseId(String id) {
        return id != null && SAFE_RELEASE_ID.matcher(id).matches() && !id.contains("..");
    }

    public static String safeDirSegment(String token) {
        if (token == null) return "release";
        String cleaned = token.trim().replaceAll("[^A-Za-z0-9._-]", "_");
        while (cleaned.contains("..")) {
            cleaned = cleaned.replace("..", "_");
        }
        while (cleaned.startsWith(".") || cleaned.startsWith("-")) {
            cleaned = cleaned.substring(1);
        }
        if (cleaned.length() > 64) {
            cleaned = cleaned.substring(0, 64);
        }
        if (cleaned.isEmpty() || ".".equals(cleaned) || "..".equals(cleaned) || !isValidReleaseId(cleaned)) {
            return "release";
        }
        return cleaned;
    }

    public final int schema;
    public final long generatedUtc;
    public final Map<String, DeviceEntry> devices;

    public OtaManifest(int schema, long generatedUtc, Map<String, DeviceEntry> devices) {
        this.schema = schema;
        this.generatedUtc = generatedUtc;
        this.devices = Collections.unmodifiableMap(devices);
    }

    public static final class DeviceEntry {
        public final String model;
        public final String codename;
        public final List<Release> releases;

        public DeviceEntry(String model, String codename, List<Release> releases) {
            this.model = model;
            this.codename = codename;
            this.releases = Collections.unmodifiableList(releases);
        }
    }

    public static final class ReleaseFile {
        public final String name;
        public final String role;
        public final long bytes;
        public final String sha256;
        public final List<String> urls;

        public ReleaseFile(String name, String role, long bytes, String sha256, List<String> urls) {
            this.name = name;
            this.role = role;
            this.bytes = bytes;
            this.sha256 = sha256.toLowerCase(Locale.ROOT);
            this.urls = Collections.unmodifiableList(urls);
        }
    }

    public static final class AppliedCheck {
        public final String path;
        public final List<String> sha256Any;
        public final String prop;
        public final String propEquals;
        public final Integer propMinInt;

        public AppliedCheck(String path, List<String> sha256Any, String prop, String propEquals, Integer propMinInt) {
            this.path = path;
            this.sha256Any = Collections.unmodifiableList(sha256Any);
            this.prop = prop;
            this.propEquals = propEquals;
            this.propMinInt = propMinInt;
        }
    }

    public interface AppliedCheckEvaluator {
        String sha256File(String path);
        String getProp(String prop);
    }

    public static final class Release {
        public final String id;
        public final int versionCode;
        public final String kind;
        public final String channel;
        public final String rom;
        public final String version;
        public final String revision;
        public final long buildDateUtc;
        public final String securityPatch;
        public final List<String> minInstalledVersions;
        public final List<String> compatibleUpgradeSources;
        public final boolean formatDataRequired;
        public final String recommendedStaging;
        public final boolean orsPostWipeCache;
        public final String installerFile;
        public final List<ReleaseFile> files;
        public final Map<String, String> changelog;
        public final AppliedCheck appliedCheck;

        public Release(
                String id,
                int versionCode,
                String kind,
                String channel,
                String rom,
                String version,
                String revision,
                long buildDateUtc,
                String securityPatch,
                List<String> minInstalledVersions,
                List<String> compatibleUpgradeSources,
                boolean formatDataRequired,
                String recommendedStaging,
                boolean orsPostWipeCache,
                String installerFile,
                List<ReleaseFile> files,
                Map<String, String> changelog,
                AppliedCheck appliedCheck) {
            this.id = id;
            this.versionCode = versionCode;
            this.kind = kind;
            this.channel = channel;
            this.rom = rom;
            this.version = version;
            this.revision = revision;
            this.buildDateUtc = buildDateUtc;
            this.securityPatch = securityPatch;
            this.minInstalledVersions = Collections.unmodifiableList(minInstalledVersions);
            this.compatibleUpgradeSources = Collections.unmodifiableList(compatibleUpgradeSources);
            this.formatDataRequired = formatDataRequired;
            this.recommendedStaging = recommendedStaging;
            this.orsPostWipeCache = orsPostWipeCache;
            this.installerFile = installerFile;
            this.files = Collections.unmodifiableList(files);
            this.changelog = Collections.unmodifiableMap(changelog);
            this.appliedCheck = appliedCheck;
        }

        public boolean isHotfix() {
            return KIND_HOTFIX_SINGLE.equals(kind);
        }

        public boolean isFullRom() {
            return KIND_FULL_MULTIPART.equals(kind) || KIND_FULL_ZIP64_BOOTSTRAP.equals(kind);
        }

        public long totalBytes() {
            long sum = 0L;
            for (ReleaseFile f : files) {
                sum += f.bytes;
            }
            return sum;
        }

        public ReleaseFile findInstallerFile() {
            for (ReleaseFile f : files) {
                if (f.name.equals(installerFile)) {
                    return f;
                }
            }
            return files.isEmpty() ? null : files.get(0);
        }

        public String changelogFor(String lang) {
            boolean wantTr = lang != null && lang.toLowerCase(Locale.ROOT).startsWith("tr");
            String primary = wantTr ? changelog.get("tr") : changelog.get("en");
            if (primary != null && !primary.trim().isEmpty()) {
                return primary;
            }
            String fallback = wantTr ? changelog.get("en") : changelog.get("tr");
            if (fallback != null && !fallback.trim().isEmpty()) {
                return fallback;
            }
            for (String v : changelog.values()) {
                if (v != null && !v.trim().isEmpty()) return v;
            }
            return "";
        }

        public String displayTitle() {
            StringBuilder sb = new StringBuilder();
            if (!rom.isEmpty()) sb.append(rom);
            if (!version.isEmpty()) {
                if (sb.length() > 0) sb.append(' ');
                sb.append(version.toUpperCase(Locale.ROOT).replace('-', ' '));
            }
            if (!revision.isEmpty()) {
                if (sb.length() > 0) sb.append(' ');
                sb.append(revision);
            }
            return sb.length() > 0 ? sb.toString() : id;
        }

        public boolean isCompatibleWith(DeviceIdentity.DeviceInfo device) {
            if (device == null) return true;
            if (compatibleUpgradeSources.isEmpty() && minInstalledVersions.isEmpty()) {
                return true;
            }
            String rel = device.releaseId == null ? "" : device.releaseId.trim();
            String ver = device.romVersion == null ? "" : device.romVersion.trim();
            if (!compatibleUpgradeSources.isEmpty()) {
                for (String src : compatibleUpgradeSources) {
                    if (src.equalsIgnoreCase(rel) || src.equalsIgnoreCase(ver)) {
                        return true;
                    }
                }
                return false;
            }
            for (String minV : minInstalledVersions) {
                if (minV.equalsIgnoreCase(rel) || minV.equalsIgnoreCase(ver)) {
                    return true;
                }
            }
            return false;
        }
    }

    public static final class HotfixStatus {
        public final Release release;
        public final boolean applied;
        public final boolean compatible;

        public HotfixStatus(Release release, boolean applied, boolean compatible) {
            this.release = release;
            this.applied = applied;
            this.compatible = compatible;
        }
    }

    public static final class FilterResult {
        public final DeviceEntry deviceEntry;
        public final List<HotfixStatus> hotfixes;
        public final List<Release> availableFullRoms;
        public final List<Release> allFullRomsForChannel;

        public FilterResult(
                DeviceEntry deviceEntry,
                List<HotfixStatus> hotfixes,
                List<Release> availableFullRoms,
                List<Release> allFullRomsForChannel) {
            this.deviceEntry = deviceEntry;
            this.hotfixes = Collections.unmodifiableList(hotfixes);
            this.availableFullRoms = Collections.unmodifiableList(availableFullRoms);
            this.allFullRomsForChannel = Collections.unmodifiableList(allFullRomsForChannel);
        }

        public List<Release> pendingHotfixes() {
            List<Release> out = new ArrayList<>();
            for (HotfixStatus h : hotfixes) {
                if (!h.applied && h.compatible) {
                    out.add(h.release);
                }
            }
            return out;
        }

        public Release latestFullRomUpdate() {
            return availableFullRoms.isEmpty() ? null : availableFullRoms.get(0);
        }

        public boolean hasAnyUpdate() {
            return !availableFullRoms.isEmpty() || !pendingHotfixes().isEmpty();
        }
    }

    public static OtaManifest parse(String json) {
        Map<String, Object> root = MiniJson.parseObject(json);
        int schema = MiniJson.optInt(root, "schema", -1);
        if (schema != SCHEMA_VERSION) {
            throw new IllegalArgumentException("Unsupported manifest schema: " + schema + " (expected " + SCHEMA_VERSION + ")");
        }
        long generatedUtc = MiniJson.optLong(root, "generated_utc", 0L);
        Map<String, Object> devicesRaw = MiniJson.optObject(root, "devices");
        if (devicesRaw == null || devicesRaw.isEmpty()) {
            throw new IllegalArgumentException("Manifest missing non-empty 'devices' map");
        }
        Map<String, DeviceEntry> devices = new LinkedHashMap<>();
        for (Map.Entry<String, Object> entry : devicesRaw.entrySet()) {
            String model = entry.getKey();
            if (!(entry.getValue() instanceof Map)) {
                throw new IllegalArgumentException("Invalid device entry for " + model);
            }
            @SuppressWarnings("unchecked")
            Map<String, Object> devObj = (Map<String, Object>) entry.getValue();
            String codename = MiniJson.optString(devObj, "codename", DeviceIdentity.modelToCodename(model));
            List<Object> relListRaw = MiniJson.optArray(devObj, "releases");
            List<Release> releases = new ArrayList<>();
            if (relListRaw != null) {
                for (Object item : relListRaw) {
                    if (!(item instanceof Map)) {
                        throw new IllegalArgumentException("Invalid release object under " + model);
                    }
                    @SuppressWarnings("unchecked")
                    Map<String, Object> relObj = (Map<String, Object>) item;
                    releases.add(parseRelease(relObj));
                }
            }
            devices.put(model, new DeviceEntry(model, codename, releases));
        }
        return new OtaManifest(schema, generatedUtc, devices);
    }

    private static Release parseRelease(Map<String, Object> obj) {
        String id = MiniJson.reqString(obj, "id");
        if (!isValidReleaseId(id)) {
            throw new IllegalArgumentException("Unsafe or invalid release id: " + id);
        }
        String kind = MiniJson.reqString(obj, "kind");
        if (!KIND_HOTFIX_SINGLE.equals(kind)
                && !KIND_FULL_MULTIPART.equals(kind)
                && !KIND_FULL_ZIP64_BOOTSTRAP.equals(kind)) {
            throw new IllegalArgumentException("Unsupported release kind: " + kind);
        }
        String channel = MiniJson.optString(obj, "channel", CHANNEL_STABLE).toLowerCase(Locale.ROOT);
        String rom = MiniJson.optString(obj, "rom", "YuROM Ultra");
        String version = MiniJson.optString(obj, "version", "");
        String revision = MiniJson.optString(obj, "revision", "");
        int versionCode = MiniJson.optInt(obj, "version_code", 0);
        if (versionCode <= 0) {
            versionCode = DeviceIdentity.parseVersionCode(null, id, version, revision);
        }
        long buildDateUtc = MiniJson.optLong(obj, "build_date_utc", 0L);
        String securityPatch = MiniJson.optString(obj, "security_patch", "");
        List<String> minInstalled = MiniJson.optStringList(obj, "min_installed_versions");
        List<String> compatSources = MiniJson.optStringList(obj, "compatible_upgrade_sources");
        boolean defaultFormatData = !KIND_HOTFIX_SINGLE.equals(kind);
        boolean formatDataRequired = MiniJson.optBoolean(obj, "format_data_required", defaultFormatData);
        boolean orsPostWipeCache = MiniJson.optBoolean(obj, "ors_post_wipe_cache", false);

        List<Object> filesRaw = MiniJson.optArray(obj, "files");
        if (filesRaw == null || filesRaw.isEmpty()) {
            throw new IllegalArgumentException("Release " + id + " has no files");
        }
        List<ReleaseFile> files = new ArrayList<>();
        long totalBytes = 0L;
        int installerCount = 0;
        int dataPartCount = 0;
        int payloadCount = 0;
        for (Object fItem : filesRaw) {
            if (!(fItem instanceof Map)) {
                throw new IllegalArgumentException("Invalid file object in release " + id);
            }
            @SuppressWarnings("unchecked")
            Map<String, Object> fObj = (Map<String, Object>) fItem;
            String name = MiniJson.reqString(fObj, "name");
            if (!SAFE_FILENAME.matcher(name).matches() || name.contains("..")) {
                throw new IllegalArgumentException("Unsafe filename in manifest: " + name);
            }
            String role = MiniJson.optString(fObj, "role", KIND_HOTFIX_SINGLE.equals(kind) ? "hotfix" : "data_part");
            long bytes = MiniJson.optLong(fObj, "bytes", -1L);
            if (bytes <= 0) {
                throw new IllegalArgumentException("Invalid byte size for " + name);
            }
            String sha256 = MiniJson.reqString(fObj, "sha256");
            if (!HEX64.matcher(sha256).matches()) {
                throw new IllegalArgumentException("Invalid SHA-256 for " + name + ": " + sha256);
            }
            List<String> urls = MiniJson.optStringList(fObj, "urls");
            if (urls.isEmpty()) {
                throw new IllegalArgumentException("No download URLs for " + name);
            }
            files.add(new ReleaseFile(name, role, bytes, sha256, urls));
            totalBytes += bytes;
            if ("installer".equals(role)) installerCount++;
            else if ("data_part".equals(role)) dataPartCount++;
            else if ("payload".equals(role)) payloadCount++;
        }

        String installerFile = MiniJson.optString(obj, "installer_file", "");
        if (installerFile.isEmpty() && KIND_HOTFIX_SINGLE.equals(kind)) {
            installerFile = files.get(0).name;
        }
        boolean foundInstaller = false;
        for (ReleaseFile f : files) {
            if (f.name.equals(installerFile)) {
                foundInstaller = true;
                break;
            }
        }
        if (!foundInstaller) {
            throw new IllegalArgumentException("installer_file '" + installerFile + "' not found in files[] for " + id);
        }
        if (KIND_HOTFIX_SINGLE.equals(kind) && files.size() != 1) {
            throw new IllegalArgumentException("hotfix-single release " + id + " must contain exactly 1 file");
        }
        if (KIND_FULL_MULTIPART.equals(kind) && (installerCount != 1 || dataPartCount < 1)) {
            throw new IllegalArgumentException("full-multipart release " + id + " requires 1 installer and >=1 data_part");
        }
        if (KIND_FULL_ZIP64_BOOTSTRAP.equals(kind) && (installerCount != 1 || payloadCount != 1)) {
            throw new IllegalArgumentException("full-zip64-bootstrap release " + id + " requires 1 installer and 1 payload");
        }

        String defaultStaging = (totalBytes <= MAX_CACHE_HOTFIX_BYTES)
                ? STAGING_CACHE : STAGING_EXTERNAL_OR_DATA;
        String recommendedStaging = MiniJson.optString(obj, "recommended_staging", defaultStaging);

        Map<String, String> changelog = new LinkedHashMap<>();
        Map<String, Object> clRaw = MiniJson.optObject(obj, "changelog");
        if (clRaw != null) {
            for (Map.Entry<String, Object> e : clRaw.entrySet()) {
                if (e.getValue() instanceof String) {
                    changelog.put(e.getKey().toLowerCase(Locale.ROOT), (String) e.getValue());
                }
            }
        }

        AppliedCheck appliedCheck = null;
        Map<String, Object> acRaw = MiniJson.optObject(obj, "applied_check");
        if (acRaw != null) {
            String path = MiniJson.optString(acRaw, "path", "");
            List<String> shaAny = new ArrayList<>();
            String singleSha = MiniJson.optString(acRaw, "sha256", "");
            if (!singleSha.isEmpty()) shaAny.add(singleSha.toLowerCase(Locale.ROOT));
            for (String s : MiniJson.optStringList(acRaw, "sha256_any")) {
                shaAny.add(s.toLowerCase(Locale.ROOT));
            }
            String prop = MiniJson.optString(acRaw, "prop", "");
            String propEquals = MiniJson.optString(acRaw, "prop_equals", "");
            if (propEquals.isEmpty()) propEquals = MiniJson.optString(acRaw, "equals", "");
            if (propEquals.isEmpty()) propEquals = MiniJson.optString(acRaw, "value", "");
            Integer propMinInt = null;
            if (acRaw.containsKey("prop_min_int") || acRaw.containsKey("min_int")) {
                long v = acRaw.containsKey("prop_min_int")
                        ? MiniJson.optLong(acRaw, "prop_min_int", Integer.MIN_VALUE)
                        : MiniJson.optLong(acRaw, "min_int", Integer.MIN_VALUE);
                if (v != Integer.MIN_VALUE) propMinInt = Integer.valueOf((int) v);
            }
            if (!path.isEmpty() || !prop.isEmpty()) {
                appliedCheck = new AppliedCheck(path, shaAny, prop, propEquals, propMinInt);
            }
        }

        return new Release(
                id,
                versionCode,
                kind,
                channel,
                rom,
                version,
                revision,
                buildDateUtc,
                securityPatch,
                minInstalled,
                compatSources,
                formatDataRequired,
                recommendedStaging,
                orsPostWipeCache,
                installerFile,
                files,
                changelog,
                appliedCheck);
    }

    public static int compareVersionCodes(int candidateVersionCode, int installedVersionCode) {
        return Integer.compare(candidateVersionCode, installedVersionCode);
    }

    public static boolean channelMatches(String releaseChannel, String userChannel) {
        String rc = releaseChannel == null ? CHANNEL_STABLE : releaseChannel.toLowerCase(Locale.ROOT);
        String uc = userChannel == null ? CHANNEL_STABLE : userChannel.toLowerCase(Locale.ROOT);
        if (CHANNEL_BETA.equals(uc)) {
            return CHANNEL_STABLE.equals(rc) || CHANNEL_BETA.equals(rc);
        }
        return CHANNEL_STABLE.equals(rc);
    }

    public static boolean evaluateAppliedCheck(AppliedCheck check, AppliedCheckEvaluator evaluator) {
        if (check == null || evaluator == null) return false;
        boolean matchedAny = false;
        if (!check.path.isEmpty() && !check.sha256Any.isEmpty()) {
            String actual = evaluator.sha256File(check.path);
            if (actual == null) return false;
            String norm = actual.trim().toLowerCase(Locale.ROOT);
            boolean hit = false;
            for (String expected : check.sha256Any) {
                if (expected.equals(norm)) {
                    hit = true;
                    break;
                }
            }
            if (!hit) return false;
            matchedAny = true;
        }
        if (!check.prop.isEmpty()) {
            String val = evaluator.getProp(check.prop);
            if (val == null) val = "";
            val = val.trim();
            if (!check.propEquals.isEmpty()) {
                if (!check.propEquals.equals(val)) return false;
                matchedAny = true;
            }
            if (check.propMinInt != null) {
                try {
                    int actualInt = Integer.parseInt(val);
                    if (actualInt < check.propMinInt.intValue()) return false;
                    matchedAny = true;
                } catch (NumberFormatException e) {
                    return false;
                }
            }
        }
        return matchedAny;
    }

    public DeviceEntry findDevice(DeviceIdentity.DeviceInfo device) {
        if (device == null) return null;
        if (devices.containsKey(device.model)) {
            return devices.get(device.model);
        }
        for (DeviceEntry entry : devices.values()) {
            if (!device.codename.isEmpty() && device.codename.equalsIgnoreCase(entry.codename)) {
                return entry;
            }
        }
        return null;
    }

    public FilterResult filterForDevice(
            DeviceIdentity.DeviceInfo device,
            String channel,
            Set<String> appliedHotfixIds,
            AppliedCheckEvaluator evaluator) {
        DeviceEntry entry = findDevice(device);
        if (entry == null) {
            return new FilterResult(null, Collections.<HotfixStatus>emptyList(),
                    Collections.<Release>emptyList(), Collections.<Release>emptyList());
        }
        List<HotfixStatus> hotfixes = new ArrayList<>();
        List<Release> availableFull = new ArrayList<>();
        List<Release> allFull = new ArrayList<>();
        int installedCode = device == null ? 0 : device.versionCode;

        for (Release r : entry.releases) {
            if (!channelMatches(r.channel, channel)) {
                continue;
            }
            if (r.isHotfix()) {
                boolean applied = (appliedHotfixIds != null && appliedHotfixIds.contains(r.id))
                        || evaluateAppliedCheck(r.appliedCheck, evaluator);
                boolean compat = r.isCompatibleWith(device);
                hotfixes.add(new HotfixStatus(r, applied, compat));
            } else if (r.isFullRom()) {
                allFull.add(r);
                if (compareVersionCodes(r.versionCode, installedCode) > 0) {
                    availableFull.add(r);
                }
            }
        }

        Comparator<Release> newestFirst = new Comparator<Release>() {
            @Override
            public int compare(Release a, Release b) {
                int c = Integer.compare(b.versionCode, a.versionCode);
                if (c != 0) return c;
                return Long.compare(b.buildDateUtc, a.buildDateUtc);
            }
        };
        Collections.sort(availableFull, newestFirst);
        Collections.sort(allFull, newestFirst);
        Collections.sort(hotfixes, new Comparator<HotfixStatus>() {
            @Override
            public int compare(HotfixStatus a, HotfixStatus b) {
                if (a.applied != b.applied) return a.applied ? 1 : -1;
                return Long.compare(b.release.buildDateUtc, a.release.buildDateUtc);
            }
        });
        return new FilterResult(entry, hotfixes, availableFull, allFull);
    }
}
