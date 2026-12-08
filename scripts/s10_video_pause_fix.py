#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Patch system/lib64/libstagefright.so for R37 R9 video pause/resume timestamp continuity.

Root cause:
    Samsung Camera records video via ``MediaRecorder`` (``VIDEO_SOURCE_SURFACE``),
    which routes ``pause()`` / ``resume()`` through Samsung's
    ``StagefrightRecorder::setSourcePause(bool)``. Unlike the generic AOSP path,
    ``setSourcePause`` never calls ``setInputBufferTimeOffset(-pausedDurationUs)``;
    instead it passes ``kKeyTime`` (monotonic microseconds) into
    ``AudioSource::semPause`` / ``semResume`` (handled properly by
    ``TimestampHelper``) and into ``MediaCodecSource::semPause`` / ``semResume``.

    ``MediaCodecSource::semPause`` forwards ``kKeyTime`` to ``onPause(timeUs)`` and
    ``MediaCodecSource::semResume`` forwards ``kKeyTime`` through ``onStart(meta)``
    to ``resume(timeUs)``, emitting ``"drop-start-time-us" = timeUs >= 0`` to
    ``ACodec::setSurfaceParameters`` -> ``OMX`` ``GraphicBufferSource::setSuspend``.
    In S10's 32-bit vendor blob ``libstagefright_bufferqueue_helper_vendor.so``,
    ``GraphicBufferSource::setSuspend(suspend, timeUs)`` ONLY tracks
    ``mPauseStartTimeNs`` and accumulates ``mPauseAdjTimeNs`` (subtracted in
    ``calculateCodecTimestamp_l``) when ``timeUs == -1LL``. Passing ``timeUs >= 0``
    pushes onto ``mActionQueue`` instead, leaving ``mPauseAdjTimeNs == 0`` so video
    PTS jumps across pauses while audio remains continuous (frozen-frame playback).

Fix:
    In ``MediaCodecSource::semPause`` and ``MediaCodecSource::onStart`` (the
    ``mStarted == 1`` resume branch invoked by ``semResume``), pass ``-1LL`` for
    video pause/resume timestamps while leaving ``AudioSource`` and direct
    ``MediaCodec`` ``"drop-start-time-us"`` callers untouched.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import stat
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable


LIB_STAGEFRIGHT_REL = Path("lib64/libstagefright.so")
EXPECTED_FILE_SIZE = 2709920
BASELINE_SHA256 = "22f6983fbfddfaf16734c2f4ccb9d5954c77509c98170db23dc3efb7a6e2d4cd"


@dataclass(frozen=True)
class PatchHunk:
    """Single contiguous in-place machine-code patch inside libstagefright.so."""

    name: str
    file_offset: int
    original: bytes
    patched: bytes
    asm_range: tuple[int, int]
    expected_asm_patterns: tuple[str, ...]


# Verified against R8 and R9 SM-G970F/SM-G973F/SM-G975F system/lib64/libstagefright.so
# (PT_LOAD .text has file offset == virtual address: 0x0b8000 -> 0x0b8000).
PATCH_HUNKS: tuple[PatchHunk, ...] = (
    PatchHunk(
        name="onstart_resume_pass_minus_one",
        file_offset=0x1E5B88,
        # 0x1e5b88: ldur x1, [x29, #-8]  ->  mov x1, #-1
        original=bytes.fromhex("a1835ff8"),
        patched=bytes.fromhex("01008092"),
        asm_range=(0x1E5B80, 0x1E5B94),
        expected_asm_patterns=(
            r"1e5b88:\s+92800001\s+mov\s+x1,\s+#0xffffffffffffffff",
            r"1e5b90:\s+94022fd8\s+bl\s+",
        ),
    ),
    PatchHunk(
        name="sem_pause_null_meta",
        file_offset=0x1E7144,
        # 0x1e7144: str x8, [sp] ; cbz x19, 0x1e7184  ->  str xzr, [sp] ; b 0x1e7184
        # Skipping 0x1e714c..0x1e7180 avoids incStrong on a null RefBase slot.
        original=bytes.fromhex("e80300f9f30100b4"),
        patched=bytes.fromhex("ff0300f90f000014"),
        asm_range=(0x1E7140, 0x1E7150),
        expected_asm_patterns=(
            r"1e7144:\s+f90003ff\s+str\s+xzr,\s+\[sp\]",
            r"1e7148:\s+1400000f\s+b\s+1e7184",
        ),
    ),
)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def inspect_libstagefright_bytes(data: bytes) -> str:
    """Return ``'patched'`` or ``'unpatched'``, raising ValueError on mismatch."""
    if len(data) != EXPECTED_FILE_SIZE:
        raise ValueError(
            f"Unexpected libstagefright.so size {len(data)} (expected {EXPECTED_FILE_SIZE})"
        )

    all_patched = True
    all_original = True
    for hunk in PATCH_HUNKS:
        end = hunk.file_offset + len(hunk.original)
        slice_bytes = data[hunk.file_offset : end]
        if slice_bytes != hunk.patched:
            all_patched = False
        if slice_bytes != hunk.original:
            all_original = False

    if all_patched:
        return "patched"
    if all_original:
        actual_sha = _sha256(data)
        if actual_sha != BASELINE_SHA256:
            raise ValueError(
                f"Baseline SHA-256 mismatch for libstagefright.so: {actual_sha} != {BASELINE_SHA256}"
            )
        return "unpatched"

    details = ", ".join(
        f"{h.name}@0x{h.file_offset:x}={data[h.file_offset : h.file_offset + len(h.original)].hex()}"
        for h in PATCH_HUNKS
    )
    raise ValueError(f"Unexpected bytes in libstagefright.so patch window: {details}")


