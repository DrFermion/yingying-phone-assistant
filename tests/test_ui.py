import os
import unittest

from tests.helpers import ROOT  # noqa: F401
from yyphone.ui import UIDump, parse_uiautomator_xml

SAMPLE_XML = open(os.path.join(ROOT, "tests", "sample_ui.xml"), encoding="utf-8").read()


class TestUIParse(unittest.TestCase):
    def setUp(self):
        self.dump = parse_uiautomator_xml(SAMPLE_XML)

    def test_parse_counts_and_skips_invisible(self):
        self.assertEqual(len(self.dump.elements), 9)
        self.assertFalse(any("看不见的" in (e.text or "") for e in self.dump.elements))
        self.assertEqual(self.dump.package, "com.example.app")
        self.assertEqual([e.index for e in self.dump.elements], list(range(1, 10)))

    def test_fields(self):
        btn = self.dump.best("确认支付")
        self.assertIsNotNone(btn)
        self.assertTrue(btn.clickable)
        self.assertEqual(btn.tap_center, (540, 2050))
        self.assertEqual(btn.rid_short, "pay_btn")
        self.assertIn("com.example.app:id/pay_btn", btn.resource_id)

    def test_clickable_ancestor_center(self):
        # 子 TextView 不可点击，tap_center 应该落在可点击父容器中心
        hits = [e for e in self.dump.elements if e.text == "搜索" and not e.clickable]
        self.assertEqual(len(hits), 1)
        child = hits[0]
        self.assertEqual(child.tap_center, (170, 140))

    def test_find_maps_to_clickable_ancestor_center(self):
        best = self.dump.best("搜索")
        self.assertIsNotNone(best)
        self.assertEqual(best.text, "搜索")
        # 文字元素本身不可点击也没关系：tap_center 已经换算到可点击父容器中心
        self.assertEqual(best.tap_center, (170, 140))

    def test_find_prefers_clickable_when_text_equal(self):
        xml = (
            '<hierarchy><node text="" class="android.widget.FrameLayout" package="com.app" bounds="[0,0][1080,2400]">'
            '<node text="确定" class="android.widget.Button" package="com.app" clickable="true" enabled="true" bounds="[100,100][400,200]"/>'
            '<node text="确定" class="android.widget.TextView" package="com.app" clickable="false" enabled="true" bounds="[110,110][200,160]"/>'
            "</node></hierarchy>"
        )
        d = parse_uiautomator_xml(xml)
        self.assertTrue(d.best("确定").clickable)
        self.assertEqual(d.best("确定").index, 1)

    def test_find_fuzzy_partial(self):
        best = self.dump.best("支付")
        self.assertEqual(best.text, "确认支付")
        best2 = self.dump.best("返回")
        self.assertEqual(best2.desc, "返回")

    def test_find_exact(self):
        self.assertIsNotNone(self.dump.best("确认支付", exact=True))
        self.assertIsNone(self.dump.best("支付", exact=True))

    def test_disabled_penalized(self):
        # 精确匹配但不可用的按钮仍能被找到（分数略低）
        hits = self.dump.find("不可用按钮")
        self.assertTrue(hits and hits[0][1].enabled is False)

    def test_focused(self):
        f = self.dump.focused()
        self.assertIsNotNone(f)
        self.assertEqual(f.rid_short, "search_src_text")
        self.assertTrue(f.is_edit)

    def test_password_flag(self):
        pwd = self.dump.best("输入密码")
        self.assertTrue(pwd.password)

    def test_element_at_smallest(self):
        el = self.dump.element_at(70, 130)
        self.assertIsNotNone(el)
        self.assertEqual(el.text, "搜索")
        self.assertFalse(el.clickable)  # 命中的是最小的子 TextView
        self.assertEqual(el.tap_center, (170, 140))  # 点击中心落在可点击父容器上
        self.assertIsNone(self.dump.element_at(5, 5))

    def test_parent_without_text(self):
        el = self.dump.element_at(50, 110)  # 只在可点击父容器里
        self.assertIsNotNone(el)
        self.assertTrue(el.clickable)
        self.assertEqual(el.text, "")

    def test_prompt_text(self):
        text = self.dump.to_prompt_text()
        self.assertIn("[1]", text)
        self.assertIn("确认支付", text)
        self.assertIn("可点击", text)
        self.assertIn("search_src_text", text)

    def test_prompt_text_truncates(self):
        text = self.dump.to_prompt_text(max_chars=200)
        self.assertIn("省略", text)

    def test_parse_broken(self):
        d = parse_uiautomator_xml("not xml")
        self.assertEqual(d.elements, [])
        self.assertTrue(d.error)
        d2 = parse_uiautomator_xml("<hierarchy><node bounds='bad'/></hierarchy>")
        self.assertEqual(d2.elements, [])

    def test_get(self):
        self.assertEqual(self.dump.get(1).index, 1)
        self.assertIsNone(self.dump.get(999))


if __name__ == "__main__":
    unittest.main()
