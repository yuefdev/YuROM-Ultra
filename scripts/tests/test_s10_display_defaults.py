#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Prove clean-data display defaults are seeded once without overriding user choices."""
import os
import json
import re
from pathlib import Path
import subprocess
import tempfile
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import s10_display_defaults

ROOT = Path(__file__).resolve().parents[2]


def main():
    with tempfile.TemporaryDirectory(prefix="s10-display-defaults-test-") as temporary:
        root = Path(temporary)
        binary = root / "bin"
        binary.mkdir()
        for name, text in {
            "getprop": 'case "$1" in ro.product.model) echo "${MODEL:-SM-G973F}";; ro.product.device) echo "${DEVICE:-beyond1}";; ro.build.version.sdk) echo 37;; esac',
            "app_process": '[ "${OVERLAY_FAIL:-0}" = 0 ] || exit 1; echo overlay >> "$FIXTURE/actions"',
            "cmd": 'case "$2" in get-user-preferred-display-mode) if [ -f "$FIXTURE/preferred" ]; then cat "$FIXTURE/preferred"; else echo "User preferred display mode: ${UNSET:--1 -1 0.0}"; fi;; set-user-preferred-display-mode) echo mode >> "$FIXTURE/actions"; echo "User preferred display mode: 1080 2280 60.000004" > "$FIXTURE/preferred";; *) exit 1;; esac',
            "settings": 'case "$*" in "--user 0 get system blue_light_filter_night_dim") cat "$FIXTURE/night-dim";; "--user 0 put system blue_light_filter_night_dim 0") echo 0 > "$FIXTURE/night-dim";; *) exit 1;; esac',
        }.items():
            path = binary / name
            path.write_text("#!/bin/sh\n" + text + "\n")
            path.chmod(0o755)
        script = root / "defaults.sh"
        source = (ROOT / "target/beyond1lte/oneui9/display/s10-display-defaults.sh").read_text()
        (root / "features.xml").write_text("<SEC_FLOATING_FEATURE_LCD_CONFIG_NIGHT_DIM>0</SEC_FLOATING_FEATURE_LCD_CONFIG_NIGHT_DIM>\n")
        (root / "night-dim").write_text("0\n")
        service = (ROOT / "target/beyond1lte/oneui9/display/s10-display-defaults.rc").read_text()
        assert "    seclabel u:r:shell:s0\n" in service, "The init-shell domain cannot run app_process or reach the display services"
        assert "directory=/data/local/tmp/s10-display-defaults\n" in source, "The shell domain can only write shell_data_file"
        script.write_text(source.replace("directory=/data/local/tmp/s10-display-defaults", "directory=" + str(root / "state"))
                         .replace("/system/etc/floating_feature.xml", str(root / "features.xml")))
        environment = dict(os.environ, PATH=str(binary) + ":" + os.environ["PATH"], FIXTURE=str(root))
        def run(**extra):
            return subprocess.run(["sh", str(script)], env=dict(environment, **extra), capture_output=True)
        assert run(MODEL="SM-G975F").returncode == 0 and not (root / "actions").exists()
        assert run(OVERLAY_FAIL="1").returncode != 0 and not (root / "state/applied-v1").exists()
        (root / "state").mkdir()
        (root / "state/applied-v1").write_text("s10-display-defaults-v1\n")
        assert run(OVERLAY_FAIL="1").returncode != 0 and not (root / "state/applied-v2").exists()
        assert run().returncode == 0
        assert (root / "actions").exists(), "Existing v1 geometry must migrate to asymmetric insets"
        assert (root / "state/applied-v2").is_file(), "Geometry migration needs its own once-only marker"
        assert (root / "actions").read_text().splitlines() == ["overlay", "mode"]
        (root / "preferred").write_text("User preferred display mode: 1440 3040 60.000004\n")
        assert run().returncode == 0 and (root / "actions").read_text().splitlines() == ["overlay", "mode"]
        (root / "night-dim").write_text("1\n")
        assert run().returncode == 0
        assert (root / "night-dim").read_text().strip() == "0", "An existing donor night-dim preference must migrate despite the geometry marker"
        assert (root / "actions").read_text().splitlines() == ["overlay", "mode"]
        (root / "night-dim").write_text("null\n")
        assert run().returncode == 0 and (root / "night-dim").read_text().strip() == "null"
        (root / "features.xml").write_text("<SEC_FLOATING_FEATURE_LCD_CONFIG_NIGHT_DIM>1</SEC_FLOATING_FEATURE_LCD_CONFIG_NIGHT_DIM>\n")
        (root / "night-dim").write_text("1\n")
        assert run().returncode == 0 and (root / "night-dim").read_text().strip() == "1"
        (root / "state/applied-v2").unlink()
        assert run().returncode == 0
        assert (root / "actions").read_text().splitlines() == ["overlay", "mode", "overlay"]
        assert "1440 3040" in (root / "preferred").read_text()
        profiles = json.loads((ROOT / "target/beyond1lte/oneui9/display/profiles.json").read_text())["models"]
        for model, profile in profiles.items():
            (root / "state/applied-v2").unlink()
            (root / "preferred").unlink()
            before = len((root / "actions").read_text().splitlines())
            assert run(MODEL=model, DEVICE=profile["device"], UNSET="null").returncode == 0
            assert (root / "actions").read_text().splitlines()[before:] == ["overlay", "mode"]
            width = float(re.search(r"H -([0-9.]+)", profile["cutout"])[1])
            assert profile["portrait_indicator_padding_dp"] - width >= 6
            assert profile["default_density"] == (480 if model == "SM-G970F" else 420)
            assert 0 < profile["portrait_corner_padding_dp"] < width
        android = ROOT / "out/host-tools/android-sdk-36/platform/android-36-ext19/android.jar"
        source = ROOT / "packages/ArtisanControl/src/com/artisanrom/control"
        probe = ROOT / "scripts/tests/android/artisan-settings/StatusBarInsetsProbe.java"
        subprocess.run(["javac", "--release", "8", "-classpath", str(android), "-d", str(root),
                        str(source / "Config.java"), str(source / "S10IndicatorInsets.java"), str(probe)], check=True)
        subprocess.run(["java", "-ea", "-cp", str(root) + os.pathsep + str(android),
                        "com.artisanrom.control.StatusBarInsetsProbe"], check=True)
        assert hasattr(s10_display_defaults, "require_indicator_adapter"), "Smaller corner padding must reject a bundle without camera protection"
        system = root / "system"
        for name in ("framework/framework.jar", "system_ext/priv-app/SystemUI/SystemUI.apk"):
            path = system / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(name.encode())
        owner = "Lcom/android/systemui/statusbar/phone/IndicatorGardenAlgorithmNoCutout;"
        methods = ["calculateLeftPadding()I", "calculateRightPadding()I", "calculateCenterContainerMaxWidth()I",
                   "calculateLeftContainerMaxWidth(Lcom/android/systemui/statusbar/phone/IndicatorGarden;)I",
                   "calculateRightContainerMaxWidth(Lcom/android/systemui/statusbar/phone/IndicatorGarden;)I"]
        adapter = {"patches": [{"target": "systemui", "class": owner, "method": method} for method in methods],
                   "outputs": {"framework.jar": s10_display_defaults.digest(system / "framework/framework.jar"),
                               "systemui.apk": s10_display_defaults.digest(system / "system_ext/priv-app/SystemUI/SystemUI.apk")}}
        s10_display_defaults.require_indicator_adapter(system, adapter)
        for bad in ({}, dict(adapter, patches=adapter["patches"][:-1]),
                    dict(adapter, outputs=dict(adapter["outputs"], **{"systemui.apk": "0" * 64}))):
            try:
                s10_display_defaults.require_indicator_adapter(system, bad)
            except ValueError:
                pass
            else:
                raise AssertionError("An absent, incomplete or mismatched camera-inset adapter was accepted")
    print("PASS: model guards, failed/once-only geometry migration, preserved FHD choices and asymmetric camera clearance")


if __name__ == "__main__":
    main()
