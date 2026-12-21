import { callable } from "@decky/api";

import type { PluginState, SettingPatch, UpdateDownload, UpdateInfo } from "./types";

export const getState = callable<[], PluginState>("get_state");
export const setSettings = callable<[patch: SettingPatch], boolean>("set_settings");
export const setEnabled = callable<[enabled: boolean], boolean>("set_enabled");
export const setServerConfig = callable<[url: string, token: string], boolean>("set_server_config");
export const setupPin = callable<[pin: string], boolean>("setup_pin");
export const unlock = callable<[pin: string], boolean>("unlock");
export const lock = callable<[], void>("lock");
export const changePin = callable<[new_pin: string], boolean>("change_pin");
export const removePin = callable<[], boolean>("remove_pin");
export const checkUpdate = callable<[force: boolean], UpdateInfo>("check_update");
export const downloadUpdate = callable<[version: string], UpdateDownload>("download_update");
