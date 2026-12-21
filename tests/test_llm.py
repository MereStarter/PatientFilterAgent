"""llm 封装单元测试（parse_json / 重试 / 429）。"""
import io
import json
import unittest
import urllib.error
from unittest import mock

from src.agent.llm import LLMClient, RateLimitError, parse_json


class TestParseJson(unittest.TestCase):
    def test_plain(self):
        self.assertEqual(parse_json('{"a": 1}'), {"a": 1})

    def test_fenced(self):
        self.assertEqual(parse_json('```json\n{"a": 1}\n```'), {"a": 1})

    def test_with_prose(self):
        self.assertEqual(parse_json('结果如下: {"a": 1} 完毕'), {"a": 1})

    def test_array(self):
        self.assertEqual(parse_json('[1, 2]'), [1, 2])

    def test_invalid(self):
        with self.assertRaises(ValueError):
            parse_json("no json at all")


class _Resp:
    def __init__(self, payload):
        self._payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return json.dumps(self._payload).encode()


class TestLLMClient(unittest.TestCase):
    def test_explicit_thinking_mode_in_payload(self):
        response = _Resp({"choices": [{"message": {"content": "ok"}}], "usage": {}})
        captured = {}

        def fake_urlopen(req, timeout=None):
            captured.update(json.loads(req.data))
            return response

        with mock.patch("src.agent.llm.urllib.request.urlopen", side_effect=fake_urlopen):
            client = LLMClient(api_key="k", base_url="http://x", model="m",
                               enable_thinking=False, max_retries=0)
            self.assertEqual(client.chat([{"role": "user", "content": "hi"}]), "ok")
        self.assertIs(captured["enable_thinking"], False)

    def test_ok_call(self):
        payload = {
            "choices": [{"message": {"content": "hi"}}],
            "usage": {"prompt_tokens": 7, "completion_tokens": 3},
        }
        with mock.patch("src.agent.llm.urllib.request.urlopen", return_value=_Resp(payload)):
            c = LLMClient(api_key="k", base_url="http://x", model="m", max_retries=0)
            self.assertEqual(c.chat([{"role": "user", "content": "hi"}]), "hi")
            self.assertEqual(c.usage, {"prompt": 7, "completion": 3})
            self.assertEqual(c.calls, 1)

    def test_rate_limit_raises_after_retries(self):
        err = urllib.error.HTTPError(
            "http://x", 429, "Too Many", {}, io.BytesIO(b'{"error":"limit"}')
        )
        with mock.patch("src.agent.llm.urllib.request.urlopen", side_effect=err), \
             mock.patch("src.agent.llm.time.sleep", return_value=None):
            c = LLMClient(api_key="k", base_url="http://x", model="m",
                          max_retries=2, backoff=0.01)
            with self.assertRaises(RateLimitError):
                c.chat([{"role": "user", "content": "hi"}])

    def test_retry_then_ok(self):
        err = urllib.error.HTTPError(
            "http://x", 500, "boom", {}, io.BytesIO(b"{}")
        )
        ok = _Resp({"choices": [{"message": {"content": "ok"}}], "usage": {}})
        calls = {"n": 0}

        def fake_urlopen(req, timeout=None):
            calls["n"] += 1
            if calls["n"] == 1:
                raise err
            return ok

        with mock.patch("src.agent.llm.urllib.request.urlopen", side_effect=fake_urlopen), \
             mock.patch("src.agent.llm.time.sleep", return_value=None):
            c = LLMClient(api_key="k", base_url="http://x", model="m",
                          max_retries=2, backoff=0.01)
            self.assertEqual(c.chat([{"role": "user", "content": "hi"}]), "ok")


if __name__ == "__main__":
    unittest.main()
