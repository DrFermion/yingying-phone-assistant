"""PhoneAgent：让大模型「看屏幕 → 选工具 → 执行 → 再看」循环，直到完成任务。"""

from __future__ import annotations

import base64
import json
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .errors import DeviceError, PhoneAssistantError, ProviderError
from .provider import ChatClient
from .safety import RISK_BLOCK, RISK_CONFIRM, Risk, SafetyPolicy
from .ui import UIDump, UIElement

# ---------------------------------------------------------------------- 系统提示词
SYSTEM_PROMPT = """你是「荧荧手机助手」(YingYing Phone Assistant)，一个通过 ADB 操作安卓手机的 AI 助手。
每一步你会收到：手机当前截图、界面元素清单（带编号 [n] 和点击中心 @(x,y)）、以及你之前动作的结果。
你通过调用工具来操作手机，直到完成用户交给你的任务。

可用工具：
- tap(index 或 x, y)：点击。优先传界面元素编号 index（列表里的 [n]）；列表里没有时才用截图像素坐标。
- tap_text(text, exact)：按文字/描述/资源 id 点击元素，比裸坐标稳，最推荐。
- long_press(...)：长按（同样支持 index 或 x,y）。
- swipe(x1, y1, x2, y2, duration_ms)：精确滑动。
- scroll(direction, distance)：翻页滚动。direction 是手指滑动的方向："up"=手指向上滑（看下面的内容），"down"=手指向下滑（看上面的内容），"left"/"right" 同理。
- input_text(text, clear)：向当前获得焦点的输入框输入文字（中文需要手机装有 ADBKeyboard，工具会告知）；clear=true 会先清空原内容。
- press_key(key)：按键。home / back / recent / enter / delete / power / wake / wake / volume_up / volume_down / tab / menu。
- open_app(app)：启动应用，可传常见中文名/英文名（微信、设置、淘宝、Chrome…）或完整包名。
- open_url(url)：用系统浏览器打开 http(s) 链接。
- wait(seconds)：等待加载（0.2~30 秒）。
- done(success, summary)：任务结束时调用。success=true 表示已完成，summary 用用户的语言简短总结做了什么、结果如何。

工作规则：
1. 每一步先看当前截图和元素清单再动手；不要凭空猜坐标。优先用 tap_text 或 index 点击，比裸坐标可靠。
2. 一次只调用一个工具（除非是互不依赖的连续按键）。做了动作后，下一步会看到新屏幕；如果屏幕没变化，换一种做法（例如先点输入框再输入、先上滑、先按返回）。
3. 需要找列表里的内容时用 scroll 下滑/上滑；不要反复点同一个没反应的按钮（同一步骤不要重试超过 2 次）。
4. 输入文字前先点一下输入框让它获得焦点（元素清单里标着「当前焦点」的就是）。
5. 遇到以下敏感界面，一定不要自己输入或确认：登录密码、支付密码、短信/邮箱验证码、银行卡、转账、下单付款——立刻调用 done(success=false, summary="需要用户本人处理：…") 并说明停在哪里。
6. 被安全策略拦下（工具返回 BLOCKED）时，不要想办法绕过；调用 done(success=false, summary=…) 说明原因。
7. 任务完成前要确认结果真的生效（例如看到「发送成功」、页面跳到了目标页、开关已变成目标状态），再调用 done(success=true, …)。
8. 不要重复已经成功的动作；不要调用不存在的工具；参数必须是合法 JSON。
9. 用与用户任务相同的语言，先用一句简短的话说明下一步要做什么，然后调用工具。
"""

