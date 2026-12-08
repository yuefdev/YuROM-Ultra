#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Host & simulated-recovery tests for self-healing KernelSU-Next Apply/Revert ZIPs."""
import gzip
import hashlib
import json
import os
import shutil
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build_s10_ksun_zip as ksun_zip


def _make_fake_boot(path: Path, *, board: str, ksu: bool, perf_restrict: bool = True) -> Path:
    cfg = [
        "# CONFIG_ONEUI7_WORKAROUND is not set",
        "CONFIG_EROFS_FS=y",
        "CONFIG_SECURITY_SELINUX=y",
    ]
    if perf_restrict:
        cfg.append("CONFIG_SECURITY_PERF_EVENTS_RESTRICT=y")
    if ksu:
        cfg.extend(["CONFIG_KSU=y", "CONFIG_KSU_MANUAL_HOOK=y"])
    ik = b"IKCFG_ST" + gzip.compress(("\n".join(cfg) + "\n").encode("ascii"), mtime=0) + b"IKCFG_ED"
    kernel = b"fake-kernel-image\x00netlink_xperm\x00" + (b"KernelSU\x00ksu_handle_stat\x00ksud\x00" if ksu else b"") + ik
    ramdisk = gzip.compress(b"fake-ramdisk", mtime=0)
    psz = 2048
    header = bytearray(psz)
    struct.pack_into("<8sIIIIIIIIII", header, 0, b"ANDROID!", len(kernel), 0x10008000, len(ramdisk), 0xF0000000, 0, 0xF0000000, 0x10000100, psz, 1, 0)
    header[48 : 48 + len(board)] = board.encode("ascii")
    cmdline = b"loop.max_part=7 enforcing=1"
    header[64 : 64 + len(cmdline)] = cmdline
    blob = bytearray(ksun_zip.BOOT_PART_BYTES)
    blob[0:psz] = header
    blob[psz : psz + len(kernel)] = kernel
    rd_off = ((psz + len(kernel) + psz - 1) // psz) * psz
    blob[rd_off : rd_off + len(ramdisk)] = ramdisk
    path.write_bytes(bytes(blob))
    return path


def _make_fake_vendor_tree(root: Path, *, model: str = "SM-G973F", fbe_ok: bool = True, elf_ok: bool = True) -> Path:
    v = root / "vendor"
    (v / "etc/vintf/manifest").mkdir(parents=True)
    (v / "etc/init").mkdir(parents=True)
    (v / "bin").mkdir(parents=True)
    (v / "build.prop").write_text(f"ro.product.vendor.model={model}\n", encoding="utf-8")
    fstab = (
        "/dev/block/by-name/userdata /data ext4 noatime,nosuid,nodev "
        + ("wait,check,quota,fileencryption=aes-256-xts:aes-256-cts:v2\n" if fbe_ok else "wait,check,quota\n")
    )
    (v / "etc/fstab.exynos9820").write_text(fstab, encoding="utf-8")
    (v / "etc/vintf/manifest.xml").write_text("<manifest><hal>vaultkeeper</hal></manifest>\n", encoding="utf-8")
    (v / "etc/vintf/manifest/vaultkeeper_manifest.xml").write_text("<manifest><hal>vaultkeeper</hal></manifest>\n", encoding="utf-8")
    (v / "etc/vintf/manifest/wsm_manifest.xml").write_text("<manifest><hal>wsm</hal></manifest>\n", encoding="utf-8")
    (v / "etc/init/cass.rc").write_text("service cass /vendor/bin/cass\n", encoding="utf-8")
    (v / "etc/init/pa_daemon_teegris.rc").write_text("service pa /vendor/bin/pa\n", encoding="utf-8")
    (v / "etc/init/vaultkeeper_common.rc").write_text("service vk /vendor/bin/vaultkeeperd\n", encoding="utf-8")
    (v / "bin/vaultkeeperd").write_bytes((b"\x7fELF" + b"\x00" * 64) if elf_ok else b"\n")
    return v


class KsuNextSelfHealingZipTests(unittest.TestCase):
    def test_update_binary_shell_syntax_and_lf_only(self):
        raw = ksun_zip.UPDATE_BINARY_TEMPLATE.read_bytes()
        self.assertNotIn(b"\r\n", raw, "update-binary must use LF line endings")
        subprocess.run(["sh", "-n"], input=raw, check=True)
        txt = raw.decode("utf-8")
        self.assertIn("kill_nuker", txt)
        self.assertIn("fileencryption=aes-256-xts:aes-256-cts:v2", txt)
        self.assertIn("recovery-from-boot.p~", txt)

    def test_build_apply_and_revert_zips_and_reject_bad_inputs(self):
        with tempfile.TemporaryDirectory(prefix="s10-ksun-zip-") as td:
            root = Path(td)
            ven = _make_fake_vendor_tree(root, model="SM-G973F")
            ksu_boot = _make_fake_boot(root / "ksu.img", board="SRPRI28B016KU", ksu=True)
            std_boot = _make_fake_boot(root / "std.img", board="SRPRI28B016KU", ksu=False)
            no_perf_boot = _make_fake_boot(root / "noperf.img", board="SRPRI28B016KU", ksu=True, perf_restrict=False)
            wrong_board_boot = _make_fake_boot(root / "g970.img", board="SRPRI28A016KU", ksu=True)

            # Rejections
            with self.assertRaisesRegex(ValueError, "missing KernelSU-Next"):
                ksun_zip.build_ksun_zip(model="SM-G973F", mode="apply", boot_img=std_boot, vendor_source=ven, output_zip=root / "bad1.zip")
            with self.assertRaisesRegex(ValueError, "must NOT contain KernelSU"):
                ksun_zip.build_ksun_zip(model="SM-G973F", mode="revert", boot_img=ksu_boot, vendor_source=ven, output_zip=root / "bad2.zip")
            with self.assertRaisesRegex(ValueError, "CONFIG_SECURITY_PERF_EVENTS_RESTRICT"):
                ksun_zip.build_ksun_zip(model="SM-G973F", mode="apply", boot_img=no_perf_boot, vendor_source=ven, output_zip=root / "bad3.zip")
            with self.assertRaisesRegex(ValueError, "board mismatch"):
                ksun_zip.build_ksun_zip(model="SM-G973F", mode="apply", boot_img=wrong_board_boot, vendor_source=ven, output_zip=root / "bad4.zip")

            nuked_ven = _make_fake_vendor_tree(root / "nuked", fbe_ok=False)
            with self.assertRaisesRegex(ValueError, "FBE v2"):
                ksun_zip.build_ksun_zip(model="SM-G973F", mode="apply", boot_img=ksu_boot, vendor_source=nuked_ven, output_zip=root / "bad5.zip")

            # Valid Apply + Revert builds
            apply_zip = root / "apply.zip"
            revert_zip = root / "revert.zip"
            res_a = ksun_zip.build_ksun_zip(model="SM-G973F", mode="apply", boot_img=ksu_boot, vendor_source=ven, output_zip=apply_zip)
            res_r = ksun_zip.build_ksun_zip(model="SM-G973F", mode="revert", boot_img=std_boot, vendor_source=ven, output_zip=revert_zip)
            self.assertTrue(apply_zip.is_file() and Path(str(apply_zip) + ".sha256").is_file())
            self.assertTrue(revert_zip.is_file() and Path(str(revert_zip) + ".sha256").is_file())
            self.assertEqual(res_a["format"], "classic-no-zip64")
            self.assertIs(res_a["format_data_required"], False)
            self.assertIs(res_a["vendor_fbe_self_heal"], True)
            self.assertEqual(len(res_a["vendor_heal_files"]), 8)
            self.assertFalse(res_r["boot"]["ksu_enabled"])

            for zp in (apply_zip, revert_zip):
                with zipfile.ZipFile(zp) as zf:
                    for info in zf.infolist():
                        self.assertLessEqual(info.extract_version, 20)
                    manifest = json.loads(zf.read("artisan/manifest.json"))
                    self.assertEqual(manifest["model"], "SM-G973F")
                    self.assertIn("artisan/boot.img", zf.namelist())
                    self.assertIn("artisan/vendor-heal/fstab.exynos9820", zf.namelist())

    def _run_recovery_simulation(
        self,
        *,
        device: str,
        corrupt_vendor: bool,
        with_toybox: bool = False,
        busybox_same_label_fails: bool = False,
        busybox_ls_unknown: bool = False,
        inherit_dir_labels: bool = False,
        toybox_chcon_fails: bool = False,
    ) -> tuple[int, str, Path, Path, Path, Path]:
        with tempfile.TemporaryDirectory(prefix="s10-ksun-sim-") as td:
            root = Path(td)
            ven_golden = _make_fake_vendor_tree(root / "golden", model="SM-G973F")
            ksu_boot = _make_fake_boot(root / "ksu.img", board="SRPRI28B016KU", ksu=True)
            apply_zip = root / "apply.zip"
            res = ksun_zip.build_ksun_zip(
                model="SM-G973F",
                mode="apply",
                boot_img=ksu_boot,
                vendor_source=ven_golden,
                output_zip=apply_zip,
            )

            sim = root / f"sim_{device}_{corrupt_vendor}"
            sim.mkdir()
            sim_bin = sim / "bin"
            sim_bin.mkdir()
            blocks = sim / "blocks"
            blocks.mkdir()
            sys_block = sim / "sys_block"
            (sys_block / "boot").mkdir(parents=True)
            (sys_block / "vendor").mkdir(parents=True)
            (sys_block / "boot/size").write_text(str(ksun_zip.BOOT_PART_SECTORS) + "\n")
            (sys_block / "vendor/size").write_text("2252800\n")

            boot_dev = blocks / "boot"
            boot_dev.write_bytes(b"\x00" * ksun_zip.BOOT_PART_BYTES)
            vendor_dev = blocks / "vendor"
            vb = bytearray(4096)
            vb[1080:1082] = b"\x53\xef"
            vendor_dev.write_bytes(bytes(vb))

            live_vendor = _make_fake_vendor_tree(sim / "live", model="SM-G973F")
            labels_file = sim / "labels.db"
            labels = {}
            for rel, _, _, full_lbl, _, _ in ksun_zip.VENDOR_HEAL_SPEC:
                labels[rel] = full_lbl
            if corrupt_vendor:
                # Simulate official TWRP 3.7.0_9-1 /sbin/nuker.sh damage!
                (live_vendor / "etc/fstab.exynos9820").write_text(
                    "/dev/block/by-name/userdata /data ext4 wait,check,quota\n"
                )
                (live_vendor / "bin/vaultkeeperd").write_bytes(b"\n")
                (live_vendor / "recovery-from-boot.p~").write_bytes(b"recovery-patch")
                labels["etc/fstab.exynos9820"] = "u:object_r:unlabeled:s0"
            labels_file.write_text("\n".join(f"{k}\t{v}" for k, v in labels.items()) + "\n")

            mounts_file = sim / "mounts"
            mounts_file.write_text("")
            rw_mount_log = sim / "rw_mounts.log"
            rw_mount_log.write_text("")

            label_helper = sim / "label_store.sh"
            default_etc = "u:object_r:vendor_configs_file:s0" if inherit_dir_labels else "u:object_r:vendor_file:s0"
            label_helper.write_text(
                f"""#!/bin/sh
get_lbl() {{
  _rel="${{1#*/vendor/}}"
  _lbl="$(awk -F'\t' -v r="$_rel" '$1==r {{print $2; exit}}' "{labels_file}")"
  if [ -n "$_lbl" ]; then printf '%s\n' "$_lbl"; return 0; fi
  case "$_rel" in
    etc/*) printf '%s\n' "{default_etc}" ;;
    *) printf '%s\n' "u:object_r:vendor_file:s0" ;;
  esac
}}
set_lbl() {{
  _rel="${{1#*/vendor/}}"
  grep -v "^$_rel\t" "{labels_file}" > "{labels_file}.tmp" 2>/dev/null || true
  printf '%s\t%s\n' "$_rel" "$2" >> "{labels_file}.tmp"
  /bin/mv "{labels_file}.tmp" "{labels_file}"
}}
"""
            )

            def mktool(name: str, body: str) -> None:
                p = sim_bin / name
                p.write_text("#!/bin/sh\n" + body + "\n")
                p.chmod(0o755)

            mktool("getprop", f"""
case "$1" in
  ro.twrp.version) echo 3.7.0_9-1 ;;
  ro.product.device) echo {device} ;;
  ro.bootloader) echo G973FXXSGHWC1 ;;
  ro.boot.flash.locked) echo 0 ;;
  ro.boot.vbmeta.device_state) echo unlocked ;;
  *) echo "" ;;
esac
""")
            mktool("setprop", "exit 0")
            mktool("setenforce", "exit 0")
            mktool("blockdev", "exit 0")
            mktool("pkill", "exit 0")
            mktool("chown", "exit 0")
            mktool("chcon", f"""
. "{label_helper}"
lbl="$1"; target="$2"
cur="$(get_lbl "$target")"
if [ "{1 if busybox_same_label_fails else 0}" = "1" ] && [ "$cur" = "$lbl" ]; then
  exit 1
fi
set_lbl "$target" "$lbl"
""")
            mktool("mv", f"""
/bin/mv "$@" || exit $?
# Preserve mocked xattr label across atomic .yurom.tmp -> dst rename (like ext4 inode rename)
src=""; dst=""
for a in "$@"; do
  case "$a" in -*) continue ;; esac
  if [ -z "$src" ]; then src="$a"; else dst="$a"; fi
done
case "$src:$dst" in
  */vendor/*:*/vendor/*)
    . "{label_helper}"
    set_lbl "$dst" "$(get_lbl "$src")"
    ;;
esac
""")
            mktool("ls", f"""
if [ "$1" = "-dZ" ]; then
  target="$2"
  if [ "{1 if busybox_ls_unknown else 0}" = "1" ]; then
    echo "-rw-r--r-- unknown                          $target"
    exit 0
  fi
  . "{label_helper}"
  echo "$(get_lbl "$target") $target"
  exit 0
fi
exec /bin/ls "$@"
""")
            if with_toybox:
                mktool("toybox", f"""
. "{label_helper}"
sub="$1"; shift
case "$sub" in
  ls)
    if [ "$1" = "-dZ" ]; then
      echo "$(get_lbl "$2") $2"
      exit 0
    fi
    exec /bin/ls "$@"
    ;;
  getfattr)
    target=""
    for a in "$@"; do target="$a"; done
    echo "# file: $target"
    echo "security.selinux=\"$(get_lbl "$target")\""
    exit 0
    ;;
  chcon)
    if [ "{1 if toybox_chcon_fails else 0}" = "1" ]; then
      exit 1
    fi
    if [ "$1" = "-h" ]; then shift; fi
    set_lbl "$2" "$1"
    exit 0
    ;;
  setfattr)
    val=""
    target=""
    while [ $# -gt 0 ]; do
      case "$1" in
        -v) val="$2"; shift 2 ;;
        -h|-n) shift 2 ;;
        *) target="$1"; shift ;;
      esac
    done
    set_lbl "$target" "$val"
    exit 0
    ;;
  *)
    exit 127
    ;;
esac
""")
            mktool("mount", f"""
opts=""; mp=""
while [ $# -gt 0 ]; do
  case "$1" in
    -t) shift 2 ;;
    -o) opts="$2"; shift 2 ;;
    *) mp="$1"; shift ;;
  esac
done
case "$opts" in *rw*) echo "RW $mp" >> "{rw_mount_log}" ;; esac
rm -rf "$mp"
ln -s "{live_vendor}" "$mp"
echo "{vendor_dev} $mp ext4 $opts 0 0" >> "{mounts_file}"
""")
            mktool("umount", f"""
mp="$1"
rm -f "$mp"
mkdir -p "$mp"
grep -v " $mp " "{mounts_file}" > "{mounts_file}.tmp" 2>/dev/null || true
mv "{mounts_file}.tmp" "{mounts_file}"
""")

            # Build isolated host tool bin so a host-installed toybox never leaks into with_toybox=False
            host_bin = sim / "host_bin"
            host_bin.mkdir()
            for cmd_name in (
                "sh", "unzip", "sha256sum", "dd", "head", "readlink", "awk", "ln",
                "mktemp", "sync", "tr", "grep", "cat", "chmod", "mkdir", "rm",
                "xxd", "wc", "printf", "sed",
            ):
                resolved = shutil.which(cmd_name)
                if resolved:
                    os.symlink(resolved, host_bin / cmd_name)

            # Rewrite block/sysfs/mounts paths in a temp copy of update-binary for host simulation
            ub_src = ksun_zip.UPDATE_BINARY_TEMPLATE.read_text(encoding="utf-8")
            ub_sim = (
                ub_src
                .replace("MOUNTS=/proc/mounts", f"MOUNTS={mounts_file}")
                .replace("SYS_BLOCK=/sys/class/block", f"SYS_BLOCK={sys_block}")
                .replace("for dir in /dev/block/by-name /dev/block/platform/*/by-name; do", f"for dir in {blocks}; do")
                .replace("[ -b \"$dir/boot\" ] && [ -b \"$dir/vendor\" ]", "[ -f \"$dir/boot\" ] && [ -f \"$dir/vendor\" ]")
            )
            ub_file = sim / "update-binary"
            ub_file.write_text(ub_sim, encoding="utf-8")
            ub_file.chmod(0o755)

            env = dict(os.environ, PATH=f"{sim_bin}:{host_bin}")
            r_fd, w_fd = os.pipe()
            try:
                proc = subprocess.Popen(
                    ["sh", str(ub_file), "3", str(w_fd), str(apply_zip)],
                    env=env,
                    pass_fds=(w_fd,),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
                os.close(w_fd)
                w_fd = -1
                chunks = []
                while True:
                    buf = os.read(r_fd, 4096)
                    if not buf:
                        break
                    chunks.append(buf)
                _, stderr_b = proc.communicate()
                ui_text = b"".join(chunks).decode("utf-8", "replace")
                err_text = stderr_b.decode("utf-8", "replace")
            finally:
                if w_fd >= 0:
                    os.close(w_fd)
                os.close(r_fd)

            boot_sha_actual = hashlib.sha256(boot_dev.read_bytes()).hexdigest()
            boot_head = boot_dev.read_bytes()[:8]
            rw_text = rw_mount_log.read_text()
            fstab_text = (live_vendor / "etc/fstab.exynos9820").read_text()
            vk_head = (live_vendor / "bin/vaultkeeperd").read_bytes()[:4]
            rec_patch_exists = (live_vendor / "recovery-from-boot.p").is_file()
            rec_tilde_exists = (live_vendor / "recovery-from-boot.p~").exists()
            final_labels = {}
            for line in labels_file.read_text().splitlines():
                if "\t" in line:
                    k, v = line.split("\t", 1)
                    final_labels[k] = v

            self._last_sim = {
                "expected_boot_sha": res["boot"]["sha256"],
                "actual_boot_sha": boot_sha_actual,
                "boot_head": boot_head,
                "rw_text": rw_text,
                "fstab_text": fstab_text,
                "vk_head": vk_head,
                "rec_patch_exists": rec_patch_exists,
                "rec_tilde_exists": rec_tilde_exists,
                "final_labels": final_labels,
            }
            return proc.returncode, ui_text + err_text, boot_dev, live_vendor, rw_mount_log, labels_file

    def test_simulated_recovery_clean_and_nuker_corrupted_vendor_self_heal(self):
        """Execute update-binary under a mocked recovery shell: clean vendor (0 writes) + nuked vendor (full repair) + wrong device (abort)."""
        # Case 1: Clean /vendor -> ZERO RW mounts on /vendor, boot flashed & verified
        rc1, out1, *_ = self._run_recovery_simulation(device="beyond1lte", corrupt_vendor=False)
        self.assertEqual(rc1, 0, out1)
        self.assertIn("verified clean (/vendor untouched)", out1)
        self.assertEqual(self._last_sim["rw_text"].strip(), "", "Clean vendor must NEVER be mounted RW!")
        self.assertEqual(self._last_sim["actual_boot_sha"], self._last_sim["expected_boot_sha"])

        # Case 2: nuker.sh-corrupted /vendor -> repaired atomically + boot flashed & verified
        rc2, out2, *_ = self._run_recovery_simulation(device="beyond1lte", corrupt_vendor=True)
        self.assertEqual(rc2, 0, out2)
        self.assertIn("Detected TWRP nuker.sh damage on /vendor", out2)
        self.assertIn("Recovered from TWRP nuker.sh damage on /vendor", out2)
        self.assertIn("RW ", self._last_sim["rw_text"])
        self.assertIn("fileencryption=aes-256-xts:aes-256-cts:v2", self._last_sim["fstab_text"])
        self.assertEqual(self._last_sim["vk_head"], b"\x7fELF")
        self.assertTrue(self._last_sim["rec_patch_exists"])
        self.assertFalse(self._last_sim["rec_tilde_exists"])
        self.assertEqual(self._last_sim["actual_boot_sha"], self._last_sim["expected_boot_sha"])

        # Case 3: Wrong model -> abort with ZERO writes to boot or vendor
        rc3, out3, *_ = self._run_recovery_simulation(device="beyond2lte", corrupt_vendor=True)
        self.assertNotEqual(rc3, 0)
        self.assertIn("Wrong device", out3)
        self.assertEqual(self._last_sim["rw_text"].strip(), "")
        self.assertEqual(self._last_sim["boot_head"], b"\x00" * 8)

    def test_busybox_chcon_same_label_rc1_regression(self):
        """Reproduce real TWRP 3.7.0_9-1 BusyBox v1.22.1 bug: new /vendor/etc/*.tmp files inherit vendor_configs_file and BusyBox chcon returns rc=1 when context already matches."""
        for with_toybox in (False, True):
            rc, out, *_ = self._run_recovery_simulation(
                device="beyond1lte",
                corrupt_vendor=True,
                with_toybox=with_toybox,
                busybox_same_label_fails=True,
                inherit_dir_labels=True,
            )
            self.assertEqual(rc, 0, f"with_toybox={with_toybox}: {out}")
            self.assertIn("Recovered from TWRP nuker.sh damage on /vendor", out)
            self.assertIn("fileencryption=aes-256-xts:aes-256-cts:v2", self._last_sim["fstab_text"])
            self.assertEqual(self._last_sim["vk_head"], b"\x7fELF")
            self.assertEqual(self._last_sim["actual_boot_sha"], self._last_sim["expected_boot_sha"])
            for rel, _, _, full_lbl, _, _ in ksun_zip.VENDOR_HEAL_SPEC:
                self.assertEqual(self._last_sim["final_labels"].get(rel), full_lbl)

    def test_busybox_ls_unknown_with_toybox_getfattr_and_setfattr_fallback(self):
        """When BusyBox ls -dZ outputs unknown, toybox getfattr must prevent false RW repair on clean /vendor and toybox setfattr must backstop toybox chcon."""
        rc_clean, out_clean, *_ = self._run_recovery_simulation(
            device="beyond1lte",
            corrupt_vendor=False,
            with_toybox=True,
            busybox_ls_unknown=True,
            inherit_dir_labels=True,
        )
        self.assertEqual(rc_clean, 0, out_clean)
        self.assertIn("verified clean (/vendor untouched)", out_clean)
        self.assertEqual(self._last_sim["rw_text"].strip(), "")

        rc_heal, out_heal, *_ = self._run_recovery_simulation(
            device="beyond1lte",
            corrupt_vendor=True,
            with_toybox=True,
            busybox_same_label_fails=True,
            busybox_ls_unknown=True,
            inherit_dir_labels=True,
            toybox_chcon_fails=True,
        )
        self.assertEqual(rc_heal, 0, out_heal)
        self.assertIn("Recovered from TWRP nuker.sh damage on /vendor", out_heal)
        self.assertEqual(self._last_sim["actual_boot_sha"], self._last_sim["expected_boot_sha"])
        for rel, _, _, full_lbl, _, _ in ksun_zip.VENDOR_HEAL_SPEC:
            self.assertEqual(self._last_sim["final_labels"].get(rel), full_lbl)


if __name__ == "__main__":
    unittest.main()
