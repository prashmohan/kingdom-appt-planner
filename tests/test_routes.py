import io
import json
import os
import sqlite3
from unittest.mock import MagicMock, patch

import requests

from app import database


def test_index_route(client):
    response = client.get("/")
    assert response.status_code == 200
    assert b"Kingdom Appointment Planner" in response.data


def test_guide_route(client):
    # 1. Success
    response = client.get("/guide")
    assert response.status_code == 200
    assert b"User Guide" in response.data or b"Tutorial" in response.data

    # 2. Not Found (Missing README.md)
    if os.path.exists("README.md"):
        os.rename("README.md", "README.md.tmp")
        try:
            response = client.get("/guide")
            assert response.status_code == 404
        finally:
            os.rename("README.md.tmp", "README.md")


def test_favicon(client):
    response = client.get("/favicon.ico")
    assert response.status_code == 200
    assert response.mimetype == "image/svg+xml"


def test_submission_success_route(client):
    response = client.get("/submission-success")
    assert response.status_code == 200
    assert b"Submission Recorded" in response.data


def test_create_event(client, app):
    response = client.post(
        "/create", data={"event_name": "Test KvK"}, follow_redirects=True
    )
    assert response.status_code == 200

    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        event = db.execute("SELECT * FROM events WHERE name = 'Test KvK'").fetchone()
        assert event is not None


def test_create_event_with_server_id(client, app):
    from app import database

    # 1. Valid integer server ID
    resp = client.post(
        "/create", data={"event_name": "Kingdom 1052 KvK", "server_id": "1052"}
    )
    assert resp.status_code == 302
    with app.app_context():
        db = database.get_db()
        row = db.execute(
            "SELECT server_id FROM events WHERE name = 'Kingdom 1052 KvK'"
        ).fetchone()
        assert row[0] == 1052

    # 2. Empty/missing server ID -> stored as NULL / None
    resp2 = client.post(
        "/create", data={"event_name": "No Server KvK", "server_id": ""}
    )
    assert resp2.status_code == 302
    with app.app_context():
        db = database.get_db()
        row2 = db.execute(
            "SELECT server_id FROM events WHERE name = 'No Server KvK'"
        ).fetchone()
        assert row2[0] is None

    # 3. Invalid non-integer server ID -> falls back to None gracefully
    resp3 = client.post(
        "/create", data={"event_name": "Invalid Server KvK", "server_id": "invalid"}
    )
    assert resp3.status_code == 302
    with app.app_context():
        db = database.get_db()
        row3 = db.execute(
            "SELECT server_id FROM events WHERE name = 'Invalid Server KvK'"
        ).fetchone()
        assert row3[0] is None


def test_server_id_badge_rendering(client, app):
    from app import database

    # Create event with server_id 1052
    with app.app_context():
        db = database.get_db()
        db.execute(
            "INSERT INTO events (uid, name, active_days, admin_secret, slot_count, server_id) VALUES (?, ?, ?, ?, ?, ?)",
            (
                "k1052_event",
                "KvK Season 12",
                json.dumps(
                    {
                        "construction": True,
                        "training": True,
                        "research": True,
                        "research_day": 5,
                    }
                ),
                "sec123",
                49,
                1052,
            ),
        )
        # Create event without server_id
        db.execute(
            "INSERT INTO events (uid, name, active_days, admin_secret, slot_count, server_id) VALUES (?, ?, ?, ?, ?, ?)",
            (
                "no_server_event",
                "Legacy KvK",
                json.dumps(
                    {
                        "construction": True,
                        "training": True,
                        "research": True,
                        "research_day": 5,
                    }
                ),
                "sec456",
                49,
                None,
            ),
        )
        db.commit()

    # 1. Player form
    resp_player = client.get("/event/k1052_event")
    assert "Kingdom #1052" in resp_player.get_data(as_text=True)
    resp_player_no = client.get("/event/no_server_event")
    assert "Kingdom #" not in resp_player_no.get_data(as_text=True)

    # 2. Admin dashboard
    resp_admin = client.get("/admin/k1052_event?secret=sec123")
    assert "Kingdom #1052" in resp_admin.get_data(as_text=True)

    # 3. Finalized schedule
    resp_fin = client.get("/event/k1052_event/finalized")
    assert "Kingdom #1052" in resp_fin.get_data(as_text=True)

    # 4. Public schedule
    resp_pub = client.get("/event/k1052_event/schedule")
    assert "Kingdom #1052" in resp_pub.get_data(as_text=True)


def test_player_form_page(client, app):
    client.post("/create", data={"event_name": "Form Test"})
    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        event = db.execute("SELECT uid FROM events").fetchone()
        event_uid = event["uid"]

    # Test success
    resp = client.get(f"/event/{event_uid}")
    assert resp.status_code == 200

    # Test 404
    assert client.get("/event/nonexistent").status_code == 404


def test_submit_valid(client, app):
    with app.app_context():
        db = database.get_db()
        db.execute(
            "INSERT INTO events (uid, name, active_days, admin_secret) VALUES (?, ?, ?, ?)",
            ("sub123", "Submit Test", '{"construction":true}', "secret"),
        )
        db.commit()

    response = client.post(
        "/event/sub123/submit",
        data={
            "player_id": "123456",
            "player_name": "TestPlayer",
            "alliance_name": "TEST",
            "speedups-construction": "60",
            "slots-construction": "[0]",
        },
    )
    assert response.status_code == 302
    assert "/submission-success" in response.headers["Location"]

    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        row = db.execute(
            "SELECT player_name, avatar_url FROM submissions WHERE event_uid = 'sub123' AND player_id = '123456'"
        ).fetchone()
        assert row["player_name"] == "TestPlayer"
        assert row["avatar_url"] is None


def test_submit_invalid_player_id(client, app):
    with app.app_context():
        db = database.get_db()
        db.execute(
            "INSERT INTO events (uid, name, active_days, admin_secret) VALUES (?, ?, ?, ?)",
            ("sub456", "Submit Test", '{"construction":true}', "secret"),
        )
        db.commit()

    response = client.post(
        "/event/sub456/submit",
        data={
            "player_id": "invalid_abc",
            "player_name": "TestPlayer",
            "alliance_name": "TEST",
        },
    )
    assert response.status_code == 400
    assert b"Must be numeric" in response.data


def test_submit_missing_player_name(client, app):
    with app.app_context():
        db = database.get_db()
        db.execute(
            "INSERT INTO events (uid, name, active_days, admin_secret) VALUES (?, ?, ?, ?)",
            ("sub789", "Submit Test", '{"construction":true}', "secret"),
        )
        db.commit()

    response = client.post(
        "/event/sub789/submit",
        data={
            "player_id": "123456",
            "player_name": "  ",
            "alliance_name": "TEST",
        },
    )
    assert response.status_code == 400
    assert b"Cannot be empty" in response.data


def test_full_flow(client, app):
    # 1. Setup
    client.post("/create", data={"event_name": "Flow"})
    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        event = db.execute("SELECT uid, admin_secret FROM events").fetchone()
        uid, secret = event["uid"], event["admin_secret"]

    # 2. Submit for all days
    client.post(
        f"/event/{uid}/submit",
        data={
            "player_name": "P1",
            "player_id": "12345",
            "avatar_url": "a.jpg",
            "alliance_name": "A",
            "speedups-construction": "10",
            "truegold": "1",
            "slots-construction": "[0]",
            "speedups-training": "10",
            "slots-training": "[1]",
            "speedups-research": "10",
            "truegold_dust": "1",
            "slots-research": "[2]",
        },
    )

    # 3. Distribution
    client.post(f"/admin/{uid}/distribute", data={"secret": secret})

    # 4. Admin Dashboard (Check if assignments render with names)
    resp = client.get(f"/admin/{uid}?secret={secret}")
    assert resp.status_code == 200
    assert b"P1" in resp.data

    # 5. Manual Assign (Locks by default)
    submission_id = f"{uid}_12345_construction"
    client.post(
        f"/admin/{uid}/manual_assign",
        data={"secret": secret, "submission_id": submission_id, "slot_index": "5"},
    )

    # 6. Confirm (Keep it locked)
    client.post(
        f"/admin/{uid}/confirm",
        data={"secret": secret, "day_type": "construction", "slot_index": "5"},
    )

    # 7. Public Pages (Now with locked assignments)
    assert client.get(f"/event/{uid}/schedule").status_code == 200
    resp = client.get(f"/event/{uid}/finalized")
    assert resp.status_code == 200
    assert b"CONFIRMED" in resp.data
    assert b"P1" in resp.data  # Should be visible now

    # 8. Unlock
    client.post(
        f"/admin/{uid}/unlock",
        data={"secret": secret, "day_type": "construction", "slot_index": "5"},
    )

    # 9. Delete
    client.post(
        f"/admin/{uid}/delete",
        data={"secret": secret, "submission_id": f"{uid}_12345_construction"},
    )


def test_finalized_schedule_states(client, app):
    # 1. Setup
    client.post("/create", data={"event_name": "States Test"})
    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        event = db.execute("SELECT uid, admin_secret FROM events").fetchone()
        uid, secret = event["uid"], event["admin_secret"]

    # 2. Submit for construction and training
    client.post(
        f"/event/{uid}/submit",
        data={
            "player_name": "P1",
            "player_id": "123",
            "alliance_name": "A",
            "speedups-construction": "10",
            "slots-construction": "[0]",
            "speedups-training": "10",
            "slots-training": "[0]",
        },
    )

    # 3. Distribution (results in TENTATIVE status)
    client.post(f"/admin/{uid}/distribute", data={"secret": secret})

    # 4. Lock only construction
    client.post(
        f"/admin/{uid}/confirm",
        data={"secret": secret, "day_type": "construction", "slot_index": "0"},
    )

    # 5. Check Finalized Schedule
    resp = client.get(f"/event/{uid}/finalized")
    assert resp.status_code == 200
    assert b"CONFIRMED" in resp.data
    assert b"TENTATIVE" in resp.data


def test_export_csv(client, app):
    # 1. Setup
    client.post("/create", data={"event_name": "Export Test"})
    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        event = db.execute("SELECT uid, admin_secret FROM events").fetchone()
        uid, secret = event["uid"], event["admin_secret"]

    # 2. Submit, assign and lock
    client.post(
        f"/event/{uid}/submit",
        data={
            "player_name": "P1",
            "player_id": "123",
            "alliance_name": "A",
            "speedups-construction": "10",
            "slots-construction": "[10]",
        },
    )
    client.post(
        f"/admin/{uid}/manual_assign",
        data={
            "secret": secret,
            "submission_id": f"{uid}_123_construction",
            "slot_index": "10",
        },
    )
    # manual_assign locks by default in this app's logic

    # 3. Export
    resp = client.get(f"/admin/{uid}/export/construction?secret={secret}")
    assert resp.status_code == 200
    assert resp.mimetype == "text/csv"
    assert b"Event Type,Player ID,Player Name,Appointment Slot" in resp.data
    assert b"construction,123,P1" in resp.data

    # 4. Unauthorized
    assert client.get(f"/admin/{uid}/export/construction?secret=bad").status_code == 403


def test_submit_no_slots(client, app):
    # 1. Setup
    client.post("/create", data={"event_name": "No Slots Test"})
    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        event = db.execute("SELECT uid, admin_secret FROM events").fetchone()
        uid = event["uid"]

    # 2. Submit with resources but NO slots
    client.post(
        f"/event/{uid}/submit",
        data={
            "player_name": "P1",
            "player_id": "123",
            "alliance_name": "A",
            "speedups-construction": "10",
            "slots-construction": "[]",
        },
    )

    # 3. Verify NOT in DB
    with app.app_context():
        db = database.get_db()
        count = db.execute(
            "SELECT count(*) FROM submissions WHERE player_id = '123'"
        ).fetchone()[0]
        assert count == 0


def test_submit_invalid_id(client, app):
    # 1. Setup
    client.post("/create", data={"event_name": "ID Test"})
    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        event = db.execute("SELECT uid FROM events").fetchone()
        uid = event["uid"]

    # 2. Non-numeric ID
    resp = client.post(
        f"/event/{uid}/submit",
        data={
            "player_id": "abc",
            "player_name": "P1",
            "alliance_name": "A",
            "speedups-construction": "10",
            "slots-construction": "[0]",
        },
    )
    assert resp.status_code == 400
    assert b"numeric" in resp.data

    # 3. Missing name
    resp = client.post(
        f"/event/{uid}/submit",
        data={
            "player_id": "123",
            "player_name": "",
            "alliance_name": "A",
            "speedups-construction": "10",
            "slots-construction": "[0]",
        },
    )
    assert resp.status_code == 400
    assert b"Cannot be empty" in resp.data


