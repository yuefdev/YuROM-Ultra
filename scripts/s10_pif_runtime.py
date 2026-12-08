#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Adapt existing process-scoped PIF version setters to SDK 37 ART."""
import re
from pathlib import Path
import zipfile

OWNER='Lio/mesalabs/unica/PlayIntegrityHooks;'
OLD='invoke-virtual {v0, v1, p1}, Ljava/lang/reflect/Field;->set(Ljava/lang/Object;Ljava/lang/Object;)V'
NEW='invoke-static {v0, p1}, '+OWNER+'->s10SetVersionField(Ljava/lang/reflect/Field;Ljava/lang/Object;)V'
HELPER='''.method private static s10SetVersionField(Ljava/lang/reflect/Field;Ljava/lang/Object;)V
    .registers 10
    invoke-virtual {p0}, Ljava/lang/reflect/Field;->getDeclaringClass()Ljava/lang/Class;
    move-result-object v1
    const-class v5, Landroid/os/Build$VERSION;
    if-ne v1, v5, :denied
    invoke-virtual {p0}, Ljava/lang/reflect/Field;->getModifiers()I
    move-result v5
    and-int/lit8 v5, v5, 0x8
    if-eqz v5, :denied
    invoke-virtual {p0}, Ljava/lang/reflect/Field;->getName()Ljava/lang/String;
    move-result-object v5
    const-string v6, "DEVICE_INITIAL_SDK_INT"
    invoke-virtual {v6, v5}, Ljava/lang/String;->equals(Ljava/lang/Object;)Z
    move-result v6
    if-nez v6, :int_type
    const-string v6, "RELEASE"
    invoke-virtual {v6, v5}, Ljava/lang/String;->equals(Ljava/lang/Object;)Z
    move-result v6
    if-nez v6, :string_type
    const-string v6, "INCREMENTAL"
    invoke-virtual {v6, v5}, Ljava/lang/String;->equals(Ljava/lang/Object;)Z
    move-result v6
    if-eqz v6, :ordinary
    :string_type
    instance-of v5, p1, Ljava/lang/String;
    if-eqz v5, :denied
    invoke-virtual {p0}, Ljava/lang/reflect/Field;->getType()Ljava/lang/Class;
    move-result-object v5
    const-class v6, Ljava/lang/String;
    if-ne v5, v6, :denied
    goto :offset
    :int_type
    instance-of v5, p1, Ljava/lang/Integer;
    if-eqz v5, :denied
    invoke-virtual {p0}, Ljava/lang/reflect/Field;->getType()Ljava/lang/Class;
    move-result-object v5
    sget-object v6, Ljava/lang/Integer;->TYPE:Ljava/lang/Class;
    if-ne v5, v6, :denied
    :offset
    invoke-virtual {p0}, Ljava/lang/reflect/Field;->getOffset()I
    move-result v5
    if-lez v5, :denied
    int-to-long v2, v5
    const-class v0, Lsun/misc/Unsafe;
    const-string v5, "getUnsafe"
    const/4 v6, 0x0
    new-array v6, v6, [Ljava/lang/Class;
    invoke-virtual {v0, v5, v6}, Ljava/lang/Class;->getDeclaredMethod(Ljava/lang/String;[Ljava/lang/Class;)Ljava/lang/reflect/Method;
    move-result-object v0
    const/4 v5, 0x1
    invoke-virtual {v0, v5}, Ljava/lang/reflect/Method;->setAccessible(Z)V
    const/4 v5, 0x0
    const/4 v6, 0x0
    invoke-virtual {v0, v5, v6}, Ljava/lang/reflect/Method;->invoke(Ljava/lang/Object;[Ljava/lang/Object;)Ljava/lang/Object;
    move-result-object v0
    check-cast v0, Lsun/misc/Unsafe;
    const/4 v7, 0x0
    instance-of v5, p1, Ljava/lang/Integer;
    if-nez v5, :write_int
    invoke-virtual {p0, v7}, Ljava/lang/reflect/Field;->get(Ljava/lang/Object;)Ljava/lang/Object;
    move-result-object v5
    invoke-virtual {v0, v1, v2, v3}, Lsun/misc/Unsafe;->getObjectVolatile(Ljava/lang/Object;J)Ljava/lang/Object;
    move-result-object v6
    if-ne v5, v6, :denied
    move-object v4, p1
    invoke-virtual {v0, v1, v2, v3, v4}, Lsun/misc/Unsafe;->putObjectVolatile(Ljava/lang/Object;JLjava/lang/Object;)V
    return-void
    :write_int
    invoke-virtual {p0, v7}, Ljava/lang/reflect/Field;->getInt(Ljava/lang/Object;)I
    move-result v5
    invoke-virtual {v0, v1, v2, v3}, Lsun/misc/Unsafe;->getIntVolatile(Ljava/lang/Object;J)I
    move-result v6
    if-ne v5, v6, :denied
    check-cast p1, Ljava/lang/Integer;
    invoke-virtual {p1}, Ljava/lang/Integer;->intValue()I
    move-result v4
    invoke-virtual {v0, v1, v2, v3, v4}, Lsun/misc/Unsafe;->putIntVolatile(Ljava/lang/Object;JI)V
    return-void
    :ordinary
    const/4 v5, 0x0
    invoke-virtual {p0, v5, p1}, Ljava/lang/reflect/Field;->set(Ljava/lang/Object;Ljava/lang/Object;)V
    return-void
    :denied
    new-instance v0, Ljava/lang/IllegalAccessException;
    const-string v1, "Unexpected SDK 37 PIF version field contract"
    invoke-direct {v0, v1}, Ljava/lang/IllegalAccessException;-><init>(Ljava/lang/String;)V
    throw v0
.end method
'''
LEGACY_HELPER=HELPER
BUILD_FIELDS=('PRODUCT','DEVICE','MANUFACTURER','BRAND','MODEL','ID','FINGERPRINT')
build_checks=''.join('    const-string v6, "'+name+'"\n    invoke-virtual {v6, v5}, Ljava/lang/String;->equals(Ljava/lang/Object;)Z\n    move-result v6\n    if-nez v6, :string_type\n' for name in BUILD_FIELDS)
HELPER=HELPER.replace('    if-ne v1, v5, :denied\n', '''    if-eq v1, v5, :version_owner
    const-class v5, Landroid/os/Build;
    if-ne v1, v5, :denied
    invoke-virtual {p0}, Ljava/lang/reflect/Field;->getModifiers()I
    move-result v5
    and-int/lit8 v5, v5, 0x8
    if-eqz v5, :denied
    invoke-virtual {p0}, Ljava/lang/reflect/Field;->getName()Ljava/lang/String;
    move-result-object v5
'''+build_checks+'''    goto :denied
    :version_owner
''',1)
HELPER=HELPER.replace('    if-eqz v6, :ordinary\n', '''    if-nez v6, :string_type
    const-string v6, "SECURITY_PATCH"
    invoke-virtual {v6, v5}, Ljava/lang/String;->equals(Ljava/lang/Object;)Z
    move-result v6
    if-eqz v6, :ordinary
''',1)


