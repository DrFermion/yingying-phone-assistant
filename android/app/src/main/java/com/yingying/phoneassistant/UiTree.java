package com.yingying.phoneassistant;

import android.graphics.Rect;
import android.view.accessibility.AccessibilityNodeInfo;

import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.List;
import java.util.Locale;

/**
 * 把无障碍节点树拍平成一份「界面元素清单」——和电脑端 yyphone/ui.py 的 UIDump 对应。
 * 每个元素除了自己的位置，还带着 tapCx/tapCy：不可点击的文字会继承最近可点击祖先的中心，
 * 这样 tap_text("某段文字") 点的一定是能响应点击的地方。
 */
public class UiTree {

    public static class UIElement {
        public int index = 0;
        public String text = "";
        public String desc = "";
        public String viewId = "";
        public String cls = "";
        public String pkg = "";
        public String hint = "";
        public Rect bounds = new Rect();
        public boolean clickable;
        public boolean scrollable;
        public boolean editable;
        public boolean enabled = true;
        public boolean checkable;
        public boolean checked;
        public boolean password;
        public boolean focused;
        public float tapCx;
        public float tapCy;
        public AccessibilityNodeInfo node;
        public AccessibilityNodeInfo clickNode;

        public String label() {
            if (!text.isEmpty()) return text;
            if (!desc.isEmpty()) return desc;
            return hint;
        }

        public String ridShort() {
            int i = viewId.indexOf('/');
            return i >= 0 ? viewId.substring(i + 1) : viewId;
        }

        public int area() {
            return Math.max(0, bounds.width()) * Math.max(0, bounds.height());
        }

        public boolean isEdit() {
            return editable || cls.toLowerCase(Locale.ROOT).contains("edittext");
        }

        public boolean contains(float x, float y) {
            return bounds.left <= x && x <= bounds.right && bounds.top <= y && y <= bounds.bottom;
        }

        public String line() {
            StringBuilder sb = new StringBuilder();
            sb.append('[').append(index).append("] ");
            boolean any = false;
            List<String> parts = new ArrayList<>();
            if (!text.isEmpty()) parts.add("「" + shortText(text, 80) + "」");
            if (!desc.isEmpty() && !desc.equals(text)) parts.add("desc=" + shortText(desc, 50));
            if (!hint.isEmpty() && !hint.equals(text) && !hint.equals(desc)) parts.add("hint=" + shortText(hint, 30));
            if (!ridShort().isEmpty()) parts.add("id=" + shortText(ridShort(), 40));
            String simple = cls.contains(".") ? cls.substring(cls.lastIndexOf('.') + 1) : cls;
            if (!simple.isEmpty() && !simple.equals("FrameLayout") && !simple.equals("LinearLayout")
                    && !simple.equals("ViewGroup") && !simple.equals("View")) {
                parts.add(simple);
            }
            if (!parts.isEmpty()) {
                sb.append(String.join(" ", parts));
                any = true;
            }
            List<String> flags = new ArrayList<>();
            if (clickable) flags.add("可点击");
            if (scrollable) flags.add("可滚动");
            if (checkable) flags.add(checked ? "已选中" : "可勾选");
            if (password) flags.add("密码框");
            if (focused) flags.add("当前焦点");
            if (!enabled) flags.add("不可用");
            if (!flags.isEmpty()) {
                if (any) sb.append(' ');
                sb.append(String.join("·", flags));
                any = true;
            }
            if (!any) sb.append("(无文字)");
            sb.append(String.format(Locale.ROOT, " @(%d,%d)", (int) tapCx, (int) tapCy));
            return sb.toString();
        }
    }

    public final List<UIElement> elements = new ArrayList<>();
    public String packageName = "";
    public String error = "";
    public int nodeCount = 0;
    public AccessibilityNodeInfo focusedNode;
    public UIElement focusedElement;

    static String str(CharSequence cs) {
        return cs == null ? "" : cs.toString().trim();
    }

