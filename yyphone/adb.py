"""ADB 设备控制层：截图 / 界面树 / 点击 / 输入 / 启动应用。"""

from __future__ import annotations

import base64
import os
import re
import shlex
import shutil
import subprocess
import time
from pathlib import Path
from typing import Iterable, List, Optional, Tuple

from . import ui as ui_mod
from .errors import ADBError, DeviceError

KEYCODES = {
    "home": 3,
    "back": 4,
    "recent": 187,
    "recents": 187,
    "menu": 82,
    "enter": 66,
    "delete": 67,
    "backspace": 67,
    "tab": 61,
    "power": 26,
    "wake": 224,
    "sleep": 223,
    "volume_up": 24,
    "volume_down": 25,
    "search": 84,
    "escape": 111,
    "move_end": 123,
    "move_home": 122,
}

ADBKEYBOARD_IME = "com.android.adbkeyboard/.AdbIME"


def find_adb() -> str:
    """按 环境变量 → PATH → 常见安装位置 的顺序找 adb。"""
    for cand in (os.environ.get("YYPHONE_ADB"), os.environ.get("ADB_PATH")):
        if cand and Path(cand).expanduser().exists():
            return str(Path(cand).expanduser())
    which = shutil.which("adb")
    if which:
        return which
    exe = "adb.exe" if os.name == "nt" else "adb"
    home = Path.home()
    candidates = [
        home / "platform-tools" / exe,
        home / "AppData/Local/Android/Sdk/platform-tools" / exe,
        Path("C:/platform-tools") / exe,
        Path("C:/Users/PC/platform-tools") / exe,
        Path("/usr/local/bin/adb"),
        Path("/opt/homebrew/bin/adb"),
        Path("/usr/bin/adb"),
    ]
    for c in candidates:
        if c.exists():
            return str(c)
    raise ADBError(
        "找不到 adb。请下载 Android platform-tools 并加入 PATH，"
        "或设置环境变量 YYPHONE_ADB 指向 adb 可执行文件。"
    )


