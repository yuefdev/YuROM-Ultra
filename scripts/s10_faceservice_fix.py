#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Fix com.samsung.faceservice native SIGSEGV on Exynos 9820 without touching BioFaceService.

Root cause in R37 r7 `system/lib64/libImageCropper.camera.samsung.so`:
  1. `ICEDetectorModel::initialize` (0xb83d4) calls `sr::TFLiteInterpreter::loadModel()` (0xd54ac)
     to load `/system/saiv/imageCropper/sce_detector_cnn.tflite`.
  2. When the model is missing on S10/Exynos 9820, `TfLiteModelCreateFromFile` returns NULL and
     `TFLiteInterpreter::m_interpreter` (`[this + 0x60]`) stays NULL.
  3. At 0xb88c0..0xb88c4, `ICEDetectorModel::initialize` only checks `cbz x8, 0xb8930` on the
     non-null `shared_ptr<sr::TFLiteInterpreter>` wrapper instead of checking `[x8, #0x60]`,
     wrongly reporting init success (0). Later `TFLiteInterpreter::setInputData` (0xd5e00)
     passes NULL to `TfLiteInterpreterGetInputTensor`, crashing with SIGSEGV at 0x18.
  4. Replacing the redundant duplicate `__strrchr_chk` call in 0xb88c8..0xb88f8 with a NULL check
     on `[x8, #0x60]` causes `ICEDetectorModel::initialize` to return 1 -> `ICEEngineImpl::initialize`
     returns false -> `VZImageCropper_init` calls `deinit()` and returns 0L, which Java and
     all native JNI entrypoints handle cleanly with zero crashes.

