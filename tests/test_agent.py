import json
import os
import unittest

from tests.helpers import ROOT, FakeClient, FakeDevice
from yyphone.agent import PhoneAgent, RunResult, maybe_downscale_png
from yyphone.provider import ChatResult, ProviderError, ToolCall
from yyphone.safety import SafetyPolicy
from yyphone.ui import parse_uiautomator_xml

SAMPLE_XML = open(os.path.join(ROOT, "tests", "sample_ui.xml"), encoding="utf-8").read()


def call(name, **args):
    return ChatResult(tool_calls=[ToolCall(id="call_" + name, name=name, arguments=json.dumps(args, ensure_ascii=False))])


def done(success=True, summary="完成"):
    return call("done", success=success, summary=summary)


class AgentTestBase(unittest.TestCase):
    def make(self, script, dev=None, **kwargs):
        self.device = dev or FakeDevice(SAMPLE_XML)
        self.client = FakeClient(script)
        opts = dict(max_steps=10, max_image_side=0)
        opts.update(kwargs)
        self.agent = PhoneAgent(self.device, self.client, **opts)
        return self.agent


class TestAgentFlow(AgentTestBase):
    def test_tap_text_then_done(self):
        self.make([call("tap_text", text="搜索"), done(True, "已点击搜索")])
        res = self.agent.run("点一下搜索")
        self.assertIsInstance(res, RunResult)
        self.assertTrue(res.success)
        self.assertEqual(res.stop_reason, "done")
        self.assertEqual(res.steps, 2)
        self.assertEqual(res.summary, "已点击搜索")
        self.assertIn(("tap", 170, 140), self.device.calls)
        self.assertEqual(res.usage, {})
        # 请求里带了任务描述和截图
        first_user = self.client.requests[0][1]
        self.assertEqual(first_user["role"], "user")
        kinds = [p["type"] for p in first_user["content"]]
        self.assertIn("image_url", kinds)
        text = "".join(p.get("text", "") for p in first_user["content"])
        self.assertIn("【任务】点一下搜索", text)
        self.assertIn("【第 1 步 · 当前屏幕】", text)
        self.assertIn("com.example.app", text)
        self.assertIn("confirm_pay" if False else "pay_btn", text)
        # 第二步请求里多了上一轮的 tool 结果
        second = self.client.requests[1]
        tool_msgs = [m for m in second if m.get("role") == "tool"]
        self.assertTrue(tool_msgs and "OK" in tool_msgs[0]["content"])

    def test_tap_by_index(self):
        dump = parse_uiautomator_xml(SAMPLE_XML)
        el = dump.best("设置")
        self.make([call("tap", index=el.index), done(True, "ok")])
        res = self.agent.run("点设置")
        self.assertTrue(res.success)
        self.assertEqual(res.actions[0]["tool"], "tap")
        self.assertIn(("tap", el.tap_center[0], el.tap_center[1]), self.device.calls)

    def test_tap_by_coordinates(self):
        self.make([call("tap", x=5000, y=-20), done(True, "ok")])
        res = self.agent.run("点右下角")
        self.assertTrue(res.success)
        self.assertIn(("tap", 1079, 0), self.device.calls)

    def test_tap_bad_index_reports_error_to_model(self):
        def bad_index(messages):
            return ChatResult(
                tool_calls=[ToolCall(id="c1", name="tap", arguments=json.dumps({"index": 999}))]
            )

        self.make([bad_index, done(True, "ok")])
        res = self.agent.run("点不存在的元素")
        self.assertTrue(res.success)
        self.assertEqual(self.device.calls, [])
        tool_msgs = [m for m in self.client.requests[1] if m.get("role") == "tool"]
        self.assertIn("ERROR", tool_msgs[0]["content"])
        self.assertIn("不存在", tool_msgs[0]["content"])

    def test_tap_text_not_found_lists_labels(self):
        self.make([call("tap_text", text="根本不存在的按钮"), done(False, "找不到")])
        res = self.agent.run("点不存在")
        self.assertFalse(res.success)
        self.assertEqual(self.device.calls, [])
        tool_msgs = [m for m in self.client.requests[1] if m.get("role") == "tool"]
        self.assertIn("找不到", tool_msgs[0]["content"])
        self.assertIn("搜索", tool_msgs[0]["content"])

    def test_long_press(self):
        self.make([call("long_press", x=200, y=300, duration_ms=1000), done(True, "ok")])
        res = self.agent.run("长按")
        self.assertTrue(res.success)
        self.assertIn(("long_press", 200, 300, 1000), self.device.calls)

    def test_swipe(self):
        self.make([call("swipe", x1=100, y1=200, x2=300, y2=1500, duration_ms=250), done(True, "ok")])
        res = self.agent.run("滑一下")
        self.assertTrue(res.success)
        self.assertIn(("swipe", 100, 200, 300, 1500, 250), self.device.calls)

    def test_scroll_up(self):
        self.make([call("scroll", direction="up", distance=0.5), done(True, "ok")])
        res = self.agent.run("往下翻")
        self.assertTrue(res.success)
        self.assertEqual(self.device.calls[0], ("swipe", 540, 1800, 540, 600, 400))

    def test_scroll_down(self):
        self.make([call("scroll", direction="down", distance=0.5, duration_ms=300), done(True, "ok")])
        self.agent.run("往上翻")
        self.assertEqual(self.device.calls[0], ("swipe", 540, 600, 540, 1800, 300))

    def test_scroll_horizontal(self):
        self.make([call("scroll", direction="left", distance=0.5), done(True, "ok")])
        self.agent.run("左滑")
        self.assertEqual(self.device.calls[0], ("swipe", 810, 1200, 270, 1200, 400))

    def test_scroll_bad_direction(self):
        self.make([call("scroll", direction="diagonal"), done(True, "ok")])
        self.agent.run("乱滚")
        self.assertEqual(self.device.calls, [])
        tool_msgs = [m for m in self.client.requests[1] if m.get("role") == "tool"]
        self.assertIn("ERROR", tool_msgs[0]["content"])

    def test_input_text(self):
        self.make([call("input_text", text="hello world"), done(True, "ok")])
        res = self.agent.run("输入 hello world")
        self.assertTrue(res.success)
        self.assertIn(("input_text", "hello world"), self.device.calls)

    def test_input_text_clear(self):
        self.make([call("input_text", text="新内容", clear=True), done(True, "ok")])
        self.agent.run("清空并输入")
        self.assertTrue(any(c[0] == "delete_chars" for c in self.device.calls))
        self.assertIn(("input_text", "新内容"), self.device.calls)

    def test_input_text_error_returns_to_model(self):
        class NoKbDevice(FakeDevice):
            def input_text(self, text):
                from yyphone.errors import DeviceError

                raise DeviceError("输入中文需要先安装 ADBKeyboard")

        dev = NoKbDevice(SAMPLE_XML)
        self.make([call("input_text", text="你好", clear=False), done(False, "没法输中文")], dev=dev)
        res = self.agent.run("输入你好")
        self.assertFalse(res.success)
        tool_msgs = [m for m in self.client.requests[1] if m.get("role") == "tool"]
        self.assertIn("ADBKeyboard", tool_msgs[0]["content"])

    def test_press_key(self):
        self.make([call("press_key", key="back"), done(True, "ok")])
        self.agent.run("按返回")
        self.assertIn(("press_key", "back"), self.device.calls)

    def test_open_app_alias(self):
        self.make([call("open_app", app="微信"), done(True, "ok")])
        res = self.agent.run("打开微信")
        self.assertTrue(res.success)
        self.assertIn(("launch", "com.tencent.mm"), self.device.calls)

    def test_open_app_package(self):
        self.make([call("open_app", app="com.android.settings"), done(True, "ok")])
        self.agent.run("打开设置包")
        self.assertIn(("launch", "com.android.settings"), self.device.calls)

    def test_open_app_unknown(self):
        self.make([call("open_app", app="不存在的应用xyz"), done(False, "找不到")])
        self.agent.run("打开不存在的应用")
        self.assertEqual(self.device.calls, [])
        tool_msgs = [m for m in self.client.requests[1] if m.get("role") == "tool"]
        self.assertIn("ERROR", tool_msgs[0]["content"])

    def test_open_app_fuzzy(self):
        dev = FakeDevice(SAMPLE_XML, packages=["com.example.music.player", "com.android.settings"])
        self.make([call("open_app", app="music"), done(True, "ok")], dev=dev)
        self.agent.run("打开 music")
        self.assertIn(("launch", "com.example.music.player"), dev.calls)

    def test_open_url(self):
        self.make([call("open_url", url="https://example.com/a"), done(True, "ok")])
        self.agent.run("打开网页")
        self.assertIn(("open_url", "https://example.com/a"), self.device.calls)

    def test_wait(self):
        self.make([call("wait", seconds=0.2), done(True, "ok")])
        res = self.agent.run("等一下")
        self.assertTrue(res.success)
        self.assertEqual(self.device.calls, [])

    def test_multiple_tool_calls_in_one_message(self):
        msg = ChatResult(
            tool_calls=[
                ToolCall(id="a", name="tap_text", arguments=json.dumps({"text": "搜索"})),
                ToolCall(id="b", name="press_key", arguments=json.dumps({"key": "back"})),
            ]
        )
        self.make([msg, done(True, "ok")])
        res = self.agent.run("连做两个动作")
        self.assertTrue(res.success)
        self.assertEqual(len(self.device.calls), 2)
        msgs = self.client.requests[1]
        tools_out = [m for m in msgs if m.get("role") == "tool"]
        self.assertEqual(len(tools_out), 2)

    def test_invalid_json_args(self):
        bad = ChatResult(tool_calls=[ToolCall(id="c1", name="tap", arguments="{not json")])
        self.make([bad, done(True, "ok")])
        res = self.agent.run("坏参数")
        self.assertTrue(res.success)
        self.assertEqual(self.device.calls, [])
        tool_msgs = [m for m in self.client.requests[1] if m.get("role") == "tool"]
        self.assertIn("ERROR", tool_msgs[0]["content"])

    def test_unknown_tool(self):
        self.make([call("fly_to_moon", speed=9), done(True, "ok")])
        res = self.agent.run("上天")
        self.assertTrue(res.success)
        tool_msgs = [m for m in self.client.requests[1] if m.get("role") == "tool"]
        self.assertIn("没有名为 fly_to_moon 的工具", tool_msgs[0]["content"])

    def test_text_only_reply_is_nudged_then_stops(self):
        self.make([ChatResult(content="我觉得应该先打开设置"), ChatResult(content="好了")])
        res = self.agent.run("随便")
        self.assertFalse(res.success)
        self.assertEqual(res.stop_reason, "no_done_tool")
        self.assertEqual(res.summary, "好了")
        self.assertEqual(len(self.client.requests), 2)
        nudges = [
            m for m in self.client.requests[1] if m.get("role") == "user" and isinstance(m.get("content"), str) and "系统提示" in m["content"]
        ]
        self.assertEqual(len(nudges), 1)

    def test_text_then_tool_recovers(self):
        self.make([ChatResult(content="我先点搜索"), call("tap_text", text="搜索"), done(True, "完成")])
        res = self.agent.run("点搜索")
        self.assertTrue(res.success)
        self.assertEqual(res.steps, 3)

    def test_max_steps(self):
        script = [call("tap_text", text="搜索") for _ in range(5)]
        self.make(script, max_steps=3)
        res = self.agent.run("点不停")
        self.assertFalse(res.success)
        self.assertEqual(res.stop_reason, "max_steps")
        self.assertEqual(res.steps, 3)
        self.assertEqual(len(self.device.calls), 3)

    def test_provider_error_stops_gracefully(self):
        self.make([ProviderError("API 返回 HTTP 401: bad key")])
        res = self.agent.run("任务")
        self.assertFalse(res.success)
        self.assertEqual(res.stop_reason, "provider_error")
        self.assertIn("401", res.summary)

    def test_empty_task(self):
        self.make([])
        res = self.agent.run("   ")
        self.assertFalse(res.success)
        self.assertEqual(res.stop_reason, "empty_task")

    def test_cancel(self):
        self.make([call("tap_text", text="搜索"), done(True, "x")])
        self.agent.on_event = lambda ev: self.agent.cancel() if ev.kind == "observe" else None
        res = self.agent.run("点搜索")
        self.assertEqual(res.stop_reason, "cancelled")
        self.assertEqual(self.device.calls, [])

    def test_device_failure(self):
        class BrokenDevice(FakeDevice):
            def ui_dump(self):
                raise RuntimeError("device offline")

        self.make([done(True, "x")], dev=BrokenDevice(SAMPLE_XML))
        res = self.agent.run("任务")
        self.assertEqual(res.stop_reason, "device_error")
        self.assertFalse(res.success)

    def test_screenshot_failure_still_works(self):
        dev = FakeDevice(SAMPLE_XML)
        dev.fail_screenshot = True
        self.make([call("tap_text", text="搜索"), done(True, "ok")], dev=dev)
        res = self.agent.run("点搜索")
        self.assertTrue(res.success)
        first = self.client.requests[0][1]
        text = "".join(p.get("text", "") for p in first["content"])
        self.assertIn("截图失败", text)
        kinds = [p["type"] for p in first["content"]]
        self.assertNotIn("image_url", kinds)

    def test_usage_accumulates(self):
        r1 = call("tap_text", text="搜索")
        r1.usage = {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}
        r2 = done(True, "ok")
        r2.usage = {"prompt_tokens": 150, "completion_tokens": 10, "total_tokens": 160}
        self.make([r1, r2])
        res = self.agent.run("点搜索")
        self.assertEqual(res.usage["total_tokens"], 280)
        self.assertEqual(res.usage["prompt_tokens"], 250)

    def test_events_emitted(self):
        events = []
        self.make([call("tap_text", text="搜索"), done(True, "ok")], on_event=events.append)
        self.agent.run("点搜索")
        kinds = [e.kind for e in events]
        self.assertIn("start", kinds)
        self.assertIn("observe", kinds)
        self.assertIn("action", kinds)
        obs = [e for e in events if e.kind == "observe"]
        self.assertTrue(obs[0].data.get("png"))
        self.assertEqual(obs[0].data.get("step"), 1)


