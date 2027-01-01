import pytest

from app import database

URL = "/event/test_event_123/submit"
SLOTS = "slots-construction"
FORM = {"player_id": "123", "player_name": "Hero", "speedups-construction": "60"}


def stored(app):
    with app.app_context():
        db = database.get_db()
        return db.execute("SELECT feasible_slots FROM submissions").fetchall()


@pytest.mark.parametrize(
    ("field", "value"),
    [(SLOTS, s) for s in ("x", "{}", "[1.0]", "[true]", "[49]", "[-1]", "[1,1]")]
    + [("player_id", "1" * 20), ("player_name", "N" * 65), ("alliance_name", "A" * 65)]
    + [("avatar_url", "a" * 2049), ("player_name", "Bad\nName")],
)
def test_invalid_input_is_rejected(client, app, test_event, field, value):
    data = {**FORM, SLOTS: "[1]", field: value}
    assert client.post(URL, data=data).status_code == 400
    assert stored(app) == []


def test_valid_submit_is_stored(client, app, test_event):
    assert client.post(URL, data={**FORM, SLOTS: "[3,1]"}).status_code == 302
    assert stored(app) == [("[3, 1]",)]