def list_devices(adb_path: Optional[str] = None) -> List[dict]:
    """解析 `adb devices -l`。"""
    adb = adb_path or find_adb()
    try:
        p = subprocess.run([adb, "devices", "-l"], capture_output=True, timeout=25)
    except subprocess.TimeoutExpired as exc:
        raise ADBError("adb devices 超时（adb 服务可能卡住了，试试 adb kill-server）") from exc
    except OSError as exc:
        raise ADBError("无法执行 adb: %s" % exc) from exc
    out = p.stdout.decode("utf-8", "replace")
    devices: List[dict] = []
    for line in out.splitlines():
        line = line.strip()
        if not line or line.startswith("List of devices") or line.startswith("*"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        d = {"serial": parts[0], "state": parts[1]}
        for kv in parts[2:]:
            if ":" in kv:
                k, v = kv.split(":", 1)
                d[k] = v
        devices.append(d)
    return devices


def _decode(data: bytes) -> str:
    return data.decode("utf-8", "replace")


def _quote(s: str) -> str:
    """POSIX shell 单参数引用（安卓上的 mksh 认）。"""
    return shlex.quote(str(s))


class ADBDevice:
    """一台通过 adb 连接的安卓设备。"""

    def __init__(self, serial: Optional[str] = None, adb_path: Optional[str] = None, timeout: int = 30):
        self.adb = adb_path or find_adb()
        self.timeout = timeout
        self.serial = serial or self._auto_serial()
        self._size_cache: Optional[Tuple[int, int]] = None

    # ------------------------------------------------------------------ 设备发现
    @staticmethod
    def list_devices(adb_path: Optional[str] = None) -> List[dict]:
        return list_devices(adb_path)

    def _auto_serial(self) -> str:
        devs = list_devices(self.adb)
        ready = [d for d in devs if d["state"] == "device"]
        # 真机优先于模拟器
        ready.sort(key=lambda d: d["serial"].startswith("emulator-"))
        if ready:
            return ready[0]["serial"]
        if devs:
            states = ", ".join("%s(%s)" % (d["serial"], d["state"]) for d in devs)
            raise DeviceError(
                "找到设备但未就绪: %s。unauthorized = 请在手机上点「允许 USB 调试」；offline = 重新插拔数据线。" % states
            )
        raise DeviceError(
            "没有检测到 ADB 设备。请确认：数据线已插好（最好直连后置 USB 口）、手机已开启「开发者选项 → USB 调试」、"
            "并在弹窗里点了「允许」。"
        )

    # ------------------------------------------------------------------ 底层执行
    def _base(self) -> List[str]:
        return [self.adb, "-s", self.serial]

    def _run(
        self,
        args: List[str],
        timeout: Optional[int] = None,
        binary: bool = False,
        retries: int = 2,
    ):
        cmd = self._base() + args
        last_exc: Optional[Exception] = None
        for attempt in range(retries + 1):
            try:
                p = subprocess.run(cmd, capture_output=True, timeout=timeout or self.timeout)
            except subprocess.TimeoutExpired:
                last_exc = ADBError("adb 命令超时 (%ss): %s" % (timeout or self.timeout, " ".join(args[:3])))
                continue
            except OSError as exc:
                raise ADBError("无法执行 adb: %s" % exc) from exc
            out_b, err_b = p.stdout, p.stderr
            if p.returncode == 0:
                return out_b if binary else _decode(out_b)
            msg = (_decode(err_b) or ("" if binary else _decode(out_b))).strip()
            low = msg.lower()
            transient = ("device offline", "device not found", "no devices", "device still authorizing", "closed")
            if any(k in low for k in transient) and attempt < retries:
                time.sleep(1.0)
                continue
            raise ADBError("adb 命令失败 (exit %d): %s\n%s" % (p.returncode, " ".join(args[:4]), msg[:500]))
        raise last_exc or ADBError("adb 命令失败")

    def sh(self, command: str, timeout: Optional[int] = None) -> str:
        """在设备上执行一条原始 shell 命令（自行保证已转义）。"""
        return self._run(["shell", command], timeout=timeout).strip()

    def shell(self, *args) -> str:
        """执行 shell 命令，每个参数会被安全引用。"""
        return self.sh(" ".join(_quote(a) for a in args))

    # ------------------------------------------------------------------ 基础信息
    def getprop(self, name: str) -> str:
        try:
            return self.sh("getprop %s" % _quote(name))
        except ADBError:
            return ""

    def state(self) -> str:
        """返回 'device' / 'offline' / 'unauthorized' / 'missing'。"""
        try:
            for d in list_devices(self.adb):
                if d["serial"] == self.serial:
                    return d["state"]
        except ADBError:
            return "missing"
        return "missing"

    def ensure_ready(self) -> None:
        st = self.state()
        if st != "device":
            hint = {
                "unauthorized": "请在手机上点「允许 USB 调试」",
                "offline": "设备离线，请重新插拔数据线或重启 adb",
                "missing": "设备不见了，检查数据线",
            }.get(st, "设备未就绪")
            raise DeviceError("设备 %s 状态为 %s：%s" % (self.serial, st, hint))

    def window_size(self) -> Tuple[int, int]:
        """返回当前生效的屏幕分辨率 (宽, 高)。"""
        if self._size_cache:
            return self._size_cache
        out = self.sh("wm size")
        m = re.search(r"Override size:\s*(\d+)x(\d+)", out) or re.search(r"Physical size:\s*(\d+)x(\d+)", out)
        if not m:
            raise ADBError("读不到屏幕分辨率: %r" % out[:120])
        size = (int(m.group(1)), int(m.group(2)))
        self._size_cache = size
        return size

    def current_app(self) -> dict:
        """当前前台应用 {package, activity, window}。"""
        info = {"package": "", "activity": "", "window": ""}
        raw = ""
        try:
            raw = self.sh("dumpsys window")
        except ADBError:
            pass
        m = re.search(r"mCurrentFocus=Window\{[^}]*?\s+u\d+\s+([^}\s]+)\}", raw)
        if m and "/" in m.group(1) and m.group(1) != "null":
            info["window"] = m.group(1)
        m2 = re.search(r"mFocusedApp=ActivityRecord\{\S+\s+u\d+\s+([^}\s]+)", raw)
        if m2 and "/" in m2.group(1):
            info["window"] = info["window"] or m2.group(1)
        if not info["window"]:
            try:
                raw2 = self.sh("dumpsys activity activities")
                m3 = re.search(r"mResumedActivity:\s*ActivityRecord\{\S+\s+u\d+\s+([^}\s]+)", raw2)
                if m3 and "/" in m3.group(1):
                    info["window"] = m3.group(1)
            except ADBError:
                pass
        if "/" in info["window"]:
            pkg, act = info["window"].split("/", 1)
            info["package"] = pkg
            info["activity"] = pkg + act if act.startswith(".") else act
        return info

    # ------------------------------------------------------------------ 看：截图 / 界面树
    def screenshot_bytes(self) -> bytes:
        """截屏并返回 PNG 字节。"""
        try:
            data = self._run(["exec-out", "screencap", "-p"], timeout=25, binary=True, retries=1)
            if isinstance(data, bytes) and data[:8] == b"\x89PNG\r\n\x1a\n":
                return data
        except ADBError:
            pass
        # 老设备 / 兼容回退：先存到 /sdcard 再读出来
        remote = "/sdcard/yyphone_screen.png"
        self.sh("screencap -p %s" % remote, timeout=25)
        data = self._run(["exec-out", "cat", remote], timeout=25, binary=True)
        if isinstance(data, bytes) and data[:8] == b"\x89PNG\r\n\x1a\n":
            return data
        raise ADBError("截图失败：返回的不是有效 PNG（有的页面开了 FLAG_SECURE 会拍出黑屏）")

    def save_screenshot(self, path) -> str:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(self.screenshot_bytes())
        return str(p)

    def ui_dump(self, retries: int = 3) -> ui_mod.UIDump:
        """导出并解析当前界面的控件树；失败时返回带 error 的空 UIDump（不抛异常）。"""
        last_err = ""
        for attempt in range(max(1, retries)):
            try:
                self.sh("uiautomator dump /sdcard/yyphone_ui.xml", timeout=25)
                xml = self._run(["exec-out", "cat", "/sdcard/yyphone_ui.xml"], timeout=25)
                dump = ui_mod.parse_uiautomator_xml(xml)
                if dump.elements:
                    return dump
                last_err = dump.error or "界面树为空"
            except ADBError as exc:
                last_err = str(exc)
            time.sleep(0.5)
        # 回退：--compressed 模式
        try:
            self.sh("uiautomator dump --compressed /sdcard/yyphone_ui.xml", timeout=25)
            xml = self._run(["exec-out", "cat", "/sdcard/yyphone_ui.xml"], timeout=25)
            dump = ui_mod.parse_uiautomator_xml(xml)
            if dump.elements:
                return dump
            last_err = dump.error or last_err
        except ADBError as exc:
            last_err = str(exc)
        return ui_mod.UIDump(error=last_err or "未知原因")

    # ------------------------------------------------------------------ 动：点击 / 滑动 / 按键
    def tap(self, x: int, y: int) -> None:
        self.sh("input tap %d %d" % (int(x), int(y)))

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 300) -> None:
        self.sh("input swipe %d %d %d %d %d" % (int(x1), int(y1), int(x2), int(y2), int(duration_ms)))

    def long_press(self, x: int, y: int, duration_ms: int = 800) -> None:
        self.swipe(x, y, x, y, duration_ms)

    def press_key(self, key, times: int = 1) -> None:
        """按一个键（name 或数字 keycode），可连按多次。"""
        if isinstance(key, int):
            code = key
        else:
            k = str(key).strip().lower()
            code = KEYCODES.get(k)
            if code is None:
                if k.isdigit():
                    code = int(k)
                else:
                    raise DeviceError("不认识的按键: %s（可用: %s）" % (key, ", ".join(sorted(KEYCODES))))
        codes = " ".join([str(code)] * max(1, min(int(times), 200)))
        self.sh("input keyevent %s" % codes)

    def delete_chars(self, count: int) -> None:
        """连按删除键。"""
        self.press_key("delete", times=max(1, count))

    # ------------------------------------------------------------------ 动：输入文字
    def adb_keyboard_ime(self) -> Optional[str]:
        """设备上是否装了 ADBKeyboard（用于输入中文）；返回 IME id 或 None。"""
        try:
            out = self.sh("ime list -s")
        except ADBError:
            return None
        for line in out.splitlines():
            line = line.strip()
            if "adbkeyboard" in line.lower():
                return line
        return None

    def input_text(self, text: str, restore_ime: bool = True) -> None:
        """向当前焦点输入文字。

        - 纯 ASCII：用 `input text`（空格转 `%s`）
        - 含中文等非 ASCII：需要手机上装 ADBKeyboard，用它的广播输入
        """
        if text == "":
            return
        if text.isascii():
            escaped = text.replace(" ", "%s")
            self.sh("input text %s" % _quote(escaped))
            return
        ime = self.adb_keyboard_ime()
        if not ime:
            raise DeviceError(
                "输入中文需要先在手机上安装 ADBKeyboard（开源输入法，约 100KB）："
                "下载 https://github.com/senzhk/ADBKeyBoard/raw/master/ADBKeyboard.apk 后 `adb install ADBKeyboard.apk`。"
                "装好后本工具会自动切换/还原输入法。"
            )
        prev = ""
        try:
            prev = self.sh("settings get secure default_input_method").strip()
            self.sh("ime enable %s" % _quote(ime))
            self.sh("ime set %s" % _quote(ime))
            time.sleep(0.3)
            b64 = base64.b64encode(text.encode("utf-8")).decode("ascii")
            self.sh("am broadcast -a ADB_INPUT_B64 --es msg %s" % b64)
            time.sleep(0.3)
        finally:
            if restore_ime and prev and prev not in ("null", "") and prev != ime:
                try:
                    self.sh("ime set %s" % _quote(prev))
                except ADBError:
                    pass

    # ------------------------------------------------------------------ 动：应用与系统
    def list_packages(self, third_party_only: bool = False) -> List[str]:
        out = self.sh("pm list packages%s" % (" -3" if third_party_only else ""))
        pkgs = []
        for line in out.splitlines():
            line = line.strip()
            if line.startswith("package:"):
                pkgs.append(line[len("package:") :].strip())
        return sorted(set(pkgs))

    def is_installed(self, package: str) -> bool:
        try:
            return package in self.list_packages()
        except ADBError:
            return False

    def launch(self, package_or_component: str, activity: Optional[str] = None) -> str:
        """启动应用（包名 / 包名/Activity / Activity 名）。"""
        if activity:
            comp = "%s/%s" % (package_or_component, activity)
        elif "/" in package_or_component:
            comp = package_or_component
        else:
            comp = ""
        if comp:
            return self.sh("am start -n %s" % _quote(comp), timeout=20)
        pkg = package_or_component
        # 先试 monkey 走 LAUNCHER
        out = ""
        try:
            out = self.sh("monkey -p %s -c android.intent.category.LAUNCHER 1" % _quote(pkg), timeout=20)
        except ADBError:
            out = ""
        if "No activities found" not in out and "monkey aborted" not in out.lower() and "events injected: 1" in out:
            return out
        # 回退：解析启动 Activity
        brief = ""
        try:
            brief = self.sh("cmd package resolve-activity --brief %s" % _quote(pkg), timeout=20)
        except ADBError:
            pass
        resolved = ""
        for line in brief.splitlines():
            if "/" in line:
                resolved = line.strip()
        if resolved:
            return self.sh("am start -n %s" % _quote(resolved), timeout=20)
        raise DeviceError("无法启动应用 %s（可能没有这个包名，或没有可启动的界面）" % pkg)

    def open_url(self, url: str) -> str:
        return self.sh("am start -a android.intent.action.VIEW -d %s" % _quote(url), timeout=20)

    def install(self, apk_path: str, reinstall: bool = True) -> str:
        args = ["install"] + (["-r"] if reinstall else []) + [str(apk_path)]
        return self._run(args, timeout=240)

    def pull(self, remote: str, local: str, timeout: int = 120) -> str:
        return self._run(["pull", remote, str(local)], timeout=timeout)

    def push(self, local: str, remote: str, timeout: int = 120) -> str:
        return self._run(["push", str(local), remote], timeout=timeout)

    def uptime_seconds(self) -> float:
        try:
            return float(self.sh("cat /proc/uptime").split()[0])
        except Exception:
            return 0.0
