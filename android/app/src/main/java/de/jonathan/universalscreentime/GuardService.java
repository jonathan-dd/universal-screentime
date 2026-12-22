package de.jonathan.universalscreentime;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.app.usage.UsageEvents;
import android.app.usage.UsageStatsManager;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.IBinder;
import android.os.Looper;
import android.os.PowerManager;
import android.os.SystemClock;
import android.util.Log;
import android.widget.Toast;

import org.json.JSONObject;

import java.util.Collections;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * Foreground monitor: detects the foreground app via UsageStats, counts time
 * for blocked-list apps, syncs with the coordination server and shows the
 * blocking overlay during a shared break or when the daily limit is reached.
 */
public class GuardService extends Service {
    private static final String TAG = "ScreenTimeGuard";
    public static final String DEVICE = "pixel";
    private static final String CHAN_STATUS = "screentime_status";
    private static final int NOTIF_ID = 1001;
    private static final long LOOP_MS = 500;
    private static final long REPORT_MS = 2000;
    private static final double MAX_PENDING_S = 7200.0;
    private static final long USAGE_OVERLAP_MS = 15000;
    private static final long USAGE_LOOKBACK_MS = 60 * 60 * 1000L;

    private Mirror mirror = new Mirror();
    private OverlayController overlay;
    private SharedPreferences prefs;
    private HandlerThread loopThread;
    private Handler loop;
    private ExecutorService netExec;

    private String sessionId;
    private int nextSeq = 1;
    private boolean inflight = false;
    private double pendingActiveS = 0;
    private long lastLoopElapsed = 0;
    private long lastReportElapsed = 0;
    private long lastNotifyElapsed = 0;
    private long lastStatusPersist = 0;
    private String lastNotifLine = "";
    private String statusLine = "";
    private String serverError = "";
    private boolean toastHalfDone = false;
    private boolean toastQuarterDone = false;
    private boolean toastMinuteDone = false;
    private boolean toastTenDone = false;
    private boolean warnedDaily = false;
    private Handler mainHandler;

    private long lastUsageScanEnd = 0;
    private boolean firstUsageScan = true;
    private String fgPackage = null;

    private final Runnable loopRunnable = new Runnable() {
        @Override
        public void run() {
            try {
                tickLoop();
            } catch (Exception e) {
                Log.w(TAG, "loop error", e);
            }
            loop.postDelayed(this, LOOP_MS);
        }
    };

    @Override
    public void onCreate() {
        super.onCreate();
        prefs = getSharedPreferences("screentime", Context.MODE_PRIVATE);
        overlay = new OverlayController(this);
        mainHandler = new Handler(Looper.getMainLooper());
        createChannels();
        sessionId = UUID.randomUUID().toString().replace("-", "");
        netExec = Executors.newSingleThreadExecutor();
        loopThread = new HandlerThread("screentime-guard");
        loopThread.start();
        loop = new Handler(loopThread.getLooper());
        loadCachedSnapshot();
        lastLoopElapsed = SystemClock.elapsedRealtime();
        lastReportElapsed = lastLoopElapsed - REPORT_MS;
        loop.post(loopRunnable);
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        if (!Prefs.isProtectionEnabled(this)) {
            stopSelf();
            return START_NOT_STICKY;
        }
        Notification notification = buildNotification("ScreenTime aktiv");
        try {
            if (Build.VERSION.SDK_INT >= 34) {
                startForeground(NOTIF_ID, notification,
                        ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE);
            } else {
                startForeground(NOTIF_ID, notification);
            }
        } catch (Exception e) {
            Log.w(TAG, "startForeground failed", e);
        }
        return START_STICKY;
    }

