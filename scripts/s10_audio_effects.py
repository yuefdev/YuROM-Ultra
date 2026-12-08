#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Enable S10 One UI 9 SoundAlive, Dolby Atmos, and ViPER4AndroidFX-RE audio effects."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import struct
import tempfile
import uuid as uuid_lib
import xml.etree.ElementTree as ET
import zipfile


SELINUX_SYSTEM = b"u:object_r:system_file:s0\0"
SELINUX_VENDOR_CONFIG = b"u:object_r:vendor_configs_file:s0\0"
SELINUX_VENDOR_FILE = b"u:object_r:vendor_file:s0\0"

ELF_MAGIC = b"\x7fELF"
EM_ARM = 40
EM_AARCH64 = 183
AELI_TAG = 0x41454C54  # "TLEA" little-endian effect_library_info_s tag
AELI_SYMBOL = "AELI"

OVERLAY_API_LEVELS = ("28", "29", "30", "31", "32", "33", "34")

TARGET_PROPS: dict[str, str] = {
    "ro.dolby.enabled": "true",
    "persist.vendor.dolby.enabled": "true",
    "persist.audio.dolby.enabled": "true",
    "ro.vendor.audio.dolby": "true",
    "ro.audio.ignore_effects": "false",
}

V4A_UUID = "90380da3-8536-4744-a6a3-5731970e640f"
V4A_EFFECT_NAME = "v4a_standard_re"
V4A_LIBRARY_NAME = "v4a_re"
V4A_PACKAGE = "com.wstxda.viper4android"
V4A_PRELOAD_SYSTEM_REL = Path("preload/Viper4AndroidFX-RE/com.wstxda.viper4android==/base.apk")
V4A_LIB_REL32 = Path("lib/soundfx/libv4a_re.so")
V4A_LIB_REL64 = Path("lib64/soundfx/libv4a_re.so")
V4A_SOURCE_SUBPATH32 = Path("unica/mods/v4a/vendor/lib/soundfx/libv4a_re.so")
V4A_SOURCE_SUBPATH64 = Path("unica/mods/v4a/vendor/lib64/soundfx/libv4a_re.so")

REQUIRED_BASE_SOUNDFX: tuple[str, ...] = (
    "libaudioeffectoffload.so",
    "libaudiopreprocessing.so",
    "libaudiosaplus_sec.so",
    "libbundlewrapper.so",
    "libdownmix.so",
    "libdynproc.so",
    "libeffectproxy.so",
    "libhapticgenerator.so",
    "libldnhncr.so",
    "libmysound.so",
    "libmyspace.so",
    "libreverbwrapper.so",
    "libsamsungSoundbooster_plus.so",
    "libswdap.so",
    "libvisualizer.so",
)

EFFECT_LIBRARIES: tuple[tuple[str, str], ...] = (
    ("proxy", "libeffectproxy.so"),
    ("offload", "libaudioeffectoffload.so"),
    ("bundle", "libbundlewrapper.so"),
    ("reverb", "libreverbwrapper.so"),
    ("visualizer_sw", "libvisualizer.so"),
    ("downmix", "libdownmix.so"),
    ("mysound", "libmysound.so"),
    ("myspace", "libmyspace.so"),
    ("soundalive_sec", "libaudiosaplus_sec.so"),
    ("loudness_enhancer", "libldnhncr.so"),
    ("dynamics_processing", "libdynproc.so"),
    ("haptic_generator", "libhapticgenerator.so"),
    ("soundbooster_plus", "libsamsungSoundbooster_plus.so"),
    ("pre_processing", "libaudiopreprocessing.so"),
    ("dap", "libswdap.so"),
    (V4A_LIBRARY_NAME, "libv4a_re.so"),
)

