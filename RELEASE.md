# YuROM Ultra V35 R37 r10 — Installation Guide

[← Project home](README.md) · [GitHub Release v35-r37-r10](https://github.com/yuefdev/YuROM-Ultra/releases/tag/v35-r37-r10) · [Google Drive R37 r10](https://drive.google.com/drive/folders/1NkH6FDv3_ZqiZIQniS-bVumDVDRAXLCO) · [Release notes](RELEASE_NOTES.md)

## Supported Devices & Firmware Bases

| Device | Model | Codename | Required Firmware Base |
| --- | --- | --- | --- |
| Galaxy S10e | `SM-G970F` | `beyond0lte` | `G970FXXSGHWC2` |
| Galaxy S10 | `SM-G973F` | `beyond1lte` | `G973FXXSGHWC1` |
| Galaxy S10+ | `SM-G975F` | `beyond2lte` | `G975FXXSGHWC2` |

Exynos 9820 only, with an unlocked bootloader and compatible TWRP (`3.7.0_9-1`). Stock partitions are kept with no repartitioning.

## Option A — No-Format Dirty Upgrade (from `v35-beta` or `R37 r1–r9`)

1. Back up important personal data externally first.
2. Place all six `YuROM_Ultra_V35_R37_<MODEL>_r10_DATA_1of6..6of6.zip` files alongside the matching `YuROM_Ultra_V35_R37_<MODEL>_r10_INSTALLER.zip` in one directory on `/data/yurom_ota`, microSD or USB OTG (never `/sdcard`, which TWRP cannot decrypt under FBE v2), or use **YuROM Updater** (`YuROM_Updater_v1.0.0.apk`).
3. Boot into TWRP, make sure `System`, `System Root` and `Vendor` are unmounted, and do **not** Format Data.
4. Flash only your exact model's `_r10_INSTALLER.zip`. Wait for block-device SHA-256 readback verification to pass, then reboot.

## Option B — Clean Install (from Stock or Another ROM)

1. Back up everything off the device (**Format Data erases apps, accounts and internal storage**).
2. Stage the six `_r10_DATA_` ZIPs and matching `_r10_INSTALLER.zip` on microSD or USB OTG (or copy to `/data/yurom_ota` after Format Data).
3. In TWRP: **Wipe → Format Data** (type `yes`), reboot back to recovery, mount `/data`, unmount `System` / `System Root` / `Vendor`, and flash your model's `_r10_INSTALLER.zip`.

## Optional KernelSU-Next 3.4.2

Standard R37 r10 ships root-free. For root, flash your model's self-healing `YuROM_Ultra_V35_R37_r10_<MODEL>_KernelSU-Next-3.4.2_Apply.zip` (and `Revert_CleanBoot.zip` to restore root-free boot) from `Optional KernelSU Next 3.4.2/`. **Never flash a raw `boot.img` in TWRP 3.7.0_9-1**, as TWRP's `nuker.sh` can alter `/vendor/etc/fstab.exynos9820` and break FBE boot; the self-healing ZIPs guard against this automatically.
