// SPDX-License-Identifier: GPL-3.0-or-later
package com.android.settings.artisan;

import android.content.Context;
import android.content.res.Configuration;
import android.os.LocaleList;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.Locale;
import java.util.Map;
import org.json.JSONObject;

/** Locale helper for YuROM Control and broker status messages (tr / fr / pl / en fallback). */
final class ArtisanI18n {
    private static final Map<String, String[]> BROKER_MAP;

    static {
        Map<String, String[]> map = new LinkedHashMap<>();
        map.put("ROM profili", new String[]{"ROM profile", "Profil ROM", "Profil ROM"});
        map.put("Sistem özelliği okunamadı", new String[]{"Failed to read system property", "Impossible de lire la propriété système", "Nie udało się odczytać właściwości systemu"});
        map.put("Bu ROM’da eşleşen OC kontrol profili yok", new String[]{"No matching OC control profile found in this ROM", "Aucun profil de contrôle d'OC correspondant trouvé dans cette ROM", "Nie znaleziono pasującego profilu sterowania OC w tym ROM-ie"});
        map.put("Bu ROM'da eşleşen OC kontrol profili yok", new String[]{"No matching OC control profile found in this ROM", "Aucun profil de contrôle d'OC correspondant trouvé dans cette ROM", "Nie znaleziono pasującego profilu sterowania OC w tym ROM-ie"});
        map.put("OC profili cihazla eşleşmiyor", new String[]{"OC profile does not match this device", "Le profil d'OC ne correspond pas à cet appareil", "Profil OC nie pasuje do tego urządzenia"});
        map.put("ROM performans açılış kontrolü bekleniyor", new String[]{"Waiting for ROM performance boot check", "En attente de la vérification des performances au démarrage", "Oczekiwanie na weryfikację wydajności ROM-u przy starcie"});
        map.put("OC için doğrulanmış kernel gerekli", new String[]{"Verified OC kernel required", "Noyau OC vérifié requis", "Wymagane zweryfikowane jądro OC"});
        map.put("Kernel voltaj marjı ROM aralığının dışında", new String[]{"Kernel voltage margin is outside the ROM range", "La marge de tension du noyau est hors de la plage de la ROM", "Margines napięcia jądra wykracza poza zakres ROM-u"});
        map.put("Önceki uygulama tamamlanmadı; stok sınırlar seçildi", new String[]{"Previous tuning did not complete; stock limits selected", "L'application précédente ne s'est pas terminée ; limites d'origine sélectionnées", "Poprzednie strojenie nie zostało ukończone; wybrano limity fabryczne"});
        map.put("Cihaz-içi model ısınma öngörüyor", new String[]{"On-device model predicts overheating", "Le modèle embarqué prédit une surchauffe", "Model na urządzeniu przewiduje przegrzanie"});
        map.put("Hata sonrası stok sınırlar", new String[]{"Stock limits restored after error", "Limites d'origine rétablies après une erreur", "Przywrócono limity fabryczne po błędzie"});
        map.put("Kontrol durduruldu", new String[]{"Control stopped", "Contrôle arrêté", "Sterowanie zatrzymane"});
        map.put("OC isteği çok büyük", new String[]{"OC request is too large", "La requête d'OC est trop volumineuse", "Żądanie OC jest zbyt duże"});
        map.put("Geçersiz OC isteği", new String[]{"Invalid OC request", "Requête d'OC invalide", "Nieprawidłowe żądanie OC"});
        map.put("Geçersiz OC modu", new String[]{"Invalid OC mode", "Mode d'OC invalide", "Nieprawidłowy tryb OC"});
        map.put("Undervolt sınırı %0–%3 olmalı", new String[]{"Undervolt limit must be 0%–3%", "La limite d'undervolt doit être comprise entre 0 % et 3 %", "Limit undervoltingu musi mieścić się w zakresie 0%–3%"});
        map.put("Sensör verisi geçersiz", new String[]{"Invalid sensor data", "Données de capteur invalides", "Nieprawidłowe dane czujników"});
        map.put("Stok sınırlar", new String[]{"Stock limits", "Limites d'origine", "Limity fabryczne"});
        map.put("Isı koruması", new String[]{"Thermal protection active", "Protection thermique active", "Aktywna ochrona termiczna"});
        map.put("Düşük pil", new String[]{"Low battery", "Batterie faible", "Niski poziom baterii"});
        map.put("Yük için OC", new String[]{"OC under load", "OC en charge", "OC pod obciążeniem"});
        map.put("Dengeli / bekleme", new String[]{"Balanced / idle", "Équilibré / veille", "Zrównoważony / bezczynność"});
        map.put("Eksik performans işlemi", new String[]{"Incomplete performance parameters", "Paramètres de performance incomplets", "Niekompletne parametry wydajności"});
        map.put("Dosya boyutu sınırı aşıldı", new String[]{"File size limit exceeded", "Limite de taille de fichier dépassée", "Przekroczono limit rozmiaru pliku"});
        map.put("Önce varsayılan başlatıcıyı seç", new String[]{"Select a default launcher first", "Sélectionnez d'abord un lanceur par défaut", "Najpierw wybierz domyślny launcher"});
        map.put("Yedek bu başlatıcı sürümüyle eşleşmiyor", new String[]{"Backup does not match this launcher version", "La sauvegarde ne correspond pas à cette version du lanceur", "Kopia zapasowa nie pasuje do tej wersji launchera"});
        map.put("Yanıt sınırı aşıldı", new String[]{"Response size limit exceeded", "Limite de taille de réponse dépassée", "Przekroczono limit rozmiaru odpowiedzi"});
        map.put("Telemetri sürüm ayarı geçersiz", new String[]{"Invalid telemetry version configuration", "Configuration de version de télémétrie invalide", "Nieprawidłowa konfiguracja wersji telemetrii"});
        map.put("Telemetri için HTTPS sunucu kökü gerekli", new String[]{"Telemetry requires an HTTPS server root URL", "La télémétrie nécessite une URL racine HTTPS", "Telemetria wymaga głównego adresu URL serwera HTTPS"});
        map.put("Kurulum kodu geçersiz", new String[]{"Invalid installation ID", "Identifiant d'installation invalide", "Nieprawidłowy identyfikator instalacji"});
        map.put("Çökme özeti okunamadı", new String[]{"Failed to read crash summary", "Impossible de lire le résumé des plantages", "Nie udało się odczytać podsumowania awarii"});
        map.put("Önce isteğe bağlı istatistik paylaşımını aç", new String[]{"Enable optional statistics sharing first", "Activez d'abord le partage facultatif des statistiques", "Najpierw włącz opcjonalne udostępnianie statystyk"});
        map.put("Geçersiz sorun türü", new String[]{"Invalid issue category", "Catégorie de problème invalide", "Nieprawidłowa kategoria problemu"});
        map.put("Desteklenmeyen cihaz", new String[]{"Unsupported device", "Appareil non pris en charge", "Nieobsługiwane urządzenie"});
        map.put("Rapor boyutu sınırı aşıldı", new String[]{"Report size limit exceeded", "Limite de taille du rapport dépassée", "Przekroczono limit rozmiaru raportu"});
        map.put("Telemetri sunucusu isteği kabul etmedi", new String[]{"Telemetry server rejected the request", "Le serveur de télémétrie a rejeté la requête", "Serwer telemetrii odrzucił żądanie"});
        map.put("Sunucu onayı eksik", new String[]{"Missing server acknowledgement", "Confirmation du serveur manquante", "Brak potwierdzenia z serwera"});
        map.put("Geçersiz telemetri tercihi", new String[]{"Invalid telemetry preference", "Préférence de télémétrie invalide", "Nieprawidłowe preferencje telemetrii"});
        map.put("Bu derlemede Cloudflare adresi henüz ayarlı değil", new String[]{"Cloudflare endpoint is not configured in this build yet", "Le point de terminaison Cloudflare n'est pas encore configuré dans cette version", "Adres Cloudflare nie został jeszcze skonfigurowany w tej kompilacji"});
        map.put("Göndermeden önce raporu yeniden incele", new String[]{"Preview the report again before sending", "Prévisualisez à nouveau le rapport avant l'envoi", "Przejrzyj raport ponownie przed wysłaniem"});
        map.put("Sunucu adresi ayarlı değil", new String[]{"Server address is not configured", "L'adresse du serveur n'est pas configurée", "Adres serwera nie jest skonfigurowany"});
        map.put("Gönderim tamamlanamadı; daha sonra yeniden denenecek", new String[]{"Submission failed; will retry later", "L'envoi a échoué ; nouvelle tentative plus tard", "Wysyłanie nie powiodło się; ponowimy próbę później"});
        map.put("Ayar çok uzun", new String[]{"Setting value is too long", "La valeur du paramètre est trop longue", "Wartość ustawienia jest zbyt długa"});
        map.put("Geçersiz anahtar değeri", new String[]{"Invalid switch value", "Valeur d'interrupteur invalide", "Nieprawidłowa wartość przełącznika"});
        map.put("Geçersiz seçenek", new String[]{"Invalid choice", "Choix invalide", "Nieprawidłowa opcja"});
        map.put("Değer belirtilen aralığın dışında", new String[]{"Value is outside the allowed range", "La valeur est en dehors de la plage autorisée", "Wartość wykracza poza dozwolony zakres"});
        map.put("Dock için 4–9 veya -1 seç", new String[]{"Choose 4–9 or -1 for the dock", "Choisissez 4–9 ou -1 pour le dock", "Wybierz 4–9 lub -1 dla paska dock"});
        map.put("Renk biçimi: #RRGGBB", new String[]{"Colour format must be #RRGGBB", "Format de couleur requis : #RRGGBB", "Wymagany format koloru: #RRGGBB"});
        map.put("Geçersiz paket adı", new String[]{"Invalid package name", "Nom de paquet invalide", "Nieprawidłowa nazwa pakietu"});
        map.put("Geçersiz profil paketi", new String[]{"Invalid profile package name", "Nom de paquet de profil invalide", "Nieprawidłowa nazwa pakietu profilu"});
        map.put("Geçersiz YuROM yedeği", new String[]{"Invalid YuROM backup file", "Fichier de sauvegarde YuROM invalide", "Nieprawidłowy plik kopii zapasowej YuROM"});
        map.put("Dosya açılamadı", new String[]{"Unable to open file", "Impossible d'ouvrir le fichier", "Nie można otworzyć pliku"});
        map.put("Dosya çok büyük", new String[]{"File is too large", "Le fichier est trop volumineux", "Plik jest zbyt duży"});
        map.put("Geçersiz yanıt boyutu", new String[]{"Invalid response size", "Taille de réponse invalide", "Nieprawidłowy rozmiar odpowiedzi"});
        BROKER_MAP = Collections.unmodifiableMap(map);
    }

