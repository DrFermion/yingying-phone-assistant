package com.yingying.phoneassistant;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.graphics.drawable.Icon;
import android.os.Build;
import android.os.IBinder;

/**
 * 执行任务时的前台服务：通知栏显示正在执行的任务 + 「停止」按钮，保证进程优先级不被系统杀掉。
 */
public class AgentService extends Service {

    public static final String CHANNEL = "agent";
    public static final int NOTIF_ID = 1001;
    public static final String ACTION_STOP = "com.yingying.phoneassistant.ACTION_STOP";
    public static final String EXTRA_TASK = "task";

    public static void start(Context ctx, String task) {
        Intent i = new Intent(ctx, AgentService.class);
        i.putExtra(EXTRA_TASK, task);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) ctx.startForegroundService(i);
        else ctx.startService(i);
    }

    public static void stop(Context ctx) {
        try {
            ctx.stopService(new Intent(ctx, AgentService.class));
        } catch (Exception ignored) {
        }
    }

    @Override
    public void onCreate() {
        super.onCreate();
        createChannel();
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent != null && ACTION_STOP.equals(intent.getAction())) {
            AgentController.INSTANCE.cancel();
            return START_NOT_STICKY;
        }
        String task = intent == null ? null : intent.getStringExtra(EXTRA_TASK);
        Notification n = buildNotification(task);
        try {
            if (Build.VERSION.SDK_INT >= 29) {
                startForeground(NOTIF_ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC);
            } else {
                startForeground(NOTIF_ID, n);
            }
        } catch (Exception e) {
            // 没有 notification 权限时前台服务可能起不来，但 Agent 线程仍会跑
        }
        if (task != null && !task.trim().isEmpty()) {
            AgentController.INSTANCE.start(getApplicationContext(), task);
        }
        return START_NOT_STICKY;
    }

    private void createChannel() {
        NotificationManager nm = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        if (nm == null) return;
        NotificationChannel ch = new NotificationChannel(CHANNEL, "荧荧手机助手", NotificationManager.IMPORTANCE_LOW);
        ch.setDescription("执行任务时的进度通知");
        nm.createNotificationChannel(ch);
    }

    private Notification buildNotification(String task) {
        Intent open = new Intent(this, MainActivity.class).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP);
        PendingIntent piOpen = PendingIntent.getActivity(this, 0, open,
                PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        Intent stopIntent = new Intent(this, AgentService.class).setAction(ACTION_STOP);
        PendingIntent piStop = PendingIntent.getService(this, 1, stopIntent,
                PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        String text = (task == null || task.isEmpty()) ? "准备中…" : (task.length() > 30 ? task.substring(0, 30) + "…" : task);
        Notification.Action stopAction = new Notification.Action.Builder(
                Icon.createWithResource(this, android.R.drawable.ic_media_pause), "停止", piStop).build();
        Notification.Builder b = new Notification.Builder(this, CHANNEL)
                .setSmallIcon(android.R.drawable.ic_menu_manage)
                .setContentTitle("荧荧正在执行任务")
                .setContentText(text)
                .setContentIntent(piOpen)
                .setOngoing(true)
                .addAction(stopAction);
        return b.build();
    }

    @Override
    public void onDestroy() {
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }
}
