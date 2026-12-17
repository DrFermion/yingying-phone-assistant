package com.yingying.phoneassistant;

import android.accessibilityservice.AccessibilityService;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.content.pm.ResolveInfo;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.PowerManager;
import android.view.accessibility.AccessibilityNodeInfo;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.Date;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.TreeSet;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * 手机内置 Agent 的大脑：循环「截屏+界面元素 → 大模型工具调用 → 无障碍执行 → 再看新屏」。
 * 和电脑端 yyphone/agent.py 的 PhoneAgent 是同一套协议（同样的 11 个工具、同样的安全闸门）。
 */
public class AgentController {

    public static final AgentController INSTANCE = new AgentController();

    public static final String PREFS = "yy_prefs";
    public static final String DEFAULT_BASE_URL = "https://api.deepseek.com";
    public static final String DEFAULT_MODEL = "deepseek-flash";

    public interface Listener {
        void onLog(String kind, String text);

        void onState(boolean running, int step, int maxSteps, String task);

        void onFinished(boolean success, String summary, int steps, long totalTokens);
    }

    public static class RunOutcome {
        public boolean success;
        public String summary = "";
        public String stopReason = "";
        public int steps;
        public long totalTokens;
        public long elapsedMs;
    }

    private static final String SYSTEM_PROMPT = """
            你是「荧荧手机助手」(YingYing Phone Assistant)，一个直接运行在安卓手机上的 AI 助手，通过无障碍服务读取屏幕、截屏并替你操作手机。
            每一步你会收到：手机当前截图、界面元素清单（带编号 [n] 和点击中心 @(x,y)）、以及你之前动作的结果。
            你通过调用工具来操作手机，直到完成用户交给你的任务。

            可用工具：
            - tap(index 或 x, y)：点击。优先传界面元素编号 index（列表里的 [n]）；列表里没有时才用截图像素坐标。
            - tap_text(text, exact)：按文字/描述/资源 id 点击元素，比裸坐标稳，最推荐。
            - long_press(index 或 x, y, duration_ms)：长按。
            - swipe(x1, y1, x2, y2, duration_ms)：精确滑动。
            - scroll(direction, distance)：翻页滚动。direction 是手指滑动的方向："up"=手指向上滑（看下面的内容），"down"=手指向下滑（看上面的内容），"left"/"right" 同理。
            - input_text(text, clear)：向当前获得焦点的输入框输入文字（直接支持中文）；clear=true 会先清空原内容。输入前请先点一下输入框让它获得焦点（元素清单里标着「当前焦点」的就是）。
            - press_key(key)：按键。home / back / recent / enter。
            - open_app(app)：启动应用，可传常见中文名/英文名（微信、设置、淘宝、哔哩哔哩、Chrome…）或完整包名。
            - open_url(url)：用浏览器打开 http(s) 链接。
            - wait(seconds)：等待加载（0.2~30 秒）。
            - done(success, summary)：任务结束时调用。success=true 表示已完成，summary 用用户的语言简短总结做了什么、结果如何。

            工作规则：
            1. 每一步先看当前截图和元素清单再动手；不要凭空猜坐标。优先用 tap_text 或 index 点击，比裸坐标可靠。
            2. 一次只调用一个工具（除非是互不依赖的连续按键）。做了动作后，下一步会看到新屏幕；如果屏幕没变化，换一种做法（例如先点输入框再输入、先上滑、先按返回）。
            3. 需要找列表里的内容时用 scroll 滑动；不要反复点同一个没反应的按钮（同一步骤不要重试超过 2 次）。
            4. 遇到以下敏感界面，一定不要自己输入或确认：登录密码、支付密码、短信/邮箱验证码、银行卡、转账、下单付款——立刻调用 done(success=false, summary="需要用户本人处理：…") 并说明停在哪里。
            5. 被安全策略拦下（工具返回 BLOCKED）时，不要想办法绕过；调用 done(success=false, summary=…) 说明原因。如果返回 USER_DENIED（用户拒绝了确认弹窗），也不要重试。
            6. 任务完成前要确认结果真的生效（例如看到「发送成功」、页面跳到了目标页、开关已变成目标状态），再调用 done(success=true, …)。
            7. 不要重复已经成功的动作；不要调用不存在的工具；参数必须是合法 JSON。
            8. 用与用户任务相同的语言，先用一句简短的话说明下一步要做什么，然后调用工具。
            """;

    private static final String TOOLS_JSON = """
            [
              {"type":"function","function":{"name":"tap","description":"点击屏幕。推荐用 index（当前界面元素清单里的编号 [n]）；也可以给像素坐标 x,y。","parameters":{"type":"object","properties":{"index":{"type":"integer","description":"界面元素编号（元素清单里的 [n]）"},"x":{"type":"integer","description":"像素 x 坐标（不用 index 时必填）"},"y":{"type":"integer","description":"像素 y 坐标（不用 index 时必填）"}}}}},
              {"type":"function","function":{"name":"tap_text","description":"按文字 / content-desc / 资源 id 查找并点击界面元素，比裸坐标更稳。","parameters":{"type":"object","properties":{"text":{"type":"string","description":"要点击的元素上的文字、描述或资源 id（包含即可）"},"exact":{"type":"boolean","description":"true 时要求完全匹配（默认 false 模糊匹配）"}},"required":["text"]}}},
              {"type":"function","function":{"name":"long_press","description":"长按屏幕元素（支持 index 或 x,y），默认 800 毫秒。","parameters":{"type":"object","properties":{"index":{"type":"integer"},"x":{"type":"integer"},"y":{"type":"integer"},"duration_ms":{"type":"integer","description":"按住时长（毫秒），默认 800"}}}}},
              {"type":"function","function":{"name":"swipe","description":"从 (x1,y1) 滑动到 (x2,y2)，duration_ms 控制快慢。","parameters":{"type":"object","properties":{"x1":{"type":"integer"},"y1":{"type":"integer"},"x2":{"type":"integer"},"y2":{"type":"integer"},"duration_ms":{"type":"integer","description":"默认 300"}},"required":["x1","y1","x2","y2"]}}},
              {"type":"function","function":{"name":"scroll","description":"滚动当前页面。direction 是手指滑动方向：up=向上滑(看下面的内容)；down=向下滑(看上面的内容)；left/right 同理。","parameters":{"type":"object","properties":{"direction":{"type":"string","enum":["up","down","left","right"]},"distance":{"type":"number","description":"滑动距离占屏幕的比例，0.05~0.9，默认 0.5"},"duration_ms":{"type":"integer","description":"默认 400"}},"required":["direction"]}}},
              {"type":"function","function":{"name":"input_text","description":"向当前获得焦点的输入框输入文字（支持中文）；clear=true 先清空原内容。","parameters":{"type":"object","properties":{"text":{"type":"string","description":"要输入的文字"},"clear":{"type":"boolean","description":"是否先清空输入框原有内容，默认 false"}},"required":["text"]}}},
              {"type":"function","function":{"name":"press_key","description":"按系统按键。","parameters":{"type":"object","properties":{"key":{"type":"string","enum":["home","back","recent","enter"],"description":"按键名"}},"required":["key"]}}},
              {"type":"function","function":{"name":"open_app","description":"启动应用。可传常见中文名/英文名（微信、设置、淘宝、哔哩哔哩、Chrome…）或完整包名。","parameters":{"type":"object","properties":{"app":{"type":"string","description":"应用名或包名"}},"required":["app"]}}},
              {"type":"function","function":{"name":"open_url","description":"用浏览器打开 http(s) 链接。","parameters":{"type":"object","properties":{"url":{"type":"string"}},"required":["url"]}}},
              {"type":"function","function":{"name":"wait","description":"等待一段时间（用于页面加载）。","parameters":{"type":"object","properties":{"seconds":{"type":"number","description":"0.2 ~ 30 秒"}},"required":["seconds"]}}},
              {"type":"function","function":{"name":"done","description":"任务结束时调用：说明是否成功以及结果。","parameters":{"type":"object","properties":{"success":{"type":"boolean","description":"任务是否成功完成"},"summary":{"type":"string","description":"用用户的语言简短总结做了什么、结果如何"}},"required":["success","summary"]}}}
            ]
            """;