def canonical(text):
    text=re.sub(r'^\.method private static (?:whitelist|blacklist) ','.method private static ',text,flags=re.M)
    text=re.sub(r'^\s*\.locals 8$','    .registers 10',text,flags=re.M)
    labels={};instructions=[]
    for raw in text.splitlines():
        line=raw.strip()
        if not line:continue
        if re.fullmatch(r':[A-Za-z_][A-Za-z_0-9]*',line):labels[line]=':instruction'+str(len(instructions))
        else:instructions.append(re.sub(r'^goto/(16|32)\b','goto',line))
    text='\n'.join(instructions)
    text=re.sub(r'(?<!\S):[A-Za-z_][A-Za-z_0-9]*',lambda m: labels[m[0]],text)
    return re.sub(r'\s+','',text)


def patch_hooks(text):
    if not re.search(r'^\.class .*'+re.escape(OWNER)+r'$',text,re.M):
        raise ValueError('Unexpected PIF class')
    helper=re.findall(r'^\.method private static (?:whitelist )?s10SetVersionField\([^\n]+\n.*?^\.end method',text,re.M|re.S)
    if helper and (len(helper)!=1 or canonical(helper[0]) not in (canonical(HELPER),canonical(LEGACY_HELPER))):
        raise ValueError('Conflicting PIF field writer')
    changed=False
    upgrading=bool(helper and canonical(helper[0])==canonical(LEGACY_HELPER))
    for sig in ('setVersionFieldInt(Ljava/lang/String;I)V','setVersionFieldString(Ljava/lang/String;Ljava/lang/String;)V','setPropValue(Ljava/lang/String;Ljava/lang/Object;)V'):
        matches=list(re.finditer(r'^\.method [^\n]* '+re.escape(sig)+r'\n.*?^\.end method',text,re.M|re.S))
        if len(matches)!=1:raise ValueError('Missing or ambiguous PIF setter: '+sig)
        match=matches[0];body=match[0]
        if NEW in body:
            if not helper or OLD in body or body.count(NEW)!=1:raise ValueError('Partial PIF writer patch')
            continue
        if (helper and not upgrading) or body.count(OLD)!=1:raise ValueError('Unexpected PIF setter body')
        text=text[:match.start()]+body.replace(OLD,NEW)+text[match.end():]
        changed=True
    if upgrading:
        text=text.replace(helper[0],HELPER.rstrip(),1)
        changed=True
    elif changed:text=text.rstrip()+'\n\n'+HELPER
    return text,changed


