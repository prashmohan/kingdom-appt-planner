"""Service layer for database operations and data access."""

import json
import logging
import sqlite3
import threading
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import requests
from flask import has_app_context

from config import Config

from . import database
from .utils import validate_safe_url

PLAYER_CACHE_TTL_DAYS = 7
MIGHTPULSE_DAILY_LIMIT = 5000
_PLAYER_CACHE_TTL_SECONDS = PLAYER_CACHE_TTL_DAYS * 86400.0
_PLAYER_CACHE_MAX_SIZE = 2000
_NOT_FOUND_CACHE_TTL_SECONDS = 600.0  # 10 minutes
_NOT_FOUND_CACHE_MAX_SIZE = 2000
_DEFAULT_RATE_LIMIT_COOLDOWN = 60.0
_DAILY_RATE_LIMIT_COOLDOWN = 3600.0
_MAX_RATE_LIMIT_COOLDOWN = 3600.0
_RATE_LIMIT_STATE_KEY = "mightpulse_rate_limited_until"
_API_CALLS_KEY_PREFIX = "mightpulse_calls_"
_CACHE_HITS_KEY_PREFIX = "mightpulse_cache_hits_"
_RATE_LIMITS_KEY_PREFIX = "mightpulse_429_"

_cache_lock = threading.Lock()
_player_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_not_found_cache: dict[str, float] = {}
_rate_limited_until: float = 0.0  # Unix epoch timestamp


def _utc_today_str() -> str:
    """Return current UTC date formatted as YYYY-MM-DD."""
    return datetime.now(UTC).strftime("%Y-%m-%d")


def _increment_daily_counter(key_prefix: str) -> None:
    """Atomically increment a UTC daily counter in shared SQLite app_state."""
    if not has_app_context():
        return
    state_key = f"{key_prefix}{_utc_today_str()}"
    try:
        db = database.get_db()
        db.execute(
            """
            INSERT INTO app_state (key, value) VALUES (?, '1')
            ON CONFLICT(key) DO UPDATE SET
                value = CAST(CAST(COALESCE(NULLIF(value, ''), '0') AS INTEGER) + 1 AS TEXT)
            """,
            (state_key,),
        )
        db.commit()
    except sqlite3.OperationalError:
        pass


