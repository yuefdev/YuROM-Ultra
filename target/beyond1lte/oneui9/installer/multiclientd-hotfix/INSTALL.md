# YuROM Ultra R33 call and display hotfix

For SM-G970F, SM-G973F and SM-G975F running YuROM Ultra V35 R33 (or R32 with the vendor label hotfix).

## What it fixes

**Calls and VoLTE.** The S26 base ships the `multiclientd` modem daemon but not the stock Galaxy S10
rules that let the phone, IMS and system apps connect to it. Every request from the IMS stack to the
modem is refused (`ImsEngineSet`, `SetPdnInfo` and `ImsSetCSTuneAway` fail with error -1). Typical
symptoms are calls without ringback, incoming calls that drop on answer, and "emergency calls only"
on carriers that need VoLTE. The hotfix appends the stock rules to
`/vendor/etc/selinux/vendor_sepolicy.cil`, which init compiles together with the system policy on
every boot. The file keeps its owner, mode and label.

**Status bar and screen resolution.** The one-time service that sets the S10 camera cutout and the
FHD+ default runs in the init shell domain, which may not start `app_process` or reach the display
and overlay services. It therefore never took effect: the cutout stays unset and the screen stays at
WQHD+ with the FHD density. The hotfix adds one init file,
`/vendor/etc/init/03-s10-display-defaults-fix.rc`, that runs the same script in the `shell` domain.
A resolution you pick afterwards in Settings is kept.

Only the vendor partition is written. System and userdata are never touched.

## Install

1. Boot TWRP.
2. Install `YuROM_Ultra_V35_R33_Call_Display_Hotfix_r1.zip`.
3. Reboot System. The first boot takes a little longer.

The ZIP refuses to run on any other device, partition size or policy file. Running it twice changes
nothing.

## Undo

Install the matching `..._REVERT_r1.zip` from TWRP. It removes the init file and cuts the policy
file back to the released R33 content, byte for byte.

## Status

The rules compile together with the released system policy on the host, and the installer was run
(apply, repeat, revert) against a copy of the released SM-G973F vendor image. The SM-G970F and
SM-G975F images carry the byte-identical policy file. The effect on real calls and on the display
has not been confirmed on a phone yet. Please report your result, with the carrier and whether
VoLTE is used.
