"""HTTP client for DeepSeek API with retries and actionable errors."""

import json
import random
import time
import urllib.error
import urllib.request

from . import config
from .key import read_key


class ToolError(Exception):
    """Error surfaced to the model as an MCP tool result with isError=true."""


def _sleep_for(attempt, retry_after=None):
    if retry_after:
        try:
            delay = min(float(retry_after), 10.0)
            time.sleep(max(delay, 0.2))
            return
        except (TypeError, ValueError):
            pass
    time.sleep(min(1.0 * (2 ** attempt) + random.uniform(0, 0.3), 8.0))


def post_json(path, payload, timeout=None):
    key = read_key()
    url = config.base_url() + path
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    timeout = timeout or config.http_timeout()
    last_err = None
    for attempt in range(3):
        req = urllib.request.Request(
            url,
            data=data,
            method="POST",
            headers={
                "Authorization": "Bearer " + key,
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "deepseek-search-mcp/" + config.VERSION,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", "replace")
                try:
                    return json.loads(raw)
                except json.JSONDecodeError:
                    raise ToolError("DeepSeek API 返回了非 JSON 响应")
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode("utf-8", "replace")[:500]
            except Exception:
                pass
            if e.code == 401:
                raise ToolError("DeepSeek API Key 无效或缺失（401）")
            if e.code == 402:
                raise ToolError("DeepSeek 账户余额不足（402），请充值后重试")
            if e.code == 403:
                raise ToolError("请求被拒绝（403）" + ("：" + body if body else ""))
            if e.code == 404:
                raise ToolError("未获取到可用内容（404）" + ("：" + body if body else ""))
            if e.code == 413:
                raise ToolError("请求体过大（413）")
            if e.code in (408, 429) or 500 <= e.code < 600:
                last_err = ToolError(f"DeepSeek API 暂时不可用（HTTP {e.code}），重试后仍失败")
                if attempt < 2:
                    retry_after = e.headers.get("Retry-After") if e.headers else None
                    _sleep_for(attempt, retry_after)
                    continue
                raise last_err
            raise ToolError(
                f"DeepSeek API 错误（HTTP {e.code}）" + ("：" + body if body else "")
            )
        except urllib.error.URLError as e:
            last_err = ToolError(f"网络错误：{e.reason}")
            if attempt < 2:
                _sleep_for(attempt)
                continue
            raise last_err
        except TimeoutError:
            last_err = ToolError("请求超时")
            if attempt < 2:
                _sleep_for(attempt)
                continue
            raise last_err
        except OSError as e:
            last_err = ToolError(f"网络错误：{e}")
            if attempt < 2:
                _sleep_for(attempt)
                continue
            raise last_err
    raise last_err or ToolError("请求失败")