def patch_task_permission(text):
    if not re.search(r'^\.class .*'+re.escape(OWNER)+r'$',text,re.M):
        raise ValueError('Unexpected PIF class')
    sig='shouldBypassTaskPermission(Landroid/content/Context;)Z'
    matches=list(re.finditer(r'^\.method public static (?:blacklist )?'+re.escape(sig)+r'\n.*?^\.end method',text,re.M|re.S))
    if len(matches)!=1:
        raise ValueError('Missing or ambiguous shouldBypassTaskPermission')
    match=matches[0];body=match[0]
    if (
        'const/16 v3, 0x2710' in body
        and re.search(r'if-lt v1, v3, :cond_[A-Za-z0-9_]+', body)
        and len(re.findall(r'if-eqz p0, :cond_[A-Za-z0-9_]+', body)) >= 2
        and 'Landroid/util/Log;->e(' not in body
        and 'Lio/mesalabs/unica/PlayIntegrityHooks;->dlog(Ljava/lang/String;)V' in body.split('unable to get gms uid', 1)[-1]
    ):
        return text,False
    old_guards=(
        '    const/4 v2, 0x0\n\n'
        '    :try_start_7\n'
        '    invoke-virtual {p0}, Landroid/content/Context;->getPackageManager()Landroid/content/pm/PackageManager;\n\n'
        '    move-result-object p0\n\n'
        '    const-string v3, "com.google.android.gms"'
    )
    new_guards=(
        '    const/4 v2, 0x0\n\n'
        '    if-eqz p0, :cond_31\n\n'
        '    const/16 v3, 0x2710\n\n'
        '    if-lt v1, v3, :cond_31\n\n'
        '    :try_start_7\n'
        '    invoke-virtual {p0}, Landroid/content/Context;->getPackageManager()Landroid/content/pm/PackageManager;\n\n'
        '    move-result-object p0\n\n'
        '    if-eqz p0, :cond_31\n\n'
        '    const-string v3, "com.google.android.gms"'
    )
    if body.count(old_guards)!=1:
        raise ValueError('Unexpected shouldBypassTaskPermission guard block')
    old_catch=(
        '    :catch_32\n'
        '    move-exception p0\n\n'
        '    const-string v0, "PlayIntegrityHooks"\n\n'
        '    const-string v1, "shouldBypassTaskPermission: unable to get gms uid"\n\n'
        '    invoke-static {v0, v1, p0}, Landroid/util/Log;->e(Ljava/lang/String;Ljava/lang/String;Ljava/lang/Throwable;)I\n\n'
        '    return v2'
    )
    new_catch=(
        '    :catch_32\n'
        '    move-exception p0\n\n'
        '    const-string p0, "shouldBypassTaskPermission: unable to get gms uid"\n\n'
        '    invoke-static {p0}, Lio/mesalabs/unica/PlayIntegrityHooks;->dlog(Ljava/lang/String;)V\n\n'
        '    return v2'
    )
    if body.count(old_catch)!=1:
        raise ValueError('Unexpected shouldBypassTaskPermission catch block')
    updated=body.replace(old_guards,new_guards,1).replace(old_catch,new_catch,1)
    return text[:match.start()]+updated+text[match.end():],True


