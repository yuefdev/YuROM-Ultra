#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Restore the stock S10 client rules for the retained Samsung multiclient daemon.

The S26 donor system ships the multiclientd domain but not the stock rules that let the
telephony clients connect to its abstract socket. Without them every OEM IPC request from
the IMS stack fails with EACCES (ImsEngineSet, SetPdnInfo, ImsSetCSTuneAway all return -1),
so calls get no ringback or media and carrier registration cannot finish.
"""
from pathlib import Path
import hashlib

CLIENTS = ("at_distributor", "cameraserver", "connfwexe", "eris", "filtered_untrusted_app", "oneseg_mw",
           "platform_app", "radio", "rsudaemon", "sec_system_init_shell", "sem", "smdexe", "ssud",
           "system_app", "system_server", "tsdaemon")
READ = "read getattr map open"
RULES = (
    *((client, "multiclientd", "unix_stream_socket", "connectto") for client in CLIENTS),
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
MARKER = "; YuROM: stock S10 multiclientd client rules\n"
POLICY = "etc/selinux/vendor_sepolicy.cil"


def block():
    lines = ["(allow %s %s (%s (%s)))\n" % (source, target, cls, perms) for source, target, cls, perms in RULES]
    return (MARKER + "".join(lines)).encode()


def configure(vendor):
    """Append the rules to the vendor policy that init compiles at boot."""
    from s10_modern_camera import replace_file
    path = Path(vendor) / POLICY
    if path.is_symlink() or not path.is_file():
        raise RuntimeError("Unexpected multiclientd policy input")
    original = path.read_bytes()
    if MARKER.encode() in original or not original.endswith(b"\n"):
        raise RuntimeError("Unexpected multiclientd policy input")
    if (path.parent / "plat_pub_versioned.cil").read_text().count("(type multiclientd)\n") != 1:
        raise RuntimeError("The vendor policy does not declare multiclientd")
    data = original + block()
    replace_file(path, data, path)
    return {"files": {}, "vendor_files": {POLICY: hashlib.sha256(data).hexdigest()},
            "clients": list(CLIENTS), "rules_added": len(RULES), "source": "stock S10 system policy",
            "policy_allow_rules_added": True, "stock_vendor_rules_restored": True,
            "relies_on_boot_compile": True, "device_call_tested": False}