`BioFaceService` (Face Unlock) is never modified.
"""
from __future__ import annotations

import argparse
import errno
import hashlib
import os
import shutil
import struct
import subprocess
import sys
from pathlib import Path

LIB_IMAGE_CROPPER_REL = "lib64/libImageCropper.camera.samsung.so"
BIO_FACE_APK_REL = "priv-app/BioFaceService/BioFaceService.apk"

EXPECTED_FILE_SIZE = 901784
BASELINE_SHA256 = "e5ab1aa650369208dd8113292c05f18313881196530425a637923f1e1ca55914"

PATCH_OFFSET = 0xB88C0
# Original 15 instructions at 0xb88c0..0xb88fc:
#   b88c0: ldr x8, [x19]
#   b88c4: cbz x8, 0xb8930
#   b88c8..b88dc: first __strrchr_chk(ICEDetectorModel.cpp, '/') + cbz x0, 0xb8964
#   b88e0..b88f0: duplicate __strrchr_chk(ICEDetectorModel.cpp, '/')
#   b88f4: add x4, x0, #1
#   b88f8: b 0xb896c
ORIGINAL_INSNS = (
    0xF9400268,
    0xB4000368,
    0xF0FFFC20,
    0x910EB000,
    0x528005E1,
    0x52800C62,
    0x94007666,
    0xB4000440,
    0xF0FFFC20,
    0x910EB000,
    0x528005E1,
    0x52800C62,
    0x94007660,
    0x91000404,
    0x1400001D,
)

# Patched 15 instructions at 0xb88c0..0xb88fc:
#   b88c0: ldr x8, [x19]            ; TFLiteInterpreter*
#   b88c4: cbz x8, 0xb8930
#   b88c8: ldr x8, [x8, #0x60]      ; TfLiteInterpreter* m_interpreter
#   b88cc: cbz x8, 0xb8930
#   b88d0: adrp x0, 0x3f000         ; page 0xb8000 -> 0x3f000 (unchanged)
#   b88d4: add x0, x0, #0x3ac
#   b88d8: mov w1, #0x2f
#   b88dc: mov w2, #0x63
#   b88e0: bl 0xd6270               ; __strrchr_chk@plt
#   b88e4: cbz x0, 0xb8964
#   b88e8: add x4, x0, #1
#   b88ec: b 0xb896c
#   b88f0..b88f8: nop; nop; nop
PATCHED_INSNS = (
    0xF9400268,
    0xB4000368,
    0xF9403108,
    0xB4000328,
    0xF0FFFC20,
    0x910EB000,
    0x528005E1,
    0x52800C62,
    0x94007664,
    0xB4000400,
    0x91000404,
    0x14000020,
    0xD503201F,
    0xD503201F,
    0xD503201F,
)

ORIGINAL_BYTES = b"".join(struct.pack("<I", insn) for insn in ORIGINAL_INSNS)
PATCHED_BYTES = b"".join(struct.pack("<I", insn) for insn in PATCHED_INSNS)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def patch_libimagecropper_bytes(data: bytes) -> tuple[bytes, bool]:
    """Apply the m_interpreter NULL guard to `libImageCropper.camera.samsung.so` bytes.

    Returns (new_bytes, changed). Idempotent when already patched.
    """
    if len(data) != EXPECTED_FILE_SIZE:
        raise ValueError(
            f"Unexpected libImageCropper size {len(data)} (expected {EXPECTED_FILE_SIZE})"
        )
    window = data[PATCH_OFFSET : PATCH_OFFSET + len(ORIGINAL_BYTES)]
    if window == PATCHED_BYTES:
        return data, False
    if window != ORIGINAL_BYTES:
        raise ValueError(
            f"Unexpected instruction sequence at 0x{PATCH_OFFSET:x}: {window.hex()}"
        )
    digest = _sha256_bytes(data)
    if digest != BASELINE_SHA256:
        raise ValueError(
            f"libImageCropper SHA-256 mismatch: {digest} != {BASELINE_SHA256}"
        )
    patched = bytearray(data)
    patched[PATCH_OFFSET : PATCH_OFFSET + len(PATCHED_BYTES)] = PATCHED_BYTES
    return bytes(patched), True


def _verify_disassembly(so_path: Path) -> None:
    objdump = shutil.which("aarch64-linux-gnu-objdump") or shutil.which("llvm-objdump")
    if not objdump:
        return
    out = subprocess.check_output(
        [objdump, "-d", "--start-address=0xb88c0", "--stop-address=0xb88fc", str(so_path)],
        text=True,
    )
    # Collapse tabs/multiple spaces and unify decimal #96 vs hex #0x60
    norm_lines = [
        " ".join(ln.replace("#0x60]", "#96]").split())
        for ln in out.splitlines()
    ]
    joined = "\n".join(norm_lines)
    required_snippets = (
        "b88c0: f9400268 ldr x8, [x19]",
        "b88c4: b4000368 cbz x8, 0xb8930",
        "b88c8: f9403108 ldr x8, [x8, #96]",
        "b88cc: b4000328 cbz x8, 0xb8930",
        "b88e0: 94007664 bl 0xd6270",
        "b88e4: b4000400 cbz x0, 0xb8964",
        "b88ec: 14000020 b 0xb896c",
    )
    joined_hex_norm = (
        joined.replace(" b8930", " 0xb8930")
        .replace(" d6270", " 0xd6270")
        .replace(" b8964", " 0xb8964")
        .replace(" b896c", " 0xb896c")
    )
    for token in required_snippets:
        if token not in joined_hex_norm:
            raise RuntimeError(f"Disassembly check missing {token!r} in:\n{out}")


def apply_to_so(so_path: Path, verify_asm: bool = True) -> dict:
    """Patch `libImageCropper.camera.samsung.so` in place preserving mode/ownership/SELinux label."""
    if not so_path.is_file():
        raise FileNotFoundError(f"Missing target library: {so_path}")

    raw = so_path.read_bytes()
    before_sha = _sha256_bytes(raw)
    patched, changed = patch_libimagecropper_bytes(raw)
    after_sha = _sha256_bytes(patched)

    if changed:
        ref_label = None
        if hasattr(os, "getxattr"):
            try:
                ref_label = os.getxattr(so_path, "security.selinux")
            except OSError:
                ref_label = None
        tmp = so_path.with_name(f".{so_path.name}.tmp")
        tmp.write_bytes(patched)
        if os.name == "posix" and os.geteuid() == 0:
            os.chown(tmp, 0, 0)
        os.chmod(tmp, 0o644)
        if ref_label is not None and hasattr(os, "setxattr"):
            try:
                os.setxattr(tmp, "security.selinux", ref_label)
            except OSError as exc:
                if exc.errno not in (errno.ENOTSUP, errno.EOPNOTSUPP):
                    raise
        os.replace(tmp, so_path)

    if verify_asm:
        _verify_disassembly(so_path)

    return {
        "path": str(so_path),
        "changed": changed,
        "bytes": len(patched),
        "baseline_sha256": BASELINE_SHA256,
        "before_sha256": before_sha,
        "after_sha256": after_sha,
        "patch_offset_hex": f"0x{PATCH_OFFSET:x}",
    }


def configure(checkout: Path, system_dir: Path, vendor_dir: Path | None = None) -> dict:
    """Apply FaceService libImageCropper fix to an unpacked `/system` directory."""
    _ = checkout, vendor_dir
    so_path = system_dir / LIB_IMAGE_CROPPER_REL
    result = apply_to_so(so_path, verify_asm=True)

    bio_apk = system_dir / BIO_FACE_APK_REL
    result["bio_face_present"] = bio_apk.is_file()
    if bio_apk.is_file():
        result["bio_face_sha256"] = _sha256_bytes(bio_apk.read_bytes())
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--system-dir", type=Path, help="Path to /system directory")
    group.add_argument("--so-path", type=Path, help="Direct path to libImageCropper.camera.samsung.so")
    parser.add_argument("--no-objdump", action="store_true", help="Skip objdump verification")
    args = parser.parse_args(argv)

    if args.system_dir is not None:
        res = configure(Path(__file__).resolve().parents[1], args.system_dir)
    else:
        res = apply_to_so(args.so_path, verify_asm=not args.no_objdump)
    print(res)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
