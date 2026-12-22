package de.jonathan.universalscreentime;

import android.Manifest;
import android.app.Activity;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.content.pm.ResolveInfo;
import android.graphics.Color;
import android.graphics.drawable.Drawable;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.provider.Settings;
import android.text.Editable;
import android.text.InputType;
import android.text.TextWatcher;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.BaseAdapter;
import android.widget.Button;
import android.widget.CheckBox;
import android.widget.EditText;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ListView;
import android.widget.ScrollView;
import android.widget.TextView;

import org.json.JSONObject;

import java.util.ArrayList;
import java.util.Collections;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

public class MainActivity extends Activity {
    private static final int REQ_NOTIF = 42;
    private static final int COLOR_TEXT = Color.parseColor("#E6EAF0");
    private static final int COLOR_MUTED = Color.parseColor("#9AA4AF");
    private static final int COLOR_OK = Color.parseColor("#7FD88F");
    private static final int COLOR_WARN = Color.parseColor("#FFB4A2");
    private static final int COLOR_ACCENT = Color.parseColor("#4EA1FF");
    private static final int COLOR_BG = Color.parseColor("#0E1318");

    private final ExecutorService exec = Executors.newSingleThreadExecutor();
    private final Handler ui = new Handler(Looper.getMainLooper());

    private TextView statusView;
    private LinearLayout permSection;
    private TextView permUsageView;
    private TextView permOverlayView;
    private TextView notifPermView;
    private TextView serverStatusView;
    private TextView appCountView;
    private Button protectButton;
    private EditText urlEdit;
    private EditText tokenEdit;
    private EditText dailyEdit;
    private EditText sessionEdit;
    private EditText breakEdit;
    private EditText warnEdit;
    private EditText filterEdit;

    private final List<AppEntry> allApps = new ArrayList<>();
    private final List<AppEntry> shownApps = new ArrayList<>();
    private Set<String> selectedApps = new HashSet<>();
    private AppAdapter adapter;
    private boolean pendingStartAfterNotif = false;

