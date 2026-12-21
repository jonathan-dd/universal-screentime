package de.jonathan.universalscreentime;

import android.content.Context;
import android.content.SharedPreferences;

import java.util.HashSet;
import java.util.Set;

public final class Prefs {
    private static final String FILE = "screentime";
    public static final String DEFAULT_SERVER = "http://192.168.2.194:8787";

    public static final String K_SERVER = "server_url";
    public static final String K_TOKEN = "token";
    public static final String K_ENABLED = "protection_enabled";
    public static final String K_APPS = "blocked_apps";
    public static final String K_SNAPSHOT = "cached_snapshot";
    public static final String K_SNAPSHOT_MS = "cached_snapshot_local_ms";
    public static final String K_STATUS = "status_line";

    private Prefs() {}

    private static SharedPreferences sp(Context context) {
        return context.getApplicationContext().getSharedPreferences(FILE, Context.MODE_PRIVATE);
    }

    public static String getServerUrl(Context context) {
        return sp(context).getString(K_SERVER, DEFAULT_SERVER);
    }

    public static void setServerUrl(Context context, String url) {
        sp(context).edit().putString(K_SERVER, url == null ? "" : url.trim()).apply();
    }

    public static String getToken(Context context) {
        return sp(context).getString(K_TOKEN, "");
    }

    public static void setToken(Context context, String token) {
        sp(context).edit().putString(K_TOKEN, token == null ? "" : token.trim()).apply();
    }

    public static boolean isProtectionEnabled(Context context) {
        return sp(context).getBoolean(K_ENABLED, false);
    }

    public static void setProtectionEnabled(Context context, boolean enabled) {
        sp(context).edit().putBoolean(K_ENABLED, enabled).apply();
    }

    public static Set<String> getBlockedApps(Context context) {
        Set<String> stored = sp(context).getStringSet(K_APPS, null);
        return stored == null ? new HashSet<>() : new HashSet<>(stored);
    }

    public static void setBlockedApps(Context context, Set<String> apps) {
        sp(context).edit().putStringSet(K_APPS, new HashSet<>(apps)).apply();
    }

    public static String getCachedSnapshot(Context context) {
        return sp(context).getString(K_SNAPSHOT, null);
    }

    public static long getCachedSnapshotLocalMs(Context context) {
        return sp(context).getLong(K_SNAPSHOT_MS, 0L);
    }

    public static void setCachedSnapshot(Context context, String json, long localMs) {
        sp(context).edit()
                .putString(K_SNAPSHOT, json)
                .putLong(K_SNAPSHOT_MS, localMs)
                .apply();
    }

    public static String getStatusLine(Context context) {
        return sp(context).getString(K_STATUS, "");
    }

    public static void setStatusLine(Context context, String line) {
        sp(context).edit().putString(K_STATUS, line == null ? "" : line).apply();
    }
}
