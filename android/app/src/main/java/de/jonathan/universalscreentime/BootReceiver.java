package de.jonathan.universalscreentime;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

public class BootReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context context, Intent intent) {
        if (!Prefs.isProtectionEnabled(context)) {
            return;
        }
        try {
            context.startForegroundService(new Intent(context, GuardService.class));
        } catch (Exception ignored) {
            // Some Android versions restrict FGS starts from boot; the user
            // can always open the app to start protection again.
        }
    }
}