def configure(checkout,system):
    from s10_face_unlock import ROOT,READ_ONLY_REL,_safe
    from s10_security_applock import _patch_archive
    from build_artisan_control import dex_classes
    checkout,system=Path(checkout),Path(system)
    if any(system.resolve().is_relative_to(p.resolve()) for p in (ROOT/READ_ONLY_REL,checkout/READ_ONLY_REL)):
        raise ValueError('The r36 reference is read-only')
    target=system/'framework/framework.jar';_safe(target,system)
    with zipfile.ZipFile(target) as archive:
        entries=[name for name in archive.namelist() if re.fullmatch(r'classes\d*\.dex',name) and OWNER in dex_classes(archive.read(name))]
    if len(entries)!=1:raise ValueError('Expected one installed PIF class')
    return _patch_archive(checkout,target,{entries[0]:{'io/mesalabs/unica/PlayIntegrityHooks.smali':patch_hooks}},preserve_oem_cert=True)


def _compile_settings_artisan_dex(checkout):
    import os
    import subprocess
    import tempfile
    from build_artisan_control import dex_classes

    sdk = checkout / "out/host-tools/android-sdk-36"
    android_jar = sdk / "platform/android-36-ext19/android.jar"
    d8_jar = sdk / "build-tools/android-16/lib/d8.jar"
    source = checkout / "packages/ArtisanControl"
    with tempfile.TemporaryDirectory(prefix="s10-pif-settings-dex-") as td:
        tmp = Path(td)
        stubs = tmp / "stubs"
        classes = tmp / "classes"
        dex_dir = tmp / "dex"
        stubs.mkdir()
        classes.mkdir()
        dex_dir.mkdir()
        subprocess.run(
            ["javac", "--release", "8", "-classpath", str(android_jar), "-d", str(stubs),
             *map(str, sorted((source / "stubs").rglob("*.java")))],
            check=True, capture_output=True, text=True,
        )
        subprocess.run(
            ["javac", "--release", "8", "-classpath", f"{android_jar}{os.pathsep}{stubs}", "-d", str(classes),
             *map(str, sorted((source / "src").rglob("*.java")))],
            check=True, capture_output=True, text=True,
        )
        settings_classes = sorted((classes / "com/android/settings/artisan").rglob("*.class"))
        if not settings_classes:
            raise ValueError("No compiled ArtisanSettings classes produced")
        subprocess.run(
            ["java", "-cp", str(d8_jar), "com.android.tools.r8.D8", "--min-api", "31",
             "--lib", str(android_jar), "--classpath", str(stubs), "--output", str(dex_dir),
             *map(str, settings_classes)],
            check=True, capture_output=True, text=True,
        )
        dex_bytes = (dex_dir / "classes.dex").read_bytes()
    owners = dex_classes(dex_bytes)
    if not owners or not all(o.startswith("Lcom/android/settings/artisan/") for o in owners):
        raise ValueError("Unexpected non-settings owners in compiled Artisan DEX")
    return dex_bytes


