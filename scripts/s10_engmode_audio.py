#!/usr/bin/env python3
"""Patch lib.engmode.samsung.so ISehEngmode binder calls and libaudiopolicymanagerdefault.so VOICE_TX null deref."""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import subprocess
import tempfile
from typing import Any
import xml.etree.ElementTree as ET

ENGMODE_REL_64 = Path("lib64/lib.engmode.samsung.so")
ENGMODE_REL_32 = Path("lib/lib.engmode.samsung.so")
AUDIOPOLICY_REL_64 = Path("lib64/libaudiopolicymanagerdefault.so")
FLOATING_FEATURE_REL = Path("etc/floating_feature.xml")

ENGMODE_SERVICE_BYTES = b"vendor.samsung.hardware.security.engmode.ISehEngmode/default\x00"
VOICE_TX_BYTES = b"VOICE_TX\x00"
AUDIOPOLICY_STOCK_SHA256 = "51a39bd6a3bac07753717faa13fa4e733db481e79fa718a72383ff02d6d574e1"

# AArch64 `mov x0, xzr` (0xAA1F03E0) in little-endian.
MOV_X0_XZR_WORD = 0xAA1F03E0
MOV_X0_XZR_BYTES = MOV_X0_XZR_WORD.to_bytes(4, "little")

INSN_RE = re.compile(r"^\s*([0-9a-fA-F]+):\s+([0-9a-fA-F]{8})\s+(.*)$")
FUNC_RE = re.compile(r"^[0-9a-fA-F]+\s+<([^>]+)>:\s*$")
ADRP_RE = re.compile(r"^adrp\s+(x\d+),\s*(0x[0-9a-fA-F]+|[0-9a-fA-F]+)\b")
ADD_IMM_RE = re.compile(r"^add\s+(x\d+),\s*(x\d+),\s*#(0x[0-9a-fA-F]+|\d+)\b")
BL_TARGET_RE = re.compile(r"^bl\s+(?:0x)?[0-9a-fA-F]+\s+<([^>]+)>\s*$")
CBNZ_W0_RE = re.compile(r"^cbnz\s+w0,\s*(?:0x)?([0-9a-fA-F]+)\b")
B_TARGET_RE = re.compile(r"^b\s+(?:0x)?([0-9a-fA-F]+)\b")

TOOL_CANDIDATES = (
    Path("/opt/s10-toolchains/clang-r547379/bin/llvm-objdump"),
)


def _find_llvm_objdump(checkout: Path) -> Path:
    candidates = [
        *TOOL_CANDIDATES,
        checkout / "out" / "host-tools" / "llvm-objdump",
    ]
    which = shutil.which("llvm-objdump")
    if which:
        candidates.append(Path(which))
    for cand in candidates:
        if cand.is_file():
            return cand
    raise FileNotFoundError("llvm-objdump binary not found in toolchain or PATH")


def _parse_elf64_aarch64_sections(data: bytes) -> dict[str, tuple[int, int, int]]:
    """Return {section_name: (sh_addr, sh_offset, sh_size)} for an AArch64 ELF64 binary."""
    if len(data) < 64 or data[:4] != b"\x7fELF":
        raise ValueError("Not a valid ELF binary")
    if data[4] != 2 or data[5] != 1:
        raise ValueError(f"Unsupported ELF class/endianness: class={data[4]} data={data[5]}")
    (e_machine,) = struct.unpack_from("<H", data, 18)
    if e_machine != 183:
        raise ValueError(f"Expected AArch64 EM_AARCH64 (183), got e_machine={e_machine}")

    (e_shoff,) = struct.unpack_from("<Q", data, 40)
    e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", data, 58)
    if e_shoff == 0 or e_shentsize < 64 or e_shnum == 0 or e_shstrndx >= e_shnum:
        raise ValueError("Invalid ELF64 section header table")

    str_hdr_off = e_shoff + e_shstrndx * e_shentsize
    _, _, _, _, shstr_off, shstr_size = struct.unpack_from("<IIQQQQ", data, str_hdr_off)
    shstr = data[shstr_off : shstr_off + shstr_size]

    sections: dict[str, tuple[int, int, int]] = {}
    for idx in range(e_shnum):
        hdr_off = e_shoff + idx * e_shentsize
        sh_name, _, _, sh_addr, sh_offset, sh_size = struct.unpack_from("<IIQQQQ", data, hdr_off)
        end = shstr.find(b"\x00", sh_name)
        name = shstr[sh_name:end].decode("ascii", errors="replace") if end >= 0 else ""
        if name:
            sections[name] = (sh_addr, sh_offset, sh_size)
    return sections