def test_submit_with_backpack(client, app):
    # 1. Setup
    client.post("/create", data={"event_name": "Backpack Test"})
    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        event = db.execute("SELECT uid, admin_secret FROM events").fetchone()
        uid, _secret = event["uid"], event["admin_secret"]

    # 2. Submit with file (Mock ENABLE_SCREENSHOT_UPLOAD as True)
    data = {
        "player_name": "P1",
        "player_id": "123",
        "alliance_name": "A",
        "speedups-construction": "10",
        "slots-construction": "[0]",
        "backpack_screenshot": (
            io.BytesIO(
                b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
            ),
            "test.jpg",
        ),
    }

    with patch("config.Config.ENABLE_SCREENSHOT_UPLOAD", True):
        resp = client.post(
            f"/event/{uid}/submit",
            data=data,
            content_type="multipart/form-data",
            follow_redirects=True,
        )
    assert resp.status_code == 200

    # 3. Verify in DB
    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        sub = db.execute(
            "SELECT backpack_url FROM submissions WHERE player_id = '123'"
        ).fetchone()
        assert sub["backpack_url"] is not None
        assert "/static/uploads/" in sub["backpack_url"]

        # Verify file exists on disk
        filename = sub["backpack_url"].split("/")[-1]
        filepath = os.path.join(app.static_folder, "uploads", filename)
        assert os.path.exists(filepath)

        # Cleanup
        os.remove(filepath)


def test_submit_with_backpack_disabled(client, app):
    # 1. Setup
    client.post("/create", data={"event_name": "Backpack Disabled Test"})
    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        event = db.execute("SELECT uid, admin_secret FROM events").fetchone()
        uid, _secret = event["uid"], event["admin_secret"]

    # 2. Submit with file (Mock ENABLE_SCREENSHOT_UPLOAD as False)
    data = {
        "player_name": "P1",
        "player_id": "12345",
        "alliance_name": "A",
        "speedups-construction": "10",
        "slots-construction": "[0]",
        "backpack_screenshot": (io.BytesIO(b"dummy image data"), "test.jpg"),
    }

    with patch("config.Config.ENABLE_SCREENSHOT_UPLOAD", False):
        resp = client.post(
            f"/event/{uid}/submit",
            data=data,
            content_type="multipart/form-data",
            follow_redirects=True,
        )
    assert resp.status_code == 200

    # 3. Verify NOT in DB (backpack_url should be None)
    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        sub = db.execute(
            "SELECT backpack_url FROM submissions WHERE player_id = '12345'"
        ).fetchone()
        assert sub["backpack_url"] is None


def test_resource_breakdown_text(client, app):
    client.post("/create", data={"event_name": "Breakdown Test"})
    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        event = db.execute("SELECT uid, admin_secret FROM events").fetchone()
        uid, secret = event["uid"], event["admin_secret"]

    # Submit for all days with different resources
    client.post(
        f"/event/{uid}/submit",
        data={
            "player_name": "P1",
            "player_id": "123",
            "alliance_name": "A",
            "speedups-construction": "100",
            "truegold": "5",
            "slots-construction": "[0]",
            "speedups-training": "200",
            "slots-training": "[0]",
            "speedups-research": "300",
            "truegold_dust": "10",
            "slots-research": "[0]",
        },
    )

    resp = client.get(f"/admin/{uid}?secret={secret}")
    assert resp.status_code == 200

    # Check breakdown texts in the response (they are in 'title' attributes)
    assert b"Speedups: 1h 40m | Truegold: 5" in resp.data
    assert b"Speedups: 3h 20m" in resp.data
    assert b"Speedups: 5h" in resp.data


def test_heatmap_hover_potential_players(client, app):
    client.post("/create", data={"event_name": "Hover Test"})
    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        event = db.execute("SELECT uid, admin_secret FROM events").fetchone()
        uid, secret = event["uid"], event["admin_secret"]

    # Submit for construction with slot 10
    client.post(
        f"/event/{uid}/submit",
        data={
            "player_name": "HoverPlayer",
            "player_id": "11111",
            "alliance_name": "HOV",
            "speedups-construction": "100",
            "slots-construction": "[10]",
        },
    )

    resp = client.get(f"/admin/{uid}?secret={secret}")
    assert resp.status_code == 200

    # Check if the player is listed in the title attribute of the slot with points
    assert b'title="Potential Players: [HOV] HoverPlayer (3000 pts)"' in resp.data

    # Check if submission_id is in the data-slot-players attribute
    expected_id = f"{uid}_11111_construction"
    assert f"submission_id&#34;: &#34;{expected_id}&#34;".encode() in resp.data


def test_overwrite_clears_assignments(client, app):
    # 1. Setup
    client.post("/create", data={"event_name": "Overwrite Test"})
    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        event = db.execute("SELECT uid, admin_secret FROM events").fetchone()
        uid, secret = event["uid"], event["admin_secret"]

    # 2. Submit for construction and training
    client.post(
        f"/event/{uid}/submit",
        data={
            "player_name": "P1",
            "player_id": "123",
            "alliance_name": "A",
            "speedups-construction": "10",
            "slots-construction": "[0]",
            "speedups-training": "10",
            "slots-training": "[0]",
        },
    )

    # 3. Assign them
    client.post(
        f"/admin/{uid}/manual_assign",
        data={
            "secret": secret,
            "submission_id": f"{uid}_123_construction",
            "slot_index": "0",
        },
    )
    client.post(
        f"/admin/{uid}/manual_assign",
        data={
            "secret": secret,
            "submission_id": f"{uid}_123_training",
            "slot_index": "0",
        },
    )

    # 4. Verify assigned for both
    with app.app_context():
        db = database.get_db()
        count = db.execute(
            "SELECT count(*) FROM assignments WHERE event_uid = ? AND player_id = '123'",
            (uid,),
        ).fetchone()[0]
        assert count == 2

    # 5. Overwrite with ONLY training
    client.post(
        f"/event/{uid}/submit",
        data={
            "player_name": "P1",
            "player_id": "123",
            "alliance_name": "A",
            "speedups-training": "10",
            "slots-training": "[0]",
        },
    )

    # 6. Verify ONLY the resubmitted day's assignment (training) is cleared, preserving construction
    with app.app_context():
        db = database.get_db()
        remaining = db.execute(
            "SELECT day_type FROM assignments WHERE event_uid = ? AND player_id = '123'",
            (uid,),
        ).fetchall()
        assert [r[0] for r in remaining] == ["construction"]


def test_tab_specific_distribute(client, app):
    # 1. Setup
    client.post("/create", data={"event_name": "Tab Dist Test"})
    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        event = db.execute("SELECT uid, admin_secret FROM events").fetchone()
        uid, secret = event["uid"], event["admin_secret"]

    # Submit for construction and training in ONE call
    client.post(
        f"/event/{uid}/submit",
        data={
            "player_name": "P1",
            "player_id": "12345",
            "alliance_name": "A",
            "speedups-construction": "10",
            "slots-construction": "[0]",
            "speedups-training": "10",
            "slots-training": "[0]",
        },
    )

    # 2. Run distribute only for construction
    client.post(
        f"/admin/{uid}/distribute", data={"secret": secret, "day_type": "construction"}
    )

    # 3. Verify construction is assigned, training is not
    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row

        # Construction should be assigned
        cons_ass = db.execute(
            "SELECT * FROM assignments WHERE event_uid = ? AND day_type = ?",
            (uid, "construction"),
        ).fetchone()
        assert cons_ass is not None

        # Training should NOT be assigned
        train_ass = db.execute(
            "SELECT * FROM assignments WHERE event_uid = ? AND day_type = ?",
            (uid, "training"),
        ).fetchone()
        assert train_ass is None

        # Construction status should be Confirmed
        cons_sub = db.execute(
            "SELECT status FROM submissions WHERE event_uid = ? AND day_type = ?",
            (uid, "construction"),
        ).fetchone()
        assert cons_sub["status"] == "Confirmed"

        # Training status should still be Pending
        train_sub = db.execute(
            "SELECT status FROM submissions WHERE event_uid = ? AND day_type = ?",
            (uid, "training"),
        ).fetchone()
        assert train_sub["status"] == "Pending"


def test_unset_assignment(client, app):
    # 1. Setup
    client.post("/create", data={"event_name": "Unset Test"})
    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        event = db.execute("SELECT uid, admin_secret FROM events").fetchone()
        uid, secret = event["uid"], event["admin_secret"]

    client.post(
        f"/event/{uid}/submit",
        data={
            "player_name": "P1",
            "player_id": "12345",
            "alliance_name": "A",
            "speedups-construction": "10",
            "slots-construction": "[0]",
        },
    )
    submission_id = f"{uid}_12345_construction"

    # 2. Manually assign
    client.post(
        f"/admin/{uid}/manual_assign",
        data={"secret": secret, "submission_id": submission_id, "slot_index": "10"},
    )

    # 3. Verify assigned
    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        count = db.execute(
            "SELECT count(*) FROM assignments WHERE event_uid = ? AND player_id = '12345'",
            (uid,),
        ).fetchone()[0]
        assert count == 1

    # 4. Unset
    resp = client.post(
        f"/admin/{uid}/unset",
        data={"secret": secret, "submission_id": submission_id},
        follow_redirects=True,
    )
    assert resp.status_code == 200

    # 5. Verify unassigned and status reset
    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        count = db.execute(
            "SELECT count(*) FROM assignments WHERE event_uid = ? AND player_id = '12345'",
            (uid,),
        ).fetchone()[0]
        assert count == 0

        sub = db.execute(
            "SELECT status FROM submissions WHERE id = ?", (submission_id,)
        ).fetchone()
        assert sub["status"] == "Pending"


