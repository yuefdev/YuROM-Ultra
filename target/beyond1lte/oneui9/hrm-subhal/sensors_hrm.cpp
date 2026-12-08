// SPDX-License-Identifier: GPL-3.0-or-later
// YuROM Ultra V35 R37 r7 — Exynos S10/S10+ HIDL 2.0 Sensors MultiHAL HRM/SpO2 wrapper.
// Wraps /vendor/lib64/sensors.bio.so and synthesizes 65562 (com.samsung.sensor.bio_hrm)
// and 21 (android.sensor.heart_rate) via stock Samsung libhr.so.

#include "hidl_sensors_abi.h"

#ifdef S10_HRM_HOST_TEST
extern "C" const char* getenv(const char* name);
#endif

using android::sp;
using android::hardware::LibcxxFuncBox;
using android::hardware::LibcxxString;
using android::hardware::LibcxxVector;
using android::hardware::ReturnVal;
using android::hardware::ReturnVoid;
using android::hardware::hidl_vec;
using android::hardware::sensors::V1_0::Event;
using android::hardware::sensors::V1_0::OperationMode;
using android::hardware::sensors::V1_0::Result;
using android::hardware::sensors::V1_0::SensorInfo;
using android::hardware::sensors::V2_0::ISensorsCallback;
using android::hardware::sensors::V2_0::implementation::IHalProxyCallback;
using android::hardware::sensors::V2_0::implementation::ISensorsSubHal;
using android::hardware::sensors::V2_0::implementation::ScopedWakelock;

namespace {

constexpr const char* kTag = "S10HrmSubHal";
constexpr uint32_t kSubHal20Version = 0x02000000U;

constexpr int32_t kTypeRawBio = 65561;          // 0x10019 com.samsung.sensor.bio
constexpr int32_t kTypeBioHrm = 65562;          // 0x1001a com.samsung.sensor.bio_hrm
constexpr int32_t kTypeHeartRate = 21;          // android.sensor.heart_rate
constexpr int32_t kTypeMetaData = 0;            // META_DATA
constexpr uint32_t kMetaDataFlushComplete = 1;
constexpr uint32_t kFlagOnChangeMode = 2;
constexpr int64_t kRawPpgPeriodNs = 10000000LL; // 100 Hz

constexpr int32_t kHandleBioHrm = 100;
constexpr int32_t kHandleHeartRate = 101;

using HrResetStateFn = void (*)(int);
using HrCloseStateFn = void (*)();
using HrGetVersionFn = void (*)(char*);
using HrSpo2AlgExtFn = void (*)(int, int, int, float*, float*, float*, float*, int*, float, float, float);
using GetSubHalFn = ISensorsSubHal* (*)(uint32_t*);

struct LibHrApi {
    void* handle = nullptr;
    HrResetStateFn reset_state = nullptr;
    HrCloseStateFn close_state = nullptr;
    HrGetVersionFn get_version = nullptr;
    HrSpo2AlgExtFn hrspo2_alg_ext = nullptr;
    bool loaded = false;

