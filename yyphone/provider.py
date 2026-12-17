"""OpenAI 兼容接口客户端 + 配置解析（只用标准库 urllib）。"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from .errors import ProviderError

DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-flash"

_RETRY_STATUS = {408, 409, 425, 429, 500, 502, 503, 504}


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str

    def parsed(self) -> Dict[str, Any]:
        raw = (self.arguments or "").strip() or "{}"
        try:
            val = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError("工具参数不是合法 JSON: %r (%s)" % (self.arguments[:200], exc)) from exc
        if not isinstance(val, dict):
            raise ValueError("工具参数必须是 JSON 对象，收到: %r" % self.arguments[:200])
        return val


@dataclass
class ChatResult:
    content: str = ""
    reasoning: str = ""
    tool_calls: List[ToolCall] = field(default_factory=list)
    finish_reason: str = ""
    usage: Dict[str, Any] = field(default_factory=dict)
    raw: Optional[dict] = None


class ChatClient:
    """最小可用的 chat.completions 客户端，支持图片输入和函数调用。"""

    def __init__(
        self,
        api_key: str,
        base_url: str = DEFAULT_BASE_URL,
        model: str = DEFAULT_MODEL,
        timeout: int = 180,
        max_retries: int = 3,
        backoff_base: float = 1.5,
        user_agent: str = "yyphone/1.0",
    ):
        if not api_key:
            raise ProviderError("缺少 API Key：请设置 YYPHONE_API_KEY（或 DEEPSEEK_API_KEY）")
        self.api_key = api_key.strip()
        self.base_url = (base_url or DEFAULT_BASE_URL).strip().rstrip("/")
        self.model = model or DEFAULT_MODEL
        self.timeout = timeout
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self.user_agent = user_agent

    @property
    def endpoint(self) -> str:
        if re_v1_end(self.base_url):
            return self.base_url + "/chat/completions"
        return self.base_url + "/v1/chat/completions"

    # ------------------------------------------------------------ 公共方法
    def chat(
        self,
        messages: List[dict],
        tools: Optional[List[dict]] = None,
        tool_choice: Any = None,
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
        extra: Optional[dict] = None,
    ) -> ChatResult:
        body: Dict[str, Any] = {"model": self.model, "messages": messages}
        if tools:
            body["tools"] = tools
            body["tool_choice"] = tool_choice if tool_choice is not None else "auto"
        if max_tokens is not None:
            body["max_tokens"] = int(max_tokens)
        if temperature is not None:
            body["temperature"] = temperature
        if extra:
            body.update(extra)

        data = self._post(body)
        return self._parse(data)

    def ping(self) -> str:
        """连通性自检：发一句最短的话。"""
        res = self.chat([{"role": "user", "content": "回复 OK 两个字母即可。"}], max_tokens=16)
        return (res.content or "").strip()

    # ------------------------------------------------------------ 内部实现
    def _post(self, body: dict) -> dict:
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = {
            "Authorization": "Bearer " + self.api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": self.user_agent,
        }
        last_err: Optional[ProviderError] = None
        for attempt in range(self.max_retries + 1):
            req = urllib.request.Request(self.endpoint, data=payload, headers=headers, method="POST")
            retry_after = None
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    raw = resp.read()
                    return json.loads(raw.decode("utf-8", "replace"))
            except urllib.error.HTTPError as exc:
                raw = b""
                try:
                    raw = exc.read()
                except Exception:
                    pass
                snippet = raw.decode("utf-8", "replace")
                msg = _extract_error(snippet)
                last_err = ProviderError("API 返回 HTTP %s: %s" % (exc.code, msg))
                if exc.code not in _RETRY_STATUS or attempt >= self.max_retries:
                    raise last_err from exc
                hdr = exc.headers.get("Retry-After") if exc.headers else None
                if hdr and hdr.strip().isdigit():
                    retry_after = min(float(hdr.strip()), 20.0)
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_err = ProviderError("连接 API 失败（%s）: %s" % (self.endpoint, exc))
                if attempt >= self.max_retries:
                    raise last_err from exc
            except json.JSONDecodeError as exc:
                raise ProviderError("API 返回的不是 JSON: %s" % exc) from exc

            delay = retry_after if retry_after is not None else self.backoff_base * (2 ** attempt)
            time.sleep(min(delay, 20.0))
            retry_after = None
        raise last_err or ProviderError("调用 API 失败")

    @staticmethod
    def _parse(data: dict) -> ChatResult:
        if not isinstance(data, dict):
            raise ProviderError("API 返回结构异常: %r" % (data,))
        if data.get("error"):
            raise ProviderError("API 报错: %s" % _extract_error(json.dumps(data)))
        choices = data.get("choices") or []
        if not choices:
            raise ProviderError("API 没有返回 choices: %s" % json.dumps(data, ensure_ascii=False)[:300])
        ch = choices[0] or {}
        msg = ch.get("message") or {}
        content = msg.get("content")
        if isinstance(content, list):  # 少数兼容层会返回分段
            content = "".join(part.get("text", "") if isinstance(part, dict) else str(part) for part in content)
        calls: List[ToolCall] = []
        for i, tc in enumerate(msg.get("tool_calls") or []):
            fn = tc.get("function") or {}
            args = fn.get("arguments")
            if not isinstance(args, str):
                args = json.dumps(args or {}, ensure_ascii=False)
            calls.append(ToolCall(id=tc.get("id") or "call_%d" % i, name=fn.get("name") or "", arguments=args))
        reasoning = msg.get("reasoning_content") or msg.get("reasoning") or ""
        return ChatResult(
            content=content or "",
            reasoning=reasoning if isinstance(reasoning, str) else str(reasoning),
            tool_calls=calls,
            finish_reason=ch.get("finish_reason") or "",
            usage=data.get("usage") or {},
            raw=data,
        )


def re_v1_end(base: str) -> bool:
    return base.rstrip("/").endswith("/v1")


def _extract_error(text: str) -> str:
    try:
        obj = json.loads(text)
        err = obj.get("error")
        if isinstance(err, dict):
            return str(err.get("message") or err)[:500]
        if isinstance(err, str):
            return err[:500]
        if obj.get("message"):
            return str(obj["message"])[:500]
    except Exception:
        pass
    return (text or "").strip()[:500]


# ---------------------------------------------------------------------- 配置
def load_dotenv(path: Optional[str] = None) -> None:
    """加载 .env（KEY=VALUE 每行一条）；不覆盖已经存在的环境变量。"""
    candidates: List[Path] = []
    if path:
        candidates.append(Path(path).expanduser())
    else:
        env_file = os.environ.get("YYPHONE_ENV_FILE")
        if env_file:
            candidates.append(Path(env_file).expanduser())
        candidates.append(Path.cwd() / ".env")
        try:
            candidates.append(Path.home() / ".yyphone" / ".env")
        except Exception:
            pass
    for p in candidates:
        if not p.is_file():
            continue
        try:
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            if line.startswith("export "):
                line = line[len("export ") :]
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
                v = v[1:-1]
            if k and k not in os.environ:
                os.environ[k] = v


@dataclass
class AppConfig:
    api_key: str
    base_url: str
    model: str
    key_source: str = ""


def resolve_config(
    api_key: Optional[str] = None,
    base_url: Optional[str] = None,
    model: Optional[str] = None,
) -> AppConfig:
    """按 显式参数 > YYPHONE_* > DEEPSEEK_* > OPENAI_* 的顺序确定 API 配置。"""
    env = os.environ
    key_source = ""
    if api_key:
        key, key_source = api_key, "--api-key"
    elif env.get("YYPHONE_API_KEY"):
        key, key_source = env["YYPHONE_API_KEY"], "YYPHONE_API_KEY"
    elif env.get("DEEPSEEK_API_KEY"):
        key, key_source = env["DEEPSEEK_API_KEY"], "DEEPSEEK_API_KEY"
    elif env.get("OPENAI_API_KEY"):
        key, key_source = env["OPENAI_API_KEY"], "OPENAI_API_KEY"
    else:
        key = ""

    if base_url:
        base = base_url
    elif env.get("YYPHONE_BASE_URL"):
        base = env["YYPHONE_BASE_URL"]
    elif key_source == "OPENAI_API_KEY":
        base = env.get("OPENAI_BASE_URL") or "https://api.openai.com/v1"
    elif key_source == "DEEPSEEK_API_KEY":
        base = env.get("DEEPSEEK_BASE_URL") or DEFAULT_BASE_URL
    else:
        # 显式 --api-key 或默认：优先按用户环境里给的 BASE_URL 猜测服务商
        base = env.get("DEEPSEEK_BASE_URL") or env.get("OPENAI_BASE_URL") or DEFAULT_BASE_URL

    if model:
        mdl = model
    elif env.get("YYPHONE_MODEL"):
        mdl = env["YYPHONE_MODEL"]
    elif key_source == "OPENAI_API_KEY":
        mdl = "gpt-4o"
    else:
        mdl = DEFAULT_MODEL

    return AppConfig(api_key=key, base_url=base.rstrip("/"), model=mdl, key_source=key_source)


def mask_key(key: str) -> str:
    if not key:
        return "(未设置)"
    if len(key) <= 8:
        return key[:2] + "***"
    return key[:4] + "…" + key[-4:]