def _va_to_file_offset(sections: dict[str, tuple[int, int, int]], sec_name: str, va: int, size: int = 4) -> int:
    if sec_name not in sections:
        raise ValueError(f"Missing ELF section {sec_name}")
    sh_addr, sh_offset, sh_size = sections[sec_name]
    if va < sh_addr or va + size > sh_addr + sh_size:
        raise ValueError(f"VA 0x{va:x} outside {sec_name} [0x{sh_addr:x}, 0x{sh_addr + sh_size:x})")
    return va - sh_addr + sh_offset


def _run_objdump(llvm_objdump: Path, binary: Path, *args: str) -> str:
    proc = subprocess.run(
        [str(llvm_objdump), "-d", *args, str(binary)],
        check=False,
        text=True,
        capture_output=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"llvm-objdump failed on {binary}: {proc.stderr.strip()}")
    return proc.stdout


def _atomic_write_preserve(path: Path, payload: bytes) -> None:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"Expected regular file, got mode {oct(info.st_mode)}: {path}")
    xattrs: list[tuple[str, bytes]] = []
    if hasattr(os, "listxattr"):
        try:
            for attr in os.listxattr(path):
                xattrs.append((attr, os.getxattr(path, attr)))
        except OSError:
            xattrs = []

    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=path.parent, prefix=f"{path.name}.patch.", delete=False
        ) as tmp:
            temp_path = Path(tmp.name)
            tmp.write(payload)
            tmp.flush()
            os.fchmod(tmp.fileno(), stat.S_IMODE(info.st_mode))
            os.fsync(tmp.fileno())
        for attr, val in xattrs:
            try:
                os.setxattr(temp_path, attr, val)
            except OSError:
                pass
        os.replace(temp_path, path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def _iter_section_instructions(disasm: str, section_name: str = ".text"):
    """Yield (va, raw_hex, asm_text, func_name) for every instruction in `section_name`."""
    in_section = False
    func_name = ""
    target_header = f"Disassembly of section {section_name}:"
    for line in disasm.splitlines():
        stripped = line.strip()
        if stripped.startswith("Disassembly of section "):
            in_section = stripped == target_header
            continue
        if not in_section:
            continue
        fm = FUNC_RE.match(stripped)
        if fm:
            func_name = fm.group(1)
            continue
        im = INSN_RE.match(line)
        if im:
            yield int(im.group(1), 16), im.group(2).lower(), im.group(3).strip(), func_name


def _verify_engmode_post_patch(
    so_path: Path,
    llvm_objdump: Path,
    patched_vas: list[int],
    expected_from_binder: int,
) -> None:
    disasm = _run_objdump(llvm_objdump, so_path, "--section=.text")
    insns = list(_iter_section_instructions(disasm, ".text"))
    remaining = [(va, asm) for va, _, asm, _ in insns if "AServiceManager_getService" in asm]
    if remaining:
        raise RuntimeError(
            f"AServiceManager_getService reference(s) remain in {so_path} .text: {remaining[:5]}"
        )
    by_va = {va: (raw_hex, asm) for va, raw_hex, asm, _ in insns}
    for va in patched_vas:
        entry = by_va.get(va)
        if entry is None:
            raise RuntimeError(f"Patched VA 0x{va:x} missing from .text disassembly of {so_path}")
        raw_hex, asm = entry
        if raw_hex != f"{MOV_X0_XZR_WORD:08x}" or not re.match(r"^mov\s+x0,\s*xzr\b", asm):
            raise RuntimeError(
                f"Expected `mov x0, xzr` at 0x{va:x} in {so_path}, found `{raw_hex} {asm}`"
            )
    from_binder_count = sum(1 for _, _, asm, _ in insns if "ISehEngmode10fromBinder" in asm)
    if from_binder_count != expected_from_binder:
        raise RuntimeError(
            f"ISehEngmode::fromBinder call count changed unexpectedly: {from_binder_count} vs {expected_from_binder}"
        )


def patch_engmode_library(system_dir: Path, llvm_objdump: Path) -> dict[str, Any]:
    """Patch all AServiceManager_getService@plt callsites in lib.engmode.samsung.so to `mov x0, xzr`."""
    lib32_path = system_dir / ENGMODE_REL_32
    if lib32_path.exists() or lib32_path.is_symlink():
        dis32 = _run_objdump(llvm_objdump, lib32_path, "--section=.text")
        if "AServiceManager_getService" in dis32:
            raise RuntimeError(
                f"Unexpected 32-bit {lib32_path} contains AServiceManager_getService calls; add 32-bit handler"
            )

    so_path = system_dir / ENGMODE_REL_64
    if not so_path.is_file():
        raise FileNotFoundError(f"Missing required library: {so_path}")

    raw = bytearray(so_path.read_bytes())
    sections = _parse_elf64_aarch64_sections(raw)
    if ".rodata" not in sections:
        raise ValueError(f"Missing .rodata section in {so_path}")
    ro_addr, ro_off, ro_size = sections[".rodata"]
    rodata = bytes(raw[ro_off : ro_off + ro_size])
    if ENGMODE_SERVICE_BYTES not in rodata:
        raise ValueError(f"ISehEngmode service descriptor not found in .rodata of {so_path}")

    disasm = _run_objdump(llvm_objdump, so_path, "--section=.text")
    insns = list(_iter_section_instructions(disasm, ".text"))
    from_binder_indices = [i for i, (_, _, asm, _) in enumerate(insns) if "ISehEngmode10fromBinder" in asm]
    if not from_binder_indices:
        raise ValueError(f"No ISehEngmode::fromBinder callsites found in {so_path}")

    callsites: list[tuple[int, str]] = []
    for idx, (va, raw_hex, asm, _) in enumerate(insns):
        if "<AServiceManager_getService@plt>" not in asm:
            continue
        m = BL_TARGET_RE.match(asm)
        if not m or m.group(1) != "AServiceManager_getService@plt":
            raise ValueError(f"Unexpected instruction referencing AServiceManager_getService at 0x{va:x}: {asm}")
        window = insns[idx + 1 : idx + 10]
        if not any("ISehEngmode10fromBinder" in w_asm for _, _, w_asm, _ in window):
            raise ValueError(
                f"AServiceManager_getService@plt at 0x{va:x} not paired with ISehEngmode::fromBinder"
            )
        callsites.append((va, raw_hex))

    if not callsites:
        # Verify idempotency: no AServiceManager_getService calls remain in .text and mov x0, xzr precedes fromBinder.
        unpatched_refs = [va for va, _, asm, _ in insns if "AServiceManager_getService" in asm]
        if unpatched_refs:
            raise RuntimeError(f"Unexpected AServiceManager_getService references at {unpatched_refs}")
        mov_preceded = all(
            any(
                insns[j][1] == f"{MOV_X0_XZR_WORD:08x}"
                for j in range(max(0, fb_idx - 10), fb_idx)
            )
            for fb_idx in from_binder_indices
        )
        if not mov_preceded:
            raise ValueError(
                f"{so_path} has 0 AServiceManager_getService@plt callsites but lacks `mov x0, xzr` before fromBinder"
            )
        return {
            "path": str(so_path),
            "present_32bit": bool(lib32_path.exists() or lib32_path.is_symlink()),
            "patched_sites": 0,
            "verified_sites": len(from_binder_indices),
            "already_patched": True,
            "changed": False,
        }

    patched_vas: list[int] = []
    for va, raw_hex in callsites:
        file_off = _va_to_file_offset(sections, ".text", va, 4)
        expected_bytes = int(raw_hex, 16).to_bytes(4, "little")
        actual_bytes = bytes(raw[file_off : file_off + 4])
        if actual_bytes != expected_bytes:
            raise ValueError(
                f"Instruction mismatch at 0x{va:x} (off 0x{file_off:x}) in {so_path}: "
                f"got {actual_bytes.hex()}, expected {expected_bytes.hex()}"
            )
        raw[file_off : file_off + 4] = MOV_X0_XZR_BYTES
        patched_vas.append(va)

    _atomic_write_preserve(so_path, bytes(raw))
    _verify_engmode_post_patch(so_path, llvm_objdump, patched_vas, len(from_binder_indices))

    return {
        "path": str(so_path),
        "present_32bit": bool(lib32_path.exists() or lib32_path.is_symlink()),
        "patched_sites": len(patched_vas),
        "verified_sites": len(from_binder_indices),
        "patched_vas": [f"0x{va:x}" for va in patched_vas],
        "already_patched": False,
        "changed": True,
    }


def _find_voice_tx_branch(
    insns: list[tuple[int, str, str, str]],
    raw: bytes,
    sections: dict[str, tuple[int, int, int]],
) -> tuple[int, str, str]:
    """Locate the branch right after `strcmp(..., "VOICE_TX")` inside AudioPolicyManager::getOutputForAttrInt."""
    ro_addr, ro_off, ro_size = sections[".rodata"]
    in_fn = [item for item in insns if "AudioPolicyManager" in item[3] and "getOutputForAttrInt" in item[3]]
    if not in_fn:
        raise ValueError("AudioPolicyManager::getOutputForAttrInt not found in disassembly")

    adrp_pages: dict[str, int] = {}
    matches: list[tuple[int, str, str]] = []
    for idx, (va, raw_hex, asm, _) in enumerate(in_fn):
        m_adrp = ADRP_RE.match(asm)
        if m_adrp:
            adrp_pages[m_adrp.group(1)] = int(m_adrp.group(2), 16)
            continue
        m_add = ADD_IMM_RE.match(asm)
        if m_add:
            dst, src, imm_tok = m_add.group(1), m_add.group(2), m_add.group(3)
            if src in adrp_pages:
                target_va = adrp_pages[src] + int(imm_tok, 0)
                if ro_addr <= target_va <= ro_addr + ro_size - len(VOICE_TX_BYTES):
                    ro_file_off = target_va - ro_addr + ro_off
                    if raw[ro_file_off : ro_file_off + len(VOICE_TX_BYTES)] == VOICE_TX_BYTES:
                        # Look ahead within 4 instructions for `bl <strcmp@plt>` then immediately the branch.
                        for j in range(idx + 1, min(idx + 5, len(in_fn) - 1)):
                            _, _, j_asm, _ = in_fn[j]
                            m_bl = BL_TARGET_RE.match(j_asm)
                            if m_bl and m_bl.group(1) == "strcmp@plt":
                                b_va, b_hex, b_asm, _ = in_fn[j + 1]
                                matches.append((b_va, b_hex, b_asm))
                                break
                adrp_pages[dst] = target_va
            continue

    if len(matches) != 1:
        raise ValueError(
            f"Expected 1 VOICE_TX strcmp branch in getOutputForAttrInt, found {len(matches)}: {matches}"
        )
    return matches[0]


def _encode_aarch64_b(src_va: int, dst_va: int) -> tuple[int, bytes]:
    delta = dst_va - src_va
    if delta % 4 != 0 or delta < -0x8000000 or delta >= 0x8000000:
        raise ValueError(f"Unconditional branch 0x{src_va:x} -> 0x{dst_va:x} out of AArch64 B range")
    word = 0x14000000 | ((delta >> 2) & 0x03FFFFFF)
    return word, word.to_bytes(4, "little")


def patch_audiopolicy_library(system_dir: Path, llvm_objdump: Path) -> dict[str, Any]:
    """Patch VOICE_TX `cbnz w0, target` in libaudiopolicymanagerdefault.so to unconditional `b target`."""
    so_path = system_dir / AUDIOPOLICY_REL_64
    if not so_path.is_file():
        raise FileNotFoundError(f"Missing required library: {so_path}")

    raw_bytes = so_path.read_bytes()
    sha256_before = hashlib.sha256(raw_bytes).hexdigest()
    raw = bytearray(raw_bytes)
    sections = _parse_elf64_aarch64_sections(raw)
    if ".rodata" not in sections:
        raise ValueError(f"Missing .rodata section in {so_path}")

    disasm = _run_objdump(llvm_objdump, so_path, "--section=.text")
    insns = list(_iter_section_instructions(disasm, ".text"))
    b_va, b_hex, b_asm = _find_voice_tx_branch(insns, raw, sections)
    file_off = _va_to_file_offset(sections, ".text", b_va, 4)

    m_b = B_TARGET_RE.match(b_asm)
    if m_b:
        dst_va = int(m_b.group(1), 16)
        _, expected_b_bytes = _encode_aarch64_b(b_va, dst_va)
        if bytes(raw[file_off : file_off + 4]) != expected_b_bytes:
            raise ValueError(f"Unexpected bytes at already-patched 0x{b_va:x} in {so_path}")
        return {
            "path": str(so_path),
            "sha256_before": sha256_before,
            "file_offset": f"0x{file_off:x}",
            "target_va": f"0x{dst_va:x}",
            "already_patched": True,
            "changed": False,
        }

    m_cbnz = CBNZ_W0_RE.match(b_asm)
    if not m_cbnz:
        raise ValueError(
            f"Expected `cbnz w0, ...` or `b ...` after VOICE_TX strcmp at 0x{b_va:x}, got `{b_asm}`"
        )
    dst_va = int(m_cbnz.group(1), 16)
    expected_cbnz = int(b_hex, 16).to_bytes(4, "little")
    actual_bytes = bytes(raw[file_off : file_off + 4])
    if actual_bytes != expected_cbnz:
        raise ValueError(
            f"Instruction mismatch at 0x{b_va:x} (off 0x{file_off:x}) in {so_path}: "
            f"got {actual_bytes.hex()}, expected {expected_cbnz.hex()}"
        )

    b_word, b_bytes = _encode_aarch64_b(b_va, dst_va)
    raw[file_off : file_off + 4] = b_bytes
    _atomic_write_preserve(so_path, bytes(raw))

    verify_dis = _run_objdump(
        llvm_objdump,
        so_path,
        f"--start-address=0x{b_va:x}",
        f"--stop-address=0x{b_va + 4:x}",
    )
    verify_insns = list(_iter_section_instructions(verify_dis, ".text"))
    if len(verify_insns) != 1:
        raise RuntimeError(f"Post-patch disassembly check failed at 0x{b_va:x} in {so_path}")
    v_va, v_hex, v_asm, _ = verify_insns[0]
    m_vb = B_TARGET_RE.match(v_asm)
    if v_va != b_va or v_hex != f"{b_word:08x}" or not m_vb or int(m_vb.group(1), 16) != dst_va:
        raise RuntimeError(
            f"Post-patch verification failed at 0x{b_va:x}: got `{v_hex} {v_asm}`, expected `b 0x{dst_va:x}`"
        )

    return {
        "path": str(so_path),
        "sha256_before": sha256_before,
        "sha256_after": hashlib.sha256(bytes(raw)).hexdigest(),
        "file_offset": f"0x{file_off:x}",
        "target_va": f"0x{dst_va:x}",
        "patched_bytes": b_bytes.hex(),
        "already_patched": False,
        "changed": True,
    }


def inspect_voice_tx_routing(system_dir: Path, vendor_dir: Path | None) -> dict[str, Any]:
    """Check floating_feature VOICE_TX flag and whether vendor audio XMLs expose any VOICE_TX / TELEPHONY_TX route."""
    ff_path = system_dir / FLOATING_FEATURE_REL
    ff_value: str | None = None
    if ff_path.is_file():
        tree = ET.parse(ff_path)
        node = tree.getroot().find("./SEC_FLOATING_FEATURE_AUDIO_SUPPORT_VOICE_TX_FOR_INCALL_MUSIC")
        if node is not None and node.text is not None:
            ff_value = node.text.strip()

    route_hits: list[str] = []
    vendor_xml_checked = False
    if vendor_dir is not None and (vendor_dir / "etc").is_dir():
        vendor_xml_checked = True
        for xml_path in sorted((vendor_dir / "etc").glob("*audio*.xml")):
            text = xml_path.read_text(encoding="utf-8", errors="ignore")
            if any(tok in text for tok in ("VOICE_TX", "TELEPHONY_TX", "0x10000", "incall_music", "Incall_Music")):
                route_hits.append(xml_path.name)

    return {
        "floating_feature_voice_tx": ff_value,
        "vendor_xml_checked": vendor_xml_checked,
        "vendor_voice_tx_routes": route_hits,
        "hal_uplink_needs_dual_audio_bypass": bool(vendor_xml_checked and not route_hits),
    }


def configure(checkout: Path, system_dir: Path, vendor_dir: Path | None = None) -> dict[str, Any]:
    """Apply native library fixes for engmode binder polling and Text Call audioserver SIGSEGV."""
    checkout = Path(checkout)
    system_dir = Path(system_dir)
    vendor_path = Path(vendor_dir) if vendor_dir is not None else None
    llvm_objdump = _find_llvm_objdump(checkout)

    engmode_result = patch_engmode_library(system_dir, llvm_objdump)
    audio_result = patch_audiopolicy_library(system_dir, llvm_objdump)
    voice_tx_status = inspect_voice_tx_routing(system_dir, vendor_path)
    return {
        "engmode": engmode_result,
        "audiopolicy": audio_result,
        "voice_tx_routing": voice_tx_status,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--system-dir", type=Path, required=True)
    parser.add_argument("--vendor-dir", type=Path, default=None)
    args = parser.parse_args(argv)
    result = configure(args.checkout, args.system_dir, args.vendor_dir)
    print(
        f"engmode={result['engmode']['patched_sites']} patched "
        f"(verified={result['engmode']['verified_sites']}, 32bit={result['engmode']['present_32bit']}); "
        f"audiopolicy changed={result['audiopolicy']['changed']} "
        f"off={result['audiopolicy']['file_offset']} -> {result['audiopolicy']['target_va']}; "
        f"voice_tx_ff={result['voice_tx_routing']['floating_feature_voice_tx']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
