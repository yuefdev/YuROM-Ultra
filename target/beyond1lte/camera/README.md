# Experimental Camera 16 input

`scripts/prepare_s10_family_candidate.py --modern-camera` opts into the signed
Samsung Camera `16.0.00.66` input for SM-G970F, SM-G973F and SM-G975F.
Add the flag to the usual family preparation command; its other required inputs
and preservation checks still apply. The default retains the stock camera.

Place the original APK at
`out/inputs/samsung-camera-extremerom-sixteen-v1/SamsungCamera.apk`.
Its SHA-256 must be
`f5742cd9c0b4195d72aea60e7da1547173bb5900b06d7f156732714913fcd4b4`.
The source is ExtremeXT/ExtremeROM commit
`554241f8f0596c8ef60d2e7ce339d06528357d2b`, under
`prebuilts/samsung/e2sxxx/system/priv-app/SamsungCamera/`.
Concatenate `SamsungCamera.apk.00` and `.01` in that order. Verify the pinned hash
and the original Samsung platform signature before using the input.

The staging layer keeps the signed APK unchanged and installs its 18 embedded
ARM64 JNI libraries together. It removes the old app profile and icon-only
overlay, so the application supplies its own icon. Sensor configuration, vendor,
HAL, kernel and package verification remain unchanged. Other legacy private
processing libraries are retained for the S10 hardware.

Camera 16's version enum stops at One UI 8. Prepare its scoped framework bundle
with `scripts/build_s10_camera_version_compat.py`, supplying the existing native
`--bundle`, a new `--output`, external `--records`, and the installed `--build-tools`.
Use that output as the family command's `--bundle`. Only this Camera package's
`SemSystemProperties.getInt("ro.build.version.oneui", ...)` read of `90000` returns
the supported `80000` value; system properties, other applications and the signed
APK remain unchanged. Staging rejects a framework without the verified adapter.
The pure-Java scope regression is `scripts/tests/test_s10_camera_version_compat.py`.
The same bundle removes only the quick-setting high-resolution toggle when this
Camera version's own resource map omits it. The adapter filters both the initial
menu table and later presenter refresh requests, which the photo mode constructs
independently. Its view hook becomes active only after the package/version check
for `1600066000`; supported menu commands and sensor capabilities are unchanged.
`scripts/tests/test_s10_camera_menu_compat.py` checks this contract and preserves
the presenter's return values and original exceptions.

For SM-G973F HWC1, the bundle also restores the legacy second picture stream that
Camera 12 creates when HAL feature `20` advertises it. The hook runs as the main
layout finishes inflation, before the engine starts. It retains logical camera
`20` and adds physical camera `50`'s largest advertised JPEG size matching the
selected aspect ratio. The primary stream, existing extra streams, front camera
and video connections are preserved. Missing capability or unexpected camera
mapping leaves the original connection intact. The package, version, vendor
device and platform checks are covered by
`scripts/tests/test_s10_camera_stream_compat.py`; physical-device acceptance is
still required.

Modern staging also supplies the donor's `250` ms QR detection interval when the
stock feature set omits `SEC_FLOATING_FEATURE_CAMERA_CONFIG_QRCODE_INTERVAL`.
Camera16 otherwise passes `-1` to a non-negative Core2 timer and aborts after
starting preview. Existing valid intervals and sensor features are retained;
this scheduling value does not enable a sensor or processing capability.

The installed donor Simba library also needs its `image_codec.samsung.v2` software
node registration in the retained processing inventory. Without it, Camera16
selects `ImageCodecDummyNode` and aborts while saving a photo. Staging checks the
exact public library hash before registering this codec; conflicting or duplicate
versions are rejected. Other processing entries and hardware capabilities remain
unchanged. Static factory checks do not establish successful device encoding.

This is an experimental Android 16-era application, not a Camera 17 input.
Native dependency resolution and ELF constructor checks under QEMU do not
exercise JNI registration, processing-node selection, Android app namespaces,
preview or capture. Missing processing libraries must not be replaced
with fabricated capabilities. Keep device acceptance pending until front/rear
preview, lens switching, photo saving and video with audio pass on each model.

The focused Linux/root regression uses the verified input and candidate fixtures:

```sh
python3 -B -m unittest scripts.tests.test_s10_modern_camera
```