class TestAgentSafety(AgentTestBase):
    def test_confirm_denied(self):
        asked = []

        def confirm(desc, reason):
            asked.append((desc, reason))
            return False

        self.make([call("tap_text", text="确认支付"), done(False, "用户取消")], confirm=confirm)
        res = self.agent.run("帮我付款")
        self.assertFalse(res.success)
        self.assertEqual(self.device.calls, [])
        self.assertEqual(len(asked), 1)
        self.assertIn("确认支付", asked[0][0])
        self.assertIn("支付", asked[0][1])
        tool_msgs = [m for m in self.client.requests[1] if m.get("role") == "tool"]
        self.assertIn("USER_DENIED", tool_msgs[0]["content"])

    def test_confirm_approved(self):
        self.make([call("tap_text", text="确认支付"), done(True, "ok")], confirm=lambda d, r: True)
        res = self.agent.run("付款")
        self.assertTrue(res.success)
        self.assertIn(("tap", 540, 2050), self.device.calls)

    def test_auto_confirm(self):
        self.make([call("tap_text", text="确认支付"), done(True, "ok")], auto_confirm=True)
        res = self.agent.run("付款")
        self.assertTrue(res.success)
        self.assertIn(("tap", 540, 2050), self.device.calls)

    def test_non_interactive_confirm_blocked(self):
        self.make([call("tap_text", text="确认支付"), done(False, "需要确认")])
        res = self.agent.run("付款")
        self.assertFalse(res.success)
        self.assertEqual(self.device.calls, [])
        tool_msgs = [m for m in self.client.requests[1] if m.get("role") == "tool"]
        self.assertIn("BLOCKED", tool_msgs[0]["content"])
        self.assertIn("非交互模式", tool_msgs[0]["content"])

    def test_blocked_package_open_app(self):
        dev = FakeDevice(SAMPLE_XML, packages=["com.eg.android.AlipayGphone", "com.android.settings"])
        self.make([call("open_app", app="支付宝"), done(False, "需要本人操作")], dev=dev)
        res = self.agent.run("打开支付宝")
        self.assertFalse(res.success)
        self.assertEqual(dev.calls, [])
        tool_msgs = [m for m in self.client.requests[1] if m.get("role") == "tool"]
        self.assertIn("BLOCKED", tool_msgs[0]["content"])
        self.assertIn("敏感应用", tool_msgs[0]["content"])

    def test_blocked_package_blocks_all_actions(self):
        dev = FakeDevice(SAMPLE_XML, package="com.icbc")
        self.make([call("tap_text", text="搜索"), done(False, "拦截")], dev=dev)
        res = self.agent.run("点搜索")
        self.assertFalse(res.success)
        self.assertEqual(dev.calls, [])

    def test_password_field_input_blocked(self):
        xml = (
            '<hierarchy><node text="" class="android.widget.FrameLayout" package="com.app" bounds="[0,0][1080,2400]">'
            '<node text="" resource-id="com.app:id/pwd" class="android.widget.EditText" package="com.app" '
            'content-desc="支付密码" password="true" focused="true" clickable="true" enabled="true" bounds="[100,500][900,580]"/>'
            "</node></hierarchy>"
        )
        dev = FakeDevice(xml, package="com.app")
        self.make([call("input_text", text="123456"), done(False, "需要本人输入")], dev=dev)
        res = self.agent.run("输入支付密码")
        self.assertFalse(res.success)
        self.assertEqual(dev.calls, [])
        tool_msgs = [m for m in self.client.requests[1] if m.get("role") == "tool"]
        self.assertIn("BLOCKED", tool_msgs[0]["content"])
        self.assertIn("密码", tool_msgs[0]["content"])

    def test_goal_keyword_warns(self):
        events = []
        self.make([done(True, "ok")], on_event=events.append)
        self.agent.run("帮我给张三转账 100 元")
        warns = [e for e in events if e.kind == "warn"]
        self.assertTrue(warns and "转账" in warns[0].text)

    def test_allow_sensitive_downgrade(self):
        dev = FakeDevice(SAMPLE_XML, packages=["com.eg.android.AlipayGphone"])
        policy = SafetyPolicy(block_sensitive=False)
        self.make([call("open_app", app="支付宝"), done(True, "ok")], dev=dev, policy=policy, confirm=lambda d, r: True)
        res = self.agent.run("打开支付宝")
        self.assertTrue(res.success)
        self.assertIn(("launch", "com.eg.android.AlipayGphone"), dev.calls)


