"""MCP stdio server exposing DeepSeek official Web Search & Fetch."""

import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

from . import config
from . import search as search_mod
from .cache import Cache
from .http_client import ToolError

SUPPORTED_PROTOCOLS = ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"]

INSTRUCTIONS = (
    "联网搜索默认使用 web_search 工具（内置 WebSearch 已禁用）。"
    "需要网页正文时优先用内置 WebFetch（免费）；内置 WebFetch 失败或需要国内站点正文时用 web_fetch。"
    "回答涉及网络信息时给出结果中的 URL。query 支持 site:、lang:、after:、before:、\"精确短语\"、-排除词 等语法。"
    "搜索请求会发送到 DeepSeek 官方 API，敏感信息不要搜索。"
)

SEARCH_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "query": {"type": "string"},
        "count": {"type": "integer"},
        "cached": {"type": "boolean"},
        "low_quality": {"type": "boolean"},
        "results": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "url": {"type": "string"},
                    "site_name": {"type": ["string", "null"]},
                    "date": {"type": ["string", "null"]},
                    "summary": {"type": "string"},
                    "rerank_score": {"type": ["number", "null"]},
                    "authority": {"type": ["integer", "null"]},
                    "content": {"type": "string"},
                },
                "required": ["title", "url", "summary"],
            },
        },
    },
    "required": ["query", "count", "cached", "results"],
}

FETCH_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "url": {"type": "string"},
        "title": {"type": "string"},
        "content": {"type": "string"},
        "truncated": {"type": "boolean"},
        "source": {"type": "string", "enum": ["deepseek", "local_fallback"]},
        "cached": {"type": "boolean"},
    },
    "required": ["url", "title", "content", "truncated", "source", "cached"],
}

TOOLS = [
    {
        "name": "web_search",
        "title": "Web Search (DeepSeek)",
        "description": (
            "用 DeepSeek 官方搜索 API 联网搜索网页，返回按相关度排序的标题、链接、日期、站点和摘要。"
            "这是默认的联网搜索工具（内置 WebSearch 不可用）。"
            "不抓取网页正文——需要正文时用 web_fetch 或内置 WebFetch。"
            "query 支持 site:、lang:、after:、before:、\"精确短语\"、-排除词 语法。"
            "默认返回 5 条，结果缓存 6 小时；传 fresh=true 可跳过缓存。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 10000,
                    "description": "搜索词（1~10000 字符）",
                },
                "count": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 50,
                    "default": 5,
                    "description": "返回条数（默认 5，最多 50；价格与条数无关）",
                },
                "need_content": {
                    "type": "boolean",
                    "default": False,
                    "description": "是否附带网页正文（默认 false；正文较长会截断）",
                },
                "ori_question": {
                    "type": "string",
                    "maxLength": 10000,
                    "description": "触发搜索的用户原始问题，帮助理解搜索意图（可选）",
                },
                "fresh": {
                    "type": "boolean",
                    "default": False,
                    "description": "跳过本地缓存强制重新搜索（默认 false）",
                },
            },
            "required": ["query"],
            "additionalProperties": False,
        },
        "outputSchema": SEARCH_OUTPUT_SCHEMA,
        "annotations": {
            "title": "Web Search",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": True,
        },
    },
    {
        "name": "web_fetch",
        "title": "Web Fetch (DeepSeek)",
        "description": (
            "用 DeepSeek 官方抓取 API 读取一个 http/https 网页，返回标题和 Markdown 正文；"
            "失败时自动降级为本地抓取（不支持 PDF）。"
            "优先用内置 WebFetch（免费）；内置 WebFetch 失败或需要国内站点正文时用本工具。"
            "默认截断到 20000 字符，结果缓存 24 小时；传 fresh=true 可跳过缓存。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "format": "uri",
                    "description": "要抓取的 http/https 网页地址",
                },
                "max_chars": {
                    "type": "integer",
                    "minimum": 1000,
                    "maximum": 100000,
                    "default": 20000,
                    "description": "返回正文最大字符数（默认 20000）",
                },
                "fresh": {
                    "type": "boolean",
                    "default": False,
                    "description": "跳过本地缓存（默认 false）",
                },
            },
            "required": ["url"],
            "additionalProperties": False,
        },
        "outputSchema": FETCH_OUTPUT_SCHEMA,
        "annotations": {
            "title": "Web Fetch",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": True,
        },
    },
]


def _text_result(text, structured=None, is_error=False):
    result = {"content": [{"type": "text", "text": text}], "isError": is_error}
    if structured is not None:
        result["structuredContent"] = structured
    return result


