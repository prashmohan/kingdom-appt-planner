"""API blueprint handling event creation and third-party player lookup proxies."""

import json
import logging
import secrets

from flask import Blueprint, jsonify, redirect, request, url_for

import app

from .. import database, services
from ..i18n import SUPPORTED_LANGUAGES, get_locale, normalize_lang
from ..logic import generate_short_uid, validate_custom_slug

api_bp = Blueprint("api", __name__)
audit_logger = logging.getLogger("audit")


@api_bp.route("/api/proxy/player", methods=["POST"])
def proxy_player():
    data = request.get_json(silent=True)
    if not data or not isinstance(data, dict):
        return jsonify({"error": "Missing or invalid JSON payload"}), 400

    fid = data.get("fid")
    if not fid:
        return jsonify({"error": "Missing fid"}), 400

    fid_str = "".join(str(fid).split())
    if not fid_str or not fid_str.isdecimal():
        return jsonify({"error": "Invalid fid: must be numeric"}), 400
    fid_str = "".join(str(int(ch)) for ch in fid_str)

    try:
        player_info = app.fetch_player_info(fid_str)
    except Exception as e:  # noqa: BLE001
        audit_logger.error(f"Error fetching player info for {fid_str}: {e}")
        return jsonify({"error": "Internal error"}), 500

    if player_info:
        return jsonify(player_info)
    if services.is_player_api_rate_limited():
        return jsonify({"error": "Player lookup temporarily unavailable"}), 503
    return jsonify({"error": "Player not found or API error"}), 404


@api_bp.route("/create", methods=["POST"])
def create_event():
    event_name = request.form.get("event_name", "").strip()
    if not event_name:
        event_name = "Untitled Event"

    def _parse_event_day(raw_val: str | None, default: int) -> int:
        try:
            val = int(raw_val) if raw_val is not None else default
            return val if 1 <= val <= 7 else default
        except (ValueError, TypeError):
            return default

    construction_day = _parse_event_day(request.form.get("construction_day"), 1)
    research_day = _parse_event_day(request.form.get("research_day"), 5)
    training_day = _parse_event_day(request.form.get("training_day"), 4)
    try:
        slot_count = int(request.form.get("slot_count", "49"))
        if slot_count not in [48, 49]:
            slot_count = 49
    except ValueError:
        slot_count = 49

    db = database.get_db()

    # Handle custom slug or auto-generated short UID
    custom_slug = request.form.get("custom_slug", "").strip()
    if custom_slug:
        is_valid, err_msg = validate_custom_slug(custom_slug, db)
        if not is_valid:
            return err_msg, 400
        uid = custom_slug
    else:
        # Generate unique short UID with collision check
        while True:
            candidate_uid = generate_short_uid(8)
            exists = db.execute(
                "SELECT 1 FROM events WHERE uid = ?", (candidate_uid,)
            ).fetchone()
            if not exists:
                uid = candidate_uid
                break

    admin_secret = secrets.token_urlsafe(16)

    active_days = {
        "construction": True,
        "training": True,
        "research": True,
        "construction_day": construction_day,
        "research_day": research_day,
        "training_day": training_day,
    }

    raw_server_id = request.form.get("server_id", "").strip()
    server_id = None
    if raw_server_id:
        try:
            parsed_id = int(raw_server_id)
            if parsed_id > 0:
                server_id = parsed_id
        except ValueError:
            server_id = None

    raw_description = (request.form.get("description") or "").strip()[:2000]
    description = raw_description or None

    db.execute(
        "INSERT INTO events (uid, name, active_days, admin_secret, slot_count, server_id, description) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            uid,
            event_name,
            json.dumps(active_days),
            admin_secret,
            slot_count,
            server_id,
            description,
        ),
    )
    db.commit()

    return redirect(url_for("public.success", event_uid=uid, secret=admin_secret))


@api_bp.route("/api/translation_report", methods=["POST"])
@api_bp.route("/api/feedback", methods=["POST"])
def submit_translation_report():
    """Record a user-submitted bug report, feature request, or translation issue."""
    data = request.get_json(silent=True) if request.is_json else request.form

    if not data:
        return jsonify({"error": "Missing payload"}), 400

    raw_type = str(data.get("report_type") or "translation").strip().lower()
    report_type = (
        raw_type if raw_type in ("bug", "feature", "translation") else "translation"
    )

    raw_lang = str(data.get("lang") or "").strip()
    lang = normalize_lang(raw_lang) or get_locale()
    if lang not in SUPPORTED_LANGUAGES:
        lang = "en"

    original_text = str(data.get("original_text") or data.get("title") or "").strip()[
        :500
    ]
    suggested_text = str(
        data.get("suggested_text") or data.get("description") or ""
    ).strip()[:1000]
    context_notes = str(data.get("context_notes") or "").strip()[:1000]
    page_url = str(data.get("page_url") or request.referrer or "").strip()[:500]

    if not original_text or not suggested_text:
        return (
            jsonify({"error": "Both primary fields are required"}),
            400,
        )

    db = database.get_db()
    while True:
        public_token = secrets.token_urlsafe(12)
        exists = db.execute(
            "SELECT 1 FROM translation_reports WHERE public_token = ?",
            (public_token,),
        ).fetchone()
        if not exists:
            break

    cursor = db.execute(
        """
        INSERT INTO translation_reports (public_token, report_type, lang, page_url, original_text, suggested_text, context_notes)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            public_token,
            report_type,
            lang,
            page_url,
            original_text,
            suggested_text,
            context_notes,
        ),
    )
    db.commit()

    audit_logger.info(
        f"FEEDBACK: Report #{cursor.lastrowid} ({report_type}) submitted for lang={lang}"
    )

    report_url = url_for("public.report_thread", token=public_token)
    return (
        jsonify(
            {
                "status": "ok",
                "id": cursor.lastrowid,
                "report_type": report_type,
                "token": public_token,
                "report_url": report_url,
            }
        ),
        201,
    )