    private ArtisanI18n() {}

    static String languageForLocale(Locale locale) {
        if (locale == null) return "en";
        String lang = locale.getLanguage();
        if ("tr".equalsIgnoreCase(lang)) return "tr";
        if ("fr".equalsIgnoreCase(lang)) return "fr";
        if ("pl".equalsIgnoreCase(lang)) return "pl";
        return "en";
    }

    static String language(Context context) {
        Locale locale = null;
        if (context != null && context.getResources() != null) {
            Configuration config = context.getResources().getConfiguration();
            if (config != null) {
                LocaleList locales = config.getLocales();
                if (locales != null && !locales.isEmpty()) {
                    locale = locales.get(0);
                } else {
                    locale = config.locale;
                }
            }
        }
        if (locale == null) {
            locale = Locale.getDefault();
        }
        return languageForLocale(locale);
    }

    static String pick(Context context, String tr, String en, String fr) {
        return pick(context, tr, en, fr, en);
    }

    static String pick(Context context, String tr, String en, String fr, String pl) {
        String lang = language(context);
        if ("tr".equals(lang)) return tr;
        if ("fr".equals(lang) && fr != null && !fr.isEmpty()) return fr;
        if ("pl".equals(lang) && pl != null && !pl.isEmpty()) return pl;
        return en != null && !en.isEmpty() ? en : tr;
    }