    bool load() {
        if (loaded) return true;
        const char* paths[4] = {
#ifdef S10_HRM_HOST_TEST
            getenv("S10_HRM_LIBHR_SO"),
#else
            nullptr,
#endif
            "/vendor/lib64/libhr.so",
            "/system/vendor/lib64/libhr.so",
            "libhr.so",
        };
        for (const char* p : paths) {
            if (!p || !p[0]) continue;
            handle = dlopen(p, RTLD_NOW);
            if (handle) {
                __android_log_print(ANDROID_LOG_INFO, kTag, "Loaded libhr from %s", p);
                break;
            }
        }
        if (!handle) {
            __android_log_print(ANDROID_LOG_ERROR, kTag, "Failed to dlopen libhr.so: %s", dlerror());
            return false;
        }
        reset_state = reinterpret_cast<HrResetStateFn>(dlsym(handle, "_Z11reset_statei"));
        close_state = reinterpret_cast<HrCloseStateFn>(dlsym(handle, "_Z11close_statev"));
        get_version = reinterpret_cast<HrGetVersionFn>(dlsym(handle, "_Z10getVersionPc"));
        hrspo2_alg_ext = reinterpret_cast<HrSpo2AlgExtFn>(dlsym(handle, "_Z14hrspo2_alg_extiiiPfS_S_S_Pifff"));
        if (!reset_state || !close_state || !hrspo2_alg_ext) {
            __android_log_print(ANDROID_LOG_ERROR, kTag, "Missing required libhr.so symbols");
            dlclose(handle);
            handle = nullptr;
            reset_state = nullptr;
            close_state = nullptr;
            get_version = nullptr;
            hrspo2_alg_ext = nullptr;
            return false;
        }
        if (get_version) {
            char ver[64];
            memset(ver, 0, sizeof(ver));
            get_version(ver);
            __android_log_print(ANDROID_LOG_INFO, kTag, "libhr.so ready (ver=%s)", ver);
        }
        loaded = true;
        return true;
    }
};

struct EventBuffer {
    Event* data = nullptr;
    size_t count = 0;
    size_t capacity = 0;

    ~EventBuffer() { if (data) free(data); }

    bool push(const Event& ev) {
        if (count == capacity) {
            size_t next_cap = capacity ? capacity * 2 : 16;
            Event* next = static_cast<Event*>(malloc(next_cap * sizeof(Event)));
            if (!next) return false;
            if (data && count) memcpy(next, data, count * sizeof(Event));
            if (data) free(data);
            data = next;
            capacity = next_cap;
        }
        data[count++] = ev;
        return true;
    }

    LibcxxVector<Event> as_vec() const {
        return LibcxxVector<Event>{data, data + count, data + capacity};
    }
};

struct SensorInfoList {
    SensorInfo* data = nullptr;
    size_t count = 0;
    size_t capacity = 0;

    ~SensorInfoList() { clear(); }

    void clear() {
        if (data) {
            for (size_t i = 0; i < count; ++i) data[i].~SensorInfo();
            free(data);
            data = nullptr;
        }
        count = 0;
        capacity = 0;
    }

    bool reserve(size_t n) {
        if (n <= capacity) return true;
        SensorInfo* next = static_cast<SensorInfo*>(malloc(n * sizeof(SensorInfo)));
        if (!next) return false;
        for (size_t i = 0; i < count; ++i) {
            new (&next[i]) SensorInfo();
            copy_info(next[i], data[i]);
        }
        if (data) {
            for (size_t i = 0; i < count; ++i) data[i].~SensorInfo();
            free(data);
        }
        data = next;
        capacity = n;
        return true;
    }

    static void copy_info(SensorInfo& dst, const SensorInfo& src) {
        dst.sensorHandle = src.sensorHandle;
        dst.pad0 = 0;
        dst.name = src.name;
        dst.vendor = src.vendor;
        dst.version = src.version;
        dst.type = src.type;
        dst.typeAsString = src.typeAsString;
        dst.maxRange = src.maxRange;
        dst.resolution = src.resolution;
        dst.power = src.power;
        dst.minDelay = src.minDelay;
        dst.fifoReservedEventCount = src.fifoReservedEventCount;
        dst.fifoMaxEventCount = src.fifoMaxEventCount;
        dst.requiredPermission = src.requiredPermission;
        dst.maxDelay = src.maxDelay;
        dst.flags = src.flags;
    }

    SensorInfo* emplace_back() {
        if (count == capacity && !reserve(capacity ? capacity * 2 : 16)) return nullptr;
        SensorInfo* slot = new (&data[count]) SensorInfo();
        slot->sensorHandle = 0;
        slot->pad0 = 0;
        slot->version = 0;
        slot->type = 0;
        slot->maxRange = 0.0f;
        slot->resolution = 0.0f;
        slot->power = 0.0f;
        slot->minDelay = 0;
        slot->fifoReservedEventCount = 0;
        slot->fifoMaxEventCount = 0;
        slot->maxDelay = 0;
        slot->flags = 0;
        ++count;
        return slot;
    }
};

class HrmSubHal;

class HrmCallbackProxy final : public IHalProxyCallback {
public:
    HrmCallbackProxy(HrmSubHal* owner, const sp<IHalProxyCallback>& upstream)
        : owner_(owner), upstream_(upstream) {}

