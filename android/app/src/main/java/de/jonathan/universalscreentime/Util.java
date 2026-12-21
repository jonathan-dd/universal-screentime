package de.jonathan.universalscreentime;

import android.app.AppOpsManager;
import android.content.Context;
import android.provider.Settings;

import java.util.Locale;

public final class Util {
    private Util() {}

    public static String formatClock(double seconds) {
        long s = Math.max(0, (long) Math.ceil(seconds));
        long h = s / 3600;
        long m = (s % 3600) / 60;
        long sec = s % 60;
        if (h > 0) {
            return String.format(Locale.GERMANY, "%d:%02d:%02d", h, m, sec);
        }
        return String.format(Locale.GERMANY, "%d:%02d", m, sec);
    }

    public static String formatDuration(double seconds) {
        long min = Math.max(0, (long) Math.round(seconds / 60.0));
        long h = min / 60;
        long m = min % 60;
        if (h > 0) {
            return h + " h " + m + " min";
        }
        return m + " min";
    }

    public static boolean hasUsageAccess(Context context) {
        try {
            AppOpsManager appOps = (AppOpsManager) context.getSystemService(Context.APP_OPS_SERVICE);
            if (appOps == null) {
                return false;
            }
            int mode = appOps.unsafeCheckOpNoThrow(
                    AppOpsManager.OPSTR_GET_USAGE_STATS,
                    android.os.Process.myUid(),
                    context.getPackageName());
            return mode == AppOpsManager.MODE_ALLOWED;
        } catch (Exception e) {
            return false;
        }
    }

    public static boolean hasOverlay(Context context) {
        return Settings.canDrawOverlays(context);
    }

    public static int dp(Context context, int value) {
        return Math.round(value * context.getResources().getDisplayMetrics().density);
    }
}