    private static String pickMapped(String lang, String[] mapped) {
        if ("fr".equals(lang) && mapped.length > 1) return mapped[1];
        if ("pl".equals(lang) && mapped.length > 2) return mapped[2];
        return mapped[0];
    }

    static String field(Context context, JSONObject obj, String key) {
        if (obj == null) return "";
        String lang = language(context);
        if ("tr".equals(lang)) return obj.optString(key, "");
        if ("fr".equals(lang)) {
            String fr = obj.optString(key + "_fr", "");
            if (!fr.isEmpty()) return fr;
        }
        if ("pl".equals(lang)) {
            String pl = obj.optString(key + "_pl", "");
            if (!pl.isEmpty()) return pl;
        }
        String en = obj.optString(key + "_en", "");
        return !en.isEmpty() ? en : obj.optString(key, "");
    }

    static JSONObject choices(Context context, JSONObject feature) {
        if (feature == null) return null;
        String lang = language(context);
        if ("tr".equals(lang)) return feature.optJSONObject("choices");
        if ("fr".equals(lang)) {
            JSONObject fr = feature.optJSONObject("choices_fr");
            if (fr != null) return fr;
        }
        if ("pl".equals(lang)) {
            JSONObject pl = feature.optJSONObject("choices_pl");
            if (pl != null) return pl;
        }
        JSONObject en = feature.optJSONObject("choices_en");
        return en != null ? en : feature.optJSONObject("choices");
    }

