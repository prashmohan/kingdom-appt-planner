"""Public blueprint handling player submissions, schedules, and general user pages."""

import json
import logging
import os
import sqlite3
import time
import unicodedata

import markdown
from flask import (
    Blueprint,
    current_app,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from werkzeug.utils import secure_filename

from config import Config

from .. import database
from ..constants import DAY_FORM_CONFIG, compute_score
from ..logic import get_ordered_active_days
from ..services import (
    create_or_replace_submission,
    delete_player_submissions_and_assignments,
    get_event_by_uid,
    upsert_player_cache,
)
from ..utils import (
    parse_json_list,
    parse_resource_int,
    serialize_backpack_urls,
    validate_safe_url,
)

public_bp = Blueprint("public", __name__)
audit_logger = logging.getLogger("audit")


@public_bp.route("/")
def index():
    return render_template("index.html")


@public_bp.route("/guide")
def guide():
    try:
        with open("README.md", "r", encoding="utf-8") as f:
            lines = f.readlines()

        # Filter out technical badges for the in-app guide
        filtered_lines = [line for line in lines if not line.strip().startswith("[![")]
        content = "".join(filtered_lines)

        # Replace local file paths with web-accessible static paths for the in-app guide
        content = content.replace("app/static/images/", "/static/images/")
        html_content = markdown.markdown(
            content, extensions=["extra", "toc", "fenced_code"]
        )
        return render_template("guide.html", content=html_content)
    except FileNotFoundError:
        return "Guide not found", 404


@public_bp.route("/favicon.ico")
def favicon():
    return send_from_directory(
        os.path.join(current_app.root_path, "static"),
        "favicon.svg",
        mimetype="image/svg+xml",
    )


@public_bp.route("/success/<event_uid>")
def success(event_uid):
    secret = request.args.get("secret")

    player_url = url_for("public.player_form", event_uid=event_uid, _external=True)
    admin_url = url_for(
        "admin.admin_dashboard", event_uid=event_uid, secret=secret, _external=True
    )
    finalized_url = url_for(
        "public.locked_appointments", event_uid=event_uid, _external=True
    )

    return render_template(
        "success.html",
        player_url=player_url,
        admin_url=admin_url,
        finalized_url=finalized_url,
    )


@public_bp.route("/event/<event_uid>/finalized")
def locked_appointments(event_uid):
    db = database.get_db()
    event = get_event_by_uid(db, event_uid)
    if event is None:
        return "Event not found", 404

    active_days_config = json.loads(event["active_days"])
    active_days = get_ordered_active_days(active_days_config)

    # Create a dictionary from the database row for the template
    event_dict = {
        "uid": event["uid"],
        "name": event["name"],
        "active_days": active_days_config,
        "server_id": event["server_id"],
        "created_at": event["created_at"],
    }

    # Fetch all assignments
    assignments_raw = db.execute(
        "SELECT * FROM assignments WHERE event_uid = ?",
        (event_uid,),
    ).fetchall()

    # Fetch submissions to get player/alliance names
    submissions_raw = db.execute(
        "SELECT * FROM submissions WHERE event_uid = ?", (event_uid,)
    ).fetchall()
    submissions_map = {
        (sub["day_type"], sub["player_id"]): sub for sub in submissions_raw
    }

    # Group rich assignments by day_type
    all_assignments = {day: {} for day in active_days}
    for a in assignments_raw:
        day_type = a["day_type"]
        player_id = a["player_id"]
        if day_type in all_assignments:
            submission = submissions_map.get((day_type, player_id))
            if submission:
                all_assignments[day_type][a["slot_index"]] = {
                    "player_id": player_id,
                    "player_name": submission["player_name"],
                    "alliance_name": submission["alliance_name"],
                    "avatar_url": submission["avatar_url"],
                    "is_locked": bool(a["is_locked"]),
                }

    return render_template(
        "locked_appointments.html",
        event=event_dict,
        active_days=active_days,
        assignments=all_assignments,
    )


@public_bp.route("/event/<event_uid>")
def player_form(event_uid):
    db = database.get_db()
    event = get_event_by_uid(db, event_uid)
    if event is None:
        return "Event not found", 404

    active_days_config = json.loads(event["active_days"])
    active_days = get_ordered_active_days(active_days_config)
    # Create a dictionary from the database row
    event_dict = {
        "uid": event["uid"],
        "name": event["name"],
        "active_days": active_days_config,
        "server_id": event["server_id"],
        "description": dict(event).get("description"),
        "slot_count": event["slot_count"] if event["slot_count"] is not None else 49,
        "created_at": event["created_at"],
    }

    slot_count = event_dict["slot_count"]
    slot_density = {day: [0] * slot_count for day in active_days}
    submissions = db.execute(
        "SELECT day_type, feasible_slots FROM submissions WHERE event_uid = ?",
        (event_uid,),
    ).fetchall()
    for sub in submissions:
        dt = sub["day_type"]
        if dt in slot_density and sub["feasible_slots"]:
            for s in parse_json_list(sub["feasible_slots"]):
                if isinstance(s, int) and 0 <= s < slot_count:
                    slot_density[dt][s] += 1

    return render_template(
        "player_form.html",
        event=event_dict,
        active_days=active_days,
        slot_density=slot_density,
    )


@public_bp.route("/event/<event_uid>/submit", methods=["POST"])
def submit(event_uid):
    db = database.get_db()
    event = get_event_by_uid(db, event_uid)
    if event is None:
        return "Event not found", 404

    player_id = "".join(request.form.get("player_id", "").split())
    player_name = request.form.get("player_name", "").strip()
    alliance_name = request.form.get("alliance_name", "").strip()

    # Server-side validation (use isdecimal() so superscripts like '²' are rejected cleanly)
    if not player_id or not player_id.isdecimal():
        return "Invalid Player ID: Must be numeric", 400
    player_id = "".join(str(int(ch)) for ch in player_id)

    if not player_name:
        return "Invalid Player Name: Cannot be empty", 400
    if len(player_id) > 19 or max(len(player_name), len(alliance_name)) > 64:
        return "Invalid Player: ID over 19 digits or name over 64 characters", 400
    if len(request.form.get("avatar_url", "")) > 2048:
        return "Invalid Avatar URL: Over 2048 characters", 400
    if any(unicodedata.category(c) == "Cc" for c in player_name + alliance_name):
        return "Invalid Name: Control characters are not allowed", 400

    slot_count = event["slot_count"] or 49
    slots_by_day = {}
    for day in DAY_FORM_CONFIG:
        try:
            slots = json.loads(request.form.get(f"slots-{day}") or "[]")
        except (ValueError, RecursionError):
            slots = None
        ints = isinstance(slots, list) and all(type(s) is int for s in slots)
        if not ints or len(set(slots) & set(range(slot_count))) != len(slots):
            return f"Invalid Slots ({day})", 400
        slots_by_day[day] = slots

    audit_logger.info(
        f"SUBMISSION: Player {player_name} ({player_id}) submitted resources for event {event_uid}"
    )

    # Handle backpack screenshot upload (supports single or multiple selected images)
    backpack_url = None
    if Config.ENABLE_SCREENSHOT_UPLOAD and "backpack_screenshot" in request.files:
        uploaded_files = [
            f for f in request.files.getlist("backpack_screenshot") if f and f.filename
        ]
        if uploaded_files:
            max_count = getattr(Config, "MAX_SCREENSHOT_COUNT", 5)
            max_file_size = getattr(Config, "MAX_SCREENSHOT_FILE_SIZE", 5 * 1024 * 1024)
            if len(uploaded_files) > max_count:
                return (
                    f"Too many screenshots. Maximum {max_count} images allowed.",
                    400,
                )

            allowed_extensions = {"png", "jpg", "jpeg", "gif", "webp"}

            # Validate every file before writing any to disk
            for file in uploaded_files:
                if "." not in file.filename:
                    return "Invalid file type. Only images are allowed.", 400
                extension = file.filename.rsplit(".", 1)[-1].lower()
                if extension not in allowed_extensions:
                    return "Invalid file type. Only images are allowed.", 400

                file.seek(0, os.SEEK_END)
                file_size = file.tell()
                file.seek(0)
                if file_size > max_file_size:
                    return (
                        "Image file is too large. Maximum 5MB per screenshot.",
                        400,
                    )

                header = file.read(16)
                file.seek(0)
                is_png = header.startswith(b"\x89PNG\r\n\x1a\n")
                is_jpeg = header.startswith(b"\xff\xd8\xff")
                is_gif = header.startswith((b"GIF87a", b"GIF89a"))
                is_webp = header.startswith(b"RIFF") and header[8:12] == b"WEBP"
                if not (is_png or is_jpeg or is_gif or is_webp):
                    return (
                        "Invalid image content. Only PNG, JPEG, GIF, and WEBP images are allowed.",
                        400,
                    )

            upload_dir = os.path.join(current_app.static_folder, "uploads")
            os.makedirs(upload_dir, exist_ok=True)

            saved_urls: list[str] = []
            ts = int(time.time())
            for idx, file in enumerate(uploaded_files):
                filename = secure_filename(
                    f"{event_uid}_{player_id}_{ts}_{idx}_{file.filename}"
                )
                file.save(os.path.join(upload_dir, filename))
                safe_url = validate_safe_url(
                    url_for("static", filename=f"uploads/{filename}")
                )
                if safe_url:
                    saved_urls.append(safe_url)
            backpack_url = serialize_backpack_urls(saved_urls)

    # Insert or update only the days submitted in this form, preserving previously submitted days.
    avatar_url = validate_safe_url(request.form.get("avatar_url"))

    # Preserve previously recorded alliance/avatar/backpack if omitted on a partial resubmission
    existing_profile = db.execute(
        """
        SELECT alliance_name, avatar_url, backpack_url
        FROM submissions
        WHERE event_uid = ? AND player_id = ?
        ORDER BY timestamp DESC
        LIMIT 1
        """,
        (event_uid, player_id),
    ).fetchone()
    effective_alliance = alliance_name or (
        existing_profile["alliance_name"] if existing_profile else ""
    )
    effective_avatar = avatar_url or (
        existing_profile["avatar_url"] if existing_profile else None
    )
    effective_backpack = backpack_url or (
        existing_profile["backpack_url"] if existing_profile else None
    )

    for day_type, field_mapping in DAY_FORM_CONFIG.items():
        feasible_slots = json.dumps(slots_by_day[day_type])
        if feasible_slots == "[]":
            continue

        raw_data = {
            field: parse_resource_int(request.form.get(form_field))
            for field, form_field in field_mapping.items()
        }
        score = compute_score(day_type, raw_data)
        if score > 0:
            delete_player_submissions_and_assignments(
                db, event_uid, player_id, day_type=day_type
            )
            create_or_replace_submission(
                db=db,
                event_uid=event_uid,
                day_type=day_type,
                player_id=player_id,
                player_name=player_name,
                alliance_name=effective_alliance,
                score=score,
                raw_data=raw_data,
                feasible_slots_json=feasible_slots,
                avatar_url=effective_avatar,
                backpack_url=effective_backpack,
            )

    # Keep player profile info consistent across all existing days for this player in this event
    if alliance_name:
        db.execute(
            "UPDATE submissions SET player_name = ?, alliance_name = ? WHERE event_uid = ? AND player_id = ?",
            (player_name, alliance_name, event_uid, player_id),
        )
    else:
        db.execute(
            "UPDATE submissions SET player_name = ? WHERE event_uid = ? AND player_id = ?",
            (player_name, event_uid, player_id),
        )
    if avatar_url:
        db.execute(
            "UPDATE submissions SET avatar_url = ? WHERE event_uid = ? AND player_id = ?",
            (avatar_url, event_uid, player_id),
        )
    if backpack_url:
        db.execute(
            "UPDATE submissions SET backpack_url = ? WHERE event_uid = ? AND player_id = ?",
            (backpack_url, event_uid, player_id),
        )

    upsert_player_cache(
        db,
        player_id=player_id,
        nickname=player_name,
        avatar_url=effective_avatar,
        alliance=effective_alliance,
        source="submission",
    )

    db.commit()

    return redirect(url_for("public.submission_success"))


@public_bp.route("/submission-success")
def submission_success():
    return render_template("submission_success.html")


@public_bp.route("/event/<event_uid>/schedule")
def public_schedule(event_uid):
    db = database.get_db()
    event = get_event_by_uid(db, event_uid)
    if event is None:
        return "Event not found", 404

    active_days_config = json.loads(event["active_days"])
    active_days = get_ordered_active_days(active_days_config)

    # Create a dictionary from the database row for the template
    event_dict = {
        "uid": event["uid"],
        "name": event["name"],
        "active_days": active_days_config,
        "server_id": event["server_id"],
        "created_at": event["created_at"],
    }

    assignments_raw = db.execute(
        "SELECT * FROM assignments WHERE event_uid = ?", (event_uid,)
    ).fetchall()

    # Group assignments by day_type
    assignments = {day: {} for day in active_days}
    for a in assignments_raw:
        if a["day_type"] in assignments:
            assignments[a["day_type"]][a["slot_index"]] = a

    return render_template(
        "public_schedule.html",
        event=event_dict,
        active_days=active_days,
        assignments=assignments,
    )


@public_bp.route("/report/<token>")
def report_thread(token: str):
    """Display a unique tracking page for a submitted bug report, feature request, or translation issue."""
    db = database.get_db()
    db.row_factory = sqlite3.Row
    report = db.execute(
        """
        SELECT id, public_token, COALESCE(report_type, 'translation') AS report_type,
               lang, page_url, original_text, suggested_text, context_notes, status, created_at
        FROM translation_reports
        WHERE public_token = ?
        """,
        (token,),
    ).fetchone()
    if report is None:
        return "Report not found", 404

    comments = db.execute(
        """
        SELECT id, author_role, message, created_at
        FROM report_comments
        WHERE report_id = ?
        ORDER BY created_at ASC, id ASC
        """,
        (report["id"],),
    ).fetchall()

    is_superadmin = session.get("is_superadmin") is True
    return render_template(
        "report_thread.html",
        report=dict(report),
        comments=[dict(c) for c in comments],
        is_superadmin=is_superadmin,
    )


@public_bp.route("/report/<token>/comment", methods=["POST"])
def add_report_comment(token: str):
    """Post a follow-up message or admin update to a report thread."""
    db = database.get_db()
    db.row_factory = sqlite3.Row
    report = db.execute(
        "SELECT id, status FROM translation_reports WHERE public_token = ?",
        (token,),
    ).fetchone()
    if report is None:
        return "Report not found", 404

    message = str(request.form.get("message") or "").strip()[:2000]
    if not message:
        return "Message cannot be empty", 400

    is_superadmin = session.get("is_superadmin") is True
    author_role = "admin" if is_superadmin else "reporter"

    db.execute(
        """
        INSERT INTO report_comments (report_id, author_role, message)
        VALUES (?, ?, ?)
        """,
        (report["id"], author_role, message),
    )

    if is_superadmin and request.form.get("mark_resolved") == "1":
        db.execute(
            "UPDATE translation_reports SET status = 'Resolved' WHERE id = ?",
            (report["id"],),
        )
    elif not is_superadmin and report["status"] == "Resolved":
        # Reopen when the original reporter posts a new follow-up so admins see it
        db.execute(
            "UPDATE translation_reports SET status = 'Open' WHERE id = ?",
            (report["id"],),
        )

    db.commit()
    audit_logger.info(f"FEEDBACK: New {author_role} comment on report #{report['id']}")

    return redirect(url_for("public.report_thread", token=token))