# Each entry is either ("effect", name, library, uuid) or
# ("effectProxy", name, library, uuid, sw_lib, sw_uuid, hw_lib, hw_uuid).
EFFECT_SPECS: tuple[tuple[str, ...], ...] = (
    ("effect", "soundbooster_plus", "soundbooster_plus", "50de45f0-5d4c-11e5-a837-0800200c9a66"),
    (
        "effectProxy",
        "soundalive",
        "proxy",
        "05227ea0-50bb-11e3-ac69-0002a5d5c51b",
        "soundalive_sec",
        "cf65eb39-ce2f-48a8-a903-ceb818c06745",
        "offload",
        "0b2dbc60-50bb-11e3-988b-0002a5d5c51b",
    ),
    ("effect", "bassboost", "bundle", "8631f300-72e2-11df-b57e-0002a5d5c51b"),
    ("effect", "virtualizer", "bundle", "1d4033c0-8557-11df-9f2d-0002a5d5c51b"),
    ("effect", "equalizer", "bundle", "ce772f20-847d-11df-bb17-0002a5d5c51b"),
    ("effect", "volume", "bundle", "119341a0-8469-11df-81f9-0002a5d5c51b"),
    ("effect", "reverb_env_aux", "reverb", "4a387fc0-8ab3-11df-8bad-0002a5d5c51b"),
    ("effect", "reverb_env_ins", "reverb", "c7a511a0-a3bb-11df-860e-0002a5d5c51b"),
    ("effect", "reverb_pre_aux", "reverb", "f29a1400-a3bb-11df-8ddc-0002a5d5c51b"),
    ("effect", "reverb_pre_ins", "reverb", "172cdf00-a3bc-11df-a72f-0002a5d5c51b"),
    ("effect", "visualizer", "visualizer_sw", "d069d9e0-8329-11df-9168-0002a5d5c51b"),
    ("effect", "downmix", "downmix", "93f04452-e4fe-41cc-91f9-e475b6d1d69f"),
    ("effect", "loudness_enhancer", "loudness_enhancer", "fa415329-2034-4bea-b5dc-5b381c8d1e2c"),
    ("effect", "dynamics_processing", "dynamics_processing", "e0e6539b-1781-7261-676f-6d7573696340"),
    ("effect", "haptic_generator", "haptic_generator", "97c4acd1-8b82-4f2f-832e-c2fe5d7a9931"),
    (
        "effectProxy",
        "dha",
        "proxy",
        "37155c20-50bb-11e3-9fac-0002a5d5c51b",
        "mysound",
        "263a88e0-50b1-11e2-bcfd-0800200c9a66",
        "offload",
        "3ef69260-50bb-11e3-931e-0002a5d5c51b",
    ),
    (
        "effectProxy",
        "sa3d",
        "proxy",
        "1c91fca0-664a-11e4-b8c2-0002a5d5c51b",
        "myspace",
        "3462a6e0-655a-11e4-8b67-0002a5d5c51b",
        "offload",
        "c7a84e61-eebe-4fcc-bc53-efcb841b4625",
    ),
    ("effect", "aec", "pre_processing", "62678340-e92c-11e2-91e2-0800200c9a66"),
    ("effect", "ns", "pre_processing", "be5c4bf4-e77e-4b3e-9810-b7416ee95ad3"),
    (
        "effectProxy",
        "dap_proxy",
        "proxy",
        "9d4921da-8225-4f29-aefa-39537a04bcaa",
        "dap",
        "6ab06da4-c516-4611-8166-452799218539",
        "offload",
        "a0c30891-8246-4aef-b8ad-d53e26da0253",
    ),
    ("effect", "volumemonitor_hw", "offload", "052a63b0-f95a-11e9-8f0b-362b9e155667"),
    ("effect", V4A_EFFECT_NAME, V4A_LIBRARY_NAME, V4A_UUID),
)

PREPROCESS_STREAMS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("voice_communication", ("aec",)),
)

POSTPROCESS_STREAMS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("music", ("sa3d",)),
    ("ring", ("sa3d",)),
    ("alarm", ("sa3d",)),
)

LLNDK_AND_SYSTEM_STUBS: frozenset[str] = frozenset({
    "libc.so",
    "libm.so",
    "libdl.so",
    "liblog.so",
    "libbinder_ndk.so",
    "libnativewindow.so",
})

# Standard VNDK v31 libraries provided by /apex/com.android.vndk.v31 at runtime.
VNDK31_CORE_LIBS: frozenset[str] = frozenset({
    "libaudioutils.so",
    "libbinder.so",
    "libc++.so",
    "libcutils.so",
    "libtinyalsa.so",
    "libutils.so",
    "libvibrator.so",
    "libhidlbase.so",
    "libbase.so",
    "libfmq.so",
    "libtinyxml2.so",
})


@dataclass(frozen=True)
class ElfEffectInfo:
    """Parsed metadata from an Android audio effect shared library."""

    path: Path
    bits: int
    machine: int
    dt_needed: tuple[str, ...]
    has_aeli: bool
    aeli_tag: int | None
    aeli_api_version: int | None


