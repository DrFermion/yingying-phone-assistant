"""命令行入口：`yyphone <子命令>`。"""

from __future__ import annotations

import argparse
import sys
import time
from typing import List, Optional

from . import __version__
from .adb import ADBDevice, find_adb, list_devices
from .agent import AgentEvent, PhoneAgent
from .errors import ADBError, DeviceError, PhoneAssistantError, ProviderError
from .provider import ChatClient, load_dotenv, mask_key, resolve_config
from .safety import SafetyPolicy

_COLOR = {
    "dim": "\033[2m",
    "cyan": "\033[36m",
    "green": "\033[32m",
    "yellow": "\033[33m",
    "red": "\033[31m",
    "magenta": "\033[35m",
    "bold": "\033[1m",
    "reset": "\033[0m",
}


def _color_on() -> bool:
    return sys.stdout.isatty()


def _c(text: str, color: str) -> str:
    if _color_on():
        return _COLOR.get(color, "") + text + _COLOR["reset"]
    return text


def _setup_stdout() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass


def _p(text: str = "") -> None:
    try:
        print(text)
    except UnicodeEncodeError:
        print(text.encode("ascii", "replace").decode("ascii"))
    sys.stdout.flush()


# ---------------------------------------------------------------------- 输出事件
def _make_printer(verbose: bool = False):
    step_seen = {"n": 0}

    def on_event(ev: AgentEvent) -> None:
        kind, text = ev.kind, ev.text
        if kind == "start":
            _p(_c("🎯 任务: ", "bold") + text)
        elif kind == "observe":
            step_seen["n"] = ev.data.get("step", step_seen["n"])
            _p(_c("── %s ──" % text, "dim"))
        elif kind == "assistant":
            _p(_c("💭 ", "cyan") + text)
        elif kind == "reasoning":
            if verbose:
                _p(_c("🧠 " + text, "dim"))
        elif kind == "action":
            if text.startswith("done("):
                _p(_c("🏁 " + text, "magenta"))
            else:
                _p(_c("▶ ", "green") + text)
        elif kind == "confirm":
            _p(_c("⚠️ 确认: ", "yellow") + text)
        elif kind == "blocked":
            _p(_c("⛔ 拦截: ", "red") + text)
        elif kind == "warn":
            _p(_c("⚠️ ", "yellow") + text)
        elif kind == "error":
            _p(_c("❌ ", "red") + text)
        elif kind == "cancelled":
            _p(_c("🛑 " + text, "yellow"))

    return on_event


