import os
import struct
import sys
import unittest
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def make_png(width=40, height=80, rgb=(30, 60, 90)) -> bytes:
    """生成一张很小的纯色 PNG（不依赖 Pillow）。"""
    raw = b"".join(b"\x00" + bytes(rgb) * width for _ in range(height))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


class FakeDevice:
    """假手机：记录所有调用，供 Agent 测试用。"""

    def __init__(self, xml, package="com.example.app", width=1080, height=2400, packages=None, png=None):
        self.xml = xml
        self.serial = "FAKE123"
        self.package = package
        self.width = width
        self.height = height
        self.calls = []
        self.packages = packages if packages is not None else ["com.android.settings", "com.tencent.mm", "com.example.app"]
        self.png = png if png is not None else make_png()
        self.fail_screenshot = False

    def window_size(self):
        return (self.width, self.height)

    def screenshot_bytes(self):
        if self.fail_screenshot:
            raise RuntimeError("截屏失败")
        return self.png

    def current_app(self):
        return {"package": self.package, "activity": self.package + "/.MainActivity", "window": ""}

    def ui_dump(self):
        from yyphone.ui import parse_uiautomator_xml

        return parse_uiautomator_xml(self.xml)

    def tap(self, x, y):
        self.calls.append(("tap", x, y))

    def swipe(self, x1, y1, x2, y2, duration_ms=300):
        self.calls.append(("swipe", x1, y1, x2, y2, duration_ms))

    def long_press(self, x, y, duration_ms=800):
        self.calls.append(("long_press", x, y, duration_ms))

    def press_key(self, key):
        self.calls.append(("press_key", key))

    def delete_chars(self, n):
        self.calls.append(("delete_chars", n))

    def input_text(self, text):
        self.calls.append(("input_text", text))

    def launch(self, app):
        self.calls.append(("launch", app))

    def open_url(self, url):
        self.calls.append(("open_url", url))

    def list_packages(self, third_party_only=False):
        return list(self.packages)

    def adb_keyboard_ime(self):
        return None


class FakeClient:
    """按脚本逐步返回 ChatResult / 异常。"""

    def __init__(self, script, model="fake-model"):
        self.script = list(script)
        self.model = model
        self.requests = []

    def chat(self, messages, tools=None, tool_choice=None, max_tokens=None, temperature=None, extra=None):
        import copy

        from yyphone.provider import ChatResult

        self.requests.append(copy.deepcopy(messages))
        if not self.script:
            return ChatResult(tool_calls=[], content="脚本用完了")
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        if callable(item):
            item = item(messages)
        if isinstance(item, ChatResult):
            return item
        return item
