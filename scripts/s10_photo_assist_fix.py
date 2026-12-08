#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Fix R37 Photo Assist AI Eraser model bundle and Create bindService freeze."""

from __future__ import annotations

import argparse
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))

from build_artisan_control import dex_classes
from s10_face_unlock import READ_ONLY_REL, ROOT as FACE_ROOT, _safe
from s10_models import digest
import s10_r8_apps as r8_apps
from s10_services_display_frp import (
    ZIPALIGN_REL,
    _patch_archive_dexes,
)

FRAMEWORK_REL = "framework/framework.jar"
AILASSO_MATTING_MODEL_REL = "etc/ailassomatting/db/12-31_PhotoEditor_AILassoMatting_v7.0.tflite"
AILASSO_DIR_REL = "etc/ailasso/db"
AILASSO_INFO_REL = "etc/ailasso/db/ailasso.info"
AILASSO_MODEL_REL = "etc/ailasso/db/ailasso.tflite"
SRIB_CNN_INTERFACE_REL = "lib64/libsrib_CNNInterface.camera.samsung.so"
SYSTEM_LIB_SELINUX = b"u:object_r:system_lib_file:s0\x00"
SRIB_SNAP_OPENV5_ORIG = bytes.fromhex("601240f9080040f9086940f900013fd6")
SRIB_SNAP_OPENV3_PATCH = bytes.fromhex("601240f9080040f9082540f900013fd6")

PHOTOREMASTER_CLIENT_OWNER = "Lcom/samsung/android/photoremasterservice/PhotoRemasterServiceClient;"
PROGRESS_UPDATE_CLIENT_OWNER = "Lcom/samsung/android/photoremasterservice/ProgressUpdateClient;"
PHOTOREMASTER_BIND_SPECS = (
    (PHOTOREMASTER_CLIENT_OWNER, "PhotoRemasterServiceClient"),
    (PROGRESS_UPDATE_CLIENT_OWNER, "ProgressUpdateClient"),
)

AILASSO_INFO_PAYLOAD = (
    json.dumps(
        {
            "version": "5.0",
            "framework": "tflite",
            "precision": "fp32",
            "runtime": "cpu",
            "model_name": "ailasso",
        },
        indent=2,
    )
    + "\n"
)

_TFLITE_IDENT = b"TFL3"
_TFLITE_SCHEMA_VERSION = 3

_TENSOR_FLOAT32 = 0
_TENSOR_FLOAT16 = 1
_TENSOR_INT32 = 2
_TENSOR_TYPE_NAMES = {
    0: "FLOAT32",
    1: "FLOAT16",
    2: "INT32",
    3: "UINT8",
    4: "INT64",
    6: "BOOL",
    9: "INT8",
}

_OP_CONCATENATION = 2
_OP_LOGISTIC = 14
_OP_SPLIT = 49
_OPT_CONCATENATION = 10
_OPT_RESHAPE = 17
_OPT_SPLIT = 35
_SUPPORTED_OPT_TYPES = frozenset({0, 1, 2, 9, 10, 11, 15, 17, 21, 22, 26, 38, 101})

_BIND_FAILED_MSG = "Failed to bind service."
_SHUTDOWN_NOW_CALL = "Ljava/util/concurrent/ExecutorService;->shutdownNow()Ljava/util/List;"


def _assert_writable_system(checkout: Path, system_dir: Path) -> None:
    if any(
        system_dir.resolve().is_relative_to(p.resolve())
        for p in (FACE_ROOT / READ_ONLY_REL, checkout / READ_ONLY_REL)
    ):
        raise ValueError("The reference system directory is read-only")


def _bind_pattern(client_desc: str, tag: str) -> re.Pattern[str]:
    esc_desc = re.escape(client_desc)
    esc_tag = re.escape(tag)
    return re.compile(
        rf"(?P<bind>invoke-virtual \{{(?P<ctx>v\d+), (?P<intent>v\d+), (?P<flags>v\d+), "
        rf"(?P<exec>v\d+), (?P<conn>v\d+)\}}, "
        rf"Landroid/content/Context;->bindService\(Landroid/content/Intent;ILjava/util/concurrent/Executor;"
        rf"Landroid/content/ServiceConnection;\)Z)\n\n"
        rf"(?P<rest>    invoke-direct \{{p0\}}, {esc_desc}->getServiceReturnValue\(\)Landroid/os/Bundle;\n\n"
        rf'    const-string (?P<s0>v\d+), "{esc_tag}"\n\n'
        rf'    const-string (?P<s1>v\d+), "Service [Bb]inding is finished\."\n\n'
        rf"    invoke-static \{{(?P=s0), (?P=s1)\}}, "
        rf"Lcom/samsung/android/photoremaster/util/LogUtil;->i\(Ljava/lang/String;Ljava/lang/String;\)V\n\n"
        rf"    iput-boolean (?P=flags), p0, {esc_desc}->mIsBound:Z\n"
        rf"    :try_end_(?P<tend>[0-9a-fA-F]+)\n"
        rf"    \.catchall \{{:try_start_(?P<tstart>[0-9a-fA-F]+) \.\. :try_end_(?P=tend)\}} "
        rf":(?P<catch>catchall_[0-9a-fA-F]+)\n\n)"
        rf"(?P<exit>    monitor-exit p0\n\n    return-void)",
        re.MULTILINE,
    )