    static String localizeBrokerText(Context context, String raw) {
        return localizeBrokerText(language(context), raw);
    }

    static String localizeBrokerText(String lang, String raw) {
        if (raw == null || raw.isEmpty() || "tr".equals(lang)) {
            return raw == null ? "" : raw;
        }
        String trimmed = raw.trim();
        String[] mapped = BROKER_MAP.get(trimmed);
        if (mapped != null) {
            return pickMapped(lang, mapped);
        }
        String[] parts = trimmed.split("; ");
        if (parts.length > 1) {
            StringBuilder sb = new StringBuilder();
            for (int i = 0; i < parts.length; i++) {
                if (i > 0) sb.append("; ");
                sb.append(localizeSingleBrokerSegment(lang, parts[i]));
            }
            return sb.toString();
        }
        return localizeSingleBrokerSegment(lang, trimmed);
    }

    private static String localizeSingleBrokerSegment(String lang, String seg) {
        String[] mapped = BROKER_MAP.get(seg);
        if (mapped != null) {
            return pickMapped(lang, mapped);
        }
        if ("sensör okunamadı".equals(seg)) {
            if ("fr".equals(lang)) return "échec de lecture des capteurs";
            if ("pl".equals(lang)) return "nie udało się odczytać czujników";
            return "failed to read sensors";
        }
        if (seg.startsWith("Kernel değeri doğrulanamadı: ")) {
            String node = seg.substring("Kernel değeri doğrulanamadı: ".length());
            String prefix = "fr".equals(lang) ? "Impossible de vérifier la valeur du noyau : "
                    : ("pl".equals(lang) ? "Nie udało się zweryfikować wartości jądra: "
                    : "Failed to verify kernel value: ");
            return prefix + node;
        }
        if (seg.startsWith("geri yükleme: ")) {
            String detail = seg.substring("geri yükleme: ".length());
            String prefix = "fr".equals(lang) ? "restauration : "
                    : ("pl".equals(lang) ? "przywracanie: " : "rollback: ");
            return prefix + localizeBrokerText(lang, detail);
        }
        if (seg.startsWith("Ayar yazılamadı: ")) {
            String key = seg.substring("Ayar yazılamadı: ".length());
            String prefix = "fr".equals(lang) ? "Impossible d'écrire le paramètre : "
                    : ("pl".equals(lang) ? "Nie udało się zapisać ustawienia: "
                    : "Failed to write setting: ");
            return prefix + key;
        }
        if (seg.startsWith("Geçersiz cihaz profili alanı: ")) {
            String field = seg.substring("Geçersiz cihaz profili alanı: ".length());
            String prefix = "fr".equals(lang) ? "Champ de profil d'appareil invalide : "
                    : ("pl".equals(lang) ? "Nieprawidłowe pole profilu urządzenia: "
                    : "Invalid device profile field: ");
            return prefix + field;
        }
        return seg;
    }
}
