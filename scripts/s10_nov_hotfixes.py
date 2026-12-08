#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Merge Nov 2026 YuROM V35 hotfixes (r1-r7 CIL, BootLogo, BT audio r8, r6/SyncTile, OC state, v6 display) into candidate."""
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import s10_hw_and_apps
import s10_services_display_frp
import apply_s10_v35_fixes

ROOT = Path("/opt/oneui9-s10-port")
CAND = ROOT / "out/candidates/yurom-sm-g973f-v35-r36-fixed"
BOOTLOGO_ZIP = Path("/mnt/e/YuROM-r33-work/publish-r34-bootlogo/YuROM_Ultra_V35_R34_BootLogo_Fix_r1.zip")
LIVE_PROBE = Path("/mnt/c/Users/sonfeciaraba/.gemini/antigravity/brain/90327f42-96a0-44b2-8fc9-3fc3fc6fd0d2/scratch/live_probe")
DISPLAY_V6 = ROOT / "out/host-tools/s10-display-defaults-v6"

BT_JNI_SHA = "5a1ee6c38267cc26d0f3b95a84f87ddf8fc300499de6496d33314391799268cd"

CLIENTS = (
    "at_distributor", "cameraserver", "connfwexe", "eris", "filtered_untrusted_app",
    "oneseg_mw", "platform_app", "radio", "rsudaemon", "sec_system_init_shell",
    "sem", "smdexe", "ssud", "system_app", "system_server", "tsdaemon",
)
READ = "read getattr map open"
SOCKET_RULES = (
    *((c, "multiclientd", "unix_stream_socket", "connectto") for c in CLIENTS),
    ("hal_telephony_server", "multiclientd", "binder", "call transfer"),
    ("hal_telephony_server", "multiclientd", "fd", "use"),
    ("hwservicemanager", "multiclientd", "binder", "call transfer"),
    ("hwservicemanager", "multiclientd", "dir", "search"),
    ("hwservicemanager", "multiclientd", "file", "read map open"),
    ("hwservicemanager", "multiclientd", "process", "getattr"),
    ("multiclientd", "hal_telephony_hwservice", "hwservice_manager", "find"),
    ("multiclientd", "hal_telephony_server", "binder", "call transfer"),
    ("multiclientd", "hal_telephony_server", "fd", "use"),
    ("multiclientd", "hidl_manager_hwservice", "hwservice_manager", "find"),
    ("multiclientd", "hwservicemanager", "binder", "call transfer"),
    ("multiclientd", "init", "unix_stream_socket", "connectto"),
    ("multiclientd", "property_socket", "sock_file", "write"),
    ("multiclientd", "ctl_start_prop", "file", READ),
    ("multiclientd", "ctl_start_prop", "property_service", "set"),
    ("multiclientd", "ctl_restart_prop", "file", READ),
    ("multiclientd", "ctl_restart_prop", "property_service", "set"),
    ("multiclientd", "radio_data_file", "dir", "ioctl read getattr lock open watch watch_reads search"),
    ("multiclientd", "radio_data_file", "file", "ioctl read getattr lock map open watch watch_reads"),
    ("multiclientd", "logd", "unix_stream_socket", "connectto"),
    ("multiclientd", "logdr_socket", "sock_file", "write"),
    ("netutils_wrapper", "multiclientd", "fd", "use"),
    ("servicemanager", "multiclientd", "binder", "transfer"),
)
PROC_RULES = (
    ("multiclientd", "domain", "dir", "read getattr open search"),
    ("multiclientd", "domain", "file", "read getattr open"),
    ("multiclientd", "domain", "lnk_file", "read getattr open"),
)
LOGCAT_RULES = (
    ("multiclientd", "logcat_exec", "file", "execute execute_no_trans getattr ioctl lock map open read watch watch_reads"),
)
OC_RULES = (
    ("system_app", "zygote", "unix_stream_socket", "connectto"),
    ("zygote", "boot_block_device", "blk_file", "getattr open read"),
    ("zygote", "sysfs", "file", "getattr open read write"),
    ("zygote", "sysfs_gpu", "dir", "getattr search"),
    ("zygote", "sysfs_gpu", "file", "getattr open read write"),
    ("zygote", "sysfs_thermal", "dir", "getattr search"),
    ("zygote", "sysfs_thermal", "file", "getattr open read"),
    ("zygote", "proc_stat", "file", "getattr open read"),
    ("zygote", "vendor_default_prop", "file", READ),
    ("zygote", "system_data_file", "dir", "getattr open read search add_name remove_name write create setattr"),
    ("zygote", "system_data_file", "file", "create getattr open read write append setattr rename unlink lock"),
)
R5_RULES = (
    ("init", "system_lib_file", "file", "mounton"),
    ("zygote", "system_file", "file", "execute execute_no_trans"),
    ("zygote", "servicemanager", "binder", "call transfer"),
    ("zygote", "package_service", "service_manager", "find"),
    ("zygote", "activity_service", "service_manager", "find"),
    ("zygote", "settings_service", "service_manager", "find"),
    ("system_server", "zygote", "fifo_file", "getattr read write append"),
    ("vendor_init", "default_prop", "property_service", "set"),
    ("zygote", "sysfs_batteryinfo", "dir", "getattr search"),
)
OVERLAY_RULES = (
    ("init", "system_file", "file", "mounton"),
    ("mediacodec", "aidl_codecsolution_service", "service_manager", "find"),
    ("init", "bootanim_exec", "file", "mounton"),
)
CE_TYPES = ("sec_data_file", "keydata_data_file", "keyrefuge_data_file", "dumplog_data_file")

