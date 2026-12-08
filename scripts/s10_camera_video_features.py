#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Restore S10 Document Scanner (#14) and Video Editor / Video Trimmer (#2) on OneUI 9 candidates."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile

from build_artisan_control import dex_classes, retain_oem_certificate, signing_block
from s10_models import ROOT, digest

PLATFORM_SIGNER_SHA256 = "34df0e7a9f1cf1892e45c056b4973cd81ccf148a4050d11aea4ac5a65f900a42"
SYSTEM_FILE_CONTEXT = b"u:object_r:system_file:s0\x00"
SYSTEM_LIB_CONTEXT = b"u:object_r:system_lib_file:s0\x00"
STOCK_SMARTSCAN_SHA256 = "26f720251452af4ffba0312bf1744c220ac084dddb6b27b3ade3991d3694fe43"

DEFAULT_STOCK_REL = Path("out/inputs/sm-g975f-hwc2/tree/system")
SMARTSCAN_COMPAT_NAME = "libs10_smartscan_compat.so"
VE_COMPAT_NAME = "libs10_ve_compat.so"
LEGACY_ION_NAME = "libs10_ion.so"
STOCK_LIBION_SHA256 = "51227c173fc18c325fa4ba1e146191fa700a15b280159ced153a25f446828e15"
DOCUMENTSCAN_SOLUTIONS = (
    "AI_DEWARPING,SHADOW_REMOVAL,DEBLUR,OBJECT_REMOVAL,COLOR_ENHANCE,"
    "MOIRE_REMOVAL,DOGEAR_REMOVAL,SCANNER_FILTER,DEFAULT_COLOR_FILTER,MAGNET"
)

# Stock S10 Exynos 9820 camera processing libraries required by Camera 16 runtime dlopen chains:
# - Night Mode (super_night.mpi.v2): AIQSolution_MPI -> MFP30* + LocalTM_pcc + SwIsp* + AiSolution/Bright_core
# - Document Scan / Scene Optimizer (scene_detection.samsung.v1): SceneDetector_v1 -> DLInterface_hidl
# - Shared SNAP HIDL 1.0-1.2 client (used by SwIsp_core, Bright_core, DLInterface_hidl)
# - Food Mode (food.samsung.v1): FoodDetector + Food
# - Slow Motion (event_detection.samsung.v2): stock EventDetector (replaces donor S26 lib) + EventFinder
# Verified byte-identical between stock SM-G970F and SM-G975F HWC2 trees.
CAMERA_RESTORE_LIB_SHA256: dict[str, str] = {
    "libAIQSolution_MPI.camera.samsung.so": "dfda7ccd5dddf08fb63486d470da7b1c07e27ef60f626e2713c82aead4aba5b1",
    "libMultiFrameProcessing30.camera.samsung.so": "0a9faa2cf6f76ddaf5c58377e14ece860c1cb3471984d9c29347656d6fc5be49",
    "libMultiFrameProcessing30Tuning.camera.samsung.so": "8dcfcddf29bb100b2332f4b913cda582da599ea4cc952b18d9ea812dc361fd23",
    "libMultiFrameProcessing30.snapwrapper.camera.samsung.so": "d3c266a3a338e02252af53f4580e5127f18ec9fff6d8c7dc40e55984e4a9f2d4",
    "libLocalTM_pcc.camera.samsung.so": "8810d5aeac9476afa669671040c65e49151fe2460b5e7d1f572a596060004e60",
    "libSwIsp_wrapper_v1.camera.samsung.so": "00ed7982c9525cfac9f0aa335052cd6b9ad556c33d832edb59fa336b696c124d",
    "libSwIsp_core.camera.samsung.so": "6cf0180ac684cf43a8089642fae214b721f895c5ebe541c0f48cf4a589adc902",
    "libAiSolution_wrapper_v1.camera.samsung.so": "3789bf034def58d206a1d5c07e515db59eab1ee13220635c3c7e514a61439da6",
    "libBright_core.camera.samsung.so": "9ff294adba011e7ac51f42b255fd2c35d604af3a7bc2cc9f25bca0c51e89d119",
    "libFoodDetector.camera.samsung.so": "bd312ed988a165a4f4c0464b1207ea4da5ab58d0aba34069079db08a2fc667df",
    "libFood.camera.samsung.so": "5e6bf83644db39043e715905bff7da629efa1b2565f8b8e11fd199542486ba23",
    "libSceneDetector_v1.camera.samsung.so": "b9e95341e97db49d0ca8a671d93b215dfe5ea2f9449f8a1d680a3eb49a985bb9",
    "libDLInterface_hidl.camera.samsung.so": "3004997676f00a111fbf6ac41b9f26664f7cab0faf936759a57aa88b6ba53e1d",
    "libsnap_hidl.snap.samsung.so": "503b8dc7627ec555b0642188c6f9e94785d92f2056b9d59e0cf87da9d152f801",
    "vendor.samsung.hardware.snap@1.0.so": "0c9e85f20b11d41b73c0e17ebcf0c83f93ff50434d5a54c2241437ec22e53bcd",
    "vendor.samsung.hardware.snap@1.1.so": "d8624e46526acf32ac484b3a756eebbfce0318a43a248d8d42fd0484ecbc627c",
    "vendor.samsung.hardware.snap@1.2.so": "2371befcb90a4022e80216c1a62301eba291f20b973b5af79067a8b60897ea38",
    "libEventDetector.camera.samsung.so": "e9561090bf25bc44e81259423ff9001e1dfe820980ff6b76dbe1f9fc1ac27708",
    "libEventFinder.camera.samsung.so": "3b7ef706ac2107449faa345024aae69f1935c2c90bd5f8a2fd4557b027f65238",
}
CAMERA_RESTORE_LIBS = tuple(CAMERA_RESTORE_LIB_SHA256.keys())

CAMERA_PUBLIC_CAMERA_LIBS = (
    "libAIQSolution_MPI.camera.samsung.so",
    "libMultiFrameProcessing30.camera.samsung.so",
    "libLocalTM_pcc.camera.samsung.so",
    "libSwIsp_wrapper_v1.camera.samsung.so",
    "libAiSolution_wrapper_v1.camera.samsung.so",
    "libBright_core.camera.samsung.so",
    "libFoodDetector.camera.samsung.so",
    "libFood.camera.samsung.so",
    "libSceneDetector_v1.camera.samsung.so",
    "libDLInterface_hidl.camera.samsung.so",
    "libEventDetector.camera.samsung.so",
    "libEventFinder.camera.samsung.so",
)
CAMERA_PUBLIC_SNAP_LIBS = ("libsnap_hidl.snap.samsung.so",)

MODEL_STOCK_CAMERA_FEATURE: dict[str, tuple[str, str]] = {
    "SM-G970F": (
        "out/inputs/sm-g970f-hwc2/tree/system/cameradata/camera-feature.xml",
        "0c2e150d99a87d751b0969feb0c6cf1bf93b1d5f4a305e8c157a09e3ade46d63",
    ),
    "SM-G975F": (
        "out/inputs/sm-g975f-hwc2/tree/system/cameradata/camera-feature.xml",
        "047a35a82756b268b05e58dc37eacf31f76e385b5c08f5743337c349b0bb0a57",
    ),
}

# Frame allocator in G975 libvesframework reserves 0x4f8 bytes for android::AudioTrack;
# Android 17 libaudioclient.so reaches offset 1384 inside AudioTrack, so bump to 0x800 (2048).
VES_AUDIOTRACK_ORIG = bytes.fromhex("ea03142a61fcff90009f8052a21a8052")
VES_AUDIOTRACK_PATCH = bytes.fromhex("ea03142a61fcff9000008152a21a8052")

VE_RESTORE_LIBS = (
    "libvesgraphicframework.videoeditor.samsung.so",
    "libvesinterface.videoeditor.samsung.so",
    "libvesframework.videoeditor.samsung.so",
    "libsimgp_jni.media.samsung.so",
    "libsimgp.so",
    "libapex_utils.so",
    "libapex_cmn.so",
    "libFacePreProcessing.camera.samsung.so",
    "libImageFormatConverter_system.so",
    "libheif.so",
    "vendor.samsung.hardware.media.converter-V1-ndk_platform.so",
    "android.hardware.common-V2-ndk_platform.so",
)

