"""Unit tests for app/services.py."""

from unittest.mock import MagicMock, patch

from app import database, services


def test_event_crud_services(app):
    with app.app_context():
        db = database.get_db()
        db.execute(
            "INSERT INTO events (uid, name, admin_secret, active_days) VALUES (?, ?, ?, ?)",
            ("svc_test_uid", "Service Test", "secret123", '{"construction":true}'),
        )
        db.commit()

        # get_event_by_uid
        event = services.get_event_by_uid(db, "svc_test_uid")
        assert event is not None
        assert event["name"] == "Service Test"

        # Non-existent
        assert services.get_event_by_uid(db, "nonexistent") is None


def test_submission_and_assignment_services(app):
    with app.app_context():
        db = database.get_db()
        event_uid = "svc_sub_test"
        db.execute(
            "INSERT INTO events (uid, name, admin_secret, active_days) VALUES (?, ?, ?, ?)",
            (event_uid, "Sub Test", "sec", '{"construction":true}'),
        )
        db.commit()

        # create_or_replace_submission
        sub_id = services.create_or_replace_submission(
            db=db,
            event_uid=event_uid,
            day_type="construction",
            player_id="101",
            player_name="Player101",
            alliance_name="ALLI",
            score=5000,
            raw_data={"speedups": 100},
            feasible_slots_json="[0, 1]",
        )
        assert sub_id == f"{event_uid}_101_construction"
        db.commit()

        # get_submissions_for_event
        subs = services.get_submissions_for_event(db, event_uid)
        assert len(subs) == 1
        assert subs[0]["player_name"] == "Player101"

        subs_day = services.get_submissions_for_event(
            db, event_uid, day_type="construction"
        )
        assert len(subs_day) == 1
        assert (
            len(services.get_submissions_for_event(db, event_uid, day_type="training"))
            == 0
        )

        # Add an assignment
        db.execute(
            "INSERT INTO assignments (event_uid, day_type, slot_index, player_id, is_locked) VALUES (?, ?, ?, ?, ?)",
            (event_uid, "construction", 0, "101", 0),
        )
        db.commit()

        asses = services.get_assignments_for_event(db, event_uid)
        assert len(asses) == 1
        assert asses[0]["player_id"] == "101"

        # delete_player_submissions_and_assignments
        services.delete_player_submissions_and_assignments(db, event_uid, "101")
        db.commit()

        assert len(services.get_submissions_for_event(db, event_uid)) == 0
        assert len(services.get_assignments_for_event(db, event_uid)) == 0


def test_submit_route_event_not_found(client):
    resp = client.post(
        "/event/nonexistent_uid_123/submit",
        data={
            "player_id": "12345",
            "player_name": "Ghost",
            "speedups-construction": "50",
            "slots-construction": "[0]",
        },
    )
    assert resp.status_code == 404


def test_fetch_player_info_caching_and_rate_limit():
    services.clear_player_cache()

    # 1. Successful lookup is cached so second call does not hit requests.get again
    with patch("requests.get") as mock_get:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "ok": True,
            "player": {
                "nick_name": "CachedHero",
                "avatar_url": "https://example.com/a.png",
                "alliance": {"abbr": "KVK"},
            },
        }
        mock_get.return_value = mock_resp

        first = services.fetch_player_info("12877001")
        second = services.fetch_player_info("12877001")
        assert first == second
        assert first["nickname"] == "CachedHero"
        assert mock_get.call_count == 1

    # 2. 429 Too Many Requests activates cooldown and prevents immediate repeat HTTP calls
    services.clear_player_cache()
    with patch("requests.get") as mock_get:
        mock_429 = MagicMock()
        mock_429.status_code = 429
        mock_429.headers = {"Retry-After": "15"}
        mock_429.json.return_value = {"ok": False, "error": "rate_limited"}
        mock_get.return_value = mock_429

        assert services.fetch_player_info("11111") is None
        assert services.is_player_api_rate_limited() is True
        # Subsequent lookup for another player skips HTTP call while in cooldown
        assert services.fetch_player_info("22222") is None
        assert mock_get.call_count == 1
