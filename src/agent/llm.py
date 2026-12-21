"""LLM 调用封装（OpenAI 兼容 HTTP，默认走阿里云百炼 DashScope）。

- 从仓库根的 .env 读取 LLM_* 或 BAILIAN_API_KEY / DASHSCOPE_BASE_URL / BAILIAN_MODEL（不覆盖已有环境变量）。
- 支持 429/5xx/网络错误 的指数退避重试；429 重试用尽抛 RateLimitError。
- 记录 token 用量（last_usage）供 trace 使用。
"""
from __future__ import annotations

import json
import os
import time
import http.client
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional

REPO_ROOT = Path(__file__).resolve().parents[2]


def load_dotenv(path: Optional[str] = None) -> None:
    """极简 .env 解析：只在环境变量未设置时写入。"""
    p = Path(path) if path else REPO_ROOT / ".env"
    if not p.is_file():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


class LLMError(RuntimeError):
    """LLM 调用失败。"""


class RateLimitError(LLMError):
    """429 限流。"""


def parse_json(text: str) -> Any:
    """从模型输出中提取 JSON（容忍 ```json 围栏与前后说明文字）。"""
    if text is None:
        raise ValueError("empty LLM response")
    s = text.strip()
    if s.startswith("```"):
        s = s.strip("`")
        if "\n" in s:
            first, rest = s.split("\n", 1)
            s = rest if first.strip().lower() in ("json", "") else s
    try:
        return json.loads(s)
    except Exception:
        pass
    dec = json.JSONDecoder()
    for i, ch in enumerate(s):
        if ch in "{[":
            try:
                obj, _ = dec.raw_decode(s[i:])
                return obj
            except Exception:
                continue
    raise ValueError(f"no JSON found in LLM output: {text[:200]!r}")


class LLMClient:
    """OpenAI 兼容 chat/completions 客户端。"""

    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        model: Optional[str] = None,
        timeout: int = 60,
        max_retries: int = 4,
        backoff: float = 2.0,
        enable_thinking: Optional[bool] = None,
    ):
        load_dotenv()
        self.api_key = api_key or os.environ.get("LLM_API_KEY") or os.environ.get("BAILIAN_API_KEY") or ""
        self.base_url = (
            base_url
            or os.environ.get("LLM_BASE_URL")
            or os.environ.get("DASHSCOPE_BASE_URL")
            or "https://dashscope.aliyuncs.com/compatible-mode/v1"
        ).rstrip("/")
        self.model = model or os.environ.get("LLM_MODEL") or os.environ.get("BAILIAN_MODEL") or "qwen-turbo"
        self.timeout = timeout
        self.max_retries = max_retries
        self.backoff = backoff
        flag = os.environ.get("LLM_ENABLE_THINKING", "").strip().lower()
        if enable_thinking is not None:
            self.enable_thinking = enable_thinking
        elif flag in ("true", "1"):
            self.enable_thinking = True
        elif flag in ("false", "0"):
            self.enable_thinking = False
        else:
            self.enable_thinking = None
        self.usage = {"prompt": 0, "completion": 0}
        self.calls = 0

    def chat(self, messages: list[dict], temperature: float = 0.0,
             max_tokens: int = 800) -> str:
        if not self.api_key:
            raise LLMError("missing API key: set BAILIAN_API_KEY in .env or env")
        url = self.base_url + "/chat/completions"
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if self.enable_thinking is not None:
            payload["enable_thinking"] = self.enable_thinking
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        last: Optional[str] = None
        for attempt in range(self.max_retries + 1):
            req = urllib.request.Request(
                url,
                data=data,
                headers={
                    "Authorization": "Bearer " + self.api_key,
                    "Content-Type": "application/json",
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    body = json.load(resp)
                u = body.get("usage") or {}
                self.usage["prompt"] += int(u.get("prompt_tokens", 0))
                self.usage["completion"] += int(u.get("completion_tokens", 0))
                self.calls += 1
                return body["choices"][0]["message"]["content"]
            except urllib.error.HTTPError as e:
                raw = e.read().decode("utf-8", "ignore")
                last = f"HTTP {e.code}: {raw[:200]}"
                if e.code in (429, 500, 502, 503, 504):
                    if attempt < self.max_retries:
                        time.sleep(self.backoff * (2 ** attempt))
                        continue
                    if e.code == 429:
                        raise RateLimitError(last)
                    raise LLMError(last)
                raise LLMError(last)
            except (urllib.error.URLError, TimeoutError, OSError,
                    http.client.HTTPException, json.JSONDecodeError) as e:
                last = f"network error: {e}"
                if attempt < self.max_retries:
                    time.sleep(self.backoff * (2 ** attempt))
                    continue
                raise LLMError(last)
        raise LLMError(f"exhausted retries: {last}")

    def chat_json(self, messages: list[dict], temperature: float = 0.0,
                  max_tokens: int = 800) -> Any:
        return parse_json(self.chat(messages, temperature=temperature, max_tokens=max_tokens))