REQUIRED_R32_AUDIO_LIBS = (
    "libSoundAlive_VSP_ver316c_ARMCpp.so",
    "lib_SoundAlive_SRC384_ver320.so",
    "libsnaace.so",
    "libaudiosolution_jni.so",
)

SMARTSCAN_COMPAT_CPP = r"""
extern "C" {
int MLSCTracking(void* engine, const void* img, float* corners);
__attribute__((visibility("default")))
int MLSCDetection(void* engine, const void* img, float* corners) {
    return MLSCTracking(engine, img, corners);
}
}
""".lstrip()

VE_COMPAT_CPP = r"""
typedef signed char int8_t;
typedef unsigned char uint8_t;
typedef short int16_t;
typedef int int32_t;
typedef unsigned int uint32_t;
typedef long long int64_t;
typedef unsigned long size_t;
typedef unsigned long uintptr_t;

extern "C" {
int close(int fd);
void* malloc(size_t sz);
void free(void* ptr);
}

#define COMPAT_EXPORT __attribute__((visibility("default")))

namespace android {

class RefBase {
protected:
    RefBase();
    virtual ~RefBase();
    virtual void onFirstRef();
    virtual void onLastStrongRef(const void* id);
    virtual bool onIncStrongAttempted(uint32_t flags, const void* id);
    virtual void onLastWeakRef(const void* id);
public:
    enum { OBJECT_LIFETIME_WEAK = 0x0001 };
    void extendObjectLifetime(int32_t mode);
    void* createWeak(const void* id) const;
private:
    void* mRefs;
};

struct AudioTrackBuffer {
    uint32_t frameCount;
    uint32_t _pad;
    size_t size;
    void* raw;
    size_t sequence;
};

class IAudioTrackCallback : public virtual RefBase {
public:
    virtual size_t onMoreData(const AudioTrackBuffer& buffer) = 0;
    virtual void onUnderrun() {}
    virtual void onLoopEnd(int32_t) {}
    virtual void onMarker(uint32_t) {}
    virtual void onNewPos(uint32_t) {}
    virtual void onBufferEnd() {}
    virtual void onNewIAudioTrack() {}
    virtual void onStreamEnd() {}
    virtual void onNewTimestamp(const void*) {}
    virtual void onAudioDeviceUpdate(int32_t, int32_t) {}
    virtual size_t onCanStartCopy() { return 0; }
    virtual void onBufferSizeChanged(size_t) {}
    virtual void onAudioTrackInfoChanged(const void*) {}
};

using legacy_callback_t = void (*)(int event, void* user, void* info);

struct LegacyTrackBuffer {
    uint32_t frameCount;
    int32_t channelCount;
    size_t size;
    void* raw;
    size_t sequence;
};

class LegacyAudioTrackCallback final : public IAudioTrackCallback {
public:
    LegacyAudioTrackCallback(legacy_callback_t cb, void* user) : cb_(cb), user_(user) {
        extendObjectLifetime(OBJECT_LIFETIME_WEAK);
    }
    ~LegacyAudioTrackCallback() override = default;

    size_t onMoreData(const AudioTrackBuffer& buf) override {
        if (!cb_) return 0;
        LegacyTrackBuffer legacy{};
        legacy.frameCount = buf.frameCount;
        legacy.size = buf.size;
        legacy.raw = buf.raw;
        legacy.sequence = buf.sequence;
        cb_(0, user_, &legacy);
        return legacy.size;
    }
    void onUnderrun() override { if (cb_) cb_(1, user_, nullptr); }
    void onLoopEnd(int32_t loopsRemaining) override { if (cb_) cb_(2, user_, &loopsRemaining); }
    void onMarker(uint32_t markerPos) override { if (cb_) cb_(3, user_, &markerPos); }
    void onNewPos(uint32_t newPos) override { if (cb_) cb_(4, user_, &newPos); }
    void onBufferEnd() override { if (cb_) cb_(5, user_, nullptr); }
    void onNewIAudioTrack() override { if (cb_) cb_(6, user_, nullptr); }
    void onStreamEnd() override { if (cb_) cb_(7, user_, nullptr); }

    static void* operator new(size_t sz) { return malloc(sz); }
    static void operator delete(void* p) noexcept { free(p); }

private:
    legacy_callback_t cb_;
    void* user_;
};

}  // namespace android

extern "C" {

extern void* _ZTVN7android7content22AttributionSourceStateE[];

int32_t _ZN7android19GraphicBufferMapper4lockEPK13native_handlejRKNS_4RectEPPv(
    void* self, const void* handle, uint32_t usage, const void* bounds, void** vaddr);
int32_t _ZN7android19GraphicBufferMapper6unlockEPK13native_handlePNS_4base14unique_fd_implINS4_13DefaultCloserEEE(
    void* self, const void* handle, int* outFenceFd);
int32_t _ZN7android18BufferItemConsumer13acquireBufferEPNS_10BufferItemElbNSt3__18optionalINS3_8functionIFvRKNS_2spINS_13GraphicBufferEEEEEEEE(
    void* self, void* item, int64_t presentWhen, bool waitForFence, void* emptyOpt);
int32_t _ZN7android18BufferItemConsumer13releaseBufferERKNS_10BufferItemERKNS_2spINS_5FenceEEENSt3__18optionalINS9_8functionIFvRKNS4_INS_13GraphicBufferEEEEEEEE(
    void* self, const void* item, const void* releaseFence, void* emptyOpt);
bool _ZN7android10MppWrapper11IsSupportedENS0_14ProcessingTypeERKNS_2spINS_8AMessageEEE(
    void* self, int32_t type, const void* paramsSp);
int32_t _ZN7android10MppWrapper4initERKNS_2spINS_8AMessageEEERKNS1_I13ANativeWindowEES5_(
    void* self, const void* paramsSp, const void* windowSp, const void* callbackSp);
void _ZN7android10AudioTrackC1E19audio_stream_type_tj14audio_format_t20audio_channel_mask_tm20audio_output_flags_tRKNS_2wpINS0_19IAudioTrackCallbackEEEi15audio_session_tNS0_13transfer_typeEPK20audio_offload_info_tRKNS_7content22AttributionSourceStateEPK18audio_attributes_tbfiRKNSt3__112basic_stringIcNSM_11char_traitsIcEENSM_9allocatorIcEEEE(
    void* self, int32_t streamType, uint32_t sampleRate, int32_t format, uint32_t channelMask,
    size_t frameCount, int32_t flags, const void* wpCallback,
    int32_t notificationFrames, int32_t sessionId, int32_t transferType,
    const void* offloadInfo, const void* attributionSource,
    const void* pAttributes, bool doNotReconnect, float maxRequiredSpeed,
    int32_t threadCanCallJava, const void* callerNameStdString);

COMPAT_EXPORT int32_t _ZN7android19GraphicBufferMapper4lockEPK13native_handlejRKNS_4RectEPPvPiS9_(
    void* self, const void* handle, uint32_t usage, const void* bounds, void** vaddr,
    int32_t* outBytesPerPixel, int32_t* outBytesPerStride) {
    if (outBytesPerPixel) *outBytesPerPixel = 0;
    if (outBytesPerStride) *outBytesPerStride = 0;
    return _ZN7android19GraphicBufferMapper4lockEPK13native_handlejRKNS_4RectEPPv(
        self, handle, usage, bounds, vaddr);
}

COMPAT_EXPORT int32_t _ZN7android19GraphicBufferMapper6unlockEPK13native_handle(
    void* self, const void* handle) {
    int fence_fd = -1;
    int32_t rc = _ZN7android19GraphicBufferMapper6unlockEPK13native_handlePNS_4base14unique_fd_implINS4_13DefaultCloserEEE(
        self, handle, &fence_fd);
    if (fence_fd >= 0) close(fence_fd);
    return rc;
}

COMPAT_EXPORT int32_t _ZN7android18BufferItemConsumer13acquireBufferEPNS_10BufferItemElb(
    void* self, void* item, int64_t presentWhen, bool waitForFence) {
    alignas(16) uint8_t empty_opt[64] = {};
    return _ZN7android18BufferItemConsumer13acquireBufferEPNS_10BufferItemElbNSt3__18optionalINS3_8functionIFvRKNS_2spINS_13GraphicBufferEEEEEEEE(
        self, item, presentWhen, waitForFence, empty_opt);
}

COMPAT_EXPORT int32_t _ZN7android18BufferItemConsumer13releaseBufferERKNS_10BufferItemERKNS_2spINS_5FenceEEE(
    void* self, const void* item, const void* releaseFence) {
    alignas(16) uint8_t empty_opt[64] = {};
    return _ZN7android18BufferItemConsumer13releaseBufferERKNS_10BufferItemERKNS_2spINS_5FenceEEENSt3__18optionalINS9_8functionIFvRKNS4_INS_13GraphicBufferEEEEEEEE(
        self, item, releaseFence, empty_opt);
}

COMPAT_EXPORT bool _ZN7android10MppWrapper11IsSupportedENS0_14ProcessingTypeENS_2spINS_8AMessageEEE(
    void* self, int32_t type, const void* paramsSp) {
    return _ZN7android10MppWrapper11IsSupportedENS0_14ProcessingTypeERKNS_2spINS_8AMessageEEE(
        self, type, paramsSp);
}

COMPAT_EXPORT int32_t _ZN7android10MppWrapper4initENS_2spINS_8AMessageEEENS1_INS_7SurfaceEEES3_(
    void* self, const void* paramsSp, void* const* surfaceSp, const void* callbackSp) {
    void* surface_ptr = surfaceSp ? *surfaceSp : nullptr;
    void* nw_ptr = surface_ptr ? reinterpret_cast<void*>(reinterpret_cast<char*>(surface_ptr) + 0x10) : nullptr;
    return _ZN7android10MppWrapper4initERKNS_2spINS_8AMessageEEERKNS1_I13ANativeWindowEES5_(
        self, paramsSp, &nw_ptr, callbackSp);
}

COMPAT_EXPORT void _ZN7android10AudioTrackC1E19audio_stream_type_tj14audio_format_t20audio_channel_mask_tm20audio_output_flags_tPFviPvS5_ES5_i15audio_session_tNS0_13transfer_typeEPK20audio_offload_info_tRKNS_7content22AttributionSourceStateEPK18audio_attributes_tbfi(
    void* self, int32_t streamType, uint32_t sampleRate, int32_t format, uint32_t channelMask,
    size_t frameCount, int32_t flags, android::legacy_callback_t cbf, void* user,
    int32_t notificationFrames, int32_t sessionId, int32_t transferType,
    const void* offloadInfo, const int32_t* attributionSource,
    const void* pAttributes, bool doNotReconnect, float maxRequiredSpeed,
    int32_t threadCanCallJava) {
    struct { void* ptr; void* refs; } cb_wp{nullptr, nullptr};
    if (cbf != nullptr) {
        auto* bridge = new android::LegacyAudioTrackCallback(cbf, user);
        cb_wp.ptr = bridge;
        cb_wp.refs = bridge->createWeak(bridge);
    }
    alignas(16) uint8_t attr_r32[168] = {};
    *reinterpret_cast<uintptr_t*>(attr_r32) = reinterpret_cast<uintptr_t>(&_ZTVN7android7content22AttributionSourceStateE[2]);
    int32_t* dst_ids = reinterpret_cast<int32_t*>(attr_r32);
    dst_ids[2] = attributionSource ? attributionSource[2] : -1;
    dst_ids[3] = attributionSource ? attributionSource[3] : -1;
    alignas(8) uint8_t empty_str[24] = {};

    _ZN7android10AudioTrackC1E19audio_stream_type_tj14audio_format_t20audio_channel_mask_tm20audio_output_flags_tRKNS_2wpINS0_19IAudioTrackCallbackEEEi15audio_session_tNS0_13transfer_typeEPK20audio_offload_info_tRKNS_7content22AttributionSourceStateEPK18audio_attributes_tbfiRKNSt3__112basic_stringIcNSM_11char_traitsIcEENSM_9allocatorIcEEEE(
        self, streamType, sampleRate, format, channelMask, frameCount, flags,
        &cb_wp, notificationFrames, sessionId, transferType, offloadInfo,
        attr_r32, pAttributes, doNotReconnect, maxRequiredSpeed, threadCanCallJava, empty_str);
}

}  // extern "C"
""".lstrip()

