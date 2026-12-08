// SPDX-License-Identifier: GPL-3.0-or-later
package com.artisanrom.control;

import android.graphics.Rect;
import android.os.Build;
import android.view.DisplayCutout;

/** Physical camera clearance for the donor's otherwise symmetric indicator algorithm. */
public final class S10IndicatorInsets {
    private S10IndicatorInsets() {}

    public static int padding(Object algorithm, int original, boolean right) {
        if (Build.VERSION.SDK_INT != 37 || !("SM-G970F".equals(Build.MODEL)
                || "SM-G973F".equals(Build.MODEL) || "SM-G975F".equals(Build.MODEL))) return original;
        try {
            Object input = Config.field(algorithm, "inputProperties");
            DisplayCutout cutout = (DisplayCutout) Config.field(input, "displayCutout");
            if (cutout == null) return original;
            Rect top = cutout.getBoundingRectTop();
            int width = ((Number) Config.field(input, "statusBarWidth")).intValue();
            float density = ((Number) Config.field(input, "density")).floatValue();
            int gap = Math.max(Math.round(6 * density),
                    ((Number) Config.field(input, "cutoutSidePaddingD")).intValue());
            return clearance(original, width, top.left, top.right,
                    right ? cutout.getSafeInsetRight() : cutout.getSafeInsetLeft(), gap, right);
        } catch (Exception error) {
            Config.failure("S10 indicator insets", error);
            return original;
        }
    }

    static int clearance(int original, int width, int topLeft, int topRight,
                         int safeInset, int gap, boolean right) {
        if (width <= 0 || safeInset < 0 || safeInset > width) return original;
        int edge = safeInset;
        if (topLeft >= 0 && topRight > topLeft && topRight <= width) {
            if (right && topLeft > width / 2) edge = Math.max(edge, width - topLeft);
            if (!right && topRight < width / 2) edge = Math.max(edge, topRight);
        }
        return edge == 0 ? original : Math.max(original, Math.min(width, edge + Math.max(0, gap)));
    }
}
