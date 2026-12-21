package de.jonathan.universalscreentime;

import org.json.JSONObject;

public final class Snapshot {
    public String state = "normal";
    public String day = "";
    public double serverNow = 0;
    public double playedTodayS = 0;
    public double sessionS = 0;
    public double sessionRemainingS = 0;
    public double dailyRemainingS = 0;
    public double lastActiveWall = 0;
    public double breakUntil = 0;
    public double lockedUntil = 0;
    public int dailyLimitMin = 240;
    public int sessionMin = 20;
    public int breakMin = 20;
    public int warnSec = 60;

    public static Snapshot parse(JSONObject o) {
        Snapshot s = new Snapshot();
        s.state = o.optString("state", "normal");
        s.day = o.optString("day", "");
        s.serverNow = o.optDouble("server_now", 0);
        s.playedTodayS = o.optDouble("played_today_s", 0);
        s.sessionS = o.optDouble("session_s", 0);
        s.sessionRemainingS = o.optDouble("session_remaining_s", 0);
        s.dailyRemainingS = o.optDouble("daily_remaining_s", 0);
        s.lastActiveWall = o.optDouble("last_active_wall", 0);
        s.breakUntil = o.optDouble("break_until", 0);
        s.lockedUntil = o.optDouble("locked_until", 0);
        JSONObject set = o.optJSONObject("settings");
        if (set != null) {
            s.dailyLimitMin = set.optInt("daily_limit_min", s.dailyLimitMin);
            s.sessionMin = set.optInt("session_min", s.sessionMin);
            s.breakMin = set.optInt("break_min", s.breakMin);
            s.warnSec = set.optInt("warn_sec", s.warnSec);
        }
        return s;
    }
}