def sha256_bytes(data: bytes) -> str:
    """Return hex SHA-256 digest of a byte sequence."""
    return hashlib.sha256(data).hexdigest()


def _read_cstr(buf: bytes, offset: int) -> str:
    if offset < 0 or offset >= len(buf):
        return ""
    end = buf.find(b"\x00", offset)
    return buf[offset : (end if end != -1 else len(buf))].decode("utf-8", errors="replace")


def _vaddr_to_offset(vaddr: int, segments: list[tuple[int, int, int]]) -> int | None:
    for p_vaddr, p_filesz, p_offset in segments:
        if p_vaddr <= vaddr < p_vaddr + p_filesz:
            return p_offset + (vaddr - p_vaddr)
    return None


def inspect_elf_effect_library(path: Path) -> ElfEffectInfo:
    """Parse ELF32/ELF64 dynamic symbols, DT_NEEDED entries, and AELI header."""
    if not path.is_file():
        raise RuntimeError(f"missing ELF library: {path}")
    data = path.read_bytes()
    if len(data) < 64 or data[:4] != ELF_MAGIC or data[5] != 1:
        raise RuntimeError(f"invalid little-endian ELF file: {path}")

    ei_class = data[4]
    if ei_class == 1:
        bits = 32
        _, e_machine, _, _, e_phoff, e_shoff, _, _, e_phentsize, e_phnum, e_shentsize, e_shnum, _ = struct.unpack_from(
            "<HHIIIIIHHHHHH", data, 16
        )
        ph_fmt, ph_size = "<IIIIIIII", 32
        sh_fmt, sh_size = "<IIIIIIIIII", 40
        sym_fmt, sym_size = "<IIIBBH", 16
        dyn_fmt, dyn_size = "<Ii", 8
    elif ei_class == 2:
        bits = 64
        _, e_machine, _, _, e_phoff, e_shoff, _, _, e_phentsize, e_phnum, e_shentsize, e_shnum, _ = struct.unpack_from(
            "<HHIQQQIHHHHHH", data, 16
        )
        ph_fmt, ph_size = "<IIQQQQQQ", 56
        sh_fmt, sh_size = "<IIQQQQIIQQ", 64
        sym_fmt, sym_size = "<IBBHQQ", 24
        dyn_fmt, dyn_size = "<Qq", 16
    else:
        raise RuntimeError(f"unsupported ELF class {ei_class}: {path}")

    if e_phoff + e_phnum * max(e_phentsize, ph_size) > len(data):
        raise RuntimeError(f"truncated ELF program headers: {path}")
    if e_shoff + e_shnum * max(e_shentsize, sh_size) > len(data):
        raise RuntimeError(f"truncated ELF section headers: {path}")

    segments: list[tuple[int, int, int]] = []
    for idx in range(e_phnum):
        ph = struct.unpack_from(ph_fmt, data, e_phoff + idx * e_phentsize)
        if ph[0] == 1:  # PT_LOAD
            if ei_class == 1:
                segments.append((ph[2], ph[4], ph[1]))
            else:
                segments.append((ph[3], ph[5], ph[2]))

    sections = [struct.unpack_from(sh_fmt, data, e_shoff + i * e_shentsize) for i in range(e_shnum)]
    dynstr = b""
    dynsym_sec = None
    dynamic_sec = None
    for sec in sections:
        sh_type = sec[1]
        if sh_type == 11:  # SHT_DYNSYM
            dynsym_sec = sec
        elif sh_type == 6:  # SHT_DYNAMIC
            dynamic_sec = sec

    if dynsym_sec is not None:
        str_idx = dynsym_sec[6]
        if 0 <= str_idx < len(sections):
            s_sec = sections[str_idx]
            dynstr = data[s_sec[4] : s_sec[4] + s_sec[5]]

    dt_needed: list[str] = []
    if dynamic_sec is not None:
        d_off, d_sz, d_link = dynamic_sec[4], dynamic_sec[5], dynamic_sec[6]
        d_str = sections[d_link] if 0 <= d_link < len(sections) else None
        d_str_bytes = data[d_str[4] : d_str[4] + d_str[5]] if d_str else dynstr
        for pos in range(d_off, d_off + d_sz, dyn_size):
            d_tag, d_val = struct.unpack_from(dyn_fmt, data, pos)
            if d_tag == 0:
                break
            if d_tag == 1:  # DT_NEEDED
                dt_needed.append(_read_cstr(d_str_bytes, d_val))

    has_aeli = False
    aeli_tag: int | None = None
    aeli_api: int | None = None
    if dynsym_sec is not None:
        sym_off, sym_total, sym_entsize = dynsym_sec[4], dynsym_sec[5], dynsym_sec[9] or sym_size
        for pos in range(sym_off, sym_off + sym_total, sym_entsize):
            if ei_class == 1:
                st_name, st_value, st_size, _, _, st_shndx = struct.unpack_from(sym_fmt, data, pos)
            else:
                st_name, _, _, st_shndx, st_value, st_size = struct.unpack_from(sym_fmt, data, pos)
            if st_shndx != 0 and _read_cstr(dynstr, st_name) == AELI_SYMBOL:
                has_aeli = True
                if st_value != 0 and (st_size == 0 or st_size >= 8):
                    foff = _vaddr_to_offset(st_value, segments)
                    if foff is not None and foff + 8 <= len(data):
                        aeli_tag, aeli_api = struct.unpack_from("<II", data, foff)
                break

    return ElfEffectInfo(
        path=path,
        bits=bits,
        machine=e_machine,
        dt_needed=tuple(dt_needed),
        has_aeli=has_aeli,
        aeli_tag=aeli_tag,
        aeli_api_version=aeli_api,
    )


