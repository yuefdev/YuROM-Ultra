# Repository rules

## Source and records

Keep this repository limited to ROM source, build configuration, reusable tests,
licenses, maintained user/developer documentation, and required build inputs.

Do not write session transcripts, handoff notes, review reports, investigation
logs, device dumps, tombstones, disassembly output, or generated validation
reports anywhere inside the source checkout, including docs/, doc/, and ignored
folders. Do not paste personal identifiers or local absolute paths into source
comments, documentation, or commit messages.

Store such records outside the checkout. Use ARTISANROM_RECORDS_DIR when set;
otherwise use the sibling directory ../ArtisanROM_records. Resolve symlinks and
reject an output directory inside this checkout. Never commit that external
archive or a history backup. Temporary test fixtures belong in the OS temporary
directory. Build outputs/caches required by the build pipeline may remain in
out/; investigation and validation reports must use the external records directory.

The fixed partition layout inputs under target/beyond1lte/layouts/measurement
are an explicit exception: the build verifies their hashes and cross-checks
partition sizes. They are required source inputs, not a destination for new logs.

Before committing, inspect the staged path list and diff for accidental records
and personal data. Stage specific files rather than all untracked files.

## Architecture & Quick Map

This checkout builds **YuROM Ultra**: One UI 9 / Android 17 for the Exynos Galaxy S10e/S10/S10+ on top of the
ArtisanROM/UN1CA build system. Target models: SM-G970F (`beyond0lte`), SM-G973F (`beyond1lte`), SM-G975F
(`beyond2lte`). Stock vendor/kernel bases: G970FXXSGHWC2, G973FXXSGHWC1, G975FXXSGHWC2. Donor: S942BXXU4ZZH6.

Contract that every change must respect:

- Original partition layout, no repartitioning. `system` EROFS (stock cap about 5.98 GB, image about 5.82 GB),
  `vendor` ext4 (1.15 GB), `data` ext4 with FBE v2 (`aes-256-xts:aes-256-cts:v2`), SELinux Enforcing.
- Linux 4.14 kernel (ArtisanKRNL): no `open_tree`/`move_mount`; never overlay `/`, `/system`, `/vendor` roots.
- TWRP 3.7.0_9-1 installs: no ZIP64, no FBE decryption, `nuker.sh` kill switch required, stage ZIPs only in
  `/cache/yurom_ota` (400 MiB max) or unencrypted `/data/yurom_ota`; release ZIPs below 2 GB each.
- Before publishing any full release as public/Latest, physically install and boot-verify it on a connected test phone (with user authorisation); never mark an unbooted release as final without explicit override.

| Area | Script (under `scripts/`) |
| --- | --- |
| Candidate tree (system + vendor) | `prepare_oneui9_s10_candidate.py`, `prepare_s10_family_candidate.py` |
| Fix modules applied to the tree | `apply_s10_v35_fixes.py`, `s10_*.py` (one per feature: face, tethering, bixby key, vibrator, ...) |
| Image packing and checks | `make_oneui9_s10_images.py` (EROFS system, ext4 vendor, size and label checks) |
| Kernel and boot | `build_oneui9_s10_kernel.py`, `s10_boot_performance.py`, `prepare_s10_model_avb.py` |
| TWRP packages | `build_s10_twrp.py`, `build_s10_twrp_bootstrap.py`, `build_s10_tethering_hotfix.py` and other `build_s10_*_hotfix.py` |
| Updater and OTA | `build_yurom_updater.py`, `s10_yurom_updater.py`, `generate_yurom_ota_manifest.py` (schema 1), `packages/YuROMUpdater` |
| Installers and layouts | `target/beyond1lte/oneui9/installer/`, `target/beyond1lte/oneui9/stock-layout.json` |
| Tests | `scripts/tests/` (`python -m unittest discover -s scripts/tests`) |

Candidates in `out/candidates/`: current are `yurom-sm-g973f-v35-r37-face`, `yurom-sm-g970f-v35-r37-family`,
`yurom-sm-g975f-v35-r37-family`. Names containing `r31`, `r32` or `r36` are historical.

Pitfalls: Meta-OverlayFS modules hit `ENOSYS` for `open_tree` on 4.14; early-boot files (init rc, SELinux, fstab)
need a real flash; shipping any ADB key or test-PC enrolment file in a release is a security bug; TWRP cannot read
`/sdcard` on FBE devices.

Development helper: the workspace-level `yurom-dev` tool (live overlay, app test with crash/AVC report, unattended
TWRP flash, hotfix and ROM packaging) lives outside this checkout. Keep its generated output out of this tree.
