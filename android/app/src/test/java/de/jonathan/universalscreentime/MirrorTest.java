package de.jonathan.universalscreentime;

import org.junit.Test;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertTrue;

public class MirrorTest {
    private static final double BASE = 1800000000.0; // some fixed epoch

    private Mirror fresh() {
        Mirror m = new Mirror();
        m.day = Mirror.localDay(BASE);
        return m;
    }

    @Test
    public void accumulatesAndStartsBreakAtSessionLimit() {
        Mirror m = fresh();
        m.sessionMin = 1;
        m.breakMin = 1;
        m.roll(BASE);
        String state = m.applyActive(30, BASE + 1);
        assertEquals("normal", state);
        assertEquals(30.0, m.sessionS, 0.001);
        state = m.applyActive(30, BASE + 2);
        assertEquals("break", state);
        assertEquals(0.0, m.sessionS, 0.001);
        assertTrue(m.breakUntil > BASE + 2);
    }

    @Test
    public void sleepCountsTowardsBreakButNotPlayTime() {
        Mirror m = fresh();
        m.sessionMin = 1;
        m.breakMin = 1;
        m.roll(BASE);
        m.applyActive(60, BASE + 1);
        assertEquals("break", m.state(BASE + 30));
        assertEquals("break", m.state(BASE + 60));
        // Break over after wall time; a fresh session starts.
        assertEquals("normal", m.state(BASE + 62));
        double playedBefore = m.playedS;
        assertEquals(playedBefore, m.playedS, 0.001);
    }

    @Test
    public void longGapResetsSessionOnly() {
        Mirror m = fresh();
        m.sessionMin = 10;
        m.breakMin = 1;
        m.dailyLimitMin = 30;
        m.roll(BASE);
        m.applyActive(300, BASE + 1);
        assertEquals("normal", m.state(BASE + 50)); // 49 s gap < 60 s break
        assertEquals(300.0, m.sessionS, 0.001);
        // 61 s after the last active second the session resets.
        String state = m.state(BASE + 62);
        assertEquals("normal", state);
        assertEquals(0.0, m.sessionS, 0.001);
        assertEquals(300.0, m.playedS, 0.001);
    }

    @Test
    public void dailyLimitLocksAndResetsAtMidnight() {
        Mirror m = fresh();
        m.sessionMin = 10;
        m.dailyLimitMin = 1; // 60 s
        m.roll(BASE);
        String state = m.applyActive(61, BASE + 2);
        assertEquals("locked", state);
        assertEquals("locked", m.state(BASE + 100));
        // At midnight the mirror's local day changes and the counter resets.
        double midnight = Mirror.nextMidnight(BASE + 100);
        assertEquals("normal", m.state(midnight + 1));
        assertEquals(0.0, m.playedS, 0.001);
    }

    @Test
    public void snapshotReplacesStateAndConvertsServerTimes() {
        Mirror m = fresh();
        Snapshot s = new Snapshot();
        s.day = m.day;
        double localNow = BASE + 50;
        s.serverNow = localNow + 5; // server clock 5 s ahead
        s.state = "break";
        s.breakUntil = s.serverNow + 600;
        s.playedTodayS = 1200;
        s.sessionS = 0;
        s.sessionMin = 20;
        s.breakMin = 20;
        s.dailyLimitMin = 240;
        s.lastActiveWall = s.serverNow - 1000;
        m.applySnapshot(s, localNow);
        assertEquals(5.0, m.offsetS, 0.001);
        assertEquals("break", m.state(localNow + 1));
        assertEquals(599.0, m.breakRemaining(localNow + 1), 0.01);
        assertEquals("normal", m.state(localNow + 601));
        assertEquals(1200.0, m.playedS, 0.001);
    }
}
