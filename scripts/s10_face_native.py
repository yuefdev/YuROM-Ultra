# SPDX-License-Identifier: GPL-3.0-or-later
"""A process-private stock native ABI for the legacy face daemon.

Both AHandler's object layout and IGraphicBufferConsumer's vtable changed in
the donor. Keep the complete shipped dependency closure together, rather than
mixing either ABI or changing the common libraries used by the rest of Android.
The private Binder client adapts ServiceManager transaction IDs and the wire
encoding of stability levels to SDK 37, retaining the stock validation checks.
"""

from pathlib import Path
import hashlib
import re
import struct
import subprocess
import tempfile

CLIENT = "lib64/libFaceService.so"
ORIGINAL = "lib64/libstagefright_foundation.so"
# The system linker namespace permits descendants of lib64/hw, but its
# lib64 search path alone does not permit arbitrary subdirectories.
DIRECTORY = "lib64/hw/s10face"
PRIVATE = DIRECTORY + "/libstagefright_foundation.so"
INIT = "etc/init/faced.rc"
ROOTS = ("bin/faced", "lib64/hw/face.default.so", CLIENT)
ENVIRONMENT = "    setenv LD_LIBRARY_PATH /system/lib64/s10face"
RUNTIME_PATH = "/system/lib64/hw/s10face"
BIONIC = {"libc.so", "libm.so", "libdl.so", "libdl_android.so"}
BINDER = "lib64/libbinder.so"
DONOR_BINDER_SHA256 = "aee2861c3a3b0aec1614928af32c57d68e9cd6d6ae863c24dd90d1d8b34856a8"
# Method, stock file offset, stock transaction, SDK 37 transaction, donor offset.
# These are MOV W1 immediates immediately before BpBinder::transact, not vtables.
SERVICE_MANAGER_CODES = (
    ("checkService", 0x7c3a0, 2, 3, 0xaa57c),
    ("addService", 0x7c60c, 3, 5, 0x90868),
    ("listServices", 0x7c828, 4, 6, 0x79124),
    ("registerForNotifications", 0x7cabc, 5, 7, 0x784d4),
    ("unregisterForNotifications", 0x7cd54, 6, 8, 0x78720),
    ("isDeclared", 0x7cf68, 7, 9, 0x761fc),
    ("getDeclaredInstances", 0x7d188, 8, 10, 0x77620),
    ("updatableViaApex", 0x7d3a0, 9, 11, 0x788b8),
    ("registerClientCallback", 0x7d65c, 10, 14, 0x78168),
    ("tryUnregisterService", 0x7d884, 11, 15, 0x78f8c),
    ("getServiceDebugInfo", 0x7da80, 12, 16, 0x79450),
)
# SDK 31 Category uses level << 24 | version; SDK 37 sends the level directly.
# This leaf trampoline accepts only declared wire levels (or the null level),
# then tail-calls the unchanged stock setRepr checks. It uses existing zero
# padding in the final executable page, without changing page permissions.
STABILITY_CODEC_ADDRESS = 0x84170
STABILITY_CODEC = bytes.fromhex(
    "3f000071e00000543f0c0071a00000543f300071600000543ffc007181000054"
    "211c0853210000320efcff17e0070132c0035fd6"
)
SOURCE_HASHES = {
    CLIENT: "dafe3837b9e909bc196c2dae93624211859103d9171dabe7fec15357709fde17",
    ORIGINAL: "b9435d3e8bf076e1d3c2478edd624be959feb4c871d8e78d46316c494bbd96d2",
    BINDER: "4db09dc724753387641252b2f15e096a14a14e245c83acd38e335095f451cda8",
}


def patch_service_manager(data: bytes) -> bytes:
    if hashlib.sha256(data).hexdigest() != SOURCE_HASHES[BINDER]:
        raise ValueError("Unexpected stock Binder input")
    patched = bytearray(data)
    for name, offset, before, after, _ in SERVICE_MANAGER_CODES:
        expected = 0x52800001 | (before << 5)
        if struct.unpack_from("<I", data, offset)[0] != expected:
            raise ValueError(f"Unexpected ServiceManager instruction: {name}")
        struct.pack_into("<I", patched, offset, 0x52800001 | (after << 5))
    return bytes(patched)


