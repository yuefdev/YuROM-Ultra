// SPDX-License-Identifier: GPL-3.0-or-later
// Real AArch64 Bionic runtime test for sensors.hrm.so under qemu-aarch64 with real Samsung libhr.so.
#include "hidl_sensors_abi.h"

extern "C" {
int printf(const char* fmt, ...);
int strcmp(const char* a, const char* b);
double sin(double x);
int fflush(void* stream);
void _exit(int status);
}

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

extern "C" void _ZN7android8hardware7sensors4V2_014implementation14ScopedWakelockC1EPNS3_25IScopedWakelockRefCounterEb(
    void* self, void* counter, bool lock);

#ifdef BUILD_MOCK_BIO
namespace {
class MockBioSubHal final : public ISensorsSubHal {
public:
    static void operator delete(void*) noexcept {}
    bool isRemote() const override { return false; }
    ReturnVoid interfaceChain(void*) override { return ReturnVoid::ok(); }
    ReturnVoid debug(const void*, const void*) override { return ReturnVoid::ok(); }
    ReturnVoid interfaceDescriptor(void*) override { return ReturnVoid::ok(); }
    ReturnVoid getHashChain(void*) override { return ReturnVoid::ok(); }
    ReturnVoid setHALInstrumentation() override { return ReturnVoid::ok(); }
    ReturnVal<bool> linkToDeath(const void*, uint64_t) override { return ReturnVal<bool>::make(true); }
    ReturnVoid ping() override { return ReturnVoid::ok(); }
    ReturnVoid getDebugInfo(void*) override { return ReturnVoid::ok(); }
    ReturnVoid notifySyspropsChanged() override { return ReturnVoid::ok(); }
    ReturnVal<bool> unlinkToDeath(const void*) override { return ReturnVal<bool>::make(true); }

    ReturnVoid getSensorsList(getSensorsList_cb cb) override {
        SensorInfo arr[2]{};
        arr[0].sensorHandle = 1;
        arr[0].name = "MAX86915 HRM RAW";
        arr[0].vendor = "MAXIM";
        arr[0].version = 1;
        arr[0].type = 65561;
        arr[0].typeAsString = "com.samsung.sensor.bio";
        arr[0].maxRange = 65535.0f;
        arr[0].resolution = 1.0f;
        arr[0].power = 0.75f;
        arr[0].requiredPermission = "com.samsung.permission.SSENSOR";
        arr[1].sensorHandle = 2;
        arr[1].name = "Rear ALS";
        arr[1].vendor = "MAXIM";
        arr[1].version = 1;
        arr[1].type = 65577;
        arr[1].typeAsString = "com.samsung.sensor.bio_als";
        arr[1].power = 0.25f;
        hidl_vec<SensorInfo> v{arr, 2, false, {}};
        cb.invoke(v);
        return ReturnVoid::ok();
    }
    ReturnVal<Result> setOperationMode(OperationMode) override { return ReturnVal<Result>::make(Result::OK); }
    ReturnVal<Result> activate(int32_t handle, bool enabled) override {
        if (handle == 1) raw_enabled = enabled;
        return ReturnVal<Result>::make(Result::OK);
    }
    ReturnVal<Result> initialize(const void*, const void*, const sp<ISensorsCallback>&) override {
        return ReturnVal<Result>::make(Result::INVALID_OPERATION);
    }
    ReturnVal<Result> batch(int32_t handle, int64_t period, int64_t) override {
        if (handle == 1) last_raw_period = period;
        return ReturnVal<Result>::make(Result::OK);
    }
    ReturnVal<Result> flush(int32_t) override { return ReturnVal<Result>::make(Result::OK); }
    ReturnVal<Result> injectSensorData(const Event&) override { return ReturnVal<Result>::make(Result::BAD_VALUE); }
    ReturnVoid registerDirectChannel(const void*, void*) override { return ReturnVoid::ok(); }
    ReturnVal<Result> unregisterDirectChannel(int32_t) override { return ReturnVal<Result>::make(Result::BAD_VALUE); }
    ReturnVoid configDirectReport(int32_t, int32_t, int32_t, void*) override { return ReturnVoid::ok(); }
    const LibcxxString getName() override { return LibcxxString::from_short_cstr("MOCK_BIO"); }
    ReturnVal<Result> initialize(const sp<IHalProxyCallback>& cb) override {
        proxy_cb = cb;
        return ReturnVal<Result>::make(Result::OK);
    }

