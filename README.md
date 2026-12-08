<div align="center">
  <h1>YuROM Ultra</h1>
  <p><strong>One UI 9 · Android 17 · Exynos Galaxy S10 Series</strong></p>
  <p>Full port build system, compatibility patches, native controls and kernel source modifications for SM-G970F, SM-G973F and SM-G975F.</p>
  <p>
    <a href="https://github.com/yuefdev/YuROM-Ultra/releases/tag/v35-r37-r10"><img src="https://img.shields.io/badge/V35_R37_r10-Latest-238636?style=for-the-badge" alt="V35 R37 r10 — Latest"></a>
    <img src="https://img.shields.io/badge/One_UI-9-2563eb?style=for-the-badge" alt="One UI 9">
    <img src="https://img.shields.io/badge/Android-17-3DDC84?style=for-the-badge&logo=android&logoColor=white" alt="Android 17">
    <a href="LICENSE"><img src="https://img.shields.io/badge/Licence-GPLv3-64748b?style=for-the-badge" alt="GNU GPL version 3"></a>
  </p>
  <p>
    <a href="https://drive.google.com/drive/folders/1NkH6FDv3_ZqiZIQniS-bVumDVDRAXLCO"><strong>Google Drive — R37 r10</strong></a>
    &nbsp;·&nbsp; <a href="https://github.com/yuefdev/YuROM-Ultra/releases/tag/v35-r37-r10"><strong>GitHub Release</strong></a>
    &nbsp;·&nbsp; <a href="RELEASE.md">Installation guide</a>
    &nbsp;·&nbsp; <a href="RELEASE_NOTES.md">Release notes</a>
    &nbsp;·&nbsp; <a href="kernel/exynos9820-r37/README.md">Kernel sources (GPLv2)</a>
    &nbsp;·&nbsp; <a href="https://xdaforums.com/t/4805709/">XDA thread</a>
  </p>
</div>

---

## What is in this repository (`release/v35-r37`)

This branch holds the full **YuROM Ultra V35 R37 r10** source tree (derived from ArtisanROM / UN1CA under **GPL-3.0**, see [`LICENSE`](LICENSE)) alongside the complete GPLv2 kernel diff, KernelSU-Next `3.4.2` backport patches and shipping `.config` files under [`kernel/exynos9820-r37/`](kernel/exynos9820-r37/README.md).

