#!/usr/bin/env python3
"""Integrate S10 Exynos 9820 hardware HALs, apps, AI feature cleanup, and assessments.

Covers targets #1 (RIL update & radio stability props/contexts/VINTF), #8 (Face Unlock
native stack + SELinux mapping), #11 (Game Booster / GOS / GameTools / GameHome),
#15 (SmartCapture + NiceShot assessment), #18 (Digital Wellbeing), #13 (PhotoEditor +
AI floating_feature cleanup), #9 (Routines + GoodLock / XDA APK curation), and
#19b (Nexmon BCM4375 monitor/injection feasibility assessment).
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile

from prepare_oneui9_s10_candidate import properties, set_property
from s10_models import MODELS, digest
from s10_modern_camera import replace_file

PLATFORM_SIGNER_SHA256 = "34df0e7a9f1cf1892e45c056b4973cd81ccf148a4050d11aea4ac5a65f900a42"
FACE_TA_UUID = "00000000-0000-0000-0000-5345435f4652"

# Exynos 9820 RIL payload files from platform/exynos9820/patches/vendor/vendor.
# Working-tree copies of android.hardware.radio@{1.1,1.6}.so may be corrupted on disk,
# in which case read_clean_patch_bytes() validates and recovers the intact blob from git HEAD.
RIL_BINARIES = (
    ("bin/hw/rild", 0o755, True),
)

RIL_LIB64_FILES = (
    "lib64/android.hardware.radio.config@1.0.so",
    "lib64/android.hardware.radio.config@1.1.so",
    "lib64/android.hardware.radio.config@1.2.so",
    "lib64/android.hardware.radio.config@1.3.so",
    "lib64/android.hardware.radio.deprecated@1.0.so",
    "lib64/android.hardware.radio@1.0.so",
    "lib64/android.hardware.radio@1.1.so",
    "lib64/android.hardware.radio@1.2.so",
    "lib64/android.hardware.radio@1.3.so",
    "lib64/android.hardware.radio@1.4.so",
    "lib64/android.hardware.radio@1.5.so",
    "lib64/android.hardware.radio@1.6.so",
    "lib64/libSemDataProps.so",
    "lib64/libSemTelephonyProps.so",
    "lib64/libril_sem.so",
    "lib64/librilutils.so",
    "lib64/libsec-ril.so",
    "lib64/libsec_semRil.so",
    "lib64/libsecnativefeature.so",
    "lib64/libsecril-client.so",
    "lib64/libsemnativecarrierfeature.so",
    "lib64/vendor.samsung.hardware.radio.bridge@2.0.so",
    "lib64/vendor.samsung.hardware.radio.bridge@2.1.so",
    "lib64/vendor.samsung.hardware.radio.channel@2.0.so",
    "lib64/vendor.samsung.hardware.radio@2.0.so",
    "lib64/vendor.samsung.hardware.radio@2.1.so",
    "lib64/vendor.samsung.hardware.radio@2.2.so",
)

RIL_LIB32_FILES = (
    "lib/libsec_semRil.so",
    "lib/libsecnativefeature.so",
    "lib/libsecril-client.so",
    "lib/libsemnativecarrierfeature.so",
)

RIL_RC_FILES = (
    "etc/init/init.vendor.rilchip.rc",
    "etc/init/init.vendor.rilcommon.rc",
)

RIL_VINTF_FRAGMENTS = (
    "etc/vintf/manifest/vendor.samsung.hardware.radio_manifest_2_31.xml",
    "etc/vintf/manifest/vendor.samsung.hardware.sehradio_manifest_2_31.xml",
    "etc/vintf/manifest/vendor.samsung.hardware.radio.exclude.slsi.xml",
)

RIL_MANIFEST_STRIP_HALS = frozenset({
    "android.hardware.radio",
    "android.hardware.radio.config",
    "android.hardware.radio.deprecated",
    "vendor.samsung.hardware.radio",
    "vendor.samsung.hardware.radio.bridge",
    "vendor.samsung.hardware.radio.channel",
    "vendor.samsung_slsi.hardware.radio",
})

SIM_SLOTS_PROP_LINE = "ro.telephony.sim_slots.count       u:object_r:telephony_prop:s0"
SIM_SLOTS_COMMENTED_LINE = "# SEC_DUPLICATED_BY_S10_PORT : ro.telephony.sim_slots.count       u:object_r:telephony_prop:s0"

# Complete Face Unlock file set from sm-g970f-hwc2/tree/system (including transitive ELF deps).
FACE_BINARIES = (
    ("bin/faced", 0o755),
)

FACE_CONFIG_FILES = (
    "etc/init/faced.rc",
    "etc/permissions/biofaceservice.xml",
)

FACE_DATA_FILES = (
    "saiv/face/fr/MobileFace.bin",
    "saiv/face/fr/MobileFace.param",
    "saiv/face/cluster_pb/model_gcn_128_1_10n.tflite",
    "saiv/facerestoration/settings.json",
)

FACE_LIB64_FILES = (
    "lib64/hw/face.default.so",
    "lib64/libFaceService.so",
    "lib64/libsecfr_engine.so",
    "lib64/libsecfr_model.so",
    "lib64/libteecl.so",
    "lib64/libHpr_RecFace_dl_v1.0.camera.samsung.so",
    "lib64/libsaiv_HprFace_api.camera.samsung.so",
    "lib64/libHpr_TaskFaceClustering_hierarchical_v1.0.camera.samsung.so",
    "lib64/libtensorflowlite_inference_api.camera.samsung.so",
    "lib64/libtensorflowLite.camera.samsung.so",
)

FACE_LIB32_FILES = (
    "lib/hw/face.default.so",
    "lib/libFaceService.so",
    "lib/libsecfr_engine.so",
    "lib/libsecfr_model.so",
    "lib/libteecl.so",
    "lib/libsavscmn.so",
    "lib/libexif.so",
    "lib/libHpr_RecFace_dl_v1.0.camera.samsung.so",
    "lib/libsaiv_HprFace_api.camera.samsung.so",
    "lib/libHpr_TaskFaceClustering_hierarchical_v1.0.camera.samsung.so",
    "lib/libtensorflowlite_inference_api.camera.samsung.so",
    "lib/libtensorflowLite.camera.samsung.so",
)

FACE_MAPPING_STANZAS = (
    ("faced_31_0", "faced"),
    ("faced_exec_31_0", "faced_exec"),
    ("faced_service_31_0", "faced_service"),
)

# S26-only / NPU-only / 3B-LLM floating_feature overrides safe on Exynos 9820.
# Camera (SEC_FLOATING_FEATURE_CAMERA_*) and non-NPU Video (SEC_FLOATING_FEATURE_VIDEO_*) keys are untouched.
FLOATING_FEATURE_AI_UPDATES = {
    "SEC_FLOATING_FEATURE_GENAI_CONFIG_FOUNDATION_MODEL": None,
    "SEC_FLOATING_FEATURE_GENAI_CONFIG_LLM_VERSION": None,
    "SEC_FLOATING_FEATURE_GENAI_SUPPORT_OFFLINE_LANGUAGEMODEL": "FALSE",
    "SEC_FLOATING_FEATURE_GENAI_SUPPORT_C2PA": "FALSE",
    "SEC_FLOATING_FEATURE_GENAI_SUPPORT_TIME_WEATHER_WALLPAPER": None,
    "SEC_FLOATING_FEATURE_COMMON_CONFIG_AI_VERSION": "20261",
    "SEC_FLOATING_FEATURE_COMMON_SUPPORT_AI_AGENT": "FALSE",
    "SEC_FLOATING_FEATURE_ACCESSIBILITY_SUPPORT_AI_CORE_IMAGE_DESCRIPTION": "FALSE",
    "SEC_FLOATING_FEATURE_GALLERY_CONFIG_BEST_FACE_MODE": None,
    "SEC_FLOATING_FEATURE_GALLERY_CONFIG_PET_CLUSTER_VERSION": None,
    "SEC_FLOATING_FEATURE_GALLERY_CONFIG_PBE": None,
    "SEC_FLOATING_FEATURE_GALLERY_SUPPORT_LOG_CORRECT_COLOR": "FALSE",
    "SEC_FLOATING_FEATURE_MMFW_CONFIG_MEDIA_CONTEXT_ANALYZER_CORE": None,
    "SEC_FLOATING_FEATURE_MMFW_SUPPORT_AI_UPSCALER": "TRUE",
    "SEC_FLOATING_FEATURE_SAIV_CONFIG_ARDOODLE_LIB": None,
    "SEC_FLOATING_FEATURE_SAIV_SUPPORT_3DPHOTO": "FALSE",
    "SEC_FLOATING_FEATURE_SAIV_CONFIG_MIDAS": "UPSCALE,LOWLIGHT,HDR,DEBLUR",
    "SEC_FLOATING_FEATURE_VIDEO_CONFIG_VIDEO_CLIPPING_MODE": None,
    "SEC_FLOATING_FEATURE_GRAPHICS_CONFIG_GAME_DEFAULT_FRAMERATE": "60",
    "SEC_FLOATING_FEATURE_FRAMEWORK_CONFIG_FRAME_SPLIT_COUNT": "0",
    "SEC_FLOATING_FEATURE_GRAPHICS_SUPPORT_DPU_READBACK": None,
}

OFFICIAL_SMARTCAPTURE_REL = "out/inputs/samsung-apps-official-v1/com.samsung.android.app.smartcapture.apk"
OFFICIAL_SMARTCAPTURE_SHA256 = "144ff1ed18dd814c78ba867ded1d4ca08c6136e73755d2989f3ebdb5d25e3704"
OFFICIAL_SMARTCAPTURE_VERSION = "6.2.45.2"

LOCAL_PHOTOEDITOR_FEATURE_DIRS = {
    "SEC_FLOATING_FEATURE_GENAI_SUPPORT_OBJECT_ERASER": "etc/objectremoval",
    "SEC_FLOATING_FEATURE_GENAI_SUPPORT_SHADOW_ERASER": "etc/shadowremoval",
    "SEC_FLOATING_FEATURE_GENAI_SUPPORT_REFLECTION_ERASER": "etc/reflectionremoval",
    "SEC_FLOATING_FEATURE_GENAI_SUPPORT_SPOT_FIXER": "etc/inpainting",
    "SEC_FLOATING_FEATURE_GENAI_SUPPORT_SMART_LASSO": "etc/ailassomatting",
    "SEC_FLOATING_FEATURE_GENAI_SUPPORT_STYLE_TRANSFER": "etc/style_transfer",
}

SYSTEM_LIB_SENTINELS = {
    "libc.so", "libm.so", "libdl.so", "libandroidicu.so", "libc++.so",
}

OUTSIDE_SYSTEM_XDA_ITEMS = (
    ("Magisk 31.1", "root manager belongs in boot/recovery/user space, not /system", ("magisk",)),
    ("Iconify", "root/Xposed UI mod belongs outside /system", ("iconify",)),
    ("Android-Enhancer", "root tweak APK belongs outside /system", ("android-enhancer", "enhancer")),
    ("NowBarColor", "optional LSPosed/overlay mod; stock com.samsung.feature.nowbar.xml already present", ("nowbarcolor",)),
    ("LiveBridge", "optional user-installed mod belongs outside /system", ("livebridge",)),
    ("OneUI 8.5 Dark Icons", "optional icon pack APK belongs outside /system", ("darkicon", "dark_icon", "dark icons")),
    ("OPPOBigClockSansNoColon", "optional custom clock font APK belongs outside /system", ("oppobigclock", "bigclock")),
)


def _host_tool(checkout: Path, name: str) -> str:
    sdk_dir = checkout / "out/host-tools/android-sdk-36/build-tools/android-16"
    candidate = sdk_dir / name
    if candidate.is_file():
        return str(candidate)
    which = shutil.which(name)
    if which:
        return which
    raise FileNotFoundError(f"Required host tool not found: {name}")


def _secilc_tool(checkout: Path) -> str:
    for p in (Path("/opt/selinux-tools/secilc/secilc"), checkout / "out/host-tools/secilc"):
        if p.is_file():
            return str(p)
    which = shutil.which("secilc")
    if which:
        return which
    raise FileNotFoundError("secilc compiler not found")


def _selinux_context(path: Path) -> bytes | None:
    try:
        return os.getxattr(path, "security.selinux", follow_symlinks=False)
    except OSError:
        return None


def _copy_metadata(target: Path, mode: int, uid: int, gid: int, context: bytes | None) -> None:
    os.chmod(target, mode)
    try:
        os.chown(target, uid, gid, follow_symlinks=False)
    except PermissionError:
        pass
    if context is not None:
        try:
            os.setxattr(target, "security.selinux", context, follow_symlinks=False)
        except OSError:
            pass


def _reference_for_install(target: Path, fallback_reference: Path, is_vendor_exec: bool = False) -> tuple[int, int, bytes | None]:
    ref = target if target.exists() and not target.is_symlink() else fallback_reference
    st = ref.stat()
    uid, gid = st.st_uid, (2000 if is_vendor_exec else st.st_gid)
    return uid, gid, _selinux_context(ref)


def _ensure_labeled_parent_dirs(directory: Path, fallback_reference: Path) -> None:
    """Create parent directories and propagate uid/gid/security.selinux from labeled ancestors."""
    common_root = Path(os.path.commonpath([directory, fallback_reference]))
    unlabeled: list[Path] = []
    cur = directory
    ref_uid, ref_gid, ref_ctx = 0, 0, None

    while cur != cur.parent:
        if cur.exists() and not cur.is_symlink():
            ctx = _selinux_context(cur)
            if ctx is not None:
                st = cur.stat()
                ref_uid, ref_gid, ref_ctx = st.st_uid, st.st_gid, ctx
                break
        if cur == common_root or common_root in cur.parents:
            unlabeled.append(cur)
        elif cur != common_root:
            break
        cur = cur.parent

    if ref_ctx is None:
        for cand in (common_root.parent, fallback_reference.resolve().parent):
            if cand != Path("/") and cand.exists() and not cand.is_symlink():
                ctx = _selinux_context(cand)
                if ctx is not None:
                    st = cand.stat()
                    ref_uid, ref_gid, ref_ctx = st.st_uid, st.st_gid, ctx
                    break

    directory.mkdir(parents=True, exist_ok=True)
    if ref_ctx is None:
        return
    for d in reversed(unlabeled):
        if d.exists() and not d.is_symlink() and _selinux_context(d) is None:
            _copy_metadata(d, 0o755, ref_uid, ref_gid, ref_ctx)


def _install_bytes(target: Path, payload: bytes, mode: int, fallback_reference: Path, *, uid: int | None = None, gid: int | None = None, context: bytes | None = None) -> str:
    ref_uid, ref_gid, ref_ctx = _reference_for_install(target, fallback_reference)
    target_uid = ref_uid if uid is None else uid
    target_gid = ref_gid if gid is None else gid
    target_ctx = ref_ctx if context is None else context

    _ensure_labeled_parent_dirs(target.parent, fallback_reference)
    if target.is_symlink():
        target.unlink()
    if (
        target.exists()
        and not target.is_symlink()
        and target.is_file()
        and target.stat().st_nlink == 1
        and target.read_bytes() == payload
    ):
        _copy_metadata(target, mode, target_uid, target_gid, target_ctx)
        return hashlib.sha256(payload).hexdigest()

    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
        _copy_metadata(tmp_path, mode, target_uid, target_gid, target_ctx)
        os.replace(tmp_path, target)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    return hashlib.sha256(payload).hexdigest()


def _install_file(src: Path, dst: Path, mode: int, fallback_reference: Path, **meta_overrides) -> str:
    return _install_bytes(dst, src.read_bytes(), mode, fallback_reference, **meta_overrides)


def _validate_elf_bytes(payload: bytes, label: str = "elf") -> list[str]:
    if not payload.startswith(b"\x7fELF"):
        raise RuntimeError(f"Invalid ELF magic for {label}")
    with tempfile.NamedTemporaryFile(suffix=".so") as tmp:
        tmp.write(payload)
        tmp.flush()
        res = subprocess.run(["readelf", "-S", "-l", "-d", tmp.name], capture_output=True, text=True)
    if res.returncode != 0 or "Error:" in res.stderr or "Warning:" in res.stderr:
        raise RuntimeError(f"Corrupted ELF {label}: rc={res.returncode} stderr={res.stderr.strip()}")
    return [
        line.split("[", 1)[1].split("]", 1)[0]
        for line in res.stdout.splitlines()
        if "(NEEDED)" in line and "[" in line and "]" in line
    ]


def _validate_elf_file(path: Path) -> list[str]:
    return _validate_elf_bytes(path.read_bytes(), label=str(path))


def _read_clean_patch_elf(checkout: Path, patch_vendor: Path, rel: str) -> bytes:
    disk_path = patch_vendor / rel
    if not disk_path.is_file():
        raise FileNotFoundError(f"Missing Exynos 9820 vendor patch file: {disk_path}")
    disk_bytes = disk_path.read_bytes()
    try:
        _validate_elf_bytes(disk_bytes, label=rel)
        return disk_bytes
    except RuntimeError:
        repo_rel = f"platform/exynos9820/patches/vendor/vendor/{rel}"
        git_res = subprocess.run(
            ["git", "-C", str(checkout), "show", f"HEAD:{repo_rel}"],
            capture_output=True,
        )
        if git_res.returncode != 0:
            raise RuntimeError(f"Working-tree ELF {rel} is corrupt and git fallback failed")
        _validate_elf_bytes(git_res.stdout, label=f"HEAD:{repo_rel}")
        return git_res.stdout


def _check_elf_deps_in_dirs(elf_path: Path, search_dirs: tuple[Path, ...]) -> list[str]:
    needed = _validate_elf_file(elf_path)
    missing = []
    for dep in needed:
        if dep in SYSTEM_LIB_SENTINELS:
            continue
        if not any((d / dep).is_file() for d in search_dirs):
            missing.append(dep)
    return missing


def _verify_apk(checkout: Path, apk_path: Path, *, expected_signer: str = PLATFORM_SIGNER_SHA256) -> dict:
    aapt2 = _host_tool(checkout, "aapt2")
    apksigner = _host_tool(checkout, "apksigner")
    zipalign = _host_tool(checkout, "zipalign")

    za = subprocess.run([zipalign, "-c", "4", str(apk_path)], capture_output=True, text=True)
    if za.returncode != 0:
        raise RuntimeError(f"APK is not 4-byte zipaligned: {apk_path}")

    certs = subprocess.run(
        [apksigner, "-JXmx256M", "-JXX:ActiveProcessorCount=1", "verify", "--print-certs", str(apk_path)],
        capture_output=True,
        text=True,
    )
    if certs.returncode != 0 or expected_signer not in certs.stdout:
        raise RuntimeError(f"APK signer mismatch for {apk_path}: {certs.stderr.strip() or certs.stdout.strip()}")

    badging = subprocess.check_output([aapt2, "dump", "badging", str(apk_path)], text=True, errors="replace")
    pkg_match = re.search(r"package:\s+name='([^']+)'\s+versionCode='([^']+)'\s+versionName='([^']+)'", badging)
    if not pkg_match:
        raise RuntimeError(f"Could not parse package badging for {apk_path}")
    uses_perms = sorted(set(re.findall(r"uses-permission:\s+name='([^']+)'", badging)))
    return {
        "package": pkg_match.group(1),
        "version_code": pkg_match.group(2),
        "version_name": pkg_match.group(3),
        "uses_permissions": uses_perms,
    }


def _reconcile_vintf_manifest(manifest_path: Path) -> str:
    tree = ET.parse(manifest_path)
    root = tree.getroot()
    removed = 0
    for hal in list(root.findall("hal")):
        if hal.findtext("name", "") in RIL_MANIFEST_STRIP_HALS:
            root.remove(hal)
            removed += 1
    ET.indent(tree, space="    ")
    payload = ET.tostring(root, encoding="utf-8", xml_declaration=True) + b"\n"
    _install_bytes(manifest_path, payload, 0o644, manifest_path)
    return hashlib.sha256(payload).hexdigest()


def _reconcile_ril_sim_slots_property_context(system: Path) -> bool:
    ctx_path = system / "system_ext/etc/selinux/system_ext_property_contexts"
    text = ctx_path.read_text()
    if SIM_SLOTS_COMMENTED_LINE in text:
        return False
    if SIM_SLOTS_PROP_LINE not in text:
        raise RuntimeError("Unexpected system_ext_property_contexts: missing ro.telephony.sim_slots.count")
    updated = text.replace(SIM_SLOTS_PROP_LINE, SIM_SLOTS_COMMENTED_LINE, 1)
    _install_bytes(ctx_path, updated.encode(), 0o644, ctx_path)
    return True


def _reconcile_vendor_radio_props(system: Path, vendor: Path) -> dict[str, str]:
    """Ensure idempotent dual-SIM/radio stability props atomically without failing on duplicated stock keys."""
    def ensure_props(prop_file: Path, desired: tuple[tuple[str, str], ...]) -> None:
        current_map = properties(prop_file)
        if all(current_map.get(k) == [v] for k, v in desired):
            return
        lines = prop_file.read_text().splitlines()
        for key, value in desired:
            seen = [
                not ln.lstrip().startswith("#") and "=" in ln and ln.split("=", 1)[0].strip() == key
                for ln in lines
            ]
            if any(seen):
                replaced = False
                new_lines = []
                for ln, is_match in zip(lines, seen):
                    if is_match:
                        if not replaced:
                            new_lines.append(f"{key}={value}")
                            replaced = True
                        continue
                    new_lines.append(ln)
                lines = new_lines
            else:
                lines.append(f"{key}={value}")
        mode = stat.S_IMODE(prop_file.stat().st_mode)
        _install_bytes(prop_file, ("\n".join(lines) + "\n").encode(), mode, prop_file)

    vendor_prop = vendor / "build.prop"
    ensure_props(vendor_prop, (
        ("vendor.sec.rild.libpath", "/vendor/lib64/libsec-ril.so"),
        ("ro.vendor.sec.radio.def_network", "9"),
        ("ro.radio.noril", "no"),
        ("ro.telephony.default_cdma_sub", "0"),
        ("ro.vendor.radio.first_api_level", "28"),
    ))

    # Match G970/Exynos9820 iWLAN legacy operation mode if system/build.prop lacks it.
    sys_prop = system / "build.prop"
    if sys_prop.is_file():
        ensure_props(sys_prop, (("ro.telephony.iwlan_operation_mode", "legacy"),))
    return {
        "vendor_build_prop_sha256": digest(vendor_prop),
        "system_build_prop_sha256": digest(sys_prop),
    }


def apply_ril_update(checkout: Path, system: Path, vendor: Path) -> dict:
    """Apply validated Exynos 9820 RIL update, dual-SIM rc, VINTF fragments, and property context fix."""
    patch_vendor = checkout / "platform/exynos9820/patches/vendor/vendor"
    ref_lib64 = vendor / "lib64/libril_sem.so"
    ref_lib32 = vendor / "lib/libsec_semRil.so"
    ref_bin = vendor / "bin/hw/rild"
    ref_rc = vendor / "etc/init/init.vendor.rilcommon.rc"
    ref_vintf = vendor / "etc/vintf/manifest/android.hardware.wifi@1.0-service.xml"
    if not ref_vintf.is_file():
        ref_vintf = vendor / "etc/vintf/manifest.xml"

    installed = {}
    recovered_corrupt_sources = []
    for rel, mode, vendor_exec in RIL_BINARIES:
        src = patch_vendor / rel
        raw = src.read_bytes()
        clean = _read_clean_patch_elf(checkout, patch_vendor, rel)
        if clean != raw:
            recovered_corrupt_sources.append(rel)
        target = vendor / rel
        ref = target if target.exists() else ref_bin
        st = ref.stat()
        installed[f"vendor/{rel}"] = _install_bytes(
            target, clean, mode, ref, uid=st.st_uid, gid=2000 if vendor_exec else st.st_gid,
            context=_selinux_context(ref),
        )

    for group, ref in ((RIL_LIB64_FILES, ref_lib64), (RIL_LIB32_FILES, ref_lib32)):
        for rel in group:
            src = patch_vendor / rel
            raw = src.read_bytes()
            clean = _read_clean_patch_elf(checkout, patch_vendor, rel)
            if clean != raw:
                recovered_corrupt_sources.append(rel)
            installed[f"vendor/{rel}"] = _install_bytes(vendor / rel, clean, 0o644, ref)

    for rel in RIL_RC_FILES:
        installed[f"vendor/{rel}"] = _install_file(patch_vendor / rel, vendor / rel, 0o644, ref_rc)

    for rel in RIL_VINTF_FRAGMENTS:
        installed[f"vendor/{rel}"] = _install_file(patch_vendor / rel, vendor / rel, 0o644, ref_vintf)

    mtu_src = patch_vendor / "etc/mtu-conf.xml"
    if mtu_src.is_file():
        installed["vendor/etc/mtu-conf.xml"] = _install_file(
            mtu_src, vendor / "etc/mtu-conf.xml", 0o644, vendor / "etc/mtu-conf.xml"
        )

    manifest_sha = _reconcile_vintf_manifest(vendor / "etc/vintf/manifest.xml")
    sim_prop_fixed = _reconcile_ril_sim_slots_property_context(system)
    prop_hashes = _reconcile_vendor_radio_props(system, vendor)

    # Verify transitive ELF dependencies for rild, libril_sem.so, and libsec-ril.so.
    search64 = (vendor / "lib64", system / "lib64", system / "system_ext/lib64")
    search32 = (vendor / "lib", system / "lib", system / "system_ext/lib")
    for rel in ("bin/hw/rild", *RIL_LIB64_FILES):
        missing = _check_elf_deps_in_dirs(vendor / rel, search64)
        if missing:
            raise RuntimeError(f"Unresolved 64-bit RIL ELF deps for {rel}: {missing}")
    for rel in RIL_LIB32_FILES:
        missing = _check_elf_deps_in_dirs(vendor / rel, search32)
        if missing:
            raise RuntimeError(f"Unresolved 32-bit RIL ELF deps for {rel}: {missing}")

    return {
        "installed_count": len(installed),
        "recovered_corrupt_sources": recovered_corrupt_sources,
        "vintf_manifest_sha256": manifest_sha,
        "sim_slots_property_context_reconciled": sim_prop_fixed,
        "radio_hidl_version": "1.6",
        "radio_config_version": "1.3",
        "single_multislot_rild": True,
        **prop_hashes,
    }


def _sepolicy_inputs(system: Path, vendor: Path) -> list[Path]:
    vendor_selinux = vendor / "etc/selinux"
    inputs = [
        system / "etc/selinux/plat_sepolicy.cil",
        system / "etc/selinux/mapping/31.0.cil",
    ]
    compat_plat = system / "etc/selinux/mapping/31.0.compat.cil"
    if compat_plat.is_file():
        inputs.append(compat_plat)
    for part in ("system_ext", "product"):
        part_cil = system / part / f"etc/selinux/{part}_sepolicy.cil"
        part_map = system / part / "etc/selinux/mapping/31.0.cil"
        part_compat = system / part / "etc/selinux/mapping/31.0.compat.cil"
        if part_cil.is_file():
            inputs.append(part_cil)
        if part_map.is_file():
            inputs.append(part_map)
        if part_compat.is_file():
            inputs.append(part_compat)
    inputs.extend([
        vendor_selinux / "plat_pub_versioned.cil",
        vendor_selinux / "vendor_sepolicy.cil",
    ])
    return inputs


def _strict_neverallow_blocks(secilc: str, inputs: list[Path]) -> set[str]:
    with tempfile.NamedTemporaryFile(suffix=".bin") as strict_out:
        strict_cmd = [secilc, "-m", "-M", "true", "-G", "-c", "31", "-f", "/dev/null", "-o", strict_out.name]
        strict_cmd.extend(str(p) for p in inputs)
        strict_res = subprocess.run(strict_cmd, capture_output=True, text=True)
    if strict_res.returncode == 0:
        return set()
    return {
        block.strip()
        for block in strict_res.stderr.split("\n\n")
        if "neverallow" in block
    }


def _compile_and_verify_sepolicy(checkout: Path, system: Path, vendor: Path, *, baseline_neverallows: set[str] | None = None) -> dict:
    secilc = _secilc_tool(checkout)
    vendor_selinux = vendor / "etc/selinux"
    inputs = _sepolicy_inputs(system, vendor)

    out_path = vendor_selinux / "precompiled_sepolicy"
    ref_cil = vendor_selinux / "vendor_sepolicy.cil"
    with tempfile.TemporaryDirectory(prefix="s10-sepolicy-") as td:
        compiled = Path(td) / "policy"
        cmd = [secilc, "-m", "-M", "true", "-G", "-c", "31", "-f", "/dev/null", "-N", "-o", str(compiled)]
        cmd.extend(str(p) for p in inputs)
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(f"secilc -N failed: {res.stderr.strip()}")
        _install_bytes(out_path, compiled.read_bytes(), 0o644, ref_cil, uid=0, gid=0, context=_selinux_context(ref_cil))

    # Keep precompiled SHA-256 sidecars in sync so init accepts the precompiled binary directly.
    for part, rel in (
        ("plat", "etc/selinux/plat_sepolicy_and_mapping.sha256"),
        ("system_ext", "system_ext/etc/selinux/system_ext_sepolicy_and_mapping.sha256"),
        ("product", "product/etc/selinux/product_sepolicy_and_mapping.sha256"),
    ):
        src = system / rel
        if src.is_file():
            dst = vendor_selinux / f"precompiled_sepolicy.{part}_sepolicy_and_mapping.sha256"
            _install_bytes(dst, src.read_bytes(), 0o644, dst if dst.exists() else ref_cil)

    strict_new_count = 0
    if baseline_neverallows is not None:
        after_neverallows = _strict_neverallow_blocks(secilc, inputs)
        new_neverallows = after_neverallows - baseline_neverallows
        if new_neverallows or any("faced" in b for b in after_neverallows):
            faced_blocks = {b for b in after_neverallows if "faced" in b}
            raise RuntimeError(f"SELinux neverallow regression detected: {sorted(new_neverallows or faced_blocks)}")
        strict_new_count = len(new_neverallows)

    return {
        "precompiled_sepolicy_sha256": digest(out_path),
        "secilc_n_rc": res.returncode,
        "strict_new_neverallow_count": strict_new_count,
    }


def _reconcile_faced_selinux_mapping(checkout: Path, system: Path, vendor: Path) -> dict:
    directory = system / "system_ext/etc/selinux"
    policy = directory / "system_ext_sepolicy.cil"
    mapping = directory / "mapping/31.0.cil"
    checksum = directory / "system_ext_sepolicy_and_mapping.sha256"

    policy_text = policy.read_text()
    plat_pub_text = (vendor / "etc/selinux/plat_pub_versioned.cil").read_text()
    vendor_cil_text = (vendor / "etc/selinux/vendor_sepolicy.cil").read_text()
    if "(type faced)\n" not in policy_text or "(type faced_exec)\n" not in policy_text or "(type faced_service)\n" not in policy_text:
        raise RuntimeError("Unexpected system_ext_sepolicy.cil: missing faced types")
    for attr, _ in FACE_MAPPING_STANZAS:
        if f"(typeattribute {attr})\n" not in plat_pub_text:
            raise RuntimeError(f"Unexpected plat_pub_versioned.cil: missing {attr}")
    if "(allow faced_31_0 " not in vendor_cil_text:
        raise RuntimeError("Unexpected vendor_sepolicy.cil: missing faced_31_0 rules")

    current_map = mapping.read_text() if mapping.exists() else ""
    added = []
    new_map = current_map
    if new_map and not new_map.endswith("\n"):
        new_map += "\n"
    for attr, typ in FACE_MAPPING_STANZAS:
        stanza = f"(expandtypeattribute ({attr}) true)\n(typeattributeset {attr} ({typ}))\n"
        if f"(typeattributeset {attr} ({typ}))" not in new_map:
            new_map += stanza
            added.append(attr)

    baseline_neverallows = (
        _strict_neverallow_blocks(_secilc_tool(checkout), _sepolicy_inputs(system, vendor))
        if added
        else None
    )

    map_bytes = new_map.encode()
    replace_file(mapping, map_bytes, policy)
    checksum_data = hashlib.sha256(policy.read_bytes() + map_bytes).hexdigest().encode() + b"\n"
    replace_file(checksum, checksum_data, checksum)

    compile_info = _compile_and_verify_sepolicy(checkout, system, vendor, baseline_neverallows=baseline_neverallows)
    return {
        "added_attributes": added,
        "mapping_sha256": digest(mapping),
        "checksum_sha256": digest(checksum),
        **compile_info,
    }


def restore_face_unlock_stack(checkout: Path, g970_system: Path, system: Path, vendor: Path) -> dict:
    """Restore SM-G970F HWC2 Face Unlock daemon/libs/models/APK and reconnect faced SELinux mapping."""
    ref_bin = system / "bin/cameraserver"
    if not ref_bin.is_file():
        ref_bin = system / "bin/sh"
    ref_lib64 = system / "lib64/liblog.so"
    ref_lib32 = system / "lib/liblog.so"
    ref_rc = system / "etc/init/cameraserver.rc"
    ref_perm = system / "etc/permissions/android.hardware.biometrics.face.xml"
    ref_apk = system / "priv-app/BiometricSetting/BiometricSetting.apk"
    ref_data = system / "etc/floating_feature.xml"

    ta_path = vendor / "tee" / FACE_TA_UUID
    if not ta_path.is_file():
        raise FileNotFoundError(f"Missing Exynos 9820 Face TEE trusted app: {ta_path}")

    # A later stage adapts and platform-signs this APK. A second orchestrator run
    # must not restore the original APK/XML over an already verified adaptation.
    import s10_face_unlock

    bio_rel = s10_face_unlock.APK_REL
    bio_src = g970_system / bio_rel
    bio_dst = system / bio_rel
    adapted = False
    if bio_dst.is_file() and not bio_dst.is_symlink():
        metadata = s10_face_unlock._metadata(bio_dst)
        if metadata is not None:
            if metadata.get("module") != "s10_face_unlock" or metadata.get("stock_apk_sha256") != digest(bio_src):
                raise ValueError("Unexpected adapted BioFaceService provenance")
            s10_face_unlock.verify_apk(checkout, bio_dst)
            adapted = True

    # Preserve only a complete, byte-verified current native adaptation. Older
    # or incomplete runtimes must still go through stock restoration and repair.
    native_payloads = {}
    if adapted:
        expected = s10_face_unlock.native.build(g970_system)
        if all((system / rel).is_file() and not (system / rel).is_symlink()
               and (system / rel).read_bytes() == payload for rel, payload in expected.items()):
            native_payloads = expected

    installed = {}
    for rel, mode in FACE_BINARIES:
        installed[rel] = _install_bytes(
            system / rel,
            native_payloads.get(rel, (g970_system / rel).read_bytes()),
            mode,
            ref_bin,
            uid=0,
            gid=2000,
            context=b"u:object_r:faced_exec:s0\x00",
        )
    for rel in FACE_CONFIG_FILES:
        if adapted and rel == "etc/permissions/biofaceservice.xml":
            installed[rel] = digest(system / rel)
            continue
        ref = ref_rc if rel.endswith(".rc") else ref_perm
        installed[rel] = _install_file(g970_system / rel, system / rel, 0o644, ref)
    for rel in FACE_DATA_FILES:
        installed[rel] = _install_file(g970_system / rel, system / rel, 0o644, ref_data)
    for rel in FACE_LIB64_FILES:
        _validate_elf_file(g970_system / rel)
        installed[rel] = _install_bytes(system / rel, native_payloads.get(rel, (g970_system / rel).read_bytes()), 0o644, ref_lib64)
    for rel in FACE_LIB32_FILES:
        _validate_elf_file(g970_system / rel)
        installed[rel] = _install_file(g970_system / rel, system / rel, 0o644, ref_lib32)

    apk_info = _verify_apk(checkout, bio_src)
    installed[bio_rel] = digest(bio_dst) if adapted else _install_file(bio_src, bio_dst, 0o644, ref_apk)

    # Verify transitive ELF dependencies of restored 64-bit & 32-bit face binaries against system+vendor.
    search64 = (system / "lib64", system / "system_ext/lib64", vendor / "lib64")
    search32 = (system / "lib", system / "system_ext/lib", vendor / "lib")
    for rel in ("bin/faced", *FACE_LIB64_FILES):
        missing = _check_elf_deps_in_dirs(system / rel, search64)
        if missing:
            raise RuntimeError(f"Unresolved 64-bit Face ELF deps for {rel}: {missing}")
    for rel in FACE_LIB32_FILES:
        missing = _check_elf_deps_in_dirs(system / rel, search32)
        if missing:
            raise RuntimeError(f"Unresolved 32-bit Face ELF deps for {rel}: {missing}")

    # Verify biofaceservice.xml covers all privileged permissions needed by BioFaceService.apk.
    bio_xml = (system / "etc/permissions/biofaceservice.xml").read_text()
    granted_bio_perms = set(re.findall(r'<permission\s+name="([^"]+)"', bio_xml))
    expected_priv_bio = {p for p in apk_info["uses_permissions"] if p != "android.permission.CAMERA"}
    if not expected_priv_bio.issubset(granted_bio_perms):
        raise RuntimeError(f"biofaceservice.xml missing permissions: {sorted(expected_priv_bio - granted_bio_perms)}")

    # Verify services.jar legacy bridge status cleanly for diagnostics/coordination.
    services_jar = system / "framework/services.jar"
    has_ifacedaemon_bridge = False
    has_s10_face_hal_bridge = False
    if services_jar.is_file():
        owners = set().union(*s10_face_unlock._dex_entries(services_jar).values())
        has_ifacedaemon_bridge = "Lcom/samsung/android/bio/face/IFaceDaemon;" in owners
        has_s10_face_hal_bridge = s10_face_unlock.HAL in owners

    sepolicy_info = _reconcile_faced_selinux_mapping(checkout, system, vendor)
    return {
        "installed_count": len(installed),
        "bioface_version": apk_info["version_name"],
        "face_ta_present": True,
        "adapted_apk_preserved": adapted,
        "adapted_native_preserved": bool(native_payloads),
        "services_jar_has_ifacedaemon_bridge": has_ifacedaemon_bridge,
        "services_jar_has_s10_face_hal_bridge": has_s10_face_hal_bridge,
        "requires_services_jar_face_bridge": not (has_ifacedaemon_bridge or has_s10_face_hal_bridge),
        **sepolicy_info,
    }


def _select_gamehome_apk(g970_system: Path, r34_apk_dir: Path | None) -> tuple[Path, str, bool]:
    """Select SDK 37 GameHome (Gaming Hub) if available and platform-signed, else fallback to G970."""
    if r34_apk_dir is not None:
        r34_gh = r34_apk_dir / "com.samsung.android.game.gamehome.apk"
        if r34_gh.is_file():
            return r34_gh, "app/GameHome/GameHome.apk", False
    return g970_system / "priv-app/GameHome/GameHome.apk", "priv-app/GameHome/GameHome.apk", True


def _select_smartcapture_apk(checkout: Path, g970_system: Path) -> tuple[Path, bool]:
    """Select pinned Samsung-signed One UI 9 SmartCapture 6.2.45.2 if present, else G970 fallback."""
    official = checkout / OFFICIAL_SMARTCAPTURE_REL
    if official.is_file():
        actual_sha = digest(official)
        if actual_sha != OFFICIAL_SMARTCAPTURE_SHA256:
            raise RuntimeError(
                f"Pinned SmartCapture SHA-256 mismatch for {official}: {actual_sha} != {OFFICIAL_SMARTCAPTURE_SHA256}"
            )
        return official, True
    return g970_system / "app/SmartCapture/SmartCapture.apk", False


def _merge_privapp_permissions(dst_xml: Path, src_xml: Path) -> None:
    """Ensure dst_xml includes all privapp <permission> entries from src_xml while keeping existing entries."""
    dst_tree = ET.parse(dst_xml)
    src_tree = ET.parse(src_xml)
    dst_priv = dst_tree.find("privapp-permissions")
    src_priv = src_tree.find("privapp-permissions")
    if dst_priv is None or src_priv is None:
        raise RuntimeError(f"Malformed privapp-permissions XML: {dst_xml} / {src_xml}")

    existing = {el.attrib.get("name", "") for el in dst_priv.findall("permission")}
    added = False
    for el in src_priv.findall("permission"):
        perm = el.attrib.get("name", "")
        if perm and perm not in existing:
            ET.SubElement(dst_priv, "permission", {"name": perm})
            existing.add(perm)
            added = True
    if added:
        ET.indent(dst_tree, space="    ")
        payload = ET.tostring(dst_tree.getroot(), encoding="utf-8", xml_declaration=True) + b"\n"
        _install_bytes(dst_xml, payload, 0o644, dst_xml)


def install_s10_apps(
    checkout: Path,
    g970_system: Path,
    system: Path,
    *,
    firmware_apps_dir: Path | None = None,
    r34_apk_dir: Path | None = None,
) -> dict:
    """Install and verify Game Booster (#11), SmartCapture (#15), Digital Wellbeing (#18), PhotoEditor (#13), and Routines (#9)."""
    ref_priv = system / "priv-app/SamsungGallery/SamsungGallery.apk"
    if not ref_priv.is_file():
        ref_priv = system / "priv-app/SecSettings/SecSettings.apk"
    ref_app = system / "app/GoodLock/GoodLock.apk"
    if not ref_app.is_file():
        ref_app = ref_priv
    ref_perm = system / "etc/permissions/platform.xml"

    routines_src = g970_system / "priv-app/Routines/Routines.apk"
    if firmware_apps_dir is not None and (firmware_apps_dir / "priv-app/Routines/Routines.apk").is_file():
        routines_src = firmware_apps_dir / "priv-app/Routines/Routines.apk"

    gh_src, gh_rel, gh_needs_priv_xml = _select_gamehome_apk(g970_system, r34_apk_dir)
    gh_dir = (system / gh_rel).parent
    sc_src, sc_is_official = _select_smartcapture_apk(checkout, g970_system)

    apps = (
        ("gos", g970_system / "priv-app/GameOptimizingService/GameOptimizingService.apk", "priv-app/GameOptimizingService/GameOptimizingService.apk", ref_priv),
        ("gametools", g970_system / "priv-app/GameTools_Dream/GameTools_Dream.apk", "priv-app/GameTools_Dream/GameTools_Dream.apk", ref_priv),
        ("gamehome", gh_src, gh_rel, ref_priv if gh_rel.startswith("priv-app/") else ref_app),
        ("smartcapture", sc_src, "app/SmartCapture/SmartCapture.apk", ref_app),
        ("digital_wellbeing", g970_system / "priv-app/DigitalWellbeing/DigitalWellbeing.apk", "priv-app/DigitalWellbeing/DigitalWellbeing.apk", ref_priv),
        ("photoeditor", g970_system / "priv-app/PhotoEditor_Full/PhotoEditor_Full.apk", "priv-app/PhotoEditor_Full/PhotoEditor_Full.apk", ref_priv),
        ("routines", routines_src, "priv-app/Routines/Routines.apk", ref_priv),
    )

    results = {}
    for key, src, dst_rel, ref in apps:
        if not src.is_file():
            raise FileNotFoundError(f"Missing target APK for {key}: {src}")
        dst = system / dst_rel
        sha = _install_file(src, dst, 0o644, ref)
        meta = _verify_apk(checkout, dst)
        if key == "gamehome" and meta["package"] != "com.samsung.android.game.gamehome":
            raise RuntimeError(f"Unexpected GameHome package: {meta['package']}")
        if key == "smartcapture":
            if meta["package"] != "com.samsung.android.app.smartcapture":
                raise RuntimeError(f"Unexpected SmartCapture package: {meta['package']}")
            if sc_is_official and (
                sha != OFFICIAL_SMARTCAPTURE_SHA256 or meta["version_name"] != OFFICIAL_SMARTCAPTURE_VERSION
            ):
                raise RuntimeError(
                    f"Unexpected official SmartCapture version/hash: {meta['version_name']} ({sha})"
                )
        results[key] = {
            "target": dst_rel,
            "package": meta["package"],
            "version_name": meta["version_name"],
            "sha256": sha,
        }
        if key == "smartcapture":
            results[key]["source"] = "official_sdk37" if sc_is_official else "g970_fallback"

    # If fallback G970 GameHome is placed in priv-app/, ensure privapp-permissions XML accompanies it;
    # if One UI 9 SDK 37 GameHome is placed in app/, existing signature-permissions-com.samsung.android.game.gamehome.xml covers it.
    if gh_needs_priv_xml:
        gh_perm_src = g970_system / "etc/permissions/privapp-permissions-com.samsung.android.game.gamehome.xml"
        _install_file(gh_perm_src, system / "etc/permissions" / gh_perm_src.name, 0o644, ref_perm)
    else:
        sig_xml = system / "etc/permissions/signature-permissions-com.samsung.android.game.gamehome.xml"
        if not sig_xml.is_file():
            raise FileNotFoundError(f"Missing expected GameHome signature permissions XML: {sig_xml}")

    csc_init = "etc/init/s10-csc-sales-code.rc"
    csc_sha256 = _install_file(
        checkout / "scripts/android/init/s10-csc-sales-code.rc", system / csc_init, 0o644, ref_app,
    )

    required_xmls = (
        "etc/permissions/privapp-permissions-com.samsung.android.game.gos.xml",
        "etc/permissions/privapp-permissions-com.samsung.android.game.gametools.xml",
        "etc/permissions/privapp-permissions-com.samsung.android.forest.xml",
        "etc/permissions/privapp-permissions-com.sec.android.mimage.photoretouching.xml",
        "etc/permissions/privapp-permissions-com.samsung.android.app.routines.xml",
        "etc/default-permissions/default-permissions-com.samsung.android.app.smartcapture.xml",
    )
    missing_xmls = [rel for rel in required_xmls if not (system / rel).is_file()]
    if missing_xmls:
        raise RuntimeError(f"Missing required permission/default XMLs: {missing_xmls}")

    # R37 trees may contain the same package under both GameHome and GamingHub.
    for rel in ("app/GameHome", "app/GamingHub", "priv-app/GameHome"):
        duplicate = system / rel
        if duplicate == gh_dir:
            continue
        if duplicate.is_symlink():
            duplicate.unlink()
        elif duplicate.is_dir():
            shutil.rmtree(duplicate)

    forest_rel = "etc/permissions/privapp-permissions-com.samsung.android.forest.xml"
    g970_forest = g970_system / forest_rel
    if g970_forest.is_file():
        _merge_privapp_permissions(system / forest_rel, g970_forest)

    niceshot_present = any("niceshot" in str(p).lower() for p in _iter_system_apk_paths(system))
    goodlock_apk = system / "app/GoodLock/GoodLock.apk"
    return {
        "apps": results,
        "csc_sales_code_init": {"target": csc_init, "sha256": csc_sha256},
        "goodlock_present": goodlock_apk.is_file(),
        "niceshot_present_in_system": niceshot_present,
        "niceshot_note": "Galaxy Store / Good Lock add-on absent from system inputs; SmartCapture handles core capture.",
        "goodlock_modules_note": "Standalone modules (QuickStar/LockStar/HomeUp/NavStar/MultiStar/ThemePark) install via Good Lock / Galaxy Store; GoodLock.apk and MultiStar services hooks are present.",
    }


def _iter_system_apk_paths(system: Path) -> list[Path]:
    """Return APK paths under system, following symlinked read-only package subdirs."""
    apks = []
    for root, _, files in os.walk(system, followlinks=True):
        for name in files:
            if name.endswith(".apk"):
                apks.append(Path(root) / name)
    return apks


def cleanup_floating_feature_ai_and_game(system: Path) -> dict:
    """Disable S26-only 3B LLM / NPU AI flags while preserving locally backed PhotoEditor & Game features."""
    ff_path = system / "etc/floating_feature.xml"
    text = ff_path.read_text()
    root = ET.fromstring(text)

    changed = {}
    for tag, value in FLOATING_FEATURE_AI_UPDATES.items():
        el = root.find(tag)
        if value is None:
            if el is not None:
                root.remove(el)
                changed[tag] = "<REMOVED>"
        else:
            if el is None:
                el = ET.SubElement(root, tag)
            if (el.text or "") != value:
                el.text = value
                changed[tag] = value

    # Preserve local PhotoEditor AI flags only when their TFLite model directories exist locally.
    local_photo_flags = {}
    for tag, model_rel in LOCAL_PHOTOEDITOR_FEATURE_DIRS.items():
        model_dir = system / model_rel
        has_models = model_dir.is_dir() and any(
            name.endswith(".tflite")
            for _, _, files in os.walk(model_dir, followlinks=True)
            for name in files
        )
        desired = "TRUE" if has_models else "FALSE"
        el = root.find(tag)
        if el is None:
            el = ET.SubElement(root, tag)
        el.text = desired
        local_photo_flags[tag] = desired

    ET.indent(root, space="    ")
    payload = ET.tostring(root, encoding="utf-8", xml_declaration=True) + b"\n"
    _install_bytes(ff_path, payload, 0o644, ff_path)
    return {
        "floating_feature_sha256": digest(ff_path),
        "updated_or_removed": changed,
        "local_photoeditor_ai_flags": local_photo_flags,
    }


def assess_xda_apks(system: Path) -> dict:
    """Verify #9 XDA APK & custom font curation (none bundled into /system)."""
    system_apks = [p.name.lower() for p in _iter_system_apk_paths(system)]
    report = {}
    for name, recommendation, tokens in OUTSIDE_SYSTEM_XDA_ITEMS:
        matched = [a for a in system_apks if any(t in a for t in tokens)]
        report[name] = {
            "present_in_system": bool(matched),
            "matched_files": matched,
            "recommendation": f"keep_outside_system: {recommendation}",
        }
        if matched:
            raise RuntimeError(f"Unexpected XDA/mod APK in system image for {name}: {matched}")
    return report


def assess_nexmon(vendor: Path, kernel_dir: Path | None = None) -> dict:
    """Assess BCM4375 bcmdhd_101_16 / 4.14.356 kernel Nexmon monitor & injection readiness (#19b)."""
    fw_dir = vendor / "firmware"
    mon_fw = fw_dir / "bcmdhd_mon.bin_b1"
    sta_fw = fw_dir / "bcmdhd_sta.bin_b1"

    kconfig = {}
    bcmdhd_makefile_has_wl_monitor = False
    wl_linux_mon_tx_is_eth_only = False
    if kernel_dir is not None and kernel_dir.is_dir():
        b1_cfg = kernel_dir / "arch/arm64/configs/beyond1lte.config"
        exynos_cfg = kernel_dir / "arch/arm64/configs/exynos9820_defconfig"
        bcmdhd_dir = kernel_dir / "drivers/net/wireless/broadcom/bcmdhd_101_16"
        if b1_cfg.is_file() and exynos_cfg.is_file():
            merged = b1_cfg.read_text() + "\n" + exynos_cfg.read_text()
            kconfig = {
                "CONFIG_BCMDHD_PCIE": "CONFIG_BCMDHD_PCIE=y" in merged,
                "CONFIG_BCM4375": "CONFIG_BCM4375=y" in merged,
                "CONFIG_CFG80211_WEXT_disabled": "# CONFIG_CFG80211_WEXT is not set" in merged,
                "CONFIG_MAC80211_disabled": "# CONFIG_MAC80211 is not set" in merged,
            }
        mk = bcmdhd_dir / "Makefile"
        if mk.is_file():
            bcmdhd_makefile_has_wl_monitor = "-DWL_MONITOR" in mk.read_text()
        mon_c = bcmdhd_dir / "wl_linux_mon.c"
        if mon_c.is_file():
            mon_src = mon_c.read_text()
            wl_linux_mon_tx_is_eth_only = (
                "dhd_mon_if_subif_start_xmit" in mon_src
                and "alloc_etherdev" in mon_src
            )

    return {
        "chipset": "BCM4375",
        "driver": "bcmdhd_101_16",
        "vendor_mon_firmware_present": mon_fw.is_file(),
        "vendor_sta_firmware_present": sta_fw.is_file(),
        "kernel_flags": kconfig,
        "driver_has_wl_monitor_cflags": bcmdhd_makefile_has_wl_monitor,
        "wl_linux_mon_present": wl_linux_mon_tx_is_eth_only,
        "supported_out_of_box": False,
        "blockers": [
            "Stock kernel disables CONFIG_CFG80211_WEXT and CONFIG_MAC80211",
            "bcmdhd_101_16 wl_linux_mon.c TX handler converts Ethernet frames rather than arbitrary raw 802.11 injection",
            "Upstream Nexmon does not provide BCM4375 B1 PCIe msgbuf firmware monitor/injection patches",
        ],
        "recommendation": "Document as unsupported out-of-box without custom Nexmon BCM4375 PCIe firmware + bcmdhd_101_16 driver patches; keep stock bcmdhd Wi-Fi untouched.",
    }


def configure_s10_hw_and_apps(
    checkout: Path,
    system: Path,
    vendor: Path,
    *,
    g970_system: Path | None = None,
    firmware_apps_dir: Path | None = None,
    r34_apk_dir: Path | None = None,
    kernel_dir: Path | None = Path("/opt/s10-kernel-ksun"),
) -> dict:
    """Apply all hardware HAL, app integration, AI cleanup, and assessment steps on a staged S10 candidate."""
    if g970_system is None:
        g970_system = checkout / "out/inputs/sm-g970f-hwc2/tree/system"
    if firmware_apps_dir is None:
        cand_fw = checkout / "out/inputs/samsung-firmware-apps-v1"
        firmware_apps_dir = cand_fw if cand_fw.is_dir() else None
    if r34_apk_dir is None:
        cand_r34 = Path("/mnt/e/YuROM-r33-work/r34/apk")
        r34_apk_dir = cand_r34 if cand_r34.is_dir() else None
    if kernel_dir is not None and not kernel_dir.is_dir():
        kernel_dir = None

    ril_report = apply_ril_update(checkout, system, vendor)
    face_report = restore_face_unlock_stack(checkout, g970_system, system, vendor)
    apps_report = install_s10_apps(
        checkout, g970_system, system,
        firmware_apps_dir=firmware_apps_dir,
        r34_apk_dir=r34_apk_dir,
    )
    from s10_legacy_event_api import configure as configure_legacy_event_api
    legacy_event_api_changed = configure_legacy_event_api(checkout, system)
    ai_report = cleanup_floating_feature_ai_and_game(system)
    xda_report = assess_xda_apks(system)
    nexmon_report = assess_nexmon(vendor, kernel_dir=kernel_dir)

    return {
        "ril": ril_report,
        "face_unlock": face_report,
        "apps": apps_report,
        "legacy_event_api_changed": legacy_event_api_changed,
        "floating_feature_cleanup": ai_report,
        "xda_curation": xda_report,
        "nexmon": nexmon_report,
    }


def main() -> int:
    import argparse
    import json

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path, default=Path("/opt/oneui9-s10-port"))
    parser.add_argument("--system", type=Path, required=True)
    parser.add_argument("--vendor", type=Path, required=True)
    parser.add_argument("--g970-system", type=Path, default=None)
    parser.add_argument("--r34-apk-dir", type=Path, default=None)
    parser.add_argument("--kernel-dir", type=Path, default=Path("/opt/s10-kernel-ksun"))
    args = parser.parse_args()

    result = configure_s10_hw_and_apps(
        args.checkout, args.system, args.vendor,
        g970_system=args.g970_system,
        r34_apk_dir=args.r34_apk_dir,
        kernel_dir=args.kernel_dir,
    )
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
