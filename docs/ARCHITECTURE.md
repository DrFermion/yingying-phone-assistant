# 架构与扩展说明

## 1. 代码分层

```text
cli.py / gui.py           ← 用户界面层（命令、事件打印、确认弹窗、实时画面）
        │  on_event(AgentEvent) / confirm(desc, reason)->bool
        ▼
agent.py (PhoneAgent)     ← 核心循环：观察 → 模型 → 工具 → 执行 → 再观察
   │            │                │
   ▼            ▼                ▼
adb.py       provider.py       safety.py
(设备操作)    (LLM HTTP 客户端)  (三级风险评估)
   │
   ▼
ui.py (parse_uiautomator_xml → UIDump → UIElement)
```

- **`adb.py`**：薄封装 `adb shell` / `adb exec-out`。`screenshot_bytes()` 用 `exec-out screencap -p` 拿二进制 PNG（失败回退到 `/sdcard` + `cat`）；`ui_dump()` 逐次尝试 `uiautomator dump` 3 次，再回退 `--compressed`，最终返回带 `error` 的空 `UIDump` 而不抛异常；`input_text()` 对纯 ASCII 用 `input text`，对非 ASCII 自动切换 ADBKeyboard 发 base64 广播再切回原输入法；`launch()` 先试 `monkey`，不行再 `cmd package resolve-activity`。
- **`ui.py`**：把 uiautomator XML 拍平成 `UIElement` 列表。每个元素除了自身 bounds/center，还带 **`tap_center`**：自己可点击就用自己中心，否则继承最近可点击祖先的中心——这样 `tap_text("某个文字")` 点的一定是能响应点击的地方。`find()` 给文字/描述/资源 id 打分（完全匹配 100/95/70，前缀 85/80/65，包含 75/68/55；不可点击 −3，禁用 −30），同分取面积小者。
- **`safety.py`**：`SafetyPolicy.assess(tool, args, package=…, target_label=…, target_package=…, focused=…)` 返回 `Risk(level, reason)`：
  1. 当前应用或要打开的应用命中敏感包名（前缀匹配）→ `block`（除非 `block_sensitive=False` 时降为 `confirm`）；
  2. `input_text` 且焦点控件 `password=true` 或提示/描述/资源 id 命中密码类关键词 → `block`；
  3. `tap` / `long_press` / `tap_text` 的目标文字命中 `CONFIRM_KEYWORDS`（中英文，英文按词边界）→ `confirm`；
  4. `open_url` 非 http(s) → `confirm`；
  5. 其余 `ok`。
- **`provider.py`**：`ChatClient.chat()` POST `{base}/v1/chat/completions`（base 已以 `/v1` 结尾则直接拼 `/chat/completions`）。HTTP 408/409/425/429/5xx 与网络错误按指数退避重试（最多 `max_retries` 次，尊重 `Retry-After`，失败抛出带响应片段的 `ProviderError`）。`ChatResult` 解析 `content`、`reasoning_content|reasoning`、`tool_calls`、`usage`。`resolve_config()` 按 显式参数 > `YYPHONE_*` > `DEEPSEEK_*` > `OPENAI_*` 解析 key/base/model；`load_dotenv()` 只补缺，不覆盖已有环境变量。
- **`agent.py`**：
  - 消息结构：`system` → 每步一条 `user` 消息（文字观察 + 截图 `image_url`）→ `assistant`（含 `tool_calls`）→ 每个工具一条 `tool` 消息。
  - **截图裁剪**：`_trim_images()` 只保留最近 `keep_images`（默认 2）张截图，更早的替换为 `[较早的截图已省略以节省上下文]`，文字历史全保留。
  - **文字无工具调用**：会追加一条 user 提示催模型调工具（最多催 2 次），还不调就 `no_done_tool` 结束。
  - **多工具调用**：一条 assistant 消息里的多个 `tool_calls` 顺序执行（每个都过安全闸门）。
  - **参数 JSON 错 / 未知工具 / 工具执行异常**：都变成一条 `ERROR: …` 的 tool 结果回给模型，让它自己纠正，不中断循环。
  - **dry-run**：观察 + 调模型，但任何工具都不执行，返回 `DRY-RUN: …` 并在第一步后结束（`stop_reason=dry_run`）。
  - **确认通道**：`auto_confirm=True`（`--yes`）直接放行；否则调 `confirm(action_desc, risk.reason)`；都没有（非交互）视为拒绝/阻塞。`confirm` 回调可在任意线程被调用（GUI 用队列转到主线程弹 messagebox）。
  - **取消**：`cancel()` 置位，在循环顶部和工具循环中检查 → `stop_reason=cancelled`。
  - **事件**：`AgentEvent(kind, text, data)` — `start / observe(data 含 step, png, package, width, height) / assistant / reasoning / action(data 含 tool, args, result) / confirm / blocked / warn / error / cancelled`。CLI printer 和 GUI 都是纯消费者。
  - **上下文**：初始 `user` 消息含 `【任务】…` 与第 1 步观察；之后每步一条 `【第 N 步 · 当前屏幕】`。
  - **图片**：原分辨率 base64 PNG。`maybe_downscale_png()` 仅在装了 Pillow 且 `max_image_side>0` 时缩小（默认 0 不缩，保证截图坐标=屏幕坐标）。
  - **应用解析**：`APP_ALIASES` 常用中英文名 → 包名；找不到且已安装列表里模糊命中唯一包名时使用它；多个匹配列出候选。
  - **默认 `max_steps=30`**，CLI 可调；`steps` 统计的是实际观察次数。