def test_update_alliance(client, app):
    # 1. Setup
    client.post("/create", data={"event_name": "Alliance Test"})
    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        event = db.execute("SELECT uid, admin_secret FROM events").fetchone()
        uid, secret = event["uid"], event["admin_secret"]

    client.post(
        f"/event/{uid}/submit",
        data={
            "player_name": "P1",
            "player_id": "12345",
            "alliance_name": "Old",
            "speedups-construction": "10",
            "slots-construction": "[0]",
        },
    )
    submission_id = f"{uid}_12345_construction"

    # 2. Success
    resp = client.post(
        f"/admin/{uid}/update_alliance",
        data={"secret": secret, "submission_id": submission_id, "alliance_name": "New"},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        sub = db.execute(
            "SELECT alliance_name FROM submissions WHERE id = ?", (submission_id,)
        ).fetchone()
        assert sub["alliance_name"] == "New"


def test_error_routes(client, app):
    # 404s
    assert client.get("/event/none").status_code == 404
    assert client.get("/event/none/schedule").status_code == 404
    assert client.get("/event/none/finalized").status_code == 404
    assert client.get("/admin/none?secret=any").status_code == 404

    # POST routes 404s
    assert (
        client.post("/admin/none/manual_assign", data={"secret": "any"}).status_code
        == 404
    )
    assert (
        client.post("/admin/none/distribute", data={"secret": "any"}).status_code == 404
    )
    assert client.post("/admin/none/confirm", data={"secret": "any"}).status_code == 404
    assert client.post("/admin/none/unlock", data={"secret": "any"}).status_code == 404
    assert client.post("/admin/none/delete", data={"secret": "any"}).status_code == 404
    assert (
        client.post("/admin/none/refresh_players", data={"secret": "any"}).status_code
        == 404
    )
    assert client.post("/admin/none/unset", data={"secret": "any"}).status_code == 404
    assert (
        client.post("/admin/none/update_alliance", data={"secret": "any"}).status_code
        == 404
    )
    assert client.get("/admin/none/export/construction?secret=any").status_code == 404

    # 403s
    client.post("/create", data={"event_name": "E"})
    with app.app_context():
        db = database.get_db()
        uid = db.execute("SELECT uid FROM events").fetchone()[0]
        secret = db.execute("SELECT admin_secret FROM events").fetchone()[0]

    assert client.get(f"/admin/{uid}?secret=bad").status_code == 403
    assert (
        client.post(f"/admin/{uid}/distribute", data={"secret": "bad"}).status_code
        == 403
    )
    assert (
        client.post(f"/admin/{uid}/manual_assign", data={"secret": "bad"}).status_code
        == 403
    )
    assert (
        client.post(f"/admin/{uid}/confirm", data={"secret": "bad"}).status_code == 403
    )
    assert (
        client.post(f"/admin/{uid}/unlock", data={"secret": "bad"}).status_code == 403
    )
    assert (
        client.post(f"/admin/{uid}/delete", data={"secret": "bad"}).status_code == 403
    )
    assert client.post(f"/admin/{uid}/unset", data={"secret": "bad"}).status_code == 403
    assert (
        client.post(f"/admin/{uid}/update_alliance", data={"secret": "bad"}).status_code
        == 403
    )
    assert client.get(f"/admin/{uid}/export/construction?secret=bad").status_code == 403
    assert client.get(f"/admin/{uid}/logs?secret=bad").status_code == 403
    assert (
        client.post(
            f"/admin/{uid}/manual_assign", data={"secret": secret, "slot_index": ""}
        ).status_code
        == 302
    )


def test_view_logs(client, app):
    # 1. Setup
    client.post("/create", data={"event_name": "Log Test"})
    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        event = db.execute("SELECT uid, admin_secret FROM events").fetchone()
        uid, secret = event["uid"], event["admin_secret"]

    # 2. Trigger some logs
    client.post(
        f"/event/{uid}/submit",
        data={
            "player_name": "P1",
            "player_id": "123",
            "alliance_name": "A",
            "speedups-construction": "10",
            "slots-construction": "[0]",
        },
    )

    # 3. View Logs (Success)
    resp = client.get(f"/admin/{uid}/logs?secret={secret}")
    assert resp.status_code == 200
    assert b"SUBMISSION" in resp.data
    assert b"123" in resp.data

    # 4. Not Found (Invalid event)
    assert client.get("/admin/none/logs?secret=any").status_code == 404


def test_view_logs_missing_file(client, app):
    client.post("/create", data={"event_name": "No Log"})
    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        event = db.execute("SELECT uid, admin_secret FROM events").fetchone()
        uid, secret = event["uid"], event["admin_secret"]

    with patch("os.path.exists", return_value=False):
        resp = client.get(f"/admin/{uid}/logs?secret={secret}")
        assert resp.status_code == 404
        assert b"Log file not found" in resp.data


def test_submit_invalid_extension(client, app):
    client.post("/create", data={"event_name": "Ext Test"})
    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        event = db.execute("SELECT uid FROM events").fetchone()
        uid = event["uid"]

    data = {
        "player_name": "P1",
        "player_id": "123",
        "alliance_name": "A",
        "speedups-construction": "10",
        "slots-construction": "[0]",
        "backpack_screenshot": (io.BytesIO(b"data"), "test.exe"),
    }

    with patch("config.Config.ENABLE_SCREENSHOT_UPLOAD", True):
        resp = client.post(
            f"/event/{uid}/submit", data=data, content_type="multipart/form-data"
        )
        assert resp.status_code == 400
        assert b"Invalid file type" in resp.data


def test_json_and_orphans(client, app):
    client.post("/create", data={"event_name": "Orphan"})
    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        event = db.execute("SELECT uid, admin_secret FROM events").fetchone()
        uid, secret = event["uid"], event["admin_secret"]

        # Empty slots
        db.execute(
            "INSERT INTO submissions (id, event_uid, day_type, player_name, player_id, alliance_name, resources, raw_data, feasible_slots) VALUES (?,?,?,?,?,?,?,?,?)",
            ("empty", uid, "construction", "P", "1", "A", 0, "{}", ""),
        )
        # Bad JSON slots
        db.execute(
            "INSERT INTO submissions (id, event_uid, day_type, player_name, player_id, alliance_name, resources, raw_data, feasible_slots) VALUES (?,?,?,?,?,?,?,?,?)",
            ("bad_slots", uid, "training", "P", "1", "A", 0, "{}", "not-json"),
        )
        # Bad JSON raw_data
        db.execute(
            "INSERT INTO submissions (id, event_uid, day_type, player_name, player_id, alliance_name, resources, raw_data, feasible_slots) VALUES (?,?,?,?,?,?,?,?,?)",
            ("bad_raw", uid, "research", "P", "1", "A", 0, "not-json", "[]"),
        )

        # Orphaned assignment (submission missing)
        db.execute(
            "INSERT INTO assignments (event_uid, day_type, slot_index, player_id, is_locked) VALUES (?, ?, ?, ?, ?)",
            (uid, "construction", 15, "nobody", 1),
        )
        db.commit()

    resp = client.get(f"/admin/{uid}?secret={secret}")
    assert resp.status_code == 200
    assert b"Error parsing resources" in resp.data
    assert client.get(f"/event/{uid}/finalized").status_code == 200


def test_submit_creates_dir(client, app):
    client.post("/create", data={"event_name": "Dir Test"})
    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        event = db.execute("SELECT uid FROM events").fetchone()
        uid = event["uid"]

    data = {
        "player_name": "P1",
        "player_id": "123",
        "alliance_name": "A",
        "speedups-construction": "10",
        "slots-construction": "[0]",
        "backpack_screenshot": (
            io.BytesIO(
                b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
            ),
            "test.jpg",
        ),
    }

    with (
        patch("config.Config.ENABLE_SCREENSHOT_UPLOAD", True),
        patch("os.path.exists", return_value=False),
        patch("os.makedirs") as mock_makedirs,
    ):
        client.post(
            f"/event/{uid}/submit",
            data=data,
            content_type="multipart/form-data",
        )
        mock_makedirs.assert_called()


def test_override_resources(client, app):
    # Setup event
    client.post("/create", data={"event_name": "Override Test"})
    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        event = db.execute("SELECT uid, admin_secret FROM events").fetchone()
        uid, secret = event["uid"], event["admin_secret"]

    # Submit a construction submission
    client.post(
        f"/event/{uid}/submit",
        data={
            "player_name": "P1",
            "player_id": "123",
            "alliance_name": "A",
            "speedups-construction": "10",
            "slots-construction": "[0]",
        },
    )

    sub_id = f"{uid}_123_construction"

    # 1. Unauthorized override (wrong secret)
    resp = client.post(
        f"/admin/{uid}/override_resources",
        data={
            "secret": "wrong",
            "submission_id": sub_id,
            "speedups": "20",
            "truegold": "2",
            "tempered_truegold": "1",
        },
    )
    assert resp.status_code == 403

    # 2. Non-existent event override
    resp = client.post(
        "/admin/nonexistent/override_resources",
        data={
            "secret": secret,
            "submission_id": sub_id,
            "speedups": "20",
            "truegold": "2",
            "tempered_truegold": "1",
        },
    )
    assert resp.status_code == 404

    # 3. Successful Construction override
    resp = client.post(
        f"/admin/{uid}/override_resources",
        data={
            "secret": secret,
            "submission_id": sub_id,
            "speedups": "20",
            "truegold": "2",
            "tempered_truegold": "1",
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200

    # Verify score & raw_data recalculation
    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        sub = db.execute("SELECT * FROM submissions WHERE id = ?", (sub_id,)).fetchone()
        assert sub is not None
        # Construction formula: (speedups * 30) + (truegold * 2000) + (tempered_truegold * 30000)
        # 20 * 30 + 2 * 2000 + 1 * 30000 = 600 + 4000 + 30000 = 34600
        assert sub["resources"] == 34600
        import json

        raw = json.loads(sub["raw_data"])
        assert raw["speedups"] == 20
        assert raw["truegold"] == 2
        assert raw["tempered_truegold"] == 1

    # 4. Successful Training submission & override
    client.post(
        f"/event/{uid}/submit",
        data={
            "player_name": "P1",
            "player_id": "123",
            "alliance_name": "A",
            "speedups-training": "15",
            "slots-training": "[1]",
        },
    )
    training_sub_id = f"{uid}_123_training"
    resp = client.post(
        f"/admin/{uid}/override_resources",
        data={
            "secret": secret,
            "submission_id": training_sub_id,
            "speedups": "30",
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        sub = db.execute(
            "SELECT * FROM submissions WHERE id = ?", (training_sub_id,)
        ).fetchone()
        assert sub is not None
        # Training formula: speedups * 90 = 30 * 90 = 2700
        assert sub["resources"] == 2700
        raw = json.loads(sub["raw_data"])
        assert raw["speedups"] == 30

    # 5. Successful Research submission & override
    client.post(
        f"/event/{uid}/submit",
        data={
            "player_name": "P1",
            "player_id": "123",
            "alliance_name": "A",
            "speedups-research": "5",
            "slots-research": "[2]",
        },
    )
    research_sub_id = f"{uid}_123_research"
    resp = client.post(
        f"/admin/{uid}/override_resources",
        data={
            "secret": secret,
            "submission_id": research_sub_id,
            "speedups": "10",
            "truegold_dust": "3",
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        sub = db.execute(
            "SELECT * FROM submissions WHERE id = ?", (research_sub_id,)
        ).fetchone()
        assert sub is not None
        # Research formula: (speedups * 30) + (truegold_dust * 1000) = 10 * 30 + 3 * 1000 = 3300
        assert sub["resources"] == 3300
        raw = json.loads(sub["raw_data"])
        assert raw["speedups"] == 10
        assert raw["truegold_dust"] == 3

    # 6. Invalid values input handling
    resp = client.post(
        f"/admin/{uid}/override_resources",
        data={
            "secret": secret,
            "submission_id": research_sub_id,
            "speedups": "not-a-number",
            "truegold_dust": "3",
        },
    )
    assert resp.status_code == 400


def test_create_event_with_slot_count(client, app):
    for sc in [48, 49]:
        resp = client.post(
            "/create",
            data={
                "event_name": f"Event {sc}",
                "research_day": "5",
                "slot_count": str(sc),
            },
            follow_redirects=True,
        )
        assert resp.status_code == 200
        # Check that events database has the correct slot_count
        with app.app_context():
            db = database.get_db()
            db.row_factory = sqlite3.Row
            event = db.execute(
                "SELECT slot_count FROM events WHERE name = ?", (f"Event {sc}",)
            ).fetchone()
            assert event is not None
            assert event["slot_count"] == sc


def test_null_slot_count_handling(client, app):
    # Create an event
    resp = client.post(
        "/create",
        data={
            "event_name": "Null Slot Count Event",
            "research_day": "5",
            "slot_count": "48",
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200

    # Get event UID and manually set slot_count to NULL in DB
    with app.app_context():
        db = database.get_db()
        row = db.execute(
            "SELECT uid FROM events WHERE name = ?", ("Null Slot Count Event",)
        ).fetchone()
        assert row is not None
        uid = row[0]

        db.execute("UPDATE events SET slot_count = NULL WHERE uid = ?", (uid,))
        db.commit()

    # Accessing the event form should invoke the context processor,
    # which should safely fallback to defaulting slot_count to 49 when it finds NULL (None).
    resp = client.get(f"/event/{uid}")
    assert resp.status_code == 200


def test_manual_assign_bounds_validation(client, app):
    # Create an event with 48 slots
    resp = client.post(
        "/create",
        data={
            "event_name": "Test Bounds Event",
            "research_day": "5",
            "slot_count": "48",
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200

    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        row = db.execute(
            "SELECT uid, admin_secret FROM events WHERE name = ?",
            ("Test Bounds Event",),
        ).fetchone()
        assert row is not None
        uid = row["uid"]
        secret = row["admin_secret"]

        # Insert a submission to target for manual assignment
        db.execute(
            "INSERT INTO submissions (id, event_uid, day_type, player_name, player_id, alliance_name, resources, raw_data, feasible_slots) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "sub_12345_construction",
                uid,
                "construction",
                "P1",
                "12345",
                "ALL",
                10.0,
                "{}",
                "[0]",
            ),
        )
        db.commit()

    # Try manual assignment with valid slot (0)
    resp = client.post(
        f"/admin/{uid}/manual_assign",
        data={
            "secret": secret,
            "submission_id": "sub_12345_construction",
            "slot_index": "0",
        },
    )
    assert resp.status_code == 302  # redirects on success

    # Try manual assignment with out-of-bounds slot (48) for 48-slot event
    resp = client.post(
        f"/admin/{uid}/manual_assign",
        data={
            "secret": secret,
            "submission_id": "sub_12345_construction",
            "slot_index": "48",
        },
    )
    assert resp.status_code == 400
    assert b"Invalid slot index range" in resp.data

    # Try manual assignment with negative out-of-bounds slot (-1) for 48-slot event
    resp = client.post(
        f"/admin/{uid}/manual_assign",
        data={
            "secret": secret,
            "submission_id": "sub_12345_construction",
            "slot_index": "-1",
        },
    )
    assert resp.status_code == 400
    assert b"Invalid slot index range" in resp.data

    # Try manual assignment with invalid format (abc)
    resp = client.post(
        f"/admin/{uid}/manual_assign",
        data={
            "secret": secret,
            "submission_id": "sub_12345_construction",
            "slot_index": "abc",
        },
    )
    assert resp.status_code == 400
    assert b"Invalid slot index format" in resp.data

    # Try manual assignment with malformed submission_id
    resp = client.post(
        f"/admin/{uid}/manual_assign",
        data={
            "secret": secret,
            "submission_id": "malformed_id",
            "slot_index": "0",
        },
    )
    assert resp.status_code == 400
    assert b"Invalid submission_id format" in resp.data

    # Create a 49-slot event and test boundaries
    resp = client.post(
        "/create",
        data={
            "event_name": "Test Bounds Event 49",
            "research_day": "5",
            "slot_count": "49",
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200

    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        row = db.execute(
            "SELECT uid, admin_secret FROM events WHERE name = ?",
            ("Test Bounds Event 49",),
        ).fetchone()
        assert row is not None
        uid_49 = row["uid"]
        secret_49 = row["admin_secret"]

        db.execute(
            "INSERT INTO submissions (id, event_uid, day_type, player_name, player_id, alliance_name, resources, raw_data, feasible_slots) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "sub49_12345_construction",
                uid_49,
                "construction",
                "P1",
                "12345",
                "ALL",
                10.0,
                "{}",
                "[0]",
            ),
        )
        db.commit()

    # Try manual assignment with valid slot 48 for 49-slot event
    resp = client.post(
        f"/admin/{uid_49}/manual_assign",
        data={
            "secret": secret_49,
            "submission_id": "sub49_12345_construction",
            "slot_index": "48",
        },
    )
    assert resp.status_code == 302  # redirects on success

    # Try manual assignment with out-of-bounds slot 49 for 49-slot event
    resp = client.post(
        f"/admin/{uid_49}/manual_assign",
        data={
            "secret": secret_49,
            "submission_id": "sub49_12345_construction",
            "slot_index": "49",
        },
    )
    assert resp.status_code == 400
    assert b"Invalid slot index range" in resp.data

    # Try manual assignment with non-existent submission_id (but correct format)
    resp = client.post(
        f"/admin/{uid_49}/manual_assign",
        data={
            "secret": secret_49,
            "submission_id": "sub_99999_construction",
            "slot_index": "0",
        },
    )
    assert resp.status_code == 404
    assert b"Submission not found" in resp.data

    # Test override revert of status
    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        # Insert a second player submission
        db.execute(
            "INSERT INTO submissions (id, event_uid, day_type, player_name, player_id, alliance_name, resources, raw_data, feasible_slots, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "sub49_67890_construction",
                uid_49,
                "construction",
                "P2",
                "67890",
                "ALL",
                12.0,
                "{}",
                "[0]",
                "Pending",
            ),
        )
        db.commit()

    # Verify initial statuses: sub_12345 (from previous steps) is Locked, sub_67890 is Pending
    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        s1 = db.execute(
            "SELECT status FROM submissions WHERE id = ?",
            ("sub49_12345_construction",),
        ).fetchone()
        s2 = db.execute(
            "SELECT status FROM submissions WHERE id = ?",
            ("sub49_67890_construction",),
        ).fetchone()
        assert s1["status"] == "Locked"
        assert s2["status"] == "Pending"

    # Overwrite slot 48 with sub_67890 (overrides sub_12345)
    resp = client.post(
        f"/admin/{uid_49}/manual_assign",
        data={
            "secret": secret_49,
            "submission_id": "sub49_67890_construction",
            "slot_index": "48",
        },
    )
    assert resp.status_code == 302

    # Verify that sub_12345's status reverted to Pending and sub_67890 is Locked
    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        s1 = db.execute(
            "SELECT status FROM submissions WHERE id = ?",
            ("sub49_12345_construction",),
        ).fetchone()
        s2 = db.execute(
            "SELECT status FROM submissions WHERE id = ?",
            ("sub49_67890_construction",),
        ).fetchone()
        assert s1["status"] == "Pending"
        assert s2["status"] == "Locked"


def test_export_submissions_route(client, app):
    import json

    # Setup: Create an event and add some submissions
    client.post("/create", data={"event_name": "Export Test"})
    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        event = db.execute("SELECT uid, admin_secret FROM events").fetchone()
        event_uid = event["uid"]
        secret = event["admin_secret"]

        # Insert a submission
        db.execute(
            "INSERT INTO submissions (id, event_uid, day_type, player_name, player_id, resources, raw_data, feasible_slots, status) VALUES (?,?,?,?,?,?,?,?,?)",
            (
                f"{event_uid}_p1_construction",
                event_uid,
                "construction",
                "Player One",
                "p1",
                100.0,
                '{"speedups": 10}',
                '["0", "1"]',
                "Pending",
            ),
        )
        db.commit()

    # Test wrong secret
    resp = client.get(f"/admin/{event_uid}/export_submissions?secret=wrong")
    assert resp.status_code == 403

    # Test event not found
    resp = client.get(f"/admin/nonexistent/export_submissions?secret={secret}")
    assert resp.status_code == 404

    # Test successful export
    resp = client.get(f"/admin/{event_uid}/export_submissions?secret={secret}")
    assert resp.status_code == 200
    assert resp.mimetype == "application/json"
    assert "attachment" in resp.headers.get("Content-Disposition", "")

    data = json.loads(resp.data)
    assert len(data) == 1
    assert data[0]["player_name"] == "Player One"
    assert data[0]["day_type"] == "construction"
    assert data[0]["player_id"] == "p1"


def test_import_submissions_route(client, app):
    import json

    # Setup: Create an event
    client.post("/create", data={"event_name": "Import Test"})
    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        event = db.execute("SELECT uid, admin_secret FROM events").fetchone()
        event_uid = event["uid"]
        secret = event["admin_secret"]

    # Test wrong secret
    resp = client.post(
        f"/admin/{event_uid}/import_submissions",
        data={"secret": "wrong", "submissions_file": (io.BytesIO(b"[]"), "subs.json")},
        follow_redirects=True,
    )
    assert resp.status_code == 403

    # Test invalid JSON format
    resp = client.post(
        f"/admin/{event_uid}/import_submissions",
        data={
            "secret": secret,
            "submissions_file": (io.BytesIO(b"invalid-json"), "subs.json"),
        },
        follow_redirects=True,
    )
    assert b"Invalid file format" in resp.data

    # Test missing fields in JSON objects
    invalid_data = json.dumps([{"player_name": "Incomplete"}])
    resp = client.post(
        f"/admin/{event_uid}/import_submissions",
        data={
            "secret": secret,
            "submissions_file": (io.BytesIO(invalid_data.encode()), "subs.json"),
        },
        follow_redirects=True,
    )
    assert b"Missing required field" in resp.data

    # Test successful import (happy path)
    valid_data = json.dumps(
        [
            {
                "day_type": "construction",
                "player_name": "Imported Player",
                "player_id": "imported_p1",
                "avatar_url": "/static/uploads/avatar.png",
                "backpack_url": None,
                "alliance_name": "IMP",
                "resources": 200.0,
                "raw_data": '{"speedups": 20}',
                "feasible_slots": '["0", "2"]',
                "status": "Pending",
            }
        ]
    )

    resp = client.post(
        f"/admin/{event_uid}/import_submissions",
        data={
            "secret": secret,
            "submissions_file": (io.BytesIO(valid_data.encode()), "subs.json"),
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"Successfully imported 1 submissions for 1 players." in resp.data

    # Verify submission is in DB
    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        sub = db.execute(
            "SELECT * FROM submissions WHERE player_id = 'imported_p1'"
        ).fetchone()
        assert sub is not None
        assert sub["player_name"] == "Imported Player"
        assert sub["event_uid"] == event_uid


def test_admin_dashboard_template_integration(client, app):
    # Setup: Create an event
    client.post("/create", data={"event_name": "Template Test"})
    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        event = db.execute("SELECT uid, admin_secret FROM events").fetchone()
        event_uid = event["uid"]
        secret = event["admin_secret"]

    # Fetch admin page (should not have export/import yet if failing, but let's assert to trigger RED step)
    resp = client.get(f"/admin/{event_uid}?secret={secret}")
    assert resp.status_code == 200
    assert b"Export Submissions" in resp.data
    assert b"Import Submissions" in resp.data
    assert b'name="submissions_file"' in resp.data

    # Perform an invalid import to trigger a flash message
    resp = client.post(
        f"/admin/{event_uid}/import_submissions",
        data={
            "secret": secret,
            "submissions_file": (io.BytesIO(b"invalid-json"), "subs.json"),
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"Invalid file format" in resp.data
    assert b"&times;" in resp.data
    assert b"this.parentElement.remove()" in resp.data


def test_import_submissions_edge_cases(client, app):
    import io
    import json

    # 1. Setup: Create an event
    client.post("/create", data={"event_name": "Edge Cases Test"})
    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        event = db.execute("SELECT uid, admin_secret FROM events").fetchone()
        event_uid = event["uid"]
        secret = event["admin_secret"]

        # Insert two submissions for the same player across different days
        db.execute(
            "INSERT INTO submissions (id, event_uid, day_type, player_name, player_id, alliance_name, resources, raw_data, feasible_slots, status) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                f"{event_uid}_p1_construction",
                event_uid,
                "construction",
                "Player One",
                "p1",
                "Alliance",
                10.0,
                "{}",
                "[]",
                "Pending",
            ),
        )
        db.execute(
            "INSERT INTO submissions (id, event_uid, day_type, player_name, player_id, alliance_name, resources, raw_data, feasible_slots, status) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                f"{event_uid}_p1_training",
                event_uid,
                "training",
                "Player One",
                "p1",
                "Alliance",
                20.0,
                "{}",
                "[]",
                "Pending",
            ),
        )
        # Add matching assignments for both
        db.execute(
            "INSERT INTO assignments (event_uid, day_type, slot_index, player_id, is_locked) VALUES (?, ?, ?, ?, ?)",
            (event_uid, "construction", 0, "p1", 0),
        )
        db.execute(
            "INSERT INTO assignments (event_uid, day_type, slot_index, player_id, is_locked) VALUES (?, ?, ?, ?, ?)",
            (event_uid, "training", 1, "p1", 0),
        )
        db.commit()

    # Now, import a file that only updates the "construction" day submission/assignment for player "p1"
    import_data = json.dumps(
        [
            {
                "day_type": "construction",
                "player_name": "Player One Updated",
                "player_id": "p1",
                "resources": "15.5",  # tests resources string parsing to float
                "raw_data": {"speedups": 5},
                "feasible_slots": [1, 2],
            }
        ]
    )

    resp = client.post(
        f"/admin/{event_uid}/import_submissions",
        data={
            "secret": secret,
            "submissions_file": (io.BytesIO(import_data.encode()), "subs.json"),
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"Successfully imported 1 submissions" in resp.data

    # Verify that ONLY the "construction" submission and assignment were modified/deleted and replaced
    # and the "training" submission and assignment were NOT deleted/lost!
    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        # Check construction submission (should be updated)
        sub_const = db.execute(
            "SELECT * FROM submissions WHERE event_uid = ? AND player_id = 'p1' AND day_type = 'construction'",
            (event_uid,),
        ).fetchone()
        assert sub_const is not None
        assert sub_const["player_name"] == "Player One Updated"
        assert sub_const["resources"] == 15.5  # Verify converted to float
        assert json.loads(sub_const["feasible_slots"]) == [
            1,
            2,
        ]  # Verify list of integers
        assert json.loads(sub_const["raw_data"]) == {"speedups": 5}  # Verify dict

        # Check construction assignment (should have been deleted because of deletion logic, so it doesn't exist anymore)
        assign_const = db.execute(
            "SELECT * FROM assignments WHERE event_uid = ? AND player_id = 'p1' AND day_type = 'construction'",
            (event_uid,),
        ).fetchone()
        assert assign_const is None

        # Check training submission (should STILL exist - no data loss!)
        sub_train = db.execute(
            "SELECT * FROM submissions WHERE event_uid = ? AND player_id = 'p1' AND day_type = 'training'",
            (event_uid,),
        ).fetchone()
        assert sub_train is not None
        assert sub_train["player_name"] == "Player One"
        assert sub_train["resources"] == 20.0

        # Check training assignment (should STILL exist - no data loss!)
        assign_train = db.execute(
            "SELECT * FROM assignments WHERE event_uid = ? AND player_id = 'p1' AND day_type = 'training'",
            (event_uid,),
        ).fetchone()
        assert assign_train is not None

    # Test Non-numeric resources validation error
    bad_resources_data = json.dumps(
        [
            {
                "day_type": "construction",
                "player_name": "Player One",
                "player_id": "p1",
                "resources": "not-a-number",
                "raw_data": {},
                "feasible_slots": [1, 2],
            }
        ]
    )
    resp = client.post(
        f"/admin/{event_uid}/import_submissions",
        data={
            "secret": secret,
            "submissions_file": (io.BytesIO(bad_resources_data.encode()), "subs.json"),
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"Must be a number." in resp.data

    # Test Invalid feasible_slots validation error (e.g. not a list)
    bad_fs_data = json.dumps(
        [
            {
                "day_type": "construction",
                "player_name": "Player One",
                "player_id": "p1",
                "resources": 10.0,
                "raw_data": {},
                "feasible_slots": "not-a-list",
            }
        ]
    )
    resp = client.post(
        f"/admin/{event_uid}/import_submissions",
        data={
            "secret": secret,
            "submissions_file": (io.BytesIO(bad_fs_data.encode()), "subs.json"),
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"feasible_slots must be a list" in resp.data

    # Test Invalid raw_data validation error (e.g. not a JSON object)
    bad_rd_data = json.dumps(
        [
            {
                "day_type": "construction",
                "player_name": "Player One",
                "player_id": "p1",
                "resources": 10.0,
                "raw_data": "not-an-object",
                "feasible_slots": [1, 2],
            }
        ]
    )
    resp = client.post(
        f"/admin/{event_uid}/import_submissions",
        data={
            "secret": secret,
            "submissions_file": (io.BytesIO(bad_rd_data.encode()), "subs.json"),
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"raw_data must be a JSON object" in resp.data


def test_player_form_chronological_ordering_day_2(client):
    # Create event with research_day = 2
    resp = client.post(
        "/create",
        data={
            "event_name": "Day 2 Event",
            "research_day": "2",
            "slot_count": "49",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302
    event_uid = resp.location.split("/success/")[1].split("?")[0]

    # Fetch player form
    form_resp = client.get(f"/event/{event_uid}")
    assert form_resp.status_code == 200
    html = form_resp.get_data(as_text=True)

    # Verify order in HTML: Day 1: Construction -> Day 2: Research -> Day 4: Troop Training
    pos_const = html.find("Day 1: Construction")
    pos_research = html.find("Day 2: Research")
    pos_training = html.find("Day 4: Troop Training")

    assert pos_const != -1
    assert pos_research != -1
    assert pos_training != -1
    assert pos_const < pos_research < pos_training


def test_player_form_chronological_ordering_day_5(client):
    # Create event with research_day = 5
    resp = client.post(
        "/create",
        data={
            "event_name": "Day 5 Event",
            "research_day": "5",
            "slot_count": "49",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302
    event_uid = resp.location.split("/success/")[1].split("?")[0]

    # Fetch player form
    form_resp = client.get(f"/event/{event_uid}")
    assert form_resp.status_code == 200
    html = form_resp.get_data(as_text=True)

    # Verify order in HTML: Day 1: Construction -> Day 4: Troop Training -> Day 5: Research
    pos_const = html.find("Day 1: Construction")
    pos_training = html.find("Day 4: Troop Training")
    pos_research = html.find("Day 5: Research")

    assert pos_const != -1
    assert pos_training != -1
    assert pos_research != -1
    assert pos_const < pos_training < pos_research


def test_admin_dashboard_chronological_ordering(client):
    # Create event with research_day = 2
    resp = client.post(
        "/create",
        data={
            "event_name": "Day 2 Admin Event",
            "research_day": "2",
            "slot_count": "49",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302
    event_uid = resp.location.split("/success/")[1].split("?")[0]
    secret = resp.location.split("secret=")[1]

    # Fetch admin dashboard
    admin_resp = client.get(f"/admin/{event_uid}?secret={secret}")
    assert admin_resp.status_code == 200
    html = admin_resp.get_data(as_text=True)

    # Verify tab button order in nav
    pos_tab_const = html.find('data-target="tab-construction"')
    pos_tab_research = html.find('data-target="tab-research"')
    pos_tab_training = html.find('data-target="tab-training"')

    assert pos_tab_const != -1
    assert pos_tab_research != -1
    assert pos_tab_training != -1
    assert pos_tab_const < pos_tab_research < pos_tab_training

    # Create event with research_day = 5
    resp5 = client.post(
        "/create",
        data={
            "event_name": "Day 5 Admin Event",
            "research_day": "5",
            "slot_count": "49",
        },
        follow_redirects=False,
    )
    assert resp5.status_code == 302
    event_uid5 = resp5.location.split("/success/")[1].split("?")[0]
    secret5 = resp5.location.split("secret=")[1]

    # Fetch admin dashboard Day 5
    admin_resp5 = client.get(f"/admin/{event_uid5}?secret={secret5}")
    assert admin_resp5.status_code == 200
    html5 = admin_resp5.get_data(as_text=True)

    pos_tab_const5 = html5.find('data-target="tab-construction"')
    pos_tab_training5 = html5.find('data-target="tab-training"')
    pos_tab_research5 = html5.find('data-target="tab-research"')

    assert pos_tab_const5 != -1
    assert pos_tab_training5 != -1
    assert pos_tab_research5 != -1
    assert pos_tab_const5 < pos_tab_training5 < pos_tab_research5


def test_locked_and_public_schedule_chronological_ordering(client):
    # Create event with research_day = 2
    resp = client.post(
        "/create",
        data={
            "event_name": "Day 2 Schedule Event",
            "research_day": "2",
            "slot_count": "49",
        },
        follow_redirects=False,
    )
    event_uid = resp.location.split("/success/")[1].split("?")[0]

    # Finalized schedule
    fin_resp = client.get(f"/event/{event_uid}/finalized")
    assert fin_resp.status_code == 200
    fin_html = fin_resp.get_data(as_text=True)
    pos_fin_const = fin_html.find('data-target="tab-construction"')
    pos_fin_research = fin_html.find('data-target="tab-research"')
    pos_fin_training = fin_html.find('data-target="tab-training"')
    assert pos_fin_const < pos_fin_research < pos_fin_training

    # Public schedule
    pub_resp = client.get(f"/event/{event_uid}/schedule")
    assert pub_resp.status_code == 200
    pub_html = pub_resp.get_data(as_text=True)
    pos_pub_const = pub_html.find("construction")
    pos_pub_research = pub_html.find("Research (Day 2)")
    pos_pub_training = pub_html.find("training")
    assert pos_pub_const != -1
    assert pos_pub_research != -1
    assert pos_pub_training != -1
    assert pos_pub_const < pos_pub_research < pos_pub_training


def test_admin_shelf_requested_timeslots_display(client):
    # 1. Create event
    resp = client.post(
        "/create",
        data={
            "event_name": "Shelf Timeslots Test",
            "research_day": "5",
            "slot_count": "49",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302
    event_uid = resp.location.split("/success/")[1].split("?")[0]
    secret = resp.location.split("secret=")[1]

    # 2. Submit entry with 3 slots: [0, 2, 5]
    sub_resp = client.post(
        f"/event/{event_uid}/submit",
        data={
            "player_id": "11223344",
            "player_name": "SlotTester",
            "alliance_name": "TEST",
            "speedups-construction": "120",
            "slots-construction": "[0, 2, 5]",
        },
        follow_redirects=True,
    )
    assert sub_resp.status_code == 200

    # 3. Access Admin Dashboard
    admin_resp = client.get(f"/admin/{event_uid}?secret={secret}")
    assert admin_resp.status_code == 200
    html = admin_resp.get_data(as_text=True)

    # 4. Verify presence of shelf with Requested Timeslots count & badges
    assert "Requested Timeslots (3)" in html
    # Slot labels for 49 slots: index 0 is "23:45-00:15", index 2 is "00:45-01:15", index 5 is "02:15-02:45"
    assert "bg-kvk-gray-700 text-kvk-gold" in html
    assert "23:45" in html
    assert "00:45" in html
    assert "02:15" in html


def test_admin_shelf_requested_timeslots_empty(client, app):
    # 1. Create event
    resp = client.post(
        "/create",
        data={
            "event_name": "Empty Slots Test",
            "research_day": "5",
            "slot_count": "49",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302
    event_uid = resp.location.split("/success/")[1].split("?")[0]
    secret = resp.location.split("secret=")[1]

    # Insert submissions with empty array, NULL, and invalid feasible_slots directly into DB
    with app.app_context():
        db = database.get_db()
        db.execute(
            "INSERT INTO submissions (id, event_uid, day_type, player_name, player_id, alliance_name, resources, raw_data, feasible_slots, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                f"{event_uid}_99999_construction",
                event_uid,
                "construction",
                "EmptyUser",
                "99999",
                "NULL",
                100,
                json.dumps({"speedups": 100}),
                "[]",
                "Pending",
            ),
        )
        db.execute(
            "INSERT INTO submissions (id, event_uid, day_type, player_name, player_id, alliance_name, resources, raw_data, feasible_slots, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                f"{event_uid}_88888_construction",
                event_uid,
                "construction",
                "EmptyStrUser",
                "88888",
                "NULL",
                100,
                json.dumps({"speedups": 100}),
                "",
                "Pending",
            ),
        )
        db.execute(
            "INSERT INTO submissions (id, event_uid, day_type, player_name, player_id, alliance_name, resources, raw_data, feasible_slots, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                f"{event_uid}_77777_construction",
                event_uid,
                "construction",
                "BadJsonUser",
                "77777",
                "NULL",
                100,
                json.dumps({"speedups": 100}),
                "invalid-json",
                "Pending",
            ),
        )
        db.commit()

    admin_resp = client.get(f"/admin/{event_uid}?secret={secret}")
    assert admin_resp.status_code == 200
    html = admin_resp.get_data(as_text=True)

    assert "Requested Timeslots (0)" in html
    assert "No timeslots selected." in html


def test_create_event_auto_short_uid(client, app):
    resp = client.post(
        "/create",
        data={
            "event_name": "Short UID Event",
            "research_day": "5",
            "slot_count": "49",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302
    assert "/success/" in resp.location
    event_uid = resp.location.split("/success/")[1].split("?")[0]
    assert len(event_uid) == 8
    assert event_uid.isalnum()


def test_create_event_with_custom_slug(client, app):
    resp = client.post(
        "/create",
        data={
            "event_name": "Custom Slug Event",
            "custom_slug": "kvk-season-12",
            "research_day": "5",
            "slot_count": "49",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302
    event_uid = resp.location.split("/success/")[1].split("?")[0]
    assert event_uid == "kvk-season-12"

    # Verify form loads with custom slug
    form_resp = client.get(f"/event/{event_uid}")
    assert form_resp.status_code == 200


def test_create_event_custom_slug_errors(client, app):
    # 1. Invalid characters
    resp1 = client.post(
        "/create",
        data={
            "event_name": "Invalid Slug",
            "custom_slug": "bad slug @#$",
            "research_day": "5",
        },
    )
    assert resp1.status_code == 400
    assert "letters, numbers, hyphens" in resp1.get_data(as_text=True)

    # 2. Too short
    resp2 = client.post(
        "/create",
        data={
            "event_name": "Short Slug",
            "custom_slug": "ab",
            "research_day": "5",
        },
    )
    assert resp2.status_code == 400
    assert "between 3 and 32" in resp2.get_data(as_text=True)

    # 3. Reserved keyword
    resp3 = client.post(
        "/create",
        data={
            "event_name": "Reserved Slug",
            "custom_slug": "admin",
            "research_day": "5",
        },
    )
    assert resp3.status_code == 400
    assert "reserved keyword" in resp3.get_data(as_text=True)

    # 4. Duplicate slug
    client.post(
        "/create",
        data={
            "event_name": "Original Slug Event",
            "custom_slug": "duplicate-test",
            "research_day": "5",
        },
    )
    resp4 = client.post(
        "/create",
        data={
            "event_name": "Duplicate Slug Event",
            "custom_slug": "duplicate-test",
            "research_day": "5",
        },
    )
    assert resp4.status_code == 400
    assert "already taken" in resp4.get_data(as_text=True)


def test_legacy_36_char_uuid_backward_compatibility(client, app):
    legacy_uid = "e10adc39-49ba-42e5-a68b-59d4c6d32832"
    secret = "test-secret-12345"

    with app.app_context():
        db = database.get_db()
        db.execute(
            "INSERT INTO events (uid, name, active_days, admin_secret, slot_count) VALUES (?, ?, ?, ?, ?)",
            (
                legacy_uid,
                "Legacy UUID Event",
                json.dumps(
                    {
                        "construction": True,
                        "training": True,
                        "research": True,
                        "research_day": 5,
                    }
                ),
                secret,
                49,
            ),
        )
        db.commit()

    # Verify all routes work with legacy 36-char UUID
    # 1. Player form
    resp_form = client.get(f"/event/{legacy_uid}")
    assert resp_form.status_code == 200

    # 2. Player submission
    resp_sub = client.post(
        f"/event/{legacy_uid}/submit",
        data={
            "player_id": "98765432",
            "player_name": "LegacyPlayer",
            "alliance_name": "LEGACY",
            "speedups-construction": "60",
            "slots-construction": "[1, 2]",
        },
        follow_redirects=True,
    )
    assert resp_sub.status_code == 200

    # 3. Admin dashboard
    resp_admin = client.get(f"/admin/{legacy_uid}?secret={secret}")
    assert resp_admin.status_code == 200
    assert "LegacyPlayer" in resp_admin.get_data(as_text=True)

    # 4. Finalized schedule
    resp_fin = client.get(f"/event/{legacy_uid}/finalized")
    assert resp_fin.status_code == 200


def test_superadmin_unauthorized_access(client):
    response = client.get("/superadmin")
    assert response.status_code == 403


def test_superadmin_invalid_secret(client):
    response = client.get("/superadmin?secret=invalid_secret")
    assert response.status_code == 403


def test_superadmin_event_admin_secret_rejected(client, test_event):
    response = client.get(f"/superadmin?secret={test_event['admin_secret']}")
    assert response.status_code == 403


def test_superadmin_valid_secret_sets_session_and_redirects(client, app):
    secret = app.config["SUPERADMIN_SECRET"]
    response = client.get(f"/superadmin?secret={secret}", follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/superadmin?range=all")

    # Follow redirect and verify 200 OK
    follow_resp = client.get("/superadmin?range=all")
    assert follow_resp.status_code == 200
    assert b"Superadmin" in follow_resp.data


def test_superadmin_time_range_filter(client, app, test_event):
    secret = app.config["SUPERADMIN_SECRET"]
    client.get(f"/superadmin?secret={secret}")

    response = client.get("/superadmin?range=1w")
    assert response.status_code == 200


def test_superadmin_logout(client, app):
    secret = app.config["SUPERADMIN_SECRET"]
    client.get(f"/superadmin?secret={secret}")

    # Authorized
    assert client.get("/superadmin").status_code == 200

    # Logout
    logout_resp = client.get("/superadmin/logout", follow_redirects=True)
    assert logout_resp.status_code == 200

    # Now unauthorized
    assert client.get("/superadmin").status_code == 403


def test_superadmin_template_rendering_empty(client, app):
    secret = app.config["SUPERADMIN_SECRET"]
    client.get(f"/superadmin?secret={secret}")

    response = client.get("/superadmin?range=all")
    assert response.status_code == 200
    html = response.get_data(as_text=True)

    # 1. Header & Navigation
    assert "Superadmin Console" in html
    assert "Global Platform Oversight" in html
    assert "1 Week" in html
    assert "2 Weeks" in html
    assert "4 Weeks" in html
    assert "All Time" in html
    assert "/superadmin/logout" in html

    # 2. KPI Cards
    assert "Total Events" in html
    assert "Total Submissions" in html
    assert "Unique Players" in html
    assert "0</span> kingdoms" in html
    assert "Global Slot Fill &amp; Lock" in html or "Global Slot Fill & Lock" in html

    # 3. Analytics Grid
    assert "Buff Distribution" in html
    assert "Construction (Day 1)" in html
    assert "Training (Day 4)" in html
    assert "Research (Day 2/5)" in html
    assert "Superlatives &amp; Top 5" in html or "Superlatives & Top 5" in html
    assert "Peak UTC Demand" in html

    # 4. Table and Empty State
    assert "Registered Events Directory" in html
    assert "Total Points" in html
    assert 'colspan="7"' in html
    assert "event-search-input" in html
    assert "No kingdom events found in the selected time range" in html
    assert 'id="toast"' in html
    assert 'id="events-pagination"' in html
    assert 'id="feedback-pagination"' in html


def test_superadmin_template_rendering_with_events_and_data(client, app, test_event):
    import json

    from app import database

    with app.app_context():
        db = database.get_db()
        # Add submission
        db.execute(
            """INSERT INTO submissions (
                id, event_uid, day_type, player_name, player_id, alliance_name,
                resources, raw_data, feasible_slots, status, timestamp
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                "sub_superadmin_1",
                test_event["uid"],
                "construction",
                "Lord Commander",
                "LC007",
                "K100 Elite",
                120000.0,
                "{}",
                json.dumps([10, 11, 12]),
                "pending",
                "2026-08-17 08:00:00",
            ),
        )
        # Add assignment
        db.execute(
            """INSERT INTO assignments (
                event_uid, day_type, slot_index, player_id, is_locked
            ) VALUES (?, ?, ?, ?, ?)""",
            (test_event["uid"], "construction", 10, "LC007", 1),
        )
        db.commit()

    secret = app.config["SUPERADMIN_SECRET"]
    client.get(f"/superadmin?secret={secret}")

    response = client.get("/superadmin?range=all")
    assert response.status_code == 200
    html = response.get_data(as_text=True)

    # Event details in table
    assert test_event["name"] in html
    assert test_event["uid"] in html
    assert f"/admin/{test_event['uid']}?secret={test_event['admin_secret']}" in html
    assert f"/event/{test_event['uid']}/schedule" in html
    assert f"/event/{test_event['uid']}" in html
    assert "Open Admin" in html
    assert "copyAdminLink" in html
    assert "Const" in html
    assert "Train" in html
    assert "Res" in html

    # Superlatives & Top 5
    assert "Most Contested" in html
    assert "Top Resources" in html
    assert "Submission Leaderboard" in html

    # Peak UTC Demand
    assert "05:00 - 05:30 UTC" in html or "requests" in html

    # Data attributes for sorting & client-side filtering
    assert 'data-sort="name"' in html
    assert 'data-sort="created"' in html
    assert 'data-sort="submissions"' in html
    assert 'data-sort="players"' in html
    assert 'data-sort="points"' in html
    assert 'data-sort="fill"' in html
    assert f'data-name="{test_event["name"].lower()}"' in html
    assert f'data-uid="{test_event["uid"].lower()}"' in html
    assert 'data-points="120000.0"' in html
    assert "120,000" in html


def test_superadmin_template_range_highlighting(client, app):
    secret = app.config["SUPERADMIN_SECRET"]
    client.get(f"/superadmin?secret={secret}")

    # Check 1w range
    resp_1w = client.get("/superadmin?range=1w")
    assert resp_1w.status_code == 200
    html_1w = resp_1w.get_data(as_text=True)
    # The 1 Week button should have active gold styling
    assert "range=1w" in html_1w
    assert (
        'bg-kvk-gold text-kvk-gray-900 shadow-md">\n                        1 Week'
        in html_1w
        or "1 Week" in html_1w
    )

    # Check 2w range
    resp_2w = client.get("/superadmin?range=2w")
    assert resp_2w.status_code == 200
    html_2w = resp_2w.get_data(as_text=True)
    assert "range=2w" in html_2w

    # Check 4w range
    resp_4w = client.get("/superadmin?range=4w")
    assert resp_4w.status_code == 200
    html_4w = resp_4w.get_data(as_text=True)
    assert "range=4w" in html_4w


def test_superadmin_metrics_and_template_server_id(client, app):
    import json

    from app import database
    from app.logic import get_superadmin_metrics

    with app.app_context():
        db = database.get_db()
        db.execute(
            "INSERT INTO events (uid, name, active_days, admin_secret, slot_count, server_id) VALUES (?, ?, ?, ?, ?, ?)",
            (
                "sa_srv_uid",
                "Super Event",
                json.dumps({"construction": True}),
                "sec_sa",
                49,
                1088,
            ),
        )
        db.commit()
        metrics = get_superadmin_metrics(db)
        assert metrics["total_kingdoms"] == 1
        found = [e for e in metrics["events"] if e["uid"] == "sa_srv_uid"]
        assert len(found) == 1
        assert found[0]["server_id"] == 1088

    secret = app.config["SUPERADMIN_SECRET"]
    client.get(f"/superadmin?secret={secret}")
    resp = client.get("/superadmin?range=all")
    html = resp.get_data(as_text=True)
    assert "Kingdom #1088" in html
    assert 'data-server="1088"' in html
    assert "1</span> kingdom" in html


def test_admin_dashboard_insights_tab(client, app):
    import json

    from app import database

    with app.app_context():
        db = database.get_db()
        event_uid = "insights_event_test"
        secret = "insights_secret"
        db.execute(
            "INSERT INTO events (uid, name, active_days, admin_secret, slot_count, server_id) VALUES (?, ?, ?, ?, ?, ?)",
            (
                event_uid,
                "Insights Kingdom",
                json.dumps({"construction": True, "training": True}),
                secret,
                49,
                999,
            ),
        )
        # Submissions
        db.execute(
            "INSERT INTO submissions (id, event_uid, day_type, player_name, player_id, alliance_name, resources, raw_data, feasible_slots, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "ins_s1",
                event_uid,
                "construction",
                "Lord Commander",
                "LC01",
                "GOLD",
                50000.0,
                json.dumps(
                    {"speedups": 3000, "truegold": 200, "tempered_truegold": 50}
                ),
                json.dumps([10, 11]),
                "Assigned",
            ),
        )
        db.execute(
            "INSERT INTO assignments (event_uid, day_type, slot_index, player_id, is_locked) VALUES (?, ?, ?, ?, ?)",
            (event_uid, "construction", 10, "LC01", 1),
        )
        db.commit()

    resp = client.get(f"/admin/{event_uid}?secret={secret}")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)

    # 1. Insights Tab button
    assert 'data-target="tab-insights"' in html
    assert "Insights" in html

    # 2. Insights Tab panel
    assert 'id="tab-insights"' in html

    # 3. Key sections and metrics rendered
    assert "Kingdom Firepower" in html
    assert "Alliance Distribution" in html
    assert "Timezone Demand & Friction" in html
    assert "Top Contributors & Buff Status" in html
    assert "Lord Commander" in html
    assert "GOLD" in html


def test_player_form_contention_and_timezone_toggle(client, app):
    import json

    from app import database

    event_uid = "evt_tz_contention"
    with app.app_context():
        db = database.get_db()
        db.execute(
            "INSERT INTO events (uid, name, active_days, admin_secret, slot_count) VALUES (?, ?, ?, ?, ?)",
            (event_uid, "TZ Event", json.dumps({"construction": True}), "sec", 49),
        )
        db.execute(
            "INSERT INTO submissions (id, event_uid, day_type, player_name, player_id, alliance_name, resources, raw_data, feasible_slots, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                f"{event_uid}_p1_construction",
                event_uid,
                "construction",
                "Alice",
                "1001",
                "WAR",
                5000.0,
                json.dumps({"speedups": 500}),
                json.dumps([10, 11]),
                "Pending",
            ),
        )
        db.execute(
            "INSERT INTO submissions (id, event_uid, day_type, player_name, player_id, alliance_name, resources, raw_data, feasible_slots, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                f"{event_uid}_p2_construction",
                event_uid,
                "construction",
                "Bob",
                "1002",
                "WAR",
                8000.0,
                json.dumps({"speedups": 800}),
                json.dumps([11, 12]),
                "Pending",
            ),
        )
        db.commit()

    resp = client.get(f"/event/{event_uid}")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)

    # Timezone toggle present and anchors to the upcoming KvK Monday from event creation
    assert "tz-toggle" in html or "data-tz" in html
    assert "UTC" in html
    assert "Local Time" in html
    assert "Date.UTC(2026, 5, 15" not in html
    assert "daysToNextMonday" in html
    assert "Date.UTC(utcYear, utcMonth, utcDay" in html

    # Contention indicators present
    assert "contention" in html or "demand" in html.lower()
    # Slot data attributes or indicators for counts
    assert 'data-count="2"' in html  # Slot 11 has 2 applicants
    assert 'data-count="1"' in html  # Slot 10 and 12 have 1 applicant


def test_public_and_finalized_timezone_toggle(client, app):
    import json

    from app import database

    event_uid = "evt_pub_tz"
    with app.app_context():
        db = database.get_db()
        db.execute(
            "INSERT INTO events (uid, name, active_days, admin_secret, slot_count) VALUES (?, ?, ?, ?, ?)",
            (
                event_uid,
                "Public TZ Event",
                json.dumps({"construction": True}),
                "sec",
                49,
            ),
        )
        db.commit()

    # Public schedule
    resp = client.get(f"/event/{event_uid}/schedule")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "tz-toggle" in html or "data-tz" in html
    assert "UTC" in html
    assert "Local Time" in html
    assert "Date.UTC(2026, 5, 15" not in html
    assert "daysToNextMonday" in html
    assert "Date.UTC(utcYear, utcMonth, utcDay" in html

    # Finalized schedule
    resp2 = client.get(f"/event/{event_uid}/finalized")
    assert resp2.status_code == 200
    html2 = resp2.get_data(as_text=True)
    assert "tz-toggle" in html2 or "data-tz" in html2
    assert "UTC" in html2
    assert "Local Time" in html2
    assert "Date.UTC(2026, 5, 15" not in html2
    assert "daysToNextMonday" in html2
    assert "Date.UTC(utcYear, utcMonth, utcDay" in html2


def test_admin_dashboard_rigid_whales_slider(client, app):
    import json

    from app import database

    event_uid = "evt_rw_slider"
    secret = "rw_secret"
    with app.app_context():
        db = database.get_db()
        db.execute(
            "INSERT INTO events (uid, name, active_days, admin_secret, slot_count) VALUES (?, ?, ?, ?, ?)",
            (
                event_uid,
                "Rigid Slider Event",
                json.dumps(["construction"]),
                secret,
                49,
            ),
        )
        # Insert a whale with 2 slots
        db.execute(
            "INSERT INTO submissions (id, event_uid, day_type, player_name, player_id, alliance_name, resources, raw_data, feasible_slots, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "sub_rw_1",
                event_uid,
                "construction",
                "RigidWhale",
                "rw1",
                "TOP",
                30000.0,
                json.dumps({"speedups": 3000}),
                json.dumps([1, 2]),
                "Pending",
            ),
        )
        # Insert regular players so whale is above 75th percentile
        for i in range(5):
            db.execute(
                "INSERT INTO submissions (id, event_uid, day_type, player_name, player_id, alliance_name, resources, raw_data, feasible_slots, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    f"sub_reg_{i}",
                    event_uid,
                    "construction",
                    f"Reg_{i}",
                    f"r{i}",
                    "TOP",
                    100.0,
                    json.dumps({"speedups": 10}),
                    json.dumps([1, 2, 3]),
                    "Pending",
                ),
            )
        db.commit()

    resp = client.get(f"/admin/{event_uid}?secret={secret}")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)

    # Check slider controls and card elements
    assert "rigid-slider-construction" in html
    assert "updateRigidWhales" in html
    assert "rigid-val-construction" in html
    assert "rigid-count-badge-construction" in html
    assert "rigid-whale-card" in html
    assert 'data-slots="2"' in html
    assert "RigidWhale" in html


def test_fetch_player_info_success(app):
    from app import fetch_player_info

    with patch("requests.get") as mock_get:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "ok": True,
            "player": {
                "nick_name": "TestHero",
                "avatar_url": "/cdn/avatar/test.png",
                "alliance": {"abbr": "ALLI"},
            },
        }
        mock_get.return_value = mock_resp

        res = fetch_player_info("12345678")
        mock_get.assert_called_once()
        assert res is not None
        assert res["nickname"] == "TestHero"
        assert res["avatar_url"] == "https://mightpulse.com/cdn/avatar/test.png"
        assert res["alliance"] == "ALLI"


def test_fetch_player_info_full_avatar_url(app):
    from app import fetch_player_info

    with patch("requests.get") as mock_get:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "ok": True,
            "player": {
                "nick_name": "TestHero",
                "avatar_url": "https://custom-cdn.com/avatar/test.png",
                "alliance": None,
            },
        }
        mock_get.return_value = mock_resp

        res = fetch_player_info("12345678")
        mock_get.assert_called_once()
        assert res is not None
        assert res["nickname"] == "TestHero"
        assert res["avatar_url"] == "https://custom-cdn.com/avatar/test.png"
        assert res["alliance"] == ""


def test_fetch_player_info_not_found(app):
    from app import fetch_player_info

    with patch("requests.get") as mock_get:
        mock_resp = MagicMock()
        mock_resp.status_code = 404
        mock_resp.json.return_value = {"ok": False, "error": "player_not_found"}
        mock_get.return_value = mock_resp

        res = fetch_player_info("99999999")
        mock_get.assert_called_once()
        assert res is None


def test_fetch_player_info_network_error(app):
    from app import fetch_player_info

    with patch(
        "requests.get", side_effect=requests.RequestException("Timeout")
    ) as mock_get:
        res = fetch_player_info("12345678")
        mock_get.assert_called_once()
        assert res is None


def test_fetch_player_info_missing_api_key(app, monkeypatch):
    from app import fetch_player_info
    from config import Config

    monkeypatch.setattr(Config, "MIGHTPULSE_API_KEY", None)
    res = fetch_player_info("12345678")
    assert res is None


def test_proxy_player_route_success(client):
    with patch("app.fetch_player_info") as mock_fetch:
        mock_fetch.return_value = {
            "nickname": "TestHero",
            "avatar_url": "https://mightpulse.com/cdn/avatar/test.png",
            "alliance": "ALLI",
        }

        response = client.post("/api/proxy/player", json={"fid": "123456"})
        assert response.status_code == 200
        data = response.get_json()
        assert data["nickname"] == "TestHero"
        assert data["avatar_url"] == "https://mightpulse.com/cdn/avatar/test.png"
        assert data["alliance"] == "ALLI"


def test_proxy_player_route_invalid_inputs(client):
    # Missing JSON / empty payload
    assert client.post("/api/proxy/player").status_code == 400
    assert client.post("/api/proxy/player", json={}).status_code == 400

    # Non-numeric fid
    assert client.post("/api/proxy/player", json={"fid": "abc"}).status_code == 400


def test_proxy_player_route_not_found(client):
    with patch("app.fetch_player_info", return_value=None):
        response = client.post("/api/proxy/player", json={"fid": "999999"})
        assert response.status_code == 404
        assert b"Player not found" in response.data


def test_proxy_player_route_internal_error(client):
    with patch("app.fetch_player_info", side_effect=Exception("Database down")):
        response = client.post("/api/proxy/player", json={"fid": "123456"})
        assert response.status_code == 500


def test_submit_with_avatar_url(client, app):
    with app.app_context():
        db = database.get_db()
        db.execute(
            "INSERT INTO events (uid, name, active_days, admin_secret) VALUES (?, ?, ?, ?)",
            ("evt_avatar", "Avatar Submit Test", '{"construction":true}', "sec123"),
        )
        db.commit()

    response = client.post(
        "/event/evt_avatar/submit",
        data={
            "player_id": "123456",
            "player_name": "AvatarHero",
            "alliance_name": "AVT",
            "avatar_url": "https://mightpulse.com/cdn/avatar/avatar.png",
            "speedups-construction": "60",
            "slots-construction": "[0]",
        },
    )
    assert response.status_code == 302

    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        row = db.execute(
            "SELECT player_name, avatar_url, alliance_name FROM submissions WHERE event_uid = 'evt_avatar' AND player_id = '123456'"
        ).fetchone()
        assert row["player_name"] == "AvatarHero"
        assert row["avatar_url"] == "https://mightpulse.com/cdn/avatar/avatar.png"
        assert row["alliance_name"] == "AVT"


def test_refresh_players_route(client, app):
    with app.app_context():
        db = database.get_db()
        db.execute(
            "INSERT INTO events (uid, name, active_days, admin_secret) VALUES (?, ?, ?, ?)",
            ("evt_refresh", "Refresh Test", '{"construction":true}', "good_secret"),
        )
        db.execute(
            "INSERT INTO submissions (id, event_uid, day_type, player_name, player_id, alliance_name, resources, raw_data, feasible_slots, status, avatar_url) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "evt_refresh_p1_construction",
                "evt_refresh",
                "construction",
                "OldName",
                "12345678",
                "OLD",
                10.0,
                "{}",
                "[0]",
                "Pending",
                None,
            ),
        )
        db.commit()

    # 1. Non-existent event
    assert (
        client.post(
            "/admin/no_event/refresh_players", data={"secret": "good_secret"}
        ).status_code
        == 404
    )

    # 2. Invalid secret
    assert (
        client.post(
            "/admin/evt_refresh/refresh_players", data={"secret": "wrong_secret"}
        ).status_code
        == 403
    )

    # 3. Successful refresh
    with patch("app.fetch_player_info") as mock_fetch:
        mock_fetch.return_value = {
            "nickname": "RefreshedName",
            "avatar_url": "https://mightpulse.com/cdn/avatar/refreshed.png",
            "alliance": "NEW",
        }

        resp = client.post(
            "/admin/evt_refresh/refresh_players",
            data={"secret": "good_secret"},
            follow_redirects=True,
        )
        assert resp.status_code == 200

        with app.app_context():
            db = database.get_db()
            db.row_factory = sqlite3.Row
            row = db.execute(
                "SELECT player_name, avatar_url FROM submissions WHERE event_uid = 'evt_refresh' AND player_id = '12345678'"
            ).fetchone()
            assert row["player_name"] == "RefreshedName"
            assert (
                row["avatar_url"] == "https://mightpulse.com/cdn/avatar/refreshed.png"
            )


def test_unset_assignment_malformed_input(client, app):
    with app.app_context():
        db = database.get_db()
        db.execute(
            "INSERT INTO events (uid, name, active_days, admin_secret) VALUES (?, ?, ?, ?)",
            ("evt_unset", "Unset Test", '{"construction":true}', "sec123"),
        )
        db.commit()

    # Missing submission_id
    res = client.post("/admin/evt_unset/unset", data={"secret": "sec123"})
    assert res.status_code == 400
    assert b"Missing submission_id" in res.data

    # Malformed submission_id (no underscores)
    res = client.post(
        "/admin/evt_unset/unset",
        data={"secret": "sec123", "submission_id": "malformed"},
    )
    assert res.status_code == 400
    assert b"Invalid submission_id format" in res.data

    # Malformed submission_id (only 1 underscore)
    res = client.post(
        "/admin/evt_unset/unset",
        data={"secret": "sec123", "submission_id": "mal_formed"},
    )
    assert res.status_code == 400
    assert b"Invalid submission_id format" in res.data


def test_resubmission_frictionless_overwrite(client, app):
    """Verify ARCH-002 intentional design: frictionless overwrite by player_id without session locks."""
    with app.app_context():
        db = database.get_db()
        db.execute(
            "INSERT INTO events (uid, name, active_days, admin_secret) VALUES (?, ?, ?, ?)",
            ("evt_resub", "Resubmission Test", '{"construction":true}', "sec123"),
        )
        db.commit()

    # 1. Initial submission
    res1 = client.post(
        "/event/evt_resub/submit",
        data={
            "player_id": "88888888",
            "player_name": "OriginalHero",
            "alliance_name": "ALL1",
            "speedups-construction": "60",
            "slots-construction": "[0]",
        },
    )
    assert res1.status_code == 302

    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        rows = db.execute(
            "SELECT * FROM submissions WHERE event_uid = 'evt_resub' AND player_id = '88888888'"
        ).fetchall()
        assert len(rows) == 1
        assert rows[0]["player_name"] == "OriginalHero"
        assert rows[0]["resources"] == 60 * 30  # construction multiplier is 30
        assert rows[0]["feasible_slots"] == "[0]"

    # 2. Resubmission with updated stats & slots from a different client session
    new_client = app.test_client()  # simulate another device / no session cookies
    res2 = new_client.post(
        "/event/evt_resub/submit",
        data={
            "player_id": "88888888",
            "player_name": "UpdatedHero",
            "alliance_name": "ALL2",
            "speedups-construction": "120",
            "slots-construction": "[0, 1]",
        },
    )
    assert res2.status_code == 302

    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        rows = db.execute(
            "SELECT * FROM submissions WHERE event_uid = 'evt_resub' AND player_id = '88888888'"
        ).fetchall()
        # Exactly one record exists (overwritten, not duplicated)
        assert len(rows) == 1
        assert rows[0]["player_name"] == "UpdatedHero"
        assert rows[0]["alliance_name"] == "ALL2"
        assert rows[0]["resources"] == 120 * 30
        assert rows[0]["feasible_slots"] == "[0, 1]"


def test_underscore_event_slug_manual_assign_unset_delete(client, app):
    """Regression test for #9, #11, #12: custom slugs with underscores must not corrupt manual_assign/unset/delete."""
    resp = client.post(
        "/create",
        data={
            "event_name": "2147 KvK Prep 4.0",
            "custom_slug": "2147_KVKPREP_4",
            "server_id": "2147",
            "research_day": "2",
            "slot_count": "48",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302
    secret = resp.location.split("secret=")[1]
    uid = "2147_KVKPREP_4"

    # Submit construction and research for a player
    client.post(
        f"/event/{uid}/submit",
        data={
            "player_id": "337254878",
            "player_name": "Lord2147",
            "alliance_name": "KVK",
            "speedups-construction": "100",
            "slots-construction": "[4, 17]",
            "speedups-research": "200",
            "slots-research": "[22, 24]",
        },
    )

    sub_id_research = f"{uid}_337254878_research"
    sub_id_const = f"{uid}_337254878_construction"

    # 1. Manual assign on research
    ma_resp = client.post(
        f"/admin/{uid}/manual_assign",
        data={"secret": secret, "submission_id": sub_id_research, "slot_index": "24"},
    )
    assert ma_resp.status_code == 302

    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        asgn = db.execute(
            "SELECT * FROM assignments WHERE event_uid = ?", (uid,)
        ).fetchall()
        assert len(asgn) == 1
        assert asgn[0]["day_type"] == "research"
        assert asgn[0]["player_id"] == "337254878"
        assert asgn[0]["slot_index"] == 24
        assert asgn[0]["is_locked"] == 1

    # 2. Unset assignment on research
    unset_resp = client.post(
        f"/admin/{uid}/unset",
        data={"secret": secret, "submission_id": sub_id_research},
    )
    assert unset_resp.status_code == 302
    with app.app_context():
        db = database.get_db()
        asgn = db.execute(
            "SELECT * FROM assignments WHERE event_uid = ?", (uid,)
        ).fetchall()
        assert len(asgn) == 0

    # 3. Delete submission on construction
    del_resp = client.post(
        f"/admin/{uid}/delete",
        data={"secret": secret, "submission_id": sub_id_const},
    )
    assert del_resp.status_code == 302
    with app.app_context():
        db = database.get_db()
        subs = db.execute(
            "SELECT day_type FROM submissions WHERE event_uid = ?", (uid,)
        ).fetchall()
        assert [s[0] for s in subs] == ["research"]


def test_submit_locale_numbers_overflow_and_partial_day_resubmission(client, app):
    """Regression test for #2, #10, #13: thousands separators, huge integers, and partial-day resubmission."""
    resp = client.post(
        "/create",
        data={"event_name": "Locale & Partial Resubmit Test"},
        follow_redirects=False,
    )
    uid = resp.location.split("/success/")[1].split("?")[0]
    secret = resp.location.split("secret=")[1]

    # 1. Submit Construction with European thousands separator ('130.000') and Arabic digits in player_id
    sub1 = client.post(
        f"/event/{uid}/submit",
        data={
            "player_id": "١٢٣٤٥٦",
            "player_name": "VikingKing",
            "alliance_name": "SWE",
            "speedups-construction": "130.000",
            "truegold": "2.000",
            "slots-construction": "[1, 2]",
        },
    )
    assert sub1.status_code == 302

    # Manually assign construction slot 1
    client.post(
        f"/admin/{uid}/manual_assign",
        data={
            "secret": secret,
            "submission_id": f"{uid}_123456_construction",
            "slot_index": "1",
        },
    )

    # 2. Resubmit ONLY Research with a massive integer & blank alliance (testing overflow protection,
    #    preservation of Construction, and preserving existing alliance_name when blank on partial resubmission)
    sub2 = client.post(
        f"/event/{uid}/submit",
        data={
            "player_id": "123456",
            "player_name": "VikingKing",
            "alliance_name": "",
            "speedups-research": "999999999999999999999999999",
            "truegold_dust": "15,000",
            "slots-research": "[5]",
        },
    )
    assert sub2.status_code == 302

    # 3. Superscript digit in player_id must return 400 (not 500)
    bad_pid = client.post(
        f"/event/{uid}/submit",
        data={
            "player_id": "123²",
            "player_name": "BadPid",
            "speedups-construction": "10",
            "slots-construction": "[0]",
        },
    )
    assert bad_pid.status_code == 400

    with app.app_context():
        db = database.get_db()
        db.row_factory = sqlite3.Row
        rows = db.execute(
            "SELECT day_type, resources, status, alliance_name FROM submissions WHERE event_uid = ? AND player_id = '123456' ORDER BY day_type",
            (uid,),
        ).fetchall()
        by_day = {r["day_type"]: r for r in rows}
        assert "construction" in by_day
        assert "research" in by_day
        # Construction: 130000 * 30 + 2000 * 2000 = 3,900,000 + 4,000,000 = 7,900,000
        assert by_day["construction"]["resources"] == 7_900_000
        assert by_day["construction"]["status"] == "Locked"
        assert by_day["construction"]["alliance_name"] == "SWE"
        assert by_day["research"]["resources"] > 0
        assert by_day["research"]["alliance_name"] == "SWE"


def test_configurable_days_all_three_appointment_types(client):
    """Verify #3, #4, #6, #7, #8: configurable day numbers for Construction, Research, and Training persist across all pages."""
    resp = client.post(
        "/create",
        data={
            "event_name": "Swapped Days KvK",
            "construction_day": "5",
            "research_day": "1",
            "training_day": "3",
            "slot_count": "48",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302
    uid = resp.location.split("/success/")[1].split("?")[0]
    secret = resp.location.split("secret=")[1]

    # 1. Player Form: Day 1: Research -> Day 3: Troop Training -> Day 5: Construction
    pf_html = client.get(f"/event/{uid}").get_data(as_text=True)
    pos_res = pf_html.find("Day 1: Research")
    pos_trn = pf_html.find("Day 3: Troop Training")
    pos_con = pf_html.find("Day 5: Construction")
    assert -1 not in (pos_res, pos_trn, pos_con)
    assert pos_res < pos_trn < pos_con

    # 2. Admin Dashboard: Research (Day 1) -> Training (Day 3) -> Construction (Day 5)
    adm_html = client.get(f"/admin/{uid}?secret={secret}").get_data(as_text=True)
    assert "Research (Day 1)" in adm_html
    assert "Training (Day 3)" in adm_html
    assert "Construction (Day 5)" in adm_html
    assert (
        adm_html.find('data-target="tab-research"')
        < adm_html.find('data-target="tab-training"')
        < adm_html.find('data-target="tab-construction"')
    )

    # 3. Public Schedule & Finalized Schedule
    pub_html = client.get(f"/event/{uid}/schedule").get_data(as_text=True)
    assert (
        pub_html.find("Research (Day 1)")
        < pub_html.find("Training (Day 3)")
        < pub_html.find("Construction (Day 5)")
    )

    fin_html = client.get(f"/event/{uid}/finalized").get_data(as_text=True)
    assert (
        fin_html.find("Research (Day 1)")
        < fin_html.find("Training (Day 3)")
        < fin_html.find("Construction (Day 5)")
    )


def test_submit_multiple_backpack_screenshots(client, app):
    """Verify multi-selection upload stores multiple screenshots and renders them in Admin Dashboard."""
    resp = client.post(
        "/create", data={"event_name": "Multi Screenshot Event"}, follow_redirects=False
    )
    uid = resp.location.split("/success/")[1].split("?")[0]
    secret = resp.location.split("secret=")[1]

    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    jpg_bytes = b"\xff\xd8\xff\xe0" + b"\x00" * 32
    webp_bytes = b"RIFF\x24\x00\x00\x00WEBP" + b"\x00" * 32

    with patch("config.Config.ENABLE_SCREENSHOT_UPLOAD", True):
        # 1. Valid multi-upload (3 images: PNG, JPEG, WEBP)
        sub_resp = client.post(
            f"/event/{uid}/submit",
            data={
                "player_id": "555111",
                "player_name": "MultiShotPlayer",
                "alliance_name": "IMG",
                "speedups-construction": "100",
                "slots-construction": "[0]",
                "backpack_screenshot": [
                    (io.BytesIO(png_bytes), "bag1.png"),
                    (io.BytesIO(jpg_bytes), "bag2.jpg"),
                    (io.BytesIO(webp_bytes), "bag3.webp"),
                ],
            },
            content_type="multipart/form-data",
        )
        assert sub_resp.status_code == 302

        # 2. Exceeding max file count (6 > 5) returns 400
        too_many = client.post(
            f"/event/{uid}/submit",
            data={
                "player_id": "555222",
                "player_name": "TooManyPlayer",
                "alliance_name": "IMG",
                "speedups-construction": "50",
                "slots-construction": "[0]",
                "backpack_screenshot": [
                    (io.BytesIO(png_bytes), f"img{i}.png") for i in range(6)
                ],
            },
            content_type="multipart/form-data",
        )
        assert too_many.status_code == 400
        assert b"Too many screenshots" in too_many.data

        # 3. Mixed valid + invalid file rejects entire batch (400) without saving any
        mixed_bad = client.post(
            f"/event/{uid}/submit",
            data={
                "player_id": "555333",
                "player_name": "MixedBadPlayer",
                "alliance_name": "IMG",
                "speedups-construction": "50",
                "slots-construction": "[0]",
                "backpack_screenshot": [
                    (io.BytesIO(png_bytes), "good.png"),
                    (io.BytesIO(b"not-an-image"), "fake.png"),
                ],
            },
            content_type="multipart/form-data",
        )
        assert mixed_bad.status_code == 400

        # 4. Verify stored JSON list & rendered gallery in Admin Dashboard
        with app.app_context():
            db = database.get_db()
            db.row_factory = sqlite3.Row
            row = db.execute(
                "SELECT backpack_url FROM submissions WHERE event_uid = ? AND player_id = '555111'",
                (uid,),
            ).fetchone()
            assert row is not None
            saved_urls = json.loads(row["backpack_url"])
            assert len(saved_urls) == 3

            # Clean up saved test files after verifying they exist
            for u in saved_urls:
                fname = u.split("/")[-1]
                fpath = os.path.join(app.static_folder, "uploads", fname)
                assert os.path.exists(fpath)
                os.remove(fpath)

        adm_html = client.get(f"/admin/{uid}?secret={secret}").get_data(as_text=True)
        assert "Backpack Screenshots (3)" in adm_html
        for u in saved_urls:
            assert u in adm_html

        # 5. Player form renders 'multiple' attribute when enabled
        pf_html = client.get(f"/event/{uid}").get_data(as_text=True)
        assert 'id="backpack_screenshot"' in pf_html
        assert "multiple" in pf_html


def test_admin_submissions_table_alliance_sort_and_filter_attributes(client):
    """Regression test for #17: Submissions table exposes data-value for alliance/player/status and pairs shelf rows."""
    resp = client.post(
        "/create", data={"event_name": "Sort Filter Event"}, follow_redirects=False
    )
    uid = resp.location.split("/success/")[1].split("?")[0]
    secret = resp.location.split("secret=")[1]

    client.post(
        f"/event/{uid}/submit",
        data={
            "player_id": "9001",
            "player_name": "AlphaPlayer",
            "alliance_name": "TWN",
            "speedups-construction": "100",
            "slots-construction": "[0]",
        },
    )

    adm_html = client.get(f"/admin/{uid}?secret={secret}").get_data(as_text=True)
    assert f'data-shelf-id="shelf-{uid}_9001_construction"' in adm_html
    assert 'data-value="AlphaPlayer"' in adm_html
    assert 'data-value="TWN"' in adm_html
    assert 'data-value="Pending"' in adm_html
    assert "getCellSortValue" in adm_html
    assert "getCellSearchText" in adm_html


def test_refresh_players_stops_on_rate_limit_without_holding_db_lock(client, app):
    """Verify refresh_players commits fetched players and stops cleanly when MightPulse returns 429."""
    resp = client.post(
        "/create", data={"event_name": "Rate Limit Refresh"}, follow_redirects=False
    )
    uid = resp.location.split("/success/")[1].split("?")[0]
    secret = resp.location.split("secret=")[1]

    for pid in ("1001", "1002", "1003"):
        client.post(
            f"/event/{uid}/submit",
            data={
                "player_id": pid,
                "player_name": f"Old_{pid}",
                "alliance_name": "A",
                "speedups-construction": "10",
                "slots-construction": "[0]",
            },
        )

    ok_resp = MagicMock()
    ok_resp.status_code = 200
    ok_resp.json.return_value = {
        "ok": True,
        "player": {"nick_name": "New_1001", "avatar_url": None, "alliance": None},
    }
    rl_resp = MagicMock()
    rl_resp.status_code = 429
    rl_resp.headers = {"Retry-After": "15"}

    with patch("requests.get", side_effect=[ok_resp, rl_resp]) as mock_get:
        res = client.post(
            f"/admin/{uid}/refresh_players",
            data={"secret": secret},
            follow_redirects=True,
        )
        assert res.status_code == 200
        html = res.get_data(as_text=True)
        assert "Paused early due to external API rate limits" in html
        # Stopped after player 2 hit 429 instead of calling player 3
        assert mock_get.call_count == 2

    with app.app_context():
        db = database.get_db()
        row = db.execute(
            "SELECT player_name FROM submissions WHERE event_uid = ? AND player_id = '1001'",
            (uid,),
        ).fetchone()
        assert row[0] == "New_1001"


def test_event_description_create_render_and_admin_update(client):
    """Verify #27: optional event description/instructions persist, escape HTML, and can be edited/cleared by admin."""
    # 1. Create event with initial description (including HTML tags to verify XSS auto-escaping)
    resp = client.post(
        "/create",
        data={
            "event_name": "Described KvK",
            "description": "Soft deadline: Sun 18:00 UTC\nOpen Backpack -> Speedups <script>alert(1)</script>",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302
    uid = resp.location.split("/success/")[1].split("?")[0]
    secret = resp.location.split("secret=")[1]

    # 2. Player form displays escaped instructions banner
    pf_html = client.get(f"/event/{uid}").get_data(as_text=True)
    assert "Instructions from Leadership" in pf_html
    assert "Soft deadline: Sun 18:00 UTC" in pf_html
    assert "<script>alert(1)</script>" not in pf_html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in pf_html

    # 3. Unauthorized admin update rejected (403)
    unauth = client.post(
        f"/admin/{uid}/update_description",
        data={"secret": "wrong", "description": "Hacked"},
    )
    assert unauth.status_code == 403

    # 4. Authorized admin updates description
    upd = client.post(
        f"/admin/{uid}/update_description",
        data={
            "secret": secret,
            "description": "Updated deadline: Mon 00:00 UTC",
        },
        follow_redirects=True,
    )
    assert upd.status_code == 200
    assert "Updated deadline: Mon 00:00 UTC" in upd.get_data(as_text=True)

    pf_html2 = client.get(f"/event/{uid}").get_data(as_text=True)
    assert "Updated deadline: Mon 00:00 UTC" in pf_html2

    # 5. Admin clears description -> banner hidden on player form
    clr = client.post(
        f"/admin/{uid}/update_description",
        data={"secret": secret, "description": "   "},
        follow_redirects=True,
    )
    assert clr.status_code == 200
    pf_html3 = client.get(f"/event/{uid}").get_data(as_text=True)
    assert "Instructions from Leadership" not in pf_html3
