import io
import json
import os
import tempfile
import time
import unittest
from unittest import mock

from deepseek_search_mcp import search as search_mod
from deepseek_search_mcp import server as server_mod
from deepseek_search_mcp.cache import Cache
from deepseek_search_mcp.http_client import ToolError


class FakeResponse:
    def __init__(self, body, content_type="text/html; charset=utf-8"):
        self._body = body
        self.headers = {"Content-Type": content_type}

    def read(self, n=-1):
        return self._body if n < 0 else self._body[:n]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class SearchLogicTests(unittest.TestCase):
    def test_normalize_url_strips_tracking_and_fragment(self):
        url = "HTTPS://Example.com/a/b/?utm_source=x&b=2&a=1&fbclid=z#frag"
        self.assertEqual(
            search_mod.normalize_url(url), "https://example.com/a/b?a=1&b=2"
        )
        self.assertEqual(
            search_mod.normalize_url("https://example.com/a/b/?utm_medium=y"),
            "https://example.com/a/b",
        )
        self.assertEqual(
            search_mod.normalize_url(
                "https://docs.example.com/p?gspk=x&pscd=y&ps_partner_key=z&id=7"
            ),
            "https://docs.example.com/p?id=7",
        )

    def test_process_results_dedup_filter_sort_count(self):
        raw = [
            {"title": "A", "url": "https://a.com/x?utm_source=1", "summary": "s", "rerank_score": 2.0},
            {"title": "A dup", "url": "https://a.com/x", "summary": "s2", "rerank_score": 1.5},
            {"title": "Low", "url": "https://low.com/", "summary": "s", "rerank_score": 0.2},
            {"title": "B", "url": "https://b.com/", "summary": "s", "rerank_score": 2.5},
        ]
        out, low = search_mod.process_results(raw, count=5, need_content=False)
        self.assertFalse(low)
        self.assertEqual([r["title"] for r in out], ["B", "A"])
        self.assertEqual(out[1]["url"], "https://a.com/x")

    def test_process_results_low_quality_fallback(self):
        raw = [
            {"title": "A", "url": "https://a.com/", "summary": "s", "rerank_score": 0.2},
            {"title": "B", "url": "https://b.com/", "summary": "s", "rerank_score": 0.1},
        ]
        out, low = search_mod.process_results(raw, count=5, need_content=False)
        self.assertTrue(low)
        self.assertEqual([r["title"] for r in out], ["A", "B"])

    def test_process_results_truncates_summary_and_content(self):
        raw = [
            {
                "title": "A",
                "url": "https://a.com/",
                "summary": "x" * 1000,
                "content": "y" * 10000,
                "rerank_score": 2.0,
            }
        ]
        out, _ = search_mod.process_results(raw, count=5, need_content=True)
        self.assertLessEqual(len(out[0]["summary"]), 401)
        self.assertTrue(out[0]["summary"].endswith("…"))
        self.assertLessEqual(len(out[0]["content"]), 3001)
        self.assertTrue(out[0]["content"].endswith("…"))

    def test_format_search_text_respects_budget(self):
        results = [
            {"title": f"T{i}", "url": f"https://e.com/{i}", "summary": "s" * 400, "rerank_score": 2.0}
            for i in range(50)
        ]
        text = search_mod.format_search_text("q", results)
        self.assertIn("输出超过", text)
        self.assertLess(len(text), 7000)


