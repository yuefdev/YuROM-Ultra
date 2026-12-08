// SPDX-License-Identifier: GPL-3.0-or-later
// Freestanding AArch64 ABI definitions matching Android 11/12 HIDL Sensors 2.0 MultiHAL
// (hardware/interfaces/sensors/2.0/multihal/include/V2_0/SubHal.h).
#pragma once

#include <stddef.h>
#include <stdint.h>

extern "C" {
void* malloc(size_t size);
void free(void* ptr);
void* memcpy(void* dst, const void* src, size_t n);
void* memset(void* dst, int c, size_t n);
size_t strlen(const char* s);
void* dlopen(const char* filename, int flags);
void* dlsym(void* handle, const char* symbol);
int dlclose(void* handle);
const char* dlerror(void);
int __android_log_print(int prio, const char* tag, const char* fmt, ...);

// Bionic AArch64 pthread_mutex_t is 40 bytes (4-byte aligned, 0-initialized = PTHREAD_MUTEX_INITIALIZER).
struct bionic_pthread_mutex_t {
    int32_t __private[10];
};
int pthread_mutex_lock(bionic_pthread_mutex_t* mutex);
int pthread_mutex_unlock(bionic_pthread_mutex_t* mutex);
}

#ifndef RTLD_NOW
#define RTLD_NOW 0x00002
#endif

static constexpr int ANDROID_LOG_INFO = 4;
static constexpr int ANDROID_LOG_WARN = 5;
static constexpr int ANDROID_LOG_ERROR = 6;

inline void* operator new(size_t, void* p) noexcept { return p; }

namespace android {

// Exact ABI of libutils.so android::RefBase (64-bit).
class RefBase {
public:
    void incStrong(const void* id) const;
    void decStrong(const void* id) const;

protected:
    RefBase();
    virtual ~RefBase();
    virtual void onFirstRef();
    virtual void onLastStrongRef(const void* id);
    virtual bool onIncStrongAttempted(uint32_t flags, const void* id);
    virtual void onLastWeakRef(const void* id);

private:
    void* mRefs;
};
static_assert(sizeof(RefBase) == 16, "RefBase size mismatch");

template <typename T>
struct sp {
    T* m_ptr;

    sp() : m_ptr(nullptr) {}
    explicit sp(T* p) : m_ptr(p) {
        if (m_ptr) m_ptr->incStrong(this);
    }
    sp(const sp& other) : m_ptr(other.m_ptr) {
        if (m_ptr) m_ptr->incStrong(this);
    }
    ~sp() {
        if (m_ptr) m_ptr->decStrong(this);
    }
    sp& operator=(T* p) {
        if (p) p->incStrong(this);
        if (m_ptr) m_ptr->decStrong(this);
        m_ptr = p;
        return *this;
    }
    sp& operator=(const sp& other) { return (*this = other.m_ptr); }
    T* get() const { return m_ptr; }
    T* operator->() const { return m_ptr; }
    explicit operator bool() const { return m_ptr != nullptr; }
};
static_assert(sizeof(sp<RefBase>) == 8, "sp size mismatch");

namespace hardware {

// Exact ABI of libhidlbase.so android::hardware::hidl_string (16 bytes).
struct hidl_string {
    const char* mBuffer;
    uint32_t mSize;
    bool mOwnsBuffer;
    uint8_t mPad[3];

    hidl_string();
    ~hidl_string();
    hidl_string& operator=(const char* s);
    hidl_string& operator=(const hidl_string& other);
};
static_assert(sizeof(hidl_string) == 16, "hidl_string size mismatch");

template <typename T>
struct hidl_vec {
    T* mBuffer;
    uint32_t mSize;
    bool mOwnsBuffer;
    uint8_t mPad[3];
};
static_assert(sizeof(hidl_vec<int32_t>) == 16, "hidl_vec size mismatch");

// Exact ABI of android::hardware::Return<void> / Return<T> (40 bytes).
struct alignas(8) ReturnVoid {
    uint64_t status_words[4];
    uint8_t checked;
    uint8_t pad[7];

