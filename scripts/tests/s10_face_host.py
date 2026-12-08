# SPDX-License-Identifier: GPL-3.0-or-later
"""Deterministic JVM doubles for the adapter's Binder protocol (not Android/device tests)."""

RUNTIME_SOURCES = {
    "android/os/RemoteException.java": """package android.os;
public class RemoteException extends Exception { public RemoteException() {} public RemoteException(String m) {super(m);} }""",
    "android/os/DeadObjectException.java": """package android.os;
public class DeadObjectException extends RemoteException {}""",
    "android/os/IBinder.java": """package android.os;
public interface IBinder {
  int INTERFACE_TRANSACTION=1598968902;
  interface DeathRecipient {void binderDied();}
  boolean transact(int code, Parcel data, Parcel reply, int flags) throws RemoteException;
  String getInterfaceDescriptor() throws RemoteException;
  void linkToDeath(DeathRecipient recipient,int flags) throws RemoteException;
}""",
    "android/os/Binder.java": """package android.os;
public class Binder implements IBinder {
  public static int uid=12345;
  private String descriptor;
  public static int getCallingUid() {return uid;}
  public static long clearCallingIdentity() {int old=uid;uid=1000;return old;}
  public static void restoreCallingIdentity(long token) {uid=(int)token;}
  public void attachInterface(IInterface owner,String descriptor) {this.descriptor=descriptor;}
  public String getInterfaceDescriptor() {return descriptor;}
  public void linkToDeath(DeathRecipient recipient,int flags) {}
  public boolean transact(int code,Parcel data,Parcel reply,int flags) throws RemoteException {
    return onTransact(code,data,reply,flags);
  }
  protected boolean onTransact(int code,Parcel data,Parcel reply,int flags) throws RemoteException {return false;}
}""",
    "android/os/Parcel.java": """package android.os;
import java.util.ArrayList;
public final class Parcel {
  private final ArrayList<Object> values=new ArrayList<>(); private int next;
  public static Parcel obtain() {return new Parcel();}
  public void recycle() {}
  public void writeInterfaceToken(String token) {writeString(token);}
  public void enforceInterface(String expected) {if(!expected.equals(readString())) throw new SecurityException();}
  public void writeNoException() {writeInt(0);}
  public void readException() {if(readInt()!=0) throw new IllegalStateException();}
  public void writeInt(int v) {values.add(v);} public int readInt() {return (Integer)values.get(next++);}
  public void writeLong(long v) {values.add(v);} public long readLong() {return (Long)values.get(next++);}
  public void writeString(String v) {values.add(v);} public String readString() {return (String)values.get(next++);}
  public void writeStrongBinder(IBinder v) {values.add(v);} public IBinder readStrongBinder() {return (IBinder)values.get(next++);}
  public void writeByteArray(byte[] v) {values.add(v);} public byte[] createByteArray() {return (byte[])values.get(next++);}
  public void putObject(Object v) {values.add(v);} public Object getObject() {return values.get(next++);}
  public void noMore() {if(next!=values.size()) throw new AssertionError("Unread Parcel values: "+(values.size()-next));}
}""",
    "android/os/Bundle.java": """package android.os;
import java.util.HashMap;
public final class Bundle {
  private final HashMap<String,Object> data=new HashMap<>();
  public void putBoolean(String k,boolean v) {data.put(k,v);} public boolean getBoolean(String k) {return Boolean.TRUE.equals(data.get(k));}
  public void putInt(String k,int v) {data.put(k,v);} public int getInt(String k) {return (Integer)data.get(k);}
  public void putParcelable(String k,Parcelable v) {data.put(k,v);} public Object getParcelable(String k) {return data.get(k);}
  public void writeToParcel(Parcel p,int flags) {p.putObject(this);}
}""",
    "android/os/Looper.java": """package android.os;
public final class Looper {
  static final ThreadLocal<Looper> current=new ThreadLocal<>(); static final Looper main=new Looper();
  public static Looper getMainLooper() {return main;} public static Looper myLooper() {return current.get();}
}""",
    "android/os/Handler.java": """package android.os;
import java.util.*;
public final class Handler {
  private final Looper loop; private boolean draining;
  private final ArrayDeque<Runnable> queue=new ArrayDeque<>();
  private final LinkedHashMap<Runnable,Long> delayed=new LinkedHashMap<>();
  public Handler(Looper loop) {this.loop=loop;} public Looper getLooper() {return loop;}
  public boolean post(Runnable r) {
    queue.add(r); if(draining) return true; draining=true;
    Looper old=Looper.current.get(); Looper.current.set(loop);
    try {while(!queue.isEmpty()) queue.remove().run();}
    finally {draining=false;Looper.current.set(old);} return true;
  }
  public boolean postDelayed(Runnable r,long delay) {delayed.put(r,delay);return true;}
  public void removeCallbacks(Runnable r) {delayed.remove(r);}
  public void expire() {
    ArrayList<Map.Entry<Runnable,Long>> entries=new ArrayList<>(delayed.entrySet());
    entries.sort(Comparator.comparingLong(Map.Entry::getValue));
    for(Map.Entry<Runnable,Long> entry:entries) if(delayed.remove(entry.getKey())!=null) post(entry.getKey());
  }
}""",
    "android/os/HandlerThread.java": """package android.os;
public class HandlerThread extends Thread {private final Looper loop=new Looper();
  public HandlerThread(String name) {super(name);} @Override public synchronized void start() {}
  public Looper getLooper() {return loop;}
}""",
    "android/os/SystemClock.java": """package android.os;
public final class SystemClock {public static long uptimeMillis() {return System.nanoTime()/1000000;}}""",
    "android/os/UserHandle.java": """package android.os;
public final class UserHandle {public static UserHandle getUserHandleForUid(int uid) {return new UserHandle();}}""",
    "android/util/Log.java": """package android.util;
public final class Log {public static int w(String t,String m,Throwable e) {return 0;}
  public static int i(String t,String m) {return 0;}}""",
    "android/view/Surface.java": """package android.view;
public final class Surface implements android.os.Parcelable {
  public boolean valid=true; public boolean isValid() {return valid;}
  public int describeContents() {return 0;} public void writeToParcel(android.os.Parcel p,int f) {}
}""",
    "android/content/ComponentName.java": """package android.content;
public final class ComponentName {public final String pkg,cls;public ComponentName(String p,String c) {pkg=p;cls=c;}}""",
    "android/content/Intent.java": """package android.content;
public final class Intent {public ComponentName component;public Intent setComponent(ComponentName c) {component=c;return this;}}""",
    "android/content/pm/ApplicationInfo.java": """package android.content.pm;
public final class ApplicationInfo {public int uid=12345;}""",
    "android/content/pm/PackageManager.java": """package android.content.pm;
public final class PackageManager {public ApplicationInfo getApplicationInfo(String p,int flags) {return new ApplicationInfo();}}""",
    "android/content/Context.java": """package android.content;
import android.os.*;
public final class Context {
  public static final int BIND_AUTO_CREATE=1, BIND_IMPORTANT=64;
  public IBinder service; public int binds; public boolean available=true;
  public android.hardware.SensorPrivacyManager privacy;
  public <T> T getSystemService(Class<T> type) {
    if (Binder.uid!=1000) throw new SecurityException("Privacy query did not clear caller identity");
    return type.cast(privacy);
  }
  public android.content.pm.PackageManager getPackageManager() {return new android.content.pm.PackageManager();}
  public boolean bindServiceAsUser(Intent i,ServiceConnection c,int flags,UserHandle user) {
    binds++; if(!available) return false; c.onServiceConnected(i.component,service);return true;
  }
  public void unbindService(ServiceConnection c) {}
}""",
    "android/hardware/biometrics/face/V1_0/IBiometricsFaceClientCallback.java": """package android.hardware.biometrics.face.V1_0;
public interface IBiometricsFaceClientCallback {}""",
    "com/android/server/biometrics/sensors/face/aidl/AidlResponseHandler.java": """package com.android.server.biometrics.sensors.face.aidl;
import java.util.*;import java.util.function.Consumer;
public final class AidlResponseHandler {
  public final ArrayList<String> events=new ArrayList<>();
  public void onEnrollmentProgress(int id,int left) {events.add("enrol:"+id+":"+left);}
  public void onLockoutTimed(long ms) {events.add("timed:"+ms);}
  public void onLockoutPermanent() {events.add("permanent");} public void onLockoutCleared() {events.add("cleared");}
  public void handleResponse(Class c,Consumer f,AidlResponseHandler$$ExternalSyntheticLambda1 fallback) {
    f.accept(new com.android.server.biometrics.sensors.AcquisitionClient() {
      public void onAcquired(int acquired,int vendor) {events.add("acquired:"+acquired+":"+vendor);}
    });
  }
}""",
    "com/android/server/biometrics/sensors/face/hidl/HidlToAidlCallbackConverter.java": """package com.android.server.biometrics.sensors.face.hidl;
import java.util.*;import com.android.server.biometrics.sensors.face.aidl.AidlResponseHandler;
public final class HidlToAidlCallbackConverter implements android.hardware.biometrics.face.V1_0.IBiometricsFaceClientCallback {
  public final AidlResponseHandler mAidlResponseHandler=new AidlResponseHandler();
  public ArrayList<String> events() {return mAidlResponseHandler.events;}
  public void onAuthenticated(long device,int id,int user,ArrayList token) {events().add("auth:"+id+":"+user+":"+token.size());}
  public void onRemoved(int user,ArrayList ids) {events().add("removed:"+user+":"+ids);}
  public void onEnumerate(int user,ArrayList ids) {events().add("enumerated:"+user+":"+ids);}
  public void onError(int user,int error,int vendor) {events().add("error:"+user+":"+error+":"+vendor);}
}""",
}

