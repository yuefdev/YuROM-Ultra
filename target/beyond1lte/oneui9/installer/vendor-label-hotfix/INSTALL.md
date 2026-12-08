# YuROM Ultra R32 - vendor root label hotfix

Fixes the boot loop (or a hang on the boot logo) of the first R32 images on
SM-G970F, SM-G973F and SM-G975F. The released vendor image had no SELinux label
on the root of its filesystem, so `apexd-bootstrap` was denied access to `/vendor`
in Enforcing mode and the phone rebooted.

This ZIP changes only that label. SELinux stays Enforcing, userdata is not touched
and no other partition is written.

## Install

1. Boot TWRP. Do not format anything.
2. Install this ZIP (Install, select the ZIP, swipe). Keep `/vendor` and `/system`
   unmounted; the ZIP unmounts `/vendor` itself.
3. The output must end with `Readback passed` or `Label set and read back`.
4. Reboot System. The first boot can take several minutes.

Running it twice is harmless: it reports that the label is already present.

If it stops with an error, nothing was changed. Do not reboot into a half-written
state; reinstall the matching R32 package instead.

Fresh installations of the R33 packages already contain the label; this ZIP is
not needed for them.
