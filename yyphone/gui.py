"""图形界面（tkinter）：输入任务 → 实时看手机画面和荧荧的每一步动作。"""

from __future__ import annotations

import base64
import queue
import threading
import time
from typing import Optional

from .adb import ADBDevice, list_devices
from .agent import AgentEvent, PhoneAgent, RunResult
from .errors import PhoneAssistantError
from .provider import ChatClient, load_dotenv, resolve_config
from .safety import SafetyPolicy

BG = "#0f141a"
PANEL = "#161d26"
FG = "#e6edf3"
DIM = "#7d8b99"
ACCENT = "#58a6ff"
GREEN = "#3fb950"
RED = "#f85149"
YELLOW = "#d29922"
PURPLE = "#bc8cff"


class AssistantApp:
    def __init__(self, root, *, serial=None, api_key=None, base_url=None, model=None, env_file=None,
                 auto_confirm=False, dry_run=False, max_steps=30):
        import tkinter as tk
        from tkinter import ttk

        self.tk = tk
        self.root = root
        self.serial_opt = serial
        self.api_key = api_key
        self.base_url = base_url
        self.model = model
        self.env_file = env_file
        self.max_steps = max_steps

        self.q: "queue.Queue[dict]" = queue.Queue()
        self.agent: Optional[PhoneAgent] = None
        self.worker: Optional[threading.Thread] = None
        self._img = None

        root.title("荧荧手机助手 · YingYing Phone Assistant")
        root.geometry("1180x780")
        root.minsize(900, 620)
        root.configure(bg=BG)

        # ---------------- 顶部：设备 + 模型
        top = tk.Frame(root, bg=BG)
        top.pack(fill="x", padx=12, pady=(10, 4))
        tk.Label(top, text="📱 荧荧手机助手", bg=BG, fg=FG, font=("Microsoft YaHei UI", 14, "bold")).pack(side="left")
        self.model_label = tk.Label(top, text="", bg=BG, fg=DIM, font=("Microsoft YaHei UI", 9))
        self.model_label.pack(side="right")

        devbar = tk.Frame(root, bg=BG)
        devbar.pack(fill="x", padx=12, pady=2)
        tk.Label(devbar, text="设备:", bg=BG, fg=DIM, font=("Microsoft YaHei UI", 9)).pack(side="left")
        self.device_var = tk.StringVar(value="自动（真机优先）")
        self.device_box = ttk.Combobox(devbar, textvariable=self.device_var, width=30, state="readonly")
        self.device_box.pack(side="left", padx=6)
        self.device_box["values"] = ["自动（真机优先）"]
        self.refresh_btn = tk.Button(devbar, text="🔄 刷新设备", command=self.refresh_devices,
                                     bg=PANEL, fg=FG, activebackground="#22303f", activeforeground=FG,
                                     relief="flat", padx=10, cursor="hand2")
        self.refresh_btn.pack(side="left", padx=4)
        self.device_status = tk.Label(devbar, text="", bg=BG, fg=DIM, font=("Microsoft YaHei UI", 9))
        self.device_status.pack(side="left", padx=8)

        # ---------------- 任务输入
        bar = tk.Frame(root, bg=BG)
        bar.pack(fill="x", padx=12, pady=6)
        self.task_entry = tk.Entry(bar, bg=PANEL, fg=FG, insertbackground=FG, relief="flat",
                                   font=("Microsoft YaHei UI", 11))
        self.task_entry.pack(side="left", fill="x", expand=True, ipady=7, padx=(0, 6))
        self.task_entry.insert(0, "例如：打开设置，找到电池，告诉我电量还有多少")
        self.task_entry.bind("<FocusIn>", self._clear_placeholder)
        self.task_entry.bind("<Return>", lambda e: self.start_task())
        self.start_btn = tk.Button(bar, text="▶ 开始", command=self.start_task,
                                   bg=ACCENT, fg="#0b1016", activebackground="#79b8ff", relief="flat",
                                   font=("Microsoft YaHei UI", 10, "bold"), padx=16, cursor="hand2")
        self.start_btn.pack(side="left", padx=2)
        self.stop_btn = tk.Button(bar, text="■ 停止", command=self.stop_task,
                                  bg=PANEL, fg=RED, activebackground="#22303f", relief="flat",
                                  font=("Microsoft YaHei UI", 10), padx=12, cursor="hand2", state="disabled")
        self.stop_btn.pack(side="left", padx=2)

        opts = tk.Frame(root, bg=BG)
        opts.pack(fill="x", padx=12, pady=(0, 6))
        self.auto_var = tk.BooleanVar(value=auto_confirm)
        self.dry_var = tk.BooleanVar(value=dry_run)
        tk.Checkbutton(opts, text="自动确认敏感操作（--yes）", variable=self.auto_var, bg=BG, fg=DIM,
                       selectcolor=PANEL, activebackground=BG, activeforeground=FG,
                       font=("Microsoft YaHei UI", 9)).pack(side="left")
        tk.Checkbutton(opts, text="演练模式（只规划不执行）", variable=self.dry_var, bg=BG, fg=DIM,
                       selectcolor=PANEL, activebackground=BG, activeforeground=FG,
                       font=("Microsoft YaHei UI", 9)).pack(side="left", padx=12)
        self.status_label = tk.Label(opts, text="就绪", bg=BG, fg=DIM, font=("Microsoft YaHei UI", 9))
        self.status_label.pack(side="right")

        # ---------------- 主体：左 手机画面 / 右 日志
        main = tk.Frame(root, bg=BG)
        main.pack(fill="both", expand=True, padx=12, pady=(0, 8))

        left = tk.Frame(main, bg=PANEL, width=330)
        left.pack(side="left", fill="y")
        left.pack_propagate(False)
        tk.Label(left, text="📷 手机实时画面", bg=PANEL, fg=DIM, font=("Microsoft YaHei UI", 9)).pack(pady=4)
        self.canvas = tk.Canvas(left, bg="#05080b", highlightthickness=0, width=310, height=640)
        self.canvas.pack(fill="both", expand=True, padx=8, pady=(0, 8))

        right = tk.Frame(main, bg=PANEL)
        right.pack(side="left", fill="both", expand=True, padx=(10, 0))
        self.log = tk.Text(right, bg="#0b1015", fg=FG, relief="flat", wrap="word",
                           font=("Microsoft YaHei UI", 10), insertbackground=FG, padx=10, pady=8, state="disabled")
        scroll = tk.Scrollbar(right, command=self.log.yview)
        self.log.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.log.pack(fill="both", expand=True)
        self.log.tag_configure("dim", foreground=DIM)
        self.log.tag_configure("accent", foreground=ACCENT)
        self.log.tag_configure("green", foreground=GREEN)
        self.log.tag_configure("red", foreground=RED)
        self.log.tag_configure("yellow", foreground=YELLOW)
        self.log.tag_configure("purple", foreground=PURPLE)
        self.log.tag_configure("bold", font=("Microsoft YaHei UI", 10, "bold"))
        self.log.tag_configure("task", foreground=FG, font=("Microsoft YaHei UI", 11, "bold"))

        self._update_model_label()
        self.refresh_devices()
        root.after(100, self._poll_queue)

    # ------------------------------------------------------------------ 顶部信息
    def _clear_placeholder(self, _event=None):
        if self.task_entry.get().startswith("例如："):
            self.task_entry.delete(0, "end")

    def _update_model_label(self):
        load_dotenv(self.env_file)
        cfg = resolve_config(api_key=self.api_key, base_url=self.base_url, model=self.model)
        self.cfg = cfg
        if cfg.api_key:
            self.model_label.config(text="模型 %s @ %s" % (cfg.model, cfg.base_url), fg=DIM)
        else:
            self.model_label.config(text="⚠️ 未设置 API Key（写进 .env 的 YYPHONE_API_KEY）", fg=YELLOW)

    def refresh_devices(self):
        self.device_status.config(text="正在查找设备…")
        threading.Thread(target=self._refresh_worker, daemon=True).start()

    def _refresh_worker(self):
        try:
            devs = list_devices()
        except PhoneAssistantError as exc:
            self.q.put({"type": "devices", "values": ["自动（真机优先）"], "status": "❌ " + str(exc)[:60]})
            return
        values = ["自动（真机优先）"]
        for d in devs:
            values.append("%s [%s]" % (d["serial"], d["state"]))
        if devs:
            ok = [d for d in devs if d["state"] == "device"]
            status = "🟢 已连接 %s" % ok[0]["serial"] if ok else "🟡 设备未授权/离线"
        else:
            status = "⚪ 未检测到设备"
        self.q.put({"type": "devices", "values": values, "status": status, "serial": self.serial_opt})

    # ------------------------------------------------------------------ 日志
    def _log(self, text: str, tag: str = ""):
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n", (tag,) if tag else ())
        self.log.see("end")
        self.log.configure(state="disabled")

    # ------------------------------------------------------------------ 开始 / 停止
    def start_task(self):
        if self.worker and self.worker.is_alive():
            return
        task = self.task_entry.get().strip()
        if not task or task.startswith("例如："):
            self._log("先写一句要手机做什么吧～", "yellow")
            return
        load_dotenv(self.env_file)
        cfg = resolve_config(api_key=self.api_key, base_url=self.base_url, model=self.model)
        if not cfg.api_key:
            self._log("❌ 没有 API Key：请在项目目录的 .env 里设置 YYPHONE_API_KEY（参考 .env.example）", "red")
            return
        serial = None
        sel = self.device_var.get()
        if sel and not sel.startswith("自动"):
            serial = sel.split(" [")[0].strip()
        elif self.serial_opt:
            serial = self.serial_opt
        auto, dry, max_steps = self.auto_var.get(), self.dry_var.get(), self.max_steps

        self._log("", None)
        self._log("─" * 46, "dim")
        self.start_btn.config(state="disabled")
        self.stop_btn.config(state="normal")
        self.status_label.config(text="运行中…", fg=ACCENT)

        def worker():
            try:
                device = ADBDevice(serial=serial)
                client = ChatClient(cfg.api_key, cfg.base_url, cfg.model)
                agent = PhoneAgent(
                    device,
                    client,
                    policy=SafetyPolicy(),
                    max_steps=max_steps,
                    dry_run=dry,
                    auto_confirm=auto,
                    confirm=self._confirm_threadsafe,
                    on_event=lambda ev: self.q.put({"type": "event", "ev": ev}),
                )
                self.agent = agent
                res = agent.run(task)
                self.q.put({"type": "done", "res": res})
            except Exception as exc:  # noqa: BLE001
                self.q.put({"type": "error", "text": str(exc)})
            finally:
                self.agent = None

        self.worker = threading.Thread(target=worker, daemon=True)
        self.worker.start()

    def stop_task(self):
        if self.agent is not None:
            self.agent.cancel()
            self.stop_btn.config(state="disabled")
            self.status_label.config(text="正在停止…", fg=YELLOW)

    def _confirm_threadsafe(self, desc: str, reason: str) -> bool:
        item = {"type": "confirm", "desc": desc, "reason": reason, "event": threading.Event(), "answer": False}
        self.q.put(item)
        item["event"].wait(timeout=600)
        return bool(item["answer"])

    # ------------------------------------------------------------------ 队列轮询（主线程）
    def _poll_queue(self):
        from tkinter import messagebox

        try:
            while True:
                item = self.q.get_nowait()
                t = item.get("type")
                if t == "event":
                    self._on_event(item["ev"])
                elif t == "confirm":
                    ok = messagebox.askyesno(
                        "需要确认",
                        "%s\n\n原因：%s\n\n允许荧荧执行吗？" % (item["desc"], item["reason"]),
                        parent=self.root,
                    )
                    item["answer"] = ok
                    item["event"].set()
                elif t == "done":
                    self._on_done(item["res"])
                elif t == "error":
                    self._log("❌ " + item["text"], "red")
                    self._finish_run("出错")
                elif t == "devices":
                    cur = self.device_var.get()
                    self.device_box["values"] = item["values"]
                    if cur not in item["values"]:
                        self.device_var.set(item["values"][0])
                    self.device_status.config(text=item.get("status", ""))
        except queue.Empty:
            pass
        self.root.after(100, self._poll_queue)

    def _on_event(self, ev: AgentEvent):
        kind, text = ev.kind, ev.text
        if kind == "start":
            self._log("🎯 " + text, "task")
        elif kind == "observe":
            self._log("── " + text + " ──", "dim")
            png = ev.data.get("png")
            if png:
                self.show_png(png)
        elif kind == "assistant":
            self._log("💭 " + text, "accent")
        elif kind == "reasoning":
            self._log("🧠 " + text, "dim")
        elif kind == "action":
            tag = "purple" if text.startswith("done(") else "green"
            self._log("▶ " + text, tag)
        elif kind == "blocked":
            self._log("⛔ " + text, "red")
        elif kind == "warn":
            self._log("⚠️ " + text, "yellow")
        elif kind == "error":
            self._log("❌ " + text, "red")
        elif kind == "cancelled":
            self._log("🛑 " + text, "yellow")

    def _on_done(self, res: RunResult):
        icon = "✅ 完成" if res.success else "❌ 未完成"
        tag = "green" if res.success else "red"
        self._log("%s（%d 步，%.1f 秒）: %s" % (icon, res.steps, 0.0, res.summary), tag)
        u = res.usage or {}
        if u.get("total_tokens"):
            self._log("   tokens: 输入 %d / 输出 %d" % (u.get("prompt_tokens", 0), u.get("completion_tokens", 0)), "dim")
        self._finish_run("完成" if res.success else "未完成")

    def _finish_run(self, status: str):
        self.start_btn.config(state="normal")
        self.stop_btn.config(state="disabled")
        self.status_label.config(text=status, fg=DIM)

    # ------------------------------------------------------------------ 手机画面
    def show_png(self, png: bytes):
        try:
            b64 = base64.b64encode(png).decode("ascii")
            img = self.tk.PhotoImage(data=b64)
        except Exception:
            return
        cw = self.canvas.winfo_width() or 310
        ch = self.canvas.winfo_height() or 640
        iw, ih = img.width(), img.height()
        if iw > 0 and ih > 0:
            scale = min(cw / float(iw), ch / float(ih))
            if scale < 1.0:
                factor = max(1, int(round(1.0 / scale)))
                img = img.subsample(factor, factor)
        self._img = img  # 防止被垃圾回收
        self.canvas.delete("all")
        self.canvas.create_image(cw // 2, ch // 2, anchor="center", image=img)


def main(*, serial=None, api_key=None, base_url=None, model=None, env_file=None,
         auto_confirm=False, dry_run=False, max_steps=30) -> int:
    import tkinter as tk

    try:
        root = tk.Tk()
    except Exception as exc:  # 没有图形环境 / 没装 tkinter
        print("❌ 无法打开图形界面（%s）。你的 Python 可能缺少 tkinter，或者当前没有桌面环境；可以改用 `yyphone run \"任务\"`。" % exc)
        return 1
    AssistantApp(
        root,
        serial=serial,
        api_key=api_key,
        base_url=base_url,
        model=model,
        env_file=env_file,
        auto_confirm=auto_confirm,
        dry_run=dry_run,
        max_steps=max_steps,
    )
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