class TestAgentDryRun(AgentTestBase):
    def test_dry_run_executes_nothing(self):
        events = []
        self.make([call("tap_text", text="搜索"), done(True, "不该到这")], dry_run=True, on_event=events.append)
        res = self.agent.run("点搜索")
        self.assertEqual(res.stop_reason, "dry_run")
        self.assertFalse(res.success)
        self.assertEqual(self.device.calls, [])
        actions = [e for e in events if e.kind == "action"]
        self.assertTrue(actions and "DRY-RUN" in actions[0].text)
        # 演练模式只让模型规划了第一步，没有第二步请求
        self.assertEqual(len(self.client.requests), 1)


class TestAgentHistory(AgentTestBase):
    def test_old_images_trimmed(self):
        script = [call("tap_text", text="搜索"), call("tap_text", text="搜索"), call("tap_text", text="搜索"), done(True, "ok")]
        self.make(script, keep_images=1)
        res = self.agent.run("点三次")
        self.assertTrue(res.success)
        last_req = self.client.requests[-1]
        user_msgs = [m for m in last_req if m.get("role") == "user" and isinstance(m.get("content"), list)]
        # 前两次的截图被换成了占位文字，只有最后一次带 image_url
        image_count = 0
        placeholder_count = 0
        for m in user_msgs:
            for p in m["content"]:
                if p.get("type") == "image_url":
                    image_count += 1
                if p.get("type") == "text" and "截图已省略" in p.get("text", ""):
                    placeholder_count += 1
        self.assertEqual(image_count, 1)
        self.assertEqual(placeholder_count, 3)

    def test_keep_images_two(self):
        script = [call("tap_text", text="搜索"), call("tap_text", text="搜索"), done(True, "ok")]
        self.make(script, keep_images=2)
        self.agent.run("点两次")
        last_req = self.client.requests[-1]
        image_count = sum(
            1
            for m in last_req
            if m.get("role") == "user" and isinstance(m.get("content"), list)
            for p in m["content"]
            if p.get("type") == "image_url"
        )
        self.assertEqual(image_count, 2)

    def test_shot_dir(self):
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            self.make([call("tap_text", text="搜索"), done(True, "ok")], shot_dir=td)
            self.agent.run("点搜索")
            files = os.listdir(td)
            self.assertEqual(sorted(files), ["step_001.png", "step_002.png"])


class TestMisc(unittest.TestCase):
    def test_downscale_without_pil_returns_same(self):
        from tests.helpers import make_png

        png = make_png()
        self.assertEqual(maybe_downscale_png(png, 0), png)
        # 无论有没有 Pillow，返回的都必须是 PNG 字节
        out = maybe_downscale_png(png, 10)
        self.assertTrue(out[:8] == b"\x89PNG\r\n\x1a\n")

    def test_tool_schemas_valid(self):
        from yyphone.agent import TOOLS

        names = set()
        for t in TOOLS:
            fn = t["function"]
            names.add(fn["name"])
            self.assertTrue(fn["description"])
            self.assertEqual(t["type"], "function")
            self.assertEqual(fn["parameters"]["type"], "object")
        self.assertIn("done", names)
        self.assertIn("tap", names)
        self.assertIn("tap_text", names)
        self.assertIn("input_text", names)
        self.assertEqual(len(names), len(TOOLS))

    def test_system_prompt_mentions_safety(self):
        from yyphone.agent import SYSTEM_PROMPT

        self.assertIn("done", SYSTEM_PROMPT)
        self.assertIn("密码", SYSTEM_PROMPT)


if __name__ == "__main__":
    unittest.main()