def call_tool(name, args, cache):
    """Execute a tool. Returns an MCP result dict, or None for unknown tools."""
    if name == "web_search":
        query = args.get("query")
        if not isinstance(query, str) or not query.strip():
            return _text_result("错误：query 必须是非空字符串", is_error=True)
        count = args.get("count")
        if count is not None and (
            not isinstance(count, int) or isinstance(count, bool) or count < 1 or count > 50
        ):
            return _text_result("错误：count 必须是 1~50 的整数", is_error=True)
        ori_question = args.get("ori_question")
        if ori_question is not None and not isinstance(ori_question, str):
            return _text_result("错误：ori_question 必须是字符串", is_error=True)
        try:
            data = search_mod.search(
                query,
                count=count,
                need_content=bool(args.get("need_content", False)),
                ori_question=ori_question,
                fresh=bool(args.get("fresh", False)),
                cache=cache,
            )
        except ToolError as e:
            return _text_result(f"搜索失败：{e}", is_error=True)
        text = search_mod.format_search_text(
            data["query"],
            data["results"],
            cached=data.get("cached", False),
            low_quality=data.get("low_quality", False),
        )
        structured = {
            "query": data["query"],
            "count": data["count"],
            "cached": bool(data.get("cached")),
            "low_quality": bool(data.get("low_quality")),
            "results": data["results"],
        }
        return _text_result(text, structured)

    if name == "web_fetch":
        url = args.get("url")
        if not isinstance(url, str) or not url.strip():
            return _text_result("错误：url 必须是非空字符串", is_error=True)
        max_chars = args.get("max_chars")
        if max_chars is not None and (
            not isinstance(max_chars, int)
            or isinstance(max_chars, bool)
            or max_chars < 1000
            or max_chars > 100000
        ):
            return _text_result("错误：max_chars 必须是 1000~100000 的整数", is_error=True)
        try:
            data = search_mod.fetch(
                url,
                max_chars=max_chars,
                fresh=bool(args.get("fresh", False)),
                cache=cache,
            )
        except ToolError as e:
            return _text_result(f"抓取失败：{e}", is_error=True)
        text = search_mod.format_fetch_text(data)
        structured = {
            "url": data["url"],
            "title": data["title"],
            "content": data["content"],
            "truncated": data["truncated"],
            "source": data["source"],
            "cached": bool(data.get("cached")),
        }
        return _text_result(text, structured)

    return None


def handle_message(msg, cache, executor, write):
    method = msg.get("method")
    msg_id = msg.get("id")
    params = msg.get("params") or {}

    if method == "initialize":
        proto = params.get("protocolVersion") or "2024-11-05"
        if proto not in SUPPORTED_PROTOCOLS:
            proto = SUPPORTED_PROTOCOLS[0]
        write(
            {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "protocolVersion": proto,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": config.SERVER_NAME, "version": config.VERSION},
                    "instructions": INSTRUCTIONS,
                },
            }
        )
        return

    if method in (
        "notifications/initialized",
        "notifications/cancelled",
        "notifications/roots/list_changed",
    ):
        return

    if method == "ping":
        write({"jsonrpc": "2.0", "id": msg_id, "result": {}})
        return

    if method == "tools/list":
        write({"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}})
        return

    if method == "tools/call":
        def run():
            try:
                name = params.get("name")
                args = params.get("arguments") or {}
                if not isinstance(args, dict):
                    result = _text_result("错误：arguments 必须是对象", is_error=True)
                else:
                    result = call_tool(name, args, cache)
                if result is None:
                    write(
                        {
                            "jsonrpc": "2.0",
                            "id": msg_id,
                            "error": {"code": -32602, "message": f"未知工具: {name}"},
                        }
                    )
                else:
                    write({"jsonrpc": "2.0", "id": msg_id, "result": result})
            except Exception as e:  # never let a worker kill the server
                write(
                    {
                        "jsonrpc": "2.0",
                        "id": msg_id,
                        "error": {"code": -32603, "message": f"内部错误: {e}"},
                    }
                )

        executor.submit(run)
        return

    if msg_id is None:
        return
    write(
        {
            "jsonrpc": "2.0",
            "id": msg_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }
    )


def main():
    cache = Cache()
    executor = ThreadPoolExecutor(max_workers=config.max_workers())
    write_lock = threading.Lock()

    def write(obj):
        line = json.dumps(obj, ensure_ascii=False)
        with write_lock:
            sys.stdout.write(line + "\n")
            sys.stdout.flush()

    try:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(msg, dict):
                continue
            try:
                handle_message(msg, cache, executor, write)
            except Exception as e:
                if msg.get("id") is not None:
                    write(
                        {
                            "jsonrpc": "2.0",
                            "id": msg.get("id"),
                            "error": {"code": -32603, "message": str(e)},
                        }
                    )
    finally:
        executor.shutdown(wait=False)
        cache.close()


if __name__ == "__main__":
    main()