## 2. 加一个新工具（示例：`type_and_enter`）

1. `agent.py` → `TOOLS` 里加 schema：
   ```python
   {"type": "function", "function": {
       "name": "type_and_enter",
       "description": "输入文字后按回车",
       "parameters": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}}}
   ```
2. `PhoneAgent._execute()` 加分支（放在 `return "ERROR: 不支持的工具…"` 之前）：
   ```python
   if tool == "type_and_enter":
       text = str(args.get("text", ""))
       gate = self._gate(self.policy.assess("input_text", args, package=snap.package, focused=self._focused(snap)),
                         "输入「%s」并回车" % text[:40])
       if gate:
           return gate, {}
       self.device.input_text(text)
       self.device.press_key("enter")
       return "OK: 已输入并回车", {}
   ```
3. 如果它会点到敏感按钮，在 `safety.py` 的 `CONFIRM_KEYWORDS` 里加上对应的词。
4. `tests/test_agent.py` 加用例（用 `FakeDevice`/`FakeClient`），再跑 `python -m unittest discover -s tests -t .`。

## 3. 换模型 / 换供应商

- 只需能匹配 §8 的接口形态；`provider.py` 不依赖任何 SDK。
- 若服务商响应字段不同（例如 `reasoning` 而不是 `reasoning_content`），已在 `_parse()` 做了兼容；新字段在 `_parse()` 里加即可。
- 若服务商不支持 `tool_choice="auto"`，把 `agent.py` 调 `self.client.chat(..., tool_choice="auto")` 的地方改成 `None`（`ChatClient.chat` 会省略该字段）。

## 4. 测试策略

- **单元测试（默认，无网络无手机）**：`FakeDevice`（`tests/helpers.py`）模拟手机并记录 `calls`；`FakeClient` 按脚本返回 `ChatResult` / 抛 `ProviderError`。`tests/sample_ui.xml` 是一份覆盖父子可点击、密码框、禁用按钮、可滚动容器、不可见零尺寸节点的 uiautomator 样本。
- **真 API 集成测试（可选，`YYPHONE_LIVE=1`）**：`tests/test_live_api.py` 用 Pillow 画出三屏模拟手机（桌面 → 设置 → 电池 67%），跑真实 `ChatClient` + `PhoneAgent` 两遍：一遍有界面树，一遍界面树为空（纯视觉）。断言模型 10 步内完成且总结含 `67`。
- **GUI 冒烟**：在 Windows 桌面上构造 `AssistantApp`、`root.update()`、调用 `show_png()` 后销毁即可，不需人工点。

## 5. 已知待改进

- `scroll` 的语义固定为「手指方向」，已在工具描述里写明，但模型偶尔仍会反；可考虑加 `page_down/page_up` 别名。
- `tap_text` 只针对当前屏；列表很长时要 `scroll` 后再找。
- 没有实现多设备并行任务；`--serial` 单设备。
- 没有录制回放（可考虑把 `RunResult.actions` 存成 JSON 做回放脚本）。
- Windows 控制台下 emoji 显示取决于终端（Windows Terminal 正常；老 conhost 可能显示方块），`cli._setup_stdout()` 已强制 utf-8 输出避免 UnicodeEncodeError。

## 6. 安卓端（`android/`）架构与踩坑

### 类结构

