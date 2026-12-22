# Universal ScreenTime

Geräteübergreifende Bildschirmzeit-Begrenzung für Steam Deck (Decky-Loader-Plugin) und Android-Handy — koordiniert über einen kleinen Server im lokalen Netzwerk.

Ein gemeinsames Zeitbudget für alle Geräte:

- **Globales Session-Limit** (Standard 20 Min am Stück): 10 Minuten YouTube auf dem Handy + 10 Minuten Spiel auf dem Deck = volle Session → 20 Minuten Pause für beide Geräte. Wechselt man zwischen den Geräten, läuft dieselbe Session weiter.
- **Globales Tageslimit** (Standard 4 h): Spielzeit auf dem Deck und Zeit in den markierten Handy-Apps zählen zusammen.
- **Pause**: Wird die Session voll, startet für alle Geräte eine Pause (Standard 20 Min). Das Deck wird suspendiert (nur wenn ein Spiel läuft bzw. lief); auf dem Handy werden nur die markierten Apps mit einem Vollbild-Overlay blockiert. Nicht markierte Apps bleiben immer nutzbar. Die Pause läuft in Wanduhrzeit weiter, auch wenn ein Gerät aus ist.
- **Tageslimit erreicht**: Das Deck bleibt bis Mitternacht gesperrt; auf dem Handy werden die markierten Apps bis Mitternacht blockiert.
- **Einstellungen synchron**: Limits, die auf dem Deck oder in der Android-App geändert werden, gelten sofort auf allen Geräten.

## Komponenten

```
server/          Koordinationsserver (Python, nur stdlib, HTTP JSON, Token-Auth)
decky-plugin/    Decky-Loader-Plugin für Steam Deck (Python-Backend + React-Panel fürs Quick Access Menu)
android/         Android-App (Java, keine Google-Abhängigkeiten, minSdk 31)
deploy/          Quadlet-Unit + Env-Beispiel für das Hosting auf dem LXC
```

## Server

Läuft auf dem LXC unter **http://192.168.2.194:8787** (nur lokales Netz). Token-Auth über Header `X-ScreenTime-Token`; Token steht in `~/projects/universal-screentime/server.env` auf dem LXC und wird separat mitgeteilt.

Deploy/Update auf dem LXC:

```sh
cp server/app.py server/Containerfile ~/projects/universal-screentime/server/
podman build -t localhost/universal-screentime:latest ~/projects/universal-screentime/server
systemctl --user restart universal-screentime.service
curl -s http://127.0.0.1:8787/healthz
```

State liegt in `~/projects/universal-screentime/data/state.json` (gemountet als `/data/state.json`). Quadlet-Unit: `deploy/universal-screentime.container`.

API (alle `/api/*` mit Token):

| Methode | Pfad | Body | Antwort |
|---|---|---|---|
| GET | `/healthz` | – | `{"ok":true}` (ohne Auth) |
| GET | `/api/state` | – | Snapshot |
| POST | `/api/tick` | `{"device","session","seq","active_s"}` | Snapshot |
| POST | `/api/settings` | Teilobjekt der Limits | Snapshot |

Snapshot-Felder: `state` (`normal`/`break`/`locked`), `server_now`, `day`, `played_today_s`, `session_s`, `session_remaining_s`, `daily_remaining_s`, `last_active_wall`, `break_until`, `locked_until`, `settings`.

Die Clients melden nur aktive Sekunden (Deck: Spiel läuft; Handy: eine markierte App im Vordergrund) mit monoton steigender Sequenznummer je Session; Wiederholungen werden serverseitig dedupliziert. Fällt der Server aus, führen beide Clients ihren lokalen Spiegel weiter und reichen die aufgelaufenen Sekunden nach, sobald er wieder da ist.

## Android-App

Bauen: `cd android && ./gradlew assembleRelease` (JDK 17, Android SDK 35; auf dem LXC liegen JDK/SDK unter `~/tools/`). Ergebnis: `android/app/build/outputs/apk/release/app-release.apk`.

**Signierung**: Release-Builds werden mit einem festen Release-Keystore signiert (nicht mehr mit einem bei jedem CI-Lauf neu erzeugten Debug-Key), damit Android Updates über bestehende Installationen zulässt. Gradle nutzt `ANDROID_KEYSTORE_PATH`, `ANDROID_KEYSTORE_PASSWORD`, `ANDROID_KEY_ALIAS`, `ANDROID_KEY_PASSWORD`; ohne diese Variablen fällt ein lokaler Build auf den Debug-Key zurück. In GitHub Actions kommen die Werte aus den Repo-Secrets `ANDROID_KEYSTORE_BASE64` (Base64 der Keystore-Datei), `ANDROID_KEYSTORE_PASSWORD`, `ANDROID_KEY_ALIAS`, `ANDROID_KEY_PASSWORD`; fehlt das Keystore-Secret, wird bewusst kein APK-Asset veröffentlicht (statt eines mit falschem Schlüssel). Der Keystore liegt außerhalb des Repos unter `~/projects/universal-screentime/android-release.keystore` auf dem LXC (Passwörter in `android-release-keystore.txt`, chmod 600) — **unbedingt sichern**, ohne ihn sind künftige Updates auf einer Installation nicht mehr möglich.