    bool isRemote() const override { return upstream_ ? upstream_->isRemote() : false; }
    ReturnVoid interfaceChain(void* cb) override { return upstream_ ? upstream_->interfaceChain(cb) : ReturnVoid::ok(); }
    ReturnVoid debug(const void* fd, const void* opt) override { return upstream_ ? upstream_->debug(fd, opt) : ReturnVoid::ok(); }
    ReturnVoid interfaceDescriptor(void* cb) override { return upstream_ ? upstream_->interfaceDescriptor(cb) : ReturnVoid::ok(); }
    ReturnVoid getHashChain(void* cb) override { return upstream_ ? upstream_->getHashChain(cb) : ReturnVoid::ok(); }
    ReturnVoid setHALInstrumentation() override { return upstream_ ? upstream_->setHALInstrumentation() : ReturnVoid::ok(); }
    ReturnVal<bool> linkToDeath(const void* r, uint64_t c) override { return upstream_ ? upstream_->linkToDeath(r, c) : ReturnVal<bool>::make(false); }
    ReturnVoid ping() override { return upstream_ ? upstream_->ping() : ReturnVoid::ok(); }
    ReturnVoid getDebugInfo(void* cb) override { return upstream_ ? upstream_->getDebugInfo(cb) : ReturnVoid::ok(); }
    ReturnVoid notifySyspropsChanged() override { return upstream_ ? upstream_->notifySyspropsChanged() : ReturnVoid::ok(); }
    ReturnVal<bool> unlinkToDeath(const void* r) override { return upstream_ ? upstream_->unlinkToDeath(r) : ReturnVal<bool>::make(false); }
    ReturnVoid onDynamicSensorsConnected(const hidl_vec<SensorInfo>& infos) override {
        return upstream_ ? upstream_->onDynamicSensorsConnected(infos) : ReturnVoid::ok();
    }
    ReturnVoid onDynamicSensorsDisconnected(const hidl_vec<int32_t>& handles) override {
        return upstream_ ? upstream_->onDynamicSensorsDisconnected(handles) : ReturnVoid::ok();
    }
    void postEvents(const LibcxxVector<Event>& events, ScopedWakelock wakelock) override;
    ScopedWakelock createScopedWakelock(bool lock) override { return upstream_->createScopedWakelock(lock); }

    static void operator delete(void* p) noexcept { free(p); }

private:
    HrmSubHal* owner_;
    sp<IHalProxyCallback> upstream_;
};

class HrmSubHal final : public ISensorsSubHal {
public:
    HrmSubHal() : mutex_{} {
        load_inner();
        libhr_.load();
    }

    static void operator delete(void*) noexcept {}

    bool isRemote() const override { return inner_ ? inner_->isRemote() : false; }
    ReturnVoid interfaceChain(void* cb) override { return inner_ ? inner_->interfaceChain(cb) : ReturnVoid::ok(); }
    ReturnVoid debug(const void* fd, const void* opt) override { return inner_ ? inner_->debug(fd, opt) : ReturnVoid::ok(); }
    ReturnVoid interfaceDescriptor(void* cb) override { return inner_ ? inner_->interfaceDescriptor(cb) : ReturnVoid::ok(); }
    ReturnVoid getHashChain(void* cb) override { return inner_ ? inner_->getHashChain(cb) : ReturnVoid::ok(); }
    ReturnVoid setHALInstrumentation() override { return inner_ ? inner_->setHALInstrumentation() : ReturnVoid::ok(); }
    ReturnVal<bool> linkToDeath(const void* r, uint64_t c) override { return inner_ ? inner_->linkToDeath(r, c) : ReturnVal<bool>::make(false); }
    ReturnVoid ping() override { return inner_ ? inner_->ping() : ReturnVoid::ok(); }
    ReturnVoid getDebugInfo(void* cb) override { return inner_ ? inner_->getDebugInfo(cb) : ReturnVoid::ok(); }
    ReturnVoid notifySyspropsChanged() override { return inner_ ? inner_->notifySyspropsChanged() : ReturnVoid::ok(); }
    ReturnVal<bool> unlinkToDeath(const void* r) override { return inner_ ? inner_->unlinkToDeath(r) : ReturnVal<bool>::make(false); }