    static String shortText(String s, int max) {
        s = s.replace('\n', ' ');
        return s.length() <= max ? s : s.substring(0, max - 1) + "…";
    }

    static String norm(String s) {
        return s == null ? "" : s.trim().replaceAll("\\s+", " ").toLowerCase(Locale.ROOT);
    }

    public static UiTree build(AccessibilityNodeInfo root) {
        UiTree tree = new UiTree();
        if (root == null) {
            tree.error = "拿不到当前窗口的根节点";
            return tree;
        }
        try {
            tree.packageName = str(root.getPackageName());
        } catch (Exception ignored) {
        }
        walk(root, null, null, 0, tree);
        Collections.sort(tree.elements, new Comparator<UIElement>() {
            @Override
            public int compare(UIElement a, UIElement b) {
                int ra = a.bounds.top / 60, rb = b.bounds.top / 60;
                if (ra != rb) return Integer.compare(ra, rb);
                int c = Integer.compare(a.bounds.left, b.bounds.left);
                return c != 0 ? c : Integer.compare(a.bounds.top, b.bounds.top);
            }
        });
        for (int i = 0; i < tree.elements.size(); i++) tree.elements.get(i).index = i + 1;
        return tree;
    }

    private static void walk(AccessibilityNodeInfo node, float[] parentTap, AccessibilityNodeInfo parentClickNode,
                             int depth, UiTree out) {
        if (node == null || depth > 60 || out.nodeCount > 2500) return;
        out.nodeCount++;
        Rect r = new Rect();
        try {
            node.getBoundsInScreen(r);
        } catch (Exception e) {
            return;
        }
        boolean clickable = node.isClickable();
        float cx = (r.left + r.right) / 2f;
        float cy = (r.top + r.bottom) / 2f;
        float[] tap = clickable ? new float[]{cx, cy} : (parentTap != null ? parentTap : new float[]{cx, cy});
        AccessibilityNodeInfo clickNode = clickable ? node : parentClickNode;

        String text = "", desc = "", cls = "", pkg = "", rid = "", hint = "";
        boolean editable = false, focused = false, scrollable = false, enabled = true, checkable = false, checked = false, password = false;
        try {
            text = str(node.getText());
            desc = str(node.getContentDescription());
            cls = str(node.getClassName());
            pkg = str(node.getPackageName());
            rid = str(node.getViewIdResourceName());
            editable = node.isEditable();
            focused = node.isFocused();
            scrollable = node.isScrollable();
            enabled = node.isEnabled();
            checkable = node.isCheckable();
            checked = node.isChecked();
            password = node.isPassword();
            CharSequence h = node.getHintText();
            hint = h == null ? "" : h.toString().trim();
        } catch (Exception ignored) {
        }

        boolean informative = r.width() >= 8 && r.height() >= 8
                && (!text.isEmpty() || !desc.isEmpty() || clickable || scrollable || editable || checkable);
        if (informative) {
            UIElement el = new UIElement();
            el.text = shortText(text, 200);
            el.desc = shortText(desc, 120);
            el.hint = shortText(hint, 60);
            el.viewId = rid;
            el.cls = cls;
            el.pkg = pkg;
            el.bounds.set(r);
            el.clickable = clickable;
            el.scrollable = scrollable;
            el.editable = editable;
            el.enabled = enabled;
            el.checkable = checkable;
            el.checked = checked;
            el.password = password;
            el.focused = focused;
            el.tapCx = tap[0];
            el.tapCy = tap[1];
            el.node = node;
            el.clickNode = clickNode;
            out.elements.add(el);
            if (focused && editable && out.focusedElement == null) {
                out.focusedElement = el;
                out.focusedNode = node;
            }
        }
        if (focused && editable && out.focusedNode == null) out.focusedNode = node;

        int n = 0;
        try {
            n = node.getChildCount();
        } catch (Exception ignored) {
        }
        for (int i = 0; i < n; i++) {
            AccessibilityNodeInfo child = null;
            try {
                child = node.getChild(i);
            } catch (Exception ignored) {
            }
            if (child != null) walk(child, tap, clickNode, depth + 1, out);
        }
    }