def patch_libstagefright_bytes(data: bytes) -> tuple[bytes, bool]:
    """Apply the pause/resume timestamp fix in-memory, returning ``(bytes, changed)``."""
    state = inspect_libstagefright_bytes(data)
    if state == "patched":
        return data, False

    buf = bytearray(data)
    for hunk in PATCH_HUNKS:
        end = hunk.file_offset + len(hunk.patched)
        buf[hunk.file_offset : end] = hunk.patched
    return bytes(buf), True


def _find_objdump() -> str:
    tool = shutil.which("aarch64-linux-gnu-objdump")
    if not tool:
        raise RuntimeError("aarch64-linux-gnu-objdump not found in PATH")
    return tool


def _verify_disassembly(so_path: Path, hunks: Iterable[PatchHunk] = PATCH_HUNKS) -> None:
    objdump = _find_objdump()
    for hunk in hunks:
        start, stop = hunk.asm_range
        out = subprocess.check_output(
            [
                objdump,
                "-d",
                f"--start-address=0x{start:x}",
                f"--stop-address=0x{stop:x}",
                str(so_path),
            ],
            text=True,
        )
        for pattern in hunk.expected_asm_patterns:
            if not re.search(pattern, out):
                raise RuntimeError(
                    f"Disassembly check failed for {hunk.name} in {so_path}: "
                    f"missing /{pattern}/\n{out}"
                )


def _write_preserving_attrs(target: Path, content: bytes) -> None:
    st = os.stat(target)
    mode = stat.S_IMODE(st.st_mode) or 0o644
    selinux_ctx: bytes | None = None
    if hasattr(os, "getxattr"):
        try:
            selinux_ctx = os.getxattr(target, "security.selinux")
        except OSError:
            selinux_ctx = None

    fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), prefix=f".{target.name}.")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, mode)
        if os.geteuid() == 0:
            os.chown(tmp_path, 0, 0)
        if selinux_ctx is not None and hasattr(os, "setxattr"):
            try:
                os.setxattr(tmp_path, "security.selinux", selinux_ctx)
            except OSError:
                pass
        os.replace(tmp_path, target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def apply_to_so(so_path: Path, verify_asm: bool = True, dry_run: bool = False) -> dict[str, object]:
    """Patch ``so_path`` in place (or report status when ``dry_run=True``)."""
    raw = so_path.read_bytes()
    sha_before = _sha256(raw)

    if dry_run:
        state = inspect_libstagefright_bytes(raw)
        if state == "patched" and verify_asm:
            _verify_disassembly(so_path)
        return {
            "so_path": str(so_path),
            "size": len(raw),
            "status": state,
            "changed": False,
            "sha256_before": sha_before,
            "sha256_after": sha_before,
            "hunks": [h.name for h in PATCH_HUNKS],
        }

    patched, changed = patch_libstagefright_bytes(raw)
    if changed:
        _write_preserving_attrs(so_path, patched)
    if verify_asm:
        _verify_disassembly(so_path)

    return {
        "so_path": str(so_path),
        "size": len(patched),
        "status": "patched",
        "changed": changed,
        "sha256_before": sha_before,
        "sha256_after": _sha256(patched),
        "hunks": [h.name for h in PATCH_HUNKS],
    }


def configure(
    checkout: Path,
    system_dir: Path,
    vendor_dir: Path | None = None,
    verify_asm: bool = True,
    dry_run: bool = False,
) -> dict[str, object]:
    """Apply video pause/resume fix to ``<system_dir>/lib64/libstagefright.so``."""
    del checkout, vendor_dir
    so_path = system_dir / LIB_STAGEFRIGHT_REL
    if not so_path.is_file():
        raise FileNotFoundError(f"Missing target library: {so_path}")
    return apply_to_so(so_path, verify_asm=verify_asm, dry_run=dry_run)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Fix S10 One UI 9 MediaCodecSource pause/resume timestamp continuity."
    )
    parser.add_argument("--system-dir", type=Path, help="Path to extracted /system tree")
    parser.add_argument("--so-path", type=Path, help="Direct path to lib64/libstagefright.so")
    parser.add_argument("--checkout", type=Path, default=Path("."))
    parser.add_argument("--no-verify-asm", action="store_true", help="Skip objdump check")
    parser.add_argument("--check", action="store_true", help="Read-only check without modifying files")
    args = parser.parse_args(argv)

    verify_asm = not args.no_verify_asm
    if args.so_path is not None:
        report = apply_to_so(args.so_path, verify_asm=verify_asm, dry_run=args.check)
    elif args.system_dir is not None:
        report = configure(args.checkout, args.system_dir, verify_asm=verify_asm, dry_run=args.check)
    else:
        parser.error("Provide either --system-dir or --so-path")

    print(
        f"s10_video_pause_fix: status={report['status']} changed={report['changed']} "
        f"size={report['size']} sha256={report['sha256_after']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
