"""真 API 端到端测试（可选）：用一台「模拟手机」跑完整的 看屏幕→点按钮→读结果 循环。

需要：设置环境变量 YYPHONE_LIVE=1，并配好 YYPHONE_API_KEY（或 DEEPSEEK_API_KEY）；
      装了 Pillow 才能渲染模拟屏幕截图（没有 Pillow 时自动跳过）。

运行：YYPHONE_LIVE=1 python -m unittest tests.test_live_api -v
"""

import os
import unittest

from tests.helpers import ROOT  # noqa: F401
from yyphone.agent import PhoneAgent
from yyphone.provider import ChatClient, resolve_config
from yyphone.safety import SafetyPolicy
from yyphone.ui import parse_uiautomator_xml

W, H = 1080, 1920

try:
    from PIL import Image, ImageDraw, ImageFont

    _HAS_PIL = True
except Exception:  # pragma: no cover
    _HAS_PIL = False


def _font(size):
    for name in ("msyh.ttc", "simhei.ttf", "DejaVuSans.ttf", "Arial.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except Exception:
            continue
    return ImageFont.load_default()


def _node(text="", desc="", rid="", cls="android.widget.TextView", x1=0, y1=0, x2=0, y2=0, clickable=False, scrollable=False, enabled=True, package="com.android.settings"):
    return (
        '<node text="%s" resource-id="%s" class="%s" package="%s" content-desc="%s" '
        'checkable="false" checked="false" clickable="%s" enabled="%s" focusable="%s" focused="false" '
        'scrollable="%s" long-clickable="false" password="false" selected="false" bounds="[%d,%d][%d,%d]"/>'
        % (
            text,
            ("com.android.settings:id/" + rid) if rid else "",
            cls,
            package,
            desc,
            "true" if clickable else "false",
            "true" if enabled else "false",
            "true" if clickable else "false",
            "true" if scrollable else "false",
            x1,
            y1,
            x2,
            y2,
        )
    )


# 三个界面：桌面 → 设置 → 电池
SCREENS = {
    "home": {
        "title": "桌面",
        "elements": [
            dict(label="设置", desc="设置", x=(330, 420, 750, 600), clickable=True, cls="android.widget.TextView"),
            dict(label="相机", desc="相机", x=(80, 420, 400, 600), clickable=True, cls="android.widget.TextView"),
            dict(label="相册", desc="相册", x=(680, 420, 1000, 600), clickable=True, cls="android.widget.TextView"),
            dict(label="时钟", desc="时钟", x=(80, 660, 400, 840), clickable=True, cls="android.widget.TextView"),
        ],
        "title_text": "10:30",
    },
    "settings": {
        "title": "设置",
        "elements": [
            dict(label="电池", desc="", x=(80, 300, 1000, 420), clickable=True, cls="android.widget.TextView"),
            dict(label="显示", desc="", x=(80, 440, 1000, 560), clickable=True, cls="android.widget.TextView"),
            dict(label="声音", desc="", x=(80, 580, 1000, 700), clickable=True, cls="android.widget.TextView"),
            dict(label="存储", desc="", x=(80, 720, 1000, 840), clickable=True, cls="android.widget.TextView"),
            dict(label="返回", desc="返回", x=(30, 1700, 150, 1820), clickable=True, cls="android.widget.ImageView"),
        ],
    },
    "battery": {
        "title": "电池",
        "elements": [
            dict(label="电池电量 67%", desc="", x=(80, 300, 1000, 460), clickable=False, cls="android.widget.TextView"),
            dict(label="正在充电", desc="", x=(80, 480, 1000, 560), clickable=False, cls="android.widget.TextView"),
            dict(label="返回", desc="返回", x=(30, 1700, 150, 1820), clickable=True, cls="android.widget.ImageView"),
        ],
    },
}


def _xml_for(screen):
    pkg = "com.android.launcher" if screen == "home" else "com.android.settings"
    nodes = []
    for el in SCREENS[screen]["elements"]:
        x1, y1, x2, y2 = el["x"]
        nodes.append(
            _node(
                text=el["label"] if not el["desc"] else "",
                desc=el.get("desc", ""),
                cls=el["cls"],
                x1=x1,
                y1=y1,
                x2=x2,
                y2=y2,
                clickable=el["clickable"],
                package=pkg,
            )
        )
    return (
        '<hierarchy rotation="0"><node text="" class="android.widget.FrameLayout" package="%s" bounds="[0,0][%d,%d]">%s</node></hierarchy>'
        % (pkg, W, H, "".join(nodes))
    )


def _render(screen):
    bg = (10, 14, 24) if screen == "home" else (18, 22, 30)
    im = Image.new("RGB", (W, H), bg)
    d = ImageDraw.Draw(im)
    title = SCREENS[screen]["title"]
    d.text((60, 70), title, fill=(235, 240, 250), font=_font(64))
    if screen == "home":
        d.text((60, 1300), "10:30", fill=(200, 210, 225), font=_font(96))
    for el in SCREENS[screen]["elements"]:
        x1, y1, x2, y2 = el["x"]
        is_back = el["label"] == "返回"
        d.rounded_rectangle([x1, y1, x2, y2], radius=28 if not is_back else 18, fill=(38, 48, 66) if not is_back else (60, 70, 90))
        txt = el.get("desc") or el["label"]
        fs = 54 if not is_back else 30
        f = _font(fs)
        tb = d.textbbox((0, 0), txt, font=f)
        tw, th = tb[2] - tb[0], tb[3] - tb[1]
        d.text((x1 + (x2 - x1 - tw) // 2, y1 + (y2 - y1 - th) // 2 - 6), txt, fill=(235, 240, 250), font=f)
    import io

    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


class SimPhone:
    """一台只有三屏的模拟手机。"""

    def __init__(self):
        self.screen = "home"
        self.calls = []
        self.serial = "SIM-1"
        self._xml = {k: _xml_for(k) for k in SCREENS}
        self._png = {k: _render(k) for k in SCREENS} if _HAS_PIL else {}
        self._pkg = {"home": "com.android.launcher", "settings": "com.android.settings", "battery": "com.android.settings"}

    def window_size(self):
        return (W, H)

    def screenshot_bytes(self):
        return self._png[self.screen]

    def current_app(self):
        p = self._pkg[self.screen]
        return {"package": p, "activity": p + "/.Main", "window": p + "/.Main"}

    def ui_dump(self):
        return parse_uiautomator_xml(self._xml[self.screen])

    def _click_at(self, x, y):
        # 直接用 SCREENS 定义做命中测试（不依赖界面树，纯视觉模式也能正确模拟）
        hits = []
        for el in SCREENS[self.screen]["elements"]:
            if not el["clickable"]:
                continue
            x1, y1, x2, y2 = el["x"]
            if x1 <= x <= x2 and y1 <= y <= y2:
                hits.append(el)
        if not hits:
            return None
        hits.sort(key=lambda e: (e["x"][2] - e["x"][0]) * (e["x"][3] - e["x"][1]))
        label = hits[0].get("desc") or hits[0]["label"]
        if label == "设置":
            self.screen = "settings"
        elif label == "电池":
            self.screen = "battery"
        elif label == "返回":
            self.screen = "home" if self.screen == "settings" else "settings"
        return label

    def tap(self, x, y):
        self.calls.append(("tap", x, y))
        self._click_at(x, y)

    def swipe(self, *a, **k):
        self.calls.append(("swipe",) + a)

    def long_press(self, *a, **k):
        self.calls.append(("long_press",) + a)

    def press_key(self, key):
        self.calls.append(("press_key", key))
        if key == "home":
            self.screen = "home"
        elif key == "back":
            self.screen = {"home": "home", "settings": "home", "battery": "settings"}.get(self.screen, "home")

    def delete_chars(self, n):
        self.calls.append(("delete_chars", n))

    def input_text(self, text):
        self.calls.append(("input_text", text))

    def launch(self, app):
        self.calls.append(("launch", app))
        if app == "com.android.settings":
            self.screen = "settings"
        elif app == "com.android.launcher":
            self.screen = "home"

    def open_url(self, url):
        self.calls.append(("open_url", url))

    def list_packages(self):
        return ["com.android.settings", "com.android.launcher", "com.android.camera"]

    def adb_keyboard_ime(self):
        return None


LIVE = os.environ.get("YYPHONE_LIVE") == "1"


class SimPhoneNoUi(SimPhone):
    """没有界面元素树、只能靠视觉的模拟手机。"""

    def ui_dump(self):
        from yyphone.ui import UIDump

        return UIDump(elements=[], error="simulated: no ui tree")


@unittest.skipUnless(LIVE, "设置 YYPHONE_LIVE=1 才跑真 API 集成测试")
class TestLiveApi(unittest.TestCase):
    def test_fake_phone_end_to_end(self):
        if not _HAS_PIL:
            self.skipTest("没有 Pillow，无法渲染模拟屏幕")
        cfg = resolve_config()
        self.assertTrue(cfg.api_key, "缺少 API Key")
        phone = SimPhone()
        client = ChatClient(cfg.api_key, cfg.base_url, cfg.model)
        events = []
        agent = PhoneAgent(
            phone,
            client,
            policy=SafetyPolicy(),
            max_steps=10,
            on_event=events.append,
            verbose=True,
        )
        res = agent.run("打开设置，找到电池页面，告诉我电池电量是多少（百分比）")
        print("\n[LIVE] steps=%d stop=%s success=%s" % (res.steps, res.stop_reason, res.success))
        print("[LIVE] summary=" + res.summary)
        print("[LIVE] usage=%s" % res.usage)
        for ev in events:
            if ev.kind in ("action", "assistant", "error", "warn"):
                print("   %-9s %s" % (ev.kind, ev.text[:150]))
        print("[LIVE] calls=%s" % (phone.calls,))
        self.assertTrue(res.success, "模型没有成功完成任务: %s" % res.summary)
        self.assertIn("67", res.summary)
        self.assertGreaterEqual(res.steps, 2)
        self.assertLessEqual(res.steps, 10)
        self.assertTrue(res.usage.get("total_tokens", 0) > 0)

    def test_fake_phone_vision_only(self):
        """界面树为空时，模型必须只看截图也能点对地方。"""
        if not _HAS_PIL:
            self.skipTest("没有 Pillow，无法渲染模拟屏幕")
        cfg = resolve_config()
        self.assertTrue(cfg.api_key, "缺少 API Key")
        phone = SimPhoneNoUi()
        client = ChatClient(cfg.api_key, cfg.base_url, cfg.model)
        agent = PhoneAgent(phone, client, policy=SafetyPolicy(), max_steps=10, verbose=True)
        res = agent.run("打开设置，进入电池页面，告诉我电池电量是多少（百分比）")
        print("\n[LIVE-VISION] steps=%d stop=%s success=%s" % (res.steps, res.stop_reason, res.success))
        print("[LIVE-VISION] summary=" + res.summary)
        print("[LIVE-VISION] calls=%s" % (phone.calls,))
        self.assertTrue(res.success, "纯视觉模式没有完成: %s" % res.summary)
        self.assertIn("67", res.summary)
        self.assertGreaterEqual(len(phone.calls), 2)


if __name__ == "__main__":
    unittest.main()
