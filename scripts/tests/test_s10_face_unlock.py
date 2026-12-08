#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Real copied-artifact regression tests for the S10 legacy face adapter."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import s10_face_unlock as face
import s10_hw_and_apps as hw
from s10_models import digest
from s10_face_host import PROTOCOL_HARNESS, RUNTIME_SOURCES

REFERENCE = ROOT / face.READ_ONLY_REL
STOCK = ROOT / face.STOCK_REL


def snapshot(root: Path) -> dict:
    result = {}
    for p in root.rglob("*"):
        s = p.lstat()
        result[str(p.relative_to(root))] = (s.st_mode, s.st_size, s.st_mtime_ns, s.st_ino)
    return result


def stage_face_slice(candidate: Path, destination: Path) -> tuple[Path, Path]:
    system, vendor = destination / "system", destination / "vendor"
    system.mkdir(); vendor.mkdir()
    for partition, source, rels in (
        (system, candidate / "tree/system", (
            "build.prop", face.APK_REL, face.ENROL_UI_REL, face.SERVICES_REL, "framework/framework.jar",
            "etc/permissions/biofaceservice.xml", "etc/selinux",
            face.PRELOAD_ALLOWLIST_REL,
            face.native.CLIENT, face.native.ORIGINAL,
            face.native.INIT, "bin/faced", "lib64/hw/face.default.so",
            "lib64/libgui.so", face.native.BINDER,
            "system_ext/etc/selinux", "product/etc/selinux",
        )),
        (vendor, candidate / "vendor", ("build.prop", "etc/selinux")),
    ):
        for rel in rels:
            target = partition / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(["cp", "-a", str(source / rel), str(target)], check=True)
            if target.suffix in (".jar", ".apk"):
                if digest(target) != digest(source / rel):
                    raise AssertionError(f"Staged archive differs from its read-only source: {rel}")
                with zipfile.ZipFile(target) as z:
                    bad = z.testzip()
                    if bad is not None:
                        raise AssertionError(f"Corrupt staged archive member: {rel}:{bad}")
    return system, vendor


