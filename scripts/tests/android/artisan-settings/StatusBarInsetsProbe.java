// SPDX-License-Identifier: GPL-3.0-or-later
package com.artisanrom.control;

/** Host regression for physical left/right camera bounds, independent of text direction. */
public final class StatusBarInsetsProbe {
    public static void main(String[] args) {
        // S10e: 149 physical camera pixels at 480 dpi; 58-pixel stock left corner.
        assert S10IndicatorInsets.clearance(58, 1080, 931, 1080, 0, 18, false) == 58;
        assert S10IndicatorInsets.clearance(58, 1080, 931, 1080, 0, 18, true) == 167;
        // S10 and S10+ at the FHD density, then S10+ at its native WQHD density.
        assert S10IndicatorInsets.clearance(66, 1080, 928, 1080, 0, 16, false) == 66;
        assert S10IndicatorInsets.clearance(66, 1080, 928, 1080, 0, 16, true) == 168;
        assert S10IndicatorInsets.clearance(56, 1080, 836, 1080, 0, 16, false) == 56;
        assert S10IndicatorInsets.clearance(56, 1080, 836, 1080, 0, 16, true) == 260;
        assert S10IndicatorInsets.clearance(75, 1440, 1114, 1440, 0, 21, true) == 347;
        // A rotated camera may instead occupy the left or right safe inset.
        assert S10IndicatorInsets.clearance(20, 2280, 0, 0, 116, 18, false) == 134;
        assert S10IndicatorInsets.clearance(20, 2280, 0, 0, 0, 18, true) == 20;
        assert S10IndicatorInsets.clearance(20, 2280, 0, 0, 116, 18, true) == 134;
        // Mirrored physical bounds, central cutouts, no cutout, and invalid bounds.
        assert S10IndicatorInsets.clearance(58, 1080, 0, 149, 0, 18, false) == 167;
        assert S10IndicatorInsets.clearance(58, 1080, 0, 149, 0, 18, true) == 58;
        assert S10IndicatorInsets.clearance(58, 1080, 490, 590, 0, 18, true) == 58;
        assert S10IndicatorInsets.clearance(58, 1080, 0, 0, 0, 18, true) == 58;
        assert S10IndicatorInsets.clearance(58, 1080, -1, 1200, 0, 18, true) == 58;
        assert S10IndicatorInsets.clearance(58, 0, 0, 149, 0, 18, false) == 58;
        assert S10IndicatorInsets.clearance(20, 1080, 0, 0, 1081, 18, true) == 20;
        System.out.println("PASS: S10e/S10/S10+ left clock clearance, right camera protection, density, rotation and absent/invalid cutouts");
    }
}