DEFAULT_PERMISSIONS_NEWTRIM_XML = """<?xml version='1.0' encoding='utf-8' standalone='yes' ?>
<exceptions>
  <exception package="com.samsung.app.newtrim">
    <permission name="android.permission.ACCESS_MEDIA_LOCATION" fixed="false"/>
    <permission name="android.permission.READ_EXTERNAL_STORAGE" fixed="false"/>
    <permission name="android.permission.WRITE_EXTERNAL_STORAGE" fixed="false"/>
    <permission name="android.permission.READ_MEDIA_AUDIO" fixed="false"/>
    <permission name="android.permission.READ_MEDIA_VIDEO" fixed="false"/>
    <permission name="android.permission.READ_MEDIA_IMAGES" fixed="false"/>
  </exception>
</exceptions>
"""

SMARTSCAN_SMALI_ORIG = (
    "    sget-object v1, Lx1/c;->SUPPORT_SMART_SCAN_EXTRACT_TEXT:Lx1/c;\n"
    "\n"
    "    const/4 v2, 0x0\n"
    "\n"
    "    invoke-static {v1, v2, v4, v1}, Lcom/sec/android/app/camera/engine/core/callback/h;->w(Lx1/c;ZLjava/util/EnumMap;Lx1/c;)V\n"
    "\n"
    "    sget-object v1, Lx1/c;->SUPPORT_SMART_SCAN_MANUAL_CROP:Lx1/c;\n"
    "\n"
    "    invoke-static {v1, v2, v4, v1}, Lcom/sec/android/app/camera/engine/core/callback/h;->w(Lx1/c;ZLjava/util/EnumMap;Lx1/c;)V\n"
    "\n"
    "    sget-object v1, Lx1/c;->SUPPORT_STEREO_CAPTURE:Lx1/c;"
)

SMARTSCAN_SMALI_PATCHED = (
    "    sget-object v1, Lx1/c;->SUPPORT_SMART_SCAN_EXTRACT_TEXT:Lx1/c;\n"
    "\n"
    "    const/4 v2, 0x1\n"
    "\n"
    "    invoke-static {v1, v2, v4, v1}, Lcom/sec/android/app/camera/engine/core/callback/h;->w(Lx1/c;ZLjava/util/EnumMap;Lx1/c;)V\n"
    "\n"
    "    sget-object v1, Lx1/c;->SUPPORT_SMART_SCAN_MANUAL_CROP:Lx1/c;\n"
    "\n"
    "    invoke-static {v1, v2, v4, v1}, Lcom/sec/android/app/camera/engine/core/callback/h;->w(Lx1/c;ZLjava/util/EnumMap;Lx1/c;)V\n"
    "\n"
    "    const/4 v2, 0x0\n"
    "\n"
    "    sget-object v1, Lx1/c;->SUPPORT_STEREO_CAPTURE:Lx1/c;"
)


def _host_sdk_tools(checkout: Path) -> Path:
    tools = checkout / "out/host-tools/android-sdk-36/build-tools/android-16"
    if not tools.is_dir():
        raise RuntimeError(f"Missing Android SDK build-tools directory: {tools}")
    return tools


def _java_env() -> dict[str, str]:
    return dict(os.environ, JAVA_TOOL_OPTIONS="-Xmx512m -Xms32m")


def _selinux_get(path: Path) -> bytes | None:
    try:
        return os.getxattr(path, "security.selinux", follow_symlinks=False)
    except OSError:
        return None


def _ensure_dir(directory: Path, mode: int = 0o755, context: bytes = SYSTEM_FILE_CONTEXT) -> bool:
    changed = False
    if directory.is_symlink():
        raise RuntimeError(f"Expected real directory, found symlink: {directory}")
    if not directory.exists():
        for parent in reversed(directory.parents):
            if not parent.exists():
                parent.mkdir(mode=mode)
                os.chown(parent, 0, 0)
                os.chmod(parent, mode)
                os.setxattr(parent, "security.selinux", context)
        directory.mkdir(mode=mode)
        changed = True
    st = directory.lstat()
    if (st.st_mode & 0o7777) != mode or st.st_uid != 0 or st.st_gid != 0 or _selinux_get(directory) != context:
        os.chown(directory, 0, 0)
        os.chmod(directory, mode)
        os.setxattr(directory, "security.selinux", context)
        changed = True
    return changed


