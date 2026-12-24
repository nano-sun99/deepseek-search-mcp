# deepseek-search-mcp

基于 **DeepSeek 官方 Search / Fetch API** 的 Model Context Protocol（MCP）联网搜索服务，零第三方依赖（仅 Python 标准库）。

适合 **Claude Code 接第三方模型（luluai、OpenRouter、自建代理等）** 的场景：主对话 token 走你原来的模型通道，联网搜索单独走 DeepSeek 官方接口，两边互不影响。

## 特性

- **零依赖**：只用 Python 标准库，`python3` 直接跑，不需要 venv / pip
- **两个工具**：`web_search`（联网搜索）与 `web_fetch`（抓取网页正文）
- **结果后处理**：按 `rerank_score` 过滤低质结果、URL 归一化去重（去掉 `utm_*` 等追踪参数）、摘要/正文截断、总输出预算控制
- **本地缓存**：SQLite TTL 缓存（搜索 6 小时 / 抓取 24 小时），`fresh: true` 可跳过
- **并发处理**：多个工具调用并行执行，stdout 加锁
- **抓取降级**：DeepSeek Fetch 失败（403/404/5xx）时自动降级为本地抓取（静态 HTML / 纯文本，不支持 PDF）
- **重试与错误**：408/429/5xx 指数退避重试（尊重 `Retry-After`），401/402/403/404 给出可操作错误
- **结构化输出**：同时返回文本块与 `structuredContent`（带 `outputSchema`）
- **MCP 规范**：支持协议版本协商、`instructions`、工具 `annotations`（只读/开放世界提示）

## 安装

要求 Python 3.9+，无需安装依赖。

```bash
git clone https://github.com/nano-sun99/deepseek-search-mcp.git
cd deepseek-search-mcp
python3 -m unittest discover -s tests -v
```

也可以安装成命令（可选）：

```bash
pipx install .
# 或
uv tool install .
```

## 配置 Key

按优先级读取：

1. 环境变量 `DEEPSEEK_API_KEY`
2. 环境变量 `DEEPSEEK_SEARCH_KEY`
3. 文件 `DEEPSEEK_SEARCH_KEY_FILE` 指定的路径
4. 默认文件 `~/.config/deepseek-search-mcp/key`

```bash
mkdir -p ~/.config/deepseek-search-mcp
printf '%s' 'sk-你的key' > ~/.config/deepseek-search-mcp/key
chmod 600 ~/.config/deepseek-search-mcp/key
```

## 接入 Claude Code

```bash
claude mcp add --scope user websearch -- python3 /path/to/deepseek-search-mcp/server.py
```

然后在 `~/.claude/settings.json` 中禁用内置 WebSearch，并放行本 MCP 工具：

```json
{
  "permissions": {
    "deny": ["WebSearch"],
    "allow": ["mcp__websearch__web_search", "mcp__websearch__web_fetch"]
  }
}
```

> 注意：不要给这个 server 加 `"alwaysLoad": true`。在开启工具搜索（tool search）的长会话里，`alwaysLoad` 工具在上下文压缩后可能出现「提示已可用但实际不在工具表」的情况，导致模型无法调用；保持默认延迟加载，由 ToolSearch 按需加载即可。

## 接入其他 MCP 客户端

```json
{
  "mcpServers": {
    "websearch": {
      "command": "python3",
      "args": ["/path/to/deepseek-search-mcp/server.py"],
      "env": {
        "DEEPSEEK_API_KEY": "sk-你的key"
      }
    }
  }
}
```

或安装后：

```json
{
  "mcpServers": {
    "websearch": {
      "command": "deepseek-search-mcp"
    }
  }
}
```

## 工具

### `web_search`

用 DeepSeek 官方 `POST /v1/tools/search` 搜索网页。

| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `query` | string | 必填 | 搜索词，支持 `site:`、`lang:`、`after:`、`before:`、`"精确短语"`、`-排除词` |
| `count` | integer | 5 | 返回条数 1~50（价格与条数无关） |
| `need_content` | boolean | false | 是否附带网页正文（会截断） |
| `ori_question` | string | - | 触发搜索的原始问题，帮助理解意图 |
| `fresh` | boolean | false | 跳过本地缓存 |

返回：标题、URL、站点、日期、权威性、相关度、摘要（可选正文）。

### `web_fetch`

用 DeepSeek 官方 `POST /v1/tools/fetch` 抓取网页正文，失败时自动降级为本地抓取。

| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `url` | string | 必填 | http/https 地址 |
| `max_chars` | integer | 20000 | 正文最大字符数 1000~100000 |
| `fresh` | boolean | false | 跳过本地缓存 |

## 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `DEEPSEEK_API_KEY` | - | DeepSeek 官方 API Key |
| `DEEPSEEK_SEARCH_KEY` | - | 备用 Key 变量名 |
| `DEEPSEEK_SEARCH_KEY_FILE` | `~/.config/deepseek-search-mcp/key` | Key 文件路径 |
| `DEEPSEEK_BASE_URL` | `https://api.deepseek.com` | API 地址 |
| `DEEPSEEK_SEARCH_CACHE` | `1` | 是否启用缓存 |
| `DEEPSEEK_SEARCH_CACHE_DIR` | `~/.cache/deepseek-search-mcp` | 缓存目录 |
| `DEEPSEEK_SEARCH_CACHE_TTL` | `21600` | 搜索缓存秒数 |
| `DEEPSEEK_FETCH_CACHE_TTL` | `86400` | 抓取缓存秒数 |
| `DEEPSEEK_SEARCH_MIN_RERANK` | `1.0` | 低于此相关度的结果丢弃 |
| `DEEPSEEK_SEARCH_DEFAULT_COUNT` | `5` | 默认返回条数 |
| `DEEPSEEK_SEARCH_MAX_SUMMARY_CHARS` | `400` | 单条摘要上限 |
| `DEEPSEEK_SEARCH_MAX_CONTENT_CHARS` | `3000` | 单条正文上限 |
| `DEEPSEEK_SEARCH_MAX_OUTPUT_CHARS` | `6000` | 文本输出总预算 |
| `DEEPSEEK_FETCH_MAX_CHARS` | `20000` | 抓取正文默认上限 |
| `DEEPSEEK_FETCH_LOCAL_FALLBACK` | `1` | DeepSeek Fetch 失败时本地降级 |
| `DEEPSEEK_SEARCH_TIMEOUT` | `30` | HTTP 超时秒数 |
| `DEEPSEEK_SEARCH_MAX_WORKERS` | `4` | 并发工具调用数 |

## 架构

```
Claude Code ──(主对话 token)──▶ luluai / 任意 Anthropic 兼容端点
     │
     └──(MCP stdio)──▶ websearch (本服务)
                          ├─ POST /v1/tools/search  ──▶ DeepSeek 官方搜索
                          ├─ POST /v1/tools/fetch   ──▶ DeepSeek 官方抓取
                          ├─ SQLite TTL 缓存
                          └─ 本地抓取降级（Fetch 失败时）
```

为什么必须用 MCP：Claude Code 内置 WebSearch 是**服务端工具**，由接收请求的 API 端执行；第三方中转不实现它。MCP 工具由客户端执行，因此可以把搜索单独路由到 DeepSeek 官方，而主对话 token 继续走原通道。

## 计费

DeepSeek Search / Fetch API 按**成功请求次数**计费：每 1,000 次 5 元（约 $0.75），失败、无结果、超时不计费。本服务不调用 DeepSeek 模型，不产生官方模型 token 费用。

## 隐私

搜索词与抓取 URL 会发送到 DeepSeek 官方 API（数据存储在中国）。缓存保存在本地 `~/.cache/deepseek-search-mcp/cache.sqlite`（权限 600）。敏感信息请勿搜索。

## 开发

```bash
python3 -m unittest discover -s tests -v
```

## License

MIT
