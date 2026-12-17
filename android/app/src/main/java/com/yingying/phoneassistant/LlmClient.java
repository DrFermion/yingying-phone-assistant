package com.yingying.phoneassistant;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;

/**
 * OpenAI 兼容的 chat.completions 客户端（HttpURLConnection + org.json，无第三方依赖）。
 * 支持图片消息（image_url data URL）和 function calling，429/5xx 自动重试。
 */
public class LlmClient {

    public static class ToolCall {
        public String id = "";
        public String name = "";
        public String args = "{}";
    }

    public static class ChatResult {
        public String content = "";
        public String reasoning = "";
        public List<ToolCall> toolCalls = new ArrayList<>();
        public JSONObject usage = new JSONObject();
        public String finishReason = "";
    }

    private final String apiKey;
    private final String baseUrl;
    private final String model;
    private final int timeoutMs;

    public LlmClient(String apiKey, String baseUrl, String model) {
        this(apiKey, baseUrl, model, 180000);
    }

    public LlmClient(String apiKey, String baseUrl, String model, int timeoutMs) {
        this.apiKey = apiKey == null ? "" : apiKey.trim();
        this.baseUrl = normalizeBase(baseUrl);
        this.model = (model == null || model.trim().isEmpty()) ? "deepseek-flash" : model.trim();
        this.timeoutMs = timeoutMs;
    }

    private static String normalizeBase(String base) {
        String b = base == null ? "" : base.trim();
        while (b.endsWith("/")) b = b.substring(0, b.length() - 1);
        if (b.isEmpty()) b = "https://api.deepseek.com";
        return b;
    }

    public String endpoint() {
        return baseUrl.endsWith("/v1") ? baseUrl + "/chat/completions" : baseUrl + "/v1/chat/completions";
    }

    public String getModel() {
        return model;
    }

    public ChatResult chat(JSONArray messages, JSONArray tools) throws Exception {
        JSONObject body = new JSONObject();
        body.put("model", model);
        body.put("messages", messages);
        if (tools != null) {
            body.put("tools", tools);
            body.put("tool_choice", "auto");
        }
        byte[] payload = body.toString().getBytes(StandardCharsets.UTF_8);
        Exception last = null;
        for (int attempt = 0; attempt <= 2; attempt++) {
            HttpURLConnection conn = null;
            try {
                conn = (HttpURLConnection) new URL(endpoint()).openConnection();
                conn.setRequestMethod("POST");
                conn.setConnectTimeout(20000);
                conn.setReadTimeout(timeoutMs);
                conn.setDoOutput(true);
                conn.setRequestProperty("Authorization", "Bearer " + apiKey);
                conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
                conn.setRequestProperty("Accept", "application/json");
                conn.setRequestProperty("User-Agent", "yingying-phone-assistant/2.0 (android)");
                try (OutputStream os = conn.getOutputStream()) {
                    os.write(payload);
                }
                int code = conn.getResponseCode();
                InputStream is = (code >= 200 && code < 300) ? conn.getInputStream() : conn.getErrorStream();
                String resp = readAll(is);
                if (code < 200 || code >= 300) {
                    String msg = "API 返回 HTTP " + code + ": " + extractError(resp);
                    last = new IllegalStateException(msg);
                    if ((code == 429 || code >= 500) && attempt < 2) {
                        sleepQuiet((1500L << attempt));
                        continue;
                    }
                    throw last;
                }
                return parse(new JSONObject(resp));
            } catch (IOException e) {
                last = new Exception("连接 API 失败（" + endpoint() + "）：" + e.getMessage(), e);
                if (attempt < 2) {
                    sleepQuiet(1500L << attempt);
                    continue;
                }
                throw last;
            } finally {
                if (conn != null) conn.disconnect();
            }
        }
        throw last != null ? last : new Exception("调用 API 失败");
    }

    public String ping() throws Exception {
        JSONArray msgs = new JSONArray();
        JSONObject u = new JSONObject();
        u.put("role", "user");
        u.put("content", "回复 OK 两个字母即可。");
        msgs.put(u);
        ChatResult r = chat(msgs, null);
        return r.content.trim();
    }

    private static void sleepQuiet(long ms) {
        try {
            Thread.sleep(ms);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
    }

    private static String readAll(InputStream is) throws IOException {
        if (is == null) return "";
        StringBuilder sb = new StringBuilder();
        try (BufferedReader br = new BufferedReader(new InputStreamReader(is, StandardCharsets.UTF_8))) {
            char[] buf = new char[8192];
            int n;
            while ((n = br.read(buf)) > 0) sb.append(buf, 0, n);
        }
        return sb.toString();
    }

    public static String extractError(String text) {
        if (text == null) return "";
        try {
            JSONObject obj = new JSONObject(text);
            Object err = obj.opt("error");
            if (err instanceof JSONObject) {
                String m = ((JSONObject) err).optString("message", "");
                if (!m.isEmpty()) return m;
                return err.toString();
            }
            if (err instanceof String) return (String) err;
            String m = obj.optString("message", "");
            if (!m.isEmpty()) return m;
        } catch (Exception ignored) {
        }
        String s = text.trim();
        return s.length() > 500 ? s.substring(0, 500) : s;
    }

    private static ChatResult parse(JSONObject data) throws Exception {
        if (data.has("error") && !data.isNull("error")) {
            throw new Exception("API 报错：" + extractError(data.toString()));
        }
        JSONArray choices = data.optJSONArray("choices");
        if (choices == null || choices.length() == 0) {
            throw new Exception("API 没有返回 choices");
        }
        JSONObject ch = choices.optJSONObject(0);
        JSONObject msg = ch == null ? null : ch.optJSONObject("message");
        if (msg == null) throw new Exception("API 返回里没有 message");
        ChatResult res = new ChatResult();
        Object contentObj = msg.opt("content");
        if (contentObj instanceof String) res.content = (String) contentObj;
        Object reasoningObj = msg.has("reasoning_content") ? msg.opt("reasoning_content") : msg.opt("reasoning");
        if (reasoningObj instanceof String) res.reasoning = (String) reasoningObj;
        res.finishReason = ch.optString("finish_reason", "");
        JSONArray tcs = msg.optJSONArray("tool_calls");
        if (tcs != null) {
            for (int i = 0; i < tcs.length(); i++) {
                JSONObject tc = tcs.optJSONObject(i);
                if (tc == null) continue;
                JSONObject fn = tc.optJSONObject("function");
                if (fn == null) continue;
                ToolCall call = new ToolCall();
                call.id = tc.optString("id", "call_" + i);
                call.name = fn.optString("name", "");
                Object a = fn.opt("arguments");
                if (a instanceof String) call.args = (String) a;
                else if (a != null) call.args = a.toString();
                res.toolCalls.add(call);
            }
        }
        JSONObject usage = data.optJSONObject("usage");
        if (usage != null) res.usage = usage;
        return res;
    }
}