def patch_settings_pif_toggle(checkout, system_dir):
    import copy
    import subprocess
    import tempfile
    from build_artisan_control import dex_classes, digest, retain_oem_certificate
    from s10_face_unlock import _safe
    from s10_services_display_frp import ZIPALIGN_REL, _atomic_replace

    checkout, system_dir = Path(checkout), Path(system_dir)
    apk_path = system_dir / "priv-app/SecSettings/SecSettings.apk"
    _safe(apk_path, system_dir)
    zipalign_bin = checkout / ZIPALIGN_REL
    if not zipalign_bin.is_file():
        raise FileNotFoundError(f"Missing zipalign tool: {zipalign_bin}")

    new_features = (checkout / "packages/ArtisanControl/features.json").read_bytes()
    new_settings_dex = _compile_settings_artisan_dex(checkout)
    prefix = "Lcom/android/settings/artisan/"

    with zipfile.ZipFile(apk_path, "r") as zf:
        if zf.testzip() is not None:
            raise ValueError(f"Corrupt zip archive: {apk_path}")
        owned = [
            name for name in zf.namelist()
            if re.fullmatch(r"classes\d*\.dex", name)
            and (cls := dex_classes(zf.read(name)))
            and all(owner.startswith(prefix) for owner in cls)
        ]
        if len(owned) != 1:
            raise ValueError(f"Expected 1 isolated Artisan settings DEX in {apk_path}, found {owned}")
        owned_dex = owned[0]
        if "assets/artisan/features.json" not in zf.namelist():
            raise ValueError(f"Missing assets/artisan/features.json in {apk_path}")
        if zf.read(owned_dex) == new_settings_dex and zf.read("assets/artisan/features.json") == new_features:
            return {"changed": False, "dex": owned_dex, "sha256": digest(apk_path)}

        with tempfile.TemporaryDirectory(prefix="s10-pif-secsettings-") as td:
            tmp = Path(td)
            raw_apk = tmp / "raw.apk"
            aligned_apk = tmp / "aligned.apk"
            with zipfile.ZipFile(raw_apk, "w") as out:
                out.comment = zf.comment
                for info in zf.infolist():
                    if info.filename == owned_dex:
                        payload = new_settings_dex
                    elif info.filename == "assets/artisan/features.json":
                        payload = new_features
                    else:
                        payload = zf.read(info.filename)
                    zi = copy.copy(info)
                    zi.flag_bits &= ~0x08
                    out.writestr(zi, payload, compress_type=info.compress_type)
            with zipfile.ZipFile(raw_apk, "r") as check_zf:
                for name in zf.namelist():
                    if name not in (owned_dex, "assets/artisan/features.json") and check_zf.read(name) != zf.read(name):
                        raise ValueError(f"Unrelated entry changed in {apk_path.name}: {name}")
            subprocess.run(
                [str(zipalign_bin), "-f", "-p", "4", str(raw_apk), str(aligned_apk)],
                check=True, capture_output=True, text=True,
            )
            retain_oem_certificate(apk_path, aligned_apk)
            subprocess.run(
                [str(zipalign_bin), "-c", "-p", "4", str(aligned_apk)],
                check=True, capture_output=True, text=True,
            )
            _atomic_replace(apk_path, aligned_apk.read_bytes())

    return {"changed": True, "dex": owned_dex, "sha256": digest(apk_path)}


CSC_OWNER = 'Lio/mesalabs/unica/CscFeatureHooks;'
CSC_PATCH_REL = 'unica/mods/csc/smali/system/framework/framework.jar/0001-Introduce-CscFeatureHooks.patch'
OWNER_SEM_SYSPROPS = 'Landroid/os/SemSystemProperties;'
OWNER_SEM_CSC = 'Lcom/samsung/android/feature/SemCscFeature;'


def extract_csc_feature_hooks_smali(checkout):
    patch_path = Path(checkout) / CSC_PATCH_REL
    if not patch_path.is_file():
        raise FileNotFoundError(f'Missing CscFeatureHooks patch: {patch_path}')
    lines = patch_path.read_text(encoding='utf-8').splitlines()
    marker = '+++ b/smali_classes6/io/mesalabs/unica/CscFeatureHooks.smali'
    try:
        idx = lines.index(marker)
    except ValueError as exc:
        raise ValueError(f'Missing {marker} in {patch_path}') from exc
    body_lines = []
    for line in lines[idx + 1 :]:
        if line.startswith('diff --git '):
            break
        if line.startswith('@@ '):
            continue
        if line.startswith('+'):
            body_lines.append(line[1:])
    smali = '\n'.join(body_lines) + '\n'
    for expected in (
        f'.class public final {CSC_OWNER}',
        'CscFeature_VoiceCall_ConfigRecording',
        'RecordingAllowed',
        'CscFeature_Common_SupportPrivateMode',
        'com.sec.android.app.camera',
        '"USA"',
    ):
        if expected not in smali:
            raise ValueError(f'Unexpected CscFeatureHooks.smali content missing {expected}')
    return smali


def patch_sem_system_properties_smali(text):
    from s10_services_display_frp import _check_class_header, _find_method, _replace_once

    _check_class_header(text, OWNER_SEM_SYSPROPS)
    method = _find_method(text, 'getCountryCode()Ljava/lang/String;')
    body = method.group(0)
    hook_call = f'{CSC_OWNER}->onGetCountryCode()Ljava/lang/String;'
    if hook_call in body:
        return text, False
    anchor = '    const-string/jumbo v0, "ro.csc.country_code"'
    hook = (
        f'    invoke-static {{}}, {hook_call}\n\n'
        '    move-result-object v0\n\n'
        '    if-eqz v0, :cond_s10_csc_orig\n\n'
        '    return-object v0\n\n'
        '    :cond_s10_csc_orig\n'
        + anchor
    )
    updated = _replace_once(body, anchor, hook, 'SemSystemProperties.getCountryCode')
    return text[: method.start()] + updated + text[method.end() :], True


