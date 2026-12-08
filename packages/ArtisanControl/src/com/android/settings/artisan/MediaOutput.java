// SPDX-License-Identifier: GPL-3.0-or-later
package com.android.settings.artisan;

import android.content.Context;
import android.content.res.Configuration;
import android.media.AudioAttributes;
import android.media.AudioDeviceInfo;
import android.media.AudioManager;
import android.os.LocaleList;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Method;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;

/** Uses the system media strategy, rather than the unrelated speakerphone/call route. */
public final class MediaOutput {
    private final Context context;
    private final AudioManager audio;
    private final Object strategy;
    private final Class<?> strategyType, deviceType;
    private final AudioAttributes attributes=new AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA).build();

    private static String lang(Context context){
        Locale locale=null;
        if(context!=null&&context.getResources()!=null){
            Configuration cfg=context.getResources().getConfiguration();
            if(cfg!=null){
                LocaleList list=cfg.getLocales();
                locale=(list!=null&&!list.isEmpty())?list.get(0):cfg.locale;
            }
        }
        if(locale==null)locale=Locale.getDefault();
        if(locale==null)return "en";
        String l=locale.getLanguage();
        if("tr".equalsIgnoreCase(l))return "tr";
        if("fr".equalsIgnoreCase(l))return "fr";
        if("pl".equalsIgnoreCase(l))return "pl";
        return "en";
    }
    private static String pick(Context context,String tr,String en,String fr,String pl){
        String l=lang(context);
        if("tr".equals(l))return tr;
        if("fr".equals(l))return fr;
        if("pl".equals(l))return pl;
        return en;
    }

    public static final class State {
        public final List<AudioDeviceInfo> outputs, routed;
        public final int selected;
        private final List<?> preferred;
        private final Context context;
        State(Context context,List<AudioDeviceInfo> outputs,List<AudioDeviceInfo> routed,List<?> preferred,int selected){
            this.context=context;this.outputs=outputs;this.routed=routed;this.preferred=preferred;this.selected=selected;
        }
        public String actual(){
            List<String> names=new ArrayList<>();for(AudioDeviceInfo device:routed)names.add(label(context,device));
            return names.isEmpty()?pick(context,"Yönlendirme bekleniyor","Waiting for routing","En attente de routage","Oczekiwanie na przekierowanie"):String.join(", ",names);
        }
    }

    public MediaOutput(Context context)throws Exception{
        this.context=context;
        audio=context.getSystemService(AudioManager.class);
        if(audio==null)throw new IllegalStateException(pick(context,"Ses hizmeti kullanılamıyor","Audio service unavailable","Service audio indisponible","Usługa audio jest niedostępna"));
        strategyType=Class.forName("android.media.audiopolicy.AudioProductStrategy");
        deviceType=Class.forName("android.media.AudioDeviceAttributes");
        strategy=invoke(strategyType.getMethod("getAudioProductStrategyForAudioAttributes",AudioAttributes.class,boolean.class),null,attributes,false);
        if(strategy==null)throw new IllegalStateException(pick(context,"Medya ses stratejisi bulunamadı","Media audio strategy not found","Stratégie audio média introuvable","Nie znaleziono strategii audio multimediów"));
        int stream=(Integer)invoke(strategyType.getMethod("getLegacyStreamTypeForAudioAttributes",AudioAttributes.class),strategy,attributes);
        if(stream!=AudioManager.STREAM_MUSIC)throw new IllegalStateException(pick(context,"Beklenmeyen medya ses stratejisi","Unexpected media audio strategy","Stratégie audio média inattendue","Nieoczekiwana strategia audio multimediów"));
    }
    public AudioManager manager(){return audio;}
    private static Object invoke(Method method,Object receiver,Object...args)throws Exception{
        try{return method.invoke(receiver,args);}catch(InvocationTargetException error){
            Throwable cause=error.getCause();if(cause instanceof Exception)throw (Exception)cause;throw error;
        }
    }
    private Object api(String method,Class<?>[] types,Object...args)throws Exception{
        return invoke(AudioManager.class.getMethod(method,types),audio,args);
    }
    private static boolean same(AudioDeviceInfo first,AudioDeviceInfo second){
        return first.getType()==second.getType()&&first.getAddress().equals(second.getAddress());
    }
    private boolean matches(Object preferred,AudioDeviceInfo device)throws Exception{
        return (Integer)invoke(deviceType.getMethod("getType"),preferred)==device.getType()
                &&device.getAddress().equals(invoke(deviceType.getMethod("getAddress"),preferred));
    }
    private static boolean selectable(AudioDeviceInfo device){
        if(!device.isSink())return false;
        switch(device.getType()){
            case AudioDeviceInfo.TYPE_BUILTIN_SPEAKER:case AudioDeviceInfo.TYPE_WIRED_HEADSET:
            case AudioDeviceInfo.TYPE_WIRED_HEADPHONES:case AudioDeviceInfo.TYPE_BLUETOOTH_A2DP:
            case AudioDeviceInfo.TYPE_HDMI:case AudioDeviceInfo.TYPE_HDMI_ARC:case AudioDeviceInfo.TYPE_HDMI_EARC:
            case AudioDeviceInfo.TYPE_USB_DEVICE:case AudioDeviceInfo.TYPE_USB_HEADSET:
            case AudioDeviceInfo.TYPE_LINE_ANALOG:case AudioDeviceInfo.TYPE_LINE_DIGITAL:
            case AudioDeviceInfo.TYPE_BLE_HEADSET:case AudioDeviceInfo.TYPE_BLE_SPEAKER:
            case AudioDeviceInfo.TYPE_BLE_BROADCAST:case AudioDeviceInfo.TYPE_HEARING_AID:return true;
            default:return false;
        }
    }
    public State snapshot()throws Exception{
        List<AudioDeviceInfo> outputs=new ArrayList<>();
        for(AudioDeviceInfo device:audio.getDevices(AudioManager.GET_DEVICES_OUTPUTS))if(selectable(device))outputs.add(device);
        List<?> preferred=(List<?>)api("getPreferredDevicesForStrategy",new Class<?>[]{strategyType},strategy);
        List<AudioDeviceInfo> routed=new ArrayList<>();
        for(Object device:(List<?>)api("getAudioDevicesForAttributes",new Class<?>[]{AudioAttributes.class},attributes))routed.add((AudioDeviceInfo)device);
        int selected=preferred.isEmpty()?0:-1;
        if(preferred.size()==1)for(int i=0;i<outputs.size();i++)if(matches(preferred.get(0),outputs.get(i)))selected=i+1;
        return new State(context,outputs,routed,preferred,selected);
    }
    private boolean set(List<?> preferred)throws Exception{
        return preferred.isEmpty()?(Boolean)api("removePreferredDeviceForStrategy",new Class<?>[]{strategyType},strategy)
                :(Boolean)api("setPreferredDevicesForStrategy",new Class<?>[]{strategyType,List.class},strategy,preferred);
    }
    public State select(AudioDeviceInfo requested)throws Exception{
        State previous=snapshot();AudioDeviceInfo target=null;
        if(requested!=null){
            for(AudioDeviceInfo connected:previous.outputs)if(connected.getId()==requested.getId()&&same(connected,requested))target=connected;
            if(target==null)throw new IllegalStateException(pick(context,"Seçilen ses çıkışının bağlantısı kesildi. Listeyi yenile.","Selected audio output disconnected. Refresh the list.","La sortie audio sélectionnée s'est déconnectée. Actualisez la liste.","Wybrane wyjście audio zostało rozłączone. Odśwież listę."));
        }else if(previous.preferred.isEmpty())return previous;
        List<Object> preferred=new ArrayList<>();
        if(target!=null)preferred.add(deviceType.getConstructor(AudioDeviceInfo.class).newInstance(target));
        if(!set(preferred))throw new IllegalStateException(pick(context,"Sistem ses çıkışı tercihini kabul etmedi","System rejected audio output preference","Le système a refusé la préférence de sortie audio","System odrzucił preferencję wyjścia audio"));
        try{
            for(int attempt=0;attempt<20;attempt++){
                State current=snapshot();boolean verified=target==null?current.preferred.isEmpty():
                        current.preferred.size()==1&&matches(current.preferred.get(0),target);
                if(target!=null){boolean routed=false;for(AudioDeviceInfo device:current.routed)routed|=same(device,target);verified&=routed;}
                if(verified)return current;
                Thread.sleep(100);
            }
            throw new IllegalStateException(pick(context,"Seçim uygulandı ancak medya bu çıkışa yönlenmedi; önceki tercih geri yükleniyor.","Selection applied but media did not route to this output; restoring previous preference.","Sélection appliquée mais le média n'a pas basculé vers cette sortie ; restauration précédente.","Zastosowano wybór, ale dźwięk nie trafił na to wyjście; przywracanie poprzedniej preferencji."));
        }catch(Exception error){
            if(!set(previous.preferred))throw new IllegalStateException(pick(context,"Ses yönlendirmesi doğrulanamadı; Otomatik seçeneğiyle tercihi temizle.","Audio routing could not be verified; clear preference with Automatic.","Impossible de vérifier le routage audio ; effacez avec Automatique.","Nie udało się zweryfikować kierowania dźwięku; wyczyść ustawienie opcją Automatycznie."),error);
            throw error;
        }
    }
    public static String label(AudioDeviceInfo device){return label(null,device);}
    public static String label(Context context,AudioDeviceInfo device){
        String type;
        switch(device.getType()){
            case AudioDeviceInfo.TYPE_BUILTIN_SPEAKER:return pick(context,"Telefon hoparlörü","Phone speaker","Haut-parleur du téléphone","Głośnik telefonu");
            case AudioDeviceInfo.TYPE_HDMI:case AudioDeviceInfo.TYPE_HDMI_ARC:case AudioDeviceInfo.TYPE_HDMI_EARC:type="TV / HDMI / DisplayPort";break;
            case AudioDeviceInfo.TYPE_USB_DEVICE:case AudioDeviceInfo.TYPE_USB_HEADSET:type=pick(context,"USB ses","USB audio","Audio USB","Dźwięk USB");break;
            case AudioDeviceInfo.TYPE_BLUETOOTH_A2DP:case AudioDeviceInfo.TYPE_BLE_HEADSET:
            case AudioDeviceInfo.TYPE_BLE_SPEAKER:case AudioDeviceInfo.TYPE_BLE_BROADCAST:type="Bluetooth";break;
            case AudioDeviceInfo.TYPE_WIRED_HEADSET:case AudioDeviceInfo.TYPE_WIRED_HEADPHONES:type=pick(context,"Kablolu kulaklık","Wired headphones","Casque filaire","Słuchawki przewodowe");break;
            case AudioDeviceInfo.TYPE_HEARING_AID:type=pick(context,"İşitme cihazı","Hearing aid","Appareil auditif","Aparat słuchowy");break;
            default:type=pick(context,"Ses çıkışı","Audio output","Sortie audio","Wyjście audio");
        }
        String name=String.valueOf(device.getProductName()).trim();
        return name.isEmpty()||name.matches("[0-9]+")||"null".equals(name)?type:type+" — "+name;
    }
}