def get_mightpulse_daily_stats(
    db: sqlite3.Connection, daily_limit: int = MIGHTPULSE_DAILY_LIMIT
) -> dict[str, Any]:
    """Return today's and recent 7-day MightPulse API usage and cache metrics."""
    now_utc = datetime.now(UTC)
    today_str = now_utc.strftime("%Y-%m-%d")
    day_strings = [(now_utc - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(7)]

    wanted_keys = []
    for day_str in day_strings:
        wanted_keys.extend(
            [
                f"{_API_CALLS_KEY_PREFIX}{day_str}",
                f"{_CACHE_HITS_KEY_PREFIX}{day_str}",
                f"{_RATE_LIMITS_KEY_PREFIX}{day_str}",
            ]
        )

    counts: dict[str, int] = {}
    try:
        placeholders = ",".join("?" for _ in wanted_keys)
        rows = db.execute(
            f"SELECT key, value FROM app_state WHERE key IN ({placeholders})",
            wanted_keys,
        ).fetchall()
        for row in rows:
            try:
                counts[row[0]] = int(row[1] or 0)
            except (ValueError, TypeError):
                counts[row[0]] = 0
    except sqlite3.OperationalError:
        counts = {}

    try:
        cached_row = db.execute("SELECT COUNT(*) FROM player_cache").fetchone()
        cached_players_total = int(cached_row[0]) if cached_row else 0
    except sqlite3.OperationalError:
        cached_players_total = 0

    recent_days = []
    for day_str in day_strings:
        api_calls = counts.get(f"{_API_CALLS_KEY_PREFIX}{day_str}", 0)
        cache_hits = counts.get(f"{_CACHE_HITS_KEY_PREFIX}{day_str}", 0)
        rate_limits = counts.get(f"{_RATE_LIMITS_KEY_PREFIX}{day_str}", 0)
        recent_days.append(
            {
                "date": day_str,
                "api_calls": api_calls,
                "cache_hits": cache_hits,
                "rate_limits": rate_limits,
            }
        )

    today_entry = recent_days[0]
    api_calls_today = today_entry["api_calls"]
    cache_hits_today = today_entry["cache_hits"]
    rate_limits_today = today_entry["rate_limits"]
    total_lookups_today = api_calls_today + cache_hits_today
    usage_pct = (
        round(min(100.0, (api_calls_today / daily_limit) * 100.0), 1)
        if daily_limit > 0
        else 0.0
    )
    cache_hit_rate = (
        round((cache_hits_today / total_lookups_today) * 100.0, 1)
        if total_lookups_today > 0
        else 0.0
    )
    cooldown_remaining = max(0, int(_get_rate_limit_until() - time.time()))

    return {
        "date_utc": today_str,
        "api_calls_today": api_calls_today,
        "cache_hits_today": cache_hits_today,
        "rate_limits_today": rate_limits_today,
        "daily_limit": daily_limit,
        "usage_pct": usage_pct,
        "cache_hit_rate": cache_hit_rate,
        "cached_players_total": cached_players_total,
        "is_rate_limited": cooldown_remaining > 0,
        "cooldown_remaining_seconds": cooldown_remaining,
        "recent_days": [
            d
            for d in recent_days
            if d["date"] == today_str
            or d["api_calls"] > 0
            or d["cache_hits"] > 0
            or d["rate_limits"] > 0
        ],
    }


def clear_player_cache() -> None:
    """Clear the in-memory player lookup cache, 404 cache, and rate-limit cooldown."""
    global _rate_limited_until
    with _cache_lock:
        _player_cache.clear()
        _not_found_cache.clear()
        _rate_limited_until = 0.0
    if has_app_context():
        try:
            db = database.get_db()
            db.execute("DELETE FROM app_state WHERE key = ?", (_RATE_LIMIT_STATE_KEY,))
            db.commit()
        except sqlite3.OperationalError:
            pass


def _get_rate_limit_until() -> float:
    """Return shared Unix epoch timestamp until which MightPulse lookups are paused."""
    global _rate_limited_until
    with _cache_lock:
        mem_until = _rate_limited_until

    db_until = 0.0
    if has_app_context():
        try:
            db = database.get_db()
            row = db.execute(
                "SELECT value FROM app_state WHERE key = ?", (_RATE_LIMIT_STATE_KEY,)
            ).fetchone()
            if row and row[0]:
                db_until = float(row[0])
        except (sqlite3.OperationalError, ValueError, TypeError):
            db_until = 0.0

    effective = max(mem_until, db_until)
    if effective > mem_until:
        with _cache_lock:
            _rate_limited_until = effective
    return effective


def _set_rate_limit_cooldown(seconds: float) -> None:
    """Persist MightPulse rate-limit cooldown in memory and shared SQLite state."""
    global _rate_limited_until
    until_epoch = time.time() + seconds
    with _cache_lock:
        _rate_limited_until = max(_rate_limited_until, until_epoch)
        target = _rate_limited_until

    if has_app_context():
        try:
            db = database.get_db()
            db.execute(
                "INSERT OR REPLACE INTO app_state (key, value) VALUES (?, ?)",
                (_RATE_LIMIT_STATE_KEY, str(target)),
            )
            db.commit()
        except sqlite3.OperationalError:
            pass


def is_player_api_rate_limited() -> bool:
    """Return True if MightPulse API recently returned 429 and is in cooldown."""
    return time.time() < _get_rate_limit_until()


def get_cached_player(
    db: sqlite3.Connection, player_id: str, max_age_days: int | None = None
) -> dict[str, Any] | None:
    """Look up a player profile in SQLite player_cache (optionally bounded by max_age_days)."""
    try:
        if max_age_days is not None:
            row = db.execute(
                """
                SELECT nickname, avatar_url, alliance
                FROM player_cache
                WHERE player_id = ?
                  AND fetched_at >= datetime('now', ?)
                """,
                (player_id, f"-{int(max_age_days)} days"),
            ).fetchone()
        else:
            row = db.execute(
                """
                SELECT nickname, avatar_url, alliance
                FROM player_cache
                WHERE player_id = ?
                """,
                (player_id,),
            ).fetchone()
    except sqlite3.OperationalError:
        return None

    if not row:
        return None
    return {
        "nickname": row[0],
        "avatar_url": validate_safe_url(row[1]),
        "alliance": row[2] or "",
    }


def upsert_player_cache(
    db: sqlite3.Connection,
    player_id: str,
    nickname: str,
    avatar_url: str | None = None,
    alliance: str | None = None,
    source: str = "mightpulse",
) -> None:
    """Store or refresh a player profile in the shared SQLite player_cache table."""
    if not player_id or not nickname:
        return
    with _cache_lock:
        _not_found_cache.pop(str(player_id).strip(), None)
    safe_avatar = validate_safe_url(avatar_url)
    clean_alliance = (alliance or "").strip()
    try:
        db.execute(
            """
            INSERT INTO player_cache (player_id, nickname, avatar_url, alliance, fetched_at, source)
            VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP, ?)
            ON CONFLICT(player_id) DO UPDATE SET
                nickname = excluded.nickname,
                avatar_url = COALESCE(excluded.avatar_url, player_cache.avatar_url),
                alliance = CASE
                    WHEN excluded.alliance != '' THEN excluded.alliance
                    ELSE player_cache.alliance
                END,
                fetched_at = CURRENT_TIMESTAMP,
                source = excluded.source
            """,
            (player_id, nickname, safe_avatar, clean_alliance, source),
        )
    except sqlite3.OperationalError:
        pass


def _lookup_fallback_cache(fid_str: str) -> dict[str, Any] | None:
    """Return any historical cached profile from SQLite when MightPulse is unavailable."""
    if not has_app_context():
        return None
    try:
        db = database.get_db()
        return get_cached_player(db, fid_str, max_age_days=None)
    except Exception:  # noqa: BLE001
        return None


def fetch_player_info(fid: str) -> dict | None:
    """Fetch player nickname, avatar_url, and alliance abbreviation from MightPulse API.

    Strategy:
    1. Check shared 7-day SQLite player_cache (and worker memory cache) first.
    2. If MightPulse is currently in a 429 cooldown, fall back immediately to any
       historical record in SQLite player_cache (0 external HTTP calls).
    3. Otherwise query MightPulse live; on 200 persist to SQLite player_cache;
       on 429 or transient error fall back to historical player_cache if available.
    """
    if not Config.MIGHTPULSE_API_KEY:
        logging.getLogger("audit").warning("MIGHTPULSE_API_KEY is not configured.")
        return None

    fid_str = str(fid).strip()
    if not fid_str.isdigit():
        return None

    # 1. Check 7-day fresh cache (SQLite shared across workers, plus memory mirror)
    now = time.time()
    if has_app_context():
        try:
            db = database.get_db()
            fresh = get_cached_player(db, fid_str, max_age_days=PLAYER_CACHE_TTL_DAYS)
            if fresh:
                _increment_daily_counter(_CACHE_HITS_KEY_PREFIX)
                return fresh
        except sqlite3.OperationalError as e:
            logging.getLogger("audit").debug(f"SQLite player cache read skipped: {e}")

    mem_hit: dict[str, Any] | None = None
    neg_hit = False
    with _cache_lock:
        cached = _player_cache.get(fid_str)
        if cached and now < cached[0]:
            mem_hit = dict(cached[1])
        else:
            if cached:
                _player_cache.pop(fid_str, None)
            not_found_until = _not_found_cache.get(fid_str)
            if not_found_until is not None:
                if now < not_found_until:
                    neg_hit = True
                else:
                    _not_found_cache.pop(fid_str, None)

    if mem_hit is not None:
        _increment_daily_counter(_CACHE_HITS_KEY_PREFIX)
        return mem_hit
    if neg_hit:
        _increment_daily_counter(_CACHE_HITS_KEY_PREFIX)
        return None

    # 2. If currently rate-limited, serve any historical cached record without hitting MightPulse
    if is_player_api_rate_limited():
        fallback = _lookup_fallback_cache(fid_str)
        if fallback:
            _increment_daily_counter(_CACHE_HITS_KEY_PREFIX)
        return fallback

    # 3. Live lookup against MightPulse API
    base_url = (Config.MIGHTPULSE_BASE_URL or "https://api.mightpulse.com/v1").rstrip(
        "/"
    )
    url = f"{base_url}/players/{fid_str}"
    headers = {"Authorization": f"Bearer {Config.MIGHTPULSE_API_KEY}"}
    _increment_daily_counter(_API_CALLS_KEY_PREFIX)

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
                        time.time() + _PLAYER_CACHE_TTL_SECONDS,
                        result,
                    )
                    _not_found_cache.pop(fid_str, None)
                if has_app_context() and nickname:
                    try:
                        db = database.get_db()
                        upsert_player_cache(
                            db,
                            fid_str,
                            nickname,
                            avatar_url,
                            alliance_abbr,
                            source="mightpulse",
                        )
                        db.commit()
                    except sqlite3.OperationalError:
                        pass
                return dict(result)
        elif resp.status_code == 404:
            with _cache_lock:
                if len(_not_found_cache) >= _NOT_FOUND_CACHE_MAX_SIZE:
                    oldest_key = next(iter(_not_found_cache))
                    _not_found_cache.pop(oldest_key, None)
                _not_found_cache[fid_str] = time.time() + _NOT_FOUND_CACHE_TTL_SECONDS
            logging.getLogger("audit").info(
                f"MightPulse API: Player {fid_str} not found (404)."
            )
            return None
        elif resp.status_code == 429:
            _increment_daily_counter(_RATE_LIMITS_KEY_PREFIX)
            retry_after = _DEFAULT_RATE_LIMIT_COOLDOWN
            try:
                body = resp.json()
                if isinstance(body, dict) and body.get("error") == "rate_limited_day":
                    retry_after = _DAILY_RATE_LIMIT_COOLDOWN
            except (ValueError, TypeError):
                retry_after = _DEFAULT_RATE_LIMIT_COOLDOWN
            try:
                raw_retry = resp.headers.get("Retry-After") if resp.headers else None
                if raw_retry:
                    retry_after = max(
                        5.0, min(float(raw_retry), _MAX_RATE_LIMIT_COOLDOWN)
                    )
            except (ValueError, TypeError):
                pass
            _set_rate_limit_cooldown(retry_after)
            logging.getLogger("audit").warning(
                f"MightPulse API returned status 429 for player {fid_str}; pausing lookups for {retry_after:.0f}s."
            )
            return _lookup_fallback_cache(fid_str)
        else:
            logging.getLogger("audit").warning(
                f"MightPulse API returned status {resp.status_code} for player {fid_str}."
            )
            return _lookup_fallback_cache(fid_str)
    except requests.RequestException as e:
        logging.getLogger("audit").warning(
            f"MightPulse API request failed for player {fid_str}: {e}"
        )
        return _lookup_fallback_cache(fid_str)
    except Exception as e:  # noqa: BLE001
        logging.getLogger("audit").error(
            f"Unexpected error in fetch_player_info for player {fid_str}: {e}"
        )
        return _lookup_fallback_cache(fid_str)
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