def patch_sem_csc_feature_smali(text):
    from s10_services_display_frp import _check_class_header, _find_method, _replace_once

    _check_class_header(text, OWNER_SEM_CSC)
    changed = False
    specs = (
        (
            'getBoolean(Ljava/lang/String;)Z',
            'onGetBoolean(Ljava/lang/String;)Ljava/lang/Boolean;',
            '    const-string v0, "[getBoolean] tag : "',
            '    invoke-virtual {v0}, Ljava/lang/Boolean;->booleanValue()Z\n\n    move-result p0\n\n    return p0',
        ),
        (
            'getBoolean(Ljava/lang/String;Z)Z',
            'onGetBoolean(Ljava/lang/String;)Ljava/lang/Boolean;',
            '    const-string v0, "[getBoolean] tag : "',
            '    invoke-virtual {v0}, Ljava/lang/Boolean;->booleanValue()Z\n\n    move-result p0\n\n    return p0',
        ),
        (
            'getInt(Ljava/lang/String;)I',
            'onGetInt(Ljava/lang/String;)Ljava/lang/Integer;',
            '    const-string v0, "[getInt] tag : "',
            '    invoke-virtual {v0}, Ljava/lang/Integer;->intValue()I\n\n    move-result p0\n\n    return p0',
        ),
        (
            'getInt(Ljava/lang/String;I)I',
            'onGetInt(Ljava/lang/String;)Ljava/lang/Integer;',
            '    const-string v0, "[getInt] tag : "',
            '    invoke-virtual {v0}, Ljava/lang/Integer;->intValue()I\n\n    move-result p0\n\n    return p0',
        ),
        (
            'getString(Ljava/lang/String;)Ljava/lang/String;',
            'onGetString(Ljava/lang/String;)Ljava/lang/String;',
            '    .line 300\n    const-string v0, ""',
            '    return-object v0',
        ),
        (
            'getString(Ljava/lang/String;Ljava/lang/String;)Ljava/lang/String;',
            'onGetString(Ljava/lang/String;)Ljava/lang/String;',
            '    const-string v0, "[getString] tag : "',
            '    return-object v0',
        ),
    )
    for sig, helper_sig, anchor_pref, ret_code in specs:
        method = _find_method(text, sig)
        body = method.group(0)
        hook_call = f'{CSC_OWNER}->{helper_sig}'
        if hook_call in body:
            continue
        anchor = anchor_pref
        if sig == 'getString(Ljava/lang/String;)Ljava/lang/String;' and anchor not in body:
            anchor = '    const-string v0, ""'
        hook = (
            f'    invoke-static {{p1}}, {hook_call}\n\n'
            '    move-result-object v0\n\n'
            '    if-eqz v0, :cond_s10_csc_orig\n\n'
            f'{ret_code}\n\n'
            '    :cond_s10_csc_orig\n'
            + anchor
        )
        updated = _replace_once(body, anchor, hook, f'SemCscFeature.{sig}')
        text = text[: method.start()] + updated + text[method.end() :]
        changed = True
    return text, changed


