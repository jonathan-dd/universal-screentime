import { useCallback, useEffect, useState } from "react";
import {
    ButtonItem,
    PanelSection,
    PanelSectionRow,
    SliderField,
    TextField,
    ToggleField,
} from "@decky/ui";
import {
    addEventListener,
    definePlugin,
    removeEventListener,
    toaster,
    useQuickAccessVisible,
} from "@decky/api";
import { FaHourglassHalf } from "react-icons/fa";

import {
    changePin,
    checkUpdate,
    downloadUpdate,
    getState,
    lock,
    removePin,
    setEnabled,
    setServerConfig,
    setSettings,
    setupPin,
    unlock,
} from "./api";
import type { PluginState, SettingPatch, ToastMessage, UpdateInfo } from "./types";

interface DeckyBackendBridge {
    call(route: string, ...args: unknown[]): Promise<unknown>;
}

declare global {
    interface Window {
        DeckyBackend?: DeckyBackendBridge;
        DeckyPluginLoader?: { importPlugin(name: string): Promise<unknown> };
    }
}

function getDeckyBackend(): DeckyBackendBridge | null {
    const current = window as Window & { opener?: Window | null };
    const opener = current.opener ?? null;
    return current.DeckyBackend ?? opener?.DeckyBackend ?? null;
}

function formatHoursMinutes(seconds: number): string {
    const total = Math.max(0, Math.round(seconds / 60));
    const hours = Math.floor(total / 60);
    const minutes = total % 60;
    return hours > 0 ? `${hours} h ${minutes} min` : `${minutes} min`;
}

function formatClock(seconds: number): string {
    const total = Math.max(0, Math.ceil(seconds));
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor((total % 3600) / 60);
    const rest = total % 60;
    const pad = (n: number) => String(n).padStart(2, "0");
    return hours > 0 ? `${hours}:${pad(minutes)}:${pad(rest)}` : `${minutes}:${pad(rest)}`;
}

const barRowStyle: React.CSSProperties = {
    display: "flex",
    justifyContent: "space-between",
    alignItems: "baseline",
    fontSize: "0.95em",
};

const barLabelStyle: React.CSSProperties = {
    opacity: 0.85,
};

const barValueStyle: React.CSSProperties = {
    fontWeight: 600,
    fontVariantNumeric: "tabular-nums",
};

const barTrackStyle: React.CSSProperties = {
    height: "6px",
    borderRadius: "3px",
    backgroundColor: "rgba(255, 255, 255, 0.14)",
    overflow: "hidden",
    marginTop: "5px",
};

const TimeBar = ({ label, value, fraction, color }: {
    label: string;
    value: string;
    fraction: number;
    color: string;
}) => {
    const pct = Math.max(0, Math.min(1, fraction)) * 100;
    return (
        <div style={{ width: "100%" }}>
            <div style={barRowStyle}>
                <span style={barLabelStyle}>{label}</span>
                <span style={barValueStyle}>{value}</span>
            </div>
            <div style={barTrackStyle}>
                <div style={{ width: `${pct}%`, height: "100%", backgroundColor: color, borderRadius: "3px" }} />
            </div>
        </div>
    );
};

function statusLine(state: PluginState): string {
    if (state.state === "locked") {
        return "Tageslimit erreicht – gesperrt bis 0:00";
    }
    if (state.state === "break") {
        return `Pause – noch ${formatClock(state.break_remaining_s)}`;
    }
    if (state.state === "playing") {
        return `Spiel läuft – noch ${formatClock(state.session_remaining_s)}`;
    }
    if (!state.enabled) {
        return "Plugin ist aus";
    }
    return "Kein Spiel aktiv";
}

const panelStyle: React.CSSProperties = {
    paddingBottom: "24px",
};

const statusStyle: React.CSSProperties = {
    fontWeight: 600,
    fontSize: "1.05em",
};

const subStyle: React.CSSProperties = {
    opacity: 0.75,
    fontSize: "0.9em",
};

const messageStyle: React.CSSProperties = {
    fontSize: "0.85em",
    color: "#ffb4a2",
};

const okStyle: React.CSSProperties = {
    fontSize: "0.85em",
    color: "#9fe0a8",
};

