// SPDX-License-Identifier: GPL-3.0-or-later
package com.yurom.updater;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/** Re-registers periodic JobScheduler update check after reboot. */
public final class BootReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context context, Intent intent) {
        if (intent != null && Intent.ACTION_BOOT_COMPLETED.equals(intent.getAction())) {
            UpdateCheckJobService.syncSchedule(context.getApplicationContext());
        }
    }
}