def validate_v4a_elf(path: Path, expected_bits: int) -> ElfEffectInfo:
    """Validate 32-bit/64-bit ViPER4AndroidFX-RE shared library ELF and descriptor UUID."""
    expected_machine = EM_ARM if expected_bits == 32 else EM_AARCH64
    info = inspect_elf_effect_library(path)
    if info.bits != expected_bits or info.machine != expected_machine:
        raise RuntimeError(
            f"{path} ABI mismatch: expected ELF{expected_bits}/machine={expected_machine}, "
            f"got ELF{info.bits}/machine={info.machine}"
        )
    if not info.has_aeli or info.aeli_tag != AELI_TAG:
        raise RuntimeError(f"{path} missing valid {AELI_SYMBOL} header (tag={info.aeli_tag})")
    missing_deps = [dep for dep in info.dt_needed if dep not in LLNDK_AND_SYSTEM_STUBS]
    if missing_deps:
        raise RuntimeError(f"{path} has unexpected non-LLNDK dependencies: {missing_deps}")
    uuid_bytes = _encode_android_uuid(V4A_UUID)
    if uuid_bytes not in path.read_bytes():
        raise RuntimeError(f"{path} does not contain V4A descriptor UUID {V4A_UUID}")
    return info


def _encode_android_uuid(uuid_str: str) -> bytes:
    parsed = uuid_lib.UUID(uuid_str)
    clock_seq = (parsed.clock_seq_hi_variant << 8) | parsed.clock_seq_low
    return (
        struct.pack("<IHHH", parsed.time_low, parsed.time_mid, parsed.time_hi_version, clock_seq)
        + parsed.node.to_bytes(6, "big")
    )


def verify_soundfx_deps(
    vendor: Path,
    system: Path,
    extra_libs: dict[int, dict[str, bytes]] | None = None,
) -> dict[int, list[str]]:
    """Verify every XML-referenced soundfx library for both 32-bit and 64-bit ABIs."""
    extra_libs = extra_libs or {}
    verified: dict[int, list[str]] = {32: [], 64: []}
    for bits, lib_sub, machine in ((32, "lib", EM_ARM), (64, "lib64", EM_AARCH64)):
        search_dirs = [
            vendor / lib_sub / "soundfx",
            vendor / lib_sub,
            vendor / lib_sub / "vndk",
            vendor / lib_sub / "vndk-sp",
            system / lib_sub,
        ]
        available = set(LLNDK_AND_SYSTEM_STUBS) | VNDK31_CORE_LIBS
        for directory in search_dirs:
            if directory.is_dir():
                available.update(p.name for p in directory.iterdir() if p.is_file() or p.is_symlink())
        available.update(extra_libs.get(bits, {}).keys())

        fx_dir = vendor / lib_sub / "soundfx"
        for _, filename in EFFECT_LIBRARIES:
            if filename in extra_libs.get(bits, {}):
                continue
            target = fx_dir / filename
            if not target.is_file():
                raise RuntimeError(f"missing {bits}-bit soundfx library: {target}")
            info = inspect_elf_effect_library(target)
            if info.bits != bits or info.machine != machine:
                raise RuntimeError(f"{target} wrong ELF ABI ({info.bits}-bit, machine={info.machine})")
            if not info.has_aeli or info.aeli_tag != AELI_TAG:
                raise RuntimeError(f"{target} missing valid {AELI_SYMBOL} header (tag={info.aeli_tag})")
            missing = [dep for dep in info.dt_needed if dep not in available]
            if missing:
                raise RuntimeError(f"{target} missing shared library deps: {missing}")
            verified[bits].append(filename)
    return verified