PROTOCOL_HARNESS = r'''package com.android.server.biometrics.sensors.face.hidl;
import android.os.*;
import android.content.Context;
import android.view.Surface;
import java.lang.reflect.Field;
import java.util.*;

public final class HostProtocolTest {
  static final String SERVICE="com.samsung.android.bio.face.IFaceService";
  static final String RECEIVER="com.samsung.android.bio.face.IFaceServiceReceiver";
  static void check(boolean ok) {if(!ok) throw new AssertionError();}
  static ArrayList<Byte> token(int size) {ArrayList<Byte> t=new ArrayList<>();for(int i=0;i<size;i++)t.add((byte)i);return t;}
  static boolean privacy(IBinder token) throws Exception {
    Parcel data=Parcel.obtain(), reply=Parcel.obtain();
    data.writeInterfaceToken("com.android.server.biometrics.sensors.face.S10CameraPrivacy");
    check(token.transact(0x534650,data,reply,0));reply.readException();
    boolean blocked=reply.readInt()!=0;data.noMore();reply.noMore();
    check(Binder.uid==12345);return blocked;
  }
  static Handler deadlines(S10FaceHal hal) throws Exception {
    Field field=S10FaceHal.class.getDeclaredField("mDeadlines");field.setAccessible(true);return (Handler)field.get(hal);
  }
  static final class Service extends Binder {
    int user=-1, enrolCalls, authCalls, cancelCalls, removeCalls;
    IBinder receiver, lastToken; Bundle attr;
    final ArrayList<Integer> codes=new ArrayList<>();
    final ArrayList<Integer> ids=new ArrayList<>(Arrays.asList(7,8));
    Service() {attachInterface(null,SERVICE);}
    void callback(int code, int id, int detail, byte[] hat) throws Exception {
      Parcel p=Parcel.obtain();p.writeInterfaceToken(RECEIVER);p.writeLong(99);
      switch(code) {
        case 1: p.writeInt(id);p.writeInt(user);p.writeInt(detail);break;
        case 2: p.writeInt(id);p.writeString("acquired");break;
        case 3:
          p.writeInt(user);p.writeInt(0);p.writeInt(1);p.writeString("face");p.writeInt(user);
          p.writeInt(id);p.writeLong(99);p.writeByteArray(hat);break;
        case 4: break;
        case 5: p.writeInt(id);p.writeString("error");break;
        case 6: p.writeInt(id);p.writeInt(user);break;
        default: throw new AssertionError();
      }
      receiver.transact(code,p,null,1);p.noMore();
    }
    @Override protected boolean onTransact(int code,Parcel p,Parcel reply,int flags) throws RemoteException {
      p.enforceInterface(SERVICE);codes.add(code);reply.writeNoException();
      switch(code) {
        case 16: user=p.readInt();break;
        case 7:
          check(p.readInt()==user);check(p.readString().equals("android"));reply.writeInt(ids.size());
          for(int id:ids) {reply.writeInt(1);reply.writeString("face");reply.writeInt(user);reply.writeInt(id);reply.writeLong(99);}break;
        case 9: check(p.readStrongBinder()!=null);reply.writeLong(123456789L);break;
        case 10: check(p.readStrongBinder()!=null);reply.writeInt(0);break;
        case 13: check(p.readString().equals("android"));reply.writeLong(987654321L);break;
        case 3: case 1:
          lastToken=p.readStrongBinder();check(lastToken!=null);check(p.readStrongBinder()==null);
          for(int i=0;i<4;i++)check(p.readInt()==0);
          if(code==3) {check(p.createByteArray().length==69);enrolCalls++;} else {check(p.readLong()==777);authCalls++;}
          check(p.readInt()==user);receiver=p.readStrongBinder();check(receiver!=null);
          check(p.readInt()==0);check(p.readString().equals("android"));check(p.readInt()==1);
          attr=(Bundle)p.getObject();check(attr.getBoolean("s10_headless"));
          if(code==1)check(p.createByteArray().length==0);break;
        case 4: case 2:
          IBinder cancellation=p.readStrongBinder();check(cancellation!=null);
          if(lastToken!=null)check(cancellation==lastToken);if(code==2)check(p.readString().equals("android"));cancelCalls++;break;
        case 5:
          check(p.readStrongBinder()!=null);int id=p.readInt();check(p.readInt()==user);check(p.readInt()==user);
          receiver=p.readStrongBinder();removeCalls++;
          try {callback(6,id,0,null);} catch(Exception e) {throw new AssertionError(e);}break;
        case 15: check(p.createByteArray().length==69);break;
        case 19: reply.writeInt(0);break;
        case 22: reply.writeInt(1);break;
        case 25: reply.writeString("test-ta");break;
        case 17: case 18: case 23: case 24: break;
        default: throw new AssertionError("Unexpected transaction "+code);
      }
      p.noMore();return true;
    }
  }
  public static void main(String[] args) throws Exception {
    Context context=new Context();Service service=new Service();context.service=service;
    S10FaceHal hal=S10FaceHal.getOrCreate(context,42);
    HidlToAidlCallbackConverter callback=new HidlToAidlCallbackConverter();
    check(hal.setCallback(callback).value==43);check(context.binds==0);
    check(hal.setActiveUser(10,"ignored")==0);check(context.binds==0);
    hal.enumerate();
    // A connection is posted, never waited for in getOrCreate/setCallback.
    Field worker=S10FaceHal.class.getDeclaredField("mWorker");worker.setAccessible(true);
    ((Handler)worker.get(hal)).expire();
    check(context.binds==1);check(callback.events().contains("enumerated:10:[7, 8]"));
    check(hal.generateChallenge().value==123456789L);check(hal.revokeChallenge()==0);
    check(hal.getAuthenticatorId().value==987654321L);
    Surface preview=new Surface();S10FaceHal.setPendingPreviewSurface(preview);
    hal.enroll(token(69),new ArrayList<>());check(service.enrolCalls==1);
    check(service.attr.getParcelable("s10_preview_surface")==preview);
    check(privacy(service.lastToken)); // Missing privacy service fails closed.
    for(int bits=0;bits<8;bits++) {
      context.privacy=new android.hardware.SensorPrivacyManager((bits&1)!=0,(bits&2)!=0,(bits&4)!=0);
      check(privacy(service.lastToken)==(bits!=0));
    }
    Binder.uid=999;
    try {privacy(service.lastToken);throw new AssertionError("Untrusted privacy query accepted");}
    catch(SecurityException expected) {} finally {Binder.uid=12345;}
    IBinder completedToken=service.lastToken;
    int start=callback.events().size();
    // Recorded stock sequence: increasing completed percent, including initial zero.
    for(int progress:new int[]{0,15,85,95,97}) {
      service.callback(1,9,progress,null);
      check(privacy(completedToken)); // An intermediate result must not finish the operation.
    }
    service.callback(1,9,100,null);
    try {privacy(completedToken);throw new AssertionError("Expired privacy query accepted");}
    catch(SecurityException expected) {}
    check(callback.events().subList(start,callback.events().size()).equals(Arrays.asList(
        "enrol:9:100","enrol:9:85","enrol:9:15","enrol:9:5","enrol:9:3","enrol:9:0")));
    int count=callback.events().size();service.callback(1,9,100,null);deadlines(hal).expire();
    check(callback.events().size()==count); // No duplicate completion or late timeout.
    for(int invalid:new int[]{-1,101}) {
      hal.enroll(token(69),new ArrayList<>());count=callback.events().size();
      service.callback(1,9,invalid,null);
      check(callback.events().subList(count,callback.events().size()).equals(Arrays.asList("error:10:2:0")));
    }
    hal.authenticate(777);check(service.authCalls==1);check(service.attr.getParcelable("s10_preview_surface")==null);
    service.callback(2,5,0,null);check(callback.events().contains("acquired:4:0"));
    service.callback(4,0,0,null);check(callback.events().contains("auth:0:10:0"));
    service.callback(3,7,0,null);check(callback.events().contains("auth:7:10:0")); // No fabricated HAT.
    hal.authenticate(777);service.callback(3,7,0,new byte[69]);check(callback.events().contains("auth:7:10:69"));
    hal.authenticate(777);service.callback(3,7,0,new byte[3]);check(callback.events().contains("auth:7:10:0"));
    hal.authenticate(777);service.callback(5,10001,0,null);check(callback.events().contains("timed:30000"));
    hal.authenticate(777);service.callback(5,10002,0,null);check(callback.events().contains("permanent"));
    hal.authenticate(777);hal.cancel();
    count=callback.events().size();service.callback(3,7,0,null);check(callback.events().size()==count);
    service.callback(1,7,0,null);check(callback.events().size()==count);
    deadlines(hal).expire();check(service.cancelCalls>=1);
    check(callback.events().contains("error:10:5:0"));
    count=callback.events().size();service.callback(3,7,0,null);check(callback.events().size()==count);
    hal.remove(0);check(service.removeCalls==2);check(callback.events().contains("removed:10:[7, 8]"));
    check(hal.resetLockout(token(1))==1);check(hal.resetLockout(token(69))==0);check(callback.events().contains("cleared"));
    hal.userActivity();check(service.codes.contains(22));
    check(hal.sehPauseEnrollment()==0 && hal.sehResumeEnrollment()==0);
    hal.sehOpenTaSession();hal.sehCloseTaSession();check(!hal.sehIsTaSessionClosed());check(hal.sehGetTaInfo().equals("test-ta"));
    check(hal.getFeature(0,7).status==2);check(hal.setFeature(0,true,token(69),7)==2);
    check(hal.sehSetFaceTag(token(0))==2);
    hal.authenticate(777);Binder.uid=999;
    try {service.callback(3,7,0,null);throw new AssertionError("Untrusted callback accepted");}
    catch(SecurityException expected) {} finally {Binder.uid=12345;}
    hal.cancel();deadlines(hal).expire();
    check(hal.setActiveUser(11,"ignored")==0);hal.enumerate();check(callback.events().contains("enumerated:11:[7, 8]"));
    check(hal.setActiveUser(-1,"ignored")==1);
    Service replacement=new Service();
    Field active=S10FaceHal.class.getDeclaredField("mService");active.setAccessible(true);active.set(hal,replacement);
    hal.authenticate(777);
    java.lang.reflect.Method disconnect=S10FaceHal.class.getDeclaredMethod("disconnected",IBinder.class);disconnect.setAccessible(true);
    count=callback.events().size();disconnect.invoke(hal,service);check(callback.events().size()==count);
    replacement.callback(3,8,0,null);check(callback.events().contains("auth:8:11:0"));
    Context pending=new Context();Service pendingService=new Service();pending.service=pendingService;
    S10FaceHal cancelledBeforeBind=S10FaceHal.getOrCreate(pending,44);
    HidlToAidlCallbackConverter pendingCallback=new HidlToAidlCallbackConverter();cancelledBeforeBind.setCallback(pendingCallback);
    cancelledBeforeBind.authenticate(777);cancelledBeforeBind.cancel();
    ((Handler)worker.get(cancelledBeforeBind)).expire();deadlines(cancelledBeforeBind).expire();
    check(pendingService.authCalls==0);check(pendingCallback.events().contains("error:0:5:0"));
    Context absent=new Context();absent.available=false;
    S10FaceHal unavailable=S10FaceHal.getOrCreate(absent,43);HidlToAidlCallbackConverter failed=new HidlToAidlCallbackConverter();
    unavailable.setCallback(failed);unavailable.authenticate(777);deadlines(unavailable).expire();
    check(failed.events().contains("error:0:1:0"));
    System.out.println("HOST_FACE_BINDER_PROTOCOL_PASS");
  }
}'''