    private static final Set<String> TOOL_NAMES = new HashSet<>(Arrays.asList(
            "tap", "tap_text", "long_press", "swipe", "scroll", "input_text", "press_key", "open_app", "open_url", "wait", "done"));

    private static final Map<String, String> APP_ALIASES = new HashMap<>();

    static {
        APP_ALIASES.put("设置", "com.android.settings");
        APP_ALIASES.put("settings", "com.android.settings");
        APP_ALIASES.put("微信", "com.tencent.mm");
        APP_ALIASES.put("wechat", "com.tencent.mm");
        APP_ALIASES.put("qq", "com.tencent.mobileqq");
        APP_ALIASES.put("支付宝", "com.eg.android.AlipayGphone");
        APP_ALIASES.put("alipay", "com.eg.android.AlipayGphone");
        APP_ALIASES.put("淘宝", "com.taobao.taobao");
        APP_ALIASES.put("taobao", "com.taobao.taobao");
        APP_ALIASES.put("京东", "com.jingdong.app.mall");
        APP_ALIASES.put("拼多多", "com.xunmeng.pinduoduo");
        APP_ALIASES.put("抖音", "com.ss.android.ugc.aweme");
        APP_ALIASES.put("b站", "tv.danmaku.bili");
        APP_ALIASES.put("哔哩哔哩", "tv.danmaku.bili");
        APP_ALIASES.put("bilibili", "tv.danmaku.bili");
        APP_ALIASES.put("小红书", "com.xingin.xhs");
        APP_ALIASES.put("微博", "com.sina.weibo");
        APP_ALIASES.put("高德地图", "com.autonavi.minimap");
        APP_ALIASES.put("百度地图", "com.baidu.BaiduMap");
        APP_ALIASES.put("浏览器", "com.android.chrome");
        APP_ALIASES.put("chrome", "com.android.chrome");
        APP_ALIASES.put("相机", "com.android.camera");
        APP_ALIASES.put("camera", "com.android.camera");
        APP_ALIASES.put("相册", "com.miui.gallery");
        APP_ALIASES.put("图库", "com.miui.gallery");
        APP_ALIASES.put("电话", "com.android.contacts");
        APP_ALIASES.put("时钟", "com.android.deskclock");
        APP_ALIASES.put("计算器", "com.miui.calculator");
        APP_ALIASES.put("calendar", "com.android.calendar");
        APP_ALIASES.put("日历", "com.android.calendar");
        APP_ALIASES.put("youtube", "com.google.android.youtube");
        APP_ALIASES.put("telegram", "org.telegram.messenger");
        APP_ALIASES.put("whatsapp", "com.whatsapp");
        APP_ALIASES.put("gmail", "com.google.android.gm");
    }

    private final Set<Listener> listeners = Collections.newSetFromMap(new ConcurrentHashMap<Listener, Boolean>());
    private final List<String> logRing = Collections.synchronizedList(new ArrayList<String>());
    private final Handler main = new Handler(Looper.getMainLooper());
    private final SimpleDateFormat timeFmt = new SimpleDateFormat("HH:mm:ss", Locale.ROOT);

    private ExecutorService exec;
    private final ExecutorService clickExec = Executors.newCachedThreadPool(r -> {
        Thread t = new Thread(r, "yy-click");
        t.setDaemon(true);
        return t;
    });
    private volatile Context appCtx;
    private PowerManager.WakeLock wakeLock;
    private volatile boolean running = false;
    private volatile boolean cancelled = false;
    private volatile String currentTask = "";
    private volatile int currentStep = 0;
    private volatile int currentMaxSteps = 30;

    private AgentController() {
    }

    // ------------------------------------------------------------------ 对外接口
    public boolean isRunning() {
        return running;
    }

    public void addListener(Listener l) {
        if (l == null) return;
        listeners.add(l);
        final List<String> snapshot;
        synchronized (logRing) {
            snapshot = new ArrayList<>(logRing);
        }
        main.post(() -> {
            for (String line : snapshot) l.onLog("replay", line);
            if (running) l.onState(true, currentStep, currentMaxSteps, currentTask);
        });
    }

    public void removeListener(Listener l) {
        if (l != null) listeners.remove(l);
    }

    public List<String> getLogTail() {
        synchronized (logRing) {
            return new ArrayList<>(logRing);
        }
    }

    public static SharedPreferences prefs(Context ctx) {
        return ctx.getApplicationContext().getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }

    public void onAccessibilityConnected() {
        log("service", "无障碍服务已连接 ✨");
    }

    public void onAccessibilityDisconnected() {
        log("warn", "无障碍服务已断开（在 设置 → 无障碍 里重新打开）");
        if (running) cancel();
    }

    public void cancel() {
        if (running && !cancelled) {
            cancelled = true;
            log("warn", "收到停止请求，当前这步做完就停");
        }
    }