    ReturnVoid getSensorsList(getSensorsList_cb _hidl_cb) override {
        SensorInfoList list;
        if (inner_) {
            struct Collector { HrmSubHal* self; SensorInfoList* list; } ctx{this, &list};
            LibcxxFuncBox<hidl_vec<SensorInfo>, Collector> cb_box{};
            auto inner_cb = cb_box.bind(
                &ctx, [](Collector* c, const hidl_vec<SensorInfo>& upstream) {
                    c->list->reserve(upstream.mSize + 2);
                    for (uint32_t i = 0; i < upstream.mSize; ++i) {
                        const SensorInfo& s = upstream.mBuffer[i];
                        SensorInfo* dst = c->list->emplace_back();
                        if (dst) SensorInfoList::copy_info(*dst, s);
                        if (s.type == kTypeRawBio) {
                            pthread_mutex_lock(&c->self->mutex_);
                            c->self->raw_ppg_handle_ = s.sensorHandle;
                            c->self->raw_ppg_power_ = s.power > 0.0f ? s.power : 0.5f;
                            pthread_mutex_unlock(&c->self->mutex_);
                        }
                    }
                });
            (void)inner_->getSensorsList(inner_cb);
        }

        pthread_mutex_lock(&mutex_);
        int32_t raw_handle = raw_ppg_handle_;
        float raw_power = raw_ppg_power_;
        bool hr_ready = libhr_.load();
        pthread_mutex_unlock(&mutex_);

        if (raw_handle >= 0 && hr_ready) {
            if (SensorInfo* hrm = list.emplace_back()) {
                hrm->sensorHandle = kHandleBioHrm;
                hrm->name = "HRM Sensor";
                hrm->vendor = "Samsung Electronics";
                hrm->version = 1;
                hrm->type = kTypeBioHrm;
                hrm->typeAsString = "com.samsung.sensor.bio_hrm";
                hrm->maxRange = 200.0f;
                hrm->resolution = 1.0f;
                hrm->power = raw_power;
                hrm->minDelay = 0;
                hrm->requiredPermission = "com.samsung.permission.SSENSOR";
                hrm->flags = kFlagOnChangeMode;
            }
            if (SensorInfo* hr = list.emplace_back()) {
                hr->sensorHandle = kHandleHeartRate;
                hr->name = "HeartRate Sensor";
                hr->vendor = "Samsung Electronics";
                hr->version = 1;
                hr->type = kTypeHeartRate;
                hr->typeAsString = "android.sensor.heart_rate";
                hr->maxRange = 200.0f;
                hr->resolution = 1.0f;
                hr->power = raw_power;
                hr->minDelay = 1000000;
                hr->requiredPermission = "android.permission.BODY_SENSORS";
                hr->flags = kFlagOnChangeMode;
            }
            __android_log_print(ANDROID_LOG_INFO, kTag,
                                "Registered HRM (65562) & HeartRate (21) sensors backed by raw handle=%d",
                                raw_handle);
        }

        hidl_vec<SensorInfo> out{};
        out.mBuffer = list.data;
        out.mSize = static_cast<uint32_t>(list.count);
        out.mOwnsBuffer = false;
        _hidl_cb.invoke(out);
        return ReturnVoid::ok();
    }

    ReturnVal<Result> setOperationMode(OperationMode mode) override {
        return inner_ ? inner_->setOperationMode(mode) : ReturnVal<Result>::make(Result::INVALID_OPERATION);
    }

