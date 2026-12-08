// SPDX-License-Identifier: GPL-3.0-or-later
package com.yurom.updater.core;

import java.util.regex.Matcher;
import java.util.regex.Pattern;

/** Pure-Java HTTP 206 Content-Range validator. */
public final class RangeUtil {
    private static final Pattern CONTENT_RANGE_PATTERN =
            Pattern.compile("^bytes\\s+(\\d+)-(\\d+)/(\\*|\\d+)$");

    private RangeUtil() {}

    /**
     * Validates an HTTP 206 Content-Range header against the requested start offset
     * and expected total file size.
     */
    public static boolean isValidPartialContentRange(
            String contentRange, long expectedStart, long expectedTotalBytes) {
        if (contentRange == null || expectedStart < 0) return false;
        Matcher m = CONTENT_RANGE_PATTERN.matcher(contentRange.trim());
        if (!m.matches()) return false;
        try {
            long start = Long.parseLong(m.group(1));
            long end = Long.parseLong(m.group(2));
            String totalStr = m.group(3);
            if (start != expectedStart || end < start) {
                return false;
            }
            if (!"*".equals(totalStr)) {
                long total = Long.parseLong(totalStr);
                if (total <= 0 || end >= total) {
                    return false;
                }
                if (expectedTotalBytes > 0 && total != expectedTotalBytes) {
                    return false;
                }
            }
            return true;
        } catch (NumberFormatException e) {
            return false;
        }
    }
}