    static ReturnVoid ok() {
        ReturnVoid r{};
        return r;
    }
};
static_assert(sizeof(ReturnVoid) == 40, "ReturnVoid size mismatch");

template <typename T>
struct alignas(8) ReturnVal {
    uint64_t status_words[4];
    uint8_t checked;
    uint8_t pad[3];
    T val;

    static ReturnVal<T> make(T v) {
        ReturnVal<T> r{};
        r.val = v;
        return r;
    }
};
static_assert(sizeof(ReturnVal<int32_t>) == 40, "ReturnVal<int32_t> size mismatch");

// libc++ AArch64 SSO std::string (24 bytes). Short strings (<=22 chars): byte 0 = len<<1.
struct alignas(8) LibcxxString {
    uint8_t bytes[24];

    static LibcxxString from_short_cstr(const char* s) {
        LibcxxString out{};
        size_t n = strlen(s);
        if (n > 22) n = 22;
        out.bytes[0] = static_cast<uint8_t>(n << 1);
        memcpy(out.bytes + 1, s, n);
        out.bytes[1 + n] = 0;
        return out;
    }
};
static_assert(sizeof(LibcxxString) == 24, "LibcxxString size mismatch");

template <typename T>
struct LibcxxVector {
    T* begin_;
    T* end_;
    T* cap_;

    size_t size() const { return static_cast<size_t>(end_ - begin_); }
    bool empty() const { return begin_ == end_; }
};
static_assert(sizeof(LibcxxVector<int32_t>) == 24, "LibcxxVector size mismatch");

// libc++ AArch64 std::function<void(const Arg&)> (48 bytes; __f_ at +32, operator() at vtbl[6]).
template <typename Arg>
struct alignas(16) LibcxxFunction {
    uint8_t buf[32];
    void* f_;
    uint8_t pad[8];

    void invoke(const Arg& arg) const {
        if (!f_) return;
        using Fn = void (*)(void*, const Arg&);
        void** vtbl = *reinterpret_cast<void***>(f_);
        reinterpret_cast<Fn>(vtbl[6])(f_, arg);
    }
};
static_assert(sizeof(LibcxxFunction<int>) == 48, "LibcxxFunction size mismatch");
static_assert(offsetof(LibcxxFunction<int>, f_) == 32, "LibcxxFunction::f_ offset mismatch");

template <typename Arg, typename Target>
struct LibcxxFuncBox {
    struct Vtbl {
        void (*clone_to)(void*, void*);
        void* (*clone_alloc)(void*);
        void (*destroy)(void*);
        void (*destroy_dealloc)(void*);
        void* (*target_type)(void*);
        void* (*target_ptr)(void*, void*);
        void (*call)(void*, const Arg&);
    };
    const Vtbl* vptr;
    Target* target;
    void (*fn)(Target*, const Arg&);
    bool heap_owned;

    static void s_clone_to(void* self, void* dst) {
        memcpy(dst, self, sizeof(LibcxxFuncBox));
        static_cast<LibcxxFuncBox*>(dst)->heap_owned = false;
    }
    static void* s_clone_alloc(void* self) {
        void* p = malloc(sizeof(LibcxxFuncBox));
        if (p) {
            memcpy(p, self, sizeof(LibcxxFuncBox));
            static_cast<LibcxxFuncBox*>(p)->heap_owned = true;
        }
        return p;
    }
    static void s_destroy(void*) {}
    static void s_destroy_dealloc(void* self) {
        if (static_cast<LibcxxFuncBox*>(self)->heap_owned) free(self);
    }
    static void* s_target_type(void*) { return nullptr; }
    static void* s_target_ptr(void*, void*) { return nullptr; }
    static void s_call(void* self, const Arg& arg) {
        auto* b = static_cast<LibcxxFuncBox*>(self);
        b->fn(b->target, arg);
    }