    sp<IHalProxyCallback> proxy_cb;
    int64_t last_raw_period = -1;
    bool raw_enabled = false;
};

alignas(MockBioSubHal) static uint8_t g_mock_storage[sizeof(MockBioSubHal)];
static MockBioSubHal* g_mock = nullptr;
}  // namespace

extern "C" __attribute__((visibility("default")))
ISensorsSubHal* sensorsHalGetSubHal(uint32_t* version) {
    if (version) *version = 0x02000000U;
    if (!g_mock) g_mock = new (g_mock_storage) MockBioSubHal();
    return g_mock;
}

extern "C" __attribute__((visibility("default")))
void mockBioPushRawPpg(int64_t ts, float ir, float red, float green) {
    if (!g_mock || !g_mock->proxy_cb) return;
    Event ev{};
    ev.timestamp = ts;
    ev.sensorHandle = 1;
    ev.sensorType = 65561;
    ev.u.data[0] = ir;
    ev.u.data[1] = red;
    ev.u.data[2] = green;
    LibcxxVector<Event> vec{&ev, &ev + 1, &ev + 1};
    g_mock->proxy_cb->postEvents(vec, g_mock->proxy_cb->createScopedWakelock(false));
}

extern "C" __attribute__((visibility("default")))
int mockBioState(int64_t* out_period) {
    if (out_period && g_mock) *out_period = g_mock->last_raw_period;
    return (g_mock && g_mock->raw_enabled) ? 1 : 0;
}
#else
namespace {
class TestProxyCallback final : public IHalProxyCallback {
public:
    static void operator delete(void*) noexcept {}
    bool isRemote() const override { return false; }
    ReturnVoid interfaceChain(void*) override { return ReturnVoid::ok(); }
    ReturnVoid debug(const void*, const void*) override { return ReturnVoid::ok(); }
    ReturnVoid interfaceDescriptor(void*) override { return ReturnVoid::ok(); }
    ReturnVoid getHashChain(void*) override { return ReturnVoid::ok(); }
    ReturnVoid setHALInstrumentation() override { return ReturnVoid::ok(); }
    ReturnVal<bool> linkToDeath(const void*, uint64_t) override { return ReturnVal<bool>::make(true); }
    ReturnVoid ping() override { return ReturnVoid::ok(); }
    ReturnVoid getDebugInfo(void*) override { return ReturnVoid::ok(); }
    ReturnVoid notifySyspropsChanged() override { return ReturnVoid::ok(); }
    ReturnVal<bool> unlinkToDeath(const void*) override { return ReturnVal<bool>::make(true); }
    ReturnVoid onDynamicSensorsConnected(const hidl_vec<SensorInfo>&) override { return ReturnVoid::ok(); }
    ReturnVoid onDynamicSensorsDisconnected(const hidl_vec<int32_t>&) override { return ReturnVoid::ok(); }

    void postEvents(const LibcxxVector<Event>& events, ScopedWakelock) override {
        for (size_t i = 0; i < events.size(); ++i) {
            const Event& e = events.begin_[i];
            if (e.sensorType == 65562) {
                ++hrm_count;
                last_hrm_bpm = e.u.data[0];
                last_hrm_spo2_x10 = e.u.data[1];
                if (hrm_count == 1) first_hrm_val = e.u.data[0];
            } else if (e.sensorType == 21) {
                ++hr_count;
                last_hr_bpm = e.u.heartRate.bpm;
                last_hr_status = e.u.heartRate.status;
            } else if (e.sensorType == 0 && e.u.meta.what == 1) {
                ++flush_count;
                last_flush_handle = e.sensorHandle;
            } else if (e.sensorType == 65561) {
                ++raw_count;
            }
        }
    }