def patch_binder(data: bytes) -> bytes:
    patched = bytearray(patch_service_manager(data))
    start, size = STABILITY_CODEC_ADDRESS, len(STABILITY_CODEC)
    if data[start:start + size] != bytes(size) or start // 4096 != (start + size - 1) // 4096:
        raise ValueError("Unexpected Binder executable padding")
    changes = {
        0x511b0: (0xaa0003f4, 0x53187c14),  # mov x20,x0 -> lsr w20,w0,#24
        0x51384: (0x9400c793, 0x94000000 | ((start - 0x51384) // 4)),
    }
    for offset, (before, after) in changes.items():
        if struct.unpack_from("<I", data, offset)[0] != before:
            raise ValueError("Unexpected Binder stability call site")
        struct.pack_into("<I", patched, offset, after)
    phoff = struct.unpack_from("<Q", data, 32)[0]
    phsize, phcount = struct.unpack_from("<HH", data, 54)
    segments = 0
    for index in range(phcount):
        offset = phoff + index * phsize
        segment = struct.unpack_from("<IIQQQQQQ", data, offset)
        if segment[:2] == (1, 5) and segment[2:6] == (0x3c000, 0x3c000, 0x3c000, 0x48170):
            if segment[6:] != (0x48170, 0x1000):
                raise ValueError("Unexpected Binder executable segment")
            struct.pack_into("<QQ", patched, offset + 32, segment[5] + size, segment[6] + size)
            segments += 1
    shoff = struct.unpack_from("<Q", data, 40)[0]
    shsize, shcount = struct.unpack_from("<HH", data, 58)
    sections = 0
    for index in range(shcount):
        offset = shoff + index * shsize
        section = struct.unpack_from("<IIQQQQIIQQ", data, offset)
        if section[1:6] == (1, 6, 0x81f10, 0x81f10, 0x2260):
            struct.pack_into("<Q", patched, offset + 32, section[5] + size)
            sections += 1
    if (segments, sections) != (1, 1):
        raise ValueError("Unexpected Binder executable layout")
    patched[start:start + size] = STABILITY_CODEC
    return bytes(patched)


def verify_platform_binder(system: Path) -> None:
    data = (system / BINDER).read_bytes()
    if hashlib.sha256(data).hexdigest() != DONOR_BINDER_SHA256:
        raise ValueError("Unsupported platform Binder protocol for the private face runtime")
    for name, _, _, transaction, offset in SERVICE_MANAGER_CODES:
        if struct.unpack_from("<I", data, offset)[0] != 0x52800001 | (transaction << 5):
            raise ValueError(f"Unexpected platform ServiceManager instruction: {name}")


def needed(path: Path) -> list[str]:
    result = subprocess.run(["readelf", "--dynamic", "--wide", str(path)], check=True,
                            capture_output=True, text=True)
    return re.findall(r"Shared library: \[([^]]+)\]", result.stdout)


def code_sections(data: bytes) -> list[bytes]:
    offset = struct.unpack_from("<Q", data, 40)[0]
    width, count = struct.unpack_from("<HH", data, 58)
    sections = [struct.unpack_from("<IIQQQQIIQQ", data, offset + i * width) for i in range(count)]
    # Instructions and packed Android relocations must not change or be reindexed.
    return sorted(data[s[4]:s[4] + s[5]] for s in sections if s[2] & 4 or s[1] in (0x60000002, 0x6fffff00))


def symbol_indices(path: Path) -> list[list[str]]:
    text = subprocess.run(["readelf", "--dyn-syms", "--wide", str(path)], check=True,
                          capture_output=True, text=True).stdout
    return [line.split()[7:] for line in text.splitlines() if re.match(r"^\s*\d+:", line)]


def build(stock: Path) -> dict[str, bytes]:
    for rel, expected in SOURCE_HASHES.items():
        if hashlib.sha256((stock / rel).read_bytes()).hexdigest() != expected:
            raise ValueError(f"Unexpected stock face native input: {rel}")
    queue = [stock / rel for rel in ROOTS]
    visited = set()
    sources = {}
    while queue:
        path = queue.pop()
        if path.name in visited:
            continue
        visited.add(path.name)
        if path.parent == stock / "lib64":
            sources[DIRECTORY + "/" + path.name] = path
        for name in needed(path):
            if name in BIONIC:
                continue  # Never replace the current runtime linker or Bionic.
            if Path(name).name != name:
                raise ValueError(f"Unexpected native dependency path: {name}")
            dependency = stock / "lib64" / name
            if not dependency.is_file():
                raise ValueError(f"Missing stock face runtime dependency: {name}")
            queue.append(dependency)
    if len(sources) != 67:
        raise ValueError(f"Unexpected stock face dependency closure: {len(sources)}")
    sources.update({rel: stock / rel for rel in ROOTS[:2]})
    payloads = {CLIENT: (stock / CLIENT).read_bytes()}
    with tempfile.TemporaryDirectory(prefix="s10-face-runpath-") as td:
        for rel, source in sources.items():
            output = Path(td) / "native.elf"
            original = source.read_bytes()
            compatible = patch_binder(original) if source == stock / BINDER else original
            output.write_bytes(compatible)
            # Domain transitions may sanitise LD_LIBRARY_PATH. Absolute RUNPATHs
            # are part of each trusted ELF, including the dlopened hardware HAL.
            subprocess.run(["patchelf", "--page-size", "4096", "--set-rpath", RUNTIME_PATH, str(output)],
                           check=True, capture_output=True, text=True)
            payload = output.read_bytes()
            if code_sections(payload) != code_sections(compatible) or symbol_indices(output) != symbol_indices(source):
                raise ValueError(f"Face RUNPATH patch changed code or relocation indices: {rel}")
            payloads[rel] = payload
    return payloads


def init_payload(system: Path) -> bytes:
    text = (system / INIT).read_text()
    anchor = "service faced /system/bin/faced\n"
    if text.count(anchor) != 1 or len(re.findall(r"(?m)^service ", text)) != 1:
        raise ValueError("Unexpected faced init service")
    overrides = re.findall(r"(?m)^\s*setenv LD_LIBRARY_PATH[^\n]*", text)
    if overrides and (len(overrides) != 1 or overrides[0].strip() != ENVIRONMENT.strip()):
        raise ValueError("Unrecognised faced library-path override")
    if overrides:
        text = text.replace(ENVIRONMENT + "\n", "", 1)
    return text.encode()


def verify(system: Path, stock: Path) -> None:
    verify_platform_binder(system)
    for rel, expected in build(stock).items():
        if (system / rel).read_bytes() != expected:
            raise ValueError(f"Face private runtime differs from the stock input: {rel}")
    if init_payload(system) != (system / INIT).read_bytes():
        raise ValueError("Private face init service is incomplete")