PERF_STATE_RC = """# SPDX-License-Identifier: GPL-3.0-or-later
on property:sys.boot_completed=1
    setprop vendor.s10.performance.state applied
"""

SIDEKEY_RC = """# SPDX-License-Identifier: GPL-3.0-or-later
service s10-side-key-default-r6 /system/bin/sh /vendor/etc/s10-r6/side-key-default.sh
    class late_start
    user shell
    group shell
    seclabel u:r:shell:s0
    disabled
    oneshot

on property:sys.boot_completed=1
    start s10-side-key-default-r6
"""


def set_meta(path: Path, uid: int, gid: int, mode: int, selinux: str) -> None:
    os.chown(path, uid, gid)
    os.chmod(path, mode)
    os.setxattr(path, "security.selinux", (selinux + "\x00").encode("utf-8"))


def write_file_with_meta(dst: Path, data: bytes, uid: int, gid: int, mode: int, selinux: str) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name("." + dst.name + ".tmp")
    tmp.write_bytes(data)
    set_meta(tmp, uid, gid, mode, selinux)
    os.replace(tmp, dst)


def ensure_dir_meta(d: Path, uid: int, gid: int, mode: int, selinux: str) -> None:
    d.mkdir(parents=True, exist_ok=True)
    set_meta(d, uid, gid, mode, selinux)


def patch_semwifi(text: str) -> tuple[str, bool]:
    patched_branch = "    goto/16 :goto_2ab\n\n    new-instance v0, Ljava/lang/StringBuilder;"
    patched_lbl = ":cond_2ab\n    :goto_2ab"
    if patched_branch in text and patched_lbl in text:
        return text, False
    old = (
        "    if-nez v0, :cond_2ab\n\n"
        "    new-instance v0, Ljava/lang/StringBuilder;"
    )
    if text.count(old) != 1:
        raise RuntimeError(f"Expected 1 SemWifiApConfigStore if-nez v0 block, found {text.count(old)}")
    text = text.replace(old, patched_branch, 1)
    old_lbl = "    invoke-static {v0, v1}, Lcom/samsung/android/server/wifi/ap/utils/SemWifiApSoftApUtils;->setRequiredDB(Landroid/content/Context;Landroid/net/wifi/SoftApConfiguration;)V\n\n    :cond_2ab"
    new_lbl = "    invoke-static {v0, v1}, Lcom/samsung/android/server/wifi/ap/utils/SemWifiApSoftApUtils;->setRequiredDB(Landroid/content/Context;Landroid/net/wifi/SoftApConfiguration;)V\n\n    :cond_2ab\n    :goto_2ab"
    if text.count(old_lbl) != 1:
        raise RuntimeError(f"Expected 1 :cond_2ab anchor, found {text.count(old_lbl)}")
    return text.replace(old_lbl, new_lbl, 1), True