    @Override
    public void onDestroy() {
        if (loop != null) {
            loop.removeCallbacksAndMessages(null);
        }
        if (overlay != null) {
            overlay.hide();
        }
        if (loopThread != null) {
            loopThread.quitSafely();
        }
        if (netExec != null) {
            netExec.shutdownNow();
        }
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    private void loadCachedSnapshot() {
        String raw = Prefs.getCachedSnapshot(this);
        long ms = Prefs.getCachedSnapshotLocalMs(this);
        if (raw == null || ms <= 0) {
            return;
        }
        try {
            Snapshot s = Snapshot.parse(new JSONObject(raw));
            mirror.applySnapshot(s, ms / 1000.0);
        } catch (Exception e) {
            Log.w(TAG, "cached snapshot invalid", e);
        }
    }

    // ---- main loop (runs on loop thread) ----

    private void tickLoop() {
        long nowElapsed = SystemClock.elapsedRealtime();
        long nowWallMs = System.currentTimeMillis();
        double now = nowWallMs / 1000.0;
        double delta = lastLoopElapsed == 0 ? 0.0
                : Math.max(0.0, Math.min(2.0, (nowElapsed - lastLoopElapsed) / 1000.0));
        lastLoopElapsed = nowElapsed;

        PowerManager pm = (PowerManager) getSystemService(POWER_SERVICE);
        boolean interactive = pm != null && pm.isInteractive();
        boolean usageOk = Util.hasUsageAccess(this);
        String fg = (interactive && usageOk) ? pollForeground(nowWallMs) : null;
        if (!interactive || !usageOk) {
            fgPackage = null;
            firstUsageScan = true;
        }

        Set<String> blocked = prefs.getStringSet(Prefs.K_APPS, Collections.emptySet());
        boolean listed = fg != null && blocked != null && blocked.contains(fg);

        mirror.roll(now);
        String state = mirror.state(now);
        if (listed && "normal".equals(state)) {
            state = mirror.applyActive(delta, now);
            pendingActiveS = Math.min(MAX_PENDING_S, pendingActiveS + delta);
        }
        double sessionRem = mirror.sessionRemaining(now);
        double breakRem = mirror.breakRemaining(now);
        double dailyRem = mirror.dailyRemaining(now);
        double played = mirror.playedS;
        int sessionMin = mirror.sessionMin;
        int dailyMin = mirror.dailyLimitMin;
        int warnSec = mirror.warnSec;

        // Overlay: only for apps on the user's block list.
        if (listed && "break".equals(state)) {
            overlay.show("Pause", Util.formatClock(breakRem),
                    "Diese App ist pausiert. Andere Apps funktionieren.");
        } else if (listed && "locked".equals(state)) {
            overlay.show("Tageslimit erreicht", Util.formatClock(dailyRem),
                    "Wieder um 0:00 verfügbar — andere Apps bleiben nutzbar.");
        } else {
            overlay.hide();
        }

        // Warnings as toasts (only shown while a listed app is in use).
        if (!"normal".equals(state)) {
            toastHalfDone = false;
            toastQuarterDone = false;
            toastMinuteDone = false;
            toastTenDone = false;
            warnedDaily = false;
        } else {
            double sessionTotal = Math.max(1.0, sessionMin * 60.0);
            double halfMark = sessionTotal * 0.5;
            double quarterMark = sessionTotal * 0.25;
            if (sessionRem > halfMark + 0.5) {
                toastHalfDone = false;
                toastQuarterDone = false;
                toastMinuteDone = false;
                toastTenDone = false;
            }
            if (dailyRem > warnSec + 0.5) {
                warnedDaily = false;
            }
            String toastText = null;
            boolean crossed = false;
            if (!toastHalfDone && sessionRem <= halfMark && sessionRem > 0) {
                toastHalfDone = true;
                crossed = true;
                toastText = minutesLabel(sessionRem);
            }
            if (!toastQuarterDone && sessionRem <= quarterMark && sessionRem > 0) {
                toastQuarterDone = true;
                crossed = true;
                toastText = minutesLabel(sessionRem);
            }
            if (!toastMinuteDone && sessionRem <= warnSec && sessionRem > 0) {
                toastMinuteDone = true;
                crossed = true;
                toastText = warnSec >= 60 ? minutesLabel(sessionRem)
                        : Math.max(1, Math.round(sessionRem)) + " Sekunden";
            }
            if (!toastTenDone && sessionRem <= 10 && sessionRem > 0) {
                toastTenDone = true;
                crossed = true;
                toastText = "10 Sekunden";
            }
            if (listed && crossed && toastText != null) {
                showToast(toastText);
            }
            if (listed && !warnedDaily && dailyRem <= warnSec && dailyRem > 0) {
                warnedDaily = true;
                showToast("Tageslimit fast erreicht – noch "
                        + Util.formatClock(dailyRem) + " heute.");
            }
        }

        // Status line for the UI (seconds precision, persisted at most 2 s).
        String line;
        if (!usageOk) {
            line = "Nutzungszugriff fehlt";
        } else if ("break".equals(state)) {
            line = "Pause — noch " + Util.formatClock(breakRem);
        } else if ("locked".equals(state)) {
            line = "Tageslimit erreicht — wieder um 0:00";
        } else {
            line = "Heute " + Util.formatDuration(played) + " / "
                    + Util.formatDuration(dailyMin * 60.0)
                    + " · Session " + Util.formatClock(sessionRem);
        }
        if (!serverError.isEmpty()) {
            line = line + " · Server: " + serverError;
        }
        statusLine = line;
        if (nowElapsed - lastStatusPersist >= 2000) {
            lastStatusPersist = nowElapsed;
            Prefs.setStatusLine(this, line);
        }

        // Persistent notification (minute precision, refreshed on change/15 s).
        String notifLine;
        if ("break".equals(state)) {
            notifLine = "Pause — noch " + Util.formatClock(breakRem);
        } else if ("locked".equals(state)) {
            notifLine = "Tageslimit erreicht — wieder um 0:00";
        } else {
            notifLine = "Heute " + Util.formatDuration(played) + " / "
                    + Util.formatDuration(dailyMin * 60.0)
                    + " · Session " + Util.formatClock(sessionRem);
        }
        if (nowElapsed - lastNotifyElapsed >= 15000 || !notifLine.equals(lastNotifLine)) {
            lastNotifyElapsed = nowElapsed;
            lastNotifLine = notifLine;
            updateNotification(notifLine);
        }

        if (nowElapsed - lastReportElapsed >= REPORT_MS) {
            lastReportElapsed = nowElapsed;
            if (!inflight) {
                sendTick();
            }
        }
    }

    // ---- usage stats ----

    private String pollForeground(long nowWallMs) {
        UsageStatsManager usm = (UsageStatsManager) getSystemService(Context.USAGE_STATS_SERVICE);
        if (usm == null) {
            return null;
        }
        long end = nowWallMs;
        long start;
        if (firstUsageScan || lastUsageScanEnd == 0) {
            start = end - USAGE_LOOKBACK_MS;
            firstUsageScan = false;
        } else {
            start = Math.max(0, lastUsageScanEnd - USAGE_OVERLAP_MS);
        }
        lastUsageScanEnd = end;
        String fg = fgPackage;
        try {
            UsageEvents events = usm.queryEvents(start, end);
            UsageEvents.Event ev = new UsageEvents.Event();
            while (events != null && events.hasNextEvent()) {
                events.getNextEvent(ev);
                if (ev.getEventType() == UsageEvents.Event.ACTIVITY_RESUMED) {
                    String pkg = ev.getPackageName();
                    if (pkg == null || "com.android.systemui".equals(pkg)) {
                        continue;
                    }
                    fg = pkg;
                }
            }
        } catch (Exception e) {
            return fg;
        }
        fgPackage = fg;
        return fg;
    }

    // ---- server sync ----

    private void sendTick() {
        final String url = Prefs.getServerUrl(this);
        final String token = Prefs.getToken(this);
        final String sid = sessionId;
        final int seq = nextSeq;
        final double active = pendingActiveS;
        inflight = true;
        netExec.execute(() -> {
            JSONObject res = null;
            String err = null;
            try {
                res = ServerClient.tick(url, token, DEVICE, sid, seq, active);
            } catch (Exception e) {
                err = e.getMessage() == null ? e.getClass().getSimpleName() : e.getMessage();
            }
            final JSONObject fres = res;
            final String ferr = err;
            final long wallMs = System.currentTimeMillis();
            final long elapsed = SystemClock.elapsedRealtime();
            loop.post(() -> onTickResult(seq, active, fres, ferr, wallMs, elapsed));
        });
    }

    private void onTickResult(int seq, double sentActive, JSONObject res, String err,
                              long wallMs, long elapsed) {
        inflight = false;
        if (res != null) {
            try {
                Snapshot s = Snapshot.parse(res);
                double now = wallMs / 1000.0;
                mirror.applySnapshot(s, now);
                double remaining = Math.max(0.0, pendingActiveS - sentActive);
                pendingActiveS = remaining;
                if (remaining > 0) {
                    mirror.applyActive(remaining, now);
                }
                nextSeq = seq + 1;
                serverError = "";
                Prefs.setCachedSnapshot(this, res.toString(), wallMs);
            } catch (Exception e) {
                serverError = "Antwort ungültig";
            }
        } else if (err != null && !err.isEmpty()) {
            serverError = err.length() > 60 ? err.substring(0, 60) : err;
        }
    }

    // ---- notifications ----

    private void createChannels() {
        NotificationManager nm = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        if (nm == null) {
            return;
        }
        NotificationChannel status = new NotificationChannel(
                CHAN_STATUS, "ScreenTime Status", NotificationManager.IMPORTANCE_LOW);
        status.setDescription("Laufender Schutzstatus");
        status.setShowBadge(false);
        nm.createNotificationChannel(status);
    }

    private Notification buildNotification(String text) {
        Intent open = new Intent(this, MainActivity.class);
        PendingIntent pi = PendingIntent.getActivity(this, 0, open,
                PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        return new Notification.Builder(this, CHAN_STATUS)
                .setSmallIcon(R.drawable.ic_stat)
                .setContentTitle("ScreenTime")
                .setContentText(text)
                .setOngoing(true)
                .setOnlyAlertOnce(true)
                .setContentIntent(pi)
                .build();
    }

    private void updateNotification(String text) {
        NotificationManager nm = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        if (nm == null) {
            return;
        }
        try {
            nm.notify(NOTIF_ID, buildNotification(text));
        } catch (Exception ignored) {
            // Notification permission missing; the foreground service still runs.
        }
    }

    private static String minutesLabel(double seconds) {
        long minutes = Math.max(1, Math.round(seconds / 60.0));
        return minutes == 1 ? "1 Minute" : minutes + " Minuten";
    }

    private void showToast(String text) {
        Handler handler = mainHandler;
        if (handler == null) {
            return;
        }
        handler.post(() -> {
            try {
                Toast.makeText(getApplicationContext(), text, Toast.LENGTH_LONG).show();
            } catch (Exception ignored) {
                // No window/Looper available; ignore.
            }
        });
    }
}
