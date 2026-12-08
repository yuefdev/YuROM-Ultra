# One ROM: clean installation or verified v35-beta upgrade

This test package is for SM-G973F / beyond1lte only. Use the matching package for
your exact model. Physical installation and upgrade acceptance remain pending.

## Before installation

Back up your data and current partitions outside the phone. Keep a matching
recovery backup: a power loss or failed write can leave a partially updated ROM.
Use TWRP with readable, mounted ext4 `/data`. Do not wipe, format or repartition
userdata. The package never performs those operations.

If TWRP cannot open the large ZIP64 ROM, keep the small matching launcher ZIP
beside its exact ROM payload and install the launcher from a mounted directory.
Do not sideload the launcher; it needs access to the sibling ROM file.

## Automatic path selection

- Fresh userdata uses the clean-install path without formatting.
- Existing Android data requires all six exact source images from the original
  model-specific `v35-beta`: system, vendor, boot, DTB, DTBO and AVB metadata.
- Other releases, changed boot images, modified system/vendor images and partial
  previous flashes are not approved sources. They are rejected before any write.
- Every payload chunk is checked before flashing, then read back after writing.
  FBE settings, application identities and model-specific vendor inputs are kept.

If the source check fails, do not bypass it or erase data. Restore the complete
matching backup or use a separately verified transition. A reboot after a partial
flash is not an accepted recovery procedure.