def render_effects_xml() -> str:
    """Render clean Samsung One UI 9 S10 + ViPER4AndroidFX-RE audio_effects XML."""
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<audio_effects_conf version="2.0" xmlns="http://schemas.android.com/audio/audio_effects_conf/v2_0">',
        "    <libraries>",
    ]
    for name, path in EFFECT_LIBRARIES:
        lines.append(f'        <library name="{name}" path="{path}"/>')
    lines.append("    </libraries>")
    lines.append("")
    lines.append("    <effects>")
    for spec in EFFECT_SPECS:
        kind = spec[0]
        if kind == "effect":
            _, name, lib, effect_uuid = spec
            lines.append(f'        <effect name="{name}" library="{lib}" uuid="{effect_uuid}"/>')
        else:
            _, name, lib, effect_uuid, sw_lib, sw_uuid, hw_lib, hw_uuid = spec
            lines.append(f'        <effectProxy name="{name}" library="{lib}" uuid="{effect_uuid}">')
            lines.append(f'            <libsw library="{sw_lib}" uuid="{sw_uuid}"/>')
            lines.append(f'            <libhw library="{hw_lib}" uuid="{hw_uuid}"/>')
            lines.append("        </effectProxy>")
    lines.append("    </effects>")
    lines.append("")
    lines.append("    <preprocess>")
    for stream_type, effects in PREPROCESS_STREAMS:
        lines.append(f'        <stream type="{stream_type}">')
        for eff in effects:
            lines.append(f'            <apply effect="{eff}"/>')
        lines.append("        </stream>")
    lines.append("    </preprocess>")
    lines.append("")
    lines.append("    <postprocess>")
    for stream_type, effects in POSTPROCESS_STREAMS:
        lines.append(f'        <stream type="{stream_type}">')
        for eff in effects:
            lines.append(f'            <apply effect="{eff}"/>')
        lines.append("        </stream>")
    lines.append("    </postprocess>")
    lines.append("</audio_effects_conf>")
    lines.append("")
    return "\n".join(lines)


def render_empty_effects_xml() -> str:
    """Render an empty valid audio_effects_conf XML without dead donor libraries."""
    return "\n".join([
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<audio_effects_conf version="2.0" xmlns="http://schemas.android.com/audio/audio_effects_conf/v2_0">',
        "    <libraries/>",
        "    <effects/>",
        "</audio_effects_conf>",
        "",
    ])


