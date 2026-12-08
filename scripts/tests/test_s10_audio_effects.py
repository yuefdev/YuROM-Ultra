#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests for S10 One UI 9 SoundAlive, Dolby Atmos, and ViPER4AndroidFX-RE audio effects."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import s10_audio_effects as audio_fx


BASE_R31 = ROOT / "out/candidates/yurom-sm-g973f-v35-family-r31-pde1"
BASE_R32 = ROOT / "out/candidates/yurom-sm-g973f-v35-camera16-enforcing-r32-pde"
MODEL_CANDIDATES = (
    "yurom-sm-g970f-v35-family-r31-pde1",
    "yurom-sm-g973f-v35-family-r31-pde1",
    "yurom-sm-g975f-v35-family-r31-pde1",
    "yurom-sm-g973f-v35-camera16-enforcing-r32-pde",
)
TMP_WORK_ROOT = Path("/tmp/swarm_audio")


def _copy_file_with_xattrs(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.is_symlink():
        dst.symlink_to(os.readlink(src))
        return
    shutil.copy2(src, dst)
    try:
        se = os.getxattr(src, "security.selinux")
    except OSError:
        se = None
    if se is not None:
        os.setxattr(dst, "security.selinux", se)


def _copy_dir_tree(src_dir: Path, dst_dir: Path) -> None:
    if not src_dir.is_dir():
        return
    for root, dirs, files in os.walk(src_dir):
        rel = Path(root).relative_to(src_dir)
        out_root = dst_dir / rel
        out_root.mkdir(parents=True, exist_ok=True)
        for d in dirs:
            (out_root / d).mkdir(exist_ok=True)
        for f in files:
            _copy_file_with_xattrs(Path(root) / f, out_root / f)


def _symlink_top_level_entries(src_dir: Path, dst_dir: Path) -> None:
    if not src_dir.is_dir():
        return
    dst_dir.mkdir(parents=True, exist_ok=True)
    for entry in src_dir.iterdir():
        if entry.name == "soundfx":
            continue
        target = dst_dir / entry.name
        if not target.exists() and not target.is_symlink():
            target.symlink_to(entry)


def _stage_candidate_audio_slice(candidate: Path, work_dir: Path, *, include_selinux: bool = False) -> tuple[Path, Path]:
    """Copy audio-relevant slices from a read-only baseline candidate into /tmp/swarm_audio."""
    tree = work_dir / "tree"
    system = tree / "system"
    vendor = work_dir / "vendor"
    system.mkdir(parents=True, exist_ok=True)
    vendor.mkdir(parents=True, exist_ok=True)

    for rel in (
        "build.prop",
        "etc/audio_effects.xml",
        "etc/audio_effects_common.conf",
        "etc/vpl_apks_count_list.txt",
        "etc/sysconfig/allowed-system-preload-apps.xml",
    ):
        src = candidate / "tree/system" / rel
        if src.is_file():
            _copy_file_with_xattrs(src, system / rel)

    for rel_dir in ("lib", "lib64"):
        src_dir = candidate / "tree/system" / rel_dir
        if src_dir.is_dir():
            (system / rel_dir).symlink_to(src_dir)

    for base in ("vendor_overlay", "product/vendor_overlay"):
        for api in audio_fx.OVERLAY_API_LEVELS:
            src_etc = candidate / "tree/system" / base / api / "etc"
            dst_etc = system / base / api / "etc"
            if src_etc.is_dir():
                dst_etc.mkdir(parents=True, exist_ok=True)
                for p in src_etc.iterdir():
                    if p.name.startswith("audio_effects") and p.is_file():
                        _copy_file_with_xattrs(p, dst_etc / p.name)

    (vendor / "etc").mkdir(parents=True, exist_ok=True)
    for p in (candidate / "vendor/etc").iterdir():
        if p.name.startswith("audio_effects") and p.is_file():
            _copy_file_with_xattrs(p, vendor / "etc" / p.name)

    for lib_sub in ("lib", "lib64"):
        _symlink_top_level_entries(candidate / "vendor" / lib_sub, vendor / lib_sub)
        _copy_dir_tree(candidate / "vendor" / lib_sub / "soundfx", vendor / lib_sub / "soundfx")

    if include_selinux:
        (system / "etc/selinux").symlink_to(candidate / "tree/system/etc/selinux")
        for sub in ("system_ext", "product"):
            (system / sub / "etc").mkdir(parents=True, exist_ok=True)
            (system / sub / "etc/selinux").symlink_to(candidate / "tree/system" / sub / "etc/selinux")
        (vendor / "etc/selinux").symlink_to(candidate / "vendor/etc/selinux")

    return tree, vendor


class S10AudioEffectsTests(unittest.TestCase):
    def setUp(self) -> None:
        TMP_WORK_ROOT.mkdir(parents=True, exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=str(TMP_WORK_ROOT), prefix="case-")
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)

    def _assert_clean_xml(self, xml_path: Path, vendor: Path, expected_mode: int, expected_label: bytes) -> None:
        self.assertTrue(xml_path.is_file(), f"missing XML {xml_path}")
        self.assertEqual(xml_path.stat().st_mode & 0o777, expected_mode)
        self.assertEqual(os.getxattr(xml_path, "security.selinux"), expected_label)
        text = xml_path.read_text(encoding="utf-8")
        audio_fx.validate_effects_xml(text, lib_dirs=(vendor / "lib/soundfx", vendor / "lib64/soundfx"))
        for bad in (
            "libqcomvisualizer.so",
            "libqcompostprocbundle.so",
            "libqcomvoiceprocessing.so",
            "libvolumelistener.so",
            "libasphere.so",
            "libshoebox.so",
            "libplaybackrecorder.so",
            "libgearvr.so",
            "libswspatializer.so",
        ):
            self.assertNotIn(bad, text, f"unexpected missing/donor library {bad} in {xml_path}")
        root = ET.fromstring(text)
        eff_names = {
            e.get("name"): e.get("uuid")
            for sec in root
            if sec.tag.split("}")[-1] == "effects"
            for e in sec
        }
        self.assertIn("soundbooster_plus", eff_names)
        self.assertEqual(eff_names.get("soundalive"), "05227ea0-50bb-11e3-ac69-0002a5d5c51b")
        self.assertEqual(eff_names.get("dha"), "37155c20-50bb-11e3-9fac-0002a5d5c51b")
        self.assertEqual(eff_names.get("sa3d"), "1c91fca0-664a-11e4-b8c2-0002a5d5c51b")
        self.assertEqual(eff_names.get("dap_proxy"), "9d4921da-8225-4f29-aefa-39537a04bcaa")
        self.assertEqual(eff_names.get("aec"), "62678340-e92c-11e2-91e2-0800200c9a66")
        self.assertEqual(eff_names.get("ns"), "be5c4bf4-e77e-4b3e-9810-b7416ee95ad3")
        self.assertEqual(eff_names.get("haptic_generator"), "97c4acd1-8b82-4f2f-832e-c2fe5d7a9931")
        self.assertEqual(eff_names.get(audio_fx.V4A_EFFECT_NAME), audio_fx.V4A_UUID)

    def test_configures_all_available_s10_models_and_overlays(self) -> None:
        self.assertTrue(BASE_R31.is_dir(), f"missing r31 baseline: {BASE_R31}")
        self.assertTrue(BASE_R32.is_dir(), f"missing r32 baseline: {BASE_R32}")
        for name in MODEL_CANDIDATES:
            candidate = ROOT / "out/candidates" / name
            if not candidate.is_dir():
                continue
            with self.subTest(candidate=name):
                work = self.work / name
                tree, vendor = _stage_candidate_audio_slice(candidate, work)
                system = tree / "system"

                before_prop = (system / "build.prop").read_text(encoding="utf-8")
                self.assertIn("ro.audio.ignore_effects=true", before_prop)
                self.assertIn("ro.dolby.enabled=false", before_prop)
                self.assertFalse((vendor / "lib/soundfx/libv4a_re.so").exists())

                result = audio_fx.configure(tree, vendor, repo_root=ROOT)
                self.assertEqual(result["v4a_uuid"], audio_fx.V4A_UUID)
                self.assertFalse(result["v4a_apk_staged"])
                self.assertEqual(result["overlay_dirs_updated"], 14)
                self.assertEqual(len(result["libraries"]), 16)
                self.assertEqual(len(result["effects"]), 22)

                bp = system / "build.prop"
                self.assertEqual(bp.stat().st_mode & 0o777, 0o600)
                self.assertEqual(os.getxattr(bp, "security.selinux"), audio_fx.SELINUX_SYSTEM)
                bp_lines = set(bp.read_text(encoding="utf-8").splitlines())
                for k, v in audio_fx.TARGET_PROPS.items():
                    self.assertIn(f"{k}={v}", bp_lines)

                for rel, src_rel in (
                    (audio_fx.V4A_LIB_REL32, audio_fx.V4A_SOURCE_SUBPATH32),
                    (audio_fx.V4A_LIB_REL64, audio_fx.V4A_SOURCE_SUBPATH64),
                ):
                    target = vendor / rel
                    self.assertTrue(target.is_file())
                    self.assertEqual(target.stat().st_mode & 0o777, 0o644)
                    self.assertEqual(os.getxattr(target, "security.selinux"), audio_fx.SELINUX_VENDOR_FILE)
                    self.assertEqual(audio_fx.sha256_bytes(target.read_bytes()), audio_fx.sha256_bytes((ROOT / src_rel).read_bytes()))

                self._assert_clean_xml(vendor / "etc/audio_effects_sec.xml", vendor, 0o644, audio_fx.SELINUX_VENDOR_CONFIG)
                self._assert_clean_xml(vendor / "etc/audio_effects.xml", vendor, 0o644, audio_fx.SELINUX_VENDOR_CONFIG)
                self._assert_clean_xml(system / "etc/audio_effects.xml", vendor, 0o644, audio_fx.SELINUX_SYSTEM)

                vr360 = vendor / "etc/audio_effects_vr360.xml"
                audio_fx.validate_effects_xml(vr360.read_text(encoding="utf-8"))
                self.assertNotIn("libgearvr.so", vr360.read_text(encoding="utf-8"))

                for base in ("vendor_overlay", "product/vendor_overlay"):
                    for api in audio_fx.OVERLAY_API_LEVELS:
                        etc = system / base / api / "etc"
                        self._assert_clean_xml(etc / "audio_effects_sec.xml", vendor, 0o644, audio_fx.SELINUX_VENDOR_CONFIG)
                        self._assert_clean_xml(etc / "audio_effects.xml", vendor, 0o644, audio_fx.SELINUX_VENDOR_CONFIG)
                        spat = etc / "audio_effects_spatializer.xml"
                        audio_fx.validate_effects_xml(spat.read_text(encoding="utf-8"))
                        self.assertNotIn("libswspatializer.so", spat.read_text(encoding="utf-8"))
                        haptic = etc / "audio_effects_haptic.xml"
                        audio_fx.validate_effects_xml(
                            haptic.read_text(encoding="utf-8"),
                            lib_dirs=(vendor / "lib/soundfx", vendor / "lib64/soundfx"),
                        )

    def test_readelf_dependencies_and_abi_match_on_r31_and_r32(self) -> None:
        for name, base in (("r31", BASE_R31), ("r32", BASE_R32)):
            with self.subTest(candidate=name):
                work = self.work / name
                tree, vendor = _stage_candidate_audio_slice(base, work)
                system = tree / "system"
                audio_fx.configure(tree, vendor, repo_root=ROOT)

                for bits, subdir, expected_machine in (
                    (32, "lib", "ARM"),
                    (64, "lib64", "AArch64"),
                ):
                    available = set(audio_fx.LLNDK_AND_SYSTEM_STUBS) | audio_fx.VNDK31_CORE_LIBS
                    for d in (
                        vendor / subdir / "soundfx",
                        vendor / subdir,
                        vendor / subdir / "vndk",
                        vendor / subdir / "vndk-sp",
                        system / subdir,
                    ):
                        if d.is_dir():
                            available.update(p.name for p in d.iterdir())

                    for _, filename in audio_fx.EFFECT_LIBRARIES:
                        so_path = vendor / subdir / "soundfx" / filename
                        hdr = subprocess.check_output(["readelf", "-h", str(so_path)], text=True)
                        self.assertIn(f"ELF{bits}", hdr)
                        self.assertIn(expected_machine, hdr)

                        dyn = subprocess.check_output(["readelf", "-d", str(so_path)], text=True)
                        needed = [
                            line.split("[", 1)[1].split("]", 1)[0]
                            for line in dyn.splitlines()
                            if "(NEEDED)" in line
                        ]
                        missing = [dep for dep in needed if dep not in available]
                        self.assertEqual(missing, [], f"{so_path} missing DT_NEEDED deps: {missing}")

                        syms = subprocess.check_output(["nm", "-D", str(so_path)], text=True)
                        exported = {line.split()[-1] for line in syms.splitlines() if line.strip()}
                        self.assertIn(audio_fx.AELI_SYMBOL, exported, f"{so_path} missing {audio_fx.AELI_SYMBOL}")

    def test_idempotency_produces_zero_changes_on_rerun(self) -> None:
        tree, vendor = _stage_candidate_audio_slice(BASE_R31, self.work / "idem")
        first = audio_fx.configure(tree, vendor, repo_root=ROOT)
        self.assertGreater(len(first["changed_files"]), 0)
        targets = [Path(p) for p in first["changed_files"]]
        snapshot = {p: (p.stat().st_ino, p.read_bytes(), os.getxattr(p, "security.selinux")) for p in targets}

        second = audio_fx.configure(tree, vendor, repo_root=ROOT)
        self.assertEqual(second["changed_files"], [])
        for p, (ino, raw, se) in snapshot.items():
            self.assertEqual(p.stat().st_ino, ino)
            self.assertEqual(p.read_bytes(), raw)
            self.assertEqual(os.getxattr(p, "security.selinux"), se)

    def test_preflight_refuses_corrupt_inputs_without_partial_writes(self) -> None:
        tree, vendor = _stage_candidate_audio_slice(BASE_R31, self.work / "refuse")
        system = tree / "system"
        prop_before = (system / "build.prop").read_bytes()
        sec_before = (vendor / "etc/audio_effects_sec.xml").read_bytes()

        # Case 1: conflicting duplicate property in build.prop
        (system / "build.prop").write_text(
            prop_before.decode("utf-8") + "\nro.dolby.enabled=true\n",
            encoding="utf-8",
        )
        with self.assertRaisesRegex(RuntimeError, "conflicting values"):
            audio_fx.configure(tree, vendor, repo_root=ROOT)
        self.assertFalse((vendor / "lib/soundfx/libv4a_re.so").exists())
        self.assertEqual((vendor / "etc/audio_effects_sec.xml").read_bytes(), sec_before)

        # Restore build.prop and verify Case 2: missing base vendor soundfx library
        (system / "build.prop").write_bytes(prop_before)
        os.setxattr(system / "build.prop", "security.selinux", audio_fx.SELINUX_SYSTEM)
        (vendor / "lib64/soundfx/libswdap.so").unlink()
        with self.assertRaisesRegex(RuntimeError, "missing 64-bit soundfx"):
            audio_fx.configure(tree, vendor, repo_root=ROOT)
        self.assertEqual((system / "build.prop").read_bytes(), prop_before)
        self.assertFalse((vendor / "lib/soundfx/libv4a_re.so").exists())

    def test_optional_v4a_apk_preload_staging_and_idempotency(self) -> None:
        tree, vendor = _stage_candidate_audio_slice(BASE_R31, self.work / "apk")
        system = tree / "system"
        fake_apk = self.work / "ViperFX-RE.apk"
        with zipfile.ZipFile(fake_apk, "w") as zf:
            zf.writestr("AndroidManifest.xml", b"manifest")
            zf.writestr("classes.dex", b"dex\n039\x00")

        res1 = audio_fx.configure(tree, vendor, repo_root=ROOT, v4a_apk=fake_apk)
        self.assertTrue(res1["v4a_apk_staged"])
        staged = system / audio_fx.V4A_PRELOAD_SYSTEM_REL
        self.assertTrue(staged.is_file())
        self.assertEqual(staged.read_bytes(), fake_apk.read_bytes())
        self.assertEqual(staged.stat().st_mode & 0o777, 0o644)
        self.assertEqual(os.getxattr(staged, "security.selinux"), audio_fx.SELINUX_SYSTEM)

        vpl_lines = (system / "etc/vpl_apks_count_list.txt").read_text(encoding="utf-8").splitlines()
        self.assertEqual(vpl_lines.count(f"/system/{audio_fx.V4A_PRELOAD_SYSTEM_REL}"), 1)
        allow_root = ET.parse(system / "etc/sysconfig/allowed-system-preload-apps.xml").getroot()
        matches = [n for n in allow_root if n.tag == "allowed-system-preload" and n.get("package") == audio_fx.V4A_PACKAGE]
        self.assertEqual(len(matches), 1)

        res2 = audio_fx.configure(tree, vendor, repo_root=ROOT, v4a_apk=fake_apk)
        self.assertEqual(res2["changed_files"], [])

        # Corrupt APK must be rejected cleanly
        bad_apk = self.work / "bad.apk"
        bad_apk.write_bytes(b"not-a-zip")
        with self.assertRaisesRegex(RuntimeError, "invalid V4A APK"):
            audio_fx.configure(tree, vendor, repo_root=ROOT, v4a_apk=bad_apk)

    def test_selinux_secilc_neverallow_and_runtime_permissions(self) -> None:
        tools = Path(os.environ.get("SELINUX_TOOLS_DIR", "/opt/selinux-tools"))
        secilc = tools / "secilc/secilc"
        checkpolicy = tools / "checkpolicy/checkpolicy"
        if not (secilc.is_file() and checkpolicy.is_file()):
            self.skipTest(f"SELinux tools not found under {tools}")

        tree, vendor = _stage_candidate_audio_slice(BASE_R32, self.work / "sepolicy", include_selinux=True)
        audio_fx.configure(tree, vendor, repo_root=ROOT)
        system = tree / "system"

        inputs = [
            system / "etc/selinux/plat_sepolicy.cil",
            system / "etc/selinux/mapping/31.0.cil",
        ]
        compat = system / "etc/selinux/mapping/31.0.compat.cil"
        if compat.is_file():
            inputs.append(compat)
        for part in ("system_ext", "product"):
            pdir = system / part / "etc/selinux"
            if (pdir / f"{part}_sepolicy.cil").is_file():
                inputs.append(pdir / f"{part}_sepolicy.cil")
                for suf in (".cil", ".compat.cil"):
                    mp = pdir / "mapping" / f"31.0{suf}"
                    if mp.is_file():
                        inputs.append(mp)
        inputs += [vendor / "etc/selinux/plat_pub_versioned.cil", vendor / "etc/selinux/vendor_sepolicy.cil"]

        policy_bin = self.work / "policy.bin"
        policy_conf = self.work / "policy.conf"
        env = {**os.environ, "LD_LIBRARY_PATH": str(tools / "libsepol/src")}

        subprocess.run(
            [str(secilc), "-m", "-M", "true", "-G", "-c", "31", "-N", "-o", str(policy_bin), "-f", "/dev/null", *map(str, inputs)],
            check=True,
            capture_output=True,
            text=True,
            env=env,
        )
        subprocess.run(
            [str(checkpolicy), "-M", "-b", "-F", "-o", str(policy_conf), str(policy_bin)],
            check=True,
            capture_output=True,
            text=True,
            env=env,
        )

        rules = policy_conf.read_text(encoding="utf-8").splitlines()
        self.assertTrue(any(l.startswith("allow hal_audio_default vendor_file_type:file ") and "execute" in l and "open" in l for l in rules))
        self.assertTrue(any(l.startswith("allow domain vendor_configs_file:file ") and "read" in l and "open" in l for l in rules))
        self.assertTrue(any(l.startswith("allow audioserver system_file:file ") and "read" in l and "open" in l for l in rules))

        # Verify file_contexts entries align with the xattrs applied by configure().
        plat_fc = (system / "etc/selinux/plat_file_contexts").read_text(encoding="utf-8")
        self.assertIn("u:object_r:vendor_file:s0", plat_fc)
        self.assertIn("u:object_r:vendor_configs_file:s0", plat_fc)

    def test_cli_entrypoint(self) -> None:
        tree, vendor = _stage_candidate_audio_slice(BASE_R31, self.work / "cli")
        proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts/s10_audio_effects.py"), "--tree", str(tree), "--vendor", str(vendor)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("ro.audio.ignore_effects=false", (tree / "system/build.prop").read_text(encoding="utf-8"))
        self.assertTrue((vendor / "lib/soundfx/libv4a_re.so").is_file())


if __name__ == "__main__":
    unittest.main()
