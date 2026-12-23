"""DeepSeek API key resolution."""

import os

from . import config


def read_key():
    """Resolve the DeepSeek API key.

    Order: DEEPSEEK_API_KEY -> DEEPSEEK_SEARCH_KEY -> key file
    (DEEPSEEK_SEARCH_KEY_FILE or ~/.config/deepseek-search-mcp/key).
    """
    for name in ("DEEPSEEK_API_KEY", "DEEPSEEK_SEARCH_KEY"):
        value = os.environ.get(name, "").strip()
        if value:
            return value
    path = config.key_file()
    try:
        with open(path, "r", encoding="utf-8") as f:
            value = f.read().strip()
    except FileNotFoundError:
        value = ""
    except OSError as e:
        raise RuntimeError(f"无法读取 key 文件 {path}: {e}")
    if value:
        return value
    raise RuntimeError(
        "未找到 DeepSeek API Key：请设置环境变量 DEEPSEEK_API_KEY，"
        f"或把 key 写入 {path}（权限 600）"
    )
