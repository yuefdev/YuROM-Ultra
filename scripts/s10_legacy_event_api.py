#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Restore the S10 event-delegation API using the existing permission-checked path."""
from pathlib import Path
import re

from s10_face_unlock import ROOT, READ_ONLY_REL, _safe
from s10_security_applock import _patch_archive

OWNER = 'Lcom/samsung/android/sepunion/SemEventDelegationManager;'
ARGS = '(Landroid/content/IntentFilter;Landroid/app/PendingIntent;)V'
REGISTER = 'registerPendingIntent(Landroid/content/IntentFilter;Landroid/app/PendingIntent;ILjava/util/List;)V'
UNREGISTER = 'unregisterPendingIntent' + ARGS
BRIDGE = '''
# Stock S10 used these names. Its service delegates with flag=0, conditions=null.
# Retain the current context/caller attribution and service permission checks.
.method public whitelist registerIntentFilter(Landroid/content/IntentFilter;Landroid/app/PendingIntent;)V
    .registers 5
    const/4 v0, 0x0
    const/4 v1, 0x0
    invoke-virtual {p0, p1, p2, v0, v1}, Lcom/samsung/android/sepunion/SemEventDelegationManager;->registerPendingIntent(Landroid/content/IntentFilter;Landroid/app/PendingIntent;ILjava/util/List;)V
    return-void
.end method

.method public whitelist unregisterIntentFilter(Landroid/content/IntentFilter;Landroid/app/PendingIntent;)V
    .registers 3
    invoke-virtual {p0, p1, p2}, Lcom/samsung/android/sepunion/SemEventDelegationManager;->unregisterPendingIntent(Landroid/content/IntentFilter;Landroid/app/PendingIntent;)V
    return-void
.end method
'''


def patch_manager(text):
    if not re.search(r'^\.class [^\n]*'+re.escape(OWNER)+r'$',text,re.M):
        raise ValueError('Unexpected event manager class')
    for signature in (REGISTER,UNREGISTER):
        if len(re.findall(r'^\.method public [^\n]* '+re.escape(signature)+r'$',text,re.M))!=1:
            raise ValueError('Expected modern delegation method: '+signature)
    def bodies(source,name):
        return re.findall(r'^\.method [^\n]* '+re.escape(name+ARGS)+r'\n.*?^\.end method',source,re.M|re.S)
    legacy=[bodies(text,name) for name in ('registerIntentFilter','unregisterIntentFilter')]
    if any(legacy):
        def canonical(body):
            return re.sub(r'\s+','',re.sub(r'(?m)#.*$','',body))
        for name,found in zip(('registerIntentFilter','unregisterIntentFilter'),legacy):
            if len(found)!=1 or canonical(found[0])!=canonical(bodies(BRIDGE,name)[0]):
                raise ValueError('Conflicting or partial legacy event API')
        return text,False
    return text.rstrip()+'\n'+BRIDGE,True


def configure(checkout,system):
    checkout,system=Path(checkout),Path(system)
    if any(system.resolve().is_relative_to(p.resolve()) for p in (ROOT/READ_ONLY_REL,checkout/READ_ONLY_REL)):
        raise ValueError('The r36 reference is read-only')
    target=system/'framework/framework.jar';_safe(target,system)
    return _patch_archive(checkout,target,{'classes6.dex':{'com/samsung/android/sepunion/SemEventDelegationManager.smali':patch_manager}},preserve_oem_cert=True)


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--checkout',type=Path,default=ROOT)
    parser.add_argument('--candidate',type=Path,required=True)
    args=parser.parse_args()
    print('changed='+str(configure(args.checkout,args.candidate/'tree/system')))