const ScreenTimePanel = () => {
    const visible = useQuickAccessVisible();
    const [state, setState] = useState<PluginState | null>(null);
    const [loadError, setLoadError] = useState(false);
    const [serverUrl, setServerUrl] = useState<string | null>(null);
    const [tokenInput, setTokenInput] = useState("");
    const [pinInput, setPinInput] = useState("");
    const [newPin, setNewPin] = useState("");
    const [message, setMessage] = useState("");
    const [okMessage, setOkMessage] = useState("");
    const [updateInfo, setUpdateInfo] = useState<UpdateInfo | null>(null);
    const [updateBusy, setUpdateBusy] = useState(false);
    const [updateChecking, setUpdateChecking] = useState(false);
    const [updateMessage, setUpdateMessage] = useState("");
    const [updateStatus, setUpdateStatus] = useState("");
    const [updateError, setUpdateError] = useState("");

    const refresh = useCallback(async () => {
        try {
            const next = await getState();
            setState(next);
            setLoadError(false);
            setServerUrl((current) => current ?? next.server_url);
        } catch {
            setLoadError(true);
        }
    }, []);

    useEffect(() => {
        void refresh();
    }, [visible, refresh]);

    useEffect(() => {
        if (!visible) {
            return;
        }
        const timer = window.setInterval(() => {
            void refresh();
        }, 1000);
        return () => {
            window.clearInterval(timer);
        };
    }, [visible, refresh]);

    const runUpdateCheck = useCallback(async (manual: boolean) => {
        setUpdateChecking(true);
        if (manual) {
            setUpdateError("");
            setUpdateStatus("");
        }
        try {
            const info = await checkUpdate(manual);
            setUpdateInfo(info);
            if (info.error) {
                setUpdateError(info.error);
                setUpdateStatus("");
            } else if (info.available) {
                setUpdateError("");
                setUpdateStatus(`Neue Version v${info.latest} verfügbar.`);
            } else {
                setUpdateError("");
                setUpdateStatus(manual ? `Alles aktuell (v${info.current}).` : "");
            }
        } catch (error) {
            setUpdateError(String(error));
            setUpdateStatus("");
        } finally {
            setUpdateChecking(false);
        }
    }, []);

    useEffect(() => {
        if (!visible) {
            return;
        }
        void runUpdateCheck(false);
    }, [visible, runUpdateCheck]);

    const installUpdate = useCallback(async () => {
        if (!updateInfo || updateBusy) {
            return;
        }
        setUpdateBusy(true);
        setUpdateError("");
        setUpdateStatus("");
        setUpdateMessage("Lade Update …");
        try {
            const downloaded = await downloadUpdate(updateInfo.latest);
            if (!downloaded.ok || !downloaded.path || !downloaded.sha256) {
                setUpdateError(downloaded.error || "Download fehlgeschlagen.");
                setUpdateMessage("");
                return;
            }
            const backend = getDeckyBackend();
            if (!backend) {
                setUpdateError("Decky-Loader-Schnittstelle nicht gefunden – ZIP bitte manuell installieren.");
                setUpdateMessage("");
                return;
            }
            setUpdateMessage("Decky-Dialog bestätigen – danach lädt das Plugin neu.");
            await backend.call(
                "utilities/install_plugin",
                "file://" + downloaded.path,
                "ScreenTime",
                downloaded.version || updateInfo.latest,
                downloaded.sha256,
                2,
            );
        } catch (error) {
            setUpdateError(String(error));
            setUpdateMessage("");
        } finally {
            setUpdateBusy(false);
        }
    }, [updateInfo, updateBusy]);

    const applySetting = useCallback(
        async (patch: SettingPatch) => {
            if (!state) {
                return;
            }
            setState({ ...state, ...patch });
            const ok = await setSettings(patch);
            const isLocked = state.pin_set && !state.unlocked;
            if (ok) {
                setMessage("");
                setOkMessage("Gespeichert");
            } else if (isLocked) {
                setMessage("PIN erforderlich.");
                setOkMessage("");
            } else if (!state.token_set) {
                setMessage("Erst Server-URL und Token eintragen.");
                setOkMessage("");
            } else {
                setMessage("Nicht gespeichert – Server nicht erreichbar?");
                setOkMessage("");
            }
            void refresh();
        },
        [state, refresh],
    );

    const onToggle = useCallback(
        async (enabled: boolean) => {
            if (!state) {
                return;
            }
            setState({ ...state, enabled });
            const ok = await setEnabled(enabled);
            if (!ok) {
                setMessage("PIN erforderlich.");
            } else {
                setMessage("");
            }
            void refresh();
        },
        [state, refresh],
    );

    const saveServer = useCallback(async () => {
        if (!state || serverUrl === null) {
            return;
        }
        const ok = await setServerConfig(serverUrl, tokenInput);
        if (ok) {
            setTokenInput("");
            setMessage("");
            setOkMessage("Server gespeichert");
        } else {
            setMessage("Server-URL ungültig.");
            setOkMessage("");
        }
        void refresh();
    }, [state, serverUrl, tokenInput, refresh]);

    if (!state) {
        return (
            <PanelSection title="ScreenTime">
                <PanelSectionRow>
                    <div style={subStyle}>
                        {loadError
                            ? "Backend antwortet nicht — Plugin-Log in Decky prüfen."
                            : "Lade Status …"}
                    </div>
                </PanelSectionRow>
            </PanelSection>
        );
    }

    const locked = state.pin_set && !state.unlocked;
    const pausedSession = state.session_s > 0 && state.state === "idle";
    const sessionLimitS = Math.max(1, state.session_min * 60);
    const sessionRemainingS = Math.max(0, state.session_remaining_s);
    const sessionFraction = sessionRemainingS / sessionLimitS;
    const sessionColor = sessionRemainingS <= state.warn_sec
        ? "#e05252"
        : sessionRemainingS <= sessionLimitS * 0.25
            ? "#f2a33c"
            : "#4ea1ff";
    const breakLimitS = Math.max(1, state.break_min * 60);
    const breakFraction = Math.max(0, state.break_remaining_s) / breakLimitS;
    const dailyRemainingS = Math.max(0, state.daily_limit_s - state.played_today_s);

    return (
        <div style={panelStyle}>
            <PanelSection title="Status">
                <PanelSectionRow>
                    <div style={statusStyle}>{statusLine(state)}</div>
                </PanelSectionRow>
                {state.enabled && state.state === "break" ? (
                    <PanelSectionRow>
                        <TimeBar
                            label="Pause"
                            value={`noch ${formatClock(state.break_remaining_s)}`}
                            fraction={breakFraction}
                            color="#f2a33c"
                        />
                    </PanelSectionRow>
                ) : null}
                {state.enabled && state.state !== "break" && state.state !== "locked" ? (
                    <PanelSectionRow>
                        <TimeBar
                            label={pausedSession ? "Session pausiert" : "Session"}
                            value={`noch ${formatClock(sessionRemainingS)}`}
                            fraction={sessionFraction}
                            color={sessionColor}
                        />
                    </PanelSectionRow>
                ) : null}
                <PanelSectionRow>
                    <div style={subStyle}>
                        Heute: {formatHoursMinutes(state.played_today_s)} von {formatHoursMinutes(state.daily_limit_s)}
                    </div>
                </PanelSectionRow>
                {state.enabled && state.state !== "locked" ? (
                    <PanelSectionRow>
                        <div style={subStyle}>
                            Noch {formatHoursMinutes(dailyRemainingS)} heute
                        </div>
                    </PanelSectionRow>
                ) : null}
                {state.state === "locked" ? (
                    <PanelSectionRow>
                        <div style={subStyle}>
                            Entsperrt wieder um Mitternacht (in {formatClock(state.seconds_until_midnight)}).
                        </div>
                    </PanelSectionRow>
                ) : null}
                <PanelSectionRow>
                    <div style={state.server_connected ? okStyle : messageStyle}>
                        {state.server_connected
                            ? "Server verbunden"
                            : !state.token_set
                                ? "Server nicht eingerichtet – Token fehlt."
                                : `Server nicht erreichbar${state.server_error ? `: ${state.server_error}` : ""}`}
                    </div>
                </PanelSectionRow>
                {state.suspend_error ? (
                    <PanelSectionRow>
                        <div style={messageStyle}>Suspend-Fehler: {state.suspend_error}</div>
                    </PanelSectionRow>
                ) : null}
            </PanelSection>

            <PanelSection title="Update">
                <PanelSectionRow>
                    <div style={subStyle}>Installiert: v{state.version}</div>
                </PanelSectionRow>
                {updateInfo && updateInfo.available ? (
                    <PanelSectionRow>
                        <ButtonItem layout="below" disabled={updateBusy} onClick={() => void installUpdate()}>
                            {updateBusy ? "Update läuft …" : `Update auf v${updateInfo.latest} installieren`}
                        </ButtonItem>
                    </PanelSectionRow>
                ) : null}
                <PanelSectionRow>
                    <ButtonItem
                        layout="below"
                        disabled={updateBusy || updateChecking}
                        onClick={() => void runUpdateCheck(true)}
                    >
                        {updateChecking ? "Prüfe auf Updates …" : "Auf Updates prüfen"}
                    </ButtonItem>
                </PanelSectionRow>
                {updateStatus ? (
                    <PanelSectionRow>
                        <div style={okStyle}>{updateStatus}</div>
                    </PanelSectionRow>
                ) : null}
                {updateMessage ? (
                    <PanelSectionRow>
                        <div style={okStyle}>{updateMessage}</div>
                    </PanelSectionRow>
                ) : null}
                {updateError ? (
                    <PanelSectionRow>
                        <div style={messageStyle}>{updateError}</div>
                    </PanelSectionRow>
                ) : null}
            </PanelSection>

            {!locked ? (
            <PanelSection title="Einstellungen (geteilt)">
                <PanelSectionRow>
                    <ToggleField
                        label="Plugin aktiv"
                        description={locked ? "PIN erforderlich" : "Auf diesem Gerät zählen und durchsetzen"}
                        checked={state.enabled}
                        disabled={locked}
                        onChange={(value: boolean) => void onToggle(value)}
                    />
                </PanelSectionRow>
                <PanelSectionRow>
                    <SliderField
                        label="Tageslimit"
                        value={state.daily_limit_min}
                        min={30}
                        max={960}
                        step={15}
                        disabled={locked}
                        showValue
                        valueSuffix=" min"
                        onChange={(value: number) => void applySetting({ daily_limit_min: value })}
                    />
                </PanelSectionRow>
                <PanelSectionRow>
                    <SliderField
                        label="Spielzeit am Stück"
                        value={state.session_min}
                        min={5}
                        max={120}
                        step={5}
                        disabled={locked}
                        showValue
                        valueSuffix=" min"
                        onChange={(value: number) => void applySetting({ session_min: value })}
                    />
                </PanelSectionRow>
                <PanelSectionRow>
                    <SliderField
                        label="Pause"
                        value={state.break_min}
                        min={5}
                        max={120}
                        step={5}
                        disabled={locked}
                        showValue
                        valueSuffix=" min"
                        onChange={(value: number) => void applySetting({ break_min: value })}
                    />
                </PanelSectionRow>
                <PanelSectionRow>
                    <SliderField
                        label="Vorwarnung"
                        value={state.warn_sec}
                        min={15}
                        max={300}
                        step={15}
                        disabled={locked}
                        showValue
                        valueSuffix=" s"
                        onChange={(value: number) => void applySetting({ warn_sec: value })}
                    />
                </PanelSectionRow>
                {okMessage ? (
                    <PanelSectionRow>
                        <div style={okStyle}>{okMessage}</div>
                    </PanelSectionRow>
                ) : null}
            </PanelSection>
            ) : null}

            <PanelSection title="PIN-Schutz">
                {!state.pin_set ? (
                    <>
                        <PanelSectionRow>
                            <div style={subStyle}>
                                Optional: 4–6 Ziffern. Sperrt Einstellungen und den Aktiv-Schalter.
                            </div>
                        </PanelSectionRow>
                        <PanelSectionRow>
                            <TextField
                                label="Neue PIN"
                                bIsPassword
                                rangeMin={4}
                                rangeMax={6}
                                mustBeNumeric
                                value={pinInput}
                                onChange={(event) => setPinInput(event.target.value)}
                            />
                        </PanelSectionRow>
                        <PanelSectionRow>
                            <ButtonItem
                                layout="below"
                                onClick={async () => {
                                    const ok = await setupPin(pinInput);
                                    setMessage(ok ? "" : "PIN muss aus 4–6 Ziffern bestehen.");
                                    setPinInput("");
                                    void refresh();
                                }}
                            >
                                PIN-Schutz aktivieren
                            </ButtonItem>
                        </PanelSectionRow>
                    </>
                ) : null}

                {state.pin_set && !state.unlocked ? (
                    <>
                        <PanelSectionRow>
                            <div style={subStyle}>
                                Geschützt
                                {state.lockout_remaining_s > 0
                                    ? ` – gesperrt für ${Math.ceil(state.lockout_remaining_s)} s`
                                    : ""}
                            </div>
                        </PanelSectionRow>
                        <PanelSectionRow>
                            <TextField
                                label="PIN"
                                bIsPassword
                                rangeMin={4}
                                rangeMax={6}
                                mustBeNumeric
                                value={pinInput}
                                onChange={(event) => setPinInput(event.target.value)}
                            />
                        </PanelSectionRow>
                        <PanelSectionRow>
                            <ButtonItem
                                layout="below"
                                onClick={async () => {
                                    const ok = await unlock(pinInput);
                                    setMessage(ok ? "" : "Falsche PIN.");
                                    setPinInput("");
                                    void refresh();
                                }}
                            >
                                Entsperren
                            </ButtonItem>
                        </PanelSectionRow>
                    </>
                ) : null}

                {state.pin_set && state.unlocked ? (
                    <>
                        <PanelSectionRow>
                            <TextField
                                label="Neue PIN (4–6 Ziffern)"
                                bIsPassword
                                rangeMin={4}
                                rangeMax={6}
                                mustBeNumeric
                                value={newPin}
                                onChange={(event) => setNewPin(event.target.value)}
                            />
                        </PanelSectionRow>
                        <PanelSectionRow>
                            <ButtonItem
                                layout="below"
                                onClick={async () => {
                                    const ok = await changePin(newPin);
                                    setMessage(ok ? "" : "PIN muss aus 4–6 Ziffern bestehen.");
                                    setNewPin("");
                                    void refresh();
                                }}
                            >
                                PIN ändern
                            </ButtonItem>
                        </PanelSectionRow>
                        <PanelSectionRow>
                            <ButtonItem
                                layout="below"
                                onClick={async () => {
                                    const ok = await removePin();
                                    setMessage(ok ? "" : "PIN konnte nicht entfernt werden.");
                                    void refresh();
                                }}
                            >
                                PIN-Schutz entfernen
                            </ButtonItem>
                        </PanelSectionRow>
                        <PanelSectionRow>
                            <ButtonItem
                                layout="below"
                                onClick={async () => {
                                    await lock();
                                    setMessage("");
                                    void refresh();
                                }}
                            >
                                Jetzt sperren
                            </ButtonItem>
                        </PanelSectionRow>
                    </>
                ) : null}

                {message ? (
                    <PanelSectionRow>
                        <div style={messageStyle}>{message}</div>
                    </PanelSectionRow>
                ) : null}
            </PanelSection>

            {!locked ? (
            <PanelSection title="Server">
                <PanelSectionRow>
                    <TextField
                        label="Server-URL"
                        value={serverUrl ?? state.server_url}
                        onChange={(event) => setServerUrl(event.target.value)}
                    />
                </PanelSectionRow>
                <PanelSectionRow>
                    <TextField
                        label="Token (leer lassen = unverändert)"
                        bIsPassword
                        value={tokenInput}
                        onChange={(event) => setTokenInput(event.target.value)}
                    />
                </PanelSectionRow>
                <PanelSectionRow>
                    <ButtonItem layout="below" disabled={locked} onClick={() => void saveServer()}>
                        Server speichern
                    </ButtonItem>
                </PanelSectionRow>
            </PanelSection>
            ) : null}
        </div>
    );
};

export default definePlugin(() => {
    const onToast = (message: ToastMessage) => {
        if (!message || typeof message.body !== "string") {
            return;
        }
        toaster.toast({
            title: message.title || "ScreenTime",
            body: message.body,
        });
    };
    const listener = addEventListener<[ToastMessage]>("screentime:toast", onToast);

    return {
        name: "ScreenTime",
        titleView: <div>ScreenTime</div>,
        content: <ScreenTimePanel />,
        icon: <FaHourglassHalf />,
        onDismount() {
            removeEventListener("screentime:toast", listener);
        },
    };
});