    LibcxxFunction<Arg> bind(Target* t, void (*cb)(Target*, const Arg&)) {
        static const Vtbl kVtbl = {
            &s_clone_to, &s_clone_alloc, &s_destroy, &s_destroy_dealloc,
            &s_target_type, &s_target_ptr, &s_call,
        };
        vptr = &kVtbl;
        target = t;
        fn = cb;
        heap_owned = false;
        LibcxxFunction<Arg> out{};
        out.f_ = this;
        return out;
    }
};

}  // namespace hardware

namespace hidl {
namespace base {
namespace V1_0 {

// Exact vtable layout of android::hidl::base::V1_0::IBase (slots 0..12, virtual RefBase).
class IBase : virtual public ::android::RefBase {
public:
    virtual bool isRemote() const = 0;                                                         // slot 0  (+0)
    virtual ::android::hardware::ReturnVoid interfaceChain(void* cb) = 0;                      // slot 1  (+8)
    virtual ::android::hardware::ReturnVoid debug(const void* fd, const void* opt) = 0;        // slot 2  (+16)
    virtual ::android::hardware::ReturnVoid interfaceDescriptor(void* cb) = 0;                 // slot 3  (+24)
    virtual ::android::hardware::ReturnVoid getHashChain(void* cb) = 0;                        // slot 4  (+32)
    virtual ::android::hardware::ReturnVoid setHALInstrumentation() = 0;                       // slot 5  (+40)
    virtual ::android::hardware::ReturnVal<bool> linkToDeath(const void* r, uint64_t c) = 0;   // slot 6  (+48)
    virtual ::android::hardware::ReturnVoid ping() = 0;                                        // slot 7  (+56)
    virtual ::android::hardware::ReturnVoid getDebugInfo(void* cb) = 0;                        // slot 8  (+64)
    virtual ::android::hardware::ReturnVoid notifySyspropsChanged() = 0;                       // slot 9  (+72)
    virtual ::android::hardware::ReturnVal<bool> unlinkToDeath(const void* r) = 0;             // slot 10 (+80)
    virtual ~IBase() = default;                                                                // slots 11,12 (+88,+96)
};

}  // namespace V1_0
}  // namespace base
}  // namespace hidl

namespace hardware {
namespace sensors {

namespace V1_0 {

enum class Result : int32_t {
    OK = 0,
    PERMISSION_DENIED = -1,
    NO_MEMORY = -12,
    BAD_VALUE = -22,
    INVALID_OPERATION = -38,
};

enum class OperationMode : int32_t {
    NORMAL = 0,
    DATA_INJECTION = 1,
};

// Exact ABI of android::hardware::sensors::V1_0::SensorInfo (112 bytes = 0x70).
struct alignas(8) SensorInfo {
    int32_t sensorHandle;                // +0x00
    uint32_t pad0;                       // +0x04
    hidl_string name;                    // +0x08
    hidl_string vendor;                  // +0x18
    int32_t version;                     // +0x28
    int32_t type;                        // +0x2c
    hidl_string typeAsString;            // +0x30
    float maxRange;                      // +0x40
    float resolution;                    // +0x44
    float power;                         // +0x48
    int32_t minDelay;                    // +0x4c
    uint32_t fifoReservedEventCount;     // +0x50
    uint32_t fifoMaxEventCount;          // +0x54
    hidl_string requiredPermission;      // +0x58
    int32_t maxDelay;                    // +0x68
    uint32_t flags;                      // +0x6c
};
static_assert(sizeof(SensorInfo) == 0x70, "SensorInfo size mismatch");
static_assert(offsetof(SensorInfo, name) == 0x08, "SensorInfo::name offset");
static_assert(offsetof(SensorInfo, vendor) == 0x18, "SensorInfo::vendor offset");
static_assert(offsetof(SensorInfo, version) == 0x28, "SensorInfo::version offset");
static_assert(offsetof(SensorInfo, type) == 0x2c, "SensorInfo::type offset");
static_assert(offsetof(SensorInfo, typeAsString) == 0x30, "SensorInfo::typeAsString offset");
static_assert(offsetof(SensorInfo, maxRange) == 0x40, "SensorInfo::maxRange offset");
static_assert(offsetof(SensorInfo, requiredPermission) == 0x58, "SensorInfo::requiredPermission offset");
static_assert(offsetof(SensorInfo, maxDelay) == 0x68, "SensorInfo::maxDelay offset");
static_assert(offsetof(SensorInfo, flags) == 0x6c, "SensorInfo::flags offset");

union alignas(8) EventPayload {
    float data[16];
    struct {
        float bpm;
        int8_t status;
        uint8_t pad[3];
    } heartRate;
    struct {
        uint32_t what;
    } meta;
    uint64_t raw64[8];
};
static_assert(sizeof(EventPayload) == 64, "EventPayload size mismatch");

struct alignas(8) Event {
    int64_t timestamp;       // +0x00
    int32_t sensorHandle;    // +0x08
    int32_t sensorType;      // +0x0c
    EventPayload u;          // +0x10
};
static_assert(sizeof(Event) == 0x50, "Event size mismatch");

}  // namespace V1_0

namespace V2_0 {

namespace implementation {

class alignas(8) ScopedWakelock {
public:
    ScopedWakelock(ScopedWakelock&& other);
    ~ScopedWakelock();

private:
    ScopedWakelock(const ScopedWakelock&) = delete;
    ScopedWakelock& operator=(const ScopedWakelock&) = delete;
    uint64_t opaque_[4];
};
static_assert(sizeof(ScopedWakelock) == 32, "ScopedWakelock size mismatch");

}  // namespace implementation

class ISensorsCallback : public ::android::hidl::base::V1_0::IBase {
public:
    virtual ReturnVoid onDynamicSensorsConnected(const hidl_vec<V1_0::SensorInfo>& infos) = 0;  // slot 13 (+104)
    virtual ReturnVoid onDynamicSensorsDisconnected(const hidl_vec<int32_t>& handles) = 0;      // slot 14 (+112)
    virtual ~ISensorsCallback() = default;
};

namespace implementation {

class IHalProxyCallback : public ISensorsCallback {
public:
    virtual void postEvents(const LibcxxVector<V1_0::Event>& events, ScopedWakelock wakelock) = 0;  // slot 15 (+120)
    virtual ScopedWakelock createScopedWakelock(bool lock) = 0;                                      // slot 16 (+128)
    virtual ~IHalProxyCallback() = default;
};

}  // namespace implementation

class ISensors : public ::android::hidl::base::V1_0::IBase {
public:
    using getSensorsList_cb = LibcxxFunction<hidl_vec<V1_0::SensorInfo>>;
    virtual ReturnVoid getSensorsList(getSensorsList_cb _hidl_cb) = 0;
    virtual ReturnVal<V1_0::Result> setOperationMode(V1_0::OperationMode mode) = 0;
    virtual ReturnVal<V1_0::Result> activate(int32_t sensorHandle, bool enabled) = 0;
    virtual ReturnVal<V1_0::Result> initialize(const void* evq, const void* wakeq, const sp<ISensorsCallback>& cb) = 0;
    virtual ReturnVal<V1_0::Result> batch(int32_t sensorHandle, int64_t samplingPeriodNs, int64_t maxReportLatencyNs) = 0;
    virtual ReturnVal<V1_0::Result> flush(int32_t sensorHandle) = 0;
    virtual ReturnVal<V1_0::Result> injectSensorData(const V1_0::Event& event) = 0;
    virtual ReturnVoid registerDirectChannel(const void* mem, void* cb) = 0;
    virtual ReturnVal<V1_0::Result> unregisterDirectChannel(int32_t channelHandle) = 0;
    virtual ReturnVoid configDirectReport(int32_t sensorHandle, int32_t channelHandle, int32_t rate, void* cb) = 0;
    virtual ~ISensors() = default;
};

namespace implementation {

class ISensorsSubHal : public ISensors {
public:
    using ISensors::initialize;
    virtual const LibcxxString getName() = 0;                                                // slot 23 (+184)
    virtual ReturnVal<V1_0::Result> initialize(const sp<IHalProxyCallback>& halProxyCallback) = 0;  // slot 24 (+192)
    virtual ~ISensorsSubHal() = default;
};

}  // namespace implementation
}  // namespace V2_0
}  // namespace sensors
}  // namespace hardware
}  // namespace android