# ---------------------------------------------------------------------- 工具定义（OpenAI function calling）
TOOLS: List[dict] = [
    {
        "type": "function",
        "function": {
            "name": "tap",
            "description": "点击屏幕。推荐用 index（当前界面元素清单里的编号 [n]）；也可以给像素坐标 x,y。",
            "parameters": {
                "type": "object",
                "properties": {
                    "index": {"type": "integer", "description": "界面元素编号（元素清单里的 [n]）"},
                    "x": {"type": "integer", "description": "像素 x 坐标（不用 index 时必填）"},
                    "y": {"type": "integer", "description": "像素 y 坐标（不用 index 时必填）"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "tap_text",
            "description": "按文字 / content-desc / 资源 id 查找并点击界面元素，比裸坐标更稳。",
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "要点击的元素上的文字、描述或资源 id（不必完整输入，包含即可）"},
                    "exact": {"type": "boolean", "description": "true 时要求完全匹配（默认 false 模糊匹配）"},
                },
                "required": ["text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "long_press",
            "description": "长按屏幕元素（支持 index 或 x,y），默认 800 毫秒。",
            "parameters": {
                "type": "object",
                "properties": {
                    "index": {"type": "integer"},
                    "x": {"type": "integer"},
                    "y": {"type": "integer"},
                    "duration_ms": {"type": "integer", "description": "按住时长（毫秒），默认 800"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "swipe",
            "description": "从 (x1,y1) 滑动到 (x2,y2)，duration_ms 控制快慢。",
            "parameters": {
                "type": "object",
                "properties": {
                    "x1": {"type": "integer"},
                    "y1": {"type": "integer"},
                    "x2": {"type": "integer"},
                    "y2": {"type": "integer"},
                    "duration_ms": {"type": "integer", "description": "默认 300"},
                },
                "required": ["x1", "y1", "x2", "y2"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "scroll",
            "description": "滚动当前页面。direction 是手指滑动方向：up=向上滑(看下面的内容)；down=向下滑(看上面的内容)；left/right 同理。",
            "parameters": {
                "type": "object",
                "properties": {
                    "direction": {"type": "string", "enum": ["up", "down", "left", "right"]},
                    "distance": {"type": "number", "description": "滑动距离占屏幕的比例，0.05~0.9，默认 0.5"},
                    "duration_ms": {"type": "integer", "description": "默认 400"},
                },
                "required": ["direction"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "input_text",
            "description": "向当前获得焦点的输入框输入文字；clear=true 先清空原内容。",
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "要输入的文字"},
                    "clear": {"type": "boolean", "description": "是否先清空输入框原有内容，默认 false"},
                },
                "required": ["text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "press_key",
            "description": "按系统按键。",
            "parameters": {
                "type": "object",
                "properties": {
                    "key": {
                        "type": "string",
                        "enum": ["home", "back", "recent", "menu", "enter", "delete", "tab", "power", "wake", "sleep", "volume_up", "volume_down"],
                        "description": "按键名",
                    }
                },
                "required": ["key"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_app",
            "description": "启动应用。可传常见中文名/英文名（微信、设置、淘宝、Chrome…）或完整包名。",
            "parameters": {
                "type": "object",
                "properties": {"app": {"type": "string", "description": "应用名或包名"}},
                "required": ["app"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_url",
            "description": "用系统浏览器打开 http(s) 链接。",
            "parameters": {
                "type": "object",
                "properties": {"url": {"type": "string"}},
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "wait",
            "description": "等待一段时间（用于页面加载）。",
            "parameters": {
                "type": "object",
                "properties": {"seconds": {"type": "number", "description": "0.2 ~ 30 秒"}},
                "required": ["seconds"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "done",
            "description": "任务结束时调用：说明是否成功以及结果。",
            "parameters": {
                "type": "object",
                "properties": {
                    "success": {"type": "boolean", "description": "任务是否成功完成"},
                    "summary": {"type": "string", "description": "用用户的语言简短总结做了什么、结果如何"},
                },
                "required": ["success", "summary"],
            },
        },
    },
]

TOOL_NAMES = {t["function"]["name"] for t in TOOLS}

# ---------------------------------------------------------------------- 常见应用别名
APP_ALIASES: Dict[str, str] = {
    "设置": "com.android.settings",
    "settings": "com.android.settings",
    "微信": "com.tencent.mm",
    "wechat": "com.tencent.mm",
    "qq": "com.tencent.mobileqq",
    "支付宝": "com.eg.android.AlipayGphone",
    "alipay": "com.eg.android.AlipayGphone",
    "淘宝": "com.taobao.taobao",
    "taobao": "com.taobao.taobao",
    "京东": "com.jingdong.app.mall",
    "jd": "com.jingdong.app.mall",
    "拼多多": "com.xunmeng.pinduoduo",
    "pinduoduo": "com.xunmeng.pinduoduo",
    "抖音": "com.ss.android.ugc.aweme",
    "douyin": "com.ss.android.ugc.aweme",
    "tiktok": "com.zhiliaoapp.musically",
    "b站": "tv.danmaku.bili",
    "哔哩哔哩": "tv.danmaku.bili",
    "bilibili": "tv.danmaku.bili",
    "小红书": "com.xingin.xhs",
    "xiaohongshu": "com.xingin.xhs",
    "微博": "com.sina.weibo",
    "weibo": "com.sina.weibo",
    "高德地图": "com.autonavi.minimap",
    "amap": "com.autonavi.minimap",
    "百度地图": "com.baidu.BaiduMap",
    "浏览器": "com.android.chrome",
    "chrome": "com.android.chrome",
    "browser": "com.android.chrome",
    "相机": "com.android.camera",
    "camera": "com.android.camera",
    "相册": "com.google.android.apps.photos",
    "photos": "com.google.android.apps.photos",
    "图库": "com.android.gallery3d",
    "电话": "com.android.dialer",
    "dialer": "com.android.dialer",
    "phone": "com.android.dialer",
    "信息": "com.google.android.apps.messaging",
    "短信": "com.android.mms",
    "messages": "com.google.android.apps.messaging",
    "日历": "com.google.android.calendar",
    "calendar": "com.google.android.calendar",
    "时钟": "com.google.android.deskclock",
    "clock": "com.google.android.deskclock",
    "计算器": "com.google.android.calculator",
    "calculator": "com.google.android.calculator",
    "地图": "com.google.android.apps.maps",
    "maps": "com.google.android.apps.maps",
    "gmail": "com.google.android.gm",
    "邮件": "com.google.android.gm",
    "youtube": "com.google.android.youtube",
    "spotify": "com.spotify.music",
    "telegram": "com.telegram.messenger",
    "whatsapp": "com.whatsapp",
    "github": "com.github.android",
    "termux": "com.termux",
}


# ---------------------------------------------------------------------- 数据结构
@dataclass
class AgentEvent:
    kind: str  # start / observe / assistant / reasoning / action / confirm / blocked / warn / error / cancelled
    text: str = ""
    data: dict = field(default_factory=dict)


@dataclass
class ScreenSnapshot:
    step: int = 0
    png: bytes = b""
    dump: UIDump = field(default_factory=UIDump)
    package: str = ""
    activity: str = ""
    width: int = 1080
    height: int = 2400
    error: str = ""


@dataclass
class RunResult:
    success: bool = False
    summary: str = ""
    steps: int = 0
    stop_reason: str = ""
    usage: Dict[str, int] = field(default_factory=dict)
    actions: List[dict] = field(default_factory=list)


def _clamp(v, lo, hi) -> int:
    try:
        iv = int(round(float(v)))
    except (TypeError, ValueError):
        iv = int(lo)
    return max(int(lo), min(int(hi), iv))


def _short(text: str, n: int = 160) -> str:
    s = " ".join((text or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _fmt_args(args: dict) -> str:
    try:
        return json.dumps(args, ensure_ascii=False)[:160]
    except Exception:
        return str(args)[:160]


def _add_usage(total: Dict[str, int], usage: Any) -> None:
    if not isinstance(usage, dict):
        return
    for k in ("prompt_tokens", "completion_tokens", "total_tokens"):
        v = usage.get(k)
        if isinstance(v, (int, float)):
            total[k] = int(total.get(k, 0)) + int(v)


def maybe_downscale_png(png: bytes, max_side: int) -> bytes:
    """如果装了 Pillow 且图太大，就等比缩小（省 token）。失败则原样返回。"""
    if not png or not max_side or max_side <= 0:
        return png
    try:
        import io

        from PIL import Image  # type: ignore
    except Exception:
        return png
    try:
        im = Image.open(io.BytesIO(png))
        w, h = im.size
        if max(w, h) <= max_side:
            return png
        r = float(max_side) / float(max(w, h))
        im = im.convert("RGB").resize((max(1, int(w * r)), max(1, int(h * r))), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "PNG", optimize=True)
        out = buf.getvalue()
        return out if out else png
    except Exception:
        return png


# ---------------------------------------------------------------------- 主类
class PhoneAgent:
    """把 设备 + 模型客户端 + 安全策略 拼成一个自动操作手机的循环。"""

    def __init__(
        self,
        device,
        client: ChatClient,
        *,
        policy: Optional[SafetyPolicy] = None,
        max_steps: int = 30,
        dry_run: bool = False,
        auto_confirm: bool = False,
        confirm: Optional[Callable[[str, str], bool]] = None,
        on_event: Optional[Callable[[AgentEvent], None]] = None,
        max_image_side: int = 0,
        max_ui_chars: int = 6000,
        keep_images: int = 2,
        shot_dir: Optional[str] = None,
        verbose: bool = False,
    ):
        self.device = device
        self.client = client
        self.policy = policy or SafetyPolicy()
        self.max_steps = max(1, int(max_steps))
        self.dry_run = dry_run
        self.auto_confirm = auto_confirm
        self.confirm = confirm
        self.on_event = on_event
        self.max_image_side = max_image_side
        self.max_ui_chars = max_ui_chars
        self.keep_images = max(0, int(keep_images))
        self.shot_dir = shot_dir
        self.verbose = verbose
        self._cancelled = False
        self._dry_run_hit = False
        self._pkgs: Optional[set] = None

    # ------------------------------------------------------------ 控制
    def cancel(self) -> None:
        self._cancelled = True
        self._emit("cancelled", "收到取消请求，当前步结束后停止")

    # ------------------------------------------------------------ 事件
    def _emit(self, kind: str, text: str = "", **data) -> None:
        if self.on_event:
            try:
                self.on_event(AgentEvent(kind=kind, text=text, data=data))
            except Exception:
                pass

    # ------------------------------------------------------------ 主循环
    def run(self, task: str) -> RunResult:
        task = (task or "").strip()
        self._cancelled = False
        self._dry_run_hit = False
        usage: Dict[str, int] = {}
        res = RunResult(usage=usage)
        if not task:
            res.stop_reason, res.summary = "empty_task", "任务描述为空"
            return res

        self._emit("start", task)
        kw = self.policy.goal_keyword(task)
        if kw:
            self._emit("warn", "任务描述里出现「%s」这类敏感词：涉及支付/删除/发送的步骤会先向你确认" % kw)

        messages: List[dict] = [{"role": "system", "content": SYSTEM_PROMPT}]
        nudges = 0
        step = 0
        for step in range(1, self.max_steps + 1):
            if self._cancelled:
                res.stop_reason, res.summary = "cancelled", "已取消"
                break
            try:
                snap = self._observe(step)
            except Exception as exc:  # 设备掉线等
                res.stop_reason, res.summary = "device_error", "读取手机屏幕失败：%s" % exc
                self._emit("error", res.summary)
                break
            res.steps = step

            messages.append(self._user_observation(step, snap, task if step == 1 else None))
            self._trim_images(messages)
            self._emit(
                "observe",
                "第 %d 步 · 前台 %s · 识别到 %d 个元素" % (step, snap.package or "?", len(snap.dump.elements)),
                step=step,
                package=snap.package,
                png=snap.png,
                width=snap.width,
                height=snap.height,
            )

            try:
                reply = self.client.chat(messages, tools=TOOLS, tool_choice="auto")
            except ProviderError as exc:
                res.stop_reason, res.summary = "provider_error", "调用模型失败：%s" % exc
                self._emit("error", res.summary)
                break
            _add_usage(usage, reply.usage)

            assistant_msg: Dict[str, Any] = {"role": "assistant", "content": reply.content or ""}
            if reply.tool_calls:
                assistant_msg["tool_calls"] = [
                    {"id": tc.id, "type": "function", "function": {"name": tc.name, "arguments": tc.arguments}}
                    for tc in reply.tool_calls
                ]
            messages.append(assistant_msg)
            if reply.content:
                self._emit("assistant", reply.content.strip())
            if self.verbose and reply.reasoning:
                self._emit("reasoning", reply.reasoning.strip())

            if not reply.tool_calls:
                nudges += 1
                if nudges >= 2 or step >= self.max_steps:
                    res.stop_reason = "no_done_tool"
                    res.summary = reply.content.strip() or "模型只回了文字，没有调用 done 结束任务"
                    break
                messages.append(
                    {
                        "role": "user",
                        "content": "（系统提示）请通过工具调用继续：执行下一个动作，或调用 done(success, summary) 结束任务。",
                    }
                )
                continue
            nudges = 0

            stop_now = False
            for tc in reply.tool_calls:
                if self._cancelled:
                    break
                try:
                    args = tc.parsed()
                    parse_err = None
                except ValueError as exc:
                    args, parse_err = {}, str(exc)

                if parse_err:
                    result_text = "ERROR: %s。请用合法的 JSON 参数重新调用工具。" % parse_err
                    self._emit("action", "%s(%s) → ERROR: 参数 JSON 不合法" % (tc.name, tc.arguments[:80]))
                elif tc.name == "done":
                    success = bool(args.get("success", False))
                    summary = str(args.get("summary", "")).strip() or ("任务完成" if success else "任务未完成")
                    messages.append({"role": "tool", "tool_call_id": tc.id, "name": "done", "content": "已结束任务"})
                    res.actions.append({"step": step, "tool": "done", "args": args})
                    res.success, res.summary, res.stop_reason = success, summary, "done"
                    self._emit("action", "done(success=%s, summary=%s)" % (success, _short(summary, 120)))
                    stop_now = True
                    break
                elif tc.name not in TOOL_NAMES:
                    result_text = "ERROR: 没有名为 %s 的工具。可用工具: %s" % (tc.name, ", ".join(sorted(TOOL_NAMES)))
                    self._emit("action", "%s → ERROR: 未知工具" % tc.name)
                else:
                    try:
                        result_text, _meta = self._execute(tc.name, args, snap, step)
                    except PhoneAssistantError as exc:
                        result_text = "ERROR: 执行 %s 失败：%s" % (tc.name, exc)
                    except Exception as exc:  # 不让单个工具异常打断整个循环
                        result_text = "ERROR: 执行 %s 出现异常：%s" % (tc.name, exc)
                    res.actions.append({"step": step, "tool": tc.name, "args": args, "result": result_text})
                    self._emit(
                        "action",
                        "%s(%s) → %s" % (tc.name, _fmt_args(args), _short(result_text)),
                        step=step,
                        tool=tc.name,
                        args=args,
                        result=result_text,
                    )
                messages.append({"role": "tool", "tool_call_id": tc.id, "name": tc.name, "content": result_text})

            if stop_now:
                break
            if self.dry_run and self._dry_run_hit:
                res.stop_reason = "dry_run"
                res.summary = res.summary or "演练模式：只规划了第一步动作，没有实际执行"
                break

        if not res.stop_reason:
            res.stop_reason = "max_steps"
            res.summary = "达到最大步数 %d 仍未完成；可以加大 --max-steps 或把任务拆小一点" % self.max_steps
        res.steps = step
        return res

    # ------------------------------------------------------------ 观察 / 消息构造
    def _observe(self, step: int) -> ScreenSnapshot:
        snap = ScreenSnapshot(step=step)
        try:
            w, h = self.device.window_size()
            snap.width, snap.height = int(w), int(h)
        except Exception:
            snap.width, snap.height = 1080, 2400
        try:
            snap.png = self.device.screenshot_bytes()
        except Exception as exc:
            snap.error = str(exc)
        try:
            app = self.device.current_app() or {}
            snap.package = app.get("package", "") or ""
            snap.activity = app.get("activity", "") or ""
        except Exception:
            pass
        snap.dump = self.device.ui_dump()
        if not snap.package and snap.dump.package:
            snap.package = snap.dump.package
        snap.png = maybe_downscale_png(snap.png, self.max_image_side)
        if self.shot_dir and snap.png:
            try:
                d = Path(self.shot_dir)
                d.mkdir(parents=True, exist_ok=True)
                (d / ("step_%03d.png" % step)).write_bytes(snap.png)
            except OSError:
                pass
        return snap

    def _user_observation(self, step: int, snap: ScreenSnapshot, task: Optional[str]) -> dict:
        lines: List[str] = []
        if task:
            lines.append("【任务】%s" % task)
            lines.append("")
        lines.append("【第 %d 步 · 当前屏幕】" % step)
        head = "前台应用: %s" % (snap.package or "未知")
        if snap.activity:
            head += " (%s)" % snap.activity
        head += " ｜ 屏幕: %dx%d" % (snap.width, snap.height)
        lines.append(head)
        if snap.error:
            lines.append("⚠️ 截图失败: %s（请依赖下面的界面元素列表）" % snap.error)
        if snap.dump.error and not snap.dump.elements:
            lines.append("⚠️ 界面元素树不可用: %s（请依赖截图）" % snap.dump.error)
        lines.append(snap.dump.to_prompt_text(self.max_ui_chars))
        text = "\n".join(lines)
        parts: List[dict] = [{"type": "text", "text": text}]
        if snap.png:
            parts.append(
                {
                    "type": "image_url",
                    "image_url": {"url": "data:image/png;base64," + base64.b64encode(snap.png).decode("ascii")},
                }
            )
        else:
            parts.append({"type": "text", "text": "（本步截图不可用）"})
        return {"role": "user", "content": parts}

    def _trim_images(self, messages: List[dict]) -> None:
        """只保留最近 keep_images 张截图，较早的换成占位文字（省 token）。"""
        seen = 0
        for msg in reversed(messages):
            content = msg.get("content")
            if msg.get("role") != "user" or not isinstance(content, list):
                continue
            new_parts = []
            for part in content:
                if isinstance(part, dict) and part.get("type") == "image_url":
                    seen += 1
                    if seen > self.keep_images:
                        new_parts.append({"type": "text", "text": "[较早的截图已省略以节省上下文]"})
                        continue
                new_parts.append(part)
            msg["content"] = new_parts

    # ------------------------------------------------------------ 安全闸门
    def _gate(self, risk: Risk, action_desc: str) -> Optional[str]:
        """通过返回 None；被拦/被拒/演练跳过时返回要回给模型的文字。"""
        if risk.level == RISK_BLOCK:
            self._emit("blocked", "%s —— %s" % (action_desc, risk.reason))
            return (
                'BLOCKED: %s。不要尝试用其他方式绕过；请调用 done(success=false, summary="需要用户本人处理：%s")'
                % (risk.reason, risk.reason)
            )
        if risk.level == RISK_CONFIRM:
            if self.dry_run:
                self._dry_run_hit = True
                return "DRY-RUN: 「%s」需要用户确认（%s），演练模式未执行。" % (action_desc, risk.reason)
            allowed = False
            if self.auto_confirm:
                allowed = True
                self._emit("confirm", "已自动确认（--yes）：%s（%s）" % (action_desc, risk.reason))
            elif self.confirm is not None:
                try:
                    allowed = bool(self.confirm(action_desc, risk.reason))
                except Exception:
                    allowed = False
                self._emit("confirm", ("用户同意：" if allowed else "用户拒绝：") + action_desc)
            else:
                self._emit("blocked", "非交互模式无法确认：%s" % action_desc)
                return (
                    'BLOCKED: 「%s」需要用户确认（%s），当前是非交互模式，没法问人。'
                    '请调用 done(success=false, summary="需要用户本人确认：%s")'
                    % (action_desc, risk.reason, action_desc)
                )
            if not allowed:
                return (
                    "USER_DENIED: 用户拒绝了这个操作（%s）。不要重试，换一种方式或调用 done(success=false, ...)。"
                    % action_desc
                )
        if self.dry_run:
            self._dry_run_hit = True
            return "DRY-RUN: 演练模式，未实际执行「%s」。" % action_desc
        return None

    # ------------------------------------------------------------ 工具执行
    def _execute(self, tool: str, args: dict, snap: ScreenSnapshot, step: int = 0) -> Tuple[str, dict]:
        w, h = (snap.width or 1080), (snap.height or 2400)
        if tool == "tap":
            return self._do_tap_like("tap", args, snap, w, h)
        if tool == "long_press":
            return self._do_tap_like("long_press", args, snap, w, h)
        if tool == "tap_text":
            return self._do_tap_text(args, snap, w, h)
        if tool == "swipe":
            try:
                x1, y1, x2, y2 = (int(args[k]) for k in ("x1", "y1", "x2", "y2"))
            except (KeyError, TypeError, ValueError):
                return "ERROR: swipe 需要整数参数 x1, y1, x2, y2", {}
            x1, x2 = _clamp(x1, 0, w - 1), _clamp(x2, 0, w - 1)
            y1, y2 = _clamp(y1, 0, h - 1), _clamp(y2, 0, h - 1)
            dur = _clamp(args.get("duration_ms", 300) or 300, 50, 5000)
            gate = self._gate(
                self.policy.assess("swipe", args, package=snap.package),
                "滑动 (%d,%d)→(%d,%d) %dms" % (x1, y1, x2, y2, dur),
            )
            if gate:
                return gate, {}
            self.device.swipe(x1, y1, x2, y2, dur)
            return "OK: 已滑动 (%d,%d) → (%d,%d)，用时 %d 毫秒" % (x1, y1, x2, y2, dur), {}
        if tool == "scroll":
            return self._do_scroll(args, snap, w, h)
        if tool == "input_text":
            return self._do_input_text(args, snap)
        if tool == "press_key":
            key = str(args.get("key", "")).strip().lower()
            if not key:
                return "ERROR: press_key 需要 key 参数", {}
            gate = self._gate(self.policy.assess("press_key", args, package=snap.package), "按下按键 %s" % key)
            if gate:
                return gate, {}
            try:
                self.device.press_key(key)
            except PhoneAssistantError as exc:
                return "ERROR: %s" % exc, {}
            return "OK: 已按下按键 %s" % key, {}
        if tool == "open_app":
            return self._do_open_app(args, snap)
        if tool == "open_url":
            url = str(args.get("url", "")).strip()
            if not url:
                return "ERROR: open_url 需要 url 参数", {}
            gate = self._gate(self.policy.assess("open_url", args, package=snap.package), "打开链接 %s" % url[:80])
            if gate:
                return gate, {}
            try:
                self.device.open_url(url)
            except PhoneAssistantError as exc:
                return "ERROR: 打开链接失败：%s" % exc, {}
            return "OK: 已用浏览器打开 %s" % url[:100], {}
        if tool == "wait":
            try:
                secs = float(args.get("seconds", 1) or 1)
            except (TypeError, ValueError):
                secs = 1.0
            secs = max(0.2, min(30.0, secs))
            if self.dry_run:
                self._dry_run_hit = True
                return "DRY-RUN: 演练模式，不实际等待 %.1f 秒" % secs, {}
            time.sleep(secs)
            return "OK: 已等待 %.1f 秒" % secs, {}
        return "ERROR: 不支持的工具 %s" % tool, {}

    def _focused(self, snap: ScreenSnapshot) -> Optional[UIElement]:
        return snap.dump.focused()

    def _do_tap_like(self, tool: str, args: dict, snap: ScreenSnapshot, w: int, h: int) -> Tuple[str, dict]:
        desc = ""
        target_label = ""
        target_package = ""
        el: Optional[UIElement] = None
        if args.get("index") is not None:
            try:
                idx = int(args["index"])
            except (TypeError, ValueError):
                return "ERROR: index 必须是整数", {}
            el = snap.dump.get(idx)
            if el is None:
                n = len(snap.dump.elements)
                if n == 0:
                    return "ERROR: 当前界面元素树不可用，没有可用的 index；请改用截图像素坐标 tap(x=…, y=…)", {}
                return "ERROR: 元素编号 %d 不存在（当前界面元素编号 1-%d）" % (idx, n), {}
            x, y = el.tap_center
            target_label, target_package = el.label, el.package
            desc = "元素[%d]「%s」" % (el.index, _short(target_label, 30))
        else:
            if args.get("x") is None or args.get("y") is None:
                return "ERROR: 需要 index，或同时给出 x 和 y 坐标", {}
            try:
                x, y = int(args["x"]), int(args["y"])
            except (TypeError, ValueError):
                return "ERROR: x / y 必须是整数", {}
            el = snap.dump.element_at(x, y)
            if el:
                target_label, target_package = el.label, el.package
                desc = "坐标处的元素 «%s»" % _short(target_label, 30) if target_label else "坐标"
            else:
                desc = "坐标"
        x, y = _clamp(x, 0, w - 1), _clamp(y, 0, h - 1)
        what = "点击" if tool == "tap" else "长按"
        action_desc = "%s %s @(%d,%d)" % (what, desc, x, y)
        gate = self._gate(
            self.policy.assess(tool, args, package=snap.package, target_label=target_label, target_package=target_package),
            action_desc,
        )
        if gate:
            return gate, {}
        if tool == "long_press":
            dur = _clamp(args.get("duration_ms", 800) or 800, 300, 5000)
            self.device.long_press(x, y, dur)
            return "OK: 已在 (%d,%d) 长按 %d 毫秒%s" % (x, y, dur, (" 「%s」" % _short(target_label, 30)) if target_label else ""), {}
        self.device.tap(x, y)
        where = ("「%s」" % _short(target_label, 30)) if target_label else ""
        return "OK: 已点击 (%d,%d) %s" % (x, y, where), {}

    def _do_tap_text(self, args: dict, snap: ScreenSnapshot, w: int, h: int) -> Tuple[str, dict]:
        q = str(args.get("text", "") or "").strip()
        if not q:
            return "ERROR: tap_text 需要非空的 text 参数", {}
        exact = bool(args.get("exact", False))
        hits = snap.dump.find(q, exact=exact)
        if not hits:
            near = snap.dump.labels()
            extra = (" 当前界面能看到的元素: " + near) if near else ""
            return (
                "ERROR: 当前界面找不到文字/描述/id 匹配「%s」的元素。可以先 scroll 查找，或用截图坐标 tap(x,y)。%s" % (q, extra),
                {},
            )
        score, el = hits[0]
        x, y = el.tap_center
        x, y = _clamp(x, 0, w - 1), _clamp(y, 0, h - 1)
        label = el.label or q
        action_desc = "点击文字『%s』→ 元素[%d]「%s」@(%d,%d)" % (q, el.index, _short(label, 30), x, y)
        gate = self._gate(
            self.policy.assess(
                "tap_text", args, package=snap.package, target_label=label + " " + q, target_package=el.package
            ),
            action_desc,
        )
        if gate:
            return gate, {}
        self.device.tap(x, y)
        more = ("（共 %d 个匹配，点了最合适的那个）" % len(hits)) if len(hits) > 1 else ""
        return "OK: 已点击 (%d,%d) 元素[%d]「%s」%s" % (x, y, el.index, _short(label, 30), more), {}

    def _do_scroll(self, args: dict, snap: ScreenSnapshot, w: int, h: int) -> Tuple[str, dict]:
        direction = str(args.get("direction", "down") or "down").strip().lower()
        if direction not in ("up", "down", "left", "right"):
            return "ERROR: direction 只能是 up / down / left / right", {}
        try:
            frac = float(args.get("distance", 0.5) or 0.5)
        except (TypeError, ValueError):
            frac = 0.5
        frac = max(0.05, min(0.9, frac))
        dur = _clamp(args.get("duration_ms", 400) or 400, 100, 3000)
        cx, cy = w // 2, h // 2
        if direction in ("up", "down"):
            dist = int(h * frac)
            if direction == "up":
                x1, x2 = cx, cx
                y1, y2 = cy + dist // 2, cy - dist // 2
            else:
                x1, x2 = cx, cx
                y1, y2 = cy - dist // 2, cy + dist // 2
        else:
            dist = int(w * frac)
            if direction == "left":
                x1, x2 = cx + dist // 2, cx - dist // 2
                y1, y2 = cy, cy
            else:
                x1, x2 = cx - dist // 2, cx + dist // 2
                y1, y2 = cy, cy
        x1, x2 = _clamp(x1, 0, w - 1), _clamp(x2, 0, w - 1)
        y1, y2 = _clamp(y1, 0, h - 1), _clamp(y2, 0, h - 1)
        sees = {"up": "下面", "down": "上面", "left": "右边", "right": "左边"}[direction]
        gate = self._gate(
            self.policy.assess("scroll", args, package=snap.package),
            "手指向 %s 滑动，查看%s的内容" % (direction, sees),
        )
        if gate:
            return gate, {}
        self.device.swipe(x1, y1, x2, y2, dur)
        return "OK: 手指向 %s 滑动（看%s的内容），%d ms" % (direction, sees, dur), {}

    def _do_input_text(self, args: dict, snap: ScreenSnapshot) -> Tuple[str, dict]:
        text = str(args.get("text", ""))
        if text == "":
            return "ERROR: input_text 需要非空的 text 参数", {}
        focused = self._focused(snap)
        action_desc = "输入文字「%s」" % _short(text, 40)
        gate = self._gate(
            self.policy.assess(
                "input_text",
                args,
                package=snap.package,
                focused=focused,
                target_label=(focused.label if focused else ""),
            ),
            action_desc,
        )
        if gate:
            return gate, {}
        try:
            if args.get("clear"):
                n = len(focused.text) if (focused and focused.text) else 30
                self.device.delete_chars(min(n + 2, 200))
            self.device.input_text(text)
        except PhoneAssistantError as exc:
            return "ERROR: 输入失败：%s" % exc, {}
        return "OK: 已输入「%s」%s" % (_short(text, 40), "（先清空了原内容）" if args.get("clear") else ""), {}

    def _do_open_app(self, args: dict, snap: ScreenSnapshot) -> Tuple[str, dict]:
        app = str(args.get("app", "") or "").strip()
        if not app:
            return "ERROR: open_app 需要 app 参数（应用名或包名）", {}
        resolved, msg = self._resolve_app(app)
        if not resolved:
            return "ERROR: " + msg, {}
        gate = self._gate(
            self.policy.assess("open_app", args, package=snap.package, target_package=resolved, target_label=app),
            "打开应用「%s」(%s)" % (app, resolved),
        )
        if gate:
            return gate, {}
        try:
            self.device.launch(resolved)
        except PhoneAssistantError as exc:
            return "ERROR: 启动应用失败：%s" % exc, {}
        return "OK: 已启动「%s」(%s)" % (app, resolved), {}

    def _installed_packages(self) -> set:
        if self._pkgs is None:
            try:
                self._pkgs = set(self.device.list_packages())
            except PhoneAssistantError:
                self._pkgs = set()
        return self._pkgs

    def _resolve_app(self, app: str) -> Tuple[Optional[str], str]:
        key = app.strip().lower()
        pkgs = self._installed_packages()
        alias = APP_ALIASES.get(key)
        if alias:
            if not pkgs or alias in pkgs:
                return alias, ""
            return None, "「%s」对应的包名 %s 在这台手机上没安装" % (app, alias)
        if pkgs and app in pkgs:
            return app, ""
        if pkgs:
            cands = [p for p in pkgs if key in p.lower()]
            if len(cands) == 1:
                return cands[0], ""
            if cands:
                return None, "「%s」匹配到多个包名: %s。请改用完整包名调用 open_app" % (app, ", ".join(cands[:8]))
        return None, "没找到应用「%s」。请传完整包名（例如 com.tencent.mm）" % app
