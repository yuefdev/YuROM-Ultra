# S10-family display defaults

The model registry is `profiles.json`. Its cutout paths match each model's
Samsung HWC1/HWC2 vendor RRO and the corresponding
[ExtremeROM target overlays](https://github.com/ExtremeXT/ExtremeROM/tree/2056320784b7d1d88f9e7025f86f7bbd39945d6b/target).
LineageOS beyond0lte/beyond2lte configurations independently confirm the
single-camera versus wider dual-camera exclusion areas.

| Model | Native panel | First-install mode | Density | Portrait corner padding |
|---|---|---|---|---|
| SM-G970F | 1080×2280 | 1080×2280, 60 Hz | 480 dpi | 19.33 dp |
| SM-G973F | 1440×3040 | 1080×2280, 60 Hz | 420 dpi | 25.14 dp |
| SM-G975F | 1440×3040 | 1080×2280, 60 Hz | 420 dpi | 21.43 dp |

The corner values preserve the stock RRO's 58/88/75 pixels at native densities
480/560/560 dpi. `S10IndicatorInsets` adds camera clearance only to the affected
physical side using the current cutout bounds, safe insets and density. Clearance
is at least 6 dp or the existing camera-side padding, whichever is larger.
Container widths use the same asymmetric insets. The registry's older
`portrait_indicator_padding_dp` values remain nominal camera reservations for
manifest compatibility; they are no longer applied symmetrically as corner padding.
S10e/S10+ values remain subject to physical model acceptance.

The native display preference is seeded only when none exists. Density is
provided by the model's preserved vendor properties. The `applied-v2` marker
migrates existing v1 geometry once and preserves subsequent overlay choices;
an existing resolution preference survives that migration. All code and
configuration required to recreate these settings after Format Data live in
the ROM system image.