    public void start(Context ctx, String task) {
        if (running) {
            log("warn", "已有任务在运行，先等它结束或点停止");
            return;
        }
        String t = task == null ? "" : task.trim();
        if (t.isEmpty()) {
            log("warn", "任务描述是空的");
            return;
        }
        appCtx = ctx.getApplicationContext();
        currentTask = t;
        cancelled = false;
        running = true;
        currentStep = 0;
        SharedPreferences sp = prefs(appCtx);
        currentMaxSteps = Math.max(1, Math.min(100, sp.getInt("max_steps", 30)));
        if (exec == null || exec.isShutdown()) exec = Executors.newSingleThreadExecutor();
        notifyState(true, 0, currentMaxSteps, t);
        exec.submit(() -> runBlocking());
    }

    // ------------------------------------------------------------------ 日志与回调
    private void log(String kind, String text) {
        String line = timeFmt.format(new Date()) + " " + text;
        logRing.add(line);
        synchronized (logRing) {
            while (logRing.size() > 500) logRing.remove(0);
        }
        Context ctx = appCtx;
        if (ctx != null) {
            try (FileOutputStream fos = new FileOutputStream(new File(ctx.getFilesDir(), "agent_log.txt"), true)) {
                fos.write((line + "\n").getBytes(StandardCharsets.UTF_8));
            } catch (Exception ignored) {
            }
        }
        main.post(() -> {
            for (Listener l : listeners) {
                try {
                    l.onLog(kind, line);
                } catch (Exception ignored) {
                }
            }
        });
    }

    private void notifyState(boolean isRunning, int step, int maxSteps, String task) {
        main.post(() -> {
            for (Listener l : listeners) {
                try {
                    l.onState(isRunning, step, maxSteps, task);
                } catch (Exception ignored) {
                }
            }
        });
    }

    private void notifyFinished(boolean success, String summary, int steps, long totalTokens) {
        main.post(() -> {
            for (Listener l : listeners) {
                try {
                    l.onFinished(success, summary, steps, totalTokens);
                } catch (Exception ignored) {
                }
            }
        });
    }

    private static String shortText(String s, int max) {
        if (s == null) return "";
        String t = s.replace('\n', ' ').trim();
        return t.length() <= max ? t : t.substring(0, max - 1) + "…";
    }

    private static int clamp(long v, int lo, int hi) {
        return (int) Math.max(lo, Math.min(hi, v));
    }