def validate_effects_xml(xml_text: str, lib_dirs: tuple[Path, ...] = ()) -> None:
    """Validate XML schema structure, unique names/UUIDs, and library resolution."""
    root = ET.fromstring(xml_text)
    if root.tag.split("}")[-1] != "audio_effects_conf":
        raise RuntimeError(f"unexpected XML root element: {root.tag}")

    libraries: dict[str, str] = {}
    seen_paths: set[str] = set()
    for lib_parent in root:
        if lib_parent.tag.split("}")[-1] != "libraries":
            continue
        for lib in lib_parent:
            name, path = lib.get("name"), lib.get("path")
            if not name or not path:
                raise RuntimeError("library element missing name or path attribute")
            if name in libraries:
                raise RuntimeError(f"duplicate library name: {name}")
            if path in seen_paths:
                raise RuntimeError(f"duplicate library path: {path}")
            libraries[name] = path
            seen_paths.add(path)
            for lib_dir in lib_dirs:
                if not (lib_dir / path).is_file():
                    raise RuntimeError(f"library {path} missing in {lib_dir}")

    effect_names: set[str] = set()
    top_uuids: set[str] = set()
    all_uuids: set[str] = set()
    for sec in root:
        sec_tag = sec.tag.split("}")[-1]
        if sec_tag == "effects":
            for eff in sec:
                etag = eff.tag.split("}")[-1]
                ename, elib, euuid = eff.get("name"), eff.get("library"), eff.get("uuid")
                if not ename or not elib or not euuid:
                    raise RuntimeError(f"effect {etag} missing required attributes")
                if ename in effect_names:
                    raise RuntimeError(f"duplicate effect name: {ename}")
                if elib not in libraries:
                    raise RuntimeError(f"effect {ename} references unknown library {elib}")
                if euuid in top_uuids or euuid in all_uuids:
                    raise RuntimeError(f"duplicate effect uuid: {euuid}")
                effect_names.add(ename)
                top_uuids.add(euuid)
                all_uuids.add(euuid)
                if etag == "effectProxy":
                    sub_tags = {sub.tag.split("}")[-1] for sub in eff}
                    if sub_tags != {"libsw", "libhw"}:
                        raise RuntimeError(f"effectProxy {ename} must contain libsw and libhw, got {sorted(sub_tags)}")
                    for sub in eff:
                        slib, suuid = sub.get("library"), sub.get("uuid")
                        if not slib or slib not in libraries or not suuid or suuid in all_uuids:
                            raise RuntimeError(f"invalid sub-effect on proxy {ename}: {slib}/{suuid}")
                        all_uuids.add(suuid)
        elif sec_tag in ("preprocess", "postprocess"):
            for stream in sec:
                for app in stream:
                    ref = app.get("effect")
                    if not ref or ref not in effect_names:
                        raise RuntimeError(f"{sec_tag} references undeclared effect: {ref}")


def update_build_prop_text(original: str) -> str:
    """Update XGSI audio suppression properties in build.prop idempotently."""
    seen_values: dict[str, set[str]] = {}
    lines = original.splitlines()
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        if key in TARGET_PROPS:
            seen_values.setdefault(key, set()).add(val.strip())

    for key, vals in seen_values.items():
        if len(vals) > 1:
            raise RuntimeError(f"conflicting values for {key} in build.prop: {sorted(vals)}")
        only = next(iter(vals))
        if only not in ("true", "false"):
            raise RuntimeError(f"unexpected boolean value {only!r} for {key}")

    remaining = dict(TARGET_PROPS)
    updated: list[str] = []
    for line in lines:
        if "=" in line and not line.lstrip().startswith("#"):
            key, _ = line.split("=", 1)
            if key in TARGET_PROPS:
                updated.append(f"{key}={TARGET_PROPS[key]}")
                remaining.pop(key, None)
                continue
        updated.append(line)
    for key, val in remaining.items():
        updated.append(f"{key}={val}")

    suffix = "\n" if (not original or original.endswith("\n")) else ""
    return "\n".join(updated) + suffix


def _metadata_matches(path: Path, data: bytes, mode: int, selinux: bytes) -> bool:
    if not path.is_file() or path.is_symlink():
        return False
    st = path.stat()
    if st.st_uid != 0 or st.st_gid != 0 or (st.st_mode & 0o777) != mode:
        return False
    try:
        current_selinux = os.getxattr(path, "security.selinux")
    except OSError:
        return False
    if current_selinux != selinux:
        return False
    return path.read_bytes() == data


def ensure_dir_with_metadata(directory: Path, selinux: bytes) -> None:
    """Create missing directories up to existing parent with 0755 and SELinux label."""
    to_create: list[Path] = []
    cur = directory
    while not cur.exists():
        to_create.append(cur)
        cur = cur.parent
    for target in reversed(to_create):
        target.mkdir()
        os.chown(target, 0, 0)
        os.chmod(target, 0o755)
        os.setxattr(target, "security.selinux", selinux)


def write_atomic(path: Path, data: bytes, mode: int, selinux: bytes) -> bool:
    """Atomically write bytes with exact uid/gid/mode/security.selinux when changed."""
    if _metadata_matches(path, data, mode, selinux):
        return False
    ensure_dir_with_metadata(path.parent, selinux)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
        os.chown(tmp_path, 0, 0)
        os.chmod(tmp_path, mode)
        os.setxattr(tmp_path, "security.selinux", selinux)
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink()
    return True


