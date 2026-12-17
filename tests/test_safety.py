import unittest

from tests.helpers import ROOT  # noqa: F401
from yyphone.safety import (
    RISK_BLOCK,
    RISK_CONFIRM,
    RISK_OK,
    SafetyPolicy,
    blocked_app_label,
    find_keyword,
)
from yyphone.ui import UIElement


class TestSafety(unittest.TestCase):
    def setUp(self):
        self.policy = SafetyPolicy()

    def test_blocked_packages(self):
        self.assertEqual(blocked_app_label("com.icbc"), "中国工商银行")
        self.assertEqual(blocked_app_label("com.icbc.im"), "中国工商银行")
        self.assertEqual(blocked_app_label("com.eg.android.AlipayGphone"), "支付宝")
        self.assertEqual(blocked_app_label("com.x8bit.bitwarden"), "Bitwarden")
        self.assertIsNone(blocked_app_label("com.tencent.mm"))
        self.assertIsNone(blocked_app_label(""))
        self.assertIsNone(blocked_app_label("com.android.settings"))

    def test_block_current_package(self):
        r = self.policy.assess("tap", {"x": 1, "y": 2}, package="com.icbc")
        self.assertEqual(r.level, RISK_BLOCK)
        self.assertIn("中国工商银行", r.reason)

    def test_block_open_app_target(self):
        r = self.policy.assess("open_app", {"app": "支付宝"}, package="com.android.launcher", target_package="com.eg.android.AlipayGphone")
        self.assertEqual(r.level, RISK_BLOCK)

    def test_allow_sensitive_downgrades_to_confirm(self):
        policy = SafetyPolicy(block_sensitive=False)
        r = policy.assess("tap", {"x": 1, "y": 2}, package="com.icbc")
        self.assertEqual(r.level, RISK_CONFIRM)

    def test_confirm_keywords(self):
        for label in ["确认支付", "立即购买", "删除", "发送消息", "Place order", "Delete account"]:
            r = self.policy.assess("tap_text", {"text": label}, package="com.app", target_label=label)
            self.assertEqual(r.level, RISK_CONFIRM, label)
        for label in ["设置", "搜索", "返回", "Refresh"]:
            r = self.policy.assess("tap_text", {"text": label}, package="com.app", target_label=label)
            self.assertEqual(r.level, RISK_OK, label)

    def test_ascii_keyword_word_boundary(self):
        # "call" 不应命中 "callback"
        self.assertIsNone(find_keyword("callback URL", ["call"]))
        self.assertEqual(find_keyword("Call now", ["call"]), "call")

    def test_password_input_blocked(self):
        pwd = UIElement(text="", desc="输入密码", cls="android.widget.EditText", password=True, focused=True, hint="支付密码")
        r = self.policy.assess("input_text", {"text": "123456"}, package="com.app", focused=pwd)
        self.assertEqual(r.level, RISK_BLOCK)
        r2 = self.policy.assess("input_text", {"text": "abc"}, package="com.app", focused=pwd)
        self.assertEqual(r2.level, RISK_BLOCK)

    def test_password_by_hint(self):
        el = UIElement(desc="", hint="短信验证码", cls="android.widget.EditText", focused=True)
        r = self.policy.assess("input_text", {"text": "1234"}, package="com.app", focused=el)
        self.assertEqual(r.level, RISK_BLOCK)
        self.assertIn("验证码", r.reason)

    def test_normal_input_ok(self):
        el = UIElement(desc="搜索", cls="android.widget.EditText", focused=True)
        r = self.policy.assess("input_text", {"text": "hello"}, package="com.app", focused=el)
        self.assertEqual(r.level, RISK_OK)

    def test_normal_tap_ok(self):
        r = self.policy.assess("tap", {"x": 1, "y": 2}, package="com.tencent.mm", target_label="搜索")
        self.assertEqual(r.level, RISK_OK)

    def test_open_url(self):
        self.assertEqual(self.policy.assess("open_url", {"url": "https://example.com"}).level, RISK_OK)
        self.assertEqual(self.policy.assess("open_url", {"url": "file:///sdcard/x"}).level, RISK_CONFIRM)

    def test_goal_keyword(self):
        self.assertEqual(self.policy.goal_keyword("帮我给张三转账 100 元"), "转账")
        self.assertIsNone(self.policy.goal_keyword("打开设置看看电池"))

    def test_blocked_package_never_ok(self):
        # 即使目标是普通动作，只要当前应用在敏感名单里也拦
        for tool in ("tap", "swipe", "press_key", "scroll", "input_text"):
            r = self.policy.assess(tool, {}, package="com.onepassword.android")
            self.assertEqual(r.level, RISK_BLOCK, tool)


if __name__ == "__main__":
    unittest.main()
