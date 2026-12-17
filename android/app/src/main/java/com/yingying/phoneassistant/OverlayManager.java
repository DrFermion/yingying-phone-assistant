package com.yingying.phoneassistant;

import android.content.Context;
import android.content.Intent;
import android.graphics.PixelFormat;
import android.os.Handler;
import android.os.Looper;
import android.provider.Settings;
import android.view.Gravity;
import android.view.LayoutInflater;
import android.view.MotionEvent;
import android.view.View;
import android.view.WindowManager;
import android.widget.TextView;

import java.util.concurrent.CompletableFuture;
import java.util.concurrent.TimeUnit;

/**
 * 悬浮层：
 *  - 运行时的「荧」悬浮球（可拖动，点一下打开 App；显示当前第几步）
 *  - 敏感操作的确认卡片（允许 / 拒绝），阻塞 Agent 线程直到用户选择或超时
 * 两者都需要 SYSTEM_ALERT_WINDOW（悬浮窗）权限。
 */
public class OverlayManager {

    public static final OverlayManager INSTANCE = new OverlayManager();

    private final Handler main = new Handler(Looper.getMainLooper());
    private WindowManager wm;
    private View bubbleView;
    private TextView bubbleText;
    private WindowManager.LayoutParams bubbleParams;
    private View confirmView;
    private volatile CompletableFuture<Boolean> confirmFuture;

    private WindowManager wm(Context ctx) {
        if (wm == null) wm = (WindowManager) ctx.getApplicationContext().getSystemService(Context.WINDOW_SERVICE);
        return wm;
    }

    // ------------------------------------------------------------------ 悬浮球
    public void showBubble(Context ctx, String text) {
        final Context app = ctx.getApplicationContext();
        main.post(() -> {
            if (bubbleView != null) {
                setBubbleTextInternal(text);
                return;
            }
            if (!Settings.canDrawOverlays(app)) return;
            try {
                View v = LayoutInflater.from(app).inflate(R.layout.overlay_bubble, null);
                WindowManager.LayoutParams p = new WindowManager.LayoutParams(
                        WindowManager.LayoutParams.WRAP_CONTENT, WindowManager.LayoutParams.WRAP_CONTENT,
                        WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
                        WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE, PixelFormat.TRANSLUCENT);
                p.gravity = Gravity.TOP | Gravity.START;
                p.x = 12;
                p.y = 420;
                bubbleText = v.findViewById(R.id.tv_bubble);
                setBubbleTextInternal(text);
                final int[] start = new int[2];
                final float[] down = new float[2];
                final boolean[] moved = new boolean[]{false};
                v.setOnTouchListener(new View.OnTouchListener() {
                    @Override
                    public boolean onTouch(View view, MotionEvent ev) {
                        switch (ev.getActionMasked()) {
                            case MotionEvent.ACTION_DOWN:
                                start[0] = p.x;
                                start[1] = p.y;
                                down[0] = ev.getRawX();
                                down[1] = ev.getRawY();
                                moved[0] = false;
                                return true;
                            case MotionEvent.ACTION_MOVE:
                                float dx = ev.getRawX() - down[0];
                                float dy = ev.getRawY() - down[1];
                                if (Math.abs(dx) > 6 || Math.abs(dy) > 6) moved[0] = true;
                                p.x = start[0] + (int) dx;
                                p.y = start[1] + (int) dy;
                                try {
                                    wm(app).updateViewLayout(view, p);
                                } catch (Exception ignored) {
                                }
                                return true;
                            case MotionEvent.ACTION_UP:
                                if (!moved[0]) {
                                    Intent i = new Intent(app, MainActivity.class);
                                    i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_REORDER_TO_FRONT | Intent.FLAG_ACTIVITY_SINGLE_TOP);
                                    try {
                                        app.startActivity(i);
                                    } catch (Exception ignored) {
                                    }
                                }
                                return true;
                            default:
                                return false;
                        }
                    }
                });
                bubbleParams = p;
                bubbleView = v;
                wm(app).addView(v, p);
            } catch (Exception ignored) {
            }
        });
    }

    public void setBubbleText(String text) {
        main.post(() -> setBubbleTextInternal(text));
    }

    private void setBubbleTextInternal(String text) {
        if (bubbleText != null) bubbleText.setText(text);
    }

    public void hideBubble() {
        main.post(() -> {
            if (bubbleView != null) {
                try {
                    wm.removeView(bubbleView);
                } catch (Exception ignored) {
                }
            }
            bubbleView = null;
            bubbleText = null;
        });
    }

    // ------------------------------------------------------------------ 确认弹窗
    public boolean requestConfirm(Context ctx, String desc, String reason, long timeoutMs) {
        final Context app = ctx.getApplicationContext();
        if (!Settings.canDrawOverlays(app)) return false;
        final CompletableFuture<Boolean> f = new CompletableFuture<>();
        confirmFuture = f;
        main.post(() -> showConfirm(app, desc, reason, f));
        try {
            Boolean r = f.get(timeoutMs, TimeUnit.MILLISECONDS);
            return r != null && r;
        } catch (Exception e) {
            return false;
        } finally {
            main.post(this::hideConfirm);
        }
    }

    private void showConfirm(Context app, String desc, String reason, CompletableFuture<Boolean> f) {
        hideConfirm();
        try {
            View v = LayoutInflater.from(app).inflate(R.layout.overlay_confirm, null);
            TextView d = v.findViewById(R.id.tv_confirm_desc);
            TextView r = v.findViewById(R.id.tv_confirm_reason);
            d.setText(desc);
            r.setText("原因：" + reason);
            v.findViewById(R.id.btn_confirm_allow).setOnClickListener(x -> f.complete(true));
            v.findViewById(R.id.btn_confirm_deny).setOnClickListener(x -> f.complete(false));
            WindowManager.LayoutParams p = new WindowManager.LayoutParams(
                    WindowManager.LayoutParams.MATCH_PARENT, WindowManager.LayoutParams.WRAP_CONTENT,
                    WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
                    WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE | WindowManager.LayoutParams.FLAG_DIM_BEHIND,
                    PixelFormat.TRANSLUCENT);
            p.gravity = Gravity.CENTER;
            p.dimAmount = 0.45f;
            wm(app).addView(v, p);
            confirmView = v;
        } catch (Exception e) {
            f.complete(false);
        }
    }

    private void hideConfirm() {
        if (confirmView != null) {
            try {
                wm.removeView(confirmView);
            } catch (Exception ignored) {
            }
            confirmView = null;
        }
    }

    public boolean isConfirmShowing() {
        return confirmView != null;
    }
}