    static class AppEntry {
        String pkg;
        String label;
        Drawable icon;
    }

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        selectedApps = Prefs.getBlockedApps(this);
        setContentView(buildContent());
        loadApps();
    }

    @Override
    protected void onResume() {
        super.onResume();
        refreshUi();
    }

    @Override
    protected void onDestroy() {
        exec.shutdownNow();
        super.onDestroy();
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions,
                                           int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode == REQ_NOTIF && pendingStartAfterNotif) {
            pendingStartAfterNotif = false;
            startGuardService();
            refreshUi();
        }
    }

    // ---- UI construction ----

    private View buildContent() {
        ListView list = new ListView(this);
        list.setBackgroundColor(COLOR_BG);
        list.setDivider(null);
        list.setDividerHeight(0);
        list.addHeaderView(buildHeader(), null, false);
        adapter = new AppAdapter();
        list.setAdapter(adapter);
        return list;
    }

    private View buildHeader() {
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setPadding(Util.dp(this, 18), Util.dp(this, 22), Util.dp(this, 18), Util.dp(this, 10));

        TextView title = new TextView(this);
        title.setText("Universal ScreenTime");
        title.setTextColor(COLOR_TEXT);
        title.setTextSize(24);
        title.setTypeface(null, android.graphics.Typeface.BOLD);
        root.addView(title);

        statusView = new TextView(this);
        statusView.setTextColor(COLOR_MUTED);
        statusView.setTextSize(14);
        statusView.setPadding(0, Util.dp(this, 6), 0, Util.dp(this, 10));
        root.addView(statusView);

        protectButton = new Button(this);
        protectButton.setTextColor(COLOR_ACCENT);
        protectButton.setOnClickListener(v -> toggleProtection());
        root.addView(protectButton);

        addSpacer(root);

        permSection = new LinearLayout(this);
        permSection.setOrientation(LinearLayout.VERTICAL);
        permSection.addView(sectionTitle("Berechtigungen"));
        permUsageView = addInfoRow(permSection, "");
        Button usageButton = new Button(this);
        usageButton.setText("Nutzungszugriff erlauben");
        usageButton.setOnClickListener(v -> {
            try {
                startActivity(new Intent(Settings.ACTION_USAGE_ACCESS_SETTINGS));
            } catch (Exception ignored) {
            }
        });
        permSection.addView(usageButton);

        permOverlayView = addInfoRow(permSection, "");
        Button overlayButton = new Button(this);
        overlayButton.setText("Über anderen Apps anzeigen erlauben");
        overlayButton.setOnClickListener(v -> {
            try {
                Intent i = new Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION,
                        Uri.parse("package:" + getPackageName()));
                startActivity(i);
            } catch (Exception ignored) {
            }
        });
        permSection.addView(overlayButton);

        notifPermView = addInfoRow(permSection, "");
        Button notifButton = new Button(this);
        notifButton.setText("Benachrichtigungen erlauben");
        notifButton.setOnClickListener(v -> {
            if (Build.VERSION.SDK_INT >= 33) {
                requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, REQ_NOTIF);
            }
        });
        permSection.addView(notifButton);
        root.addView(permSection);

        addSpacer(root);

        root.addView(sectionTitle("Server (Verbindung & Einstellungen)"));
        urlEdit = addEditRow(root, "Server-URL", Prefs.getServerUrl(this), false, false);
        tokenEdit = addEditRow(root, "Token", Prefs.getToken(this), false, true);

        Button testButton = new Button(this);
        testButton.setText("Verbinden & Einstellungen laden");
        testButton.setOnClickListener(v -> testAndLoadServer());
        root.addView(testButton);

        serverStatusView = addInfoRow(root, "");

        root.addView(sectionTitle("Geteilte Limits"));
        dailyEdit = addEditRow(root, "Tageslimit (Minuten)", "240", true, false);
        sessionEdit = addEditRow(root, "Session am Stück (Minuten)", "20", true, false);
        breakEdit = addEditRow(root, "Pause (Minuten)", "20", true, false);
        warnEdit = addEditRow(root, "Vorwarnung (Sekunden)", "60", true, false);
        fillLimitsFromCache();

        Button saveButton = new Button(this);
        saveButton.setText("Limits auf Server speichern");
        saveButton.setOnClickListener(v -> saveLimits());
        root.addView(saveButton);

        addSpacer(root);

        root.addView(sectionTitle("Apps mit Limit"));
        TextView hint = new TextView(this);
        hint.setText("Nur markierte Apps zählen zur Bildschirmzeit und werden während Pausen oder nach dem Tageslimit blockiert. Alle anderen Apps bleiben immer nutzbar.");
        hint.setTextColor(COLOR_MUTED);
        hint.setTextSize(13);
        hint.setPadding(0, 0, 0, Util.dp(this, 8));
        root.addView(hint);

        filterEdit = addEditRow(root, "Filter", "", false, false);
        filterEdit.addTextChangedListener(new TextWatcher() {
            @Override
            public void beforeTextChanged(CharSequence s, int start, int count, int after) {}

            @Override
            public void onTextChanged(CharSequence s, int start, int before, int count) {}

            @Override
            public void afterTextChanged(Editable s) {
                applyFilter();
            }
        });
        appCountView = addInfoRow(root, "");
        return root;
    }

    private void addSpacer(LinearLayout parent) {
        View v = new View(this);
        v.setBackgroundColor(Color.parseColor("#22303C"));
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, Util.dp(this, 1));
        lp.topMargin = Util.dp(this, 18);
        lp.bottomMargin = Util.dp(this, 4);
        parent.addView(v, lp);
    }

    private TextView sectionTitle(String text) {
        TextView tv = new TextView(this);
        tv.setText(text);
        tv.setTextColor(COLOR_TEXT);
        tv.setTextSize(17);
        tv.setTypeface(null, android.graphics.Typeface.BOLD);
        tv.setPadding(0, Util.dp(this, 14), 0, Util.dp(this, 4));
        return tv;
    }

    private TextView addInfoRow(LinearLayout parent, String text) {
        TextView tv = new TextView(this);
        tv.setText(text);
        tv.setTextColor(COLOR_MUTED);
        tv.setTextSize(13);
        tv.setPadding(0, Util.dp(this, 3), 0, Util.dp(this, 3));
        parent.addView(tv);
        return tv;
    }

    private EditText addEditRow(LinearLayout parent, String hint, String value,
                                boolean numeric, boolean password) {
        EditText edit = new EditText(this);
        edit.setHint(hint);
        edit.setText(value);
        edit.setTextColor(COLOR_TEXT);
        edit.setHintTextColor(COLOR_MUTED);
        edit.setTextSize(15);
        if (numeric) {
            edit.setInputType(InputType.TYPE_CLASS_NUMBER);
        }
        if (password) {
            edit.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        }
        edit.setSingleLine(true);
        parent.addView(edit);
        return edit;
    }

    private void fillLimitsFromCache() {
        String raw = Prefs.getCachedSnapshot(this);
        if (raw == null) {
            return;
        }
        try {
            Snapshot s = Snapshot.parse(new JSONObject(raw));
            dailyEdit.setText(String.valueOf(s.dailyLimitMin));
            sessionEdit.setText(String.valueOf(s.sessionMin));
            breakEdit.setText(String.valueOf(s.breakMin));
            warnEdit.setText(String.valueOf(s.warnSec));
        } catch (Exception ignored) {
        }
    }

    // ---- status / permissions ----

    private void refreshUi() {
        boolean running = Prefs.isProtectionEnabled(this);
        protectButton.setText(running ? "Schutz stoppen" : "Schutz starten");

        boolean usage = Util.hasUsageAccess(this);
        boolean overlay = Util.hasOverlay(this);
        boolean notif = true;
        if (Build.VERSION.SDK_INT >= 33) {
            notif = checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                    == PackageManager.PERMISSION_GRANTED;
        }
        permUsageView.setText(usage ? "Nutzungszugriff: erteilt"
                : "Nutzungszugriff: fehlt (nötig, um die aktive App zu erkennen)");
        permUsageView.setTextColor(usage ? COLOR_OK : COLOR_WARN);
        permOverlayView.setText(overlay ? "Overlay: erlaubt"
                : "Overlay: fehlt (nötig, um Apps in der Pause zu verdecken)");
        permOverlayView.setTextColor(overlay ? COLOR_OK : COLOR_WARN);
        notifPermView.setText(notif ? "Benachrichtigungen: erlaubt"
                : "Benachrichtigungen: nicht erlaubt (empfohlen für Warnungen)");
        notifPermView.setTextColor(notif ? COLOR_OK : COLOR_WARN);
        permSection.setVisibility(usage && overlay && notif ? View.GONE : View.VISIBLE);

        String line = Prefs.getStatusLine(this);
        String text = running ? "Schutz aktiv" : "Schutz aus";
        if (!line.isEmpty()) {
            text += " · " + line;
        }
        statusView.setText(text);
    }

    private void toggleProtection() {
        if (Prefs.isProtectionEnabled(this)) {
            Prefs.setProtectionEnabled(this, false);
            stopService(new Intent(this, GuardService.class));
            refreshUi();
            return;
        }
        Prefs.setProtectionEnabled(this, true);
        if (Build.VERSION.SDK_INT >= 33
                && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                != PackageManager.PERMISSION_GRANTED) {
            pendingStartAfterNotif = true;
            requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, REQ_NOTIF);
        } else {
            startGuardService();
        }
        refreshUi();
    }

    private void startGuardService() {
        try {
            startForegroundService(new Intent(this, GuardService.class));
        } catch (Exception e) {
            serverStatusView.setText("Schutz konnte nicht gestartet werden: " + e.getMessage());
        }
    }

    // ---- server ----

    private void testAndLoadServer() {
        final String url = urlEdit.getText().toString().trim();
        final String token = tokenEdit.getText().toString().trim();
        serverStatusView.setText("Verbinde …");
        exec.execute(() -> {
            try {
                JSONObject res = ServerClient.getState(url, token);
                Snapshot s = Snapshot.parse(res);
                ui.post(() -> {
                    Prefs.setServerUrl(this, url);
                    Prefs.setToken(this, token);
                    dailyEdit.setText(String.valueOf(s.dailyLimitMin));
                    sessionEdit.setText(String.valueOf(s.sessionMin));
                    breakEdit.setText(String.valueOf(s.breakMin));
                    warnEdit.setText(String.valueOf(s.warnSec));
                    serverStatusView.setText("Verbunden · Heute "
                            + Util.formatDuration(s.playedTodayS) + " / "
                            + Util.formatDuration(s.dailyLimitMin * 60.0)
                            + " · Session " + Util.formatClock(s.sessionRemainingS));
                    refreshUi();
                });
            } catch (Exception e) {
                ui.post(() -> serverStatusView.setText("Fehler: " + e.getMessage()));
            }
        });
    }

    private void saveLimits() {
        JSONObject patch = new JSONObject();
        putInt(patch, "daily_limit_min", dailyEdit);
        putInt(patch, "session_min", sessionEdit);
        putInt(patch, "break_min", breakEdit);
        putInt(patch, "warn_sec", warnEdit);
        if (patch.length() == 0) {
            serverStatusView.setText("Bitte gültige Zahlen eingeben.");
            return;
        }
        final String url = urlEdit.getText().toString().trim();
        final String token = tokenEdit.getText().toString().trim();
        serverStatusView.setText("Speichere …");
        exec.execute(() -> {
            try {
                JSONObject res = ServerClient.setSettings(url, token, patch);
                Snapshot s = Snapshot.parse(res);
                ui.post(() -> {
                    dailyEdit.setText(String.valueOf(s.dailyLimitMin));
                    sessionEdit.setText(String.valueOf(s.sessionMin));
                    breakEdit.setText(String.valueOf(s.breakMin));
                    warnEdit.setText(String.valueOf(s.warnSec));
                    serverStatusView.setText("Gespeichert · Tageslimit " + s.dailyLimitMin
                            + " min, Session " + s.sessionMin + " min, Pause " + s.breakMin + " min");
                });
            } catch (Exception e) {
                ui.post(() -> serverStatusView.setText("Fehler: " + e.getMessage()));
            }
        });
    }

    private static void putInt(JSONObject target, String key, EditText field) {
        try {
            String text = field.getText().toString().trim();
            if (!text.isEmpty()) {
                target.put(key, Integer.parseInt(text));
            }
        } catch (Exception ignored) {
        }
    }

    // ---- app list ----

    private void loadApps() {
        exec.execute(() -> {
            PackageManager pm = getPackageManager();
            Intent main = new Intent(Intent.ACTION_MAIN, null);
            main.addCategory(Intent.CATEGORY_LAUNCHER);
            List<ResolveInfo> infos = pm.queryIntentActivities(main, 0);
            List<AppEntry> result = new ArrayList<>();
            for (ResolveInfo ri : infos) {
                if (ri.activityInfo == null) {
                    continue;
                }
                String pkg = ri.activityInfo.packageName;
                if (isNeverBlockable(pkg)) {
                    continue;
                }
                AppEntry e = new AppEntry();
                e.pkg = pkg;
                e.label = ri.loadLabel(pm).toString().trim();
                if (e.label.isEmpty()) {
                    e.label = pkg;
                }
                e.icon = ri.loadIcon(pm);
                result.add(e);
            }
            Collections.sort(result, (a, b) -> a.label.compareToIgnoreCase(b.label));
            ui.post(() -> {
                allApps.clear();
                allApps.addAll(result);
                applyFilter();
            });
        });
    }

    private boolean isNeverBlockable(String pkg) {
        if (pkg.equals(getPackageName())) {
            return true;
        }
        if ("com.android.settings".equals(pkg) || "com.android.systemui".equals(pkg)) {
            return true;
        }
        try {
            Intent home = new Intent(Intent.ACTION_MAIN);
            home.addCategory(Intent.CATEGORY_HOME);
            ResolveInfo ri = getPackageManager().resolveActivity(home, PackageManager.MATCH_DEFAULT_ONLY);
            if (ri != null && ri.activityInfo != null && pkg.equals(ri.activityInfo.packageName)) {
                return true;
            }
        } catch (Exception ignored) {
        }
        return false;
    }

    private void applyFilter() {
        String query = filterEdit == null ? "" : filterEdit.getText().toString().trim().toLowerCase(Locale.GERMANY);
        shownApps.clear();
        for (AppEntry e : allApps) {
            if (query.isEmpty() || e.label.toLowerCase(Locale.GERMANY).contains(query)
                    || e.pkg.toLowerCase(Locale.GERMANY).contains(query)) {
                shownApps.add(e);
            }
        }
        if (adapter != null) {
            adapter.notifyDataSetChanged();
        }
        refreshAppCount();
    }

    private void refreshAppCount() {
        if (appCountView != null) {
            appCountView.setText(allApps.size() + " Apps gefunden, "
                    + selectedApps.size() + " ausgewählt");
        }
    }

    private class AppAdapter extends BaseAdapter {
        @Override
        public int getCount() {
            return shownApps.size();
        }

        @Override
        public Object getItem(int position) {
            return shownApps.get(position);
        }

        @Override
        public long getItemId(int position) {
            return position;
        }

        @Override
        public View getView(int position, View convertView, ViewGroup parent) {
            Holder holder;
            if (convertView == null) {
                LinearLayout row = new LinearLayout(MainActivity.this);
                row.setOrientation(LinearLayout.HORIZONTAL);
                row.setGravity(Gravity.CENTER_VERTICAL);
                row.setPadding(Util.dp(MainActivity.this, 14), Util.dp(MainActivity.this, 4),
                        Util.dp(MainActivity.this, 14), Util.dp(MainActivity.this, 4));
                checkBoxes(row);
                holder = (Holder) row.getTag();
                convertView = row;
            } else {
                holder = (Holder) convertView.getTag();
            }
            AppEntry app = shownApps.get(position);
            holder.cb.setOnCheckedChangeListener(null);
            holder.cb.setChecked(selectedApps.contains(app.pkg));
            holder.cb.setTag(app.pkg);
            holder.cb.setOnCheckedChangeListener((buttonView, isChecked) -> {
                String pkg = (String) buttonView.getTag();
                if (isChecked) {
                    selectedApps.add(pkg);
                } else {
                    selectedApps.remove(pkg);
                }
                Prefs.setBlockedApps(MainActivity.this, selectedApps);
                refreshAppCount();
            });
            holder.icon.setImageDrawable(app.icon);
            holder.label.setText(app.label);
            return convertView;
        }

        private void checkBoxes(LinearLayout row) {
            CheckBox cb = new CheckBox(MainActivity.this);
            ImageView icon = new ImageView(MainActivity.this);
            int size = Util.dp(MainActivity.this, 34);
            icon.setLayoutParams(new LinearLayout.LayoutParams(size, size));
            icon.setPadding(Util.dp(MainActivity.this, 2), 0, Util.dp(MainActivity.this, 10), 0);
            TextView label = new TextView(MainActivity.this);
            label.setTextColor(COLOR_TEXT);
            label.setTextSize(15);
            label.setLayoutParams(new LinearLayout.LayoutParams(
                    0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
            row.addView(cb);
            row.addView(icon);
            row.addView(label);
            Holder h = new Holder();
            h.cb = cb;
            h.icon = icon;
            h.label = label;
            row.setTag(h);
        }
    }

    private static class Holder {
        CheckBox cb;
        ImageView icon;
        TextView label;
    }
}