def _patched_bind_pattern(client_desc: str, tag: str) -> re.Pattern[str]:
    esc_desc = re.escape(client_desc)
    esc_tag = re.escape(tag)
    return re.compile(
        rf"bindService\(Landroid/content/Intent;ILjava/util/concurrent/Executor;"
        rf"Landroid/content/ServiceConnection;\)Z\s+"
        rf"move-result (?P<res>v\d+)\s+"
        rf"if-nez (?P=res), :(?P<ok>[A-Za-z0-9_]+)\s+"
        rf"invoke-interface \{{(?P<exec>v\d+)\}}, {re.escape(_SHUTDOWN_NOW_CALL)}\s+"
        rf'const-string (?P<s0>v\d+), "{esc_tag}"\s+'
        rf'const-string (?P<s1>v\d+), "{re.escape(_BIND_FAILED_MSG)}"\s+'
        rf"invoke-static \{{(?P=s0), (?P=s1)\}}, "
        rf"Lcom/samsung/android/photoremaster/util/LogUtil;->e\(Ljava/lang/String;Ljava/lang/String;\)V\s+"
        rf"goto :(?P<exit_lbl>[A-Za-z0-9_]+)\s+"
        rf":(?P=ok)\s+"
        rf"invoke-direct \{{p0\}}, {esc_desc}->getServiceReturnValue\(\)Landroid/os/Bundle;",
        re.MULTILINE,
    )


def patch_photoremaster_bind_smali(
    smali_text: str,
    *,
    client_desc: str,
    tag: str,
) -> tuple[str, bool]:
    """Fail-fast PhotoRemaster bind() when Context.bindService returns false."""
    patched_pat = _patched_bind_pattern(client_desc, tag)
    if len(list(patched_pat.finditer(smali_text))) == 1:
        return smali_text, False

    matches = list(_bind_pattern(client_desc, tag).finditer(smali_text))
    if len(matches) != 1:
        raise ValueError(
            f"Unexpected bind() smali layout in {client_desc}: "
            f"expected 1 match, found {len(matches)}"
        )

    m = matches[0]
    s0, s1 = m.group("s0"), m.group("s1")
    lbl_ok = f":cond_yurom_bind_ok_{m.group('tend')}"
    lbl_exit = f":cond_yurom_bind_exit_{m.group('tend')}"
    replacement = (
        f"{m.group('bind')}\n\n"
        f"    move-result {m.group('intent')}\n\n"
        f"    if-nez {m.group('intent')}, {lbl_ok}\n\n"
        f"    invoke-interface {{{m.group('exec')}}}, {_SHUTDOWN_NOW_CALL}\n\n"
        f'    const-string {s0}, "{tag}"\n\n'
        f'    const-string {s1}, "{_BIND_FAILED_MSG}"\n\n'
        f"    invoke-static {{{s0}, {s1}}}, "
        f"Lcom/samsung/android/photoremaster/util/LogUtil;->e(Ljava/lang/String;Ljava/lang/String;)V\n\n"
        f"    goto {lbl_exit}\n\n"
        f"    {lbl_ok}\n"
        f"{m.group('rest')}"
        f"    {lbl_exit}\n"
        f"{m.group('exit')}"
    )
    return smali_text[: m.start()] + replacement + smali_text[m.end() :], True


patch_photoremaster_service_client_smali = partial(
    patch_photoremaster_bind_smali,
    client_desc=PHOTOREMASTER_CLIENT_OWNER,
    tag="PhotoRemasterServiceClient",
)
patch_progress_update_client_smali = partial(
    patch_photoremaster_bind_smali,
    client_desc=PROGRESS_UPDATE_CLIENT_OWNER,
    tag="ProgressUpdateClient",
)


def _photoremaster_owner_patchers() -> dict[str, tuple]:
    return {
        owner: (partial(patch_photoremaster_bind_smali, client_desc=owner, tag=tag),)
        for owner, tag in PHOTOREMASTER_BIND_SPECS
    }


def patch_framework_photoremaster_bind(
    system_dir: Path,
    *,
    zipalign_bin: Path | None = None,
) -> dict:
    """Patch PhotoRemasterServiceClient and ProgressUpdateClient in system/framework/framework.jar."""
    system_dir = Path(system_dir)
    fw_jar = system_dir / FRAMEWORK_REL
    _safe(fw_jar, system_dir)
    if not fw_jar.is_file():
        raise FileNotFoundError(f"Missing framework archive: {fw_jar}")
    return _patch_archive_dexes(
        fw_jar,
        _photoremaster_owner_patchers(),
        zipalign_bin=zipalign_bin,
        retain_cert=False,
    )


