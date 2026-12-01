"""Service layer for database operations and data access."""

import json
import logging
import sqlite3
import threading
import time
from typing import Any

import requests

from config import Config

from .utils import validate_safe_url

_PLAYER_CACHE_TTL = 900.0  # 15 minutes
_PLAYER_CACHE_MAX_SIZE = 2000
_DEFAULT_RATE_LIMIT_COOLDOWN = 30.0

_cache_lock = threading.Lock()
_player_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_rate_limited_until: float = 0.0


def clear_player_cache() -> None:
    """Clear the in-memory player lookup cache and rate-limit cooldown."""
    global _rate_limited_until
    with _cache_lock:
        _player_cache.clear()
        _rate_limited_until = 0.0


def is_player_api_rate_limited() -> bool:
    """Return True if MightPulse API recently returned 429 and is in cooldown."""
    with _cache_lock:
        return time.monotonic() < _rate_limited_until


def fetch_player_info(fid: str) -> dict | None:
    """Fetch player nickname, avatar_url, and alliance abbreviation from MightPulse API.

    Uses a bounded in-memory TTL cache and honors 429 rate-limit cooldowns to avoid
    exhausting external API quotas during bulk refreshes.
    """
    global _rate_limited_until

    if not Config.MIGHTPULSE_API_KEY:
        logging.getLogger("audit").warning("MIGHTPULSE_API_KEY is not configured.")
        return None

    fid_str = str(fid).strip()
    if not fid_str.isdigit():
        return None

    now = time.monotonic()
    with _cache_lock:
        cached = _player_cache.get(fid_str)
        if cached and now < cached[0]:
            return dict(cached[1])
        if cached:
            _player_cache.pop(fid_str, None)
        if now < _rate_limited_until:
            return None

    base_url = (Config.MIGHTPULSE_BASE_URL or "https://api.mightpulse.com/v1").rstrip(
        "/"
    )
    url = f"{base_url}/players/{fid_str}"
    headers = {"Authorization": f"Bearer {Config.MIGHTPULSE_API_KEY}"}

    try:
        resp = requests.get(url, headers=headers, timeout=5)
        if resp.status_code == 200:
            data = resp.json()
            if data.get("ok"):
                player = data.get("player") or {}
                nickname = player.get("nick_name")
                avatar_url = player.get("avatar_url")
                if avatar_url:
                    if avatar_url.startswith("/"):
                        avatar_url = f"https://mightpulse.com{avatar_url}"
                    avatar_url = validate_safe_url(avatar_url)

                alliance_data = player.get("alliance")
                alliance_abbr = (
                    alliance_data.get("abbr", "")
                    if isinstance(alliance_data, dict)
                    else ""
                )

                result = {
                    "nickname": nickname,
                    "avatar_url": avatar_url,
                    "alliance": alliance_abbr,
                }
                with _cache_lock:
                    if len(_player_cache) >= _PLAYER_CACHE_MAX_SIZE:
                        oldest_key = next(iter(_player_cache))
                        _player_cache.pop(oldest_key, None)
                    _player_cache[fid_str] = (
                        time.monotonic() + _PLAYER_CACHE_TTL,
                        result,
                    )
                return dict(result)
        elif resp.status_code == 404:
            logging.getLogger("audit").info(
                f"MightPulse API: Player {fid_str} not found (404)."
            )
        elif resp.status_code == 429:
            retry_after = _DEFAULT_RATE_LIMIT_COOLDOWN
            try:
                raw_retry = resp.headers.get("Retry-After") if resp.headers else None
                if raw_retry:
                    retry_after = max(5.0, min(float(raw_retry), 120.0))
            except (ValueError, TypeError):
                retry_after = _DEFAULT_RATE_LIMIT_COOLDOWN
            with _cache_lock:
                _rate_limited_until = time.monotonic() + retry_after
            logging.getLogger("audit").warning(
                f"MightPulse API returned status 429 for player {fid_str}; pausing lookups for {retry_after:.0f}s."
            )
        else:
            logging.getLogger("audit").warning(
                f"MightPulse API returned status {resp.status_code} for player {fid_str}."
            )
    except requests.RequestException as e:
        logging.getLogger("audit").warning(
            f"MightPulse API request failed for player {fid_str}: {e}"
        )
    except Exception as e:  # noqa: BLE001
        logging.getLogger("audit").error(
            f"Unexpected error in fetch_player_info for player {fid_str}: {e}"
        )
    return None


