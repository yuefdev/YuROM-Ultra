# YuROM Ultra V35 R37 - Hotspot & USB Tethering Fix

For Exynos SM-G970F, SM-G973F and SM-G975F running YuROM Ultra V35 R37.

## What it fixes

1. **Missing Tethering RRO & BPF Offload on Linux 4.14**: Installs static overlay
   `/vendor/overlay/TetheringGoogleOverlay/TetheringGoogleOverlay.apk` targeting
   `com.google.android.networkstack.tethering` (`TetheringConfig`), restoring S10
   interface regexes (`swlan\d`, `ap_br_swlan\d`, `usb\d`, `rndis\d`) and disabling
   `config_tether_enable_bpf_offload` (unsupported without `CONFIG_BPF_JIT`).
2. **Donor S26 SoftAp Overlays**: Adds `/vendor/etc/init/11-s10-tethering.rc` to
   bind-mount stock Samsung-signed `/vendor/overlay/SoftapOverlay/SoftapOverlay.apk`
   over `/system/product/overlay/SoftapOverlay/SoftapOverlay.apk` and
   `SoftapOverlayQC/SoftapOverlayQC.apk` at `post-fs`, eliminating unsupported 6 GHz,
   bridged SoftAp, OWE/SAE, and Qualcomm nl80211 reg-event flags.
3. **SELinux Property Denials + Precompiled Policy**: Updates
   `/vendor/etc/selinux/vendor_property_contexts`, `vendor_sepolicy.cil`, and the
   recompiled `precompiled_sepolicy` so `macloader`, `hal_wifi_default`,
   `hal_wifi_hostapd_default`, and `vendor_init` have the required access in Enforcing
   mode.

Only `/vendor` is modified; `/system`, `/boot`, and `/data` are never touched.

## Install

1. Boot TWRP.
2. Flash `YuROM_Ultra_V35_R37_Hotspot_USB_Tether_Fix_r1.zip`.
3. Reboot System.

Re-flashing the Apply ZIP is idempotent and changes nothing once applied.

## Undo

Flash `YuROM_Ultra_V35_R37_Hotspot_USB_Tether_Revert_r1.zip` in TWRP to remove the
added overlay and init `.rc` and restore all three vendor SELinux files byte-for-byte
to the released R37 state.

## Status

- Verified on host against all three released R37 vendor images (`SM-G970F`, `SM-G973F`,
  `SM-G975F`): `secilc` strict neverallow check (0 new neverallows), apply, idempotent
  re-apply, full revert, `e2fsck -fn`, modes/ownerships, and SELinux xattrs.
- Not yet tested on physical S10 hardware.