class _FlatBufferReader:
    """Minimal read-only little-endian FlatBuffer navigator for TFLite v3 graphs."""

    def __init__(self, data: bytes) -> None:
        self.data = data

    def u8(self, offset: int) -> int:
        return self.data[offset]

    def i8(self, offset: int) -> int:
        return struct.unpack_from("<b", self.data, offset)[0]

    def u16(self, offset: int) -> int:
        return struct.unpack_from("<H", self.data, offset)[0]

    def u32(self, offset: int) -> int:
        return struct.unpack_from("<I", self.data, offset)[0]

    def i32(self, offset: int) -> int:
        return struct.unpack_from("<i", self.data, offset)[0]

    def vtable(self, table_pos: int) -> tuple[int, int, list[int]]:
        vt_pos = table_pos - self.i32(table_pos)
        vlen = self.u16(vt_pos)
        inline = self.u16(vt_pos + 2)
        slots = [self.u16(vt_pos + 4 + 2 * i) for i in range((vlen - 4) // 2)]
        return vt_pos, inline, slots

    def used_slots(self, table_pos: int) -> list[int]:
        _, _, slots = self.vtable(table_pos)
        return [i for i, off in enumerate(slots) if off != 0]

    def field_offset(self, table_pos: int, slot: int) -> int:
        _, _, slots = self.vtable(table_pos)
        if slot >= len(slots) or slots[slot] == 0:
            return 0
        return table_pos + slots[slot]

    def field_str(self, table_pos: int, slot: int) -> str | None:
        ptr = self.field_offset(table_pos, slot)
        if not ptr:
            return None
        str_pos = ptr + self.u32(ptr)
        length = self.u32(str_pos)
        return self.data[str_pos + 4 : str_pos + 4 + length].decode("utf-8")

    def field_i32_vec(self, table_pos: int, slot: int) -> list[int]:
        ptr = self.field_offset(table_pos, slot)
        if not ptr:
            return []
        vec_pos = ptr + self.u32(ptr)
        count = self.u32(vec_pos)
        return list(struct.unpack_from(f"<{count}i", self.data, vec_pos + 4))

    def field_u8_vec(self, table_pos: int, slot: int) -> bytes:
        ptr = self.field_offset(table_pos, slot)
        if not ptr:
            return b""
        vec_pos = ptr + self.u32(ptr)
        count = self.u32(vec_pos)
        return self.data[vec_pos + 4 : vec_pos + 4 + count]

    def field_table_vec(self, table_pos: int, slot: int) -> list[int]:
        ptr = self.field_offset(table_pos, slot)
        if not ptr:
            return []
        vec_pos = ptr + self.u32(ptr)
        count = self.u32(vec_pos)
        return [
            vec_pos + 4 + 4 * i + self.u32(vec_pos + 4 + 4 * i)
            for i in range(count)
        ]


class _FlatBufferBuilder:
    """Deterministic back-to-front FlatBuffer builder with 16-byte payload alignment."""

    _SLOT_LAYOUT = {
        "u32": (4, 4, "<I"),
        "i32": (4, 4, "<i"),
        "off": (4, 4, "<I"),
        "u8": (1, 1, "<B"),
        "i8": (1, 1, "<b"),
    }

    def __init__(self) -> None:
        self._chunks: list[bytes] = []
        self._size = 0
        self._vtables: dict[bytes, int] = {}

    def _push(self, data: bytes) -> int:
        self._chunks.append(data)
        self._size += len(data)
        return self._size

    def _align_before(self, align: int, pre_bytes: int) -> None:
        pad = (align - ((self._size + pre_bytes) % align)) % align
        if pad:
            self._push(b"\x00" * pad)

    def _get_or_push_vtable(self, vt_bytes: bytes) -> int:
        vt_off = self._vtables.get(vt_bytes)
        if vt_off is None:
            self._align_before(2, len(vt_bytes))
            vt_off = self._push(vt_bytes)
            self._vtables[vt_bytes] = vt_off
        return vt_off

    def bytes_vec(self, payload: bytes, data_align: int = 16) -> int:
        # Align data start rather than the 4-byte length prefix so mmap/SIMD delegates get aligned tensors.
        self._align_before(data_align, len(payload))
        self._push(payload)
        return self._push(struct.pack("<I", len(payload)))

    def i32_vec(self, values: list[int]) -> int:
        payload = struct.pack(f"<{len(values)}i", *values) if values else b""
        self._align_before(4, len(payload) + 4)
        if payload:
            self._push(payload)
        return self._push(struct.pack("<I", len(values)))

    def str_val(self, text: str) -> int:
        raw = text.encode("utf-8") + b"\x00"
        self._align_before(4, len(raw) + 4)
        self._push(raw)
        return self._push(struct.pack("<I", len(raw) - 1))

    def tbl_vec(self, child_tail_offsets: list[int]) -> int:
        count = len(child_tail_offsets)
        total = 4 + 4 * count
        self._align_before(4, total)
        vec_off = self._size + total
        elem_refs = bytearray()
        for idx, child_off in enumerate(child_tail_offsets):
            slot_off = vec_off - 4 - 4 * idx
            rel = slot_off - child_off
            if rel <= 0:
                raise ValueError(f"Invalid forward offset in table vector: {rel}")
            elem_refs += struct.pack("<I", rel)
        self._push(bytes(elem_refs))
        return self._push(struct.pack("<I", count))

    def table(self, num_slots: int, spec: list[tuple[int, str, int]]) -> int:
        cur = 4
        slot_offsets = [0] * num_slots
        ordered = sorted(spec, key=lambda item: (-self._SLOT_LAYOUT[item[1]][1], item[0]))
        for slot, kind, _ in ordered:
            size, align, _ = self._SLOT_LAYOUT[kind]
            if cur % align:
                cur += align - (cur % align)
            slot_offsets[slot] = cur
            cur += size
        if cur % 4:
            cur += 4 - (cur % 4)
        inline_size = cur

        vt_bytes = struct.pack("<HH", 4 + 2 * num_slots, inline_size) + b"".join(
            struct.pack("<H", off) for off in slot_offsets
        )
        vt_off = self._get_or_push_vtable(vt_bytes)

        self._align_before(4, inline_size)
        tbl_off = self._size + inline_size
        buf = bytearray(inline_size)
        struct.pack_into("<i", buf, 0, vt_off - tbl_off)
        for slot, kind, val in ordered:
            off = slot_offsets[slot]
            _, _, fmt = self._SLOT_LAYOUT[kind]
            if kind == "off":
                rel = (tbl_off - off) - val
                if rel <= 0:
                    raise ValueError(f"Invalid table forward offset: {rel}")
                struct.pack_into("<I", buf, off, rel)
            else:
                struct.pack_into(fmt, buf, off, val)
        self._push(bytes(buf))
        return tbl_off

    def copy_scalar_table(self, reader: _FlatBufferReader, src_tbl: int) -> int:
        vt_pos, inline, _ = reader.vtable(src_tbl)
        vlen = reader.u16(vt_pos)
        vt_bytes = reader.data[vt_pos : vt_pos + vlen]
        vt_off = self._get_or_push_vtable(vt_bytes)

        self._align_before(4, inline)
        tbl_off = self._size + inline
        raw = bytearray(reader.data[src_tbl : src_tbl + inline])
        struct.pack_into("<i", raw, 0, vt_off - tbl_off)
        self._push(bytes(raw))
        return tbl_off

    def finish(self, root_tbl_off: int, file_ident: bytes = _TFLITE_IDENT) -> bytes:
        if len(file_ident) != 4:
            raise ValueError(f"Expected 4-byte file identifier, got {file_ident!r}")
        self._align_before(16, 8)
        total = self._size + 8
        root_pos = total - root_tbl_off
        self._push(struct.pack("<I", root_pos) + file_ident)
        return b"".join(reversed(self._chunks))


def _read_opcode_tuple(reader: _FlatBufferReader, oc_tbl: int) -> tuple[int, int, int]:
    dep_ptr = reader.field_offset(oc_tbl, 0)
    dep = reader.i8(dep_ptr) if dep_ptr else 0
    ver_ptr = reader.field_offset(oc_tbl, 2)
    ver = reader.i32(ver_ptr) if ver_ptr else 1
    ext_ptr = reader.field_offset(oc_tbl, 3)
    ext = reader.i32(ext_ptr) if ext_ptr else dep
    return dep, ver, ext


def _read_tensor_info(reader: _FlatBufferReader, t_tbl: int) -> dict:
    used = set(reader.used_slots(t_tbl))
    unexpected = used - {0, 1, 2, 3}
    if unexpected:
        raise ValueError(f"Unsupported Tensor fields in TFLite model: {sorted(unexpected)}")
    ty_ptr = reader.field_offset(t_tbl, 1)
    buf_ptr = reader.field_offset(t_tbl, 2)
    return {
        "shape": reader.field_i32_vec(t_tbl, 0),
        "type": reader.u8(ty_ptr) if ty_ptr else _TENSOR_FLOAT32,
        "buffer": reader.u32(buf_ptr) if buf_ptr else 0,
        "name": reader.field_str(t_tbl, 3) or "",
    }


def _emit_tensor(fb: _FlatBufferBuilder, shape: list[int], ty: int, buf_idx: int, name: str) -> int:
    name_off = fb.str_val(name)
    shape_off = fb.i32_vec(shape)
    spec: list[tuple[int, str, int]] = [(0, "off", shape_off), (3, "off", name_off)]
    if ty != _TENSOR_FLOAT32:
        spec.append((1, "u8", ty))
    if buf_idx != 0:
        spec.append((2, "u32", buf_idx))
    return fb.table(4, spec)


def _emit_operator(
    fb: _FlatBufferBuilder,
    opcode_idx: int,
    inputs: list[int],
    outputs: list[int],
    opt_type: int = 0,
    opt_off: int = 0,
) -> int:
    ins_off = fb.i32_vec(inputs)
    outs_off = fb.i32_vec(outputs)
    spec: list[tuple[int, str, int]] = [(1, "off", ins_off), (2, "off", outs_off)]
    if opcode_idx != 0:
        spec.append((0, "u32", opcode_idx))
    if opt_type != 0:
        spec.append((3, "u8", opt_type))
        spec.append((4, "off", opt_off))
    return fb.table(5, spec)


def adapt_matting_tflite_to_ailasso(src_bytes: bytes) -> bytes:
    """Wrap MaskGuidedMatting [1,H,W,4]->prob into TfliteAILassoModelVer5 [1,H,W,3]x2->logit."""
    if len(src_bytes) < 16 or src_bytes[4:8] != _TFLITE_IDENT:
        raise ValueError("Source is not a valid TFL3 FlatBuffer")
    r = _FlatBufferReader(src_bytes)
    root = r.u32(0)
    unexpected_model_fields = set(r.used_slots(root)) - {0, 1, 2, 3, 4}
    if unexpected_model_fields:
        raise ValueError(f"Unsupported Model fields: {sorted(unexpected_model_fields)}")
    ver_ptr = r.field_offset(root, 0)
    if (r.u32(ver_ptr) if ver_ptr else 0) != _TFLITE_SCHEMA_VERSION:
        raise ValueError("Unsupported TFLite schema version")

    opcodes = r.field_table_vec(root, 1)
    subgraphs = r.field_table_vec(root, 2)
    buffers = r.field_table_vec(root, 4)
    if len(subgraphs) != 1:
        raise ValueError(f"Expected 1 subgraph, found {len(subgraphs)}")
    sg = subgraphs[0]
    unexpected_sg = set(r.used_slots(sg)) - {0, 1, 2, 3, 4}
    if unexpected_sg:
        raise ValueError(f"Unsupported SubGraph fields: {sorted(unexpected_sg)}")

    src_tensors = r.field_table_vec(sg, 0)
    src_ins = r.field_i32_vec(sg, 1)
    src_outs = r.field_i32_vec(sg, 2)
    src_ops = r.field_table_vec(sg, 3)
    if len(src_ins) != 1 or len(src_outs) != 1 or not src_ops:
        raise ValueError("Expected single-input single-output non-empty subgraph")

    parsed_tensors = [_read_tensor_info(r, t) for t in src_tensors]
    in4_idx = src_ins[0]
    orig_out_idx = src_outs[0]
    in4_shape = parsed_tensors[in4_idx]["shape"]
    if (
        len(in4_shape) != 4
        or in4_shape[0] != 1
        or in4_shape[3] != 4
        or parsed_tensors[in4_idx]["type"] != _TENSOR_FLOAT32
    ):
        raise ValueError(f"Unexpected matting input spec: {parsed_tensors[in4_idx]}")
    height, width = in4_shape[1], in4_shape[2]
    if height <= 0 or width <= 0:
        raise ValueError(f"Invalid matting spatial dims: {in4_shape}")

    # Trailing LOGISTIC turns raw logits into [0,1]; TfliteAILassoModelVer5 runs its own sigmoid.
    last_op = src_ops[-1]
    last_oci = r.u32(r.field_offset(last_op, 0)) if r.field_offset(last_op, 0) else 0
    _, _, last_ext = _read_opcode_tuple(r, opcodes[last_oci])
    last_ins = r.field_i32_vec(last_op, 1)
    last_outs = r.field_i32_vec(last_op, 2)
    if last_ext != _OP_LOGISTIC or len(last_ins) != 1 or last_outs != [orig_out_idx]:
        raise ValueError("Expected trailing LOGISTIC op producing matting output")
    logit_idx = last_ins[0]
    if parsed_tensors[logit_idx]["shape"] != [1, height, width, 1] or parsed_tensors[logit_idx]["type"] != _TENSOR_FLOAT32:
        raise ValueError(f"Unexpected pre-logistic logit tensor: {parsed_tensors[logit_idx]}")
    for op in src_ops[:-1]:
        if logit_idx in r.field_i32_vec(op, 1):
            raise ValueError("Logit tensor has unexpected consumer before trailing LOGISTIC")

    fb = _FlatBufferBuilder()

    raw_buffers = [r.field_u8_vec(bt, 0) for bt in buffers] + [struct.pack("<i", 3)]
    buf_offs = [
        fb.table(1, [(0, "off", fb.bytes_vec(raw, data_align=16))]) if raw else fb.table(1, [])
        for raw in raw_buffers
    ]
    bufs_vec = fb.tbl_vec(buf_offs)

    axis_buf_idx = len(buffers)
    base_n = len(parsed_tensors)
    extra_tensors = [
        ([], _TENSOR_INT32, axis_buf_idx, "yurom_split_axis3"),
        ([1, height, width, 3], _TENSOR_FLOAT32, 0, "ailasso_input_image"),
        ([1, height, width, 3], _TENSOR_FLOAT32, 0, "ailasso_input_mask"),
        ([1, height, width, 1], _TENSOR_FLOAT32, 0, "yurom_b"),
        ([1, height, width, 1], _TENSOR_FLOAT32, 0, "yurom_g"),
        ([1, height, width, 1], _TENSOR_FLOAT32, 0, "yurom_r"),
        ([1, height, width, 1], _TENSOR_FLOAT32, 0, "yurom_m0"),
        ([1, height, width, 1], _TENSOR_FLOAT32, 0, "yurom_m1"),
        ([1, height, width, 1], _TENSOR_FLOAT32, 0, "yurom_m2"),
    ]
    tensor_offs = [
        _emit_tensor(fb, t["shape"], t["type"], t["buffer"], t["name"]) for t in parsed_tensors
    ] + [_emit_tensor(fb, sh, ty, bi, nm) for sh, ty, bi, nm in extra_tensors]
    tensors_vec = fb.tbl_vec(tensor_offs)

    oci_split = len(opcodes)
    oci_concat = len(opcodes) + 1
    op_offs: list[int] = []

    idx_axis = base_n
    idx_img, idx_mask = base_n + 1, base_n + 2
    idx_b, idx_g, idx_r = base_n + 3, base_n + 4, base_n + 5
    idx_m0, idx_m1, idx_m2 = base_n + 6, base_n + 7, base_n + 8

    op_offs.append(_emit_operator(fb, oci_split, [idx_axis, idx_img], [idx_b, idx_g, idx_r], _OPT_SPLIT, fb.table(1, [(0, "i32", 3)])))
    op_offs.append(_emit_operator(fb, oci_split, [idx_axis, idx_mask], [idx_m0, idx_m1, idx_m2], _OPT_SPLIT, fb.table(1, [(0, "i32", 3)])))
    # TfliteAILassoModelVer5 sends normalized BGR + [0, filled_mask, 0]; Matting expects RGB + mask.
    op_offs.append(_emit_operator(fb, oci_concat, [idx_r, idx_g, idx_b, idx_m1], [in4_idx], _OPT_CONCATENATION, fb.table(1, [(0, "i32", 3)])))

    for op in src_ops[:-1]:
        if set(r.used_slots(op)) - {0, 1, 2, 3, 4}:
            raise ValueError("Unsupported custom/mutating Operator fields in source model")
        oci = r.u32(r.field_offset(op, 0)) if r.field_offset(op, 0) else 0
        ins = r.field_i32_vec(op, 1)
        outs = r.field_i32_vec(op, 2)
        oty_ptr = r.field_offset(op, 3)
        oty = r.u8(oty_ptr) if oty_ptr else 0
        if oty not in _SUPPORTED_OPT_TYPES:
            raise ValueError(f"Unsupported BuiltinOptions type {oty}")
        opt_ptr = r.field_offset(op, 4)
        opt_off = 0
        if opt_ptr:
            ot = opt_ptr + r.u32(opt_ptr)
            if oty == _OPT_RESHAPE:
                new_shape = r.field_i32_vec(ot, 0)
                opt_off = fb.table(1, [(0, "off", fb.i32_vec(new_shape))])
            else:
                opt_off = fb.copy_scalar_table(r, ot)
        op_offs.append(_emit_operator(fb, oci, ins, outs, oty, opt_off))

    ops_vec = fb.tbl_vec(op_offs)
    sg_ins = fb.i32_vec([idx_img, idx_mask])
    sg_outs = fb.i32_vec([logit_idx])
    sg_name = fb.str_val(r.field_str(sg, 4) or "main_graph")
    sg_off = fb.table(
        5,
        [(0, "off", tensors_vec), (1, "off", sg_ins), (2, "off", sg_outs), (3, "off", ops_vec), (4, "off", sg_name)],
    )
    sgs_vec = fb.tbl_vec([sg_off])

    oc_offs: list[int] = []
    for oc in opcodes:
        if set(r.used_slots(oc)) - {0, 2, 3}:
            raise ValueError("Unsupported custom OperatorCode in source model")
        dep, ver, ext = _read_opcode_tuple(r, oc)
        spec: list[tuple[int, str, int]] = []
        if dep != 0:
            spec.append((0, "i8", dep))
        if ver != 1:
            spec.append((2, "i32", ver))
        if ext != 0:
            spec.append((3, "i32", ext))
        oc_offs.append(fb.table(4, spec))
    for code in (_OP_SPLIT, _OP_CONCATENATION):
        oc_offs.append(fb.table(4, [(0, "i8", code if code < 127 else 127), (3, "i32", code)]))
    ocs_vec = fb.tbl_vec(oc_offs)

    desc_off = fb.str_val("YuROM AILasso v5.0 adapter over Samsung AILassoMatting v7.0")
    root_off = fb.table(
        5,
        [(0, "u32", _TFLITE_SCHEMA_VERSION), (1, "off", ocs_vec), (2, "off", sgs_vec), (3, "off", desc_off), (4, "off", bufs_vec)],
    )
    return fb.finish(root_off, _TFLITE_IDENT)


def inspect_tflite_summary(tflite_bytes: bytes) -> dict:
    """Inspect a TFL3 FlatBuffer's IO tensors, operator count, and 16-byte buffer alignment."""
    if len(tflite_bytes) < 16 or tflite_bytes[4:8] != _TFLITE_IDENT:
        raise ValueError("Invalid TFL3 FlatBuffer header")
    r = _FlatBufferReader(tflite_bytes)
    root = r.u32(0)
    ver_ptr = r.field_offset(root, 0)
    opcodes = r.field_table_vec(root, 1)
    sgs = r.field_table_vec(root, 2)
    buffers = r.field_table_vec(root, 4)
    sg = sgs[0]
    tensors = [_read_tensor_info(r, t) for t in r.field_table_vec(sg, 0)]
    ops = r.field_table_vec(sg, 3)

    misaligned = 0
    nonempty = 0
    for bt in buffers:
        dp = r.field_offset(bt, 0)
        if dp:
            dv = dp + r.u32(dp)
            n = r.u32(dv)
            if n > 0:
                nonempty += 1
                if (dv + 4) % 16 != 0:
                    misaligned += 1

    def _op_code(op_tbl: int) -> int:
        oci = r.u32(r.field_offset(op_tbl, 0)) if r.field_offset(op_tbl, 0) else 0
        return _read_opcode_tuple(r, opcodes[oci])[2]

    return {
        "schema_version": r.u32(ver_ptr) if ver_ptr else 0,
        "subgraphs": len(sgs),
        "inputs": [
            {
                "index": idx,
                "name": tensors[idx]["name"],
                "type": _TENSOR_TYPE_NAMES.get(tensors[idx]["type"], tensors[idx]["type"]),
                "shape": tensors[idx]["shape"],
            }
            for idx in r.field_i32_vec(sg, 1)
        ],
        "outputs": [
            {
                "index": idx,
                "name": tensors[idx]["name"],
                "type": _TENSOR_TYPE_NAMES.get(tensors[idx]["type"], tensors[idx]["type"]),
                "shape": tensors[idx]["shape"],
            }
            for idx in r.field_i32_vec(sg, 2)
        ],
        "num_ops": len(ops),
        "first_op_codes": [_op_code(op) for op in ops[:3]],
        "last_op_code": _op_code(ops[-1]) if ops else None,
        "nonempty_buffers": nonempty,
        "misaligned_16b_buffers": misaligned,
    }


def _write_bytes_preserving_meta(
    target: Path,
    payload: bytes,
    *,
    label: bytes = r8_apps.SYSTEM_FILE_SELINUX,
) -> bool:
    sha = hashlib.sha256(payload).hexdigest()
    if target.is_file() and digest(target) == sha:
        r8_apps._apply_system_meta(target, 0o644, label)
        return False
    tmp = target.with_name(f".{target.name}.tmp")
    tmp.write_bytes(payload)
    r8_apps._apply_system_meta(tmp, 0o644, label)
    os.replace(tmp, target)
    return True


def patch_srib_cnn_snap_open(system_dir: Path) -> dict:
    """Rewrite SRIBSnapWrapper::OpenSNAP vtable slot +0xd0 (OpenV5) to +0x48 (OpenV3) for S10 SNAP HIDL."""
    system_dir = Path(system_dir)
    target = system_dir / SRIB_CNN_INTERFACE_REL
    _safe(target, system_dir)
    if not target.is_file():
        raise FileNotFoundError(f"Missing target shared library: {target}")

    data = target.read_bytes()
    orig_cnt = data.count(SRIB_SNAP_OPENV5_ORIG)
    patch_cnt = data.count(SRIB_SNAP_OPENV3_PATCH)
    if patch_cnt == 1 and orig_cnt == 0:
        _write_bytes_preserving_meta(target, data, label=SYSTEM_LIB_SELINUX)
        return {
            "path": str(target),
            "changed": False,
            "status": "already_patched",
            "sha256": digest(target),
        }
    if orig_cnt == 1 and patch_cnt == 0:
        patched = data.replace(SRIB_SNAP_OPENV5_ORIG, SRIB_SNAP_OPENV3_PATCH, 1)
        _write_bytes_preserving_meta(target, patched, label=SYSTEM_LIB_SELINUX)
        return {
            "path": str(target),
            "changed": True,
            "status": "patched",
            "sha256": digest(target),
        }
    raise ValueError(
        f"Unexpected SRIBSnapWrapper::OpenSNAP pattern counts in {target}: orig={orig_cnt}, patched={patch_cnt}"
    )


def install_ailasso_model_bundle(
    system_dir: Path,
    *,
    source_model_rel: str = AILASSO_MATTING_MODEL_REL,
) -> dict:
    """Stage /system/etc/ailasso/db/{ailasso.info,ailasso.tflite} for Photo Assist AI Eraser."""
    system_dir = Path(system_dir)
    src_model = system_dir / source_model_rel
    _safe(src_model, system_dir)
    if not src_model.is_file():
        raise FileNotFoundError(f"Missing source matting model: {src_model}")

    dst_dir = system_dir / AILASSO_DIR_REL
    dst_info = system_dir / AILASSO_INFO_REL
    dst_model = system_dir / AILASSO_MODEL_REL
    _safe(dst_info, system_dir)
    _safe(dst_model, system_dir)

    r8_apps._ensure_dir_labeled(dst_dir, system_dir)

    info_changed = False
    if not dst_info.is_file() or dst_info.read_text(encoding="utf-8") != AILASSO_INFO_PAYLOAD:
        r8_apps._write_text_preserving_meta(dst_info, AILASSO_INFO_PAYLOAD)
        info_changed = True

    model_payload = adapt_matting_tflite_to_ailasso(src_model.read_bytes())
    summary = inspect_tflite_summary(model_payload)
    model_changed = _write_bytes_preserving_meta(dst_model, model_payload)

    return {
        "changed": info_changed or model_changed,
        "info_changed": info_changed,
        "model_changed": model_changed,
        "info_path": str(dst_info),
        "model_path": str(dst_model),
        "model_sha256": digest(dst_model),
        "model_bytes": dst_model.stat().st_size,
        "summary": summary,
    }


def inspect_system_status(system_dir: Path) -> dict:
    """Read-only inspection of Bug #1 and Bug #2 state inside an extracted system tree."""
    system_dir = Path(system_dir)
    fw_jar = system_dir / FRAMEWORK_REL
    _safe(fw_jar, system_dir)
    if not fw_jar.is_file():
        raise FileNotFoundError(f"Missing framework archive: {fw_jar}")

    with zipfile.ZipFile(fw_jar) as zf:
        dex_entries = [n for n in zf.namelist() if re.fullmatch(r"classes\d*\.dex", n)]
        by_entry: dict[str, list[tuple[str, str]]] = {}
        for owner, tag in PHOTOREMASTER_BIND_SPECS:
            matches = [n for n in dex_entries if owner in set(dex_classes(zf.read(n)))]
            if len(matches) != 1:
                raise ValueError(f"Expected owner {owner} in 1 DEX of {fw_jar.name}, found {matches}")
            by_entry.setdefault(matches[0], []).append((owner, tag))

    owner_status: dict[str, dict[str, object]] = {}
    with tempfile.TemporaryDirectory(prefix="s10-pa-check-") as tmp:
        tmp_dir = Path(tmp)
        for entry, items in sorted(by_entry.items()):
            smali_dir = tmp_dir / entry.replace(".", "_")
            subprocess.run(
                ["baksmali", "d", "--debug-info", "false", "-l", "-j", "8", "-o", str(smali_dir), f"{fw_jar}/{entry}"],
                check=True,
                capture_output=True,
                text=True,
            )
            for owner, tag in items:
                sfile = smali_dir / (owner[1:-1] + ".smali")
                text = sfile.read_text(encoding="utf-8")
                patched = len(list(_patched_bind_pattern(owner, tag).finditer(text))) == 1
                if not patched and len(list(_bind_pattern(owner, tag).finditer(text))) != 1:
                    raise ValueError(f"Unexpected bind() smali state in {owner}")
                owner_status[owner] = {"dex": entry, "patched": patched}

    dst_info = system_dir / AILASSO_INFO_REL
    dst_model = system_dir / AILASSO_MODEL_REL
    src_model = system_dir / AILASSO_MATTING_MODEL_REL
    info_matches = dst_info.is_file() and dst_info.read_text(encoding="utf-8") == AILASSO_INFO_PAYLOAD
    expected_model_sha = (
        hashlib.sha256(adapt_matting_tflite_to_ailasso(src_model.read_bytes())).hexdigest()
        if src_model.is_file()
        else None
    )
    model_matches = (
        dst_model.is_file()
        and expected_model_sha is not None
        and digest(dst_model) == expected_model_sha
    )
    srib_so = system_dir / SRIB_CNN_INTERFACE_REL
    _safe(srib_so, system_dir)
    srib_present = srib_so.is_file()
    srib_patched = False
    if srib_present:
        srib_data = srib_so.read_bytes()
        orig_cnt = srib_data.count(SRIB_SNAP_OPENV5_ORIG)
        patch_cnt = srib_data.count(SRIB_SNAP_OPENV3_PATCH)
        if patch_cnt == 1 and orig_cnt == 0:
            srib_patched = True
        elif not (orig_cnt == 1 and patch_cnt == 0):
            raise ValueError(
                f"Unexpected SRIBSnapWrapper::OpenSNAP pattern counts in {srib_so}: orig={orig_cnt}, patched={patch_cnt}"
            )

    all_fw_patched = all(v["patched"] for v in owner_status.values())
    if all_fw_patched and info_matches and model_matches and srib_patched:
        status = "patched"
    elif (
        not any(v["patched"] for v in owner_status.values())
        and not dst_info.is_file()
        and not dst_model.is_file()
        and not srib_patched
    ):
        status = "unpatched"
    else:
        status = "partial"

    return {
        "status": status,
        "framework_jar": str(fw_jar),
        "framework_owners": owner_status,
        "source_matting_present": src_model.is_file(),
        "ailasso_info_present": dst_info.is_file(),
        "ailasso_info_matches": info_matches,
        "ailasso_model_present": dst_model.is_file(),
        "ailasso_model_matches": model_matches,
        "srib_cnn_snap_present": srib_present,
        "srib_cnn_snap_patched": srib_patched,
    }


def configure(
    checkout: Path,
    system_dir: Path,
    *,
    zipalign_bin: Path | None = None,
) -> dict:
    """Apply Photo Assist AI Eraser bundle + Create bindService freeze fixes."""
    checkout = Path(checkout)
    system_dir = Path(system_dir)
    _assert_writable_system(checkout, system_dir)

    resolved_zipalign = Path(zipalign_bin) if zipalign_bin is not None else (checkout / ZIPALIGN_REL)
    if not resolved_zipalign.is_file():
        raise FileNotFoundError(f"Missing zipalign tool: {resolved_zipalign}")

    fw_report = patch_framework_photoremaster_bind(system_dir, zipalign_bin=resolved_zipalign)
    ailasso_report = install_ailasso_model_bundle(system_dir)
    srib_report = patch_srib_cnn_snap_open(system_dir)
    return {
        "framework_photoremaster_bind": fw_report,
        "ailasso_bundle": ailasso_report,
        "srib_cnn_snap_open": srib_report,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--system", type=Path, required=True)
    parser.add_argument("--zipalign", type=Path)
    parser.add_argument("--check", action="store_true", help="Inspect without writing")
    args = parser.parse_args(argv)
    if args.check:
        report = inspect_system_status(args.system)
    else:
        report = configure(args.checkout, args.system, zipalign_bin=args.zipalign)
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
