# Samsung Camera launcher icon

This code-free system overlay uses Samsung Camera 15.0.02.40's adaptive icon.
It preserves the model's existing Camera APK, native libraries and Samsung signer.
Custom launcher icon packs keep their existing precedence.
The target is `mipmap/tw30_icon_camera`, including all six original day/night
density configurations. The unrelated `drawable/ic_launcher` is not used by
the original S10 Camera's launcher activity.

The build requires the original Samsung-signed resource reference at
`out/inputs/s10-camera-icon-reference-v2/SamsungCamera.apk`, SHA-256
`d16ac508b5bc522671ee4c1b9de0f93b7ce1a90d032ee908e236c52221be2afe`.
Source: ExtremeROM commit `2056320784b7d1d88f9e7025f86f7bbd39945d6b`,
`prebuilts/samsung/e2sxxx/system/priv-app/SamsungCamera/SamsungCamera.apk.00`
and `.01`. Only the original icon images are included; Samsung's executable
code and other camera resources are not redistributed in the overlay.