def _write_atomic(path: Path, payload: bytes, *, mode: int = 0o644, context: bytes = SYSTEM_FILE_CONTEXT) -> bool:
    """Atomically install payload (breaking hardlinks) and enforce root/mode/SELinux context."""
    _ensure_dir(path.parent, mode=0o755, context=SYSTEM_FILE_CONTEXT)
    if path.exists() and not path.is_symlink():
        st = path.lstat()
        if (
            (st.st_mode & 0o7777) == mode
            and st.st_uid == 0
            and st.st_gid == 0
            and _selinux_get(path) == context
            and path.read_bytes() == payload
        ):
            return False
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
        os.chown(tmp_path, 0, 0)
        os.chmod(tmp_path, mode)
        os.setxattr(tmp_path, "security.selinux", context)
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    return True


def _read_dt_needed(elf_path: Path) -> list[str]:
    out = subprocess.check_output(["readelf", "-d", str(elf_path)], text=True)
    return re.findall(r"\(NEEDED\)\s+Shared library: \[([^\]]+)\]", out)


def _read_soname(elf_path: Path) -> str | None:
    out = subprocess.check_output(["readelf", "-d", str(elf_path)], text=True)
    m = re.search(r"\(SONAME\)\s+Library soname: \[([^\]]+)\]", out)
    return m.group(1) if m else None


def _read_dynsyms(elf_path: Path, *, defined: bool) -> set[str]:
    flag = "--defined-only" if defined else "--undefined-only"
    out = subprocess.check_output(["nm", "-D", flag, str(elf_path)], text=True)
    result: set[str] = set()
    for line in out.splitlines():
        parts = line.split()
        if not parts:
            continue
        if not defined and parts[0] == "w":
            # Weak undefined symbols (e.g. __google_potentially_blocking_region_*) resolve to 0 safely.
            continue
        result.add(parts[-1].split("@")[0])
    return result


def _read_prop_value(prop_file: Path, keys: tuple[str, ...]) -> str | None:
    if not prop_file.is_file():
        return None
    for line in prop_file.read_text(encoding="utf-8", errors="ignore").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        if k.strip() in keys and v.strip():
            return v.strip()
    return None


def _detect_target_model(system: Path, vendor: Path | None, explicit_model: str | None = None) -> str | None:
    if explicit_model is not None:
        return explicit_model
    if vendor is not None:
        model = _read_prop_value(vendor / "build.prop", ("ro.product.vendor.model",))
        if model:
            return model
    return _read_prop_value(system / "build.prop", ("ro.product.system.model", "ro.product.model"))


def _patch_camera_feature_xml_text(text: str) -> str:
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise RuntimeError(f"Invalid camera-feature.xml XML: {exc}") from exc
    if root.tag != "resources" or "</resources>" not in text:
        raise RuntimeError("Unexpected camera-feature.xml structure (missing <resources>)")

    updated = text
    required_features = (
        ("SUPPORT_SCENE_OPTIMIZER", "true"),
        ("SUPPORT_SMART_SCAN_MANUAL_CROP", "true"),
        ("SUPPORT_SMART_SCAN_EXTRACT_TEXT", "true"),
    )
    for name, desired in required_features:
        pattern = re.compile(
            rf'(<local\s+[^>]*\bname="{re.escape(name)}"[^>]*\bvalue=")([^"]*)("[^>]*?/?>)'
        )
        matches = list(pattern.finditer(updated))
        if len(matches) > 1:
            raise RuntimeError(f"Duplicate {name} entries in camera-feature.xml")
        if len(matches) == 1:
            if matches[0].group(2).lower() != desired:
                updated = pattern.sub(rf"\g<1>{desired}\g<3>", updated, count=1)
        else:
            entry = f'    <local name="{name}" value="{desired}"/>\n'
            updated = updated.replace("</resources>", entry + "</resources>", 1)

    ET.fromstring(updated)
    return updated


def _patch_camera_feature_xml(system: Path, *, checkout: Path | None = None, model: str | None = None) -> bool:
    path = system / "cameradata/camera-feature.xml"
    if not path.is_file():
        raise RuntimeError(f"Missing camera-feature.xml: {path}")
    existing_text = path.read_text(encoding="utf-8")
    # Always validate the target XML first so corrupt/duplicate files fail closed.
    patched_existing = _patch_camera_feature_xml_text(existing_text)

    if model in MODEL_STOCK_CAMERA_FEATURE and checkout is not None:
        rel_stock, expected_sha = MODEL_STOCK_CAMERA_FEATURE[model]
        stock_cf = checkout / rel_stock
        if not stock_cf.is_file() or digest(stock_cf) != expected_sha:
            raise RuntimeError(f"Missing or changed stock {model} camera-feature.xml: {stock_cf}")
        updated = _patch_camera_feature_xml_text(stock_cf.read_text(encoding="utf-8"))
    else:
        updated = patched_existing

    return _write_atomic(path, updated.encode("utf-8"), mode=0o644, context=SYSTEM_FILE_CONTEXT)


def _ensure_floating_feature_smart_scan(system: Path) -> bool:
    path = system / "etc/floating_feature.xml"
    if not path.is_file():
        raise RuntimeError(f"Missing floating_feature.xml: {path}")
    text = path.read_text(encoding="utf-8")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise RuntimeError(f"Invalid floating_feature.xml XML: {exc}") from exc

    updated = text
    tag = "SEC_FLOATING_FEATURE_CAMERA_CONFIG_VENDOR_LIB_INFO"
    elem = root.find(tag)
    if elem is None:
        raise RuntimeError(f"Missing {tag} in floating_feature.xml")
    tokens = [tok.strip() for tok in (elem.text or "").split(",") if tok.strip()]
    if not any(tok.startswith("smart_scan.samsung") for tok in tokens):
        tokens.append("smart_scan.samsung.v2")
        pattern = re.compile(rf"(<{tag}>)([^<]*)(</{tag}>)")
        updated, count = pattern.subn(rf"\g<1>{','.join(tokens)}\g<3>", updated, count=1)
        if count != 1:
            raise RuntimeError(f"Expected unique {tag} element in floating_feature.xml")

    doc_tag = "SEC_FLOATING_FEATURE_CAMERA_DOCUMENTSCAN_SOLUTIONS"
    doc_elem = root.find(doc_tag)
    if doc_elem is None:
        if "</SecFloatingFeatureSet>" not in updated:
            raise RuntimeError("Unexpected floating_feature.xml structure (missing </SecFloatingFeatureSet>)")
        entry = f"    <{doc_tag}>{DOCUMENTSCAN_SOLUTIONS}</{doc_tag}>\n"
        updated = updated.replace("</SecFloatingFeatureSet>", entry + "</SecFloatingFeatureSet>", 1)
    elif (doc_elem.text or "").strip() != DOCUMENTSCAN_SOLUTIONS:
        pattern = re.compile(rf"(<{doc_tag}>)([^<]*)(</{doc_tag}>)")
        updated, count = pattern.subn(rf"\g<1>{DOCUMENTSCAN_SOLUTIONS}\g<3>", updated, count=1)
        if count != 1:
            raise RuntimeError(f"Expected unique {doc_tag} element in floating_feature.xml")

    ET.fromstring(updated)
    return _write_atomic(path, updated.encode("utf-8"), mode=0o644, context=SYSTEM_FILE_CONTEXT)


