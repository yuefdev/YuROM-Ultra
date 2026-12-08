#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise the production Java tuning policy against isolated host fixtures."""
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[2]
ANDROID_JAR = ROOT / "out/host-tools/android-sdk-36/platform/android-36-ext19/android.jar"

BROKER_PROBE_JAVA = r'''package com.artisanrom.control;

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.util.Arrays;

public final class BrokerReadyProbe {
    private static void check(boolean ok, String msg) {
        if (!ok) throw new AssertionError(msg);
    }
    private static void write(Path p, String content) throws Exception {
        Files.createDirectories(p.getParent());
        Files.write(p, content.getBytes(StandardCharsets.UTF_8));
    }
    public static void main(String[] args) throws Exception {
        Path root = Paths.get(args[0]);
        String unrooted = "2979c0efe7ad7c2c63c792e6a4e7ca1676387a78588f8bdf12a90c723d1b5fcc";
        String ksun = "08fa08fb43f0ea7a6e8f2f496edb5486ac12473cbe12ecb6860bf2edf8d843f3";
        String other = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
        check(RootBrokerPerformance.isBootHashAllowed(unrooted, Arrays.asList(unrooted, ksun), unrooted), "primary hash allowed");
        check(RootBrokerPerformance.isBootHashAllowed(unrooted, Arrays.asList(unrooted, ksun), ksun), "KSUN allowed_boot_sha256 allowed");
        check(!RootBrokerPerformance.isBootHashAllowed(unrooted, Arrays.asList(unrooted, ksun), other), "unknown hash denied");
        check(!RootBrokerPerformance.isBootHashAllowed(unrooted, Arrays.asList(unrooted, ksun), "bad"), "malformed hash denied");

        check(!RootBrokerPerformance.isVerifiedYuromOcKernel(root), "empty tree must not verify");
        write(root.resolve("proc/version"), "Linux version 4.14.356-openela-rc1-ArtisanKRNL-v3.1.5+ #4 SMP PREEMPT\n");
        write(root.resolve("sys/devices/system/cpu/cpufreq/policy6/scaling_available_frequencies"), "520000 2730000 3016000\n");
        write(root.resolve("sys/kernel/gpu/gpu_freq_table"), "806000 650000\n");
        for (String d : new String[]{"lit", "mid", "big", "g3d"}) {
            write(root.resolve("sys/power/percent_margin/" + d + "_margin_percent"), "-3\n");
        }
        check(RootBrokerPerformance.isVerifiedYuromOcKernel(root), "verified YuROM OC kernel must pass");

        write(root.resolve("sys/power/percent_margin/big_margin_percent"), "-4\n");
        check(!RootBrokerPerformance.isVerifiedYuromOcKernel(root), "out-of-range margin -4 must fail");
        write(root.resolve("sys/power/percent_margin/big_margin_percent"), "0\n");
        check(RootBrokerPerformance.isVerifiedYuromOcKernel(root), "zero margin must pass");

        write(root.resolve("sys/devices/system/cpu/cpufreq/policy6/scaling_available_frequencies"), "520000 2730000\n");
        check(!RootBrokerPerformance.isVerifiedYuromOcKernel(root), "missing 3016000 must fail");
        write(root.resolve("sys/devices/system/cpu/cpufreq/policy6/scaling_available_frequencies"), "520000 3016000\n");
        write(root.resolve("proc/version"), "Linux version 4.14.113-stock\n");
        check(!RootBrokerPerformance.isVerifiedYuromOcKernel(root), "non-ArtisanKRNL must fail");

        check(RootBrokerPerformance.isBootStateAllowed("applied", "0", false), "applied allowed");
        check(RootBrokerPerformance.isBootStateAllowed("", "1", true), "empty state after boot_completed on verified kernel allowed");
        check(!RootBrokerPerformance.isBootStateAllowed("", "0", true), "empty state before boot_completed blocked");
        check(!RootBrokerPerformance.isBootStateAllowed("applying", "1", true), "applying state blocked");
        for (String blocked : new String[]{"disabled", "failed", "interrupted"}) {
            check(!RootBrokerPerformance.isBootStateAllowed(blocked, "1", true), blocked + " must stay blocked");
        }
        System.out.println("PASS: RootBrokerPerformance allowed_boot_sha256, verified kernel fallback and state gating checks");
    }
}
'''

if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="s10-adaptive-performance-") as directory:
        source = ROOT / "packages/ArtisanControl/src/com/artisanrom/control/RootBrokerPerformancePolicy.java"
        probe = ROOT / "scripts/tests/android/artisan-settings/PerformancePolicyProbe.java"
        learner = source.with_name("RootBrokerPerformanceLearner.java")
        subprocess.run(["javac", "--release", "8", "-d", directory, str(source), str(learner), str(probe)], check=True)
        subprocess.run(["java", "-cp", directory, "com.artisanrom.control.PerformancePolicyProbe"], check=True)

        broker_dir = Path(directory) / "broker"
        broker_dir.mkdir()
        broker = source.with_name("RootBrokerPerformance.java")
        broker_probe = broker_dir / "BrokerReadyProbe.java"
        broker_probe.write_text(BROKER_PROBE_JAVA)
        fixture_tree = Path(directory) / "rootfs"
        fixture_tree.mkdir()
        subprocess.run(
            ["javac", "--release", "8", "-classpath", str(ANDROID_JAR), "-d", str(broker_dir),
             str(source), str(learner), str(broker), str(broker_probe)],
            check=True,
        )
        subprocess.run(["java", "-cp", str(broker_dir), "com.artisanrom.control.BrokerReadyProbe", str(fixture_tree)], check=True)
