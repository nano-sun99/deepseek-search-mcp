"""Runtime configuration (all overridable via environment variables)."""

import os

from . import __version__

VERSION = __version__
SERVER_NAME = "websearch"


def _env_int(name, default):
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _env_float(name, default):
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _env_bool(name, default=True):
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off", "")


def base_url():
    return os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/")


def key_file():
    return os.environ.get("DEEPSEEK_SEARCH_KEY_FILE") or os.path.expanduser(
        "~/.config/deepseek-search-mcp/key"
    )


def cache_path():
    cache_dir = os.environ.get("DEEPSEEK_SEARCH_CACHE_DIR") or os.path.join(
        os.environ.get("XDG_CACHE_HOME", os.path.expanduser("~/.cache")),
        "deepseek-search-mcp",
    )
    return os.path.join(cache_dir, "cache.sqlite")


def cache_enabled():
    return _env_bool("DEEPSEEK_SEARCH_CACHE", True)


def search_ttl():
    return _env_int("DEEPSEEK_SEARCH_CACHE_TTL", 6 * 3600)


def fetch_ttl():
    return _env_int("DEEPSEEK_FETCH_CACHE_TTL", 24 * 3600)


def min_rerank():
    return _env_float("DEEPSEEK_SEARCH_MIN_RERANK", 1.0)


def default_count():
    return _env_int("DEEPSEEK_SEARCH_DEFAULT_COUNT", 5)


def max_summary_chars():
    return _env_int("DEEPSEEK_SEARCH_MAX_SUMMARY_CHARS", 400)


def max_content_chars():
    return _env_int("DEEPSEEK_SEARCH_MAX_CONTENT_CHARS", 3000)


def max_output_chars():
    return _env_int("DEEPSEEK_SEARCH_MAX_OUTPUT_CHARS", 6000)


def max_fetch_chars():
    return _env_int("DEEPSEEK_FETCH_MAX_CHARS", 20000)


def http_timeout():
    return _env_int("DEEPSEEK_SEARCH_TIMEOUT", 30)


def max_workers():
    return max(1, _env_int("DEEPSEEK_SEARCH_MAX_WORKERS", 4))


def local_fallback_enabled():
    return _env_bool("DEEPSEEK_FETCH_LOCAL_FALLBACK", True)


def debug():
    return _env_bool("DEEPSEEK_SEARCH_DEBUG", False)
