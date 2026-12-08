// SPDX-License-Identifier: GPL-3.0-or-later
package com.android.settings.artisan;

import android.app.AlertDialog;
import android.content.Context;
import android.os.Handler;
import android.os.Looper;
import android.view.View;
import android.widget.ArrayAdapter;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ListView;
import android.widget.TextView;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.Locale;
import java.util.concurrent.ExecutorService;
import org.json.JSONObject;

/** Native Settings control surface; all tuning is performed by the fixed-operation broker. */
final class PerformanceControl {
    private static final String[] MODES={"rom","auto","oc","stock"};
    private final Context context;
    private final ExecutorService worker;
    private final Handler main=new Handler(Looper.getMainLooper());
    private String mode="rom";
    private int margin=3;
    private boolean dirty,busy;
    PerformanceControl(Context context,ExecutorService worker){this.context=context;this.worker=worker;}
    private int dp(int value){return Math.round(value*context.getResources().getDisplayMetrics().density);}
    private String uvLabel(){
        String lang=ArtisanI18n.language(context);
        String prefix=ArtisanI18n.pick(context,"Undervolt üst sınırı: −%","Undervolt cap: −%","Limite d'undervolt : −","Limit undervoltingu: −");
        if("fr".equals(lang))return prefix+margin+" %";
        if("pl".equals(lang))return prefix+margin+"%";
        return prefix+margin;
    }
    AlertDialog show(){
        String[] labels={
            ArtisanI18n.pick(context,"ROM profili (mevcut ayarlar)","ROM profile (default settings)","Profil ROM (réglages par défaut)","Profil ROM (ustawienia domyślne)"),
            ArtisanI18n.pick(context,"Akıllı otomatik","Smart auto","Automatique intelligent","Inteligentny automatyczny"),
            ArtisanI18n.pick(context,"OC (ısıl korumalı)","OC (thermal-protected)","OC (avec protection thermique)","OC (z ochroną termiczną)"),
            ArtisanI18n.pick(context,"Stok sınırlar / undervolt kapalı","Stock limits / undervolt off","Limites d'origine / undervolt désactivé","Limity fabryczne / bez undervoltingu")
        };
        LinearLayout panel=new LinearLayout(context);panel.setOrientation(LinearLayout.VERTICAL);panel.setPadding(dp(20),dp(8),dp(20),0);
        TextView status=new TextView(context);
        status.setText(ArtisanI18n.pick(context,"Kernel ve sensörler kontrol ediliyor…","Checking kernel and sensors…","Vérification du noyau et des capteurs…","Sprawdzanie jądra i czujników…"));
        panel.addView(status);
        Button advanced=new Button(context);
        advanced.setText(ArtisanI18n.pick(context,"Gelişmiş ayarlar","Advanced settings","Paramètres avancés","Ustawienia zaawansowane"));
        panel.addView(advanced);
        Button stock=new Button(context);
        stock.setText(ArtisanI18n.pick(context,"Akıllı OC’yi kapat · stok sınırlara dön","Disable Smart OC · restore stock limits","Désactiver l'OC intelligent · limites d'origine","Wyłącz inteligentne OC · limity fabryczne"));
        panel.addView(stock);
        LinearLayout details=new LinearLayout(context);details.setOrientation(LinearLayout.VERTICAL);details.setVisibility(View.GONE);panel.addView(details);
        ListView modes=new ListView(context);modes.setChoiceMode(ListView.CHOICE_MODE_SINGLE);
        modes.setAdapter(new ArrayAdapter<>(context,android.R.layout.simple_list_item_single_choice,labels));details.addView(modes,new LinearLayout.LayoutParams(-1,dp(212)));
        Button voltage=new Button(context);voltage.setText(uvLabel());details.addView(voltage);
        Button selectedApply=new Button(context);
        selectedApply.setText(ArtisanI18n.pick(context,"Seçili profili uygula","Apply selected profile","Appliquer le profil sélectionné","Zastosuj wybrany profil"));
        details.addView(selectedApply);
        TextView hint=new TextView(context);
        hint.setText(ArtisanI18n.pick(context,
                "Tek dokunuşla otomatik ayar. Küçük cihaz-içi model sıcaklık/yük tepkisini öğrenir. En çok 3,016 GHz CPU, 806 MHz GPU ve −%3 marj; termal korumalar korunur.",
                "One-tap automatic tuning. A small on-device model learns thermal and load response. Max 3.016 GHz CPU, 806 MHz GPU, and −3% margin; thermal protections stay active.",
                "Réglage automatique en un appui. Un petit modèle embarqué apprend la réponse thermique et de charge. Max 3,016 GHz CPU, 806 MHz GPU et marge −3 % ; protections thermiques actives.",
                "Strojenie jednym dotknięciem. Niewielki model na urządzeniu uczy się reakcji na temperaturę i obciążenie. Maks. 3,016 GHz CPU, 806 MHz GPU i zapas −3%; zabezpieczenia termiczne pozostają aktywne."));
        hint.setPadding(0,dp(8),0,dp(8));panel.addView(hint);
        AlertDialog dialog=new AlertDialog.Builder(context)
                .setTitle(ArtisanI18n.pick(context,"Akıllı OC ve undervolt","Smart OC and undervolt","OC intelligent et undervolt","Inteligentne OC i undervolting"))
                .setView(panel)
                .setPositiveButton(ArtisanI18n.pick(context,"Akıllı ayarla","Smart tune","Réglage intelligent","Dostrój automatycznie"),null)
                .setNegativeButton(ArtisanI18n.pick(context,"Kapat","Close","Fermer","Zamknij"),null)
                .create();
        advanced.setOnClickListener(view->details.setVisibility(details.getVisibility()==View.GONE?View.VISIBLE:View.GONE));
        java.util.function.Consumer<JSONObject> display=value->{
            if(!dialog.isShowing())return;
            boolean available=value.optBoolean("available");
            if(!dirty){mode=value.optString("mode","rom");margin=value.optInt("undervolt",3);modes.setItemChecked(Arrays.asList(MODES).indexOf(mode),true);}
            voltage.setText(uvLabel());voltage.setEnabled(available&&!busy);
            modes.setEnabled(available&&!busy);dialog.getButton(AlertDialog.BUTTON_POSITIVE).setEnabled(available&&!busy);
            selectedApply.setEnabled(available&&!busy);stock.setEnabled(available&&!busy);
            JSONObject actual=value.optJSONObject("actual");
            String text=ArtisanI18n.localizeBrokerText(context,value.optString("reason"));
            if(actual!=null){
                String fmt=ArtisanI18n.pick(context,
                        "\nCPU üst sınırı: %.3f GHz · GPU: %d MHz\nCPU: %.1f °C · Pil: %.1f °C / %%%d\nYük: %%%d · Voltaj marjı: %d / %d / %d / %d%%",
                        "\nCPU max: %.3f GHz · GPU: %d MHz\nCPU: %.1f °C · Battery: %.1f °C / %d%%\nLoad: %d%% · Voltage margin: %d / %d / %d / %d%%",
                        "\nCPU max : %.3f GHz · GPU : %d MHz\nCPU : %.1f °C · Batterie : %.1f °C / %d %%\nCharge : %d %% · Marge tension : %d / %d / %d / %d %%",
                        "\nMaks. CPU: %.3f GHz · GPU: %d MHz\nCPU: %.1f °C · Bateria: %.1f °C / %d%%\nObciążenie: %d%% · Zapas napięcia: %d / %d / %d / %d%%");
                text+=String.format(Locale.ROOT,fmt,
                        actual.optInt("big")/1000000.0,actual.optInt("gpu")/1000,value.optInt("cpu_temp")/1000.0,value.optInt("battery_temp")/10.0,value.optInt("capacity"),value.optInt("load"),
                        actual.optInt("lit_uv"),actual.optInt("mid_uv"),actual.optInt("big_uv"),actual.optInt("gpu_uv"));
            }
            if(value.optBoolean("health_pending"))text+=ArtisanI18n.pick(context,
                    "\n60 saniyelik uygulama kontrolü sürüyor",
                    "\n60-second stability verification in progress",
                    "\nVérification de stabilité de 60 s en cours",
                    "\nTrwa 60-sekundowa weryfikacja stabilności");
            String modelState=value.optBoolean("model_ready")
                    ?ArtisanI18n.pick(context,"etkin","active","actif","aktywny")
                    :ArtisanI18n.pick(context,"cihazı tanıyor","learning device","apprentissage","uczenie się");
            int samples=value.optInt("model_samples");
            text+=String.format(Locale.ROOT,ArtisanI18n.pick(context,
                    "\nCihaz-içi model: %s (%d örnek)",
                    "\nOn-device model: %s (%d samples)",
                    "\nModèle sur l'appareil : %s (%d échantillons)",
                    "\nModel na urządzeniu: %s (%d próbek)"),modelState,samples);
            if(value.optBoolean("model_ready"))text+=String.format(Locale.ROOT,ArtisanI18n.pick(context,
                    "\n30 sn ısı tahmini: %.1f °C",
                    "\n30s thermal forecast: %.1f °C",
                    "\nPrévision thermique 30 s : %.1f °C",
                    "\nPrognoza temp. (30 s): %.1f °C"),value.optInt("forecast_cpu_temp")/1000.0);
            String err=ArtisanI18n.localizeBrokerText(context,value.optString("error"));
            if(!err.isEmpty())text+="\n"+err;
            status.setText(text);
        };
        Runnable refresh=new Runnable(){public void run(){
            if(!dialog.isShowing()||worker.isShutdown())return;
            if(!busy){busy=true;worker.execute(()->{try{JSONObject result=new JSONObject(new String(ArtisanSettings.broker("performance-control",null),StandardCharsets.UTF_8));main.post(()->{busy=false;display.accept(result);});}
                catch(Exception e){main.post(()->{busy=false;if(dialog.isShowing()){status.setText(ArtisanI18n.localizeBrokerText(context,e.getMessage()));dialog.getButton(AlertDialog.BUTTON_POSITIVE).setEnabled(false);}});}});}
            main.postDelayed(this,5000);
        }};
        modes.setOnItemClickListener((parent,view,position,id)->{mode=MODES[position];dirty=true;});
        voltage.setOnClickListener(view->{
            String[] uvChoices={
                ArtisanI18n.pick(context,"Kapalı (%0)","Off (0%)","Désactivé (0 %)","Wyłączone (0%)"),
                "−%1", "−%2", "−%3"
            };
            if(!"tr".equals(ArtisanI18n.language(context))){
                uvChoices[1]="−1%"; uvChoices[2]="−2%"; uvChoices[3]="−3%";
            }
            new AlertDialog.Builder(context)
                .setTitle(ArtisanI18n.pick(context,"En yüksek undervolt marjı","Maximum undervolt margin","Marge d'undervolt maximale","Maksymalny margines undervoltingu"))
                .setSingleChoiceItems(uvChoices,margin,(choice,index)->{margin=index;dirty=true;voltage.setText(uvLabel());choice.dismiss();})
                .setNegativeButton(ArtisanI18n.pick(context,"İptal","Cancel","Annuler","Anuluj"),null).show();
        });
        dialog.setOnDismissListener(ignored->main.removeCallbacks(refresh));dialog.show();dialog.getButton(AlertDialog.BUTTON_POSITIVE).setEnabled(false);
        java.util.function.BiConsumer<String,Integer> apply=(selected,selectedMargin)->{
            if(busy||worker.isShutdown())return;busy=true;modes.setEnabled(false);voltage.setEnabled(false);selectedApply.setEnabled(false);stock.setEnabled(false);dialog.getButton(AlertDialog.BUTTON_POSITIVE).setEnabled(false);
            worker.execute(()->{try{
                byte[] config=new JSONObject().put("mode",selected).put("undervolt",selectedMargin).toString().getBytes(StandardCharsets.UTF_8);
                JSONObject result=new JSONObject(new String(ArtisanSettings.broker("performance-config",config),StandardCharsets.UTF_8));main.post(()->{dirty=false;busy=false;display.accept(result);});
            }catch(Exception e){main.post(()->{busy=false;if(dialog.isShowing()){status.setText(ArtisanI18n.pick(context,"Profil uygulanamadı: ","Failed to apply profile: ","Impossible d'appliquer le profil : ","Nie udało się zastosować profilu: ")+ArtisanI18n.localizeBrokerText(context,e.getMessage()));dialog.getButton(AlertDialog.BUTTON_POSITIVE).setEnabled(true);selectedApply.setEnabled(true);stock.setEnabled(true);modes.setEnabled(true);voltage.setEnabled(true);}});}});
        };
        dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(view->apply.accept("auto",margin));
        stock.setOnClickListener(view->apply.accept("stock",0));selectedApply.setOnClickListener(view->apply.accept(mode,margin));refresh.run();return dialog;
    }
}
