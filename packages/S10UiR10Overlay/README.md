# S10UiR10Overlay

Static system RRO (`com.artisanrom.s10.ui.r10`, `priority=100`, target `android`) and shared asset bundle
installed to `/system/product/overlay/S10UiR10Overlay/S10UiR10Overlay.apk` for YuROM Ultra R37 r10 on
Exynos Galaxy S10 series (`SM-G970F`, `SM-G973F`, `SM-G975F`).

## Scope

1. **Per-model cutout and status-bar alignment (`res/beyond*lte/values/cutout.xml`)**
   Overrides `framework-res__m1sxxx__auto_generated_rro_product.apk` (`priority=1`), which erased
   `config_mainBuiltInDisplayCutout` and forced fixed-pixel M-series bar metrics, back onto stock
   Samsung S10e / S10 / S10+ `dp` cutout paths and indicator margins (`status_bar_scale_garden_fixed_ratio=0`).
2. **Softer linear vibrator curves (`res/values/vibrator.xml`)**
   Provides softer 6-step `config_valuesOfDefault*MagnitudeLevel*` fallbacks and calm default intensities
   matched with `VibrationSettings` / `VibratorController` linear HAL unstubbing in `services.jar`.
3. **Offline About Phone illustrations (`assets/device_SM-G97*.png`)**
   Supplies transparent `320x320` model-accurate S10e (flat single cutout), S10 (curved Edge single cutout),
   and S10+ (curved Edge dual-pill cutout) artwork read by `SecSettings` when SCPM has not downloaded
   `DeviceImage.png`.

## Hardware Note (`SM-G970F`)

Galaxy S10e (`SM-G970F`) physically lacks the rear MAX86915 HRM/SpO2 optical sensor chip present on
`SM-G973F` and `SM-G975F`. No HRM/SpO2 `floating_feature` tags or HAL shims are fabricated for `SM-G970F`.
