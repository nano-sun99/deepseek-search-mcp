"""Search / fetch logic: dedup, quality filter, truncation, cache, local fallback."""

import hashlib
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser

from . import config
from .cache import Cache
from .http_client import ToolError, post_json

# Query parameters that only track traffic; stripped before dedup/display.
TRACKING_PARAMS = {
    "fbclid",
    "gclid",
    "yclid",
    "msclkid",
    "mc_cid",
    "mc_eid",
    "igshid",
    "spm",
    "scm",
    "share_source",
    "share_medium",
    "share_plat",
    "share_session_id",
    "share_tag",
    "unique_k",
    "vd_source",
    "ref_src",
    "ref_url",
    "ref",
    "referrer",
    "aff",
    "aff_id",
    "affiliate",
    "campaign",
    "campaign_id",
    "gspk",
    "gsxid",
    "ps_partner_key",
    "ps_xid",
    "pscd",
    "_hsenc",
    "_hsmi",
    "mkt_tok",
}

MAX_LOCAL_BYTES = 2 * 1024 * 1024


def _is_tracking(name):
    lower = name.lower()
    return lower.startswith("utm_") or lower in TRACKING_PARAMS


def normalize_url(url):
    """Canonical URL used for dedup and display (tracking params stripped)."""
    raw = (url or "").strip()
    try:
        parts = urllib.parse.urlsplit(raw)
    except Exception:
        return raw
    if not parts.scheme or not parts.netloc:
        return raw
    scheme = parts.scheme.lower()
    netloc = parts.netloc.lower()
    path = parts.path or "/"
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")
    query_pairs = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    query_pairs = [(k, v) for k, v in query_pairs if not _is_tracking(k)]
    query_pairs.sort()
    query = urllib.parse.urlencode(query_pairs)
    return urllib.parse.urlunsplit((scheme, netloc, path, query, ""))


