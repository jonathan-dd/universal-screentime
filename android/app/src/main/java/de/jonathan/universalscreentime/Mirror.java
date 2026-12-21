package de.jonathan.universalscreentime;

import java.time.Instant;
import java.time.LocalDate;
import java.time.ZoneId;

/**
 * Local mirror of the server's shared state machine. Used to show state
 * immediately and to keep enforcing while the server is unreachable.
 * Pure Java (no Android imports) so it can be unit tested on the JVM.
 */
public final class Mirror {
    public String day = "";
    public double playedS = 0;
    public double sessionS = 0;
    public double lastActiveWall = 0;
    public double breakUntil = 0;
    public int dailyLimitMin = 240;
    public int sessionMin = 20;
    public int breakMin = 20;
    public int warnSec = 60;
    /** local epoch seconds -> server epoch seconds: server = local + offsetS */
    public double offsetS = 0;

    public static String localDay(double epochS) {
        return Instant.ofEpochSecond((long) Math.floor(epochS))
                .atZone(ZoneId.systemDefault()).toLocalDate().toString();
    }

    public static double nextMidnight(double epochS) {
        LocalDate next = Instant.ofEpochSecond((long) Math.floor(epochS))
                .atZone(ZoneId.systemDefault()).toLocalDate().plusDays(1);
        return next.atStartOfDay(ZoneId.systemDefault()).toEpochSecond();
    }

    public double sessionLimitS() {
        return sessionMin * 60.0;
    }

    public double dailyLimitS() {
        return dailyLimitMin * 60.0;
    }

    public double breakS() {
        return breakMin * 60.0;
    }

    public boolean isLocked() {
        return playedS > 0 && playedS >= dailyLimitS();
    }

    public void roll(double now) {
        String d = localDay(now);
        if (!d.equals(day)) {
            day = d;
            playedS = 0;
            sessionS = 0;
            lastActiveWall = 0;
        }
        if (breakUntil > 0 && now >= breakUntil) {
            breakUntil = 0;
            sessionS = 0;
        }
        if (breakUntil <= 0 && !isLocked() && sessionS > 0 && lastActiveWall > 0
                && (now - lastActiveWall) >= breakS()) {
            sessionS = 0;
        }
        if (breakUntil <= 0 && !isLocked() && sessionS > 0
                && sessionS >= sessionLimitS()) {
            breakUntil = now + breakS();
            sessionS = 0;
            lastActiveWall = now;
        }
        if (isLocked()) {
            breakUntil = 0;
            sessionS = 0;
        }
    }

    public String state(double now) {
        roll(now);
        if (isLocked()) {
            return "locked";
        }
        if (breakUntil > now) {
            return "break";
        }
        return "normal";
    }

    public String applyActive(double activeS, double now) {
        roll(now);
        if ("normal".equals(state(now)) && activeS > 0) {
            sessionS += activeS;
            playedS += activeS;
            lastActiveWall = now;
        }
        roll(now);
        return state(now);
    }

    public void applySnapshot(Snapshot s, double localNow) {
        offsetS = s.serverNow - localNow;
        day = s.day;
        playedS = s.playedTodayS;
        sessionS = s.sessionS;
        breakUntil = s.breakUntil > 0 ? s.breakUntil - offsetS : 0;
        lastActiveWall = s.lastActiveWall > 0 ? s.lastActiveWall - offsetS : 0;
        dailyLimitMin = s.dailyLimitMin;
        sessionMin = s.sessionMin;
        breakMin = s.breakMin;
        warnSec = s.warnSec;
        roll(localNow);
    }

    public double sessionRemaining(double now) {
        roll(now);
        return Math.max(0, sessionLimitS() - sessionS);
    }

    public double dailyRemaining(double now) {
        roll(now);
        return Math.max(0, dailyLimitS() - playedS);
    }

    public double breakRemaining(double now) {
        return Math.max(0, breakUntil - now);
    }

    public double lockedRemaining(double now) {
        return Math.max(0, nextMidnight(now) - now);
    }
}