def get_event_by_uid(db: sqlite3.Connection, event_uid: str) -> sqlite3.Row | None:
    """Fetch an event row by its unique identifier."""
    db.row_factory = sqlite3.Row
    return db.execute("SELECT * FROM events WHERE uid = ?", (event_uid,)).fetchone()


def get_submissions_for_event(
    db: sqlite3.Connection, event_uid: str, day_type: str | None = None
) -> list[sqlite3.Row]:
    """Fetch submissions for an event, optionally filtered by day type."""
    db.row_factory = sqlite3.Row
    if day_type:
        return db.execute(
            "SELECT * FROM submissions WHERE event_uid = ? AND day_type = ? ORDER BY resources DESC",
            (event_uid, day_type),
        ).fetchall()
    return db.execute(
        "SELECT * FROM submissions WHERE event_uid = ? ORDER BY resources DESC",
        (event_uid,),
    ).fetchall()


def get_assignments_for_event(
    db: sqlite3.Connection, event_uid: str, day_type: str | None = None
) -> list[sqlite3.Row]:
    """Fetch assignments for an event, optionally filtered by day type."""
    db.row_factory = sqlite3.Row
    if day_type:
        return db.execute(
            "SELECT * FROM assignments WHERE event_uid = ? AND day_type = ? ORDER BY slot_index ASC",
            (event_uid, day_type),
        ).fetchall()
    return db.execute(
        "SELECT * FROM assignments WHERE event_uid = ? ORDER BY slot_index ASC",
        (event_uid,),
    ).fetchall()


def create_or_replace_submission(
    db: sqlite3.Connection,
    event_uid: str,
    day_type: str,
    player_id: str,
    player_name: str,
    alliance_name: str,
    score: int,
    raw_data: dict[str, Any],
    feasible_slots_json: str,
    avatar_url: str | None = None,
    backpack_url: str | None = None,
) -> str:
    """Insert or replace a player submission for a specific event and day type."""
    sub_id = f"{event_uid}_{player_id}_{day_type}"
    db.execute(
        "INSERT OR REPLACE INTO submissions (id, event_uid, day_type, player_name, player_id, avatar_url, backpack_url, alliance_name, resources, raw_data, feasible_slots) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (
            sub_id,
            event_uid,
            day_type,
            player_name,
            player_id,
            avatar_url,
            backpack_url,
            alliance_name,
            score,
            json.dumps(raw_data),
            feasible_slots_json,
        ),
    )
    return sub_id


def delete_player_submissions_and_assignments(
    db: sqlite3.Connection,
    event_uid: str,
    player_id: str,
    day_type: str | None = None,
) -> None:
    """Delete previous submissions and assignments when a player resubmits.

    When day_type is provided, only that specific day's submission and assignment
    are cleared so other days submitted earlier by the player remain intact.
    """
    if day_type:
        db.execute(
            "DELETE FROM submissions WHERE event_uid = ? AND player_id = ? AND day_type = ?",
            (event_uid, player_id, day_type),
        )
        db.execute(
            "DELETE FROM assignments WHERE event_uid = ? AND player_id = ? AND day_type = ?",
            (event_uid, player_id, day_type),
        )
    else:
        db.execute(
            "DELETE FROM submissions WHERE event_uid = ? AND player_id = ?",
            (event_uid, player_id),
        )
        db.execute(
            "DELETE FROM assignments WHERE event_uid = ? AND player_id = ?",
            (event_uid, player_id),
        )
