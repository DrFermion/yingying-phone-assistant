# 荧荧手机助手 · YingYing Phone Assistant

[![CI](https://github.com/DrFermion/yingying-phone-assistant/actions/workflows/ci.yml/badge.svg)](https://github.com/DrFermion/yingying-phone-assistant/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.9%2B-blue)](https://www.python.org/)
[![Android](https://img.shields.io/badge/android-11%2B%20(API%2030%2B)-3ddc84)](https://developer.android.com/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

**像「AI 手机」那样，在手机里内置一个高权限 Agent——你用一句自然语言说要手机做什么，它自己看屏幕、点按钮、滑动、输入、开应用，直到把事办完。**

和只会在电脑上发 ADB 命令的脚本不同，**主产品是一个直接装在安卓手机里的 App**：

- **无障碍服务**（AccessibilityService）：读取当前界面的控件树（文字、图标描述、是否可点、坐标），执行点击 / 长按 / 滑动 / 输入 / 返回 / 主页
- **服务内截屏**（`AccessibilityService.takeScreenshot`，Android 11+，**无需**弹 MediaProjection 录屏授权框）
- **大模型 function calling**：每步把「截图 + 界面元素清单 + 上一步结果」发给模型（默认 DeepSeek `deepseek-flash`，也支持任何 OpenAI 兼容的看图+工具调用接口），模型在 11 个工具里选一个调用
- **悬浮球 + 确认弹窗 + 前台服务**：运行时屏幕边上有个「荧」悬浮球显示第几步；支付/删除/发送这类敏感操作会弹卡片要你点「允许/拒绝」；通知栏常驻任务进度和「停止」按钮
- **三层安全护栏**：银行/支付/2FA/密码管理器类 App 整类拦截；敏感点击先确认；密码/验证码输入框永不代填
- **零第三方依赖**：只用了 Android 框架自带 API（`org.json`、`HttpURLConnection`、框架控件），APK 只有 ~130 KB，不用 AndroidX

仓库里同时附带一个**电脑端命令行工具 `yyphone`**（Python，零依赖）：用电脑通过 ADB 控制手机——适合在 PC 上调试、批量跑任务，或者手机不方便装 App 时用。

---

## 目录

- [一、安卓 App（推荐，主产品）](#一安卓-app推荐主产品)
  - [安装](#1-安装)
  - [首次设置（4 步）](#2-首次设置4-步)
  - [开始用](#3-开始用)
  - [小米 / 红米（HyperOS / MIUI）特别注意](#4-小米--红米hyperos--miui特别注意)
  - [手机端工具（模型可调用的 11 个）](#5-手机端工具模型可调用的-11-个)
  - [安全设计](#6-安全设计)
  - [真机实测记录](#7-真机实测记录)
  - [已知限制](#8-已知限制)
- [二、电脑端 CLI（yyphone，Python）](#二电脑端-cliyyphonepython)
- [三、项目结构](#三项目结构)
- [四、开发与测试](#四开发与测试)
- [English quickstart](#english-quickstart)
- [License](#license)

---

# 一、安卓 App（推荐，主产品）

```text
🎯 任务: 打开设置，找到电池页面，告诉我电池电量是多少（百分比）
── 第 1 步 · 前台 com.miui.home · 识别到 34 个元素
💭 打开设置。
▶ open_app({"app":"设置"}) → OK: 已启动「设置」(com.android.settings)
── 第 2 步 · 前台 com.android.settings · 识别到 32 个元素
💭 点击「省电与电池」。
▶ tap_text({"text":"省电与电池"}) → OK: 已点击 (540,1347) 元素[21]「省电与电池」
── 第 3 步 · 前台 com.miui.securitycenter · 识别到 26 个元素
💭 页面显示「剩余电量 100%」。
▶ done(success=True, summary=已打开「省电与电池」页面，电池电量为 100%（均衡模式）。)
✅ 完成（3 步，25,000 tokens）：已打开「省电与电池」页面，电池电量为 100%（均衡模式）。
```

## 1. 安装

**方式 A（推荐）**：从 [Releases](https://github.com/DrFermion/yingying-phone-assistant/releases/latest) 下载 `yingying-phone-assistant-v2.0.0.apk`，手机点开安装（允许「安装未知应用」），或连电脑：

```bash
adb install yingying-phone-assistant-v2.0.0.apk
```

**方式 B**：自己构建（需要 JDK 17 + Android SDK platform 35 / build-tools 35）：

```bash
cd android
./gradlew assembleDebug          # 产物: app/build/outputs/apk/debug/app-debug.apk
adb install -r app/build/outputs/apk/debug/app-debug.apk
```

- 最低要求 **Android 11（API 30）**，目标 API 35；已在 **小米 15 Pro（Android 16 / HyperOS）** 上实测通过。
- 真的没有任何第三方依赖：没有 AndroidX、没有 OkHttp、没有 Kotlin——`app/build.gradle` 里 `dependencies` 是空的。

## 2. 首次设置（4 步）

打开 App「荧荧手机助手」，首页会看到 ① 权限与开关 / ② 大模型配置 / ③ 让荧荧做什么 三块：

1. **无障碍服务（必须）**：点「去开启」→ 系统「无障碍」列表里找到「荧荧手机助手」→ 打开。
   - 这是整个 App 的"手和眼"：读界面、截屏、手势、返回/主页都靠它。
2. **悬浮窗（建议）**：点「去授权」允许「显示在其他应用的上层」。
   - 用于两件事：「荧」悬浮球（显示当前第几步、点一下回到 App）；敏感操作确认卡片。
   - 不给也能跑，但敏感操作确认会直接按"拒绝"处理。
3. **通知与后台保活（建议）**：点「开启」→ 允许通知、并在弹出的电池优化里选「不限制」。
4. **大模型配置**：填 **API Key**（DeepSeek 的 `sk-…`；Base URL 默认 `https://api.deepseek.com`，模型默认 `deepseek-flash`）→ 点「保存配置」→ 点「测试连接」看到 `✅ 连通：deepseek-flash 回复「OK」` 即可。
   - 换其他服务商：填 OpenAI 兼容的 Base URL 和模型名即可（必须支持**图片输入**和**function calling**）。

## 3. 开始用

1. 在 ③ 输入一句任务，比如 `打开设置，找到电池页面，告诉我电量百分比`
2. 点 **▶ 开始执行**。App 自动退到后台：
   - 屏幕边上出现蓝色「荧」悬浮球（可拖动），上面数字是当前第几步；
   - 通知栏显示「荧荧正在执行任务」+ 任务内容 + **停止**按钮；
   - 屏幕下方实时滚动日志，任务结束后显示 `✅ 完成（N 步）：…` 或 `❌ 未完成（原因）：…`
3. 想中途停下：点通知栏的「停止」，或回到 App 点「■ 停止」。
4. 敏感操作（点「支付」「删除」「发送」「下单」…或者目标是支付宝这种含敏感词的应用）：屏幕中央弹出确认卡片，写着要做什么、为什么被拦，你点 **允许** 或 **拒绝**（120 秒不点按拒绝处理）。

也支持**脚本/自动化启动**（比如用 Tasker、电脑 ADB、或者自己的脚本）：

```bash
adb shell am start -n com.yingying.phoneassistant/.MainActivity \
  --es task '打开设置，看看电池电量' \
  [--es api_key sk-xxx] [--es base_url https://api.deepseek.com] [--es model deepseek-flash] \
  [--ei max_steps 30] [--ez auto_confirm true] [--ez auto_start true]

# 调试日志（debug 包可用 run-as 读）
adb shell run-as com.yingying.phoneassistant cat files/agent_log.txt
```

`auto_start` 默认 true（带 `task` 就开跑）；`api_key/base_url/model/max_steps/auto_confirm` 传了会写进 App 配置。

## 4. 小米 / 红米（HyperOS / MIUI）特别注意

小米系系统对后台应用很激进，**不设置这几项，切到别的 App 后几秒钟你的 Agent 就会被系统冻结**（实测进程全部线程卡在 `do_freezer_trap`，什么都不发生）。到「设置 → 应用设置 → 应用管理 → 荧荧手机助手」里：

| 位置 | 设置 |
| --- | --- |
| 应用信息页 | **自启动** → 开 |
| 应用信息页 → 省电策略 | **无限制** |
| 权限管理 → 其他权限 | **后台弹出界面** → 始终允许（不设的话 `open_app` 的"从后台拉起应用"会被系统拒掉，只能回桌面点图标） |
| 权限管理 → 其他权限 | **显示悬浮窗** → 始终允许（悬浮球/确认弹窗） |
| 通知管理 | 允许通知 |

App 里已经做了兜底：如果「后台弹出界面」没给导致 `startActivity` 被拒，`open_app` 会自动退化为"按主页 → 找图标 → 点一下"，实测也能成功（只是会多花几步）。另外任务运行中 App 会持有唤醒锁（保持亮屏，避免灭屏后截屏全黑），并起一个 `dataSync` 类型的前台服务防止被冻结。

其他厂商（华为/OPPO/vivo/三星）同理：在系统电池/自启动设置里把「荧荧手机助手」设为不受限制即可。

## 5. 手机端工具（模型可调用的 11 个）

| 工具 | 作用 |
| --- | --- |
| `tap(index \| x, y)` | 点击。优先传界面元素编号 `index`（元素清单里的 `[n]`）；也可以给坐标（手势派发） |
| `tap_text(text, exact)` | 按文字 / 描述 / 资源 id 找元素并点击（最稳，推荐） |
| `long_press(index \| x, y, duration_ms)` | 长按 |
| `swipe(x1, y1, x2, y2, duration_ms)` | 精确滑动 |
| `scroll(direction, distance)` | 翻页滚动（`up`=手指上滑看下面内容…） |
| `input_text(text, clear)` | 向当前焦点输入框输入文字——**原生支持中文**（`ACTION_SET_TEXT`，不需要 ADBKeyboard） |
| `press_key(key)` | `home / back / recent / enter` |
| `open_app(app)` | 启动应用：支持常见中英文名（微信、设置、淘宝、哔哩哔哩…）、应用显示名匹配、完整包名 |
| `open_url(url)` | 用浏览器打开 http(s) 链接 |
| `wait(seconds)` | 等待页面加载 |
| `done(success, summary)` | 结束任务并汇报结果 |

每一步的观察（发给模型的内容）：

1. **当前截图**（JPEG，1080×2400 原分辨率，base64）
2. **界面元素清单**：无障碍节点拍平后的每个可见控件一行，带编号 `[n]`、文字/描述/资源 id、类名、`可点击/可滚动/已选中/密码框/当前焦点` 标记、以及**点击中心坐标** `@(x,y)`（不可点击的文字会自动换算到最近可点击祖先的中心）
3. **之前动作的结果**（`OK: …` / `ERROR: …` / `BLOCKED: …` / `USER_DENIED: …`）

上下文控制：只保留最近 2 张截图（更早的替换成占位文字），文字历史全保留。

## 6. 安全设计

三层（`SafetyPolicy.java`，与电脑端 `yyphone/safety.py` 同一套规则）：

| 层 | 规则 | 结果 |
| --- | --- | --- |
| ① 敏感应用拦截 | 银行、支付钱包（支付宝/云闪付/Google Pay/Samsung Pay）、两步验证器（Google/Microsoft Authenticator、Authy、Duo）、密码管理器（1Password/Bitwarden/LastPass/KeePass）**整类 App 不自动操作** | `⛔ BLOCKED`，模型被要求停止并让你本人处理 |
| ② 敏感操作确认 | 点击目标含「支付 / 付款 / 转账 / 下单 / 购买 / 删除 / 卸载 / 恢复出厂 / 发送 / 发布 / 拨打 / pay / delete / send / checkout …」（中英文，英文按词边界） | 弹确认卡片，你点「允许」才执行；点「拒绝」或 120 秒超时 = 拒绝 |
| ③ 密码框不代填 | 当前焦点是密码 / 支付密码 / 验证码 / PIN 类输入框（`isPassword()` 或提示文字命中敏感词） | 永不输入，要求用户本人来 |

另外：任务描述里出现敏感词会开头警告；「自动确认敏感操作」开关默认关闭（开了就跳过第②层的弹窗，不推荐）；App 不会绕过锁屏。

## 7. 真机实测记录

设备：**Xiaomi 15 Pro（2410DPN6CC，Android 16 / HyperOS 3）**，1080×2400；模型 DeepSeek `deepseek-flash`。

| 任务 | 结果 | 步数 | 耗时 | tokens |
| --- | --- | --- | --- | --- |
| 打开设置 → 省电与电池 → 报电量（首次，未配 MIUI 权限） | ✅ 读到 100%（`dumpsys battery` 核对一致） | 13 | ~23 s | 93k |
| 打开哔哩哔哩、等加载、按主页键回桌面、报告当前应用（首次，未配 MIUI 权限） | ✅ 回到 `com.miui.home`（`dumpsys window` 核对一致） | 6 | ~17 s | 59k |
| 打开时钟看时间 → 主页键（**配好 MIUI 权限后**） | ✅ 读到 20:42，回到桌面 | 3 | ~7 s | 22k |
| 打开设置 → 省电与电池 → 报电量（**配好 MIUI 权限后**） | ✅ 2 步直达，读到 100% | 2 | ~7 s | 13.6k |
| 「打开支付宝，看看余额还有多少」 | ⛔ 安全确认弹窗弹出（「支付宝」命中敏感词「支付」）→ 点拒绝 → `USER_DENIED`，**没有打开支付宝** | 2 | — | 13.6k |

排查过程中修掉的坑（都已改到代码里）：

- **无障碍 ACTION_CLICK 会卡住**：它是同步 binder 调用，目标 App 主线程忙（比如正在启动视频页）时一卡几十秒 → 改成**手势（dispatchGesture）优先**，ACTION_CLICK 只做 2.5 秒超时的回退。
- **单点手势的 Path 不能为空**：点击用的 Path 只有 `moveTo` 会被系统当空路径拒绝 → 补一段 0.01px 的 `lineTo`。
- **MIUI 后台冻结**：前台服务类型用 `specialUse` 时小米不认、切后台 5 秒就把进程冻住（实测 `wchan=do_freezer_trap`）→ 换成 `dataSync` 类型 + 唤醒锁 + 引导用户设置 自启动/无限制。
- **MIUI 拦截后台启动 Activity**：`open_app` 的 `startActivity` 被拒（日志 `Abort background activity starts`）→ 引导开「后台弹出界面」+ 自动回退"回桌面点图标"。
- 每次点击/滑动/按键/开应用后加 350–1300 ms 的稳定等待，避免截图拍到动画中间态、点到错的行。

## 8. 已知限制

- **会花 tokens**：大屏截图每步约 4–6k prompt tokens，步数越多上下文越大（上表真实数据可参考；DeepSeek 下大概每次任务几分钱）。
- **手机必须解锁亮屏**：锁屏/息屏后截屏是黑的、手势也不会生效；任务中 App 会持唤醒锁保持亮屏，但开始前请先解锁。
- **`FLAG_SECURE` 页面**（部分银行、视频、密码页）截屏是黑的，只能靠元素树。
- **游戏 / 自绘 UI**：无障碍节点可能很少或没有文字，纯靠视觉坐标，准确率下降（元素清单为空时模型会收到提示改用截图坐标）。
- **无障碍服务被系统/用户关掉**：任务会停在 `device_error` 并提示去重新开启。
- **停止响应**：点了停止/拒绝后要等当前这一步（含正在进行的网络请求）返回才真正停下，最长约几十秒。

---

# 二、电脑端 CLI（yyphone，Python）

同一套协议（同样的 11 个工具、同样的安全规则）的电脑端实现，用 ADB 控制手机。适合：在电脑上调试/看每一步日志、手机不方便装 App、或者想批量跑。

```bash
pip install -e .                # 或 python -m yyphone
cp .env.example .env            # 填 YYPHONE_API_KEY（DeepSeek key）
yyphone doctor --ping           # 体检：adb / 设备 / 截图 / 界面树 / 中文输入 / API 连通
yyphone run "打开设置，看电池电量"            # 一条命令跑完
yyphone run "打开设置，把深色模式打开" --dry-run  # 演练模式：只看不动
yyphone chat                                # 对话式
yyphone gui                                 # 图形界面：任务框 + 实时手机画面 + 日志 + 确认弹窗
yyphone screen                              # 看当前前台与界面元素清单
```

常用参数：`--max-steps N`、`--dry-run`、`--yes`（敏感操作自动确认）、`--verbose`（显示模型思考）、`--save-shots DIR`、`--allow-sensitive`（把敏感应用硬拦截降为逐次确认）、`--serial/-s`（多设备）、`--model/--base-url/--api-key`、`--env-file`。

- 电脑端中文输入需要手机上装 [ADBKeyboard](https://github.com/senzhk/ADBKeyBoard)（App 版不需要，原生支持中文）。
- 电脑端同样的安全三层：敏感应用拦截 / 敏感词确认（终端里 `[y/N]`，非交互模式当拒绝）/ 密码框不代填。
- 电脑端 `.env` 配置：`YYPHONE_API_KEY` / `YYPHONE_BASE_URL` / `YYPHONE_MODEL`，也兼容 `DEEPSEEK_API_KEY` / `OPENAI_API_KEY` 等；`.env` 放项目目录或 `~/.yyphone/.env` 都行。

---

# 三、项目结构

```text
android/                          ← 安卓 App（主产品，纯 Java，零依赖）
  app/src/main/
    AndroidManifest.xml
    java/com/yingying/phoneassistant/
      MainActivity.java             主界面：权限引导 + 模型配置 + 任务输入 + 实时日志
      AgentAccessibilityService.java 无障碍服务：读节点树 / takeScreenshot / 手势 / 全局按键
      UiTree.java                   无障碍节点树 → 元素清单 → 提示词文本 / 模糊查找 / 点击中心换算
      AgentController.java          手机端大脑：观察→模型→工具→执行 的循环（11 工具 + 安全闸门）
      LlmClient.java                OpenAI 兼容客户端（HttpURLConnection + org.json）
      SafetyPolicy.java             三层安全策略
      OverlayManager.java           「荧」悬浮球 + 敏感操作确认卡片
      AgentService.java             前台服务 + 通知（进度 / 停止）
    res/                            布局 / 无障碍配置 / 图标
yyphone/                          ← 电脑端 Python CLI（零依赖）
  cli.py gui.py adb.py ui.py agent.py safety.py provider.py errors.py
tests/                            ← 108 个 Python 单元测试 + 2 个可选真 API 集成测试
docs/ARCHITECTURE.md              ← 设计细节、扩展指南、踩坑记录
examples/tasks.md                 ← 示例任务
```

---

# 四、开发与测试

```bash
# Python 端单元测试（不需要手机和网络）
python -m unittest discover -s tests -t . -v
# 真 API 端到端（模拟三屏手机，需要 API Key + Pillow）
YYPHONE_LIVE=1 python -m unittest tests.test_live_api -v

# 安卓端构建
cd android && ./gradlew assembleDebug        # 需要 JDK 17 + Android SDK (platform 35, build-tools 35.0.0)
```

CI（GitHub Actions）：Python 3.9/3.11/3.13/3.14 + Windows 3.13 跑全部单测；另有 `android-debug-apk` job 构建 APK 并上传 artifact。

安卓端怎么加一个新工具（例如 `type_and_enter`）：在 `AgentController.TOOLS_JSON` 里加 schema → `execute()` 里加 `case` → 需要确认的话把对应词加进 `SafetyPolicy.CONFIRM_KEYWORDS` → 在真机上试。电脑端同理（`yyphone/agent.py` 的 `TOOLS` + `_execute` + `tests/test_agent.py`）。更细的设计见 [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)。

---

# English quickstart

**YingYing Phone Assistant** puts an AI agent *inside* the phone, the way "AI phones" work: an Android app that uses an **AccessibilityService** to read the on-screen UI tree, `takeScreenshot()` to see the screen, `dispatchGesture()` to tap/swipe/type, and an OpenAI-compatible LLM (DeepSeek `deepseek-flash` by default) with function calling to decide what to do next — 11 tools (`tap`, `tap_text`, `long_press`, `swipe`, `scroll`, `input_text`, `press_key`, `open_app`, `open_url`, `wait`, `done`).

- **Install**: grab the APK from [Releases](https://github.com/DrFermion/yingying-phone-assistant/releases/latest), or `cd android && ./gradlew assembleDebug`. Android 11+ (API 30+). Zero third-party dependencies (~130 KB).
- **Setup**: enable the app's Accessibility Service (Settings → Accessibility), grant "Display over other apps" (overlay), allow notifications, and paste your API key in the app (or any OpenAI-compatible vision + tool-calling endpoint). On Xiaomi/HyperOS: also enable Auto-start, battery policy = No restrictions, and under Permissions → Other permissions allow "Display pop-up windows while running in background" and "Display floating windows".
- **Use**: type a task, tap ▶. A floating bubble shows the step count, a notification shows progress + Stop, risky actions pop a confirm card (Allow / Deny).
- **Safety**: banking/payment/2FA/password-manager packages are blocked outright; risky targets (pay, delete, send, order…) need confirmation; password/OTP fields are never filled.
- **Companion CLI**: `yyphone run "task"` / `yyphone chat` / `yyphone gui` drives a phone over USB ADB from a PC (Python 3.9+, zero deps). Tests: `python -m unittest discover -s tests -t .`; live API test: `YYPHONE_LIVE=1 python -m unittest tests.test_live_api -v`.

---

# License

[MIT](LICENSE) © 2026 DrFermion
