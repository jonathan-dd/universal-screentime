export type PluginRunState = "idle" | "playing" | "break" | "locked";

export interface PluginState {
    enabled: boolean;
    state: PluginRunState;
    game_running: boolean;
    played_today_s: number;
    daily_limit_s: number;
    session_s: number;
    session_min: number;
    break_min: number;
    daily_limit_min: number;
    warn_sec: number;
    session_remaining_s: number;
    break_remaining_s: number;
    seconds_until_midnight: number;
    pin_set: boolean;
    unlocked: boolean;
    lockout_remaining_s: number;
    suspend_in_flight: boolean;
    suspend_error: string;
    server_url: string;
    token_set: boolean;
    server_connected: boolean;
    server_error: string;
    version: string;
}

export interface SettingPatch {
    daily_limit_min?: number;
    session_min?: number;
    break_min?: number;
    warn_sec?: number;
}

export interface ToastMessage {
    title?: string;
    body?: string;
}

export interface UpdateInfo {
    current: string;
    latest: string;
    available: boolean;
    notes: string;
    published_at: string;
    asset_url: string;
    asset_size: number;
    error: string;
}

export interface UpdateDownload {
    ok: boolean;
    path?: string;
    sha256?: string;
    version?: string;
    size?: number;
    error?: string;
}
