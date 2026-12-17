# 荧荧手机助手 · YingYing Phone Assistant

[![CI](https://github.com/DrFermion/yingying-phone-assistant/actions/workflows/ci.yml/badge.svg)](https://github.com/DrFermion/yingying-phone-assistant/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.9%2B-blue)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Dependencies](https://img.shields.io/badge/dependencies-zero-success)](#)

**接入大模型 API 后，让 AI 像「AI 手机」一样替你操作一台真正的安卓手机。**

你用一句自然语言说要手机做什么，它循环地：**截屏 + 读界面元素树 → 让模型思考 → 调用工具（点击 / 输入 / 滑动 / 启动应用…）→ 用 ADB 在手机上执行 → 再看新屏幕**，直到任务完成。

- 纯 Python 标准库实现（**零第三方依赖**），Python 3.9+
- 支持 **截图视觉 + Android 界面元素树** 双通道感知：有元素树时点得准，没有元素树（游戏、自绘界面）时靠视觉
- 支持 **DeepSeek**（默认）以及任何 **OpenAI 兼容** 的看图 + 工具调用模型
- 三种用法：`yyphone gui`（图形界面，实时看手机画面）、`yyphone run "任务"`（一条命令）、`yyphone chat`（对话式）
- 内置 **安全护栏**：银行/支付/2FA/密码管理器应用直接拦截；支付、删除、发送等敏感点击先确认；密码/验证码输入框永不代填

```text
🎯 任务: 打开设置，找到电池页面，告诉我电池电量是多少（百分比）
── 第 1 步 · 前台 com.android.launcher · 识别到 5 个元素
💭 先点击桌面上的「设置」。
▶ tap({"index": 2}) → OK: 已点击 (540,510) 「设置」
── 第 2 步 · 前台 com.android.settings · 识别到 5 个元素
💭 进入设置页面了，接下来点击「电池」。
▶ tap({"index": 1}) → OK: 已点击 (540,360) 「电池」
── 第 3 步 · 前台 com.android.settings · 识别到 3 个元素
💭 电池页面显示「电池电量 67%」，状态为「正在充电」。
▶ done(success=True, summary=已打开设置 → 电池页面，电池电量为 67%（正在充电）。)
✅ 完成（6.3 秒，3 步）: 已打开设置 → 电池页面，电池电量为 67%（正在充电）。
   tokens: 输入 12082 / 输出 205 / 合计 12287
```

---

## 1. 它能做什么

| 类型 | 例子 |
| --- | --- |
| 查信息 | 「打开设置看电池电量」「看看相册最新一张照片是什么时候拍的」「打开时钟看世界时钟」 |
| 改设置 | 「打开设置 → 显示，把深色模式打开」「打开设置 → WLAN，确认现在连的是哪个网」 |
| 用 App | 「打开计算器算 23×47」「打开浏览器搜索今天伦敦天气」「打开 bilibili 看首页第一个视频标题」 |
| 多步任务 | 「打开设置 → 关于手机，把设备名称改成『荧荧的手机』」（中文输入需要 ADBKeyboard，见 §5） |

更多示例见 [`examples/tasks.md`](examples/tasks.md)。

> 只要你的手机能通过 ADB 连接，剩下的它都能试。**先从查信息、改设置这类低风险任务开始**，涉及钱和删除的操作请自己盯着或亲手做（详见 §9）。

---

## 2. 它是怎么做到的

```text
          ┌──────────────────────────── 循环，直到 done() 或达到 max_steps ───────────────────────────┐
          ▼                                                                                         │
┌──────────────────┐   ┌──────────────────────────┐   ┌──────────────────────┐   ┌──────────────┐   │
│  手机（ADB）      │──▶│ 观察 Observation         │──▶│ 大模型 chat.completions│──▶│ 执行工具动作   │───┘
│  adb exec-out    │   │ · 截图 PNG (base64)      │   │ · tools=11 个函数     │   │ · 安全策略评估 │
│  screencap -p    │   │ · 界面元素树（编号+坐标） │   │ · 返回 tool_calls     │   │ · ADB 执行    │
│  uiautomator     │   │ · 前台应用 / 分辨率       │   └──────────────────────┘   └──────────────┘
│  dumpsys window  │   └──────────────────────────┘                                            ▲
└──────────────────┘                                                                           │
                              ┌─────────────────────────────────────────────────────────────────┘
                              │ 安全策略：敏感应用 → 拦截 ｜ 敏感操作 → 确认 ｜ 密码框 → 不代填
```

大模型每一轮会收到三样东西：

1. **当前截图**（PNG，原分辨率，坐标与真实屏幕一致）；
2. **界面元素清单**：来自 `uiautomator dump`，每个可见控件一行，带编号 `[n]`、文字/描述/资源 id、是否可点击/可输入/密码框，以及**点击中心坐标** `@(x,y)`（不可点击的文字会自动换算到它最近的可点击父容器中心）；
3. **之前动作的结果**（`OK: 已点击…` / `ERROR: …`）。

然后模型通过 **function calling** 从下面 11 个工具里挑一个调用：

| 工具 | 作用 |
| --- | --- |
| `tap(index \| x, y)` | 点击（优先传元素编号 `index`） |
| `tap_text(text, exact)` | 按文字 / 描述 / 资源 id 找元素并点击（最稳，推荐） |
| `long_press(index \| x, y, duration_ms)` | 长按 |
| `swipe(x1, y1, x2, y2, duration_ms)` | 精确滑动 |
| `scroll(direction, distance)` | 翻页滚动（`up`=手指上滑看下面内容…） |
| `input_text(text, clear)` | 向当前焦点输入框输入文字（`clear=true` 先清空） |
| `press_key(key)` | `home / back / recent / menu / enter / delete / tab / power / wake / sleep / volume_up / volume_down` |
| `open_app(app)` | 启动应用，支持常见中英文名（微信、设置、淘宝、Chrome…）或完整包名 |
| `open_url(url)` | 用系统浏览器打开链接 |
| `wait(seconds)` | 等页面加载 |
| `done(success, summary)` | 结束任务并汇报结果 |

更细的设计说明（上下文控制、错误处理、怎样加新工具）见 [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)。

---

## 3. 快速开始（5 分钟）

### 3.1 电脑准备

- **Python 3.9 及以上**（Windows / macOS / Linux 都行；Windows 用户直接 `python -m yyphone` 也不用装依赖）
- **adb（Android platform-tools）**：从 [Android 开发者官网](https://developer.android.com/tools/releases/platform-tools) 下载解压，把目录加进 `PATH`，或者设置环境变量 `YYPHONE_ADB` 指向 `adb` 可执行文件
  - Windows 常见位置 `C:\Users\<你>\platform-tools\adb.exe`、`C:\platform-tools\adb.exe` 会被自动找到
- （可选）`pip install pillow`：装了以后可以用 `--max-image-side` 把截图缩小后再发（省 token；默认不缩，避免截图坐标与真实屏幕坐标不一致）

### 3.2 手机准备

1. 设置 → 关于手机 → 连点「版本号」7 次，开启开发者选项；
2. 开发者选项 → 打开 **「USB 调试」**；
3. 用**能传数据的 USB 线**把手机连到电脑（有些线只能充电），手机解锁亮屏，弹窗里点 **「允许 USB 调试」**（勾选「始终允许」更省事）；
4. 用 `input tap` 模拟点击需要额外权限：**vivo / iQOO** 还要打开开发者选项里的 **「USB 调试（安全设置）」**（会要验证账号）；小米/OPPO 如有点击被拦，打开「USB 调试（安全设置）」或「USB 安装」类开关；华为鸿蒙如连不上请装华为手机助手授权；
5. 验证：电脑上运行 `adb devices -l`，能看到 `xxxxxxxx  device ...` 就通了（`unauthorized` = 手机上还没点允许；没有条目 = 线/驱动/开关问题）。

手机保持**解锁亮屏**，最好关掉自动锁屏（长时间任务时）。

### 3.3 安装

```bash
git clone https://github.com/DrFermion/yingying-phone-assistant.git
cd yingying-phone-assistant

# 方式 A：装成命令（推荐）
pip install -e .
yyphone --version

# 方式 B：不安装，直接以模块运行
python -m yyphone --version
```

### 3.4 配置 API

把 `.env.example` 复制为 `.env`，填入你的 Key（**DeepSeek 默认**，其余保持不动即可）：

```dotenv
YYPHONE_API_KEY=sk-你的DeepSeek密钥
YYPHONE_BASE_URL=https://api.deepseek.com
YYPHONE_MODEL=deepseek-flash
```

也支持直接用环境变量：`YYPHONE_API_KEY` / `YYPHONE_BASE_URL` / `YYPHONE_MODEL`，或标准的 `DEEPSEEK_API_KEY` / `OPENAI_API_KEY` + `OPENAI_BASE_URL`（见 §8）。

> `.env` 已被 `.gitignore` 忽略。建议放在项目目录下或 `~/.yyphone/.env`，或者启动前 `export`。**不要把 Key 填进命令行历史里。**

### 3.5 体检

```bash
yyphone doctor --ping
```

会检查：adb 路径 / 设备连接 / 型号与系统 / 屏幕分辨率 / 截图 / 界面元素树 / 中文输入支持 / API 配置，并（`--ping` 时）真的调一次模型验证连通：

```text
🩺 荧荧手机助手 · 体检
✅ adb: C:\Users\PC\platform-tools\adb.exe
   · 1234567890  [device]
✅ 设备 1234567890 已连接
✅ 手机型号: iQOO 10 Pro（Android 15），屏幕 1260x2800
✅ 截图正常: 412 KB，耗时 0.31s
✅ 界面元素树正常: 23 个元素，耗时 0.48s，当前应用 com.iyo.launcher
⚠️ 中文输入: 未检测到 ADBKeyboard（只输入英文/数字的话不用管）
✅ API Key: sk-1…cdef（来自 YYPHONE_API_KEY）
   Base URL: https://api.deepseek.com
   模型: deepseek-flash
✅ 模型连通: 回复「OK」，耗时 1.2s
```

### 3.6 开用

```bash
# 图形界面：任务输入框 + 实时手机画面 + 每一步在做什么
yyphone gui

# 一条命令跑完
yyphone run "打开设置，看电池电量"

# 对话模式：一句一句指挥
yyphone chat

# 先演练（只看屏幕和模型计划，不动手）—— 第一次玩强烈建议先跑这个
yyphone run "打开设置，把深色模式打开" --dry-run
```

常用参数（`run` / `chat` / `gui` 通用）：

| 参数 | 说明 |
| --- | --- |
| `--max-steps N` | 最多操作多少步（默认 30） |
| `--dry-run` | 演练模式：只观察 + 让模型说要做什么，不执行任何动作 |
| `--yes` / `-y` | 所有敏感操作自动确认（**不建议在陌生界面用**） |
| `--verbose` / `-v` | 显示模型思考过程（reasoning） |
| `--serial/-s <序列号>` | 多设备时指定设备 |
| `--save-shots <目录>` | 保存每一步的屏幕截图 |
| `--allow-sensitive` | 把银行/支付/2FA/密码管理器从「直接拦截」降为「逐次确认」 |
| `--model / --base-url / --api-key` | 临时覆盖 .env 配置 |
| `--env-file <路径>` | 指定 .env 文件 |

---

## 4. 图形界面长什么样

`yyphone gui` 打开的窗口：

- **顶部**：设备下拉框（自动 / 具体序列号，🔄 刷新）、当前模型与 Base URL
- **任务栏**：输入一句话 → `▶ 开始` / `■ 停止`；「自动确认敏感操作」「演练模式」两个开关
- **左侧**：📷 手机实时画面（每一步自动刷新）
- **右侧**：💭 模型思路 / ▶ 动作与结果 / 拦截与警告，实时滚动
- 需要你确认的操作会弹对话框（允许 / 不允许）；运行中随时可以点停止

> 没有装图形环境（如服务器/容器）时请用 `yyphone run`。

---

## 5. 中文输入（ADBKeyboard）

安卓的 `adb shell input text` **不支持中文**。要输入中文，需要在手机上装一个开源小输入法 **ADBKeyboard**（约 100 KB，作者 senzhk）：

```bash
# 下载并安装（手机连好后在电脑上执行）
curl -L -o ADBKeyboard.apk https://github.com/senzhk/ADBKeyBoard/raw/master/ADBKeyboard.apk
adb install ADBKeyboard.apk
```

装好后**不用手动切换**——助手要输入中文时会临时切换到这个输入法、发完广播再切回你原来的输入法（`ime list -s` 里能看到 `com.android.adbkeyboard/.AdbIME` 即识别成功，`yyphone doctor` 也会显示 ✅）。

- 只输入英文/数字/符号不需要它；
- 如果手机是 vivo/小米等不允许程序切换输入法，可以在开发者选项或系统里允许，或临时手动把输入法切成 ADBKeyboard。

---

## 6. 命令参考

```text
yyphone devices              列出已连接的设备
yyphone doctor [--ping]      体检（adb / 设备 / 截图 / 界面树 / 中文输入 / API 配置）
yyphone run "任务描述"        执行一个任务
yyphone chat                 对话模式（多轮指挥）
yyphone gui                  图形界面
yyphone screen [--save x.png] 查看当前屏幕的前台应用 + 元素清单（调试用）
yyphone tap X Y              手动点击坐标
yyphone swipe X1 Y1 X2 Y2    手动滑动 [--duration-ms 300]
yyphone key home|back|...    手动按键
```

退出码：`0` 成功；`1` 失败（未完成 / 配置有问题）；`130` 被 Ctrl+C 中断。

---

## 7. 输出怎么看

```text
🎯 任务: …                     任务开始
── 第 N 步 · 前台 包名 · 识别到 K 个元素 ──    本步观察
💭 …                           模型的思路（一句话）
▶ tap({"index": 2}) → OK: …    动作、参数、结果
⛔ 拦截: …                     安全策略阻断
⚠️ …                          提醒 / 需要确认的原因
🏁 done(success=True, summary=…) 结束
✅ 完成（X 秒，N 步）: … / ❌ 未完成（原因 …）: …
   tokens: 输入 / 输出 / 合计
```

常见 `stop_reason`（出现在“未完成”里）：

| stop_reason | 含义 | 怎么办 |
| --- | --- | --- |
| `done` | 模型调用了 `done` | 看 success 与 summary |
| `max_steps` | 步数用完了 | 加大 `--max-steps`，或把任务拆小、说得更具体 |
| `dry_run` | 演练模式按预期停在第一步 | 去掉 `--dry-run` 正式跑 |
| `cancelled` | 用户停止 / Ctrl+C | — |
| `provider_error` | API 调用失败（key、余额、网络） | 看错误信息；`yyphone doctor --ping` 复查 |
| `device_error` | 手机掉线 / 截图与界面树都拿不到 | 重新插好数据线、点亮解锁 |
| `no_done_tool` | 模型连续两轮只回文字不调工具 | 重试一次，或换个说法 |

单次任务每一步都会把当前截图 + 元素清单发给模型，大屏手机（如 1260×2800）一步大约 3–5 千 prompt tokens，一个 3–5 步的任务通常在 1–3 万 tokens 内。DeepSeek 下大约几厘钱。

---

## 8. 接入其他模型（OpenAI 兼容）

任何支持 **图片输入** 和 **function calling（工具调用）** 的 `/chat/completions` 接口都能用。改 `.env` 里三个变量即可：

```dotenv
YYPHONE_API_KEY=your-key
YYPHONE_BASE_URL=https://openrouter.ai/api/v1
YYPHONE_MODEL=google/gemini-2.5-flash
```

- Base URL 以 `/v1` 结尾就直接用；否则自动补 `/v1/chat/completions`
- 也兼容 `OPENAI_API_KEY` / `OPENAI_BASE_URL` / `OPENAI_MODEL` 与 `DEEPSEEK_API_KEY` / `DEEPSEEK_BASE_URL`（优先级：命令行参数 > `YYPHONE_*` > `DEEPSEEK_*` > `OPENAI_*`）
- 本地模型（vLLM / Ollama / LM Studio）同理：`YYPHONE_BASE_URL=http://localhost:11434/v1`，模型需要有视觉能力（如 `qwen2.5vl` 类）

模型能力要求：
1. 接受 `image_url`（base64 data URL）形式的图片消息；
2. 支持 `tools` / `tool_calls` 的 function calling（返回 `tool_calls` 且 `function.arguments` 是 JSON 字符串）。

不满足这两条的模型会在第一步报错或永远只回文字（`no_done_tool`）。

---

## 9. 安全与隐私

助手是在**你的手机**上点击，但它也可能点错，而且能看到手机屏幕上的内容（截图会发给你配置的模型 API）。因此内置了三层护栏（代码在 [`yyphone/safety.py`](yyphone/safety.py)）：

| 层 | 规则 | 触发后 |
| --- | --- | --- |
| ① 敏感应用拦截 | 银行、支付钱包（支付宝/云闪付/Google Pay/Apple…）、两步验证器（Google/Microsoft Authenticator 等）、密码管理器（1Password/Bitwarden 等）**整类 App 不自动操作** | 直接 `⛔ 拦截`，模型被要求停止并让你本人处理；`--allow-sensitive` 可降级为逐次确认 |
| ② 敏感操作确认 | 点击的目标含「支付 / 付款 / 转账 / 下单 / 购买 / 删除 / 卸载 / 恢复出厂 / 发送 / 发布 / 拨打 / pay / delete / send / checkout …」 | 命令行弹 `[y/N]`、GUI 弹对话框、`--yes` 自动同意、非交互模式（如 cron）下**当作拒绝** |
| ③ 密码框不代填 | 当前焦点是密码 / 支付密码 / 验证码 / PIN 类输入框（`password=true` 或提示文字含敏感词） | 永不输入，要求你本人来 |

另外：
- 任务描述里出现敏感词（转账、付款…）时开头会 `⚠️` 提醒；
- `--dry-run` 可以让你先看模型打算做什么而**什么都不执行**；
- 截图只发给你 `.env` 里配置的模型服务商；如果介意，换成本地模型；
- 想更严格：不要用 `--yes`，不要用 `--allow-sensitive`；敏感账号的手机单独用。

**做不到 / 请别依赖它做的事**：
- 不会绕过锁屏密码、图案；手机必须先解锁；
- 不会处理 2FA 验证码、登录密码；
- 开启 `FLAG_SECURE` 的页面（部分银行、视频 App）截图是黑的，只能靠元素树，元素树也没有就只能停下；
- 它不能替你判断“这笔钱该不该付”——带钱的界面请人盯着。

---

## 10. 已知限制

- **需要电脑连着手机（ADB）**：这是 USB 有线 / 已开启的无线调试方案，不是装在手机里的 App。电脑关机、线松了任务就停。
- **界面元素树不是万能**：Flutter / 游戏 / 自绘控件可能给不出有用元素，此时纯视觉模式靠模型按截图坐标点。实测纯视觉也能走完「桌面→设置→电池」这类 3 步任务，但复杂界面准确率不如有元素树；可以在 `yyphone screen` 里看当前界面元素树质量。
- **动态页面**：视频/动画页面 `uiautomator dump` 可能偶尔超时，工具会自动重试 3 次并回退 `--compressed` 模式，仍失败就只靠截图。
- **输入中文**依赖 ADBKeyboard（§5）。
- **坐标假设**：默认不缩图，元素坐标 = 截图坐标 = 真实屏幕坐标；只有手动 `--max-image-side` 缩图时，视觉坐标需要按原始 `屏幕: WxH` 换算（元素清单里的坐标永远是原始屏幕坐标）。
- 速度：每一步要等模型（DeepSeek 通常 1–3 秒）+ 截图 + dump（约 0.8 秒），3–5 步任务约 5–15 秒。

---

## 11. 开发与测试

```bash
# 单元测试：108 个用例（另有 2 个真 API 集成测试默认跳过），不需要手机、不需要网络（用假手机 + 脚本化模型）
python -m unittest discover -s tests -t . -v

# 真 API 集成测试（可选）：用一台「模拟手机」跑完整循环，需要 API Key 和 Pillow
YYPHONE_LIVE=1 python -m unittest tests.test_live_api -v
# Windows cmd:  set YYPHONE_LIVE=1 && python -m unittest tests.test_live_api -v
# PowerShell:   $env:YYPHONE_LIVE=1; python -m unittest tests.test_live_api -v
```

CI（GitHub Actions）在 Python 3.9 / 3.11 / 3.13 / 3.14 + Windows 上跑全部单元测试。

项目结构：

```text
yyphone/
  __main__.py     python -m yyphone 入口
  cli.py          命令行（devices / doctor / run / chat / gui / screen / tap / swipe / key）
  gui.py          tkinter 图形界面
  adb.py          ADB 设备层：截图、界面树、点击、滑动、输入（含中文 ADBKeyboard）、启动应用
  ui.py           uiautomator XML 解析 → 元素清单 → 给模型的文本 / 模糊查找 / 点击中心换算
  agent.py        PhoneAgent：观察 → 模型 → 工具执行 的循环、工具定义、系统提示词
  safety.py       三层安全策略（敏感应用 / 敏感词确认 / 密码框）
  provider.py     OpenAI 兼容 chat.completions 客户端（urllib，零依赖）+ 配置解析 + .env 加载
  errors.py       异常类型
tests/            单元测试（假设备 + 脚本化模型）+ 可选真 API 集成测试（test_live_api.py）
examples/         示例任务
docs/             架构说明
```

怎么加一个新工具（比如「发短信」）：在 `agent.py` 的 `TOOLS` 里加 schema → 在 `PhoneAgent._execute` 里加一个 `elif tool == "…"` 分支 → 在 `safety.py` 的 `CONFIRM_KEYWORDS` 里把它对应的按钮词加进确认名单 → 在 `tests/test_agent.py` 里加一个用例。详见 [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)。

---

## 12. 常见问题（FAQ）

**Q：`yyphone doctor` 说「没有检测到 ADB 设备」**
按顺序查：换一根能传数据的线、换电脑后置 USB 口 → 手机上「USB 调试」开着吗 → 有没有弹出「允许 USB 调试」对话框（下拉通知栏点开 USB 用途选「传输文件」一次）→ `adb kill-server && adb devices` → Windows 设备管理器里有没有带感叹号的 Android ADB Interface（有则更新驱动或装手机厂商官方助手）。vivo / iQOO 还可能需要「USB 调试（安全设置）」。

**Q：`unauthorized` / `offline`**
`unauthorized` = 手机上点「允许 USB 调试」（开发者选项里先「撤销 USB 调试授权」再插拔会重新弹窗）；`offline` = 重新插拔数据线，或 `adb kill-server && adb start-server`。

**Q：`yyphone doctor` 报 `找不到 adb`**
下载 platform-tools 解压，把目录加入 `PATH`，或在 `.env` 里写 `YYPHONE_ADB=C:\path\to\adb.exe`。

**Q：输入中文报错「需要先安装 ADBKeyboard」**
见 §5，装一次就好。

**Q：截图是黑的 / 截图为空**
该页面设置了 `FLAG_SECURE`（很多银行、视频、密码界面），系统禁止截屏。助手会用界面元素树继续，元素树也没有就会停在当前步并汇报。

**Q：模型总是回文字、不调工具，或者 `no_done_tool`**
换一个支持 function calling 的模型；或在任务里说清楚目标。DeepSeek 的 `deepseek-flash`、`deepseek-v4-pro` 实测都可（默认用 `deepseek-flash`）。

**Q：有没有办法不装东西直接跑？**
有：`python -m yyphone run "…"` 不需要 `pip install`，代码只用标准库。

**Q：一次任务大概花多少钱？**
一个 3–5 步的简单任务约 1–3 万 prompt tokens（大头是截图），DeepSeek 下大约几厘到几分钱。要看真实用量，命令结束会打印 tokens 统计；`--verbose` 可看模型思考过程。

---

## 13. English quickstart

**YingYing Phone Assistant** lets an LLM drive a real Android phone over ADB: it loops *screenshot + accessibility tree → call the model with tools → execute taps/swipes/typing/app launches → observe again* until the task is done. Zero third-party dependencies (Python 3.9+, stdlib only), works with DeepSeek by default and any OpenAI-compatible vision + function-calling endpoint.

```bash
git clone https://github.com/DrFermion/yingying-phone-assistant.git
cd yingying-phone-assistant
pip install -e .
cp .env.example .env        # put your YYPHONE_API_KEY (DeepSeek key by default)
yyphone doctor --ping       # checks adb, device, screenshot, UI dump, API connectivity
yyphone run "Open Settings, go to Battery and tell me the charge percentage"
yyphone gui                 # desktop UI: task box + live phone screen + action log
```

- Phone requirements: Developer options → USB debugging enabled (plus “USB debugging (Security settings)” on vivo/iQOO), unlocked screen, “Allow” the RSA dialog.
- Non-ASCII (e.g. Chinese) typing needs [ADBKeyboard](https://github.com/senzhk/ADBKeyBoard) installed on the phone (§5).
- Safety layers: banking / payment / 2FA / password-manager packages are blocked outright; risky labels (pay, delete, send, order…) require confirmation (`--yes` to auto-approve); password/OTP fields are never filled. Use `--dry-run` to preview without touching the phone, and `--allow-sensitive` to downgrade hard blocks to per-action confirmation.
- Tests: `python -m unittest discover -s tests -t .` (108 unit tests plus 2 opt-in live tests, no phone or network needed); `YYPHONE_LIVE=1 python -m unittest tests.test_live_api -v` runs two end-to-end tests against a simulated phone with the real API.

---

## 14. License

[MIT](LICENSE) © 2026 DrFermion