    public UIElement get(int idx) {
        for (UIElement e : elements) if (e.index == idx) return e;
        return null;
    }

    public UIElement elementAt(float x, float y) {
        UIElement best = null;
        for (UIElement e : elements) {
            if (!e.contains(x, y)) continue;
            if (best == null || e.area() < best.area() || (e.area() == best.area() && e.clickable && !best.clickable)) best = e;
        }
        return best;
    }

    private int score(UIElement e, String q, boolean exact) {
        String t = norm(e.text), d = norm(e.desc), rid = norm(e.ridShort().isEmpty() ? e.viewId : e.ridShort());
        int best = 0;
        String[] vals = {t, d, rid};
        int[][] s = {{100, 85, 75}, {95, 80, 68}, {70, 65, 55}};
        for (int i = 0; i < vals.length; i++) {
            String v = vals[i];
            if (v.isEmpty() || q.isEmpty()) continue;
            int sc;
            if (v.equals(q)) sc = s[i][0];
            else if (exact) sc = 0;
            else if (v.startsWith(q)) sc = s[i][1];
            else if (v.contains(q)) sc = s[i][2];
            else sc = 0;
            if (sc > best) best = sc;
        }
        if (best <= 0) return 0;
        if (!e.clickable) best -= 3;
        if (!e.enabled) best -= 30;
        return best;
    }

    public List<UIElement> find(String query, boolean exact) {
        final String q = norm(query);
        final List<UIElement> hits = new ArrayList<>();
        if (q.isEmpty()) return hits;
        final List<int[]> order = new ArrayList<>();
        for (int i = 0; i < elements.size(); i++) {
            int sc = score(elements.get(i), q, exact);
            if (sc > 0) order.add(new int[]{sc, i});
        }
        Collections.sort(order, new Comparator<int[]>() {
            @Override
            public int compare(int[] a, int[] b) {
                if (a[0] != b[0]) return Integer.compare(b[0], a[0]);
                return Integer.compare(elements.get(a[1]).area(), elements.get(b[1]).area());
            }
        });
        for (int[] p : order) hits.add(elements.get(p[1]));
        return hits;
    }

    public UIElement best(String query, boolean exact) {
        List<UIElement> hits = find(query, exact);
        return hits.isEmpty() ? null : hits.get(0);
    }

    public UIElement focused() {
        if (focusedElement != null) return focusedElement;
        for (UIElement e : elements) if (e.focused && e.isEdit()) return e;
        return null;
    }

    public String labels(int limit) {
        StringBuilder sb = new StringBuilder();
        int n = 0;
        for (UIElement e : elements) {
            String l = e.label().replace('\n', ' ');
            if (l.isEmpty()) continue;
            if (n >= limit) break;
            if (sb.length() > 0) sb.append(" / ");
            sb.append(l.length() > 16 ? l.substring(0, 16) : l);
            n++;
        }
        return sb.toString();
    }

    public String toPromptText(int maxChars) {
        if (elements.isEmpty()) {
            String extra = error.isEmpty() ? "" : "（原因：" + error + "）";
            return "界面元素列表为空" + extra + "，只能看截图定位。";
        }
        StringBuilder sb = new StringBuilder();
        sb.append("界面元素（共 ").append(elements.size())
                .append(" 个；[编号] 可用于 tap(index=编号)，@ 是点击中心坐标）：");
        int omitted = 0;
        for (int i = 0; i < elements.size(); i++) {
            String ln = elements.get(i).line();
            if (sb.length() + ln.length() + 1 > maxChars) {
                omitted = elements.size() - i;
                break;
            }
            sb.append('\n').append(ln);
        }
        if (omitted > 0) {
            sb.append("\n…（还有 ").append(omitted).append(" 个元素被省略；需要时可以直接用截图坐标，或滚动后再看）");
        }
        return sb.toString();
    }
}