def patch_udfps(text: str) -> tuple[str, bool]:
    pat = re.compile(r"(^\.method\b[^\n]*\bfetchDisplayInfo\([^\n]*\n.*?\n\.end method)", re.M | re.S)
    matches = pat.findall(text)
    if len(matches) != 1:
        raise RuntimeError(f"Expected 1 fetchDisplayInfo method, found {len(matches)}")
    body = matches[0]
    already = "    iget p0, v3, Landroid/graphics/Point;->x:I\n\n    int-to-float p0, p0"
    if already in body:
        return text, False
    old = (
        "    invoke-virtual {p0}, Landroid/view/Display$Mode;->getPhysicalWidth()I\n\n"
        "    move-result p0\n\n"
        "    int-to-float p0, p0"
    )
    if body.count(old) != 1:
        raise RuntimeError(f"Expected 1 getPhysicalWidth block in fetchDisplayInfo, found {body.count(old)}")
    return text.replace(body, body.replace(old, already, 1), 1), True


def patch_content_service_sync(text: str) -> tuple[str, bool]:
    changed_any = False
    for mname, msg in (
        ("getMasterSyncAutomaticallyAsUser", "no permission to read the sync settings"),
        ("setMasterSyncAutomaticallyAsUser", "no permission to write the sync settings"),
    ):
        pat = re.compile(rf"(^\.method\b[^\n]*\b{mname}\([^\n]*\n.*?\n\.end method)", re.M | re.S)
        matches = pat.findall(text)
        if len(matches) != 1:
            raise RuntimeError(f"Expected 1 {mname} method, found {len(matches)}")
        body = matches[0]
        old = (
            f'    const-string/jumbo v2, "{msg}"\n\n'
            "    invoke-virtual {v0, v1, v2}, Landroid/content/Context;->enforceCallingOrSelfPermission(Ljava/lang/String;Ljava/lang/String;)V"
        )
        if "enforceCallingOrSelfPermission" not in body:
            continue
        if body.count(old) != 1:
            raise RuntimeError(f"Expected 1 enforceCallingOrSelfPermission in {mname}, found {body.count(old)}")
        new_body = body.replace(old, f'    const-string/jumbo v2, "{msg}"', 1)
        text = text.replace(body, new_body, 1)
        changed_any = True
    return text, changed_any

def build_cil_block() -> str:
    def lines(rules):
        return "".join(f"(allow {s} {t} ({c} ({p})))\n" for s, t, c, p in rules)
    return (
        "; YuROM: stock S10 multiclientd client rules\n" + lines(SOCKET_RULES)
        + "; YuROM: stock S10 multiclientd client check rules (r2)\n" + lines(PROC_RULES)
        + "; YuROM: multiclientd may run logcat for the modem log commands (r3)\n" + lines(LOGCAT_RULES)
        + "; YuROM: the Settings OC control may reach its root broker and the broker may do its work (r4)\n" + lines(OC_RULES)
        + "; YuROM: init may bind-mount the patched native zygote library over the system one, and the OC broker may run its helper commands (r5)\n" + lines(R5_RULES)
        + "; YuROM: init may bind-mount the fixed vendor copies of system files, and the video codec process may find the Samsung codec service (r6) plus bootanimation\n" + lines(OVERLAY_RULES)
        + "; YuROM: link the S10 vendor names of the Samsung /data types that the One UI 9 31.0 mapping leaves out, so vold can prepare /data/sec and apps get their Android/data folder (r7)\n"
        + "".join(f"(typeattributeset {t}_31_0 ({t}))\n" for t in CE_TYPES)
    )


