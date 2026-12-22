# ScreenTime v3 — Decky-Plugin für Universal ScreenTime

Decky-Client für den Universal-ScreenTime-Server: zählt Spielzeit nur während ein Steam-Spiel läuft und meldet sie an den Server, der das gemeinsame Tagesbudget, das globale Session-Limit und die Pausen mit der Android-App koordiniert.

- **20 Min am Stück** (einstellbar) über alle Geräte hinweg; danach **20 Min Pause** für Deck und Handy.
- **Tageslimit** (Standard 4 h) gemeinsam mit der Handy-App.
- Bei einer laufenden Pause oder aktivem Tageslimit wird die Deck per `systemctl suspend` gesperrt (kein RTC-Wake).
- Einstellungen werden mit dem Server synchronisiert; PIN-Schutz optional.

## Verhalten

- **Spielerkennung**: systemd-Scope `app-steam-app<AppID>-<pid>.scope` in `/proc/<pid>/cgroup`, Fallback Steam-`reaper`-Prozess mit `AppId=<n>`. Nur Steam-Spiele zählen; Steam-UI, Desktop und Store nicht. Die Erkennung ist unabhängig von der Steam-UI.
- **Pause**: Wenn der Server `break` meldet und gerade ein Spiel läuft, erscheint ein Toast und die Deck wird nach 4 s suspendiert. Wird während der Pause ein Spiel gestartet, greift das genauso. Ohne laufendes Spiel (Steam-Menü, Desktop) wird nicht suspendiert — schließt man das Spiel also rechtzeitig oder bleibt im Steam-Menü, kann man die Deck normal bedienen. Wird sie während der Pause mit laufendem Spiel eingeschaltet, wiederholt sich das, bis die Pause (Wanduhrzeit) abgelaufen ist.
- **Tageslimit erreicht**: gesperrt bis Mitternacht; Suspend bei jedem Aufwecken.
- **Offline**: Ein lokaler Spiegel des Serverzustands führt Pausen/Limits weiter; aufgelaufene Spielzeit wird nachgemeldet, sobald der Server wieder erreichbar ist.
- **PIN** (4–6 Ziffern, optional): schützt Einstellungen, Server-Konfiguration und den Aktiv-Schalter. Nach dem Entsperren bleibt das Panel 10 Minuten offen; 5 Fehlversuche sperren die Eingabe 60 Sekunden. PIN vergessen: `pin.json` im Plugin-Settings-Ordner löschen.

## Einrichtung

1. QAM → **ScreenTime** → Server-URL (`http://192.168.2.194:8787`) und Token eintragen → **Server speichern**.
2. Status zeigt „Server verbunden". Slider für Tageslimit/Session/Pause/Vorwarnung gelten für alle Geräte.

## Auto-Update

Beim Öffnen des Panels fragt das Backend die neueste Release von `jonathan-dd/universal-screentime` ab (60 s gecacht). Ist die Version neuer als `plugin.json`, erscheint der Abschnitt **Update**; „Update auf vX.Y.Z installieren" lädt die Release-ZIP, prüft `plugin.json`/Version/SHA-256 und übergibt sie per `utilities/install_plugin` an den Decky-Loader. Der Loader zeigt seinen Bestätigungsdialog, installiert und lädt das Plugin neu. Der Abschnitt zeigt die installierte Version und hat einen Button **Auf Updates prüfen** (erzwingt einen frischen Check und zeigt Ergebnis oder Fehlermeldung); Updates laufen auch bei aktivem PIN-Schutz.

Releases enthalten `ScreenTime-decky.zip` und `UniversalScreenTime.apk`; ein Tag `vX.Y.Z` auf `main` baut und veröffentlicht beides automatisch (GitHub Actions).

Für HTTPS (GitHub-API/Release-Download) nutzt das Plugin das mitgelieferte CA-Bundle `cacert.pem` (Fallback: `certifi`, System-Bundles), damit der Update-Check auch in Deckys Python ohne System-CA-Store funktioniert.

## Bauen

```sh
pnpm install
pnpm run build
python3 -m unittest discover -s tests -v
```

ZIP für die Installation im Decky-Loader: Ordner `ScreenTime/` mit `plugin.json`, `main.py`, `package.json`, `dist/`, `LICENSE`, `README.md`.

## Grenzen

- Backend läuft wegen `systemctl suspend` als **root** (`"flags": ["root"]`).
- Kein RTC-Wake: Nach einer Pause musst du die Deck selbst einschalten.
- Nach einem Plugin-Update lädt die Steam-UI die alte Frontend-Version aus dem Speicher: Plugin einmal neu laden oder Steam neu starten.

[MIT](LICENSE) — Copyright (c) 2026 Jonathan Dechow
