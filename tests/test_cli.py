import contextlib
import io
import os
import unittest
from unittest import mock

from tests.helpers import ROOT, FakeDevice
from yyphone import cli
from yyphone.errors import ADBError


class TestCliParser(unittest.TestCase):
    def test_run_task(self):
        args = cli.build_parser().parse_args(["run", "打开设置", "--max-steps", "5", "--yes", "--dry-run"])
        self.assertEqual(args.command, "run")
        self.assertEqual(args.task, "打开设置")
        self.assertEqual(args.max_steps, 5)
        self.assertTrue(args.yes)
        self.assertTrue(args.dry_run)
        self.assertFalse(args.allow_sensitive)

    def test_chat_args(self):
        args = cli.build_parser().parse_args(["chat", "-s", "ABC", "--model", "m"])
        self.assertEqual(args.command, "chat")
        self.assertEqual(args.serial, "ABC")
        self.assertEqual(args.model, "m")

    def test_gui_args(self):
        args = cli.build_parser().parse_args(["gui", "--dry-run"])
        self.assertEqual(args.command, "gui")
        self.assertEqual(args.func, cli.cmd_gui)

    def test_tap_args(self):
        args = cli.build_parser().parse_args(["tap", "100", "200"])
        self.assertEqual((args.x, args.y), (100, 200))

    def test_no_command_prints_help(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli.main([])
        self.assertEqual(rc, 0)
        self.assertIn("yyphone", buf.getvalue())

    def test_devices_no_adb(self):
        buf = io.StringIO()
        with mock.patch("yyphone.cli.find_adb", side_effect=ADBError("no adb")), contextlib.redirect_stdout(buf):
            rc = cli.cmd_devices(mock.Mock())
        self.assertEqual(rc, 1)
        self.assertIn("❌", buf.getvalue())


class DoctorDevice(FakeDevice):
    def state(self):
        return "device"

    def getprop(self, name):
        return {"ro.product.model": "TestPhone", "ro.build.version.release": "15"}.get(name, "")

    def adb_keyboard_ime(self):
        return "com.android.adbkeyboard/.AdbIME"


class TestDoctor(unittest.TestCase):
    def _args(self, **kw):
        ns = mock.Mock(
            serial=None,
            model=None,
            base_url=None,
            api_key=None,
            env_file=None,
            ping=False,
        )
        for k, v in kw.items():
            setattr(ns, k, v)
        return ns

    def test_doctor_ok_with_key(self):
        dev = DoctorDevice(open(os.path.join(ROOT, "tests", "sample_ui.xml"), encoding="utf-8").read())
        buf = io.StringIO()
        env = {"YYPHONE_API_KEY": "sk-test-1234"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch("yyphone.cli.load_dotenv"), \
                mock.patch("yyphone.cli.find_adb", return_value="adb"), \
                mock.patch("yyphone.cli.list_devices", return_value=[{"serial": "S1", "state": "device"}]), \
                mock.patch("yyphone.cli.ADBDevice", return_value=dev), \
                contextlib.redirect_stdout(buf):
            rc = cli.cmd_doctor(self._args(ping=False))
        out = buf.getvalue()
        self.assertEqual(rc, 0, out)
        self.assertIn("adbd" if False else "adb:", out)
        self.assertIn("TestPhone", out)
        self.assertIn("截图正常", out)
        self.assertIn("界面元素树正常", out)
        self.assertIn("ADBKeyboard", out)

    def test_doctor_missing_key(self):
        dev = DoctorDevice(open(os.path.join(ROOT, "tests", "sample_ui.xml"), encoding="utf-8").read())
        buf = io.StringIO()
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch("yyphone.cli.load_dotenv"), \
                mock.patch("yyphone.cli.find_adb", return_value="adb"), \
                mock.patch("yyphone.cli.list_devices", return_value=[{"serial": "S1", "state": "device"}]), \
                mock.patch("yyphone.cli.ADBDevice", return_value=dev), \
                contextlib.redirect_stdout(buf):
            rc = cli.cmd_doctor(self._args())
        self.assertEqual(rc, 1)
        self.assertIn("API Key 未设置", buf.getvalue())

    def test_doctor_ping(self):
        dev = DoctorDevice(open(os.path.join(ROOT, "tests", "sample_ui.xml"), encoding="utf-8").read())
        buf = io.StringIO()
        fake_client = mock.Mock()
        fake_client.ping.return_value = "OK"
        with mock.patch.dict(os.environ, {"YYPHONE_API_KEY": "sk-test-1234"}, clear=True), \
                mock.patch("yyphone.cli.load_dotenv"), \
                mock.patch("yyphone.cli.find_adb", return_value="adb"), \
                mock.patch("yyphone.cli.list_devices", return_value=[{"serial": "S1", "state": "device"}]), \
                mock.patch("yyphone.cli.ADBDevice", return_value=dev), \
                mock.patch("yyphone.cli.ChatClient", return_value=fake_client), \
                contextlib.redirect_stdout(buf):
            rc = cli.cmd_doctor(self._args(ping=True))
        self.assertEqual(rc, 0, buf.getvalue())
        self.assertIn("模型连通", buf.getvalue())
        fake_client.ping.assert_called_once()

    def test_doctor_no_device(self):
        buf = io.StringIO()
        with mock.patch.dict(os.environ, {"YYPHONE_API_KEY": "sk-x"}, clear=True), \
                mock.patch("yyphone.cli.load_dotenv"), \
                mock.patch("yyphone.cli.find_adb", return_value="adb"), \
                mock.patch("yyphone.cli.list_devices", return_value=[]), \
                contextlib.redirect_stdout(buf):
            rc = cli.cmd_doctor(self._args())
        self.assertEqual(rc, 1)
        self.assertIn("没有检测到 ADB 设备", buf.getvalue())


class TestPrinter(unittest.TestCase):
    def test_all_event_kinds(self):
        from yyphone.agent import AgentEvent

        buf = io.StringIO()
        printer = cli._make_printer(verbose=True)
        with contextlib.redirect_stdout(buf):
            for kind, text in [
                ("start", "任务"),
                ("observe", "第 1 步"),
                ("assistant", "思路"),
                ("reasoning", "思考"),
                ("action", "tap(x=1) → OK"),
                ("action", "done(success=True, summary=好)"),
                ("confirm", "确认"),
                ("blocked", "拦截"),
                ("warn", "注意"),
                ("error", "错"),
                ("cancelled", "取消"),
            ]:
                printer(AgentEvent(kind=kind, text=text, data={"step": 1}))
        out = buf.getvalue()
        for piece in ["任务", "第 1 步", "思路", "思考", "tap(x=1)", "done(success=True", "确认", "拦截", "注意", "错", "取消"]:
            self.assertIn(piece, out)


if __name__ == "__main__":
    unittest.main()