def _patch_samsung_camera_apk(checkout: Path, system: Path) -> bool:
    """Flip Lx1/d.<init>() SUPPORT_SMART_SCAN_{EXTRACT_TEXT,MANUAL_CROP} defaults to true."""
    apk = system / "priv-app/SamsungCamera/SamsungCamera.apk"
    if not apk.is_file():
        raise RuntimeError(f"Missing SamsungCamera.apk: {apk}")
    tools = _host_sdk_tools(checkout)
    env = _java_env()

    with tempfile.TemporaryDirectory(prefix="s10-cam-smartscan-") as tmp_dir:
        tmp = Path(tmp_dir)
        orig_copy = tmp / "orig.apk"
        shutil.copyfile(apk, orig_copy)
        with zipfile.ZipFile(orig_copy) as zf:
            if "classes3.dex" not in zf.namelist():
                raise RuntimeError("SamsungCamera.apk missing classes3.dex")
            orig_dex = zf.read("classes3.dex")

        dex_path = tmp / "classes3.dex"
        dex_path.write_bytes(orig_dex)
        probe_dir = tmp / "probe"
        subprocess.run(
            ["baksmali", "d", "-l", "-j", "1", "--classes", "Lx1/d;", "-o", str(probe_dir), str(dex_path)],
            env=env, check=True, capture_output=True, text=True,
        )
        probe_smali = probe_dir / "x1/d.smali"
        if not probe_smali.is_file():
            raise RuntimeError("Lx1/d; not found in SamsungCamera.apk classes3.dex")
        probe_text = probe_smali.read_text(encoding="utf-8")
        if probe_text.count(SMARTSCAN_SMALI_PATCHED) == 1 and probe_text.count(SMARTSCAN_SMALI_ORIG) == 0:
            subprocess.run([str(tools / "zipalign"), "-c", "4", str(apk)], check=True, capture_output=True, text=True)
            return False
        if probe_text.count(SMARTSCAN_SMALI_ORIG) != 1:
            raise RuntimeError("Unexpected Lx1/d.<init>() SMART_SCAN smali pattern in SamsungCamera.apk")

        dis_dir = tmp / "dex3_all"
        subprocess.run(
            ["baksmali", "d", "-l", "-j", "4", "-o", str(dis_dir), str(dex_path)],
            env=env, check=True, capture_output=True, text=True,
        )
        target_smali = dis_dir / "x1/d.smali"
        smali_text = target_smali.read_text(encoding="utf-8")
        if smali_text.count(SMARTSCAN_SMALI_ORIG) != 1:
            raise RuntimeError("Failed unique match for Lx1/d.<init>() SMART_SCAN block")
        target_smali.write_text(smali_text.replace(SMARTSCAN_SMALI_ORIG, SMARTSCAN_SMALI_PATCHED, 1), encoding="utf-8")

        rebuilt_dex = tmp / "classes3_patched.dex"
        subprocess.run(
            ["smali", "a", "-a", "31", "-j", "4", "-o", str(rebuilt_dex), str(dis_dir)],
            env=env, check=True, capture_output=True, text=True,
        )
        new_dex = rebuilt_dex.read_bytes()
        if set(dex_classes(new_dex)) != set(dex_classes(orig_dex)):
            raise RuntimeError("Class set changed while rebuilding SamsungCamera.apk classes3.dex")

        unaligned = tmp / "unaligned.apk"
        with zipfile.ZipFile(orig_copy) as src_zf, zipfile.ZipFile(unaligned, "w") as dst_zf:
            for item in src_zf.infolist():
                zi = zipfile.ZipInfo(item.filename, item.date_time)
                zi.compress_type = item.compress_type
                zi.create_system = item.create_system
                zi.external_attr = item.external_attr
                data = new_dex if item.filename == "classes3.dex" else src_zf.read(item.filename)
                dst_zf.writestr(zi, data)

        aligned = tmp / "aligned.apk"
        subprocess.run(
            [str(tools / "zipalign"), "-f", "-p", "4", str(unaligned), str(aligned)],
            check=True, capture_output=True, text=True,
        )
        retain_oem_certificate(orig_copy, aligned)
        subprocess.run(
            [str(tools / "zipalign"), "-c", "4", str(aligned)],
            check=True, capture_output=True, text=True,
        )
        if signing_block(aligned.read_bytes()) != signing_block(orig_copy.read_bytes()):
            raise RuntimeError("OEM signing block mismatch after SamsungCamera.apk repackaging")
        return _write_atomic(apk, aligned.read_bytes(), mode=0o644, context=SYSTEM_FILE_CONTEXT)


