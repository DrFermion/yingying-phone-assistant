package com.yingying.phoneassistant;

import android.accessibilityservice.AccessibilityService;
import android.accessibilityservice.GestureDescription;
import android.content.Context;
import android.graphics.Bitmap;
import android.graphics.Path;
import android.graphics.Rect;
import android.hardware.HardwareBuffer;
import android.os.Build;
import android.util.DisplayMetrics;
import android.view.Display;
import android.view.WindowManager;
import android.view.accessibility.AccessibilityEvent;
import android.view.accessibility.AccessibilityNodeInfo;

import java.io.ByteArrayOutputStream;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;

/**
 * 高权限核心：无障碍服务。
 *  - 读界面节点树（getRootInActiveWindow）
 *  - 截屏（takeScreenshot，Android 11+ 无需 MediaProjection 弹窗）
 *  - 手势（dispatchGesture：点击/滑动）
 *  - 全局按键（performGlobalAction：主页/返回/最近任务）
 * 由用户在「设置 → 无障碍」里手动开启后系统绑定；本应用不会主动开启。
 */
public class AgentAccessibilityService extends AccessibilityService {

    private static volatile AgentAccessibilityService sInstance;
    private final ExecutorService captureExecutor = Executors.newSingleThreadExecutor();

    @Override
    protected void onServiceConnected() {
        super.onServiceConnected();
        sInstance = this;
        AgentController.INSTANCE.onAccessibilityConnected();
    }

    @Override
    public void onAccessibilityEvent(AccessibilityEvent event) {
        // 不需要监听具体事件：每步直接查询 getRootInActiveWindow()
    }

    @Override
    public void onInterrupt() {
    }

    @Override
    public boolean onUnbind(android.content.Intent intent) {
        if (sInstance == this) sInstance = null;
        AgentController.INSTANCE.onAccessibilityDisconnected();
        return super.onUnbind(intent);
    }

    public static AgentAccessibilityService get() {
        return sInstance;
    }

    public static boolean isConnected() {
        return sInstance != null;
    }

    public AccessibilityNodeInfo root() {
        try {
            return getRootInActiveWindow();
        } catch (Exception e) {
            return null;
        }
    }

    public int[] screenSize() {
        try {
            WindowManager wm = (WindowManager) getSystemService(Context.WINDOW_SERVICE);
            if (wm != null) {
                Rect b = wm.getCurrentWindowMetrics().getBounds();
                if (b.width() > 0 && b.height() > 0) return new int[]{b.width(), b.height()};
            }
        } catch (Exception ignored) {
        }
        DisplayMetrics dm = getResources().getDisplayMetrics();
        return new int[]{dm.widthPixels, dm.heightPixels};
    }

    // ------------------------------------------------------------------ 手势
    public boolean dispatchTap(float x, float y, long durationMs) {
        return dispatchStroke(x, y, x, y, durationMs);
    }

    public boolean dispatchSwipe(float x1, float y1, float x2, float y2, long durationMs) {
        return dispatchStroke(x1, y1, x2, y2, durationMs);
    }

    private boolean dispatchStroke(float x1, float y1, float x2, float y2, long durationMs) {
        Path path = new Path();
        path.moveTo(Math.max(0f, x1), Math.max(0f, y1));
        // 单点点击也必须给 Path 一段极短的线，否则 StrokeDescription 会把它当空路径拒绝
        if (x1 == x2 && y1 == y2) path.lineTo(Math.max(0f, x1) + 0.01f, Math.max(0f, y1) + 0.01f);
        else path.lineTo(Math.max(0f, x2), Math.max(0f, y2));
        GestureDescription.Builder builder = new GestureDescription.Builder();
        builder.addStroke(new GestureDescription.StrokeDescription(path, 0, Math.max(20, durationMs)));
        final CountDownLatch latch = new CountDownLatch(1);
        final boolean[] ok = new boolean[]{false};
        boolean accepted;
        try {
            accepted = dispatchGesture(builder.build(), new GestureResultCallback() {
                @Override
                public void onCompleted(GestureDescription gestureDescription) {
                    ok[0] = true;
                    latch.countDown();
                }

                @Override
                public void onCancelled(GestureDescription gestureDescription) {
                    ok[0] = false;
                    latch.countDown();
                }
            }, null);
        } catch (Exception e) {
            return false;
        }
        if (!accepted) return false;
        try {
            latch.await(10, TimeUnit.SECONDS);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
        return ok[0];
    }

    // ------------------------------------------------------------------ 截屏
    public byte[] captureScreenshotJpeg(int quality) throws Exception {
        if (Build.VERSION.SDK_INT < 30) throw new IllegalStateException("Android 11 以下不支持无障碍服务内截屏");
        final CompletableFuture<Bitmap> future = new CompletableFuture<>();
        try {
            takeScreenshot(Display.DEFAULT_DISPLAY, captureExecutor, new TakeScreenshotCallback() {
                @Override
                public void onSuccess(ScreenshotResult result) {
                    HardwareBuffer hb = null;
                    Bitmap sw = null;
                    try {
                        hb = result.getHardwareBuffer();
                        Bitmap hw = Bitmap.wrapHardwareBuffer(hb, result.getColorSpace());
                        if (hw != null) {
                            sw = hw.copy(Bitmap.Config.ARGB_8888, false);
                            hw.recycle();
                        }
                    } catch (Exception e) {
                        future.completeExceptionally(e);
                    } finally {
                        if (hb != null) {
                            try {
                                hb.close();
                            } catch (Exception ignored) {
                            }
                        }
                    }
                    if (sw != null) future.complete(sw);
                    else if (!future.isDone()) future.completeExceptionally(new RuntimeException("截图结果无法转换成 Bitmap"));
                }

                @Override
                public void onFailure(int errorCode) {
                    future.completeExceptionally(new RuntimeException("takeScreenshot 失败，错误码 " + errorCode));
                }
            });
        } catch (Exception e) {
            throw new Exception("takeScreenshot 调用失败：" + e.getMessage(), e);
        }
        Bitmap bmp = future.get(20, TimeUnit.SECONDS);
        try {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            bmp.compress(Bitmap.CompressFormat.JPEG, Math.max(40, Math.min(95, quality)), out);
            return out.toByteArray();
        } finally {
            bmp.recycle();
        }
    }
}
