#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Install the pinned upstream V4A UI and allow the restored stock Health service."""
import hashlib
from pathlib import Path
import re
import subprocess

from s10_face_unlock import ROOT, READ_ONLY_REL, _safe, _write
from s10_audio_effects import _update_allowed_preloads_xml

V4A_SHA = '05a2a58ab96ed9563b42dd68a6abcced2d7726007eaf57f233253f28625e1ab5'
V4A_URL = 'https://github.com/WSTxda/ViperFX-RE-Releases/releases/download/8.0/viperfx-release.apk'
V4A_PACKAGE = 'com.wstxda.viper4android'
V4A_REL = 'app/ViperFX-RE/ViperFX-RE.apk'
HEALTH_PACKAGE = 'com.sec.android.service.health'
ALLOWLIST = 'etc/sysconfig/allowed-system-preload-apps.xml'


def addon_allowlist(text):
    for package in (V4A_PACKAGE, HEALTH_PACKAGE):
        text = _update_allowed_preloads_xml(text, package)
    return text


def configure(checkout, system, vendor, v4a_apk):
    checkout,system,vendor,v4a_apk=map(Path,(checkout,system,vendor,v4a_apk))
    if any(system.resolve().is_relative_to(p.resolve()) for p in (ROOT/READ_ONLY_REL,checkout/READ_ONLY_REL)):
        raise ValueError('The r36 reference is read-only')
    if not re.search(r'(?m)^ro.product.vendor.model=SM-G97[035]F$',(vendor/'build.prop').read_text()):
        raise ValueError('Supported S10 target required')
    for rel in (V4A_REL,ALLOWLIST): _safe(system/rel,system)
    data=v4a_apk.read_bytes()
    if hashlib.sha256(data).hexdigest()!=V4A_SHA:
        raise ValueError('V4A APK does not match the upstream 8.0 release digest')
    tools=checkout/'out/host-tools/android-sdk-36/build-tools/android-16'
    subprocess.run([str(tools/'apksigner'),'verify',str(v4a_apk)],check=True)
    badging=subprocess.check_output([str(tools/'aapt2'),'dump','badging',str(v4a_apk)],text=True)
    if f"package: name='{V4A_PACKAGE}'" not in badging:
        raise ValueError('Unexpected V4A package identity')
    health=system/'priv-app/HealthServicePAR/HealthServicePAR.apk'
    if hashlib.sha256(health.read_bytes()).hexdigest()!='23e149a4d20c1d03da444725c86609f5a844e9886c2caaf3489673d8be7490ec':
        raise ValueError('Expected stock Health service is missing or changed')
    allowed=addon_allowlist((system/ALLOWLIST).read_text()).encode()
    changed=[]
    for rel,payload in ((V4A_REL,data),(ALLOWLIST,allowed)):
        if _write(system/rel,payload,system,system/ALLOWLIST): changed.append(rel)
    return {'schema':1,'changed_files':changed,'files':{r:hashlib.sha256((system/r).read_bytes()).hexdigest() for r in (V4A_REL,ALLOWLIST)},
            'v4a_source':V4A_URL,'v4a_package':V4A_PACKAGE,'health_service_allowlisted':True,
            'vendor_written':False,'keybox_data_added':False,'runtime_verified':False}


if __name__=='__main__':
    import argparse
    import json
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--checkout',type=Path,default=ROOT)
    parser.add_argument('--candidate',type=Path,required=True)
    parser.add_argument('--v4a-apk',type=Path,required=True)
    args=parser.parse_args()
    print(json.dumps(configure(args.checkout,args.candidate/'tree/system',args.candidate/'vendor',args.v4a_apk),indent=2))