def _ensure_unica_csc_hooks_class(framework_jar, csc_smali, zipalign_bin):
    import copy
    import subprocess
    import tempfile
    from build_artisan_control import dex_classes
    from s10_models import digest
    from s10_services_display_frp import _atomic_replace

    with zipfile.ZipFile(framework_jar, 'r') as zf:
        if zf.testzip() is not None:
            raise ValueError(f'Corrupt zip archive: {framework_jar}')
        dex_entries = [n for n in zf.namelist() if re.fullmatch(r'classes\d*\.dex', n)]
        entry_classes = {n: set(dex_classes(zf.read(n))) for n in dex_entries}
        existing = [n for n, cls in entry_classes.items() if CSC_OWNER in cls]
        if existing:
            return {'changed': False, 'dex': existing[0], 'sha256': digest(framework_jar)}
        unica_matches = [n for n, cls in entry_classes.items() if OWNER in cls]
        if len(unica_matches) != 1:
            raise ValueError(f'Expected 1 DEX owning {OWNER} in {framework_jar}, found {unica_matches}')
        target_dex = unica_matches[0]
        orig_owners = entry_classes[target_dex]

        with tempfile.TemporaryDirectory(prefix='s10-csc-unica-') as td:
            tmp = Path(td)
            smali_dir = tmp / 'smali'
            out_dex = tmp / f'patched_{target_dex}'
            subprocess.run(
                ['baksmali', 'd', '--debug-info', 'false', '-l', '-j', '8', '-o', str(smali_dir), f'{framework_jar}/{target_dex}'],
                check=True, capture_output=True, text=True,
            )
            csc_file = smali_dir / 'io/mesalabs/unica/CscFeatureHooks.smali'
            csc_file.parent.mkdir(parents=True, exist_ok=True)
            csc_file.write_text(csc_smali, encoding='utf-8')
            subprocess.run(
                ['smali', 'a', '-a', '35', '-j', '8', '-o', str(out_dex), str(smali_dir)],
                check=True, capture_output=True, text=True,
            )
            new_dex = out_dex.read_bytes()
            if set(dex_classes(new_dex)) != (orig_owners | {CSC_OWNER}):
                raise ValueError(f'Unexpected class inventory after adding {CSC_OWNER}')

            raw_jar = tmp / 'raw.jar'
            aligned_jar = tmp / 'aligned.jar'
            with zipfile.ZipFile(raw_jar, 'w') as out:
                out.comment = zf.comment
                for info in zf.infolist():
                    payload = new_dex if info.filename == target_dex else zf.read(info.filename)
                    zi = copy.copy(info)
                    zi.flag_bits &= ~0x08
                    out.writestr(zi, payload, compress_type=info.compress_type)
            with zipfile.ZipFile(raw_jar, 'r') as check_zf:
                for name in zf.namelist():
                    if name != target_dex and check_zf.read(name) != zf.read(name):
                        raise ValueError(f'Unrelated entry changed in {framework_jar.name}: {name}')
            subprocess.run(
                [str(zipalign_bin), '-f', '-p', '4', str(raw_jar), str(aligned_jar)],
                check=True, capture_output=True, text=True,
            )
            subprocess.run(
                [str(zipalign_bin), '-c', '-p', '4', str(aligned_jar)],
                check=True, capture_output=True, text=True,
            )
            _atomic_replace(framework_jar, aligned_jar.read_bytes())

    return {'changed': True, 'dex': target_dex, 'sha256': digest(framework_jar)}


def configure_r8(checkout,system_dir,vendor_dir=None):
    from s10_face_unlock import ROOT,READ_ONLY_REL,_safe
    from s10_services_display_frp import ZIPALIGN_REL,_patch_archive_dexes,resolve_vendor_dir
    checkout,system_dir=Path(checkout),Path(system_dir)
    if any(system_dir.resolve().is_relative_to(p.resolve()) for p in (ROOT/READ_ONLY_REL,checkout/READ_ONLY_REL)):
        raise ValueError('The r36 reference is read-only')
    if vendor_dir is not None:
        resolve_vendor_dir(system_dir,Path(vendor_dir))
    target=system_dir/'framework/framework.jar';_safe(target,system_dir)
    zipalign_bin=checkout/ZIPALIGN_REL
    if not zipalign_bin.is_file():
        raise FileNotFoundError(f'Missing zipalign tool: {zipalign_bin}')
    csc_smali = extract_csc_feature_hooks_smali(checkout)
    csc_class_report = _ensure_unica_csc_hooks_class(target, csc_smali, zipalign_bin)
    fw_dex_report = _patch_archive_dexes(
        target,
        {
            OWNER: (patch_hooks, patch_task_permission),
            OWNER_SEM_SYSPROPS: (patch_sem_system_properties_smali,),
            OWNER_SEM_CSC: (patch_sem_csc_feature_smali,),
        },
        zipalign_bin=zipalign_bin,
        retain_cert=False,
    )
    fw_dex_report['csc_hooks_class_injected'] = csc_class_report['changed']
    fw_dex_report['changed'] = fw_dex_report['changed'] or csc_class_report['changed']
    report = {
        'framework_jar': fw_dex_report,
        'google_photos_spoofing': False,
        'microg_blocked_in_hooks': False,
    }
    sec_settings = system_dir / 'priv-app/SecSettings/SecSettings.apk'
    if sec_settings.exists():
        report['sec_settings_apk'] = patch_settings_pif_toggle(checkout, system_dir)
    return report
