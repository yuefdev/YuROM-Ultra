# YuROM Ultra V35 R37 r10 — Installation & No-Format Upgrade Guide

- **No-Format Dirty Upgrade (from v35-beta or R37 r1–r9)**:
  1. Copy your model's `_r10_INSTALLER.zip` and all 6 `_r10_DATA_Xof6.zip` files into `/data/yurom_ota`, microSD, or USB-OTG (never `/sdcard`, which TWRP 3.7.0_9-1 cannot decrypt under FBE v2).
  2. Flash `INSTALLER.zip` in TWRP (or use `YuROM Updater`). Userdata, apps, accounts, and FBE v2 stay intact.
- **Clean Install**: Format Data in TWRP first if coming from stock or another ROM, mount `/data`, then flash `INSTALLER.zip`.
- **Optional Root**: Flash the matching `Optional KernelSU Next 3.4.2/*_R37_r10_<MODEL>_KernelSU-Next-3.4.2_Apply.zip` (never raw `boot.img`).