def _resolve_roots(tree: Path, vendor: Path | None) -> tuple[Path, Path]:
    tree_path = Path(tree)
    if (tree_path / "tree/system/build.prop").is_file() and vendor is None:
        return tree_path / "tree/system", tree_path / "vendor"
    if (tree_path / "system/build.prop").is_file():
        system = tree_path / "system"
        resolved_vendor = Path(vendor) if vendor is not None else tree_path.parent / "vendor"
        return system, resolved_vendor
    if (tree_path / "build.prop").is_file():
        resolved_vendor = Path(vendor) if vendor is not None else tree_path.parent.parent / "vendor"
        return tree_path, resolved_vendor
    raise RuntimeError(f"cannot resolve system/build.prop under {tree_path}")


def _validate_apk_file(apk_path: Path) -> bytes:
    if not apk_path.is_file():
        raise RuntimeError(f"missing V4A APK: {apk_path}")
    raw = apk_path.read_bytes()
    if not raw:
        raise RuntimeError(f"empty V4A APK: {apk_path}")
    try:
        with zipfile.ZipFile(apk_path, "r") as zf:
            names = set(zf.namelist())
    except zipfile.BadZipFile as exc:
        raise RuntimeError(f"invalid V4A APK zip archive: {apk_path}") from exc
    if "AndroidManifest.xml" not in names or not any(n.endswith(".dex") for n in names):
        raise RuntimeError(f"APK missing AndroidManifest.xml or classes.dex: {apk_path}")
    return raw


def _update_allowed_preloads_xml(xml_text: str, package: str) -> str:
    root = ET.fromstring(xml_text)
    if any(child.tag == "allowed-system-preload" and child.get("package") == package for child in root):
        return xml_text
    lines = xml_text.splitlines()
    entry = f'    <allowed-system-preload package="{package}"/>'
    out: list[str] = []
    inserted = False
    for line in lines:
        if "</config>" in line and not inserted:
            out.append(entry)
            inserted = True
        out.append(line)
    if not inserted:
        raise RuntimeError("allowed-system-preload-apps.xml missing </config> closing tag")
    return "\n".join(out) + ("\n" if xml_text.endswith("\n") or not xml_text else "")


def _update_vpl_list(text: str, preload_entry: str) -> str:
    lines = [line for line in text.splitlines() if line.strip()]
    if preload_entry in lines:
        return text
    lines.append(preload_entry)
    return "\n".join(lines) + "\n"


def _collect_overlay_targets(system: Path) -> list[Path]:
    targets: list[Path] = []
    for base in (system / "vendor_overlay", system / "product/vendor_overlay"):
        for api in OVERLAY_API_LEVELS:
            etc_dir = base / api / "etc"
            if etc_dir.is_dir():
                targets.append(etc_dir)
    return targets