class NativeFoundationTests(unittest.TestCase):
    def test_binder_wire_codec_preserves_checks_levels_and_executable_page_permissions(self) -> None:
        original = (STOCK / face.native.BINDER).read_bytes()
        patched = face.native.patch_binder(original)
        self.assertEqual(len(patched), len(original))
        self.assertEqual(patched[0x75870:0x75bac], original[0x75870:0x75bac])
        phoff = struct.unpack_from("<Q", original, 32)[0]
        width, count = struct.unpack_from("<HH", original, 54)
        for index in range(count):
            before = struct.unpack_from("<IIQQQQQQ", original, phoff + index * width)
            after = struct.unpack_from("<IIQQQQQQ", patched, phoff + index * width)
            self.assertEqual(before[:5], after[:5])
            self.assertEqual(before[7], after[7])
            for field in (5, 6):
                self.assertEqual((before[field] + 4095) // 4096, (after[field] + 4095) // 4096)
        self.assertEqual(struct.unpack_from("<I", patched, 0x511b0)[0], 0x53187c14)
        call = struct.unpack_from("<I", patched, 0x51384)[0]
        self.assertEqual(call >> 26, 0x25)  # BL, retaining the caller's return address.
        self.assertEqual(0x51384 + (call & 0x3ffffff) * 4, face.native.STABILITY_CODEC_ADDRESS)

        # Interpret only the trampoline's exact AArch64 instruction vocabulary.
        # Invalid high bits must not be truncated into an accepted stability.
        for level in (*range(256), 256, 0x8000000c, 0xffffffff):
            pc, value, equal, error = 0, level, False, None
            for _ in range(16):
                word = struct.unpack_from("<I", face.native.STABILITY_CODEC, pc)[0]
                if word & 0xffc003ff == 0x7100003f:  # cmp w1,#imm12
                    equal = value == (word >> 10) & 0xfff
                elif word & 0xff000010 == 0x54000000:  # b.eq / b.ne
                    self.assertIn(word & 15, (0, 1))
                    if equal == ((word & 15) == 0):
                        pc += ((word >> 5) & 0x7ffff) * 4
                        continue
                elif word == 0x53081c21:  # lsl w1,w1,#24
                    value = (value << 24) & 0xffffffff
                elif word == 0x32000021:  # orr w1,w1,#1
                    value |= 1
                elif word >> 26 == 5:  # Tail-call the original validated setRepr.
                    delta = ((word & 0x3ffffff) ^ 0x2000000) - 0x2000000
                    self.assertEqual(face.native.STABILITY_CODEC_ADDRESS + pc + delta * 4, 0x831d0)
                    self.assertIn(level, (0, 3, 12, 63))
                    self.assertEqual(value, (level << 24) | 1)
                    break
                elif word == 0x320107e0:
                    error = 0x80000001
                elif word == 0xd65f03c0:
                    self.assertNotIn(level, (0, 3, 12, 63))
                    self.assertEqual(error, 0x80000001)
                    break
                else:
                    self.fail(f"Unexpected stability codec instruction: {word:#x}")
                pc += 4
            else:
                self.fail("Stability codec did not terminate")

    def test_private_binder_changes_only_verified_service_manager_transaction_ids(self) -> None:
        original = (STOCK / face.native.BINDER).read_bytes()
        donor = (REFERENCE / "tree/system" / face.native.BINDER).read_bytes()
        face.native.verify_platform_binder(REFERENCE / "tree/system")
        expected = bytearray(original)
        self.assertEqual(len(face.native.SERVICE_MANAGER_CODES), 11)
        for name, offset, before, after, donor_offset in face.native.SERVICE_MANAGER_CODES:
            self.assertEqual(struct.unpack_from("<I", original, offset)[0], 0x52800001 | (before << 5), name)
            self.assertEqual(struct.unpack_from("<I", donor, donor_offset)[0], 0x52800001 | (after << 5), name)
            struct.pack_into("<I", expected, offset, 0x52800001 | (after << 5))
        self.assertEqual(face.native.patch_service_manager(original), bytes(expected))
        with self.assertRaisesRegex(ValueError, "stock Binder"):
            face.native.patch_service_manager(original[:-1] + bytes([original[-1] ^ 1]))
        with tempfile.TemporaryDirectory(prefix="s10-face-binder-negative-") as td:
            system = Path(td)
            (system / face.native.BINDER).parent.mkdir()
            (system / face.native.BINDER).write_bytes(original)
            with self.assertRaisesRegex(ValueError, "Unsupported platform Binder"):
                face.native.verify_platform_binder(system)

    def test_all_private_elf_search_paths_use_the_permitted_hardware_namespace(self) -> None:
        self.assertEqual(face.native.DIRECTORY, "lib64/hw/s10face")
        self.assertEqual(face.native.RUNTIME_PATH, "/system/lib64/hw/s10face")
        with tempfile.TemporaryDirectory(prefix="s10-face-namespace-") as td:
            elf = Path(td) / "native.elf"
            for rel, data in face.native.build(STOCK).items():
                if rel == face.native.CLIENT:
                    continue  # The public client remains byte-for-byte stock.
                elf.write_bytes(data)
                self.assertEqual(face._run(["patchelf", "--print-rpath", elf]).stdout.strip(),
                                 face.native.RUNTIME_PATH, rel)

    def test_private_runtime_preserves_code_except_verified_ipc_ids_and_never_replaces_bionic(self) -> None:
        payloads = face.native.build(STOCK)
        self.assertEqual(payloads, face.native.build(STOCK))
        self.assertEqual(len(payloads), 70)
        for rel, data in payloads.items():
            self.assertNotIn(Path(rel).name, face.native.BIONIC)
            original = STOCK / rel if rel in face.native.ROOTS else STOCK / "lib64" / Path(rel).name
            compatible = original.read_bytes()
            if original == STOCK / face.native.BINDER:
                compatible = face.native.patch_binder(compatible)
            self.assertEqual(face.native.code_sections(data), face.native.code_sections(compatible))
            if rel not in face.native.ROOTS:
                self.assertTrue(rel.startswith(face.native.DIRECTORY + "/"))


class BinaryManifestTests(unittest.TestCase):
    def test_two_unit_lengths_round_trip_at_boundaries(self) -> None:
        for utf8, lengths in ((True, (0, 127, 128, 255, 256, 513, 32767)),
                              (False, (0, 32767, 32768, 65535, 65536))):
            for length in lengths:
                raw = face.BinaryManifest._encode_length(length, utf8)
                self.assertEqual(face.BinaryManifest._length(raw, 0, utf8), (length, len(raw)))
        with self.assertRaises(ValueError):
            face.BinaryManifest._length(b"\x80", 0, True)

    def test_invalid_binary_xml_is_rejected(self) -> None:
        for raw in (b"", b"text xml", struct.pack("<HHIHHI", 3, 8, 16, 1, 28, 100)):
            with self.assertRaises(ValueError):
                face.BinaryManifest(raw)

    def test_real_manifest_preserves_identity_and_is_idempotent(self) -> None:
        with zipfile.ZipFile(STOCK / face.APK_REL) as z:
            raw = z.read("AndroidManifest.xml")
        original = face.BinaryManifest(raw)
        # Exercise UTF-8 multi-byte lengths and astral UTF-16 unit lengths even
        # if the shipped manifest happens to use only short ASCII strings.
        original.string("s10-" + "é" * 270 + "\U0001f642")
        adapted = original.edit()
        self.assertEqual(face.BinaryManifest(adapted).edit(), adapted)
        parsed = face.BinaryManifest(adapted)
        self.assertIn("s10-" + "é" * 270 + "\U0001f642", parsed.strings)
        permissions = []
        for name, _, attrs in parsed.elements():
            if name == "manifest":
                self.assertFalse(any(parsed.resource(a) == 0x0101000b for a in attrs))
            elif name == "uses-sdk":
                self.assertEqual([parsed.value(a) for a in attrs if parsed.resource(a) == 0x01010270], [35])
            elif name == "uses-permission":
                permissions.extend(parsed.value(a) for a in attrs if parsed.resource(a) == 0x01010003)
            elif name in ("application", "service"):
                self.assertEqual([parsed.value(a) for a in attrs if parsed.resource(a) == 0x01010505], [0xffffffff])
                if name == "application":
                    self.assertEqual([parsed.value(a) for a in attrs if parsed.resource(a) == 0x01010504], [0xffffffff])
        for permission in face.EXTRA_PERMISSIONS:
            self.assertEqual(permissions.count(permission), 1)


class SafetyTests(unittest.TestCase):
    def test_guard_counts_only_parameter_words_not_method_name(self) -> None:
        for descriptor, last in (("setBrightness(Z)V", 1), ("setScreenBrightness(I)V", 1),
                                 ("restoreBrightness()V", 0), ("testIJ([JDJ[I)V", 6)):
            text = ".method private " + descriptor + "\n    .registers 10\n    return-void\n.end method\n"
            guarded = face._guard_void(text, descriptor.split("(")[0])
            self.assertIn("invoke-direct/range {p0 .. p" + str(last) + "}", guarded)

    def test_internal_permissions_are_not_privapp_grants(self) -> None:
        for permission in ("OBSERVE_SENSOR_PRIVACY", "CONTROL_DISPLAY_BRIGHTNESS", "MANAGE_ACTIVITY_TASKS", "INTERNAL_SYSTEM_WINDOW"):
            self.assertIn("android.permission." + permission, face.EXTRA_PERMISSIONS)
            self.assertNotIn("android.permission." + permission, face.PRIV_PERMISSIONS)
        for permission in ("MANAGE_SENSOR_PRIVACY", "STATUS_BAR_SERVICE"):
            self.assertNotIn("android.permission." + permission, face.EXTRA_PERMISSIONS)

    def test_reference_is_rejected_before_any_work(self) -> None:
        with self.assertRaisesRegex(ValueError, "read-only"):
            face.configure(ROOT, REFERENCE / "tree/system", REFERENCE / "vendor")

    def test_symlink_and_corrupt_partial_hooks_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory(prefix="s10-face-negative-") as td:
            root = Path(td)
            (root / "system").mkdir(); (root / "vendor").mkdir()
            (root / "system/priv-app").symlink_to(STOCK / "priv-app")
            with self.assertRaisesRegex(ValueError, "Symlink"):
                face.configure(ROOT, root / "system", root / "vendor")
        for owner in face.HOOK_OWNERS:
            with self.assertRaisesRegex(ValueError, "Partially"):
                face.patch_services_smali(owner, ".class public " + owner + "\n# " + face.HAL)

    def test_auth_preview_handoff_preserves_live_mode_and_migrates_old_hook(self) -> None:
        anchor = f"    invoke-virtual {{v1, v2}}, {face.EXT}->startOperation(I)V"
        original = f""".class public {face.AUTH}
.super Ljava/lang/Object;
.method public semDoAuthenticate()V
    .registers 4
    const/4 v2, 0x2
{anchor}
    const/4 v0, 0x1
    if-ne v0, v2, :done
    :done
    return-void
.end method
"""
        call = f"    invoke-static {{v1}}, {face.AUTH}->s10ForwardPreviewSurface({face.EXT})V"
        patched, changed = face.patch_services_smali(face.AUTH, original)
        self.assertTrue(changed)
        body = face._find_method(patched, "semDoAuthenticate()V").group()
        self.assertEqual(body.replace("\n" + call, ""), face._find_method(original, "semDoAuthenticate()V").group())
        self.assertNotIn("iget-object v2", body)
        self.assertEqual(face.patch_services_smali(face.AUTH, patched), (patched, False))
        legacy = (f"\n    iget-object v2, v1, {face.EXT}->mPreviewSurface:Landroid/view/Surface;\n\n"
                  f"    invoke-static {{v2}}, {face.HAL}->setPendingPreviewSurface(Landroid/view/Surface;)V")
        old = original.replace(anchor, anchor + legacy)
        self.assertEqual(face.patch_services_smali(face.AUTH, old), (patched, True))
        with self.assertRaisesRegex(ValueError, "Partially"):
            face.patch_services_smali(face.AUTH, patched.replace("iget-object v0, p0", "iget-object v0, p1"))

    def test_cache_cleanup_preserves_caller_files_and_refuses_symlinks(self) -> None:
        with tempfile.TemporaryDirectory(prefix="s10-face-cache-") as td:
            system = Path(td) / "system"
            directory = system / Path(face.APK_REL).parent
            (directory / "oat/arm64").mkdir(parents=True)
            for rel in ("oat/arm64/BioFaceService.odex", "BioFaceService.prof", "BioFaceService.bprof"):
                (directory / rel).write_bytes(b"stale")
            (directory / "BioFaceService.apk").write_bytes(b"keep")
            self.assertEqual(len(face.clean_stale_artifacts(system)), 3)
            self.assertEqual(face.clean_stale_artifacts(system), [])
            self.assertEqual((directory / "BioFaceService.apk").read_bytes(), b"keep")
            victim = Path(td) / "victim.prof"; victim.write_bytes(b"keep")
            (directory / "bad.prof").symlink_to(victim)
            with self.assertRaisesRegex(ValueError, "Symlink"):
                face.clean_stale_artifacts(system)
            self.assertEqual(victim.read_bytes(), b"keep")

    def test_policy_compiler_failure_does_not_publish_inputs_or_binary(self) -> None:
        with tempfile.TemporaryDirectory(prefix="s10-face-bad-policy-") as td:
            system, vendor = Path(td) / "system", Path(td) / "vendor"
            for source, target in ((REFERENCE / "tree/system/etc/selinux", system / "etc/selinux"),
                                   (REFERENCE / "tree/system/system_ext/etc/selinux", system / "system_ext/etc/selinux"),
                                   (REFERENCE / "tree/system/product/etc/selinux", system / "product/etc/selinux"),
                                   (REFERENCE / "vendor/etc/selinux", vendor / "etc/selinux")):
                target.parent.mkdir(parents=True, exist_ok=True)
                subprocess.run(["cp", "-a", str(source), str(target)], check=True)
            cil = vendor / "etc/selinux/vendor_sepolicy.cil"
            cil.write_bytes(cil.read_bytes() + b"\n(invalid_s10_face_policy_test)\n")
            inputs = hw._sepolicy_inputs(system, vendor) + [vendor / "etc/selinux/precompiled_sepolicy"]
            before = {str(p): (digest(p), p.stat().st_ino) for p in inputs}
            with self.assertRaisesRegex(RuntimeError, "Command failed"):
                face._policy(ROOT, system, vendor)
            self.assertEqual(before, {str(p): (digest(p), p.stat().st_ino) for p in inputs})


class RealFaceArtifactTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.reference_before = snapshot(REFERENCE)
        cls.tmp = tempfile.TemporaryDirectory(prefix="s10-face-real-")
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.work = Path(cls.tmp.name)
        cls.system, cls.vendor = stage_face_slice(REFERENCE, cls.work)
        cls.original_classes = face._dex_entries(cls.system / face.SERVICES_REL)
        cls.original_apk = (cls.system / face.APK_REL).read_bytes()
        cls.original_ui = cls.work / "original-BiometricSetting.apk"
        shutil.copyfile(cls.system / face.ENROL_UI_REL, cls.original_ui)
        cls.seapp_before = (cls.system / "system_ext/etc/selinux/system_ext_seapp_contexts").read_bytes()
        cls.file_contexts_before = (cls.vendor / "etc/selinux/vendor_file_contexts").read_bytes()
        cls.anchors = {}
        for name, path in {"apk": cls.system / face.APK_REL, "services": cls.system / face.SERVICES_REL,
                           "cil": cls.vendor / "etc/selinux/vendor_sepolicy.cil",
                           "policy": cls.vendor / "etc/selinux/precompiled_sepolicy"}.items():
            anchor = cls.work / ("anchor-" + name)
            os.link(path, anchor)
            cls.anchors[name] = (anchor, digest(anchor))
        cls.policy_baseline = hw._strict_neverallow_blocks(hw._secilc_tool(ROOT), hw._sepolicy_inputs(cls.system, cls.vendor))
        apk_dir = (cls.system / face.APK_REL).parent
        (apk_dir / "oat/arm64").mkdir(parents=True, exist_ok=True)
        (apk_dir / "oat/arm64/BioFaceService.odex").write_bytes(b"stale")
        (apk_dir / "BioFaceService.prof").write_bytes(b"stale")
        (apk_dir / "BioFaceService.bprof").write_bytes(b"stale")
        cls.report = face.configure(ROOT, cls.system, cls.vendor)
        cls.apk_smali = cls.work / "apk-smali"
        face._disassemble(cls.system / face.APK_REL, cls.apk_smali)
        cls.hook_smali = cls.work / "hook-smali"
        face._disassemble(cls.system / face.SERVICES_REL, cls.hook_smali, set(face.HOOK_OWNERS))

    @classmethod
    def tearDownClass(cls) -> None:
        if snapshot(REFERENCE) != cls.reference_before:
            raise AssertionError("The read-only reference candidate changed")

    def test_apk_aapt_aapt2_zipalign_real_signature_and_aidl_split(self) -> None:
        verified = face.verify_apk(ROOT, self.system / face.APK_REL)
        self.assertEqual(verified["target_sdk"], 35)
        self.assertEqual(verified["legacy_aidl_classes"], 16)
        self.assertTrue(verified["signature_verified"])
        with zipfile.ZipFile(self.system / face.APK_REL) as z:
            self.assertEqual(z.getinfo("resources.arsc").compress_type, zipfile.ZIP_STORED)
            self.assertFalse(any(n.upper().startswith("SEC-INF/") for n in z.namelist()))
            self.assertEqual(json.loads(z.read(face.METADATA_ENTRY))["module"], "s10_face_unlock")

    def test_real_enrol_preview_uses_camera_size_and_preserves_credential_flow(self) -> None:
        before_dir, after_dir = self.work / "ui-before", self.work / "ui-after"
        face._disassemble(self.original_ui, before_dir, {face.ENROL_UI})
        face._disassemble(self.system / face.ENROL_UI_REL, after_dir, {face.ENROL_UI})
        rel = face.ENROL_UI[1:-1] + ".smali"
        before, after = (before_dir / rel).read_text(), (after_dir / rel).read_text()
        patched, changed = face.patch_enrol_preview(before)
        self.assertTrue(changed)
        self.assertEqual(face.patch_enrol_preview(before.replace(".registers 12", ".locals 11")),
                         (patched.replace(".registers 12", ".locals 11"), True))
        self.assertEqual(face.patch_enrol_preview(patched), (patched, False))
        self.assertEqual(face.patch_enrol_preview(after), (after, False))
        method = face._find_method(after, "startEnrollment()V").group()
        self.assertLess(method.index("->setDefaultBufferSize(II)V"), method.index("Landroid/view/Surface;-><init>"))
        self.assertIn("const/16 v1, 0x280", method)
        self.assertIn("const/16 v2, 0x1e0", method)
        # Only buffer sizing may change: credentials, enrol arguments, cancellation
        # and every other activity method remain byte-for-byte at the smali seam.
        inserted = "    const/16 v1, 0x280\n    const/16 v2, 0x1e0\n    invoke-virtual {v0, v1, v2}, Landroid/graphics/SurfaceTexture;->setDefaultBufferSize(II)V\n\n"
        self.assertEqual(patched.replace(inserted, "", 1), before)
        with self.assertRaises(ValueError):
            face.patch_enrol_preview(patched.replace("const/16 v1, 0x280", "const/16 v1, 0x36c"))
        with zipfile.ZipFile(self.original_ui) as old, zipfile.ZipFile(self.system / face.ENROL_UI_REL) as new:
            self.assertEqual(old.namelist(), new.namelist())
            for name in old.namelist():
                if not re.fullmatch(r"classes\d*\.dex", name):
                    self.assertEqual(old.read(name), new.read(name), name)
        self.assertEqual(face._dex_entries(self.original_ui), face._dex_entries(self.system / face.ENROL_UI_REL))

    def test_smali_guards_preview_register_lifetimes_and_caller_checks(self) -> None:
        text = (self.apk_smali / (face.BIO[1:-1] + ".smali")).read_text()
        for name in ("onCreate", "onBind"):
            self.assertIn("->s10EnsureBinder()V", face._find_method(text, face._named(text, name)).group())
        auth = face._find_method(text, face._named(text, "startAuthentication")).group()
        self.assertLess(auth.index("->mExternalPreviewSurface"), auth.index("if-eqz v27"))
        self.assertIn('const-string v0, "skip_wakelock"', auth)
        enrol = face._find_method(text, face._named(text, "startEnrollment")).group()
        self.assertLess(enrol.index("->mExternalPreviewSurface"), enrol.index("->addView("))
        start = face._find_method(text, face._named(text, "startClient")).group()
        self.assertLess(start.index("->stopCameras()"), start.index("->mExternalPreviewSurface"))
        self.assertLess(start.index("->mExternalPreviewSurface"), start.index("->startCameras("))
        self.assertIn(".catch Ljava/lang/Throwable;", start)
        self.assertNotIn("->semGetFailedAttempts(", text)
        self.assertNotIn("->semAddFailedAttempt(", text)
        self.assertNotIn("->semResetFailedAttempts(", text)
        self.assertNotIn("->semSetAutoBrightnessLimit(", text)
        self.assertNotIn("->convertToBacklight(", text)
        for name in ("setProcessForeground", "setBrightness", "restoreBrightness", "setScreenBrightness", "listenForUserSwitches"):
            method = face._find_method(text, face._named(text, name)).group()
            self.assertIn(".catch Ljava/lang/Throwable;", method)
        compat = (self.apk_smali / (face.COMPAT[1:-1] + ".smali")).read_text()
        self.assertIn("const/4 v0, 0x2", compat)
        self.assertIn("const v0, 0x4000000", compat)
        lid = face._find_method(compat, "lidState(Landroid/hardware/input/InputManager;)I").group()
        self.assertIn("->semGetLidState()I", lid)
        self.assertIn(".catch Ljava/lang/Throwable;", lid)
        utils = (self.apk_smali / "com/samsung/android/bio/face/service/FaceUtils.smali").read_text()
        self.assertNotIn("Landroid/hardware/input/InputManager;->getLidState()I", utils)
        self.assertIn(face.COMPAT + "->lidState(", utils)
        for name in ("FaceService$12", "FaceService$5"):
            self.assertIn(".catch Ljava/lang/Throwable;", (self.apk_smali / f"com/samsung/android/bio/face/service/{name}.smali").read_text())
        camera = (self.apk_smali / "com/samsung/android/bio/face/service/FrCamCtrl$1.smali").read_text()
        self.assertEqual(camera.count("->mExternalPreviewSurface"), 1)
        self.assertIn("Landroid/media/ImageReader;->getSurface()", camera)
        # Compare executable instructions, ignoring disassembler label offsets.
        with tempfile.TemporaryDirectory(prefix="s10-face-checks-") as td:
            original = Path(td)
            selected = {face.BIO, "Lcom/samsung/android/bio/face/service/FaceService$FaceServiceWrapper;"}
            face._disassemble(STOCK / face.APK_REL, original, selected)
            for owner, methods in ((face.BIO, ("canUseFace",)),
                                   (selected.difference({face.BIO}).pop(), ("isRestricted", "authenticate", "enroll"))):
                before = (original / (owner[1:-1] + ".smali")).read_text()
                after = (self.apk_smali / (owner[1:-1] + ".smali")).read_text()
                for name in methods:
                    desc = face._named(before, name)
                    expected = face._find_method(before, desc).group()
                    if name == "enroll":
                        expected = expected.replace(
                            "invoke-static {v0, v6, v2, v3}, " + face.UTILS + "->isCameraPrivacyEnabled(Landroid/content/Context;Lcom/samsung/android/bio/face/IFaceServiceReceiver;J)Z",
                            "invoke-static {v0, v6, v2, v3, v12}, " + face.UTILS + "->isCameraPrivacyEnabled(Landroid/content/Context;Lcom/samsung/android/bio/face/IFaceServiceReceiver;JLandroid/os/IBinder;)Z")
                    self.assertEqual(expected, face._find_method(after, desc).group(), name)
                if owner != face.BIO:
                    # hasPermission/checkPermission are inherited framework
                    # methods, not method definitions in FaceService itself.
                    self.assertIn("->hasPermission(Ljava/lang/String;)Z", after)
                    self.assertIn("->checkPermission(Ljava/lang/String;)V", after)

    def test_secure_camera_never_receives_the_ui_preview_surface(self) -> None:
        text = (self.apk_smali / (face.BIO[1:-1] + ".smali")).read_text()
        start = face._find_method(text, face._named(text, "startClient")).group()
        self.assertLess(start.index("->stopCameras()"), start.index("->s10PrepareExternalPreview("))
        self.assertLess(start.index("->s10PrepareExternalPreview("), start.index("->startCameras("))
        prepare = face._find_method(text, "s10PrepareExternalPreview(Landroid/view/Surface;)Z").group()
        self.assertIn("->mIsSurfaceManagedByDaemon:Z", prepare)
        self.assertIn("->setPreviewTarget(Landroid/view/Surface;II)I", prepare)
        self.assertIn("->getDefaultSize()Landroid/graphics/Point;", prepare)
        self.assertIn("->releasePreviewSurface()I", prepare)
        self.assertNotIn("->release()V", prepare)
        cleanup = face._find_method(text, "s10ReleaseExternalPreview()V").group()
        self.assertIn("->releasePreviewSurface()I", cleanup)
        self.assertNotIn("Landroid/view/Surface;->release()", cleanup)
        self.assertIn("->s10ReleaseExternalPreview()V", face._find_method(text, "stopCameras()V").group())
        gate = re.search(r"invoke-direct \{p0, v2\}, .*->s10PrepareExternalPreview\([^\n]+\n\s+move-result v2\s+if-nez v2, (:\w+)", start)
        self.assertIsNotNone(gate)
        failure = start[gate.end():start.index(gate.group(1), gate.end())]
        self.assertIn("->onError(I)Z", failure)
        self.assertIn("return-void", failure)
        camera = (self.apk_smali / "com/samsung/android/bio/face/service/FrCamCtrl$1.smali").read_text()
        # The entire daemon-managed branch must retain the stock instruction
        # stream. In particular it cannot gain a non-secure camera output.
        with tempfile.TemporaryDirectory(prefix="s10-face-secure-") as td:
            original = Path(td)
            owner = face.CAM[:-1] + "$1;"
            face._disassemble(STOCK / face.APK_REL, original, {owner})
            stock = (original / (owner[1:-1] + ".smali")).read_text()
        def secure_instructions(source):
            method = face._find_method(source, face._named(source, "onOpened")).group()
            begin = method.index("->mIsSurfaceManagedByDaemon:Z")
            end = method.index("->getSurfaceTextureForPreview()")
            return re.sub(r":\w+", ":label", method[begin:end])
        self.assertEqual(secure_instructions(camera), secure_instructions(stock))

    def test_camera_privacy_broker_is_fail_closed_and_used_by_both_paths(self) -> None:
        desc = "isCameraPrivacyEnabled(Landroid/content/Context;Lcom/samsung/android/bio/face/IFaceServiceReceiver;JLandroid/os/IBinder;)Z"
        utils = (self.apk_smali / (face.UTILS[1:-1] + ".smali")).read_text()
        broker = face._find_method(utils, desc).group()
        self.assertIn("->cameraPrivacyEnabled(Landroid/os/IBinder;)Z", broker)
        self.assertIn("->onError(JILjava/lang/String;)V", broker)
        self.assertNotIn("Landroid/hardware/SensorPrivacyManager;", broker)
        for owner, method in ((face.BIO, "authenticateInternal"), (face.BIO[:-1] + "$FaceServiceWrapper;", "enroll")):
            text = (self.apk_smali / (owner[1:-1] + ".smali")).read_text()
            self.assertIn("->" + desc, face._find_method(text, face._named(text, method)).group())
        compat = (self.apk_smali / (face.COMPAT[1:-1] + ".smali")).read_text()
        query = face._find_method(compat, "cameraPrivacyEnabled(Landroid/os/IBinder;)Z").group()
        blocked = re.search(r"if-eqz p0, (:\w+)", query).group(1)
        self.assertRegex(query, re.escape(blocked) + r"\s+const/4 v2, 0x1\s+return v2")
        self.assertIn(".catchall", query)
        self.assertIn("->readException()V", query)
        self.assertIn("->recycle()V", query)

    def test_background_service_display_uses_default_display_without_losing_rotation(self) -> None:
        calls = 0
        for path in self.apk_smali.rglob("*.smali"):
            text = path.read_text()
            if path.name == "S10FaceCompat.smali":
                method = face._find_method(text, "display(Landroid/content/Context;)Landroid/view/Display;").group()
                self.assertIn(".catch Ljava/lang/UnsupportedOperationException;", method)
                self.assertIn("Landroid/hardware/display/DisplayManager;->getDisplay(I)", method)
                self.assertIn("const/4 v1, 0x0", method)
            else:
                self.assertNotIn("Landroid/content/Context;->getDisplay()", text, path.name)
                calls += text.count(face.COMPAT + "->display(Landroid/content/Context;)")
        self.assertEqual(calls, 8)

    def test_native_foundation_is_private_and_preserves_the_donor(self) -> None:
        face.native.verify(self.system, STOCK)
        self.assertEqual(digest(self.system / face.native.ORIGINAL), digest(REFERENCE / "tree/system" / face.native.ORIGINAL))
        self.assertEqual(os.getxattr(self.system / face.native.PRIVATE, "security.selinux"),
                         os.getxattr(self.system / face.native.CLIENT, "security.selinux"))
        self.assertNotIn("LD_LIBRARY_PATH", (self.system / face.native.INIT).read_text())
        self.assertEqual((self.system / "bin/faced").stat().st_mode & 0o777, 0o755)
        self.assertEqual(face._run(["patchelf", "--print-rpath", self.system / "bin/faced"]).stdout.strip(), face.native.RUNTIME_PATH)
        self.assertEqual(digest(self.system / "lib64/libgui.so"), digest(REFERENCE / "tree/system/lib64/libgui.so"))

    def test_services_hook_idempotency_inventory_and_no_legacy_aidl_leaks(self) -> None:
        for owner in face.HOOK_OWNERS:
            text = (self.hook_smali / (owner[1:-1] + ".smali")).read_text()
            self.assertEqual(face.patch_services_smali(owner, text), (text, False))
        inventory = face._dex_entries(self.system / face.SERVICES_REL)
        for entry, owners in self.original_classes.items():
            self.assertEqual(inventory[entry], owners)
        extra = set(inventory) - set(self.original_classes)
        self.assertEqual(len(extra), 1)
        for owner in inventory[extra.pop()]:
            self.assertTrue(owner == face.HAL or owner.startswith(face.HAL[:-1] + "$"), owner)
        self.assertFalse(any("Lcom/samsung/android/bio/face/IFace" in c for cs in inventory.values() for c in cs))
        self.assertTrue(self.report["verification"]["package_scoped_platform_trust_verified"])

    def test_permissions_feature_camera_grant_and_stale_art_cleanup(self) -> None:
        root = ET.parse(self.system / "etc/permissions/biofaceservice.xml").getroot()
        self.assertIsNotNone(root.find("feature[@name='com.samsung.android.bio.face']"))
        grants = {p.get("name") for p in root.findall(f"privapp-permissions[@package='{face.PACKAGE}']/permission")}
        self.assertTrue(set(face.PRIV_PERMISSIONS) <= grants)
        root = ET.parse(self.system / face.DEFAULT_PERMISSIONS_REL).getroot()
        self.assertEqual(root.find(f"exception[@package='{face.PACKAGE}']/permission[@name='android.permission.CAMERA']").get("fixed"), "true")
        self.assertGreaterEqual(len(self.report["removed_files"]), 3)
        self.assertEqual(face.clean_stale_artifacts(self.system), [])
        self.assertFalse(((self.system / face.APK_REL).parent / "oat").exists())
        original = ET.parse(REFERENCE / "tree/system" / face.PRELOAD_ALLOWLIST_REL).getroot()
        preloads = ET.parse(self.system / face.PRELOAD_ALLOWLIST_REL).getroot()
        self.assertEqual(len(preloads.findall(f"allowed-system-preload[@package='{face.PACKAGE}']")), 1)
        self.assertEqual({n.get("package") for n in preloads}, {n.get("package") for n in original} | {face.PACKAGE})

    def test_real_secilc_zero_new_neverallows_camera_and_storage_access(self) -> None:
        self.assertEqual(self.report["sepolicy"]["secilc_n_rc"], 0)
        self.assertEqual(self.report["sepolicy"]["strict_new_neverallow_count"], 0)
        after = hw._strict_neverallow_blocks(hw._secilc_tool(ROOT), hw._sepolicy_inputs(self.system, self.vendor))
        self.assertEqual(after - self.policy_baseline, set())
        self.assertFalse(any("faced" in x for x in after))
        self.assertEqual((self.system / "system_ext/etc/selinux/system_ext_seapp_contexts").read_bytes(), self.seapp_before)
        self.assertEqual((self.vendor / "etc/selinux/vendor_file_contexts").read_bytes(), self.file_contexts_before)
        # System setools cannot read Samsung's policy extensions. The supplied
        # checkpolicy/libsepol can, and exports the actual compiled access rules.
        conf = self.work / "policy.conf"
        face._run(["/opt/selinux-tools/checkpolicy/checkpolicy", "-M", "-b", "-F", "-o", conf,
                   self.vendor / "etc/selinux/precompiled_sepolicy"],
                  env={**os.environ, "LD_LIBRARY_PATH": "/opt/selinux-tools/libsepol/src"})
        policy = conf.read_text()
        attrs = {}
        for typ, names in re.findall(r"(?m)^typeattribute (\w+) ([^;]+);", policy):
            attrs.setdefault(typ, set()).update(x.strip() for x in names.split(","))
        rules = re.findall(r"(?m)^allow (\w+) (\w+):(\w+) \{ ([^}]+) \};", policy)
        def allows(source, target, kind, permissions):
            sources, targets = {source} | attrs.get(source, set()), {target} | attrs.get(target, set())
            granted = set()
            for s, t, c, p in rules:
                if s in sources and t in targets and c == kind:
                    granted.update(p.split())
            self.assertTrue(set(permissions.split()) <= granted, (source, target, kind, permissions, granted))
        allows("platform_app_36", "cameraserver_service", "service_manager", "find")
        allows("platform_app_36", "cameraserver", "binder", "call transfer")
        allows("platform_app_36", "hal_camera_default", "binder", "call transfer")
        allows("platform_app_36", "faced_service", "service_manager", "find")
        allows("platform_app_36", "faced", "binder", "call transfer")
        allows("faced", "platform_app_36", "binder", "call transfer")
        allows("faced", "users_system_data_file", "dir", "search write add_name create")
        allows("faced", "users_system_data_file", "file", "open read write create")

    def test_second_apply_is_byte_and_inode_idempotent_with_cow_isolation(self) -> None:
        paths = [self.system / rel for rel in self.report["files"]] + [self.vendor / rel for rel in self.report["vendor_files"]]
        before = {str(p): (digest(p), p.stat().st_ino) for p in paths}
        report = face.configure(ROOT, self.system, self.vendor)
        self.assertEqual(report["changed_files"], [])
        self.assertFalse(report["sepolicy"]["changed"])
        self.assertEqual(report["removed_files"], [])
        self.assertEqual(before, {str(p): (digest(p), p.stat().st_ino) for p in paths})
        for anchor, expected in self.anchors.values():
            self.assertEqual(digest(anchor), expected)
            self.assertEqual(anchor.stat().st_nlink, 1)

    def test_java8_d8_actual_interfaces_and_host_trust_error_mappings(self) -> None:
        build = self.work / "host-build"; build.mkdir()
        payload = face._build_bridge(ROOT, self.system, build)
        self.assertIn(face.HAL, face.dex_classes(payload))
        source = build / "host-src"
        runtime = build / "host-runtime"; runtime.mkdir()
        files = {
            "android/hardware/SensorPrivacyManager.java": """package android.hardware;
public class SensorPrivacyManager {
  private final boolean all, software, hardware;
  public SensorPrivacyManager(boolean a, boolean s, boolean h) {all=a;software=s;hardware=h;}
  public boolean isAllSensorPrivacyEnabled() {return all;}
  public boolean areAnySensorPrivacyTogglesEnabled(int sensor) {
    if (sensor != 2) throw new AssertionError("Only camera privacy may be queried");
    return software || hardware;
  }
}""",
            "android/content/pm/Signature.java": """package android.content.pm;
public final class Signature { private final byte[] data; public Signature(byte[] data) {this.data=data;}
public byte[] toByteArray() {return data;} }""",
            "android/content/pm/SigningDetails.java": """package android.content.pm;
public final class SigningDetails { private final Signature[] signatures;
public SigningDetails(Signature... s) {signatures=s;} public Signature[] getSignatures() {return signatures;} }""",
            "com/android/server/biometrics/sensors/face/hidl/HostFaceTest.java": r'''package com.android.server.biometrics.sensors.face.hidl;
import android.content.pm.Signature;
import android.content.pm.SigningDetails;
import android.hardware.SensorPrivacyManager;
import com.android.internal.pm.parsing.pkg.ParsedPackage;
import com.android.server.pm.pkg.AndroidPackage;
import java.lang.reflect.Proxy;
import java.nio.file.Files;
import java.nio.file.Paths;
public final class HostFaceTest {
  static void check(boolean condition) { if (!condition) throw new AssertionError(); }
  static void trust(String name, String path, int flags, SigningDetails initial,
                    SigningDetails platform, boolean expected) {
    final SigningDetails[] state={initial};
    ParsedPackage parsed=(ParsedPackage)Proxy.newProxyInstance(HostFaceTest.class.getClassLoader(),
        new Class<?>[]{ParsedPackage.class},(p,m,a)-> {
          switch(m.getName()) {
            case "getPackageName": return name;
            case "getPath": return path;
            case "getSigningDetails": return state[0];
            case "setSigningDetails": state[0]=(SigningDetails)a[0]; return p;
            default: throw new AssertionError(m.getName());
          }
        });
    AndroidPackage android=platform==null ? null : ()->platform;
    S10FaceHal.adaptPackageSigning(parsed, flags, android);
    check(state[0]==(expected ? platform : initial));
  }
  public static void main(String[] args) throws Exception {
    byte[] cert=Files.readAllBytes(Paths.get(args[0]));
    check(S10FaceHal.isPortCertificate(cert)); check(!S10FaceHal.isPortCertificate(new byte[]{1}));
    SigningDetails valid=new SigningDetails(new Signature(cert));
    SigningDetails other=new SigningDetails(new Signature(new byte[]{1}));
    SigningDetails multiple=new SigningDetails(new Signature(cert),new Signature(cert));
    String name="com.samsung.android.bio.face.service", dir="/system/priv-app/BioFaceService";
    trust(name,dir,0x10000,valid,other,true);
    trust(name,dir+"/BioFaceService.apk",0x10000,valid,other,true);
    trust("wrong.package",dir,0x10000,valid,other,false);
    trust(name,"/data/app/BioFaceService",0x10000,valid,other,false);
    trust(name,dir+"/../BioFaceService",0x10000,valid,other,false);
    trust(name,dir,0,valid,other,false);
    trust(name,dir,0x10000,other,valid,false);
    trust(name,dir,0x10000,multiple,other,false);
    trust(name,dir,0x10000,valid,null,false);
    trust(name,dir,0x10000,null,other,false);
    check(S10FaceHal.frameworkError(10003)==1);
    check(S10FaceHal.frameworkError(10005)==1);
    check(S10FaceHal.frameworkError(5)==5);
    check(S10FaceHal.frameworkError(1234)==8 && S10FaceHal.vendorError(1234)==1234);
    check(S10FaceHal.frameworkAcquired(5)==4 && S10FaceHal.frameworkAcquired(6)==5);
    check(S10FaceHal.frameworkAcquired(1015)==3 && S10FaceHal.frameworkAcquired(999)==22);
    check(S10FaceHal.canQueryCameraPrivacy(10239,10239,true));
    check(!S10FaceHal.canQueryCameraPrivacy(10240,10239,true));
    check(!S10FaceHal.canQueryCameraPrivacy(1000,10239,true));
    check(!S10FaceHal.canQueryCameraPrivacy(-1,-1,true));
    check(!S10FaceHal.canQueryCameraPrivacy(10239,10239,false));
    check(S10FaceHal.cameraPrivacyBlocked(null));
    for (int bits=0;bits<8;bits++) {
      check(S10FaceHal.cameraPrivacyBlocked(new SensorPrivacyManager(
          (bits&1)!=0,(bits&2)!=0,(bits&4)!=0))==(bits!=0));
    }
    System.out.println("HOST_FACE_TRUST_AND_MAPPINGS_PASS");
  }
}''',
        }
        files.update(RUNTIME_SOURCES)
        files["com/android/server/biometrics/sensors/face/hidl/HostProtocolTest.java"] = PROTOCOL_HARNESS
        for name, contents in files.items():
            p = source / name; p.parent.mkdir(parents=True, exist_ok=True); p.write_text(contents)
        android = ROOT / "out/host-tools/android-sdk-36/platform/android-36-ext19/android.jar"
        cp = os.pathsep.join(map(str, (build / "java-classes", build / "stub-classes", android)))
        face._run(["javac", "--release", "8", "-cp", cp, "-d", runtime, *source.rglob("*.java")])
        certificate = build / "certificate.der"
        der = subprocess.run(["openssl", "x509", "-in", str(ROOT / "security/aosp_platform.x509.pem"), "-outform", "DER"], check=True, capture_output=True).stdout
        certificate.write_bytes(der)
        self.assertEqual(hashlib.sha256(der).hexdigest(), face.PORT_SIGNER_SHA256)
        result = face._run(["java", "-cp", str(runtime) + os.pathsep + cp,
                            "com.android.server.biometrics.sensors.face.hidl.HostFaceTest", certificate])
        self.assertIn("HOST_FACE_TRUST_AND_MAPPINGS_PASS", result.stdout)
        protocol = face._run(["java", "-cp", str(runtime) + os.pathsep + cp,
                              "com.android.server.biometrics.sensors.face.hidl.HostProtocolTest"])
        self.assertIn("HOST_FACE_BINDER_PROTOCOL_PASS", protocol.stdout)


if __name__ == "__main__":
    unittest.main()