    ReturnVal<Result> activate(int32_t sensorHandle, bool enabled) override {
        if (!inner_) return ReturnVal<Result>::make(Result::INVALID_OPERATION);

        if (sensorHandle == kHandleBioHrm || sensorHandle == kHandleHeartRate) {
            int32_t raw_handle = -1;
            bool need_raw_enable = false;
            bool need_raw_disable = false;

            pthread_mutex_lock(&mutex_);
            raw_handle = raw_ppg_handle_;
            if (raw_handle < 0 || !libhr_.load()) {
                pthread_mutex_unlock(&mutex_);
                return ReturnVal<Result>::make(Result::BAD_VALUE);
            }
            bool was_virtual = hrm_active_ || hr_active_;
            if (sensorHandle == kHandleBioHrm) {
                hrm_active_ = enabled;
                if (enabled) hrm_first_sample_ = true;
            } else {
                hr_active_ = enabled;
            }
            bool now_virtual = hrm_active_ || hr_active_;
            if (!was_virtual && now_virtual) {
                libhr_.reset_state(0);
                if (!raw_client_active_) need_raw_enable = true;
            } else if (was_virtual && !now_virtual) {
                libhr_.close_state();
                if (!raw_client_active_) need_raw_disable = true;
            }
            pthread_mutex_unlock(&mutex_);

            if (need_raw_enable) {
                (void)inner_->batch(raw_handle, kRawPpgPeriodNs, 0);
                auto r = inner_->activate(raw_handle, true);
                if (r.val != Result::OK) {
                    pthread_mutex_lock(&mutex_);
                    if (sensorHandle == kHandleBioHrm) hrm_active_ = false;
                    else hr_active_ = false;
                    if (!hrm_active_ && !hr_active_) libhr_.close_state();
                    pthread_mutex_unlock(&mutex_);
                    return r;
                }
            } else if (need_raw_disable) {
                (void)inner_->activate(raw_handle, false);
            }
            return ReturnVal<Result>::make(Result::OK);
        }

        pthread_mutex_lock(&mutex_);
        bool is_raw = (sensorHandle == raw_ppg_handle_ && raw_ppg_handle_ >= 0);
        bool keep_raw = false;
        if (is_raw) {
            raw_client_active_ = enabled;
            keep_raw = (!enabled && (hrm_active_ || hr_active_));
        }
        pthread_mutex_unlock(&mutex_);
        if (keep_raw) return ReturnVal<Result>::make(Result::OK);
        return inner_->activate(sensorHandle, enabled);
    }

    ReturnVal<Result> initialize(const void* evq, const void* wakeq, const sp<ISensorsCallback>& cb) override {
        return inner_ ? inner_->initialize(evq, wakeq, cb) : ReturnVal<Result>::make(Result::INVALID_OPERATION);
    }

    ReturnVal<Result> batch(int32_t sensorHandle, int64_t samplingPeriodNs, int64_t maxReportLatencyNs) override {
        if (sensorHandle == kHandleBioHrm || sensorHandle == kHandleHeartRate) {
            if (samplingPeriodNs < 0 || maxReportLatencyNs < 0) return ReturnVal<Result>::make(Result::BAD_VALUE);
            return ReturnVal<Result>::make(Result::OK);
        }
        return inner_ ? inner_->batch(sensorHandle, samplingPeriodNs, maxReportLatencyNs)
                      : ReturnVal<Result>::make(Result::INVALID_OPERATION);
    }

    ReturnVal<Result> flush(int32_t sensorHandle) override {
        if (sensorHandle == kHandleBioHrm || sensorHandle == kHandleHeartRate) {
            pthread_mutex_lock(&mutex_);
            bool active = (sensorHandle == kHandleBioHrm) ? hrm_active_ : hr_active_;
            sp<IHalProxyCallback> cb = upstream_cb_;
            pthread_mutex_unlock(&mutex_);
            if (!active || !cb) return ReturnVal<Result>::make(Result::BAD_VALUE);

            Event ev{};
            ev.timestamp = 0;
            ev.sensorHandle = sensorHandle;
            ev.sensorType = kTypeMetaData;
            ev.u.meta.what = kMetaDataFlushComplete;

            EventBuffer buf;
            buf.push(ev);
            cb->postEvents(buf.as_vec(), cb->createScopedWakelock(false));
            return ReturnVal<Result>::make(Result::OK);
        }
        return inner_ ? inner_->flush(sensorHandle) : ReturnVal<Result>::make(Result::INVALID_OPERATION);
    }

