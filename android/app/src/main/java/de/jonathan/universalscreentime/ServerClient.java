package de.jonathan.universalscreentime;

import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;

public final class ServerClient {
    private ServerClient() {}

    public static JSONObject getState(String baseUrl, String token) throws Exception {
        return request("GET", baseUrl, token, "/api/state", null);
    }

    public static JSONObject tick(String baseUrl, String token, String device,
                                  String session, int seq, double activeS) throws Exception {
        JSONObject body = new JSONObject();
        body.put("device", device);
        body.put("session", session);
        body.put("seq", seq);
        body.put("active_s", activeS);
        return request("POST", baseUrl, token, "/api/tick", body);
    }

    public static JSONObject setSettings(String baseUrl, String token,
                                         JSONObject patch) throws Exception {
        return request("POST", baseUrl, token, "/api/settings", patch);
    }

    public static JSONObject request(String method, String baseUrl, String token,
                                     String path, JSONObject body) throws Exception {
        String base = baseUrl == null ? "" : baseUrl.trim();
        while (base.endsWith("/")) {
            base = base.substring(0, base.length() - 1);
        }
        if (base.isEmpty()) {
            throw new IOException("Server-URL fehlt");
        }
        HttpURLConnection conn = (HttpURLConnection) new URL(base + path).openConnection();
        conn.setConnectTimeout(3000);
        conn.setReadTimeout(5000);
        conn.setRequestMethod(method);
        conn.setRequestProperty("Accept", "application/json");
        if (token != null && !token.isEmpty()) {
            conn.setRequestProperty("X-ScreenTime-Token", token);
        }
        if (body != null) {
            byte[] data = body.toString().getBytes(StandardCharsets.UTF_8);
            conn.setDoOutput(true);
            conn.setRequestProperty("Content-Type", "application/json");
            conn.setFixedLengthStreamingMode(data.length);
            try (OutputStream out = conn.getOutputStream()) {
                out.write(data);
            }
        }
        int code = conn.getResponseCode();
        InputStream stream = (code >= 200 && code < 300)
                ? conn.getInputStream() : conn.getErrorStream();
        StringBuilder sb = new StringBuilder();
        if (stream != null) {
            try (BufferedReader reader = new BufferedReader(
                    new InputStreamReader(stream, StandardCharsets.UTF_8))) {
                String line;
                while ((line = reader.readLine()) != null) {
                    sb.append(line);
                }
            }
        }
        conn.disconnect();
        String text = sb.toString();
        JSONObject json = text.isEmpty() ? new JSONObject() : new JSONObject(text);
        if (code < 200 || code >= 300) {
            String err = json.optString("error", "HTTP " + code);
            if (code == 401) {
                err = "Token falsch";
            }
            throw new IOException(err + " (HTTP " + code + ")");
        }
        return json;
    }
}