def _cache_key(kind, payload):
    raw = json.dumps({"kind": kind, "payload": payload}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def process_results(raw_results, count, need_content):
    """Dedup by normalized URL, drop low-quality results, sort, truncate."""
    seen = {}
    order = []
    for r in raw_results or []:
        url = (r.get("url") or "").strip()
        if not url:
            continue
        key = normalize_url(url)
        score = r.get("rerank_score")
        prev = seen.get(key)
        if prev is None:
            seen[key] = r
            order.append(key)
        else:
            prev_score = prev.get("rerank_score")
            if score is not None and (prev_score is None or score > prev_score):
                seen[key] = r
    items = [seen[k] for k in order]

    min_score = config.min_rerank()
    filtered = [
        r
        for r in items
        if r.get("rerank_score") is None or r.get("rerank_score") >= min_score
    ]
    low_quality = False
    if not filtered and items:
        low_quality = True
        filtered = sorted(
            items, key=lambda r: r.get("rerank_score") or 0, reverse=True
        )[: min(3, len(items))]

    filtered.sort(
        key=lambda r: r.get("rerank_score") if r.get("rerank_score") is not None else -1,
        reverse=True,
    )
    filtered = filtered[:count]

    max_summary = config.max_summary_chars()
    max_content = config.max_content_chars()
    out = []
    for r in filtered:
        summary = (r.get("summary") or r.get("snippet") or "").strip()
        if len(summary) > max_summary:
            summary = summary[:max_summary].rstrip() + "…"
        item = {
            "title": (r.get("title") or "").strip(),
            "url": normalize_url(r.get("url") or ""),
            "site_name": r.get("site_name"),
            "date": r.get("date"),
            "summary": summary,
            "rerank_score": r.get("rerank_score"),
            "authority": r.get("authority"),
        }
        content = (r.get("content") or "").strip()
        if need_content and content:
            if len(content) > max_content:
                content = content[:max_content].rstrip() + "…"
            item["content"] = content
        out.append(item)
    return out, low_quality


def format_search_text(query, results, cached=False, low_quality=False):
    if not results:
        return f"没有搜到结果（query: {query}）"
    lines = [
        f"共 {len(results)} 条结果（query: {query}{'，来自缓存' if cached else ''}）",
        "",
    ]
    budget = config.max_output_chars()
    used = sum(len(line) + 1 for line in lines)
    shown = 0
    for i, r in enumerate(results, 1):
        block = [f"{i}. {r['title'] or '(无标题)'}", f"   URL: {r['url']}"]
        meta = []
        if r.get("site_name"):
            meta.append(f"站点: {r['site_name']}")
        if r.get("date"):
            meta.append(f"日期: {r['date']}")
        if r.get("authority") not in (None, -1):
            meta.append(f"权威性: {r['authority']}/4")
        if r.get("rerank_score") is not None:
            score = r["rerank_score"]
            meta.append(f"相关度: {score:.2f}" if isinstance(score, float) else f"相关度: {score}")
        if meta:
            block.append("   " + " | ".join(meta))
        if r.get("summary"):
            block.append(f"   摘要: {r['summary']}")
        if r.get("content"):
            block.append(f"   正文: {r['content']}")
        block.append("")
        text = "\n".join(block)
        if used + len(text) > budget and shown > 0:
            lines.append(
                f"…（输出超过 {budget} 字符上限，已省略其余 {len(results) - shown} 条；"
                "可减小 count 或单独 web_fetch）"
            )
            break
        lines.append(text)
        used += len(text) + 1
        shown += 1
    if low_quality:
        lines.append("注意：没有相关度 ≥ 1.0 的高质量结果，以上为低分兜底结果。")
    return "\n".join(lines).strip()


def format_fetch_text(data):
    lines = [f"标题: {data['title'] or '(无标题)'}", f"URL: {data['url']}"]
    if data.get("source") == "local_fallback":
        lines.append("来源: DeepSeek Fetch 失败，已降级为本地抓取")
    if data.get("cached"):
        lines.append("来源: 本地缓存")
    lines.append("")
    lines.append(data["content"])
    if data.get("truncated"):
        lines.append(f"\n…（正文已截断到 {len(data['content'])} 字符）")
    return "\n".join(lines)


def search(query, count=None, need_content=False, ori_question=None, fresh=False, cache=None):
    query = (query or "").strip()
    if not query:
        raise ToolError("query 不能为空")
    if len(query) > 10000:
        raise ToolError("query 超过 10000 字符上限")
    if count is None:
        count = config.default_count()
    count = max(1, min(50, int(count)))
    cache = cache or Cache()
    payload = {"query": query, "count": count}
    if need_content:
        payload["need_content"] = True
    if ori_question:
        payload["ori_question"] = ori_question[:10000]
    ckey = _cache_key("search", payload)
    if not fresh:
        hit = cache.get(ckey)
        if hit is not None:
            hit["cached"] = True
            return hit
    data = post_json("/v1/tools/search", payload)
    results, low_quality = process_results(data.get("results") or [], count, need_content)
    result = {
        "query": query,
        "count": len(results),
        "results": results,
        "low_quality": low_quality,
    }
    cache.set(ckey, result, config.search_ttl())
    result["cached"] = False
    return result


class _HTMLTextExtractor(HTMLParser):
    _BLOCK_TAGS = {
        "p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6",
        "section", "article", "header", "footer", "pre", "blockquote", "table",
    }
    _SKIP_TAGS = {"script", "style", "noscript", "svg", "template"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title = ""
        self._in_title = False
        self._skip = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag == "title":
            self._in_title = True
        elif tag in self._SKIP_TAGS:
            self._skip += 1
        elif tag in self._BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag == "title":
            self._in_title = False
        elif tag in self._SKIP_TAGS and self._skip > 0:
            self._skip -= 1
        elif tag in self._BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif self._skip == 0:
            self.parts.append(data)

    def text(self):
        raw = "".join(self.parts)
        raw = re.sub(r"[ \t\r\f\v]+", " ", raw)
        raw = re.sub(r"\n\s*\n+", "\n\n", raw)
        return raw.strip()


def local_fetch(url):
    """Fallback fetch without DeepSeek (static HTML / plain text only)."""
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; deepseek-search-mcp/" + config.VERSION + ")",
            "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.5",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            raw = resp.read(MAX_LOCAL_BYTES + 1)
    except urllib.error.HTTPError as e:
        raise ToolError(f"HTTP {e.code}")
    except Exception as e:
        raise ToolError(str(e))
    if len(raw) > MAX_LOCAL_BYTES:
        raw = raw[:MAX_LOCAL_BYTES]
    if "pdf" in ctype or urllib.parse.urlsplit(url).path.lower().endswith(".pdf"):
        raise ToolError("不支持 PDF")
    charset = "utf-8"
    match = re.search(r"charset=([\w-]+)", ctype)
    if match:
        charset = match.group(1)
    try:
        text = raw.decode(charset, "replace")
    except LookupError:
        text = raw.decode("utf-8", "replace")
    head = text[:2000].lower()
    if "html" in ctype or head.lstrip().startswith("<!doctype html") or "<html" in head:
        parser = _HTMLTextExtractor()
        try:
            parser.feed(text)
        except Exception:
            pass
        title = re.sub(r"\s+", " ", parser.title).strip()
        content = parser.text()
        if not content:
            raise ToolError("未提取到正文")
        return title, content
    return "", text.strip()


def fetch(url, max_chars=None, fresh=False, cache=None):
    url = (url or "").strip()
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ToolError("url 必须是带 host 的 http/https 地址")
    if parts.username or parts.password:
        raise ToolError("url 不能包含用户名或密码")
    if len(url) > 8192:
        raise ToolError("url 超过 8192 字符上限")
    if max_chars is None:
        max_chars = config.max_fetch_chars()
    max_chars = max(1000, min(100000, int(max_chars)))
    cache = cache or Cache()
    ckey = _cache_key("fetch", {"url": url, "max_chars": max_chars})
    if not fresh:
        hit = cache.get(ckey)
        if hit is not None:
            hit["cached"] = True
            return hit
    source = "deepseek"
    title = ""
    content = ""
    try:
        data = post_json("/v1/tools/fetch", {"url": url})
        title = (data.get("title") or "").strip()
        content = (data.get("content") or "").strip()
        if not content:
            raise ToolError("DeepSeek Fetch 未返回正文")
    except ToolError as e:
        if not config.local_fallback_enabled():
            raise ToolError(f"{e}（可改用内置 WebFetch）")
        try:
            title, content = local_fetch(url)
            source = "local_fallback"
        except ToolError as e2:
            raise ToolError(
                f"DeepSeek Fetch 失败：{e}；本地抓取也失败：{e2}（可改用内置 WebFetch）"
            )
    truncated = False
    if len(content) > max_chars:
        content = content[:max_chars].rstrip()
        truncated = True
    result = {
        "url": url,
        "title": title,
        "content": content,
        "truncated": truncated,
        "source": source,
    }
    cache.set(ckey, result, config.fetch_ttl())
    result["cached"] = False
    return result