    ReturnVal<Result> injectSensorData(const Event& event) override {
        return inner_ ? inner_->injectSensorData(event) : ReturnVal<Result>::make(Result::BAD_VALUE);
    }
    ReturnVoid registerDirectChannel(const void* mem, void* cb) override {
        return inner_ ? inner_->registerDirectChannel(mem, cb) : ReturnVoid::ok();
    }
    ReturnVal<Result> unregisterDirectChannel(int32_t channelHandle) override {
        return inner_ ? inner_->unregisterDirectChannel(channelHandle) : ReturnVal<Result>::make(Result::BAD_VALUE);
    }
    ReturnVoid configDirectReport(int32_t sensorHandle, int32_t channelHandle, int32_t rate, void* cb) override {
        return inner_ ? inner_->configDirectReport(sensorHandle, channelHandle, rate, cb) : ReturnVoid::ok();
    }
    const LibcxxString getName() override { return LibcxxString::from_short_cstr("HRM_S10_HAL"); }

    ReturnVal<Result> initialize(const sp<IHalProxyCallback>& halProxyCallback) override {
        if (!inner_) return ReturnVal<Result>::make(Result::INVALID_OPERATION);
        void* mem = malloc(sizeof(HrmCallbackProxy));
        if (!mem) return ReturnVal<Result>::make(Result::NO_MEMORY);
        HrmCallbackProxy* raw_proxy = new (mem) HrmCallbackProxy(this, halProxyCallback);
        sp<IHalProxyCallback> proxy(raw_proxy);

        pthread_mutex_lock(&mutex_);
        upstream_cb_ = halProxyCallback;
        proxy_cb_ = proxy;
        pthread_mutex_unlock(&mutex_);
        return inner_->initialize(proxy);
    }

