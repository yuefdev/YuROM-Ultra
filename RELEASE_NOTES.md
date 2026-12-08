# YuROM Ultra V35 R37 r10 — Release Notes

## Highlights

- Photo Assist AI Eraser: bundled CPU `ailasso.info` and TFLite v3 `ailasso.tflite` from the ROM's matting model and patched `lib64/libsrib_CNNInterface.camera.samsung.so` SNAP OpenV5->OpenV3 vtable compatibility so AI Eraser runs on S10 SNAP HIDL
- Photo Assist Create Save/Keep Editing Fix: fixed the `PhotoRemasterServiceClient` and `ProgressUpdateClient` `bindService()` deadlock in `framework.jar` that froze Save as copy and Keep editing
- Language Packs & Galaxy S26 (`essi`) Hooks: added freestanding 78-export `lib64/libenn_user_lib.so` plus `services.jar` `SystemConfig` loading to resolve Galaxy Store `-9` (`INSTALL_FAILED_MISSING_SHARED_LIBRARY`), and updated `GalaxyAiHooks` to `essi` while excluding Settings, Camera, SystemUI, Updater, and GMS
- Camera Video Pause/Resume Fix: patched `lib64/libstagefright.so` to pass `-1LL` across video recording pauses, keeping video timestamps continuous after resume (with zero `/vendor` modifications)
- Per-Model Cutout & Status Bar Alignment: added priority-100 static `S10UiR10Overlay` (`beyond0lte`/`beyond1lte`/`beyond2lte` `dp` cutout paths and `status_bar_scale_garden_fixed_ratio=0`) plus `SystemUI` `IndicatorGardenAlgorithmNoCutout` camera top margin alignment
- Softer Exynos Linear Haptics: switched off DC-motor fallback, unstubbed `VibratorController$NativeWrapper` linear HAL methods, softened `setAmplitude` and haptic magnitude curves, and exposed all vibration intensity sliders in Settings
- About Phone Polish & S10e Hardware Accuracy: restored per-model brand names (`Galaxy S10e`/`Galaxy S10`/`Galaxy S10+` including dirty upgrades via `SecDeviceInfoUtils`) and `320x320` offline device artwork (`SM-G970F` physically lacks rear HRM/SpO2 sensor hardware, so none is spoofed)
- No-Format Dirty Upgrade: supported directly from `v35-beta` and `R37 r1–r9`, preserving `/vendor`, KernelSU-Next 3.4.2 boot compatibility, `/data` FBE v2, and installed apps

## Validation Status & Notes

- **Validation status**: All 3 models (`SM-G970F`, `SM-G973F`, `SM-G975F`) passed full host verification (EROFS `fsck.erofs --extract` + kernel-4.14 `dump.erofs`, EXT4 `e2fsck -fn`, combined `secilc -N` with 0 new neverallows, 6-partition multipart readback, `libstagefright.so` disassembly check, `zipalign` / `apksigner` / `privapp-permissions`, `S10UiR10Overlay` + `SystemUI` + `services.jar` + `SecSettings` OEM certificate retention checks). `SM-G973F` was physically flashed and live-verified on device across all 7 R10 fixes; `SM-G970F` and `SM-G975F` remain host-verified and await physical device testing.
- **S10e (`SM-G970F`) hardware note**: Galaxy S10e physically lacks the rear optical HRM/SpO2 sensor present on `SM-G973F` and `SM-G975F`, so no HRM/SpO2 software spoofing is included.
- **Partition continuity**: `/vendor`, standard and KernelSU-Next 3.4.2 boot images (`close_range()` backport + `enforcing=1`), `dtb`, `dtbo`, and `vbmeta` carry over byte-for-byte from `R37 r9`.
- **KernelSU-Next 3.4.2**: Shipped as self-healing `Apply` and `Revert` TWRP/OTA ZIPs under `Optional KernelSU Next 3.4.2/`. Never flash raw `boot.img` via official TWRP.

## Partition Free Space Budgets (Stock Exynos S10 Layout, No Repartition)

| Model | `system.img` (EROFS `-z lz4hc,9`, cap 5,976,883,200 B) | `vendor.img` (EXT4, 1,153,433,600 B) |
| --- | --- | --- |
| `SM-G970F` | 5,770,752,000 B (196.58 MiB free) | 107.45 MiB free (68609 inodes) |
| `SM-G973F` | 5,771,186,176 B (196.17 MiB free) | 67.66 MiB free (68595 inodes) |
| `SM-G975F` | 5,771,190,272 B (196.16 MiB free) | 37.59 MiB free (68594 inodes) |
