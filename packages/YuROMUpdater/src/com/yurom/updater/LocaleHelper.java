// SPDX-License-Identifier: GPL-3.0-or-later
package com.yurom.updater;

import android.content.Context;
import android.content.res.Configuration;
import android.os.LocaleList;
import java.util.Locale;

/** Applies in-app language preference (system / tr / en) cleanly on API 31+. */
public final class LocaleHelper {
    private LocaleHelper() {}

    public static Context wrap(Context base) {
        String lang = new Prefs(base).language();
        if (Prefs.LANG_SYSTEM.equals(lang)) {
            return base;
        }
        Locale target = Prefs.LANG_TR.equals(lang) ? new Locale("tr", "TR") : Locale.ENGLISH;
        Locale.setDefault(target);
        Configuration cfg = new Configuration(base.getResources().getConfiguration());
        cfg.setLocales(new LocaleList(target));
        return base.createConfigurationContext(cfg);
    }

    public static String activeLanguageCode(Context context) {
        String pref = new Prefs(context).language();
        if (Prefs.LANG_TR.equals(pref)) return "tr";
        if (Prefs.LANG_EN.equals(pref)) return "en";
        LocaleList locales = context.getResources().getConfiguration().getLocales();
        Locale l = (locales != null && !locales.isEmpty()) ? locales.get(0) : Locale.getDefault();
        return (l != null && "tr".equalsIgnoreCase(l.getLanguage())) ? "tr" : "en";
    }
}