    void handleInnerEvents(const LibcxxVector<Event>& events, ScopedWakelock wakelock,
                           const sp<IHalProxyCallback>& upstream) {
        if (!upstream) return;
        EventBuffer out;

        pthread_mutex_lock(&mutex_);
        for (size_t i = 0; i < events.size(); ++i) {
            const Event& ev = events.begin_[i];
            bool is_raw_ppg = (ev.sensorHandle == raw_ppg_handle_ && raw_ppg_handle_ >= 0) ||
                              (ev.sensorType == kTypeRawBio);
            if (!is_raw_ppg || raw_client_active_) {
                out.push(ev);
            }
            if (is_raw_ppg && (hrm_active_ || hr_active_) && libhr_.hrspo2_alg_ext) {
                int ir = static_cast<int>(ev.u.data[0]);
                int red = static_cast<int>(ev.u.data[1]);
                int ch3 = static_cast<int>(ev.u.data[2]);
                float out_hr = 0.0f, out_x4 = 0.0f, out_x5 = 0.0f, out_x6 = 0.0f;
                int out_ready = 0;
                libhr_.hrspo2_alg_ext(ir, red, ch3, &out_hr, &out_x4, &out_x5, &out_x6, &out_ready,
                                      0.0f, 0.0f, 9.80665f);
                if (out_ready != 0) {
                    if (hrm_active_) {
                        Event hrm_ev{};
                        hrm_ev.timestamp = ev.timestamp;
                        hrm_ev.sensorHandle = kHandleBioHrm;
                        hrm_ev.sensorType = kTypeBioHrm;
                        if (hrm_first_sample_ && out_hr > 0.0f) {
                            hrm_ev.u.data[0] = -1.0f;
                            hrm_first_sample_ = false;
                        } else {
                            hrm_ev.u.data[0] = out_hr;
                            hrm_ev.u.data[1] = out_x6 * 10.0f;
                            hrm_ev.u.data[2] = out_x5;
                            hrm_ev.u.data[3] = out_x4;
                            hrm_ev.u.data[4] = out_x4;
                        }
                        out.push(hrm_ev);
                    }
                    if (hr_active_) {
                        Event hr_ev{};
                        hr_ev.timestamp = ev.timestamp;
                        hr_ev.sensorHandle = kHandleHeartRate;
                        hr_ev.sensorType = kTypeHeartRate;
                        int hr_int = static_cast<int>(out_hr);
                        if (hr_int != -3 && out_hr > 0.0f) {
                            hr_ev.u.heartRate.bpm = out_hr;
                            hr_ev.u.heartRate.status = 3;
                        } else {
                            hr_ev.u.heartRate.bpm = 0.0f;
                            hr_ev.u.heartRate.status = 0;
                        }
                        out.push(hr_ev);
                    }
                }
            }
        }
        pthread_mutex_unlock(&mutex_);

        if (!out.as_vec().empty()) {
            upstream->postEvents(out.as_vec(), static_cast<ScopedWakelock&&>(wakelock));
        }
    }

private:
    void load_inner() {
        const char* paths[4] = {
#ifdef S10_HRM_HOST_TEST
            getenv("S10_HRM_BIO_SO"),
#else
            nullptr,
#endif
            "/vendor/lib64/sensors.bio.so",
            "/system/vendor/lib64/sensors.bio.so",
            "sensors.bio.so",
        };
        for (const char* p : paths) {
            if (!p || !p[0]) continue;
            bio_dl_ = dlopen(p, RTLD_NOW);
            if (bio_dl_) {
                __android_log_print(ANDROID_LOG_INFO, kTag, "Loaded sensors.bio.so from %s", p);
                break;
            }
        }
        if (!bio_dl_) {
            __android_log_print(ANDROID_LOG_ERROR, kTag, "Failed to dlopen sensors.bio.so: %s", dlerror());
            return;
        }
        auto get_fn = reinterpret_cast<GetSubHalFn>(dlsym(bio_dl_, "sensorsHalGetSubHal"));
        if (!get_fn) {
            __android_log_print(ANDROID_LOG_ERROR, kTag, "sensors.bio.so missing sensorsHalGetSubHal");
            dlclose(bio_dl_);
            bio_dl_ = nullptr;
            return;
        }
        uint32_t ver = 0;
        inner_ = get_fn(&ver);
        if (!inner_ || ver != kSubHal20Version) {
            __android_log_print(ANDROID_LOG_ERROR, kTag, "Unexpected sensors.bio.so version=0x%x", ver);
            inner_ = nullptr;
        }
    }

    void* bio_dl_ = nullptr;
    ISensorsSubHal* inner_ = nullptr;
    LibHrApi libhr_;

    bionic_pthread_mutex_t mutex_;
    int32_t raw_ppg_handle_ = -1;
    float raw_ppg_power_ = 0.5f;
    bool hrm_active_ = false;
    bool hr_active_ = false;
    bool hrm_first_sample_ = false;
    bool raw_client_active_ = false;
    sp<IHalProxyCallback> upstream_cb_;
    sp<IHalProxyCallback> proxy_cb_;
};

void HrmCallbackProxy::postEvents(const LibcxxVector<Event>& events, ScopedWakelock wakelock) {
    if (owner_) {
        owner_->handleInnerEvents(events, static_cast<ScopedWakelock&&>(wakelock), upstream_);
    } else if (upstream_) {
        upstream_->postEvents(events, static_cast<ScopedWakelock&&>(wakelock));
    }
}

alignas(HrmSubHal) static uint8_t g_subhal_storage[sizeof(HrmSubHal)];
static bionic_pthread_mutex_t g_init_mutex{};
static HrmSubHal* g_subhal = nullptr;

}  // namespace

extern "C" __attribute__((visibility("default")))
ISensorsSubHal* sensorsHalGetSubHal(uint32_t* version) {
    if (version) *version = kSubHal20Version;
    pthread_mutex_lock(&g_init_mutex);
    if (!g_subhal) {
        g_subhal = new (g_subhal_storage) HrmSubHal();
    }
    pthread_mutex_unlock(&g_init_mutex);
    return g_subhal;
}