def main() -> int:
    sys_dir = CAND / "tree/system"
    vnd_dir = CAND / "vendor"
    zipalign_bin = ROOT / s10_services_display_frp.ZIPALIGN_REL

    # 1. Display defaults v6
    for src_name, rel in (("s10-display-defaults.rc", "etc/init/s10-display-defaults.rc"),
                          ("s10-display-defaults.sh", "etc/s10-display-defaults.sh")):
        write_file_with_meta(sys_dir / rel, (DISPLAY_V6 / src_name).read_bytes(), 0, 0, 0o644, "u:object_r:system_file:s0")
    print("[1/8] Updated s10-display-defaults to v6")

    # 2. scloud signature-permissions
    scloud_xml = (LIVE_PROBE / "s10-r6/scloud-permissions.xml").read_bytes()
    ET.fromstring(scloud_xml.decode("utf-8"))
    write_file_with_meta(
        sys_dir / "etc/permissions/privapp-permissions-com.samsung.android.scloud.xml",
        scloud_xml, 0, 0, 0o644, "u:object_r:system_file:s0",
    )
    print("[2/8] Merged scloud-permissions signature allowlist")

    # 3. floating_feature.xml (VOLUME_PANEL_POSITION + DYN_RESOLUTION_CONTROL)
    ff_path = sys_dir / "etc/floating_feature.xml"
    ff_root = ET.fromstring(ff_path.read_text(encoding="utf-8"))
    for tag, val in (
        ("SEC_FLOATING_FEATURE_AUDIO_CONFIG_VOLUME_PANEL_POSITION", "left"),
        ("SEC_FLOATING_FEATURE_COMMON_CONFIG_DYN_RESOLUTION_CONTROL", "WQHD,FHD,HD"),
    ):
        el = ff_root.find(tag)
        if el is None:
            el = ET.SubElement(ff_root, tag)
            el.tail = "\n"
        el.text = val
    ET.indent(ff_root, space="    ")
    ff_bytes = ('<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(ff_root, encoding="unicode") + "\n").encode("utf-8")
    write_file_with_meta(ff_path, ff_bytes, 0, 0, 0o644, "u:object_r:system_file:s0")
    print("[3/8] Added volume panel side=left and resolution control=WQHD,FHD,HD to floating_feature.xml")

    # 4. semwifi-service.jar + services.jar (SemUdfpsHelper + SyncTile)
    sw_rep = s10_services_display_frp._patch_archive_dexes(
        sys_dir / "framework/semwifi-service.jar",
        {"Lcom/samsung/android/server/wifi/ap/SemWifiApConfigStore;": (patch_semwifi,)},
        zipalign_bin=None,
        retain_cert=False,
    )
    print("[4a/8] Patched semwifi-service.jar:", sw_rep)
    sv_rep = s10_services_display_frp._patch_archive_dexes(
        sys_dir / "framework/services.jar",
        {
            "Lcom/android/server/biometrics/sensors/fingerprint/SemUdfpsHelper;": (patch_udfps,),
            "Lcom/android/server/content/ContentService;": (patch_content_service_sync,),
        },
        zipalign_bin=None,
        retain_cert=False,
        verify_ce_preserved=True,
    )
    print("[4b/8] Patched services.jar (SemUdfpsHelper + ContentService SyncTile):", sv_rep)

    # 5. Vendor BootLogo files + 10-s10-bootlogo.rc
    ensure_dir_meta(vnd_dir / "etc/s10-bootlogo", 0, 0, 0o755, "u:object_r:vendor_configs_file:s0")
    with zipfile.ZipFile(BOOTLOGO_ZIP) as z:
        for fn in ("bootsamsung.qmg", "bootsamsungloop.qmg", "shutdown.qmg", "bootanim-watch.sh"):
            write_file_with_meta(
                vnd_dir / "etc/s10-bootlogo" / fn,
                z.read(f"artisan/files/{fn}"), 0, 0, 0o644, "u:object_r:vendor_configs_file:s0",
            )
        write_file_with_meta(
            vnd_dir / "etc/s10-bootlogo/bootanimation",
            z.read("artisan/files/bootanimation"), 0, 2000, 0o755, "u:object_r:bootanim_exec:s0",
        )
        write_file_with_meta(
            vnd_dir / "etc/init/10-s10-bootlogo.rc",
            z.read("artisan/fix.rc"), 0, 0, 0o644, "u:object_r:vendor_configs_file:s0",
        )
    print("[5/8] Staged QHD BootLogo + bootanim_exec + 10-s10-bootlogo.rc")

    # 6. Vendor BT audio r8 + OC state + side-key default + test phone ADB key
    bt_bytes = (LIVE_PROBE / "s10-r8/libbluetooth_jni.so").read_bytes()
    assert hashlib.sha256(bt_bytes).hexdigest() == BT_JNI_SHA
    ensure_dir_meta(vnd_dir / "lib64/s10-r8", 0, 0, 0o755, "u:object_r:system_lib_file:s0")
    write_file_with_meta(
        vnd_dir / "lib64/s10-r8/libbluetooth_jni.so",
        bt_bytes, 0, 0, 0o644, "u:object_r:system_lib_file:s0",
    )
    ensure_dir_meta(vnd_dir / "etc/s10-r6", 0, 0, 0o755, "u:object_r:vendor_configs_file:s0")
    write_file_with_meta(
        vnd_dir / "etc/s10-r6/side-key-default.sh",
        (LIVE_PROBE / "s10-r6/side-key-default.sh").read_bytes(), 0, 0, 0o644, "u:object_r:vendor_configs_file:s0",
    )
    write_file_with_meta(
        vnd_dir / "etc/yurom-pc-adbkey.pub",
        (LIVE_PROBE / "yurom-pc-adbkey.pub").read_bytes(), 0, 0, 0o644, "u:object_r:vendor_configs_file:s0",
    )

    rc_texts = {
        "05-s10-performance-state.rc": PERF_STATE_RC,
        "06-s10-r6-sidekey.rc": SIDEKEY_RC,
        "08-s10-r8-bluetooth.rc": (
            "# SPDX-License-Identifier: GPL-3.0-or-later\n"
            "on post-fs-data\n"
            "    mount none /vendor/lib64/s10-r8/libbluetooth_jni.so /apex/com.android.bt/lib64/libbluetooth_jni.so bind\n"
        ),
        "09-yurom-pc-adbkey.rc": (
            "# Test phone only: authorise this PC's adb key at every boot.\n"
            "on post-fs-data\n"
            "    mkdir /data/misc/adb 02750 system shell\n"
            "    copy /vendor/etc/yurom-pc-adbkey.pub /data/misc/adb/adb_keys\n"
            "    chown system shell /data/misc/adb/adb_keys\n"
            "    chmod 0640 /data/misc/adb/adb_keys\n"
            "    restorecon /data/misc/adb/adb_keys\n"
        ),
    }
    for name, body in rc_texts.items():
        write_file_with_meta(
            vnd_dir / "etc/init" / name,
            body.encode("utf-8"), 0, 0, 0o644, "u:object_r:vendor_configs_file:s0",
        )
    print("[6/8] Staged BT r8, OC state, side-key default, PC adbkey")

    # 7. Append r1-r7 + bootanim_exec to vendor_sepolicy.cil and compile precompiled_sepolicy
    cil_path = vnd_dir / "etc/selinux/vendor_sepolicy.cil"
    orig_cil = cil_path.read_text(encoding="utf-8")
    secilc = s10_hw_and_apps._secilc_tool(ROOT)
    baseline = s10_hw_and_apps._strict_neverallow_blocks(secilc, s10_hw_and_apps._sepolicy_inputs(sys_dir, vnd_dir))
    if "; YuROM: stock S10 multiclientd client rules" not in orig_cil:
        new_cil = (orig_cil.rstrip("\n") + "\n\n" + build_cil_block()).encode("utf-8")
        write_file_with_meta(cil_path, new_cil, 0, 0, 0o644, "u:object_r:vendor_configs_file:s0")
    se_rep = s10_hw_and_apps._compile_and_verify_sepolicy(ROOT, sys_dir, vnd_dir, baseline_neverallows=None)
    print("[7/8] Compiled & verified SELinux precompiled_sepolicy:", se_rep)

    # 8. Refresh input.json & verify combined state
    vrep = apply_s10_v35_fixes.verify_combined_state(ROOT, sys_dir, vnd_dir)
    print("[8/8] verify_combined_state PASSED:", json.dumps(vrep))

    manifest_path = CAND / "input.json"
    meta = json.loads(manifest_path.read_text(encoding="utf-8"))
    report_path = CAND / "v35-fixes-report.json"
    v35_rep = json.loads(report_path.read_text(encoding="utf-8"))
    v35_rep["verification"] = vrep
    report_path.write_text(json.dumps(v35_rep, indent=2) + "\n", encoding="utf-8")
    apply_s10_v35_fixes.update_candidate_manifest(sys_dir, vnd_dir, meta, v35_rep)
    manifest_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    print("Refreshed input.json cleanly")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