def _ask_yes_no(prompt: str) -> bool:
    try:
        ans = input(prompt + " [y/N] ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        _p("")
        return False
    return ans in ("y", "yes", "是", "好", "可以", "嗯")


def _usage_line(usage: dict) -> str:
    if not usage or not usage.get("total_tokens"):
        return ""
    return "tokens: 输入 %d / 输出 %d / 合计 %d" % (
        usage.get("prompt_tokens", 0),
        usage.get("completion_tokens", 0),
        usage.get("total_tokens", 0),
    )


# ---------------------------------------------------------------------- 子命令：devices / doctor
def cmd_devices(args) -> int:
    try:
        adb = find_adb()
    except ADBError as exc:
        _p("❌ " + str(exc))
        return 1
    _p("adb: %s" % adb)
    devs = list_devices(adb)
    if not devs:
        _p("没有检测到设备。请插好数据线并开启「USB 调试」。")
        return 1
    for d in devs:
        icon = "🟢" if d["state"] == "device" else "🟡"
        extra = " ".join("%s=%s" % (k, v) for k, v in d.items() if k not in ("serial", "state"))
        _p("%s %s  [%s]  %s" % (icon, d["serial"], d["state"], extra))
    return 0


def cmd_doctor(args) -> int:
    all_ok = True
    _p(_c("🩺 荧荧手机助手 · 体检", "bold"))
    _p("")

    # 1) adb
    adb_path = ""
    try:
        adb_path = find_adb()
        _p("✅ adb: %s" % adb_path)
    except ADBError as exc:
        _p("❌ adb: %s" % exc)
        return 1

    # 2) 设备
    device: Optional[ADBDevice] = None
    try:
        devs = list_devices(adb_path)
        if not devs:
            _p("❌ 设备: 没有检测到 ADB 设备（检查数据线 / 手机上是否弹出并点了「允许 USB 调试」）")
            all_ok = False
        else:
            for d in devs:
                _p("   · %s  [%s]" % (d["serial"], d["state"]))
            device = ADBDevice(serial=args.serial, adb_path=adb_path)
            st = device.state()
            if st == "device":
                _p("✅ 设备 %s 已连接" % device.serial)
            else:
                _p("❌ 设备 %s 状态为 %s（unauthorized = 手机上点允许；offline = 重新插拔）" % (device.serial, st))
                all_ok = False
                device = None
    except PhoneAssistantError as exc:
        _p("❌ 设备: %s" % exc)
        all_ok = False

    # 3) 屏幕 / 截图 / 界面树
    if device is not None:
        try:
            model = device.getprop("ro.product.model") or "?"
            android = device.getprop("ro.build.version.release") or "?"
            w, h = device.window_size()
            _p("✅ 手机型号: %s（Android %s），屏幕 %dx%d" % (model, android, w, h))
        except PhoneAssistantError as exc:
            _p("❌ 读取屏幕尺寸失败: %s" % exc)
            all_ok = False
        try:
            t0 = time.time()
            png = device.screenshot_bytes()
            _p("✅ 截图正常: %.0f KB，耗时 %.2fs" % (len(png) / 1024.0, time.time() - t0))
        except PhoneAssistantError as exc:
            _p("❌ 截图失败: %s" % exc)
            all_ok = False
        t0 = time.time()
        dump = device.ui_dump()
        if dump.elements:
            _p("✅ 界面元素树正常: %d 个元素，耗时 %.2fs，当前应用 %s" % (len(dump.elements), time.time() - t0, dump.package or "?"))
        else:
            _p("⚠️ 界面元素树为空（%s）—— 仍可只看截图操作，但定位会差一些" % (dump.error or "未知"))
        if device.adb_keyboard_ime():
            _p("✅ 中文输入: 已装 ADBKeyboard")
        else:
            _p("⚠️ 中文输入: 未检测到 ADBKeyboard（只输入英文/数字的话不用管；要输中文请装 https://github.com/senzhk/ADBKeyBoard）")

    _p("")
    # 4) API 配置
    load_dotenv(args.env_file)
    cfg = resolve_config(api_key=args.api_key, base_url=args.base_url, model=args.model)
    if cfg.api_key:
        _p("✅ API Key: %s（来自 %s）" % (mask_key(cfg.api_key), cfg.key_source or "配置"))
        _p("   Base URL: %s" % cfg.base_url)
        _p("   模型: %s" % cfg.model)
        if args.ping:
            try:
                client = ChatClient(cfg.api_key, cfg.base_url, cfg.model)
                t0 = time.time()
                reply = client.ping()
                _p("✅ 模型连通: 回复「%s」，耗时 %.1fs" % (reply[:40].replace("\n", " "), time.time() - t0))
            except ProviderError as exc:
                _p("❌ 模型连通失败: %s" % exc)
                all_ok = False
    else:
        _p("❌ API Key 未设置：在 .env 里写 YYPHONE_API_KEY=...（参考 .env.example），或设环境变量 DEEPSEEK_API_KEY")
        all_ok = False

    _p("")
    _p("🎉 体检通过，可以开始用了！" if all_ok else "⚠️ 有项目需要处理，按上面的提示修一下再试。")
    return 0 if all_ok else 1


# ---------------------------------------------------------------------- 子命令：screen / 手动控制
def cmd_screen(args) -> int:
    try:
        device = ADBDevice(serial=args.serial)
    except PhoneAssistantError as exc:
        _p("❌ " + str(exc))
        return 1
    try:
        w, h = device.window_size()
        app = device.current_app()
        dump = device.ui_dump()
    except PhoneAssistantError as exc:
        _p("❌ " + str(exc))
        return 1
    _p("序列号: %s  屏幕: %dx%d" % (device.serial, w, h))
    _p("前台应用: %s (%s)" % (app.get("package") or "?", app.get("activity") or "?"))
    _p("")
    _p(dump.to_prompt_text(4000))
    if args.save:
        p = device.save_screenshot(args.save)
        _p("\n📷 截图已保存: %s" % p)
    return 0


def cmd_tap(args) -> int:
    device = ADBDevice(serial=args.serial)
    device.tap(args.x, args.y)
    _p("✅ 已点击 (%d, %d)" % (args.x, args.y))
    return 0


def cmd_swipe(args) -> int:
    device = ADBDevice(serial=args.serial)
    device.swipe(args.x1, args.y1, args.x2, args.y2, args.duration_ms)
    _p("✅ 已滑动 (%d,%d) → (%d,%d)" % (args.x1, args.y1, args.x2, args.y2))
    return 0


def cmd_key(args) -> int:
    device = ADBDevice(serial=args.serial)
    device.press_key(args.name)
    _p("✅ 已按下按键 %s" % args.name)
    return 0


# ---------------------------------------------------------------------- 子命令：run / chat
def _build_runner(args, device: ADBDevice, client: ChatClient, confirm):
    policy = SafetyPolicy(block_sensitive=not getattr(args, "allow_sensitive", False))
    return PhoneAgent(
        device,
        client,
        policy=policy,
        max_steps=args.max_steps,
        dry_run=args.dry_run,
        auto_confirm=args.yes,
        confirm=confirm,
        on_event=_make_printer(args.verbose),
        max_image_side=args.max_image_side,
        shot_dir=args.save_shots,
        verbose=args.verbose,
    )


def _confirm_fn(args):
    if args.yes:
        return None
    return lambda desc, reason: _ask_yes_no("\n⚠️ 需要你确认：%s\n   原因：%s\n   允许吗？" % (desc, reason))


def _print_result(res, t0: float) -> None:
    _p("")
    if res.success:
        _p(_c("✅ 完成（%.1f 秒，%d 步）: " % (time.time() - t0, res.steps), "green") + res.summary)
    else:
        _p(_c("❌ 未完成（%.1f 秒，%d 步，原因 %s）: " % (time.time() - t0, res.steps, res.stop_reason), "red") + res.summary)
    ul = _usage_line(res.usage)
    if ul:
        _p(_c("   " + ul, "dim"))


def cmd_run(args) -> int:
    load_dotenv(args.env_file)
    cfg = resolve_config(api_key=args.api_key, base_url=args.base_url, model=args.model)
    try:
        client = ChatClient(cfg.api_key, cfg.base_url, cfg.model)
        device = ADBDevice(serial=args.serial)
    except PhoneAssistantError as exc:
        _p("❌ " + str(exc))
        return 1
    agent = _build_runner(args, device, client, _confirm_fn(args))
    t0 = time.time()
    try:
        res = agent.run(args.task)
    except KeyboardInterrupt:
        agent.cancel()
        _p("\n🛑 已中断")
        return 130
    _print_result(res, t0)
    return 0 if res.success else 1


def cmd_chat(args) -> int:
    load_dotenv(args.env_file)
    cfg = resolve_config(api_key=args.api_key, base_url=args.base_url, model=args.model)
    try:
        client = ChatClient(cfg.api_key, cfg.base_url, cfg.model)
        device = ADBDevice(serial=args.serial)
    except PhoneAssistantError as exc:
        _p("❌ " + str(exc))
        return 1
    _p(_c("💬 对话模式：直接输入要手机做的事，回车执行；输入 q 退出。", "bold"))
    _p(_c("   模型 %s @ %s ｜ 设备 %s ｜ 安全:%s ｜ 演练:%s" % (
        cfg.model, cfg.base_url, device.serial,
        "拦截敏感应用/密码框" if not args.allow_sensitive else "已放开敏感应用",
        "开" if args.dry_run else "关")))
    while True:
        try:
            task = input("\n" + _c("🎯 要荧荧做什么> ", "cyan")).strip()
        except (EOFError, KeyboardInterrupt):
            _p("")
            break
        if not task:
            continue
        if task.lower() in ("q", "quit", "exit", "退出", "再见"):
            break
        agent = _build_runner(args, device, client, _confirm_fn(args))
        t0 = time.time()
        try:
            res = agent.run(task)
        except KeyboardInterrupt:
            agent.cancel()
            _p("\n🛑 已中断")
            continue
        _print_result(res, t0)
    _p("👋 拜拜～")
    return 0


# ---------------------------------------------------------------------- 子命令：gui
def cmd_gui(args) -> int:
    load_dotenv(args.env_file)
    from .gui import main as gui_main

    return gui_main(
        serial=args.serial,
        api_key=args.api_key,
        base_url=args.base_url,
        model=args.model,
        env_file=args.env_file,
        auto_confirm=args.yes,
        dry_run=args.dry_run,
        max_steps=args.max_steps,
    )


# ---------------------------------------------------------------------- 参数解析
def _add_common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--serial", "-s", default=None, help="指定设备序列号（默认自动选第一台，真机优先于模拟器）")
    p.add_argument("--model", default=None, help="模型名（默认 deepseek-flash 或 YYPHONE_MODEL）")
    p.add_argument("--base-url", default=None, help="OpenAI 兼容 API 的 Base URL（默认 https://api.deepseek.com）")
    p.add_argument("--api-key", default=None, help="API Key（推荐用 .env 或环境变量，而不是写在这里）")
    p.add_argument("--env-file", default=None, help="指定 .env 文件路径")
    p.add_argument("--max-steps", type=int, default=30, help="最多操作多少步（默认 30）")
    p.add_argument("--yes", "-y", action="store_true", help="所有需要确认的操作都自动同意（不推荐在陌生界面用）")
    p.add_argument("--dry-run", action="store_true", help="演练模式：只让模型看屏幕并说要做什么，不真的动手")
    p.add_argument("--verbose", "-v", action="store_true", help="显示模型的思考过程（reasoning）")
    p.add_argument("--allow-sensitive", action="store_true", help="放开对银行/支付/2FA/密码管理器应用的强制拦截（改为逐次确认）")
    p.add_argument("--max-image-side", type=int, default=0, help="把截图等比缩到最长边不超过该值再发给模型（装了 Pillow 才生效；默认 0=不缩，避免截图坐标和真实屏幕坐标不一致）")
    p.add_argument("--save-shots", default=None, help="把每一步的截图存到指定目录")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="yyphone",
        description="荧荧手机助手 — 接入大模型 API 后让 AI 替你操作安卓手机（截图 + 界面元素 + 工具调用）",
        epilog="示例：yyphone doctor --ping  |  yyphone run \"打开设置，把屏幕刷新率改成 120Hz\"  |  yyphone gui",
    )
    parser.add_argument("--version", action="version", version="%(prog)s " + __version__)
    sub = parser.add_subparsers(dest="command", metavar="子命令")

    p = sub.add_parser("devices", help="列出已连接的安卓设备")
    p.set_defaults(func=cmd_devices)

    p = sub.add_parser("doctor", help="体检：adb / 设备 / 截图 / 界面树 / 中文输入 / API 配置")
    p.add_argument("--serial", "-s", default=None)
    p.add_argument("--model", default=None)
    p.add_argument("--base-url", default=None)
    p.add_argument("--api-key", default=None)
    p.add_argument("--env-file", default=None)
    p.add_argument("--ping", action="store_true", help="顺便真的调一次模型，验证连通")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("run", help="执行一个任务：yyphone run \"打开相册看最新一张照片\"")
    p.add_argument("task", help="用自然语言描述要手机做什么")
    _add_common(p)
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("chat", help="对话模式：一句一句地指挥手机")
    _add_common(p)
    p.set_defaults(func=cmd_chat)

    p = sub.add_parser("gui", help="打开图形界面（任务输入框 + 实时手机画面 + 动作日志）")
    p.add_argument("--serial", "-s", default=None)
    p.add_argument("--model", default=None)
    p.add_argument("--base-url", default=None)
    p.add_argument("--api-key", default=None)
    p.add_argument("--env-file", default=None)
    p.add_argument("--yes", "-y", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--max-steps", type=int, default=30)
    p.set_defaults(func=cmd_gui)

    p = sub.add_parser("screen", help="查看当前屏幕（前台应用 + 元素清单），调试用")
    p.add_argument("--serial", "-s", default=None)
    p.add_argument("--save", default=None, help="同时把截图保存到指定路径")
    p.set_defaults(func=cmd_screen)

    p = sub.add_parser("tap", help="手动点击坐标")
    p.add_argument("x", type=int)
    p.add_argument("y", type=int)
    p.add_argument("--serial", "-s", default=None)
    p.set_defaults(func=cmd_tap)

    p = sub.add_parser("swipe", help="手动滑动")
    p.add_argument("x1", type=int)
    p.add_argument("y1", type=int)
    p.add_argument("x2", type=int)
    p.add_argument("y2", type=int)
    p.add_argument("--duration-ms", type=int, default=300)
    p.add_argument("--serial", "-s", default=None)
    p.set_defaults(func=cmd_swipe)

    p = sub.add_parser("key", help="手动按键（home/back/recent/enter…）")
    p.add_argument("name")
    p.add_argument("--serial", "-s", default=None)
    p.set_defaults(func=cmd_key)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    _setup_stdout()
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return 0
    try:
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        _p("\n🛑 已中断")
        return 130
    except PhoneAssistantError as exc:
        _p("❌ " + str(exc))
        return 1


if __name__ == "__main__":
    sys.exit(main())