def configure(
    tree: Path,
    vendor: Path | None = None,
    *,
    repo_root: Path | None = None,
    v4a_apk: Path | None = None,
) -> dict[str, object]:
    """Patch S10 audio effect props, XML configs, overlay masks, and ViPER4AndroidFX-RE driver."""
    system, resolved_vendor = _resolve_roots(tree, vendor)
    root = Path(repo_root) if repo_root is not None else Path(__file__).resolve().parents[1]

    build_prop = system / "build.prop"
    if not build_prop.is_file():
        raise RuntimeError(f"missing system build.prop: {build_prop}")
    if not (resolved_vendor / "etc").is_dir():
        raise RuntimeError(f"missing vendor/etc directory: {resolved_vendor / 'etc'}")

    v4a_src32 = root / V4A_SOURCE_SUBPATH32
    v4a_src64 = root / V4A_SOURCE_SUBPATH64
    validate_v4a_elf(v4a_src32, 32)
    validate_v4a_elf(v4a_src64, 64)
    v4a_bytes32 = v4a_src32.read_bytes()
    v4a_bytes64 = v4a_src64.read_bytes()

    verify_soundfx_deps(
        resolved_vendor,
        system,
        extra_libs={
            32: {"libv4a_re.so": v4a_bytes32},
            64: {"libv4a_re.so": v4a_bytes64},
        },
    )

    new_build_prop = update_build_prop_text(build_prop.read_text(encoding="utf-8"))
    effects_xml_text = render_effects_xml()
    validate_effects_xml(effects_xml_text)
    empty_xml_text = render_empty_effects_xml()

    apk_path = v4a_apk
    if apk_path is None:
        candidate_apk = root / "unica/mods/v4a/ViperFX-RE.apk"
        if candidate_apk.is_file():
            apk_path = candidate_apk

    planned_writes: list[tuple[Path, bytes, int, bytes]] = [
        (build_prop, new_build_prop.encode("utf-8"), 0o600, SELINUX_SYSTEM),
        (resolved_vendor / V4A_LIB_REL32, v4a_bytes32, 0o644, SELINUX_VENDOR_FILE),
        (resolved_vendor / V4A_LIB_REL64, v4a_bytes64, 0o644, SELINUX_VENDOR_FILE),
        (resolved_vendor / "etc/audio_effects_sec.xml", effects_xml_text.encode("utf-8"), 0o644, SELINUX_VENDOR_CONFIG),
        (resolved_vendor / "etc/audio_effects.xml", effects_xml_text.encode("utf-8"), 0o644, SELINUX_VENDOR_CONFIG),
        (system / "etc/audio_effects.xml", effects_xml_text.encode("utf-8"), 0o644, SELINUX_SYSTEM),
    ]

    vr360 = resolved_vendor / "etc/audio_effects_vr360.xml"
    if vr360.is_file():
        planned_writes.append((vr360, empty_xml_text.encode("utf-8"), 0o644, SELINUX_VENDOR_CONFIG))

    overlay_dirs = _collect_overlay_targets(system)
    for etc_dir in overlay_dirs:
        planned_writes.append((etc_dir / "audio_effects_sec.xml", effects_xml_text.encode("utf-8"), 0o644, SELINUX_VENDOR_CONFIG))
        planned_writes.append((etc_dir / "audio_effects.xml", effects_xml_text.encode("utf-8"), 0o644, SELINUX_VENDOR_CONFIG))
        spat = etc_dir / "audio_effects_spatializer.xml"
        if spat.is_file():
            planned_writes.append((spat, empty_xml_text.encode("utf-8"), 0o644, SELINUX_VENDOR_CONFIG))

    v4a_apk_staged = False
    if apk_path is not None:
        apk_bytes = _validate_apk_file(apk_path)
        planned_writes.append((system / V4A_PRELOAD_SYSTEM_REL, apk_bytes, 0o644, SELINUX_SYSTEM))
        allowlist = system / "etc/sysconfig/allowed-system-preload-apps.xml"
        if allowlist.is_file():
            updated_allow = _update_allowed_preloads_xml(allowlist.read_text(encoding="utf-8"), V4A_PACKAGE)
            planned_writes.append((allowlist, updated_allow.encode("utf-8"), 0o644, SELINUX_SYSTEM))
        vpl_list = system / "etc/vpl_apks_count_list.txt"
        if vpl_list.is_file():
            updated_vpl = _update_vpl_list(vpl_list.read_text(encoding="utf-8"), f"/system/{V4A_PRELOAD_SYSTEM_REL}")
            planned_writes.append((vpl_list, updated_vpl.encode("utf-8"), 0o644, SELINUX_SYSTEM))
        v4a_apk_staged = True

    changed: list[str] = []
    for target_path, content, mode, selinux in planned_writes:
        if write_atomic(target_path, content, mode, selinux):
            changed.append(str(target_path))

    # Post-write integrity check verifying both 32-bit and 64-bit soundfx trees together with XMLs.
    validate_effects_xml(
        effects_xml_text,
        lib_dirs=(resolved_vendor / "lib/soundfx", resolved_vendor / "lib64/soundfx"),
    )
    deps_verified = verify_soundfx_deps(resolved_vendor, system)

    return {
        "changed_files": changed,
        "props": dict(TARGET_PROPS),
        "overlay_dirs_updated": len(overlay_dirs),
        "libraries": [path for _, path in EFFECT_LIBRARIES],
        "effects": [spec[1] for spec in EFFECT_SPECS],
        "v4a_uuid": V4A_UUID,
        "v4a_lib32_sha256": sha256_bytes(v4a_bytes32),
        "v4a_lib64_sha256": sha256_bytes(v4a_bytes64),
        "v4a_apk_staged": v4a_apk_staged,
        "verified_soundfx": deps_verified,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tree", type=Path, required=True, help="Candidate tree/ or tree/system directory")
    parser.add_argument("--vendor", type=Path, default=None, help="Candidate vendor directory")
    parser.add_argument("--root", type=Path, default=None, help="Repository root containing unica/mods/v4a")
    parser.add_argument("--v4a-apk", type=Path, default=None, help="Optional ViperFX-RE APK to preload")
    args = parser.parse_args(argv)
    configure(args.tree, args.vendor, repo_root=args.root, v4a_apk=args.v4a_apk)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
