import io
import json
import os
import tempfile
import unittest
import urllib.error
from unittest import mock

from tests.helpers import ROOT  # noqa: F401
from yyphone.provider import (
    ChatClient,
    ChatResult,
    ProviderError,
    ToolCall,
    load_dotenv,
    mask_key,
    resolve_config,
)


def _resp(content="hi", tool_calls=None, usage=None, finish="stop"):
    msg = {"role": "assistant", "content": content, "reasoning_content": "思考中"}
    if tool_calls:
        msg["tool_calls"] = tool_calls
    return {
        "choices": [{"message": msg, "finish_reason": finish}],
        "usage": usage or {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    }


class FakeHTTPResponse:
    def __init__(self, data):
        self._data = json.dumps(data).encode("utf-8")

    def read(self):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def http_error(code, body=None):
    payload = json.dumps(body or {"error": {"message": "boom"}}).encode()
    return urllib.error.HTTPError("https://x", code, "err", {}, io.BytesIO(payload))


class TestClient(unittest.TestCase):
    def test_missing_key(self):
        with self.assertRaises(ProviderError):
            ChatClient("")

    def test_endpoint_forms(self):
        self.assertEqual(ChatClient("k", "https://api.deepseek.com").endpoint, "https://api.deepseek.com/v1/chat/completions")
        self.assertEqual(ChatClient("k", "https://api.deepseek.com/").endpoint, "https://api.deepseek.com/v1/chat/completions")
        self.assertEqual(ChatClient("k", "https://api.deepseek.com/v1").endpoint, "https://api.deepseek.com/v1/chat/completions")
        self.assertEqual(ChatClient("k", "https://api.deepseek.com/v1/").endpoint, "https://api.deepseek.com/v1/chat/completions")
        self.assertEqual(ChatClient("k", "http://localhost:11434").endpoint, "http://localhost:11434/v1/chat/completions")
        self.assertEqual(ChatClient("k", "https://openrouter.ai/api/v1").endpoint, "https://openrouter.ai/api/v1/chat/completions")

    def test_chat_parses_tool_calls_and_usage(self):
        client = ChatClient("sk-test", "https://api.deepseek.com", "deepseek-flash")
        payload = _resp(
            content="",
            tool_calls=[{"id": "c1", "type": "function", "function": {"name": "tap", "arguments": '{"x": 1, "y": 2}'}}],
            finish="tool_calls",
        )
        with mock.patch("yyphone.provider.urllib.request.urlopen", return_value=FakeHTTPResponse(payload)) as m:
            res = client.chat([{"role": "user", "content": "hi"}], tools=[{"type": "function", "function": {"name": "tap"}}])
        self.assertEqual(len(res.tool_calls), 1)
        self.assertEqual(res.tool_calls[0].name, "tap")
        self.assertEqual(res.tool_calls[0].parsed(), {"x": 1, "y": 2})
        self.assertEqual(res.usage["total_tokens"], 15)
        self.assertEqual(res.reasoning, "思考中")
        self.assertEqual(res.finish_reason, "tool_calls")
        req = m.call_args[0][0]
        body = json.loads(req.data.decode("utf-8"))
        self.assertEqual(body["model"], "deepseek-flash")
        self.assertEqual(body["tool_choice"], "auto")
        self.assertEqual(len(body["tools"]), 1)
        self.assertEqual(req.get_header("Authorization"), "Bearer sk-test")
        self.assertEqual(req.get_header("Content-type"), "application/json")

    def test_no_tools_no_tool_choice(self):
        client = ChatClient("sk-test")
        with mock.patch("yyphone.provider.urllib.request.urlopen", return_value=FakeHTTPResponse(_resp())) as m:
            res = client.chat([{"role": "user", "content": "hi"}], max_tokens=100)
        body = json.loads(m.call_args[0][0].data.decode())
        self.assertNotIn("tools", body)
        self.assertNotIn("tool_choice", body)
        self.assertEqual(body["max_tokens"], 100)
        self.assertEqual(res.content, "hi")

    def test_retry_on_500_then_success(self):
        client = ChatClient("sk-test", max_retries=2, backoff_base=0)
        with mock.patch("yyphone.provider.urllib.request.urlopen", side_effect=[http_error(500), FakeHTTPResponse(_resp())]) as m, \
                mock.patch("yyphone.provider.time.sleep") as sl:
            res = client.chat([{"role": "user", "content": "hi"}])
        self.assertEqual(res.content, "hi")
        self.assertEqual(m.call_count, 2)
        sl.assert_called()

    def test_no_retry_on_401(self):
        client = ChatClient("sk-test", max_retries=3, backoff_base=0)
        with mock.patch("yyphone.provider.urllib.request.urlopen", side_effect=[http_error(401, {"error": {"message": "bad key"}})]) as m:
            with self.assertRaises(ProviderError) as ctx:
                client.chat([{"role": "user", "content": "hi"}])
        self.assertEqual(m.call_count, 1)
        self.assertIn("401", str(ctx.exception))
        self.assertIn("bad key", str(ctx.exception))

    def test_retry_gives_up(self):
        client = ChatClient("sk-test", max_retries=2, backoff_base=0)
        with mock.patch("yyphone.provider.urllib.request.urlopen", side_effect=[http_error(503), http_error(503), http_error(503)]) as m, \
                mock.patch("yyphone.provider.time.sleep"):
            with self.assertRaises(ProviderError):
                client.chat([{"role": "user", "content": "hi"}])
        self.assertEqual(m.call_count, 3)

    def test_network_error(self):
        client = ChatClient("sk-test", max_retries=1, backoff_base=0)
        with mock.patch("yyphone.provider.urllib.request.urlopen", side_effect=urllib.error.URLError("dns fail")) as m, \
                mock.patch("yyphone.provider.time.sleep"):
            with self.assertRaises(ProviderError):
                client.chat([{"role": "user", "content": "hi"}])
        self.assertEqual(m.call_count, 2)

    def test_bad_json_response(self):
        client = ChatClient("sk-test")

        class BadResp(FakeHTTPResponse):
            def read(self):
                return b"<html>oops</html>"

        with mock.patch("yyphone.provider.urllib.request.urlopen", return_value=BadResp({})):
            with self.assertRaises(ProviderError):
                client.chat([{"role": "user", "content": "hi"}])

    def test_api_error_in_body(self):
        client = ChatClient("sk-test")
        with mock.patch("yyphone.provider.urllib.request.urlopen", return_value=FakeHTTPResponse({"error": {"message": "quota"}})):
            with self.assertRaises(ProviderError) as ctx:
                client.chat([{"role": "user", "content": "hi"}])
        self.assertIn("quota", str(ctx.exception))

    def test_empty_choices(self):
        client = ChatClient("sk-test")
        with mock.patch("yyphone.provider.urllib.request.urlopen", return_value=FakeHTTPResponse({"choices": []})):
            with self.assertRaises(ProviderError):
                client.chat([{"role": "user", "content": "hi"}])

    def test_ping(self):
        client = ChatClient("sk-test")
        with mock.patch("yyphone.provider.urllib.request.urlopen", return_value=FakeHTTPResponse(_resp(content="OK"))):
            self.assertEqual(client.ping(), "OK")

    def test_tool_call_parsed_errors(self):
        tc = ToolCall(id="1", name="tap", arguments="not json")
        with self.assertRaises(ValueError):
            tc.parsed()
        tc2 = ToolCall(id="1", name="tap", arguments="[1,2]")
        with self.assertRaises(ValueError):
            tc2.parsed()
        self.assertEqual(ToolCall(id="1", name="tap", arguments="").parsed(), {})
        self.assertEqual(ToolCall(id="1", name="tap", arguments='{"a":1}').parsed(), {"a": 1})

    def test_content_list_normalized(self):
        client = ChatClient("sk-test")
        payload = {"choices": [{"message": {"role": "assistant", "content": [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]}}]}
        with mock.patch("yyphone.provider.urllib.request.urlopen", return_value=FakeHTTPResponse(payload)):
            res = client.chat([{"role": "user", "content": "hi"}])
        self.assertEqual(res.content, "ab")


class TestConfig(unittest.TestCase):
    def test_priority(self):
        env = {"YYPHONE_API_KEY": "yk", "YYPHONE_BASE_URL": "https://custom", "YYPHONE_MODEL": "m1", "DEEPSEEK_API_KEY": "dk"}
        with mock.patch.dict(os.environ, env, clear=True):
            cfg = resolve_config()
        self.assertEqual(cfg.api_key, "yk")
        self.assertEqual(cfg.base_url, "https://custom")
        self.assertEqual(cfg.model, "m1")
        self.assertEqual(cfg.key_source, "YYPHONE_API_KEY")

        with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": "dk", "DEEPSEEK_BASE_URL": "https://api.deepseek.com"}, clear=True):
            cfg = resolve_config()
        self.assertEqual(cfg.api_key, "dk")
        self.assertEqual(cfg.model, "deepseek-flash")
        self.assertEqual(cfg.base_url, "https://api.deepseek.com")

        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "ok"}, clear=True):
            cfg = resolve_config()
        self.assertEqual(cfg.base_url, "https://api.openai.com/v1")
        self.assertEqual(cfg.model, "gpt-4o")

        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "ok", "OPENAI_BASE_URL": "https://x/v1"}, clear=True):
            cfg = resolve_config(api_key="explicit", model="explicit-model")
        self.assertEqual(cfg.api_key, "explicit")
        self.assertEqual(cfg.model, "explicit-model")
        self.assertEqual(cfg.base_url, "https://x/v1")
        self.assertEqual(cfg.key_source, "--api-key")

        with mock.patch.dict(os.environ, {}, clear=True):
            cfg = resolve_config()
        self.assertEqual(cfg.api_key, "")
        self.assertEqual(cfg.model, "deepseek-flash")

    def test_mask_key(self):
        self.assertEqual(mask_key(""), "(未设置)")
        self.assertEqual(mask_key("short"), "sh***")
        self.assertEqual(mask_key("sk-1234567890abcdef"), "sk-1…cdef")

    def test_load_dotenv(self):
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, ".env")
            with open(p, "w", encoding="utf-8") as f:
                f.write('# comment\nA=1\nexport B="two words"\nC=\'single\'\nD=\n')
            with mock.patch.dict(os.environ, {"A": "existing"}, clear=True):
                load_dotenv(p)
                self.assertEqual(os.environ["A"], "existing")  # 不覆盖已有环境变量
                self.assertEqual(os.environ["B"], "two words")
                self.assertEqual(os.environ["C"], "single")
                self.assertEqual(os.environ["D"], "")

    def test_load_dotenv_missing_file(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            load_dotenv("/nonexistent/path/.env")
            self.assertEqual(dict(os.environ), {})


if __name__ == "__main__":
    unittest.main()
