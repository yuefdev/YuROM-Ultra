# YuROM Ultra One UI 9 — G973F TWRP test package

## Supported hardware

This package is for **Exynos SM-G973F**, with stock-sized boot partitions,
an unlocked bootloader, compatible TWRP and **G973FXXSGHWC1 firmware base**.
It contains full images and does not depend on the previously installed Android
version. It does not downgrade or install bootloader/modem firmware.

Other S10 models, S10 5G, Korean and Snapdragon variants are not supported by this
package. System and Vendor may be larger than the stock capacities: for example,
8000 MiB System and 1500 MiB Vendor are accepted without resizing either partition.
Smaller capacities and changed Boot/DTB/DTBO/VBMeta sizes are rejected before any
write. The installer never changes the partition table; do not edit its manifests
or enable Odin Re-Partition to work around a rejection.

## Clean installation

1. Back up personal files externally and make a restorable TWRP backup of the
   current ROM, including Boot, System, Vendor, DTB, DTBO, VBMeta and EFS.
2. Put the ZIP on **exFAT** microSD/USB OTG, use TWRP ADB sideload, or transfer
    it after formatting. The ZIP exceeds 4 GiB and cannot be stored on FAT32.
    TWRP 3.7.0_9-1 rejects ZIP64 archives. Keep the matching current
    `*_INSTALLER_r4.zip` and `*_TWRP.zip` together in the same directory and
    install the small `*_INSTALLER_r4.zip`. The launcher checks the full payload SHA256 and runs its
    original installer. This two-file method requires mounted storage and does
    not support ADB sideload.
3. In TWRP choose **Wipe → Format Data → yes**. **This permanently removes
   apps, accounts and internal-storage files, including ZIPs stored there.**
4. Reboot into TWRP, mount the fresh ext4 Data partition and unmount System and
   Vendor. Install the ZIP. Do not restore old ROM app/system data before boot.
5. Wait for image verification to finish, then reboot System manually.

The ZIP never formats userdata. Do not use Advanced Wipe as a substitute for
Format Data when migrating the old Samsung ICE encryption format.

## Validation status

Native Artisan Settings, the credential/CE-unlock compatibility fix, scheduler
and boot performance integration, branding and HDMI policy/HAL fixes are included.
Choose a connected output under **Settings → Artisan → Medya ve sistem →
Medya ses çıkışını seç**. Automatic removes the manual media preference;
the call route is independent.
The package verifies every image chunk before writing and verifies each flashed
chunk afterwards. It writes only System, Vendor, Boot, DTB, DTBO and VBMeta.

This is a **test package**. Clean TWRP installation and first boot require
separate physical acceptance for each model; consult the matching external
validation record. SELinux enforcing, physical DeX reconnect and TV audio
playback are not accepted release tests. Retain the matching backup.

## Returning to another ROM

Restore the matching boot/system/vendor/device-tree/AVB set or install the
appropriate complete stock firmware. Reverting from this FBE format to a ROM
using Samsung ICE can require Format Data again; restore personal files from the
external backup afterwards.