class CacheTests(unittest.TestCase):
    def test_set_get_and_expire(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Cache(path=os.path.join(tmp, "c.sqlite"), enabled=True)
            cache.set("k", {"v": 1}, ttl=60)
            self.assertEqual(cache.get("k"), {"v": 1})
            cache.set("k2", {"v": 2}, ttl=0.01)
            time.sleep(0.05)
            self.assertIsNone(cache.get("k2"))
            cache.close()

    def test_disabled_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Cache(path=os.path.join(tmp, "c.sqlite"), enabled=False)
            cache.set("k", {"v": 1}, ttl=60)
            self.assertIsNone(cache.get("k"))


class SearchFetchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cache = Cache(path=os.path.join(self.tmp.name, "c.sqlite"), enabled=True)

    def tearDown(self):
        self.cache.close()
        self.tmp.cleanup()

    def test_search_caches_and_fresh_bypasses(self):
        api_result = {
            "results": [
                {"title": "A", "url": "https://a.com/", "summary": "s", "rerank_score": 2.0}
            ]
        }
        with mock.patch.object(search_mod, "post_json", return_value=api_result) as m:
            first = search_mod.search("hello", cache=self.cache)
            self.assertFalse(first["cached"])
            second = search_mod.search("hello", cache=self.cache)
            self.assertTrue(second["cached"])
            search_mod.search("hello", fresh=True, cache=self.cache)
            self.assertEqual(m.call_count, 2)

    def test_fetch_falls_back_to_local(self):
        with mock.patch.object(search_mod, "post_json", side_effect=ToolError("HTTP 403")):
            with mock.patch.object(search_mod, "local_fetch", return_value=("T", "body")) as lf:
                data = search_mod.fetch("https://example.com/", cache=self.cache)
        self.assertEqual(data["source"], "local_fallback")
        self.assertEqual(data["title"], "T")
        self.assertEqual(data["content"], "body")
        lf.assert_called_once()

    def test_fetch_rejects_bad_url(self):
        with self.assertRaises(ToolError):
            search_mod.fetch("ftp://example.com/", cache=self.cache)
        with self.assertRaises(ToolError):
            search_mod.fetch("https://user:pass@example.com/", cache=self.cache)

    def test_local_fetch_extracts_html(self):
        html = b"<html><head><title>Hello</title><style>x{}</style></head><body><p>World</p><script>bad()</script></body></html>"
        with mock.patch("urllib.request.urlopen", return_value=FakeResponse(html)):
            title, content = search_mod.local_fetch("https://example.com/")
        self.assertEqual(title, "Hello")
        self.assertIn("World", content)
        self.assertNotIn("bad()", content)


class ServerProtocolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cache = Cache(path=os.path.join(self.tmp.name, "c.sqlite"), enabled=True)

    def tearDown(self):
        self.cache.close()
        self.tmp.cleanup()

    def _call(self, msg):
        out = []
        executor = mock.Mock()
        executor.submit.side_effect = lambda fn: fn()
        server_mod.handle_message(msg, self.cache, executor, out.append)
        return out

    def test_initialize(self):
        out = self._call(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-06-18"},
            }
        )
        self.assertEqual(out[0]["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(out[0]["result"]["serverInfo"]["name"], "websearch")
        self.assertIn("instructions", out[0]["result"])

    def test_tools_list(self):
        out = self._call({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names = [t["name"] for t in out[0]["result"]["tools"]]
        self.assertEqual(names, ["web_search", "web_fetch"])
        for tool in out[0]["result"]["tools"]:
            self.assertTrue(tool["annotations"]["readOnlyHint"])
            self.assertIn("outputSchema", tool)

    def test_unknown_tool(self):
        out = self._call(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "nope", "arguments": {}},
            }
        )
        self.assertEqual(out[0]["error"]["code"], -32602)

    def test_invalid_args_return_is_error(self):
        out = self._call(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "web_search", "arguments": {"query": ""}},
            }
        )
        self.assertTrue(out[0]["result"]["isError"])
        self.assertIn("query", out[0]["result"]["content"][0]["text"])

    def test_search_tool_success(self):
        api_result = {
            "results": [
                {"title": "A", "url": "https://a.com/", "summary": "s", "rerank_score": 2.0}
            ]
        }
        with mock.patch.object(search_mod, "post_json", return_value=api_result):
            out = self._call(
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {"name": "web_search", "arguments": {"query": "hi"}},
                }
            )
        result = out[0]["result"]
        self.assertFalse(result["isError"])
        self.assertEqual(result["structuredContent"]["results"][0]["title"], "A")
        self.assertIn("https://a.com/", result["content"][0]["text"])

    def test_unknown_method(self):
        out = self._call({"jsonrpc": "2.0", "id": 6, "method": "foo/bar"})
        self.assertEqual(out[0]["error"]["code"], -32601)


if __name__ == "__main__":
    unittest.main()