- `scripts/` — ROM assemblers (`build_r37_r10_release.py`, `make_oneui9_s10_images.py`), Photo Assist / video pause / Exynos haptics / display / Galaxy AI patches, SELinux policy validators (`secilc -N`), EROFS `lz4hc,9` packers and multipart TWRP packagers.
- `scripts/tests/` — host unit tests covering Photo Assist, video pause timestamps, UI overlays/haptics, Galaxy AI hooks, `YuROMUpdater` and multipart packaging.
- `packages/ArtisanControl/` & `packages/YuROMUpdater/` — full Java source for Settings → YuROM Ultra (`ArtisanControl`) and the in-ROM OTA updater (`com.yurom.updater`).
- `target/beyond1lte/oneui9/` — device-specific overlays (`S10UiR10Overlay`, cutout geometry), display profiles, init scripts, performance profiles and TWRP `update-binary` installers.
- `kernel/exynos9820-r37/` — full diff (`0000-r37-base-kernel-modifications.patch`) over [ArtisanRomS10/android_kernel_samsung_exynos9820](https://github.com/ArtisanRomS10/android_kernel_samsung_exynos9820) commit `a97afb2c431802523a89fb875a3faadb7dcaac26`, `close_range()` backport, KernelSU-Next `3.4.2` hooks (`465490a26667ba4cf00b3be975a7e28e53978829`) and all six shipping `.config` files.

## Highlights in R37 r10

- **Photo Assist AI Eraser:** bundles matching `ailasso.info` and `ailasso.tflite` matting assets and patches `lib64/libsrib_CNNInterface.camera.samsung.so` SNAP vtable compatibility (`OpenV5 -> OpenV3`) so AI Eraser runs on S10 SNAP HIDL `1.2`.
- **Photo Assist Create Freeze Fix:** resolves the `PhotoRemasterServiceClient` / `ProgressUpdateClient` `bindService()` deadlock in `framework.jar` when choosing **Save as copy** or **Keep editing**.
- **Language Packs (`-9`) & Galaxy S26 (`essi`) Hooks:** ships standalone `lib64/libenn_user_lib.so` plus `SystemConfig` loading and updated `GalaxyAiHooks` (`essi`).
- **Camera Video Pause/Resume:** patches `lib64/libstagefright.so` to pass `-1LL` across recording pauses so resumed footage plays smoothly without freezing on a still frame.
- **Cutout, Linear Haptics & About Phone:** aligns the status bar battery margin on `beyond1lte` (`S10UiR10Overlay` + `SystemUI`), softens Exynos linear vibration curves with all four intensity sliders visible in Settings, and restores per-model About Phone brand names (`Galaxy S10e` / `Galaxy S10` / `Galaxy S10+` even on dirty upgrades) plus `320x320` device illustrations.
- **S10e Hardware Note:** `SM-G970F` physically lacks the rear optical HRM/SpO2 sensor present on `SM-G973F` and `SM-G975F`, so none is spoofed.

See [`RELEASE_NOTES.md`](RELEASE_NOTES.md) for the full changelog and partition space budgets.

## Supported Models & Validation Status

| Device | Model | Codename | Stock Firmware Base | R37 r10 Status |
| --- | --- | --- | --- | --- |
| Galaxy S10e | **SM-G970F** | `beyond0lte` | `G970FXXSGHWC2` | Host-built & RO-audited (`secilc -N rc=0`, EROFS verified); physical S10e boot test pending |
| Galaxy S10 | **SM-G973F** | `beyond1lte` | `G973FXXSGHWC1` | **Physically flashed & live-verified** across all 7 R10 fixes (`Enforcing`, FBE v2 intact) |
| Galaxy S10+ | **SM-G975F** | `beyond2lte` | `G975FXXSGHWC2` | Host-built & RO-audited (`secilc -N rc=0`, EROFS verified); physical S10+ boot test pending |

**Exynos 9820 variants only.** Snapdragon models, Korean N variants and the S10 5G are not supported.

## Downloads — R37 r10

- **[GitHub Release `v35-r37-r10` (Latest — all assets & SHA-256 lists)](https://github.com/yuefdev/YuROM-Ultra/releases/tag/v35-r37-r10)**
- **[Google Drive — R37 r10 Root Folder](https://drive.google.com/drive/folders/1NkH6FDv3_ZqiZIQniS-bVumDVDRAXLCO)**:
  - [Galaxy S10e (SM-G970F)](https://drive.google.com/drive/folders/1Dqi7E751r3v_IS727dharonm0LKMoMcj)
  - [Galaxy S10 (SM-G973F)](https://drive.google.com/drive/folders/1RjqF1pEOxUepAYxgvtLxfafBUACgUk19)
  - [Galaxy S10+ (SM-G975F)](https://drive.google.com/drive/folders/1peXPy4_POwfj9ylx1BH8LodDXcRejLSF)
  - [Optional KernelSU Next 3.4.2 (`Apply` / `Revert` ZIPs & kernel patches)](https://drive.google.com/drive/folders/1hpmSs86YEncW8gaZi8JIIXg7LJMfL9uc)
- Detailed install & dirty-upgrade instructions (`v35-beta` and `R37 r1–r9` supported without wiping `/data`): [`RELEASE.md`](RELEASE.md) and [`INSTALLATION_R37_r10.md`](INSTALLATION_R37_r10.md).

## Security & Attestation Notes

A custom ROM with an unlocked bootloader is not equivalent to certified stock firmware. Stock encryption (`FBE v2`), SELinux `Enforcing` and existing lock-screen / authentication protections remain enabled; no private keys, test ADB keys or lock-screen bypasses are bundled.