```text
MainActivity            权限引导(无障碍/悬浮窗/通知) / 模型配置(SharedPreferences "yy_prefs") / 任务输入 /
                        实时日志(AgentController.Listener) / 支持 am start 传参(--es task 等)
        │
        ▼
AgentService            前台服务(dataSync 类型) + 常驻通知(进度 + 停止) → 调 AgentController.start()
        │
        ▼
AgentController         单线程 Executor 跑 loop()：observe() → LlmClient.chat() → execute(tool) → 再 observe
   │  ├─ AgentAccessibilityService：root() / takeScreenshot() / dispatchGesture / performGlobalAction
   │  ├─ UiTree：无障碍节点树拍平 → [n] 编号 + tapCx/tapCy（继承最近可点击祖先中心）+ 模糊打分查找
   │  ├─ LlmClient：HttpURLConnection + org.json，图片 image_url(data:image/jpeg;base64) + tools，429/5xx 重试 2 次
   │  ├─ SafetyPolicy：与 Python 端同一套三层（敏感包名 / 敏感词 / 密码框）
   │  └─ OverlayManager：「荧」悬浮球 + 确认卡片(CompletableFuture 阻塞 Agent 线程直到点允许/拒绝)
        │
        ▼
   AgentController.Listener(主线程回调) → MainActivity 日志 / tv_state / 按钮状态
```

### 和 Python 端的对应关系

| Python (yyphone/) | Android (com.yingying.phoneassistant) |
| --- | --- |
| `ui.py`（uiautomator XML 解析） | `UiTree.java`（AccessibilityNodeInfo 遍历，字段/打分/排序规则一致） |
| `adb.py`（screenshot / tap / input_text …） | `AgentAccessibilityService.java`（takeScreenshot / dispatchGesture / performGlobalAction / ACTION_SET_TEXT） |
| `provider.py` | `LlmClient.java` |
| `safety.py` | `SafetyPolicy.java`（包名/关键词/提示词列表一致） |
| `agent.py`（SYSTEM_PROMPT、TOOLS、循环） | `AgentController.java`（SYSTEM_PROMPT/TOOLS_JSON/loop 基本逐句对应） |

Android 端独有：悬浮球 / 确认卡片（`OverlayManager`）、前台服务通知（`AgentService`）、唤醒锁、应用显示名匹配（`PackageManager.queryIntentActivities` 读中文 label）。

### 真机踩过的坑（改代码时别退回去）

1. **点击一律"手势优先"**：`AccessibilityNodeInfo.performAction(ACTION_CLICK)` 是同步 binder 调用，目标 App 主线程正忙（启动视频页等）时会卡几十秒到卡死。`doTapLike/doTapText` 先 `dispatchGesture`（60ms 点按），失败才回退 `clickElement()`——而 `clickElement()` 放在独立线程 `Future.get(2.5s)` 超时保护里。
2. **单点手势 Path 必须有一小段线**：`Path` 只有 `moveTo(x,y)` 时 `StrokeDescription` 会拒绝 → 加 `lineTo(x+0.01f, y+0.01f)`。
3. **MIUI/HyperOS 后台冻结**：`foregroundServiceType="specialUse"` 的前台服务小米不认，切后台约 5 秒后整个进程被冻（`/proc/<pid>/task/*/wchan` 全是 `do_freezer_trap`，线程全部挂起，日志停住、什么都不发生）。换成 `dataSync` 类型（`FOREGROUND_SERVICE_DATA_SYNC` + `FOREGROUND_SERVICE_TYPE_DATA_SYNC`）后不再被冻；再加 `FULL_WAKE_LOCK` 保持亮屏。还需要引导用户开：自启动 / 省电策略无限制 / 后台弹出界面 / 显示悬浮窗。
4. **MIUI 拦后台启动 Activity**：`startActivity` 被拒（logcat `MIUILOG- Permission Denied Activity` / `Abort background activity starts`）→ 需「后台弹出界面」= 始终允许；没给的话 `doOpenApp` 自动回退：`performGlobalAction(HOME)` → 找 launcher 树里 label 匹配的图标 → `dispatchTap`。注意 MIUI 桌面上的「时钟」小组件点开的是日历，不是时钟 App。
5. **动作后要等界面稳定**：tap/swipe 后 400–450ms、press_key 后 500ms、open_app 后 1.3s、输入后 250ms，否则下一步截图会拍到动画中间态或旧树。
6. **无障碍服务会被 force-stop / 冻结打断**：`am force-stop` 会清掉 `enabled_accessibility_services`；被冻结后恢复时系统可能 unbind 再 rebind 一次（日志里会看到"断开→连接"）。测试时尽量别 force-stop，改用 `settings put secure enabled_accessibility_services` 重新启用。
7. **`takeScreenshot` 可行**：Android 11+ 无障碍服务内直接截图，不需要 MediaProjection 授权弹窗；失败（如 `FLAG_SECURE`）会抛异常，代码把截图错误写进观察文本让模型只用元素树。
8. **Android 14+ 的 `ACTION_IME_ENTER` 是 `AccessibilityAction` 对象**，要用 `.getId()` 调 `performAction(int)`。