    private static void sleepQuiet(long ms) {
        try {
            Thread.sleep(ms);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
    }

    private static void addUsage(long[] total, JSONObject usage) {
        if (usage == null) return;
        total[0] += usage.optLong("prompt_tokens", 0);
        total[1] += usage.optLong("completion_tokens", 0);
        total[2] += usage.optLong("total_tokens", 0);
    }

    private static JSONObject msg(String role, String content) {
        try {
            JSONObject o = new JSONObject();
            o.put("role", role);
            o.put("content", content);
            return o;
        } catch (Exception e) {
            throw new RuntimeException(e);
        }
    }

    // ------------------------------------------------------------------ 运行入口
    private void runBlocking() {
        RunOutcome out;
        try {
            out = loop();
        } catch (Throwable t) {
            out = new RunOutcome();
            out.success = false;
            out.stopReason = "exception";
            out.summary = "执行异常：" + t;
            log("error", out.summary);
        }
        running = false;
        currentStep = 0;
        releaseWakeLock();
        Context ctx = appCtx;
        if (ctx != null) {
            try {
                AgentService.stop(ctx);
            } catch (Exception ignored) {
            }
        }
        OverlayManager.INSTANCE.hideBubble();
        String cost = "";
        if (out.totalTokens > 0) cost = "，" + out.totalTokens + " tokens";
        if (out.success) log("done", "✅ 完成（" + out.steps + " 步" + cost + "）：" + out.summary);
        else log("fail", "❌ 未完成（" + out.steps + " 步，" + out.stopReason + cost + "）：" + out.summary);
        notifyState(false, out.steps, currentMaxSteps, "");
        notifyFinished(out.success, out.summary, out.steps, out.totalTokens);
    }

    /**
     * 任务期间持有唤醒锁：既让屏幕保持点亮（否则超时灭屏后截屏是黑的、手势也点不动），
     * 也能降低被小米/红米等系统在后台冻结（do_freezer_trap）的概率。
     */
    @SuppressWarnings("deprecation")
    private void acquireWakeLock() {
        try {
            if (wakeLock == null) {
                PowerManager pm = (PowerManager) appCtx.getSystemService(Context.POWER_SERVICE);
                if (pm != null) {
                    wakeLock = pm.newWakeLock(PowerManager.FULL_WAKE_LOCK | PowerManager.ACQUIRE_CAUSES_WAKEUP, "yyphone:agent");
                    wakeLock.setReferenceCounted(false);
                }
            }
            if (wakeLock != null && !wakeLock.isHeld()) wakeLock.acquire(30 * 60 * 1000L);
        } catch (Exception ignored) {
        }
    }

    private void releaseWakeLock() {
        try {
            if (wakeLock != null && wakeLock.isHeld()) wakeLock.release();
        } catch (Exception ignored) {
        }
    }

    private AgentAccessibilityService service() {
        return AgentAccessibilityService.get();
    }

    private static class Observation {
        byte[] png;
        UiTree tree = new UiTree();
        String pkg = "";
        int w = 1080;
        int h = 2400;
        String screenshotErr;
    }

    private Observation observe() throws Exception {
        AgentAccessibilityService svc = service();
        if (svc == null) throw new IllegalStateException("无障碍服务未连接（请到 设置 → 无障碍 → 荧荧手机助手 打开）");
        Observation o = new Observation();
        int[] sz = svc.screenSize();
        o.w = sz[0];
        o.h = sz[1];
        AccessibilityNodeInfo root = svc.root();
        if (root != null) {
            o.tree = UiTree.build(root);
            o.pkg = o.tree.packageName == null ? "" : o.tree.packageName;
        } else {
            o.tree.error = "拿不到当前窗口的根节点";
        }
        try {
            o.png = svc.captureScreenshotJpeg(80);
        } catch (Exception e) {
            o.screenshotErr = e.getMessage() == null ? e.toString() : e.getMessage();
            o.png = null;
        }
        return o;
    }

    private JSONObject buildUserMessage(int step, String task, Observation obs) throws Exception {
        StringBuilder sb = new StringBuilder();
        if (task != null) sb.append("【任务】").append(task).append("\n\n");
        sb.append("【第 ").append(step).append(" 步 · 当前屏幕】\n");
        sb.append("前台应用: ").append(obs.pkg.isEmpty() ? "未知" : obs.pkg)
                .append(" ｜ 屏幕: ").append(obs.w).append("x").append(obs.h).append('\n');
        if (obs.screenshotErr != null) {
            sb.append("⚠️ 截图失败: ").append(obs.screenshotErr).append("（请依赖下面的界面元素列表）\n");
        }
        if (!obs.tree.error.isEmpty() && obs.tree.elements.isEmpty()) {
            sb.append("⚠️ 界面元素树不可用: ").append(obs.tree.error).append("（请依赖截图）\n");
        }
        sb.append(obs.tree.toPromptText(6000));

        JSONArray parts = new JSONArray();
        JSONObject textPart = new JSONObject();
        textPart.put("type", "text");
        textPart.put("text", sb.toString());
        parts.put(textPart);
        if (obs.png != null && obs.png.length > 0) {
            String b64 = android.util.Base64.encodeToString(obs.png, android.util.Base64.NO_WRAP);
            JSONObject img = new JSONObject();
            img.put("type", "image_url");
            JSONObject url = new JSONObject();
            url.put("url", "data:image/jpeg;base64," + b64);
            img.put("image_url", url);
            parts.put(img);
        } else {
            JSONObject t2 = new JSONObject();
            t2.put("type", "text");
            t2.put("text", "（本步截图不可用）");
            parts.put(t2);
        }
        JSONObject m = new JSONObject();
        m.put("role", "user");
        m.put("content", parts);
        return m;
    }

    /** 只保留最近 keep 张截图，更早的换成占位文字（省 token）。 */
    private void trimImages(JSONArray messages, int keep) {
        int seen = 0;
        for (int i = messages.length() - 1; i >= 0; i--) {
            JSONObject m = messages.optJSONObject(i);
            if (m == null || !"user".equals(m.optString("role"))) continue;
            Object c = m.opt("content");
            if (!(c instanceof JSONArray)) continue;
            JSONArray parts = (JSONArray) c;
            JSONArray nw = new JSONArray();
            for (int j = 0; j < parts.length(); j++) {
                JSONObject p = parts.optJSONObject(j);
                if (p != null && "image_url".equals(p.optString("type"))) {
                    seen++;
                    if (seen > keep) {
                        try {
                            JSONObject t = new JSONObject();
                            t.put("type", "text");
                            t.put("text", "[较早的截图已省略以节省上下文]");
                            nw.put(t);
                        } catch (Exception ignored) {
                        }
                        continue;
                    }
                }
                nw.put(p);
            }
            try {
                m.put("content", nw);
            } catch (Exception ignored) {
            }
        }
    }

    // ------------------------------------------------------------------ 主循环
    private RunOutcome loop() {
        long t0 = System.currentTimeMillis();
        RunOutcome out = new RunOutcome();
        SharedPreferences sp = prefs(appCtx);
        String apiKey = sp.getString("api_key", "").trim();
        if (apiKey.isEmpty()) {
            out.stopReason = "no_api_key";
            out.summary = "还没有设置 API Key（在首页「② 大模型配置」里填）";
            return out;
        }
        LlmClient client = new LlmClient(apiKey, sp.getString("base_url", DEFAULT_BASE_URL), sp.getString("model", DEFAULT_MODEL));
        boolean autoConfirm = sp.getBoolean("auto_confirm", false);
        int maxSteps = Math.max(1, Math.min(100, sp.getInt("max_steps", 30)));
        currentMaxSteps = maxSteps;

        String kw = SafetyPolicy.INSTANCE.goalKeyword(currentTask);
        if (kw != null) log("warn", "任务描述里出现「" + kw + "」这类敏感词：涉及支付/删除/发送的步骤会先向你确认");

        JSONArray messages = new JSONArray();
        messages.put(msg("system", SYSTEM_PROMPT));
        long[] usage = new long[3];
        int nudges = 0;
        int stepsDone = 0;
        String stopReason = null;
        String finalSummary = "";
        boolean success = false;

        OverlayManager.INSTANCE.showBubble(appCtx, "荧");
        acquireWakeLock();

        for (int step = 1; step <= maxSteps; step++) {
            if (cancelled) {
                stopReason = "cancelled";
                finalSummary = "已取消";
                break;
            }
            stepsDone = step;
            currentStep = step;
            notifyState(true, step, maxSteps, currentTask);
            OverlayManager.INSTANCE.setBubbleText("荧" + step);

            Observation obs;
            try {
                obs = observe();
            } catch (Exception e) {
                stopReason = "device_error";
                finalSummary = "读取手机屏幕失败：" + e.getMessage();
                log("error", finalSummary);
                break;
            }
            log("observe", "第 " + step + " 步 · 前台 " + (obs.pkg.isEmpty() ? "?" : obs.pkg) + " · 识别到 " + obs.tree.elements.size() + " 个元素");
            try {
                messages.put(buildUserMessage(step, step == 1 ? currentTask : null, obs));
            } catch (Exception e) {
                stopReason = "internal_error";
                finalSummary = "构造消息失败：" + e.getMessage();
                log("error", finalSummary);
                break;
            }
            trimImages(messages, 2);

            LlmClient.ChatResult reply;
            try {
                reply = client.chat(messages, tools());
            } catch (Exception e) {
                stopReason = "provider_error";
                finalSummary = "调用模型失败：" + (e.getMessage() == null ? e.toString() : e.getMessage());
                log("error", finalSummary);
                break;
            }
            addUsage(usage, reply.usage);

            try {
                JSONObject asst = new JSONObject();
                asst.put("role", "assistant");
                asst.put("content", reply.content == null ? "" : reply.content);
                if (!reply.toolCalls.isEmpty()) {
                    JSONArray tcs = new JSONArray();
                    for (LlmClient.ToolCall tc : reply.toolCalls) {
                        JSONObject o = new JSONObject();
                        o.put("id", tc.id);
                        o.put("type", "function");
                        JSONObject fn = new JSONObject();
                        fn.put("name", tc.name);
                        fn.put("arguments", tc.args == null ? "{}" : tc.args);
                        o.put("function", fn);
                        tcs.put(o);
                    }
                    asst.put("tool_calls", tcs);
                }
                messages.put(asst);
            } catch (Exception ignored) {
            }
            if (reply.content != null && !reply.content.trim().isEmpty()) log("assistant", reply.content.trim());

            if (reply.toolCalls.isEmpty()) {
                nudges++;
                if (nudges >= 2) {
                    stopReason = "no_done_tool";
                    finalSummary = reply.content == null || reply.content.trim().isEmpty()
                            ? "模型只回了文字，没有调用 done" : reply.content.trim();
                    break;
                }
                try {
                    JSONObject nudge = new JSONObject();
                    nudge.put("role", "user");
                    nudge.put("content", "（系统提示）请通过工具调用继续：执行下一个动作，或调用 done(success, summary) 结束任务。");
                    messages.put(nudge);
                } catch (Exception ignored) {
                }
                continue;
            }
            nudges = 0;

            boolean stopNow = false;
            for (LlmClient.ToolCall tc : reply.toolCalls) {
                if (cancelled) break;
                JSONObject args;
                String parseErr = null;
                try {
                    args = (tc.args == null || tc.args.trim().isEmpty()) ? new JSONObject() : new JSONObject(tc.args);
                } catch (Exception e) {
                    args = new JSONObject();
                    parseErr = e.getMessage();
                }
                String resultText;
                if (parseErr != null) {
                    resultText = "ERROR: 工具参数不是合法 JSON（" + parseErr + "）。请用合法的 JSON 参数重新调用工具。";
                    log("action", tc.name + " → ERROR 参数 JSON 不合法");
                } else if ("done".equals(tc.name)) {
                    success = args.optBoolean("success", false);
                    finalSummary = args.optString("summary", "").trim();
                    if (finalSummary.isEmpty()) finalSummary = success ? "任务完成" : "任务未完成";
                    stopReason = "done";
                    log("action", "done(success=" + success + ", summary=" + shortText(finalSummary, 120) + ")");
                    stopNow = true;
                    break;
                } else if (!TOOL_NAMES.contains(tc.name)) {
                    resultText = "ERROR: 没有名为 " + tc.name + " 的工具。可用工具: " + new TreeSet<>(TOOL_NAMES);
                    log("action", tc.name + " → ERROR 未知工具");
                } else {
                    try {
                        resultText = execute(tc.name, args, obs, autoConfirm);
                    } catch (Exception e) {
                        resultText = "ERROR: 执行 " + tc.name + " 失败：" + (e.getMessage() == null ? e.toString() : e.getMessage());
                    }
                    log("action", tc.name + "(" + shortText(args.toString(), 120) + ") → " + shortText(resultText, 160));
                }
                try {
                    JSONObject toolMsg = new JSONObject();
                    toolMsg.put("role", "tool");
                    toolMsg.put("tool_call_id", tc.id);
                    toolMsg.put("name", tc.name);
                    toolMsg.put("content", resultText);
                    messages.put(toolMsg);
                } catch (Exception ignored) {
                }
            }
            if (stopNow) break;
            if (cancelled) {
                stopReason = "cancelled";
                finalSummary = "已取消";
                break;
            }
        }

        if (stopReason == null) {
            stopReason = "max_steps";
            finalSummary = "达到最大步数 " + maxSteps + " 仍未完成；可以把步数调大或把任务拆小";
        }
        if ("cancelled".equals(stopReason) && finalSummary.isEmpty()) finalSummary = "已取消";
        out.success = success;
        out.summary = finalSummary;
        out.stopReason = stopReason;
        out.steps = stepsDone;
        out.totalTokens = usage[2];
        out.elapsedMs = System.currentTimeMillis() - t0;
        return out;
    }

    private static JSONArray tools() {
        if (sTools == null) {
            try {
                sTools = new JSONArray(TOOLS_JSON);
            } catch (Exception e) {
                sTools = new JSONArray();
            }
        }
        return sTools;
    }

    private static JSONArray sTools;

    // ------------------------------------------------------------------ 安全闸门
    private String gate(SafetyPolicy.Risk risk, String actionDesc, boolean autoConfirm) {
        if (risk.level == SafetyPolicy.RISK_BLOCK) {
            log("blocked", actionDesc + " —— " + risk.reason);
            return "BLOCKED: " + risk.reason + "。不要尝试用其他方式绕过；请调用 done(success=false, summary=\"需要用户本人处理：" + risk.reason + "\")";
        }
        if (risk.level == SafetyPolicy.RISK_CONFIRM) {
            boolean allowed;
            if (autoConfirm) {
                allowed = true;
                log("confirm", "已自动确认（设置里开了自动确认）：" + actionDesc + "（" + risk.reason + "）");
            } else {
                OverlayManager.INSTANCE.setBubbleText("?");
                allowed = OverlayManager.INSTANCE.requestConfirm(appCtx, actionDesc + "\n\n允许荧荧执行吗？", risk.reason, 120000);
                log("confirm", (allowed ? "用户同意：" : "用户拒绝：") + actionDesc);
            }
            if (!allowed) {
                return "USER_DENIED: 用户拒绝了这个操作（" + actionDesc + "）。不要重试，换一种方式或调用 done(success=false, ...)。";
            }
        }
        return null;
    }

    // ------------------------------------------------------------------ 工具执行
    private String execute(String tool, JSONObject args, Observation obs, boolean autoConfirm) throws Exception {
        final int w = obs.w, h = obs.h;
        AgentAccessibilityService svc = service();
        if (svc == null) return "ERROR: 无障碍服务已断开";
        switch (tool) {
            case "tap":
            case "long_press":
                return doTapLike(tool, args, obs, autoConfirm);
            case "tap_text":
                return doTapText(args, obs, autoConfirm);
            case "swipe": {
                if (!args.has("x1") || !args.has("y1") || !args.has("x2") || !args.has("y2")) {
                    return "ERROR: swipe 需要整数参数 x1, y1, x2, y2";
                }
                int x1 = clamp(args.optInt("x1", 0), 0, w - 1);
                int y1 = clamp(args.optInt("y1", 0), 0, h - 1);
                int x2 = clamp(args.optInt("x2", 0), 0, w - 1);
                int y2 = clamp(args.optInt("y2", 0), 0, h - 1);
                long dur = clamp(args.optLong("duration_ms", 300), 50, 5000);
                String g = gate(SafetyPolicy.INSTANCE.assess("swipe", obs.pkg, null, null, null),
                        "滑动 (" + x1 + "," + y1 + ")→(" + x2 + "," + y2 + ") " + dur + "ms", autoConfirm);
                if (g != null) return g;
                if (!svc.dispatchSwipe(x1, y1, x2, y2, dur)) return "ERROR: 滑动手势没有被系统接受";
                sleepQuiet(450);
                return "OK: 已滑动 (" + x1 + "," + y1 + ") → (" + x2 + "," + y2 + ")，用时 " + dur + " 毫秒";
            }
            case "scroll":
                return doScroll(args, obs, autoConfirm);
            case "input_text":
                return doInputText(args, obs, autoConfirm);
            case "press_key":
                return doPressKey(args, obs, autoConfirm);
            case "open_app":
                return doOpenApp(args, obs, autoConfirm);
            case "open_url": {
                String url = args.optString("url", "").trim();
                if (url.isEmpty()) return "ERROR: open_url 需要 url 参数";
                if (!url.toLowerCase(Locale.ROOT).matches("^https?://.*")) {
                    String g = gate(new SafetyPolicy.Risk(SafetyPolicy.RISK_CONFIRM, "要打开的链接不是 http(s): " + shortText(url, 80)),
                            "打开链接 " + shortText(url, 80), autoConfirm);
                    if (g != null) return g;
                }
                Intent i = new Intent(Intent.ACTION_VIEW, Uri.parse(url));
                i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                appCtx.startActivity(i);
                sleepQuiet(1200);
                return "OK: 已用浏览器打开 " + shortText(url, 100);
            }
            case "wait": {
                double secs = args.optDouble("seconds", 1);
                if (Double.isNaN(secs)) secs = 1;
                secs = Math.max(0.2, Math.min(30, secs));
                sleepQuiet((long) (secs * 1000));
                return "OK: 已等待 " + String.format(Locale.ROOT, "%.1f", secs) + " 秒";
            }
            default:
                return "ERROR: 不支持的工具 " + tool;
        }
    }

    /**
     * 无障碍 ACTION_CLICK 是同步 binder 调用：如果目标 App 的主线程正忙（比如正在启动视频页），
     * 这个调用可能卡住很久。所以放到独立线程里等 2.5 秒，超时就放弃并让调用方回退手势。
     */
    private boolean clickElement(UiTree.UIElement el) {
        final AccessibilityNodeInfo target = el.clickNode != null ? el.clickNode : el.node;
        if (target == null) return false;
        try {
            java.util.concurrent.Future<Boolean> f = clickExec.submit(() -> {
                try {
                    return target.isClickable() && target.performAction(AccessibilityNodeInfo.ACTION_CLICK);
                } catch (Exception e) {
                    return false;
                }
            });
            try {
                return Boolean.TRUE.equals(f.get(2500, java.util.concurrent.TimeUnit.MILLISECONDS));
            } catch (java.util.concurrent.TimeoutException te) {
                f.cancel(true);
                return false;
            }
        } catch (Exception e) {
            return false;
        }
    }

    private String doTapLike(String tool, JSONObject args, Observation obs, boolean autoConfirm) throws Exception {
        AgentAccessibilityService svc = service();
        UiTree tree = obs.tree;
        UiTree.UIElement el = null;
        int x;
        int y;
        String targetLabel = "";
        String targetPkg = "";
        String desc;
        if (args.has("index") && !args.isNull("index")) {
            int idx = args.optInt("index", -1);
            el = tree.get(idx);
            if (el == null) {
                int n = tree.elements.size();
                if (n == 0) return "ERROR: 当前界面元素树不可用，没有可用的 index；请改用截图像素坐标 tap(x=…, y=…)";
                return "ERROR: 元素编号 " + idx + " 不存在（当前界面元素编号 1-" + n + "）";
            }
            x = Math.round(el.tapCx);
            y = Math.round(el.tapCy);
            targetLabel = el.label();
            targetPkg = el.pkg;
            desc = "元素[" + el.index + "]「" + shortText(targetLabel, 30) + "」";
        } else if (args.has("x") && args.has("y")) {
            x = args.optInt("x", 0);
            y = args.optInt("y", 0);
            UiTree.UIElement at = tree.elementAt(x, y);
            if (at != null) {
                targetLabel = at.label();
                targetPkg = at.pkg;
            }
            desc = !targetLabel.isEmpty() ? "坐标处的元素 «" + shortText(targetLabel, 30) + "»" : "坐标";
        } else {
            return "ERROR: 需要 index，或同时给出 x 和 y 坐标";
        }
        x = clamp(x, 0, obs.w - 1);
        y = clamp(y, 0, obs.h - 1);
        String what = "tap".equals(tool) ? "点击" : "长按";
        String actionDesc = what + " " + desc + " @(" + x + "," + y + ")";
        String g = gate(SafetyPolicy.INSTANCE.assess(tool, obs.pkg, targetLabel, targetPkg, null), actionDesc, autoConfirm);
        if (g != null) return g;
        if ("long_press".equals(tool)) {
            long dur = clamp(args.optLong("duration_ms", 800), 300, 5000);
            if (!svc.dispatchTap(x, y, dur)) return "ERROR: 长按手势没有被系统接受";
            sleepQuiet(350);
            return "OK: 已在 (" + x + "," + y + ") 长按 " + dur + " 毫秒"
                    + (targetLabel.isEmpty() ? "" : " 「" + shortText(targetLabel, 30) + "」");
        }
        // 手势优先：异步、不会卡在目标 App 的主线程上；手势失败才回退无障碍 ACTION_CLICK
        boolean ok = svc.dispatchTap(x, y, 60);
        if (!ok && el != null) ok = clickElement(el);
        if (!ok) return "ERROR: 点击没有被系统接受";
        sleepQuiet(400);
        return "OK: 已点击 (" + x + "," + y + ") " + (targetLabel.isEmpty() ? "" : "「" + shortText(targetLabel, 30) + "」");
    }

    private String doTapText(JSONObject args, Observation obs, boolean autoConfirm) throws Exception {
        String q = args.optString("text", "").trim();
        if (q.isEmpty()) return "ERROR: tap_text 需要非空的 text 参数";
        boolean exact = args.optBoolean("exact", false);
        List<UiTree.UIElement> hits = obs.tree.find(q, exact);
        if (hits.isEmpty()) {
            String near = obs.tree.labels(12);
            return "ERROR: 当前界面找不到文字/描述/id 匹配「" + q + "」的元素。可以先 scroll 查找，或用截图坐标 tap(x,y)。"
                    + (near.isEmpty() ? "" : " 当前界面能看到的元素: " + near);
        }
        UiTree.UIElement el = hits.get(0);
        int x = clamp(Math.round(el.tapCx), 0, obs.w - 1);
        int y = clamp(Math.round(el.tapCy), 0, obs.h - 1);
        String label = el.label().isEmpty() ? q : el.label();
        String actionDesc = "点击文字『" + q + "』→ 元素[" + el.index + "]「" + shortText(label, 30) + "」@(" + x + "," + y + ")";
        String g = gate(SafetyPolicy.INSTANCE.assess("tap_text", obs.pkg, label + " " + q, el.pkg, null), actionDesc, autoConfirm);
        if (g != null) return g;
        boolean ok = service().dispatchTap(x, y, 60);
        if (!ok) ok = clickElement(el);
        if (!ok) return "ERROR: 点击没有被系统接受";
        sleepQuiet(400);
        String more = hits.size() > 1 ? "（共 " + hits.size() + " 个匹配，点了最合适的那个）" : "";
        return "OK: 已点击 (" + x + "," + y + ") 元素[" + el.index + "]「" + shortText(label, 30) + "」" + more;
    }

    private String doScroll(JSONObject args, Observation obs, boolean autoConfirm) throws Exception {
        String dir = args.optString("direction", "down").trim().toLowerCase(Locale.ROOT);
        if (!Arrays.asList("up", "down", "left", "right").contains(dir)) {
            return "ERROR: direction 只能是 up / down / left / right";
        }
        double frac = args.optDouble("distance", 0.5);
        if (Double.isNaN(frac)) frac = 0.5;
        frac = Math.max(0.05, Math.min(0.9, frac));
        long dur = clamp(args.optLong("duration_ms", 400), 100, 3000);
        int w = obs.w, h = obs.h;
        int cx = w / 2, cy = h / 2;
        int x1, y1, x2, y2;
        if (dir.equals("up") || dir.equals("down")) {
            int dist = (int) (h * frac);
            x1 = cx;
            x2 = cx;
            if (dir.equals("up")) {
                y1 = cy + dist / 2;
                y2 = cy - dist / 2;
            } else {
                y1 = cy - dist / 2;
                y2 = cy + dist / 2;
            }
        } else {
            int dist = (int) (w * frac);
            y1 = cy;
            y2 = cy;
            if (dir.equals("left")) {
                x1 = cx + dist / 2;
                x2 = cx - dist / 2;
            } else {
                x1 = cx - dist / 2;
                x2 = cx + dist / 2;
            }
        }
        x1 = clamp(x1, 0, w - 1);
        x2 = clamp(x2, 0, w - 1);
        y1 = clamp(y1, 0, h - 1);
        y2 = clamp(y2, 0, h - 1);
        String sees = dir.equals("up") ? "下面" : dir.equals("down") ? "上面" : dir.equals("left") ? "右边" : "左边";
        String g = gate(SafetyPolicy.INSTANCE.assess("scroll", obs.pkg, null, null, null),
                "手指向 " + dir + " 滑动，查看" + sees + "的内容", autoConfirm);
        if (g != null) return g;
        if (!service().dispatchSwipe(x1, y1, x2, y2, dur)) return "ERROR: 滑动手势没有被系统接受";
        sleepQuiet(450);
        return "OK: 手指向 " + dir + " 滑动（看" + sees + "的内容），" + dur + " ms";
    }

    private static AccessibilityNodeInfo findFocusedEditable(AccessibilityNodeInfo node, int depth) {
        if (node == null || depth > 60) return null;
        try {
            if (node.isFocused() && node.isEditable()) return node;
            int n = node.getChildCount();
            for (int i = 0; i < n; i++) {
                AccessibilityNodeInfo c = node.getChild(i);
                AccessibilityNodeInfo r = findFocusedEditable(c, depth + 1);
                if (r != null) return r;
            }
        } catch (Exception ignored) {
        }
        return null;
    }

    private boolean setNodeText(AccessibilityNodeInfo node, String text) {
        try {
            node.performAction(AccessibilityNodeInfo.ACTION_FOCUS);
            Bundle b = new Bundle();
            b.putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, text);
            if (node.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, b)) return true;
        } catch (Exception ignored) {
        }
        try {
            ClipboardManager cm = (ClipboardManager) appCtx.getSystemService(Context.CLIPBOARD_SERVICE);
            if (cm != null) {
                cm.setPrimaryClip(ClipData.newPlainText("yyphone", text));
                node.performAction(AccessibilityNodeInfo.ACTION_FOCUS);
                if (node.performAction(AccessibilityNodeInfo.ACTION_PASTE)) return true;
            }
        } catch (Exception ignored) {
        }
        return false;
    }

    private String doInputText(JSONObject args, Observation obs, boolean autoConfirm) throws Exception {
        String text = args.optString("text", "");
        if (text.isEmpty()) return "ERROR: input_text 需要非空的 text 参数";
        UiTree.UIElement focused = obs.tree.focused();
        String actionDesc = "输入文字「" + shortText(text, 40) + "」";
        String g = gate(SafetyPolicy.INSTANCE.assess("input_text", obs.pkg, focused == null ? null : focused.label(), null, focused),
                actionDesc, autoConfirm);
        if (g != null) return g;
        AccessibilityNodeInfo node = obs.tree.focusedNode;
        if (node == null && focused != null) node = focused.node;
        if (node == null) {
            AgentAccessibilityService svc = service();
            if (svc != null) node = findFocusedEditable(svc.root(), 0);
        }
        if (node == null) return "ERROR: 当前没有获得焦点的输入框。请先 tap 或 tap_text 点一下输入框，再输入文字。";
        boolean clear = args.optBoolean("clear", false);
        boolean ok;
        if (clear) {
            setNodeText(node, "");
            sleepQuiet(120);
            node = findFocusedEditable(service().root(), 0);
            if (node == null) node = obs.tree.focusedNode;
        }
        ok = node != null && setNodeText(node, text);
        if (!ok) {
            AccessibilityNodeInfo fresh = findFocusedEditable(service().root(), 0);
            if (fresh != null) ok = setNodeText(fresh, text);
        }
        if (!ok) return "ERROR: 输入失败（系统不接受向这个输入框设置文字）";
        sleepQuiet(250);
        return "OK: 已输入「" + shortText(text, 40) + "」" + (clear ? "（先清空了原内容）" : "");
    }

    private String doPressKey(JSONObject args, Observation obs, boolean autoConfirm) throws Exception {
        String key = args.optString("key", "").trim().toLowerCase(Locale.ROOT);
        String g = gate(SafetyPolicy.INSTANCE.assess("press_key", obs.pkg, null, null, null), "按下按键 " + key, autoConfirm);
        if (g != null) return g;
        AgentAccessibilityService svc = service();
        boolean ok = false;
        switch (key) {
            case "home":
                ok = svc.performGlobalAction(AccessibilityService.GLOBAL_ACTION_HOME);
                break;
            case "back":
                ok = svc.performGlobalAction(AccessibilityService.GLOBAL_ACTION_BACK);
                break;
            case "recent":
                ok = svc.performGlobalAction(AccessibilityService.GLOBAL_ACTION_RECENTS);
                break;
            case "enter": {
                AccessibilityNodeInfo n = obs.tree.focusedNode;
                if (n == null) n = findFocusedEditable(svc.root(), 0);
                ok = n != null && n.performAction(AccessibilityNodeInfo.AccessibilityAction.ACTION_IME_ENTER.getId());
                break;
            }
            default:
                return "ERROR: 不认识的按键 " + key + "（可用：home / back / recent / enter）";
        }
        if (!ok) return "ERROR: 按键 " + key + " 没有生效";
        sleepQuiet(500);
        return "OK: 已按下按键 " + key;
    }

    // ------------------------------------------------------------------ open_app 解析
    private static class AppLookup {
        String pkg;
        String label = "";
        String err;
    }

    private String appLabel(String pkg) {
        try {
            PackageManager pm = appCtx.getPackageManager();
            return String.valueOf(pm.getApplicationLabel(pm.getApplicationInfo(pkg, 0)));
        } catch (Exception e) {
            return "";
        }
    }

    private boolean isForegroundPackage(String pkg) {
        AgentAccessibilityService svc = service();
        if (svc == null) return false;
        try {
            AccessibilityNodeInfo root = svc.root();
            return root != null && pkg.equals(String.valueOf(root.getPackageName()));
        } catch (Exception e) {
            return false;
        }
    }

    private boolean isInstalled(String pkg) {
        try {
            appCtx.getPackageManager().getPackageInfo(pkg, 0);
            return true;
        } catch (Exception e) {
            return false;
        }
    }

    private AppLookup resolveApp(String app) {
        AppLookup r = new AppLookup();
        String key = app.trim().toLowerCase(Locale.ROOT);
        // 1) 包名
        if (app.contains(".") && isInstalled(app.trim())) {
            r.pkg = app.trim();
            r.label = appLabel(r.pkg);
            return r;
        }
        // 2) 别名表
        String alias = APP_ALIASES.get(key);
        if (alias != null) {
            if (isInstalled(alias)) {
                r.pkg = alias;
                r.label = appLabel(r.pkg);
                return r;
            }
            // 别名不在本机 → 继续用应用名做模糊匹配（比如 miui 自己的设置包名不同）
        }
        // 3) 用桌面应用的真实显示名匹配（中文应用名也能匹配）
        try {
            PackageManager pm = appCtx.getPackageManager();
            Intent launcher = new Intent(Intent.ACTION_MAIN);
            launcher.addCategory(Intent.CATEGORY_LAUNCHER);
            List<ResolveInfo> apps = pm.queryIntentActivities(launcher, 0);
            Map<String, String> matches = new HashMap<>();
            for (ResolveInfo ri : apps) {
                String label = ri.loadLabel(pm).toString();
                String pkg = ri.activityInfo.packageName;
                if (label.toLowerCase(Locale.ROOT).contains(key) || pkg.toLowerCase(Locale.ROOT).contains(key)) {
                    matches.put(pkg, label);
                }
            }
            if (matches.size() == 1) {
                r.pkg = matches.keySet().iterator().next();
                r.label = matches.get(r.pkg);
                return r;
            }
            if (matches.size() > 1) {
                StringBuilder sb = new StringBuilder();
                int n = 0;
                for (Map.Entry<String, String> e : matches.entrySet()) {
                    if (n >= 8) break;
                    if (sb.length() > 0) sb.append("、");
                    sb.append(e.getValue()).append("(").append(e.getKey()).append(")");
                    n++;
                }
                r.err = "「" + app + "」匹配到多个应用：" + sb + "。请改用完整包名调用 open_app";
                return r;
            }
        } catch (Exception ignored) {
        }
        r.err = "没找到应用「" + app + "」。请改用完整包名（例如 com.android.settings）";
        return r;
    }

    private String doOpenApp(JSONObject args, Observation obs, boolean autoConfirm) throws Exception {
        String app = args.optString("app", "").trim();
        if (app.isEmpty()) return "ERROR: open_app 需要 app 参数（应用名或包名）";
        AppLookup look = resolveApp(app);
        if (look.pkg == null) return "ERROR: " + (look.err == null ? "找不到应用" : look.err);
        String g = gate(SafetyPolicy.INSTANCE.assess("open_app", obs.pkg, app, look.pkg, null),
                "打开应用「" + app + "」(" + look.pkg + ")", autoConfirm);
        if (g != null) return g;
        PackageManager pm = appCtx.getPackageManager();
        Intent li = pm.getLaunchIntentForPackage(look.pkg);
        if (li == null) {
            Intent launcher = new Intent(Intent.ACTION_MAIN);
            launcher.addCategory(Intent.CATEGORY_LAUNCHER);
            List<ResolveInfo> apps = pm.queryIntentActivities(launcher, 0);
            for (ResolveInfo ri : apps) {
                if (ri.activityInfo.packageName.equals(look.pkg)) {
                    li = new Intent(Intent.ACTION_MAIN);
                    li.addCategory(Intent.CATEGORY_LAUNCHER);
                    li.setClassName(ri.activityInfo.packageName, ri.activityInfo.name);
                    break;
                }
            }
        }
        if (li == null) return "ERROR: 无法启动应用 " + look.pkg + "（没有可启动的界面）";
        li.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        try {
            appCtx.startActivity(li);
        } catch (Exception e) {
        }
        sleepQuiet(1300);
        boolean fg = isForegroundPackage(look.pkg);
        if (!fg) {
            // 后台启动 Activity 被系统 / MIUI 拦住了 → 回桌面点应用图标（用无障碍手势，不依赖后台弹出权限）
            AgentAccessibilityService svc = service();
            if (svc != null) {
                svc.performGlobalAction(AccessibilityService.GLOBAL_ACTION_HOME);
                sleepQuiet(900);
                UiTree launcherTree = UiTree.build(svc.root());
                String label = look.label == null || look.label.isEmpty() ? app : look.label;
                UiTree.UIElement icon = launcherTree.best(label, false);
                if (icon == null) icon = launcherTree.best(app, false);
                if (icon != null) {
                    boolean tok = svc.dispatchTap(icon.tapCx, icon.tapCy, 60);
                    sleepQuiet(1500);
                }
            }
        }
        return "OK: 已启动「" + app + "」(" + look.pkg + ")";
    }
}