Einrichtung auf dem Pixel (GrapheneOS):

1. APK installieren (Datei öffnen → „Unbekannte Apps installieren" erlauben).
2. In der App:
   - **Nutzungszugriff** erlauben (Einstellungen → Apps → Spezieller App-Zugriff → Nutzungszugriff).
   - **Über anderen Apps anzeigen** erlauben (Einstellungen → Apps → Spezieller App-Zugriff → Über anderen Apps anzeigen).
   - **Benachrichtigungen** erlauben.
3. Server-URL `http://192.168.2.194:8787` und Token eintragen → **Verbinden & Einstellungen laden**.
4. Unter **Apps mit Limit** die Apps markieren, die zählen und in Pausen blockiert werden sollen. Nur diese Apps werden blockiert; alle anderen bleiben nutzbar.
5. **Schutz starten**. Der Schutz läuft als Foreground-Service (Dauerbenachrichtigung) und startet nach Neustarts automatisch, sofern GrapheneOS den Start zulässt.

Die Erkennung der Vordergrund-App läuft über `UsageStatsManager` (Poll alle 0,5 s, ~0,5–1 s Verzögerung bis das Overlay erscheint), die Blockade über ein `TYPE_APPLICATION_OVERLAY`-Fenster. Das Overlay deckt den App-Bereich ab; die Systemleiste bleibt bedienbar (Home-Geste führt zu erlaubten Apps).

## Decky-Plugin

Bauen: `cd decky-plugin && pnpm install && pnpm run build` (ZIP mit Wrapper-Ordner `ScreenTime/` schnüren).

Installation: Decky → Einstellungen → Entwickler → Plugin aus ZIP installieren. Das Plugin heißt wie das alte `ScreenTime` und ersetzt es (PIN und Einstellungen im selben Ordner bleiben erhalten, die alten lokalen Limits werden ignoriert).

Einrichtung im QAM-Panel **ScreenTime**:

1. Server-URL `http://192.168.2.194:8787` und Token eintragen → **Server speichern**.
2. Status zeigt „Server verbunden"; die Slider (Tageslimit, Session, Pause, Vorwarnung) bearbeiten die geteilten Server-Limits.
3. Fertig. Das Gerät zählt nur, während ein Steam-Spiel läuft (Erkennung über `/proc`, unabhängig von der Steam-UI); Nicht-Steam-Programme, Desktop und Store zählen nicht.

**Auto-Update**: Beim Öffnen des QAM-Panels prüft das Plugin die neueste GitHub-Release. Ist eine neuere Version verfügbar, erscheint oben der Abschnitt **Update** mit „Update installieren“. Das Backend lädt die ZIP aus der Release, prüft Version/Inhalt und SHA-256; installiert wird über den Decky-Loader-Installer (Bestätigungsdialog, danach Neuladen des Plugins). Schlägt der Check fehl (offline), bleibt das Panel normal nutzbar.

**Releases & Obtainium**: Alle Releases unter https://github.com/jonathan-dd/universal-screentime/releases mit den Assets `UniversalScreenTime.apk` und `ScreenTime-decky.zip`. In Obtainium die Repo-URL `https://github.com/jonathan-dd/universal-screentime` eintragen (APK-Filter `.apk`); neue Releases werden dort als App-Update erkannt.

Verhalten: Bei einer geteilten Pause wird die Deck nach Toast + 4 s suspendiert, solange ein Spiel läuft; ohne laufendes Spiel (Steam-Menü, Desktop) wird nicht suspendiert, und wer ein Spiel während der Pause startet, wird suspendiert. Bei erreichtem Tageslimit bleibt die Deck bis Mitternacht gesperrt (Suspend bei jedem Aufwecken). Kein RTC-Wakealarm.

## Tests

```sh
cd server && python3 -m unittest discover -s tests -v
cd decky-plugin && python3 -m unittest discover -s tests -v
cd android && ./gradlew testDebugUnitTest
```

## Grenzen

- Alles nur für das lokale Netz gedacht; HTTP ohne TLS. Token schützt die API, ist aber im Klartext unterwegs.
- Tageswechsel richtet sich nach der Zeitzone des Servers (`Europe/Berlin`).
- Android blockiert per Overlay (kein Accessibility-Service, kein Device-Owner): Die blockierte App ist bis zu ~1 s sichtbar, Systemleiste/Home bleiben bedienbar, und wer die App deinstalliert oder den Schutz stoppt, umgeht die Sperre (Selbstkontrolle, kein Kinderschutz).
- Das Deck-Plugin wurde auf echter Hardware getestet (Suspend/Pausen), die Android-App bislang nur gebaut und mit Unit-Tests für den lokalen Zustands-Mirror geprüft — Verhalten auf dem Pixel muss einmal real verifiziert werden.
