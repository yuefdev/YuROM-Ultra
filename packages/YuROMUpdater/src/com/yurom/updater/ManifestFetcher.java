// SPDX-License-Identifier: GPL-3.0-or-later
package com.yurom.updater;

import com.yurom.updater.core.OtaManifest;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.Locale;

/** HTTPS-enforcing manifest downloader with explicit opt-in for local/custom HTTP tests. */
public final class ManifestFetcher {
    private static final int MAX_MANIFEST_BYTES = 2 * 1024 * 1024;
    private static final int CONNECT_TIMEOUT_MS = 15000;
    private static final int READ_TIMEOUT_MS = 20000;
    private static final int MAX_REDIRECTS = 5;

    private ManifestFetcher() {}

    public static void enforceScheme(String rawUrl, boolean allowHttpTestUrl) throws IOException {
        if (rawUrl == null || rawUrl.trim().isEmpty()) {
            throw new IOException("Empty URL");
        }
        String lower = rawUrl.trim().toLowerCase(Locale.ROOT);
        if (lower.startsWith("https://")) {
            return;
        }
        if (lower.startsWith("http://") && allowHttpTestUrl) {
            return;
        }
        throw new IOException("HTTPS required: " + rawUrl);
    }

    public static OtaManifest fetch(String urlString, boolean allowHttpTestUrl) throws IOException {
        try {
            return fetchSingle(urlString, allowHttpTestUrl);
        } catch (IOException primaryErr) {
            if (urlString != null
                    && Prefs.DEFAULT_MANIFEST_URL.equals(urlString.trim())
                    && primaryErr.getMessage() != null
                    && primaryErr.getMessage().contains("HTTP 404")) {
                return fetchSingle(Prefs.FALLBACK_MANIFEST_URL, allowHttpTestUrl);
            }
            throw primaryErr;
        }
    }

    private static OtaManifest fetchSingle(String urlString, boolean allowHttpTestUrl) throws IOException {
        enforceScheme(urlString, allowHttpTestUrl);
        String current = urlString.trim();
        for (int redirect = 0; redirect <= MAX_REDIRECTS; redirect++) {
            enforceScheme(current, allowHttpTestUrl);
            HttpURLConnection conn = (HttpURLConnection) new URL(current).openConnection();
            conn.setInstanceFollowRedirects(false);
            conn.setConnectTimeout(CONNECT_TIMEOUT_MS);
            conn.setReadTimeout(READ_TIMEOUT_MS);
            conn.setRequestProperty("User-Agent", "YuROMUpdater/1.0");
            conn.setRequestProperty("Accept", "application/json");
            try {
                int code = conn.getResponseCode();
                if (code == 301 || code == 302 || code == 303 || code == 307 || code == 308) {
                    String loc = conn.getHeaderField("Location");
                    if (loc == null || loc.trim().isEmpty()) {
                        throw new IOException("Redirect without Location header");
                    }
                    current = new URL(new URL(current), loc).toString();
                    continue;
                }
                if (code < 200 || code >= 300) {
                    throw new IOException("HTTP " + code + " fetching manifest");
                }
                try (InputStream in = conn.getInputStream()) {
                    ByteArrayOutputStream out = new ByteArrayOutputStream();
                    byte[] buf = new byte[8192];
                    int n;
                    while ((n = in.read(buf)) != -1) {
                        if (out.size() + n > MAX_MANIFEST_BYTES) {
                            throw new IOException("Manifest exceeds 2 MiB limit");
                        }
                        out.write(buf, 0, n);
                    }
                    String json = new String(out.toByteArray(), StandardCharsets.UTF_8);
                    return OtaManifest.parse(json);
                }
            } finally {
                conn.disconnect();
            }
        }
        throw new IOException("Too many HTTP redirects");
    }
}
