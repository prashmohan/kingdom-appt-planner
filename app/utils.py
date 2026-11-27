"""Shared utility functions for parsing, formatting, and validation."""

import json
import math
import re
from typing import Any

MAX_RESOURCE_VALUE = 100_000_000
_THOUSANDS_SEP_RE = re.compile(r"^[+-]?\d{1,3}([.,\s]\d{3})+$")


def parse_resource_int(
    raw: Any,
    max_val: int = MAX_RESOURCE_VALUE,
    strict: bool = False,
) -> int:
    """Safely parse a resource count or speedup minutes integer across locales.

    Handles thousands separators (e.g. '130.000', '1,234,567', '130\u00a0000'),
    decimals ('12.5'), Unicode decimal numerals (Arabic/Bengali), and clamps to
    [0, max_val] to prevent SQLite 64-bit integer overflow.
    """
    if raw is None or isinstance(raw, bool):
        return 0
    if isinstance(raw, int):
        return max(0, min(raw, max_val))
    if isinstance(raw, float):
        if not math.isfinite(raw):
            if strict:
                raise ValueError(f"Non-finite resource value: {raw!r}")
            return 0
        return max(0, min(int(raw), max_val))

    s = str(raw).strip()
    if not s:
        return 0

    # Normalize Unicode base-10 decimal digits (e.g. Arabic-Indic, Bengali) to ASCII 0-9.
    # Use isdecimal() rather than isdigit() so superscripts like '²' don't trigger ValueError.
    s = "".join(str(int(ch)) if ch.isdecimal() else ch for ch in s)

    # Check if string uses '.', ',', or whitespace (including NBSP) as thousands separator
    if _THOUSANDS_SEP_RE.match(s):
        cleaned = re.sub(r"[.,\s]", "", s)
        val = int(cleaned)
        return max(0, min(val, max_val))

    # Strip all whitespace (including non-breaking spaces such as \u00a0 and \u202f)
    s_no_space = re.sub(r"\s+", "", s)
    if "," in s_no_space and "." not in s_no_space:
        parts = s_no_space.split(",")
        if (
            len(parts) == 2
            and len(parts[1]) == 3
            and parts[0].isdecimal()
            and parts[1].isdecimal()
        ):
            s_no_space = "".join(parts)
        else:
            s_no_space = s_no_space.replace(",", ".")
    else:
        s_no_space = s_no_space.replace(",", "")

    try:
        if "." in s_no_space:
            fval = float(s_no_space)
            if not math.isfinite(fval):
                raise ValueError(f"Non-finite resource value: {raw!r}")
            val = int(fval)
        else:
            val = int(s_no_space)
    except (ValueError, OverflowError):
        if strict:
            raise ValueError(f"Invalid numeric resource value: {raw!r}") from None
        return 0

    return max(0, min(val, max_val))


def parse_json_list(raw: Any, default: list | None = None) -> list[Any]:
    """Safely parse a JSON string or return existing list."""
    if not raw:
        return default if default is not None else []
    if isinstance(raw, list):
        return raw
    if not isinstance(raw, str):
        return default if default is not None else []
    try:
        val = json.loads(raw)
        return val if isinstance(val, list) else (default or [])
    except (json.JSONDecodeError, TypeError):
        return default if default is not None else []


def parse_json_dict(raw: Any, default: dict | None = None) -> dict[str, Any]:
    """Safely parse a JSON string or return existing dict."""
    if not raw:
        return default if default is not None else {}
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        return default if default is not None else {}
    try:
        val = json.loads(raw)
        return val if isinstance(val, dict) else (default or {})
    except (json.JSONDecodeError, TypeError):
        return default if default is not None else {}


def validate_safe_url(url: str | None) -> str | None:
    """Ensure URL uses only safe HTTP(S) or static relative schemes."""
    if not url or not isinstance(url, str):
        return None
    cleaned = url.strip()
    if cleaned.startswith(("http://", "https://", "/static/")):
        return cleaned
    return None


def parse_backpack_urls(raw: Any) -> list[str]:
    """Parse single URL string or JSON array of URLs into a validated list of safe URLs."""
    if not raw:
        return []
    candidates: list[Any]
    if isinstance(raw, list):
        candidates = raw
    elif isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return []
        if stripped.startswith("["):
            try:
                parsed = json.loads(stripped)
                candidates = parsed if isinstance(parsed, list) else []
            except (json.JSONDecodeError, TypeError):
                candidates = []
        else:
            candidates = [stripped]
    else:
        return []

    urls: list[str] = []
    for item in candidates:
        safe = validate_safe_url(item)
        if safe and safe not in urls:
            urls.append(safe)
    return urls


def serialize_backpack_urls(urls: list[str]) -> str | None:
    """Serialize validated screenshot URLs (plain string for 1 image, JSON array for 2+)."""
    clean_urls = parse_backpack_urls(urls)
    if not clean_urls:
        return None
    if len(clean_urls) == 1:
        return clean_urls[0]
    return json.dumps(clean_urls)


def format_minutes(total_minutes: int) -> str:
    """Format total minutes into human-readable duration strings (e.g. 1d 2h 5m)."""
    if not total_minutes:
        return "0m"
    days = total_minutes // 1440
    hours = (total_minutes % 1440) // 60
    minutes = total_minutes % 60

    parts = []
    if days > 0:
        parts.append(f"{days}d")
    if hours > 0:
        parts.append(f"{hours}h")
    if minutes > 0 or not parts:
        parts.append(f"{minutes}m")
    return " ".join(parts)
