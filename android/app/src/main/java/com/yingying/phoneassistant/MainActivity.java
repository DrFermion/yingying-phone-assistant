package com.yingying.phoneassistant;

import android.Manifest;
import android.app.Activity;
import android.app.NotificationManager;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.provider.Settings;
import android.text.method.ScrollingMovementMethod;
import android.view.View;
import android.widget.Button;
import android.widget.CheckBox;
import android.widget.EditText;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import java.util.List;

/**
 * 主界面：权限引导 + 模型配置 + 任务输入 + 实时日志。
 * 也支持通过 Intent 传参（方便脚本/自动化）：
 *   am start -n com.yingying.phoneassistant/.MainActivity \
 *     --es api_key sk-xxx --es base_url https://api.deepseek.com --es model deepseek-flash \
 *     --ei max_steps 30 --ez auto_confirm true --es task "打开设置，看电池电量"
 */
public class MainActivity extends Activity implements AgentController.Listener {

    private TextView tvAccessibilityStatus, tvOverlayStatus, tvNotificationStatus, tvService, tvState, tvPing, tvLog;
    private EditText etApiKey, etBaseUrl, etModel, etMaxSteps, etTask;
    private CheckBox cbAutoConfirm;
    private Button btnStart, btnStop;
    private ScrollView svLog;
    private final Handler main = new Handler(Looper.getMainLooper());
    private boolean pingBusy = false;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);

        tvAccessibilityStatus = findViewById(R.id.tv_accessibility_status);
        tvOverlayStatus = findViewById(R.id.tv_overlay_status);
        tvNotificationStatus = findViewById(R.id.tv_notification_status);
        tvService = findViewById(R.id.tv_service);
        tvState = findViewById(R.id.tv_state);
        tvPing = findViewById(R.id.tv_ping);
        tvLog = findViewById(R.id.tv_log);
        etApiKey = findViewById(R.id.et_api_key);
        etBaseUrl = findViewById(R.id.et_base_url);
        etModel = findViewById(R.id.et_model);
        etMaxSteps = findViewById(R.id.et_max_steps);
        etTask = findViewById(R.id.et_task);
        cbAutoConfirm = findViewById(R.id.cb_auto_confirm);
        btnStart = findViewById(R.id.btn_start);
        btnStop = findViewById(R.id.btn_stop);
        svLog = findViewById(R.id.sv_log);
        tvLog.setMovementMethod(new ScrollingMovementMethod());

        loadPrefs();

        findViewById(R.id.btn_accessibility).setOnClickListener(v -> {
            try {
                startActivity(new Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS));
                Toast.makeText(this, "在「无障碍」列表里找到「荧荧手机助手」并打开", Toast.LENGTH_LONG).show();
            } catch (Exception e) {
                toast("打不开无障碍设置：" + e.getMessage());
            }
        });
        findViewById(R.id.btn_overlay).setOnClickListener(v -> {
            try {
                startActivity(new Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION, Uri.parse("package:" + getPackageName())));
            } catch (Exception e) {
                toast("打不开悬浮窗设置：" + e.getMessage());
            }
        });
        findViewById(R.id.btn_notification).setOnClickListener(v -> requestNotificationAndBattery());
        findViewById(R.id.btn_save).setOnClickListener(v -> {
            saveFields();
            toast("配置已保存");
        });
        findViewById(R.id.btn_ping).setOnClickListener(v -> pingModel());
        btnStart.setOnClickListener(v -> startTask());
        btnStop.setOnClickListener(v -> {
            AgentController.INSTANCE.cancel();
            toast("正在停止…");
        });

        handleIntentExtras(getIntent());
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        handleIntentExtras(intent);
    }

    @Override
    protected void onResume() {
        super.onResume();
        refreshStatus();
        AgentController.INSTANCE.addListener(this);
        updateButtons(AgentController.INSTANCE.isRunning());
    }

    @Override
    protected void onPause() {
        super.onPause();
        AgentController.INSTANCE.removeListener(this);
    }

    // ------------------------------------------------------------------ 配置读写
    private void loadPrefs() {
        SharedPreferences sp = AgentController.prefs(this);
        etApiKey.setText(sp.getString("api_key", ""));
        etBaseUrl.setText(sp.getString("base_url", AgentController.DEFAULT_BASE_URL));
        etModel.setText(sp.getString("model", AgentController.DEFAULT_MODEL));
        etMaxSteps.setText(String.valueOf(sp.getInt("max_steps", 30)));
        cbAutoConfirm.setChecked(sp.getBoolean("auto_confirm", false));
    }

    private void saveFields() {
        SharedPreferences.Editor ed = AgentController.prefs(this).edit();
        ed.putString("api_key", etApiKey.getText().toString().trim());
        String base = etBaseUrl.getText().toString().trim();
        ed.putString("base_url", base.isEmpty() ? AgentController.DEFAULT_BASE_URL : base);
        String model = etModel.getText().toString().trim();
        ed.putString("model", model.isEmpty() ? AgentController.DEFAULT_MODEL : model);
        int steps = 30;
        try {
            steps = Integer.parseInt(etMaxSteps.getText().toString().trim());
        } catch (Exception ignored) {
        }
        if (steps < 1) steps = 1;
        if (steps > 100) steps = 100;
        ed.putInt("max_steps", steps);
        ed.putBoolean("auto_confirm", cbAutoConfirm.isChecked());
        ed.apply();
    }

    /** 支持 am start 传参：先把当前界面上的值保存，再覆盖 extras */
    private void handleIntentExtras(Intent intent) {
        if (intent == null) return;
        boolean any = false;
        SharedPreferences.Editor ed = AgentController.prefs(this).edit();
        if (intent.hasExtra("api_key")) {
            ed.putString("api_key", intent.getStringExtra("api_key"));
            any = true;
        }
        if (intent.hasExtra("base_url")) {
            ed.putString("base_url", intent.getStringExtra("base_url"));
            any = true;
        }
        if (intent.hasExtra("model")) {
            ed.putString("model", intent.getStringExtra("model"));
            any = true;
        }
        if (intent.hasExtra("max_steps")) {
            int ms = intent.getIntExtra("max_steps", 30);
            ed.putInt("max_steps", Math.max(1, Math.min(100, ms)));
            any = true;
        }
        if (intent.hasExtra("auto_confirm")) {
            ed.putBoolean("auto_confirm", intent.getBooleanExtra("auto_confirm", false));
            any = true;
        }
        if (any) {
            ed.apply();
            loadPrefs();
        }
        if (intent.hasExtra("task")) {
            String task = intent.getStringExtra("task");
            if (task != null) etTask.setText(task);
            boolean autoStart = intent.getBooleanExtra("auto_start", true);
            if (autoStart && task != null && !task.trim().isEmpty()) {
                etTask.postDelayed(this::startTask, 400);
            }
        }
        intent.removeExtra("task");
        intent.removeExtra("api_key");
    }

    // ------------------------------------------------------------------ 权限状态
    private boolean accessibilityEnabledInSettings() {
        try {
            String enabled = Settings.Secure.getString(getContentResolver(), Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES);
            if (enabled == null) return false;
            String me = getPackageName() + "/" + AgentAccessibilityService.class.getName();
            String meShort = getPackageName() + "/." + AgentAccessibilityService.class.getSimpleName();
            return enabled.contains(me) || enabled.contains(meShort);
        } catch (Exception e) {
            return false;
        }
    }

    private void refreshStatus() {
        boolean connected = AgentAccessibilityService.isConnected();
        boolean inSettings = accessibilityEnabledInSettings();
        if (connected) {
            tvAccessibilityStatus.setText("无障碍服务：✅ 已开启并连接");
            tvAccessibilityStatus.setTextColor(Color.parseColor("#15803D"));
        } else if (inSettings) {
            tvAccessibilityStatus.setText("无障碍服务：⚠️ 已勾选但未连接，试着关掉再打开一次");
            tvAccessibilityStatus.setTextColor(Color.parseColor("#B45309"));
        } else {
            tvAccessibilityStatus.setText("无障碍服务：❌ 未开启（必须）");
            tvAccessibilityStatus.setTextColor(Color.parseColor("#B91C1C"));
        }
        tvService.setText(connected ? "无障碍服务：已连接，可以开始执行任务" : "无障碍服务：未连接 —— 请先完成 ① 里的「无障碍服务」");

        boolean overlay = Settings.canDrawOverlays(this);
        tvOverlayStatus.setText(overlay ? "悬浮窗（确认弹窗）：✅ 已授权" : "悬浮窗（确认弹窗）：❌ 未授权");
        tvOverlayStatus.setTextColor(Color.parseColor(overlay ? "#15803D" : "#B45309"));

        NotificationManager nm = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
        boolean notif = nm != null && nm.areNotificationsEnabled();
        tvNotificationStatus.setText(notif ? "通知与后台保活：✅ 通知已开" : "通知与后台保活：⚠️ 通知未开（可选）");
        tvNotificationStatus.setTextColor(Color.parseColor(notif ? "#15803D" : "#B45309"));
    }

    private void requestNotificationAndBattery() {
        if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, 1001);
        }
        try {
            Intent i = new Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS);
            i.setData(Uri.parse("package:" + getPackageName()));
            startActivity(i);
        } catch (Exception e) {
            try {
                startActivity(new Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS));
            } catch (Exception ignored) {
            }
        }
    }

    // ------------------------------------------------------------------ 测试连接
    private void pingModel() {
        if (pingBusy) return;
        saveFields();
        String key = etApiKey.getText().toString().trim();
        if (key.isEmpty()) {
            tvPing.setText("❌ 先填 API Key");
            return;
        }
        pingBusy = true;
        tvPing.setText("正在测试连接…");
        final String base = etBaseUrl.getText().toString().trim();
        final String model = etModel.getText().toString().trim();
        new Thread(() -> {
            String result;
            try {
                long t0 = System.currentTimeMillis();
                LlmClient client = new LlmClient(key, base, model);
                String reply = client.ping();
                result = "✅ 连通：" + client.getModel() + " 回复「" + (reply.length() > 30 ? reply.substring(0, 30) : reply)
                        + "」，耗时 " + String.format("%.1f", (System.currentTimeMillis() - t0) / 1000.0) + "s";
            } catch (Exception e) {
                result = "❌ 连接失败：" + (e.getMessage() == null ? e.toString() : e.getMessage());
            }
            final String r = result;
            main.post(() -> {
                pingBusy = false;
                tvPing.setText(r);
            });
        }).start();
    }

    // ------------------------------------------------------------------ 开始 / 停止
    private void startTask() {
        saveFields();
        if (AgentController.INSTANCE.isRunning()) {
            toast("已有任务在运行");
            return;
        }
        String task = etTask.getText().toString().trim();
        if (task.isEmpty()) {
            toast("先写一句要手机做什么吧～");
            return;
        }
        if (etApiKey.getText().toString().trim().isEmpty()) {
            toast("先填 API Key（② 大模型配置）");
            return;
        }
        if (!AgentAccessibilityService.isConnected()) {
            toast("无障碍服务未连接：先到 ① 点「去开启」，在列表里打开「荧荧手机助手」");
            return;
        }
        updateButtons(true);
        tvState.setText("状态：正在启动…");
        AgentService.start(this, task);
        // 把 App 退到后台，让它去操作别的界面
        moveTaskToBack(true);
    }

    private void updateButtons(boolean running) {
        btnStart.setEnabled(!running);
        btnStart.setAlpha(running ? 0.5f : 1f);
        btnStop.setEnabled(running);
    }

    private void toast(String s) {
        Toast.makeText(this, s, Toast.LENGTH_SHORT).show();
    }

    // ------------------------------------------------------------------ AgentController.Listener
    @Override
    public void onLog(String kind, String text) {
        runOnUiThread(() -> {
            String prefix = "";
            int color = Color.parseColor("#D1D5DB");
            switch (kind) {
                case "assistant":
                    prefix = "💭 ";
                    color = Color.parseColor("#60A5FA");
                    break;
                case "action":
                    prefix = "▶ ";
                    color = Color.parseColor("#4ADE80");
                    break;
                case "blocked":
                    prefix = "⛔ ";
                    color = Color.parseColor("#F87171");
                    break;
                case "confirm":
                    prefix = "⚠️ ";
                    color = Color.parseColor("#FBBF24");
                    break;
                case "warn":
                    prefix = "⚠️ ";
                    color = Color.parseColor("#FBBF24");
                    break;
                case "error":
                    prefix = "❌ ";
                    color = Color.parseColor("#F87171");
                    break;
                case "done":
                    prefix = "";
                    color = Color.parseColor("#4ADE80");
                    break;
                case "fail":
                    prefix = "";
                    color = Color.parseColor("#F87171");
                    break;
                case "observe":
                case "service":
                case "replay":
                    prefix = "";
                    color = Color.parseColor("#9CA3AF");
                    break;
                default:
                    break;
            }
            android.text.SpannableString sp = new android.text.SpannableString(prefix + text + "\n");
            sp.setSpan(new android.text.style.ForegroundColorSpan(color), 0, sp.length(), 0);
            tvLog.append(sp);
            svLog.post(() -> svLog.fullScroll(View.FOCUS_DOWN));
        });
    }

    @Override
    public void onState(boolean running, int step, int maxSteps, String task) {
        runOnUiThread(() -> {
            updateButtons(running);
            if (running) {
                String t = task == null ? "" : task;
                if (t.length() > 24) t = t.substring(0, 24) + "…";
                tvState.setText("状态：运行中 · 第 " + Math.max(step, 1) + "/" + maxSteps + " 步 · " + t);
            }
        });
    }

    @Override
    public void onFinished(boolean success, String summary, int steps, long totalTokens) {
        runOnUiThread(() -> {
            updateButtons(false);
            tvState.setText((success ? "✅ 完成（" + steps + " 步）：" : "❌ 未完成（" + steps + " 步）：") + summary);
        });
    }
}