    ScopedWakelock createScopedWakelock(bool lock) override {
        alignas(ScopedWakelock) uint8_t raw[sizeof(ScopedWakelock)];
        _ZN7android8hardware7sensors4V2_014implementation14ScopedWakelockC1EPNS3_25IScopedWakelockRefCounterEb(
            raw, nullptr, lock);
        ScopedWakelock* w = reinterpret_cast<ScopedWakelock*>(raw);
        ScopedWakelock ret(static_cast<ScopedWakelock&&>(*w));
        w->~ScopedWakelock();
        return ret;
    }

    int hrm_count = 0, hr_count = 0, flush_count = 0, raw_count = 0, last_flush_handle = -1;
    float first_hrm_val = 0.0f, last_hrm_bpm = 0.0f, last_hrm_spo2_x10 = 0.0f, last_hr_bpm = 0.0f;
    int last_hr_status = -1;
};
}  // namespace

#define CHECK(cond, msg) do { if (!(cond)) { printf("FAIL: %s (dlerr=%s)\n", msg, dlerror() ? dlerror() : "none"); fflush(nullptr); return 1; } } while (0)

extern "C" __attribute__((visibility("default"))) int test_main(int argc, char** argv) {
    if (argc < 3) { printf("usage: %s <sensors.hrm.so> <mock_bio.so>\n", argv[0]); return 2; }
    void* hrm_dl = dlopen(argv[1], RTLD_NOW);
    CHECK(hrm_dl != nullptr, "dlopen sensors.hrm.so");
    void* bio_dl = dlopen(argv[2], RTLD_NOW);
    CHECK(bio_dl != nullptr, "dlopen mock_bio.so");

    using GetSubHalFn = ISensorsSubHal* (*)(uint32_t*);
    auto get_subhal = reinterpret_cast<GetSubHalFn>(dlsym(hrm_dl, "sensorsHalGetSubHal"));
    CHECK(get_subhal != nullptr, "dlsym sensorsHalGetSubHal");

    uint32_t ver = 0;
    ISensorsSubHal* subhal = get_subhal(&ver);
    CHECK(subhal != nullptr && ver == 0x02000000U, "version == SUB_HAL_2_0_VERSION");

    LibcxxString name = subhal->getName();
    CHECK((name.bytes[0] >> 1) == 11 && strcmp(reinterpret_cast<const char*>(name.bytes + 1), "HRM_S10_HAL") == 0,
          "getName == HRM_S10_HAL");

    struct ListRes { int count = 0; int32_t hrm_h = -1; int32_t hr_h = -1; bool saw_raw = false; bool saw_als = false; } lr;
    LibcxxFuncBox<hidl_vec<SensorInfo>, ListRes> box{};
    auto list_cb = box.bind(&lr, [](ListRes* r, const hidl_vec<SensorInfo>& v) {
        r->count = static_cast<int>(v.mSize);
        for (uint32_t i = 0; i < v.mSize; ++i) {
            const SensorInfo& s = v.mBuffer[i];
            printf("  sensor[%u]: handle=%d type=%d name=%s typeStr=%s perm=%s flags=%u minDelay=%d\n",
                   i, s.sensorHandle, s.type, s.name.mBuffer ? s.name.mBuffer : "",
                   s.typeAsString.mBuffer ? s.typeAsString.mBuffer : "",
                   s.requiredPermission.mBuffer ? s.requiredPermission.mBuffer : "",
                   s.flags, s.minDelay);
            if (s.type == 65561) r->saw_raw = true;
            if (s.type == 65577) r->saw_als = true;
            if (s.type == 65562) {
                r->hrm_h = s.sensorHandle;
                if (strcmp(s.typeAsString.mBuffer, "com.samsung.sensor.bio_hrm") != 0 ||
                    strcmp(s.requiredPermission.mBuffer, "com.samsung.permission.SSENSOR") != 0) r->hrm_h = -2;
            }
            if (s.type == 21) {
                r->hr_h = s.sensorHandle;
                if (strcmp(s.typeAsString.mBuffer, "android.sensor.heart_rate") != 0 ||
                    strcmp(s.requiredPermission.mBuffer, "android.permission.BODY_SENSORS") != 0 ||
                    s.minDelay != 1000000) r->hr_h = -2;
            }
        }
    });
    (void)subhal->getSensorsList(list_cb);
    CHECK(lr.count == 4 && lr.saw_raw && lr.saw_als && lr.hrm_h == 100 && lr.hr_h == 101,
          "getSensorsList returned upstream + 65562 + 21");

    alignas(TestProxyCallback) static uint8_t cb_storage[sizeof(TestProxyCallback)];
    TestProxyCallback* cb_raw = new (cb_storage) TestProxyCallback();
    sp<IHalProxyCallback> cb(cb_raw);
    CHECK(subhal->initialize(cb).val == Result::OK, "initialize OK");

    auto push_ppg = reinterpret_cast<void (*)(int64_t, float, float, float)>(dlsym(bio_dl, "mockBioPushRawPpg"));
    auto bio_state = reinterpret_cast<int (*)(int64_t*)>(dlsym(bio_dl, "mockBioState"));
    CHECK(push_ppg && bio_state, "mock helpers loaded");

    CHECK(subhal->batch(lr.hrm_h, 10000000LL, 0).val == Result::OK, "batch hrm OK");
    CHECK(subhal->activate(lr.hrm_h, true).val == Result::OK, "activate hrm OK");
    CHECK(subhal->activate(lr.hr_h, true).val == Result::OK, "activate hr OK");

    int64_t raw_period = 0;
    CHECK(bio_state(&raw_period) == 1 && raw_period == 10000000LL, "raw PPG activated at 100Hz");

    CHECK(subhal->flush(lr.hrm_h).val == Result::OK, "flush hrm OK");
    CHECK(cb_raw->flush_count == 1 && cb_raw->last_flush_handle == lr.hrm_h, "flush META_DATA emitted");

    // Feed 6 seconds (600 samples at 100Hz) of clean 72 BPM (1.2Hz) synthetic PPG into REAL Samsung libhr.so!
    for (int i = 0; i < 600; ++i) {
        double t = i * 0.01;
        double wave = sin(2.0 * 3.141592653589793 * 1.2 * t);
        float ir = static_cast<float>(55000.0 + 1800.0 * wave);
        float red = static_cast<float>(50000.0 + 1200.0 * wave);
        push_ppg(static_cast<int64_t>(i) * 10000000LL + 1000000LL, ir, red, 0.0f);
    }
    printf("RESULTS: hrm_events=%d hr_events=%d raw_forwarded=%d first_hrm=%.1f last_hrm=%.1f spo2x10=%.1f last_hr=%.1f status=%d\n",
           cb_raw->hrm_count, cb_raw->hr_count, cb_raw->raw_count,
           cb_raw->first_hrm_val, cb_raw->last_hrm_bpm, cb_raw->last_hrm_spo2_x10,
           cb_raw->last_hr_bpm, cb_raw->last_hr_status);
    CHECK(cb_raw->hrm_count > 0 && cb_raw->hr_count > 0, "real libhr.so produced HRM & HeartRate events");
    CHECK(cb_raw->raw_count == 0, "raw PPG not leaked when no raw client active");

    CHECK(subhal->activate(lr.hrm_h, false).val == Result::OK, "deactivate hrm OK");
    CHECK(bio_state(nullptr) == 1, "raw PPG still active while hr active");
    CHECK(subhal->activate(lr.hr_h, false).val == Result::OK, "deactivate hr OK");
    CHECK(bio_state(nullptr) == 0, "raw PPG disabled after both virtual sensors deactivated");

    printf("ALL AARCH64 QEMU HRM SUBHAL TESTS PASSED!\n");
    fflush(nullptr);
    return 0;
}
#endif
