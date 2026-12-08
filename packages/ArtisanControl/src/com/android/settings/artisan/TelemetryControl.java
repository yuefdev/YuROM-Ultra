// SPDX-License-Identifier: GPL-3.0-or-later
package com.android.settings.artisan;

import android.app.AlertDialog;
import android.content.Context;
import android.os.Handler;
import android.os.Looper;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.TextView;
import java.nio.charset.StandardCharsets;
import java.text.DateFormat;
import java.util.Date;
import java.util.concurrent.ExecutorService;
import org.json.JSONObject;

/** Explicit participation and a structured problem report with a visible payload preview. */
final class TelemetryControl {
    private final Context context;
    private final ExecutorService worker;
    private final Handler main=new Handler(Looper.getMainLooper());
    private AlertDialog dialog,child;
    private TextView status;
    private Button toggle,report,forget;
    private boolean enabled,configured,busy;
    TelemetryControl(Context context,ExecutorService worker){this.context=context;this.worker=worker;}
    private interface Work{byte[] run()throws Exception;}
    private int dp(int value){return Math.round(value*context.getResources().getDisplayMetrics().density);}
    private void buttons(){toggle.setEnabled(!busy&&(!enabled?configured:true));report.setEnabled(!busy&&enabled&&configured);forget.setEnabled(!busy&&configured);}
    private void state(byte[] bytes)throws Exception{
        JSONObject result=new JSONObject(new String(bytes,StandardCharsets.UTF_8));enabled=result.optBoolean("enabled");configured=result.optBoolean("configured");
        toggle.setText(enabled
                ?ArtisanI18n.pick(context,"Paylaşımı kapat","Disable sharing","Désactiver le partage","Wyłącz udostępnianie")
                :ArtisanI18n.pick(context,"İstatistik ve hata özeti paylaşımını aç","Enable statistics & crash summary sharing","Activer le partage des stats et plantages","Włącz udostępnianie statystyk i podsumowań awarii"));
        String text=enabled
                ?ArtisanI18n.pick(context,"Paylaşım açık · günde en fazla bir otomatik gönderim","Sharing enabled · at most one automatic report per day","Partage activé · au maximum un envoi par jour","Udostępnianie włączone · maksymalnie jeden raport dziennie")
                :ArtisanI18n.pick(context,"Paylaşım kapalı","Sharing disabled","Partage désactivé","Udostępnianie wyłączone");
        if(!configured)text+=ArtisanI18n.pick(context,"\nBu derlemeye Cloudflare sunucu adresi henüz eklenmedi.","\nCloudflare server URL is not configured in this build yet.","\nL'adresse du serveur Cloudflare n'est pas encore configurée.","\nAdres serwera Cloudflare nie został jeszcze skonfigurowany w tej kompilacji.");
        else text+=ArtisanI18n.pick(context,"\nSunucu: ","\nServer: ","\nServeur : ","\nSerwer: ")+result.optString("endpoint");
        if(result.optLong("last_sent")>0)text+=ArtisanI18n.pick(context,"\nSon gönderim: ","\nLast sent: ","\nDernier envoi : ","\nOstatnie wysłanie: ")+DateFormat.getDateTimeInstance().format(new Date(result.optLong("last_sent")));
        String err=ArtisanI18n.localizeBrokerText(context,result.optString("error"));
        if(!err.isEmpty())text+="\n"+err;
        status.setText(text);buttons();
    }
    private void request(Work work,java.util.function.Consumer<byte[]> success){
        if(busy||worker.isShutdown()||!dialog.isShowing())return;busy=true;buttons();
        worker.execute(()->{try{byte[] result=work.run();main.post(()->{busy=false;if(dialog.isShowing()){try{success.accept(result);}catch(Exception e){status.setText(ArtisanI18n.localizeBrokerText(context,e.getMessage()));}buttons();}});}
            catch(Exception e){main.post(()->{busy=false;if(dialog.isShowing()){status.setText(ArtisanI18n.pick(context,"İşlem tamamlanamadı: ","Operation failed: ","Échec de l'opération : ","Operacja nie powiodła się: ")+ArtisanI18n.localizeBrokerText(context,e.getMessage()));buttons();}});}});
    }
    private void display(byte[] bytes){try{state(bytes);}catch(Exception e){status.setText(ArtisanI18n.localizeBrokerText(context,e.getMessage()));}}
    AlertDialog show(){
        LinearLayout panel=new LinearLayout(context);panel.setOrientation(LinearLayout.VERTICAL);panel.setPadding(dp(20),dp(8),dp(20),dp(8));
        TextView info=new TextView(context);
        info.setText(ArtisanI18n.pick(context,
                "Varsayılan olarak kapalıdır. Açarsan ROM sürümü, cihaz modeli, rastgele kurulum kodu, OC modu ve yalnız sistem uygulamalarının arındırılmış çökme özetleri Cloudflare’a gönderilir.\n\nIMEI, seri numarası, hesaplar, konum, mesajlar ve tam günlükler gönderilmez. Sunucudaki kayıtlar en fazla 90 gün tutulur. Kurulum sayısı paylaşımı açan cihazları kapsar.",
                "Disabled by default. If enabled, ROM version, device model, a random install ID, OC mode, and sanitized crash summaries for system apps only are sent to Cloudflare.\n\nNo IMEI, serial number, accounts, location, messages, or full logs are sent. Records are kept at most 90 days. Install counts reflect opted-in devices.",
                "Désactivé par défaut. Si activé, la version ROM, le modèle, un identifiant aléatoire, le mode OC et les résumés anonymisés des plantages système sont envoyés à Cloudflare.\n\nAucun IMEI, numéro de série, compte, position, message ou journal complet n'est envoyé. Conservation max 90 jours.",
                "Domyślnie wyłączone. Po włączeniu do Cloudflare wysyłane są: wersja ROM-u, model urządzenia, losowe ID instalacji, tryb OC oraz oczyszczone podsumowania awarii wyłącznie aplikacji systemowych.\n\nIMEI, numer seryjny, konta, lokalizacja, wiadomości ani pełne logi nie są wysyłane. Dane są przechowywane maks. 90 dni."));
        panel.addView(info);
        status=new TextView(context);status.setPadding(0,dp(12),0,dp(8));
        status.setText(ArtisanI18n.pick(context,"Tercih okunuyor…","Reading preference…","Lecture de la préférence…","Odczytywanie preferencji…"));
        panel.addView(status);
        toggle=new Button(context);toggle.setText(ArtisanI18n.pick(context,"Paylaşımı aç","Enable sharing","Activer le partage","Włącz udostępnianie"));panel.addView(toggle);
        report=new Button(context);report.setText(ArtisanI18n.pick(context,"Sorun bildir · önce raporu incele","Report issue · preview report first","Signaler un problème · prévisualiser","Zgłoś problem · najpierw podgląd"));panel.addView(report);
        forget=new Button(context);forget.setText(ArtisanI18n.pick(context,"Paylaşımı kapat ve sunucudaki verilerimi sil","Disable sharing and delete server data","Désactiver et supprimer mes données","Wyłącz udostępnianie i usuń moje dane"));panel.addView(forget);
        dialog=new AlertDialog.Builder(context)
                .setTitle(ArtisanI18n.pick(context,"İstatistikler ve sorun bildirimi","Statistics and issue reporting","Statistiques et signalement","Statystyki i zgłaszanie problemów"))
                .setView(panel)
                .setNegativeButton(ArtisanI18n.pick(context,"Kapat","Close","Fermer","Zamknij"),null).create();
        toggle.setOnClickListener(view->{final boolean requested=!enabled;request(()->ArtisanSettings.broker("telemetry-config",new JSONObject().put("enabled",requested).toString().getBytes(StandardCharsets.UTF_8)),this::display);});
        report.setOnClickListener(view->{
            String[] labels={
                ArtisanI18n.pick(context,"Açılış","Boot","Démarrage","Uruchamianie"),
                ArtisanI18n.pick(context,"Kamera","Camera","Caméra","Aparat"),
                ArtisanI18n.pick(context,"Parmak izi","Fingerprint","Empreinte","Odcisk palca"),
                ArtisanI18n.pick(context,"Ses / HDMI","Audio / HDMI","Audio / HDMI","Dźwięk / HDMI"),
                "DeX",
                ArtisanI18n.pick(context,"Pil","Battery","Batterie","Bateria"),
                ArtisanI18n.pick(context,"Performans / OC","Performance / OC","Performances / OC","Wydajność / OC"),
                ArtisanI18n.pick(context,"Ekran","Display","Écran","Ekran"),
                ArtisanI18n.pick(context,"Diğer","Other","Autre","Inne")
            };
            String[] categories={"boot","camera","fingerprint","audio","dex","battery","performance","display","other"};
            String cancel=ArtisanI18n.pick(context,"İptal","Cancel","Annuler","Anuluj");
            child=new AlertDialog.Builder(context).setTitle(ArtisanI18n.pick(context,"Sorun türü","Issue category","Type de problème","Kategoria problemu")).setItems(labels,(choice,index)->{
                byte[] category=categories[index].getBytes(StandardCharsets.UTF_8);
                request(()->ArtisanSettings.broker("telemetry-preview",category),bytes->{
                    child=new AlertDialog.Builder(context)
                        .setTitle(ArtisanI18n.pick(context,"Gönderilecek rapor","Report to send","Rapport à envoyer","Raport do wysłania"))
                        .setMessage(new String(bytes,StandardCharsets.UTF_8))
                        .setPositiveButton(ArtisanI18n.pick(context,"Bu raporu gönder","Send this report","Envoyer ce rapport","Wyślij ten raport"),(confirm,which)->request(()->ArtisanSettings.broker("telemetry-report",category),this::display))
                        .setNegativeButton(cancel,null).show();
                });
            }).setNegativeButton(cancel,null).show();
        });
        forget.setOnClickListener(view->request(()->ArtisanSettings.broker("telemetry-forget",null),this::display));
        dialog.setOnDismissListener(ignored->{if(child!=null)child.dismiss();});dialog.show();request(()->ArtisanSettings.broker("telemetry-status",null),this::display);return dialog;
    }
}
