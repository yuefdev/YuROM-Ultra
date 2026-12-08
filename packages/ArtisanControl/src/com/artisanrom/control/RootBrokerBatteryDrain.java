// SPDX-License-Identifier: GPL-3.0-or-later
package com.artisanrom.control;

import android.os.SystemClock;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Paths;
import java.util.concurrent.TimeUnit;

/** Local-only drain warning; never changes clocks, thermal controls or charging. */
public final class RootBrokerBatteryDrain {
    static final long WINDOW_MS = 30 * 60 * 1000L;
    static final long COOLDOWN_MS = 6 * 60 * 60 * 1000L;
    private long started = -1, lastWarning = -COOLDOWN_MS;
    private int baseline;

    static boolean rapidDrain(long elapsed, int lostPercent) {
        // A meaningful 30-minute unplugged sample; ignore gauge jumps and
        // stale windows rather than guessing from a single instantaneous read.
        return elapsed >= WINDOW_MS && elapsed <= 2 * WINDOW_MS
                && lostPercent >= 10 && lostPercent <= 40
                && lostPercent * 3600000L >= 20 * elapsed;
    }

    private void sample() throws Exception {
        String status = read("status");
        int capacity = Integer.parseInt(read("capacity"));
        long now = SystemClock.elapsedRealtime();
        if (!"Discharging".equals(status) || capacity < 0 || capacity > 100) {
            started = -1;
            return;
        }
        if (started < 0 || capacity > baseline) {
            started = now;
            baseline = capacity;
            return;
        }
        long elapsed = now - started;
        if (elapsed < WINDOW_MS) return;
        int lost = baseline - capacity;
        if (rapidDrain(elapsed, lost) && now - lastWarning >= COOLDOWN_MS) {
            String message = "Pil son 30 dakikalık ölçümde hızlı azaldı. OC ayarın değiştirilmedi. "
                    + "İstersen Performans ayarlarından daha düşük bir profil seçebilirsin.";
            Process command = new ProcessBuilder("cmd", "notification", "post", "-t", "Hızlı pil tüketimi",
                    "artisan-battery-drain", message).redirectErrorStream(true).start();
            if (!command.waitFor(10, TimeUnit.SECONDS)) command.destroy();
            else if (command.exitValue() == 0) lastWarning = now;
        }
        started = now;
        baseline = capacity;
    }

    private static String read(String node) throws Exception {
        return new String(Files.readAllBytes(Paths.get("/sys/class/power_supply/battery/" + node)),
                StandardCharsets.US_ASCII).trim();
    }

    public void start() {
        Thread worker = new Thread(() -> {
            for (;;) {
                try { sample(); } catch (Exception ignored) { started = -1; }
                try { Thread.sleep(60000); } catch (InterruptedException stop) { return; }
            }
        }, "artisan-drain-warning");
        worker.setDaemon(true);
        worker.start();
    }
}