def _compile_shared_lib(
    source_code: str,
    soname: str,
    link_libs: list[Path],
) -> bytes:
    """Compile a minimal freestanding Bionic AArch64 shared library against target system libs."""
    for dep in link_libs:
        if not dep.is_file():
            raise RuntimeError(f"Missing target shared library for {soname} link: {dep}")
    with tempfile.TemporaryDirectory(prefix=f"s10-build-{soname}-") as tmp_dir:
        tmp = Path(tmp_dir)
        cpp = tmp / "shim.cpp"
        obj = tmp / "shim.o"
        out_so = tmp / soname
        cpp.write_text(source_code, encoding="utf-8")
        subprocess.run(
            [
                "clang++",
                "--target=aarch64-linux-android31",
                "-std=c++20",
                "-O2",
                "-c",
                "-fPIC",
                "-ffreestanding",
                "-fno-exceptions",
                "-fno-rtti",
                "-nostdlibinc",
                "-fvisibility=hidden",
                str(cpp),
                "-o",
                str(obj),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        subprocess.run(
            [
                "aarch64-linux-gnu-ld",
                "-shared",
                "-soname",
                soname,
                "--gc-sections",
                "--build-id=none",
                str(obj),
                *map(str, link_libs),
                "-o",
                str(out_so),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        needed = _read_dt_needed(out_so)
        if any(lib.startswith("libc.so.6") or "glibc" in lib or "libstdc++.so.6" in lib for lib in needed):
            raise RuntimeError(f"Compiled {soname} unexpectedly depends on glibc: {needed}")
        return out_so.read_bytes()


def _resolve_bionic_libc(system: Path) -> Path:
    bootstrap = system / "lib64/bootstrap/libc.so"
    if bootstrap.is_file():
        return bootstrap
    direct = system / "lib64/libc.so"
    if direct.is_file():
        return direct
    raise RuntimeError(f"Missing Android Bionic libc.so in {system / 'lib64'}")


def _validate_public_library_entry(config_name: str, libname: str) -> None:
    if config_name.startswith("public.libraries-") and config_name.endswith(".txt"):
        company = config_name[len("public.libraries-"):-len(".txt")]
        if not (libname.startswith("lib") and libname.endswith(f".{company}.so")):
            raise ValueError(
                f"{config_name} entry {libname!r} violates libnativeloader rule (must match lib*.{company}.so)"
            )


def _update_public_libraries_file(
    path: Path,
    required_entries: tuple[str, ...],
    *,
    remove_libs: tuple[str, ...] = (),
) -> bool:
    if not path.is_file():
        raise RuntimeError(f"Missing public libraries config: {path}")
    for entry in required_entries:
        _validate_public_library_entry(path.name, entry.split()[0])

    remove_set = set(remove_libs)
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    kept_lines: list[str] = []
    removed = False
    existing_libs: set[str] = set()
    for line in lines:
        s = line.strip()
        if s and not s.startswith("#"):
            lib = s.split()[0]
            if lib in remove_set:
                removed = True
                continue
            existing_libs.add(lib)
        kept_lines.append(line)

    additions = [entry for entry in required_entries if entry.split()[0] not in existing_libs]
    if not additions and not removed:
        return False
    base = "\n".join(kept_lines)
    if base:
        base += "\n"
    updated = base + ("\n".join(additions) + "\n" if additions else "")
    return _write_atomic(path, updated.encode("utf-8"), mode=0o644, context=SYSTEM_FILE_CONTEXT)


def _patchelf_bytes(
    src_path: Path,
    *,
    replace_needed: tuple[tuple[str, str], ...] = (),
    add_needed: tuple[str, ...] = (),
    set_soname: str | None = None,
) -> bytes:
    current = _read_dt_needed(src_path)
    need_replace = [(old, new) for old, new in replace_needed if old in current]
    need_add = [lib for lib in add_needed if lib not in current]
    need_soname = set_soname is not None and _read_soname(src_path) != set_soname
    if not need_replace and not need_add and not need_soname:
        return src_path.read_bytes()
    with tempfile.TemporaryDirectory(prefix="s10-patchelf-") as tmp_dir:
        work = Path(tmp_dir) / src_path.name
        shutil.copyfile(src_path, work)
        if need_soname:
            subprocess.run(["patchelf", "--set-soname", set_soname, str(work)], check=True, capture_output=True, text=True)
        for old, new in need_replace:
            subprocess.run(["patchelf", "--replace-needed", old, new, str(work)], check=True, capture_output=True, text=True)
        for lib in need_add:
            subprocess.run(["patchelf", "--add-needed", lib, str(work)], check=True, capture_output=True, text=True)
        return work.read_bytes()


def _configure_document_scanner(
    checkout: Path,
    system: Path,
    vendor: Path | None,
    stock_system: Path,
    *,
    model: str | None = None,
) -> dict:
    changed_files: list[str] = []

    stock_smartscan = stock_system / "lib64/libSmartScan.camera.samsung.so"
    if not stock_smartscan.is_file() or digest(stock_smartscan) != STOCK_SMARTSCAN_SHA256:
        raise RuntimeError(f"Expected verified S10 stock libSmartScan.camera.samsung.so at {stock_smartscan}")
    if vendor is not None:
        verifier_model = vendor / "saiv/image_understanding/db/smartscan_verifier/document_verifier_cnn.tflite"
        if not verifier_model.is_file():
            raise RuntimeError(f"Missing SmartScan document verifier model: {verifier_model}")
    deep_doc = system / "lib64/libDeepDocRectify.camera.samsung.so"
    if not deep_doc.is_file():
        raise RuntimeError(f"Missing libDeepDocRectify.camera.samsung.so: {deep_doc}")
    for req_lib in ("libSimpleDocRectify.camera.samsung.so", "libRectify.camera.samsung.so", "libDocRectifyWrapper.camera.samsung.so"):
        if not (system / "lib64" / req_lib).is_file():
            raise RuntimeError(f"Missing DocumentScan native library: {system / 'lib64' / req_lib}")
    pub_cam = system / "etc/public.libraries-camera.samsung.txt"

    if _patch_camera_feature_xml(system, checkout=checkout, model=model):
        changed_files.append("cameradata/camera-feature.xml")
    if _ensure_floating_feature_smart_scan(system):
        changed_files.append("etc/floating_feature.xml")
    if _patch_samsung_camera_apk(checkout, system):
        changed_files.append("priv-app/SamsungCamera/SamsungCamera.apk")

    if _write_atomic(system / "lib64/libSmartScan.camera.samsung.so", stock_smartscan.read_bytes(), mode=0o644, context=SYSTEM_LIB_CONTEXT):
        changed_files.append("lib64/libSmartScan.camera.samsung.so")

    libc = _resolve_bionic_libc(system)
    ss_compat_bytes = _compile_shared_lib(
        SMARTSCAN_COMPAT_CPP,
        SMARTSCAN_COMPAT_NAME,
        [system / "lib64/libSmartScan.camera.samsung.so", libc],
    )
    if _write_atomic(system / "lib64" / SMARTSCAN_COMPAT_NAME, ss_compat_bytes, mode=0o644, context=SYSTEM_LIB_CONTEXT):
        changed_files.append(f"lib64/{SMARTSCAN_COMPAT_NAME}")

    patched_deep = _patchelf_bytes(deep_doc, add_needed=(SMARTSCAN_COMPAT_NAME,))
    if _write_atomic(deep_doc, patched_deep, mode=0o644, context=SYSTEM_LIB_CONTEXT):
        changed_files.append("lib64/libDeepDocRectify.camera.samsung.so")

    if _update_public_libraries_file(
        pub_cam,
        (
            "libSmartScan.camera.samsung.so",
            "libRectify.camera.samsung.so",
            "libDocRectifyWrapper.camera.samsung.so",
            "libSimpleDocRectify.camera.samsung.so",
        ),
        remove_libs=(SMARTSCAN_COMPAT_NAME,),
    ):
        changed_files.append("etc/public.libraries-camera.samsung.txt")
    if _update_public_libraries_file(
        system / "etc/public.libraries.txt",
        (f"{SMARTSCAN_COMPAT_NAME} 64 nopreload",),
    ):
        changed_files.append("etc/public.libraries.txt")

    return {
        "changed_files": changed_files,
        "smartscan_sha256": digest(system / "lib64/libSmartScan.camera.samsung.so"),
        "smartscan_compat_sha256": digest(system / "lib64" / SMARTSCAN_COMPAT_NAME),
        "camera_apk_sha256": digest(system / "priv-app/SamsungCamera/SamsungCamera.apk"),
    }


def _configure_camera_native_stack(
    system: Path,
    vendor: Path | None,
    stock_system: Path,
) -> dict:
    """Restore stock S10 Night, Scene/DocumentScan, Food, SNAP HIDL, and SlowMo camera libraries."""
    changed_files: list[str] = []

    stock_ion = stock_system / "lib64/libion.so"
    if not stock_ion.is_file() or digest(stock_ion) != STOCK_LIBION_SHA256:
        raise RuntimeError(f"Expected verified stock S10 libion.so at {stock_ion}")
    if vendor is not None:
        for req_dir in ("saiv/mpi_model", "saiv/swisp_1.0/db", "saiv/image_understanding/db/slens_detector"):
            if not (vendor / req_dir).is_dir():
                raise RuntimeError(f"Missing vendor camera AI model directory: {vendor / req_dir}")

    # Install legacy S10 ION wrapper under an isolated SONAME so Android 17's global libion.so stays untouched
    # while libMultiFrameProcessing30 gets real Exynos 4.14 ION allocations instead of Android 17 stubs.
    legacy_ion_bytes = _patchelf_bytes(stock_ion, set_soname=LEGACY_ION_NAME)
    if _write_atomic(system / "lib64" / LEGACY_ION_NAME, legacy_ion_bytes, mode=0o644, context=SYSTEM_LIB_CONTEXT):
        changed_files.append(f"lib64/{LEGACY_ION_NAME}")

    restored_hashes: dict[str, str] = {}
    for lib_name, expected_sha in CAMERA_RESTORE_LIB_SHA256.items():
        src = stock_system / "lib64" / lib_name
        if not src.is_file() or digest(src) != expected_sha:
            raise RuntimeError(f"Expected verified stock S10 camera library {lib_name} at {src}")
        if lib_name == "libMultiFrameProcessing30.camera.samsung.so":
            payload = _patchelf_bytes(src, replace_needed=(("libion.so", LEGACY_ION_NAME),))
        else:
            payload = src.read_bytes()
        dst = system / "lib64" / lib_name
        if _write_atomic(dst, payload, mode=0o644, context=SYSTEM_LIB_CONTEXT):
            changed_files.append(f"lib64/{lib_name}")
        restored_hashes[lib_name] = digest(dst)

    if _update_public_libraries_file(system / "etc/public.libraries-camera.samsung.txt", CAMERA_PUBLIC_CAMERA_LIBS):
        changed_files.append("etc/public.libraries-camera.samsung.txt")
    if _update_public_libraries_file(system / "etc/public.libraries-snap.samsung.txt", CAMERA_PUBLIC_SNAP_LIBS):
        changed_files.append("etc/public.libraries-snap.samsung.txt")

    return {
        "changed_files": changed_files,
        "legacy_ion_sha256": digest(system / "lib64" / LEGACY_ION_NAME),
        "restored_libraries": restored_hashes,
    }


def _verify_signed_apk(tools: Path, apk: Path, expected_package: str) -> None:
    if not apk.is_file():
        raise RuntimeError(f"Missing APK: {apk}")
    with zipfile.ZipFile(apk) as zf:
        if zf.testzip() is not None:
            raise RuntimeError(f"Corrupt APK ZIP archive: {apk}")
    sig = subprocess.run(
        ["java", "-jar", str(tools / "lib/apksigner.jar"), "verify", "--print-certs", str(apk)],
        env=_java_env(), check=True, capture_output=True, text=True,
    ).stdout
    digests = re.findall(r"(?m)^Signer #\d+ certificate SHA-256 digest: ([0-9a-f]+)$", sig)
    if digests != [PLATFORM_SIGNER_SHA256]:
        raise RuntimeError(f"Unexpected APK certificate for {apk}: {digests}")
    badging = subprocess.run(
        [str(tools / "aapt2"), "dump", "badging", str(apk)],
        check=True, capture_output=True, text=True,
    ).stdout
    if f"package: name='{expected_package}'" not in badging.splitlines()[0]:
        raise RuntimeError(f"Unexpected package inside {apk}: {badging.splitlines()[0]}")
    subprocess.run([str(tools / "zipalign"), "-c", "4", str(apk)], check=True, capture_output=True, text=True)


def _patch_vesframework_audiotrack_size(raw: bytes) -> bytes:
    orig_count = raw.count(VES_AUDIOTRACK_ORIG)
    patch_count = raw.count(VES_AUDIOTRACK_PATCH)
    if patch_count == 1 and orig_count == 0:
        return raw
    if orig_count != 1:
        raise RuntimeError(
            f"Unexpected AudioTrack allocation sequence in libvesframework (orig={orig_count}, patched={patch_count})"
        )
    return raw.replace(VES_AUDIOTRACK_ORIG, VES_AUDIOTRACK_PATCH, 1)


def _extract_apex_lib(apex_path: Path, inner_rel: str, out_path: Path) -> bool:
    if not apex_path.is_file():
        return False
    with tempfile.TemporaryDirectory(prefix="s10-apex-lib-") as tmp_dir:
        tmp = Path(tmp_dir)
        with zipfile.ZipFile(apex_path) as outer:
            if "original_apex" in outer.namelist():
                orig_apex = tmp / "original.apex"
                orig_apex.write_bytes(outer.read("original_apex"))
                with zipfile.ZipFile(orig_apex) as inner:
                    payload_bytes = inner.read("apex_payload.img")
            else:
                payload_bytes = outer.read("apex_payload.img")
        payload = tmp / "apex_payload.img"
        payload.write_bytes(payload_bytes)
        subprocess.run(
            ["7z", "e", "-y", f"-o{tmp}", str(payload), inner_rel],
            check=True, capture_output=True, text=True,
        )
        extracted = tmp / Path(inner_rel).name
        if not extracted.is_file():
            raise RuntimeError(f"{inner_rel} missing inside {apex_path}")
        out_path.write_bytes(extracted.read_bytes())
        return True


def _configure_video_editor(checkout: Path, system: Path, stock_system: Path) -> dict:
    changed_files: list[str] = []
    tools = _host_sdk_tools(checkout)

    for rel_dir, apk_name, pkg in (
        ("app/VideoEditorLite_Dream_N", "VideoEditorLite_Dream_N.apk", "com.sec.android.app.vepreload"),
        ("app/VideoTrimmer", "VideoTrimmer.apk", "com.samsung.app.newtrim"),
    ):
        src_apk = stock_system / rel_dir / apk_name
        _verify_signed_apk(tools, src_apk, pkg)
        dst_dir = system / rel_dir
        if _ensure_dir(dst_dir, mode=0o755, context=SYSTEM_FILE_CONTEXT):
            changed_files.append(rel_dir)
        if _write_atomic(dst_dir / apk_name, src_apk.read_bytes(), mode=0o644, context=SYSTEM_FILE_CONTEXT):
            changed_files.append(f"{rel_dir}/{apk_name}")

    # Retain candidate's OneUI 9 videoeditor_sdk.jar (+ .fsv_meta), and restore semsdrvideoconverter.
    for rel in ("framework/semsdrvideoconverter.jar", "etc/permissions/semsdrvideoconverter.xml"):
        src = stock_system / rel
        if not src.is_file():
            raise RuntimeError(f"Missing S10 framework/permission input: {src}")
        if _write_atomic(system / rel, src.read_bytes(), mode=0o644, context=SYSTEM_FILE_CONTEXT):
            changed_files.append(rel)

    if not (system / "etc/default-permissions/default-permissions-com.sec.android.app.vepreload.xml").is_file():
        raise RuntimeError("Missing default-permissions-com.sec.android.app.vepreload.xml")
    if _write_atomic(
        system / "etc/default-permissions/default-permissions-com.samsung.app.newtrim.xml",
        DEFAULT_PERMISSIONS_NEWTRIM_XML.encode("utf-8"),
        mode=0o644,
        context=SYSTEM_FILE_CONTEXT,
    ):
        changed_files.append("etc/default-permissions/default-permissions-com.samsung.app.newtrim.xml")

    libc = _resolve_bionic_libc(system)
    ve_compat_bytes = _compile_shared_lib(
        VE_COMPAT_CPP,
        VE_COMPAT_NAME,
        [
            libc,
            system / "lib64/libc++.so",
            system / "lib64/libutils.so",
            system / "lib64/libui.so",
            system / "lib64/libgui.so",
            system / "lib64/libmppclient.so",
            system / "lib64/libaudioclient.so",
            system / "lib64/framework-permission-aidl-cpp.so",
        ],
    )
    if _write_atomic(system / "lib64" / VE_COMPAT_NAME, ve_compat_bytes, mode=0o644, context=SYSTEM_LIB_CONTEXT):
        changed_files.append(f"lib64/{VE_COMPAT_NAME}")

    if not (system / "lib64/libaudiobase.so").is_file():
        raise RuntimeError("Missing Android 17 libaudiobase.so required by libvesframework compat")

    for name in VE_RESTORE_LIBS:
        src = stock_system / "lib64" / name
        if not src.is_file():
            raise RuntimeError(f"Missing stock VE library: {src}")
        dst = system / "lib64" / name
        with tempfile.TemporaryDirectory(prefix="s10-ve-patch-") as tmp_dir:
            staged = Path(tmp_dir) / name
            payload = src.read_bytes()
            if name == "libvesframework.videoeditor.samsung.so":
                payload = _patch_vesframework_audiotrack_size(payload)
            staged.write_bytes(payload)
            if name == "libvesgraphicframework.videoeditor.samsung.so":
                payload = _patchelf_bytes(
                    staged, replace_needed=(("libimagecodec.quram.so", "libimagecodec.media.quram.so"),)
                )
            elif name == "libvesframework.videoeditor.samsung.so":
                payload = _patchelf_bytes(
                    staged,
                    replace_needed=(("libimagecodec.quram.so", "libimagecodec.media.quram.so"),),
                    add_needed=("libaudiobase.so", VE_COMPAT_NAME),
                )
            elif name in ("libsimgp.so", "libapex_cmn.so"):
                payload = _patchelf_bytes(staged, add_needed=(VE_COMPAT_NAME,))
            if _write_atomic(dst, payload, mode=0o644, context=SYSTEM_LIB_CONTEXT):
                changed_files.append(f"lib64/{name}")

    for name in REQUIRED_R32_AUDIO_LIBS:
        if not (system / "lib64" / name).is_file():
            raise RuntimeError(f"Missing required audio library in candidate: {system / 'lib64' / name}")

    if _update_public_libraries_file(
        system / "etc/public.libraries-videoeditor.samsung.txt",
        (
            "libvesgraphicframework.videoeditor.samsung.so 64",
            "libvesinterface.videoeditor.samsung.so 64",
            "libvesframework.videoeditor.samsung.so 64",
        ),
        remove_libs=(VE_COMPAT_NAME,),
    ):
        changed_files.append("etc/public.libraries-videoeditor.samsung.txt")

    if _update_public_libraries_file(
        system / "etc/public.libraries-media.samsung.txt",
        ("libsimgp_jni.media.samsung.so",),
        remove_libs=("libsimgp.so",),
    ):
        changed_files.append("etc/public.libraries-media.samsung.txt")

    if _update_public_libraries_file(
        system / "etc/public.libraries-audio.samsung.txt",
        (),
        remove_libs=REQUIRED_R32_AUDIO_LIBS,
    ):
        changed_files.append("etc/public.libraries-audio.samsung.txt")

    if _update_public_libraries_file(
        system / "etc/public.libraries.txt",
        (
            f"{VE_COMPAT_NAME} 64 nopreload",
            "libsimgp.so 64 nopreload",
            *(f"{name} 64 nopreload" for name in REQUIRED_R32_AUDIO_LIBS),
        ),
    ):
        changed_files.append("etc/public.libraries.txt")

    return {
        "changed_files": changed_files,
        "ve_compat_sha256": digest(system / "lib64" / VE_COMPAT_NAME),
        "vesframework_sha256": digest(system / "lib64/libvesframework.videoeditor.samsung.so"),
        "vepreload_sha256": digest(system / "app/VideoEditorLite_Dream_N/VideoEditorLite_Dream_N.apk"),
        "newtrim_sha256": digest(system / "app/VideoTrimmer/VideoTrimmer.apk"),
    }


def verify_elf_closure(system: Path) -> dict:
    """Verify 0 missing DT_NEEDED libs and 0 missing non-weak UNDEF dynamic symbols."""
    lib64 = system / "lib64"
    bootstrap = lib64 / "bootstrap"
    targets = [
        "libSmartScan.camera.samsung.so",
        SMARTSCAN_COMPAT_NAME,
        "libDeepDocRectify.camera.samsung.so",
        "libDocRectifyWrapper.camera.samsung.so",
        "libSimpleDocRectify.camera.samsung.so",
        "libRectify.camera.samsung.so",
        LEGACY_ION_NAME,
        *CAMERA_RESTORE_LIBS,
        VE_COMPAT_NAME,
        *VE_RESTORE_LIBS,
        *REQUIRED_R32_AUDIO_LIBS,
        "libsavsac.so",
        "libsavscmn.so",
    ]
    with tempfile.TemporaryDirectory(prefix="s10-closure-") as tmp_dir:
        tmp = Path(tmp_dir)
        apex_quram = tmp / "libimagecodec.media.quram.so"
        has_apex_quram = _extract_apex_lib(
            system / "apex/com.samsung.android.media.imagecodec.system.signed.apex",
            "lib64/libimagecodec.media.quram.so",
            apex_quram,
        )
        apex_nativehelper = tmp / "libnativehelper.so"
        has_apex_nativehelper = False
        for art_apex in ("com.android.art.capex", "com.android.art.apex"):
            if _extract_apex_lib(system / "apex" / art_apex, "lib64/libnativehelper.so", apex_nativehelper):
                has_apex_nativehelper = True
                break

        # Collect embedded APK native libraries as well.
        apk_libs: list[Path] = []
        for rel_apk in (
            "app/VideoEditorLite_Dream_N/VideoEditorLite_Dream_N.apk",
            "app/VideoTrimmer/VideoTrimmer.apk",
        ):
            apk = system / rel_apk
            if apk.is_file():
                with zipfile.ZipFile(apk) as zf:
                    for member in zf.namelist():
                        if member.startswith("lib/arm64-v8a/") and member.endswith(".so"):
                            out_p = tmp / f"{apk.stem}__{Path(member).name}"
                            out_p.write_bytes(zf.read(member))
                            apk_libs.append(out_p)

        lookup: dict[str, Path] = {}
        for directory in (bootstrap, lib64):
            if directory.is_dir():
                for so_path in directory.iterdir():
                    if so_path.name.endswith(".so") and so_path.is_file():
                        lookup.setdefault(so_path.name, so_path)
        if has_apex_quram:
            lookup["libimagecodec.media.quram.so"] = apex_quram
        if has_apex_nativehelper:
            lookup["libnativehelper.so"] = apex_nativehelper
        for embedded in apk_libs:
            real_name = embedded.name.split("__", 1)[1]
            lookup.setdefault(real_name, embedded)

        defined_cache: dict[Path, set[str]] = {}
        needed_cache: dict[Path, list[str]] = {}

        def _get_defined(p: Path) -> set[str]:
            rp = p.resolve()
            if rp not in defined_cache:
                defined_cache[rp] = _read_dynsyms(rp, defined=True)
            return defined_cache[rp]

        def _get_needed(p: Path) -> list[str]:
            rp = p.resolve()
            if rp not in needed_cache:
                needed_cache[rp] = _read_dt_needed(rp)
            return needed_cache[rp]

        missing_libs: dict[str, list[str]] = {}
        missing_syms: dict[str, list[str]] = {}
        queue: list[tuple[str, Path]] = [(name, lib64 / name) for name in targets]
        for embedded in apk_libs:
            queue.append((f"APK:{embedded.name}", embedded))

        target_names = set(targets) | {Path(e.name.split("__", 1)[1]).name for e in apk_libs}
        for label, elf in queue:
            if not elf.is_file():
                missing_libs[label] = ["<FILE_MISSING>"]
                continue
            needed = _get_needed(elf)
            m_libs = [dep for dep in needed if dep not in lookup]
            if m_libs:
                missing_libs[label] = m_libs
            # Resolve non-weak UNDEF symbols across direct DT_NEEDED libs (plus 2nd-hop within restored/target set).
            provided: set[str] = set(_get_defined(elf))
            dep_stack = [lookup[d] for d in needed if d in lookup]
            seen_deps: set[Path] = {elf.resolve()}
            while dep_stack:
                dep_p = dep_stack.pop()
                rp = dep_p.resolve()
                if rp in seen_deps:
                    continue
                seen_deps.add(rp)
                provided |= _get_defined(dep_p)
                if dep_p.name in target_names:
                    for sub in _get_needed(dep_p):
                        if sub in lookup and lookup[sub].resolve() not in seen_deps:
                            dep_stack.append(lookup[sub])
            undefs = _read_dynsyms(elf, defined=False)
            # Untouched SoundAlive DSP prebuilts resolve C++ ABI/operator new/delete via Zygote app_process64 DT_NEEDED libc++.so.
            if label in ("libSoundAlive_VSP_ver316c_ARMCpp.so", "lib_SoundAlive_SRC384_ver320.so") and "libc++.so" in lookup:
                provided |= _get_defined(lookup["libc++.so"])
            m_syms = sorted(undefs - provided)
            if m_syms:
                missing_syms[label] = m_syms

    if missing_libs or missing_syms:
        raise RuntimeError(f"ELF closure check failed: missing_libs={missing_libs}, missing_syms={missing_syms}")
    return {"checked": len(queue), "missing_libs": {}, "missing_syms": {}}


def configure(
    checkout: Path,
    system: Path,
    vendor: Path | None = None,
    *,
    stock_system: Path | None = None,
    model: str | None = None,
    patch_framework_compat: bool = False,
) -> dict:
    """Apply Camera Document Scanner, Night/Food/SlowMo native stack, per-model XML, and Video Editor fixes."""
    checkout = Path(checkout)
    system = Path(system)
    vendor = Path(vendor) if vendor is not None else None
    stock_system = Path(stock_system) if stock_system is not None else (checkout / DEFAULT_STOCK_REL)

    if not system.is_dir():
        raise RuntimeError(f"Missing target system tree: {system}")
    if not stock_system.is_dir():
        raise RuntimeError(f"Missing S10 stock system tree: {stock_system}")

    detected_model = _detect_target_model(system, vendor, explicit_model=model)
    doc_report = _configure_document_scanner(checkout, system, vendor, stock_system, model=detected_model)
    cam_stack_report = _configure_camera_native_stack(system, vendor, stock_system)
    ve_report = _configure_video_editor(checkout, system, stock_system)
    fw_compat_report = None
    fw_changed: list[str] = []
    if patch_framework_compat:
        from build_s10_camera_version_compat import patch_framework_camera_compat
        fw_compat_report = patch_framework_camera_compat(system / "framework/framework.jar", checkout=checkout)
        if fw_compat_report["changed"]:
            fw_changed.append("framework/framework.jar")
    closure = verify_elf_closure(system)

    all_changed = [
        *doc_report["changed_files"],
        *cam_stack_report["changed_files"],
        *ve_report["changed_files"],
        *fw_changed,
    ]
    return {
        "changed": bool(all_changed),
        "changed_files": all_changed,
        "model": detected_model,
        "document_scanner": doc_report,
        "camera_native_stack": cam_stack_report,
        "video_editor": ve_report,
        "framework_camera_compat": fw_compat_report,
        "elf_closure": closure,
    }


configure_camera_video_features = configure


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path, default=ROOT)
    parser.add_argument("--system", type=Path, required=True)
    parser.add_argument("--vendor", type=Path, default=None)
    parser.add_argument("--stock-system", type=Path, default=None)
    parser.add_argument("--model", type=str, default=None, choices=("SM-G970F", "SM-G973F", "SM-G975F"))
    parser.add_argument("--patch-framework-compat", action="store_true")
    args = parser.parse_args(argv)
    report = configure(
        args.checkout,
        args.system,
        args.vendor,
        stock_system=args.stock_system,
        model=args.model,
        patch_framework_compat=args.patch_framework_compat,
    )
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
