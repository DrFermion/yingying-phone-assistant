"""解析 Android uiautomator 导出的界面 XML，给大模型一份「元素清单」。"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

_BOUNDS_RE = re.compile(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]")


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip()).lower()


@dataclass
class UIElement:
    """界面上的一个可见控件。"""

    index: int = 0
    text: str = ""
    desc: str = ""
    resource_id: str = ""
    cls: str = ""
    package: str = ""
    bounds: Tuple[int, int, int, int] = (0, 0, 0, 0)
    clickable: bool = False
    long_clickable: bool = False
    checkable: bool = False
    checked: bool = False
    enabled: bool = True
    focusable: bool = False
    focused: bool = False
    scrollable: bool = False
    password: bool = False
    selected: bool = False
    hint: str = ""
    tap_center: Tuple[int, int] = (0, 0)

    # ---------- 派生属性 ----------
    @property
    def label(self) -> str:
        return self.text or self.desc or self.hint

    @property
    def center(self) -> Tuple[int, int]:
        x1, y1, x2, y2 = self.bounds
        return ((x1 + x2) // 2, (y1 + y2) // 2)

    @property
    def width(self) -> int:
        return max(0, self.bounds[2] - self.bounds[0])

    @property
    def height(self) -> int:
        return max(0, self.bounds[3] - self.bounds[1])

    @property
    def area(self) -> int:
        return self.width * self.height

    @property
    def is_edit(self) -> bool:
        return "edittext" in self.cls.lower()

    @property
    def rid_short(self) -> str:
        return self.resource_id.split("/")[-1] if self.resource_id else ""

    def contains(self, x: int, y: int) -> bool:
        x1, y1, x2, y2 = self.bounds
        return x1 <= x <= x2 and y1 <= y <= y2

    def line(self) -> str:
        """给模型看的一行描述。"""
        parts: List[str] = []
        if self.text:
            parts.append('「%s」' % self.text.replace("\n", " ")[:80])
        if self.desc and self.desc != self.text:
            parts.append("desc=%s" % self.desc.replace("\n", " ")[:50])
        if self.hint and self.hint not in (self.text, self.desc):
            parts.append("hint=%s" % self.hint[:30])
        if self.rid_short:
            parts.append("id=%s" % self.rid_short[:40])
        short_cls = self.cls.split(".")[-1] if self.cls else ""
        if short_cls and short_cls not in ("FrameLayout", "LinearLayout", "ViewGroup", "View"):
            parts.append(short_cls)
        flags = []
        if self.clickable:
            flags.append("可点击")
        if self.scrollable:
            flags.append("可滚动")
        if self.checkable:
            flags.append("已选中" if self.checked else "可勾选")
        if self.password:
            flags.append("密码框")
        if self.focused:
            flags.append("当前焦点")
        if not self.enabled:
            flags.append("不可用")
        if flags:
            parts.append("·".join(flags))
        head = "[%d]" % self.index
        body = " ".join(parts) if parts else "(无文字)"
        return "%s %s @(%d,%d)" % (head, body, self.tap_center[0], self.tap_center[1])


@dataclass
class UIDump:
    elements: List[UIElement] = field(default_factory=list)
    package: str = ""
    error: str = ""

    # ---------- 查找 ----------
    def get(self, index: int) -> Optional[UIElement]:
        for el in self.elements:
            if el.index == index:
                return el
        return None

    def element_at(self, x: int, y: int) -> Optional[UIElement]:
        """坐标点中最小的那个元素（最贴近手指落点）。"""
        hits = [el for el in self.elements if el.contains(x, y)]
        if not hits:
            return None
        hits.sort(key=lambda e: (e.area, not e.clickable))
        return hits[0]

    def focused(self) -> Optional[UIElement]:
        for el in self.elements:
            if el.focused:
                return el
        return None

    def _score(self, el: UIElement, q: str, exact: bool) -> int:
        t, d, rid = _norm(el.text), _norm(el.desc), _norm(el.rid_short or el.resource_id)
        best = 0
        for val, exact_score, prefix_score, contain_score in (
            (t, 100, 85, 75),
            (d, 95, 80, 68),
            (rid, 70, 65, 55),
        ):
            if not val or not q:
                continue
            if val == q:
                s = exact_score
            elif exact:
                s = 0
            elif val.startswith(q):
                s = prefix_score
            elif q in val:
                s = contain_score
            else:
                s = 0
            best = max(best, s)
        if best <= 0:
            return 0
        if not el.clickable:
            # 有可点击祖先时点它更准；否则点自己也能生效
            best -= 3
        if not el.enabled:
            best -= 30
        return best

    def find(self, query: str, exact: bool = False) -> List[Tuple[int, UIElement]]:
        """模糊查找，按匹配度从高到低返回 [(score, element)]。"""
        q = _norm(query)
        if not q:
            return []
        hits = []
        for el in self.elements:
            s = self._score(el, q, exact)
            if s > 0:
                hits.append((s, el))
        # 分数高的优先；同分时元素面积小的优先（更精确的控件）
        hits.sort(key=lambda p: (-p[0], p[1].area))
        return hits

    def best(self, query: str, exact: bool = False) -> Optional[UIElement]:
        hits = self.find(query, exact=exact)
        return hits[0][1] if hits else None

    def labels(self, limit: int = 12) -> str:
        labs = [el.label.replace("\n", " ")[:16] for el in self.elements if el.label]
        return " / ".join(labs[:limit])

    # ---------- 给模型看的文本 ----------
    def to_prompt_text(self, max_chars: int = 6000) -> str:
        if not self.elements:
            extra = "（原因：%s）" % self.error if self.error else ""
            return "界面元素列表为空%s，只能看截图定位。" % extra
        lines: List[str] = ["界面元素（共 %d 个；[编号] 可用于 tap(index=编号)，@ 是点击中心坐标）：" % len(self.elements)]
        used = len(lines[0])
        omitted = 0
        for i, el in enumerate(self.elements):
            ln = el.line()
            # 优先保留带文字 / 可点击 / 输入框的
            if used + len(ln) + 1 > max_chars:
                omitted = len(self.elements) - i
                break
            lines.append(ln)
            used += len(ln) + 1
        if omitted:
            lines.append("…（还有 %d 个元素被省略；需要时可以直接用截图坐标，或滚动后再看）" % omitted)
        return "\n".join(lines)


def parse_uiautomator_xml(xml_text: str) -> UIDump:
    """把 `uiautomator dump` 的 XML 变成 UIDump。"""
    if not xml_text or "<hierarchy" not in xml_text:
        return UIDump(error="XML 里没有 <hierarchy> 节点")
    start = xml_text.find("<hierarchy")
    end = xml_text.rfind("</hierarchy>")
    if end > start:
        xml_text = xml_text[start : end + len("</hierarchy>")]
    else:
        xml_text = xml_text[start:]
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        return UIDump(error="XML 解析失败: %s" % exc)

    elements: List[UIElement] = []
    package_count: dict = {}

    def walk(node: ET.Element, parent_pt: Optional[Tuple[int, int]]) -> None:
        for child in node:
            if child.tag != "node":
                walk(child, parent_pt)
                continue
            a = child.attrib
            m = _BOUNDS_RE.match(a.get("bounds", ""))
            if not m:
                walk(child, parent_pt)
                continue
            x1, y1, x2, y2 = (int(v) for v in m.groups())
            clickable = a.get("clickable") == "true"
            cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
            tap_pt = (cx, cy) if clickable else (parent_pt or (cx, cy))
            el = UIElement(
                text=a.get("text", "") or "",
                desc=a.get("content-desc", "") or "",
                resource_id=a.get("resource-id", "") or "",
                cls=a.get("class", "") or "",
                package=a.get("package", "") or "",
                bounds=(x1, y1, x2, y2),
                clickable=clickable,
                long_clickable=a.get("long-clickable") == "true",
                checkable=a.get("checkable") == "true",
                checked=a.get("checked") == "true",
                enabled=a.get("enabled", "true") == "true",
                focusable=a.get("focusable") == "true",
                focused=a.get("focused") == "true",
                scrollable=a.get("scrollable") == "true",
                password=a.get("password") == "true",
                selected=a.get("selected") == "true",
                tap_center=tap_pt,
            )
            area_ok = el.width >= 8 and el.height >= 8
            informative = bool(el.text or el.desc or el.clickable or el.scrollable or el.is_edit or el.checkable)
            if area_ok and informative:
                elements.append(el)
                if el.package:
                    package_count[el.package] = package_count.get(el.package, 0) + 1
            walk(child, tap_pt)

    walk(root, None)

    # 按从上到下、从左到右的阅读顺序排序（带行容差，避免同一行左右乱序）
    elements.sort(key=lambda e: (e.bounds[1] // 60, e.bounds[0], e.bounds[1]))
    for i, el in enumerate(elements, 1):
        el.index = i

    package = max(package_count, key=package_count.get) if package_count else ""
    return UIDump(elements=elements, package=package)
