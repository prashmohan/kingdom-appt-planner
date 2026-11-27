"""Unit tests for app/utils.py."""

import pytest

from app.utils import (
    MAX_RESOURCE_VALUE,
    format_minutes,
    parse_backpack_urls,
    parse_json_dict,
    parse_json_list,
    parse_resource_int,
    serialize_backpack_urls,
    validate_safe_url,
)


def test_parse_json_list():
    assert parse_json_list(None) == []
    assert parse_json_list("") == []
    assert parse_json_list("not-json") == []
    assert parse_json_list('{"a": 1}') == []
    assert parse_json_list("[1, 2, 3]") == [1, 2, 3]
    assert parse_json_list([4, 5]) == [4, 5]
    assert parse_json_list("invalid", default=[99]) == [99]


def test_parse_json_dict():
    assert parse_json_dict(None) == {}
    assert parse_json_dict("") == {}
    assert parse_json_dict("not-json") == {}
    assert parse_json_dict("[1, 2]") == {}
    assert parse_json_dict('{"speedups": 100}') == {"speedups": 100}
    assert parse_json_dict({"speedups": 50}) == {"speedups": 50}
    assert parse_json_dict("invalid", default={"fallback": True}) == {"fallback": True}


def test_validate_safe_url():
    assert validate_safe_url(None) is None
    assert validate_safe_url("") is None
    assert validate_safe_url("   ") is None
    assert validate_safe_url("javascript:alert(1)") is None
    assert validate_safe_url("data:text/html;base64,...") is None
    assert (
        validate_safe_url("https://example.com/avatar.png")
        == "https://example.com/avatar.png"
    )
    assert (
        validate_safe_url("http://example.com/avatar.png")
        == "http://example.com/avatar.png"
    )
    assert (
        validate_safe_url("/static/default_avatar.png") == "/static/default_avatar.png"
    )


def test_format_minutes_in_utils():
    assert format_minutes(0) == "0m"
    assert format_minutes(30) == "30m"
    assert format_minutes(60) == "1h"
    assert format_minutes(90) == "1h 30m"
    assert format_minutes(1440) == "1d"
    assert format_minutes(1441) == "1d 1m"
    assert format_minutes(1500) == "1d 1h"


def test_parse_resource_int_edge_cases():
    assert parse_resource_int(None) == 0
    assert parse_resource_int("") == 0
    assert parse_resource_int("   ") == 0
    assert parse_resource_int(True) == 0
    assert parse_resource_int(-50) == 0
    assert parse_resource_int("130.000") == 130000
    assert parse_resource_int("20.000") == 20000
    assert parse_resource_int("1,234,567") == 1234567
    assert parse_resource_int("130\u00a0000") == 130000
    assert parse_resource_int("12.5") == 12
    assert parse_resource_int("12,5") == 12
    assert parse_resource_int("١٢٣٤") == 1234
    assert parse_resource_int("১২৩৪") == 1234
    assert parse_resource_int("999999999999999999999999") == MAX_RESOURCE_VALUE
    assert parse_resource_int(float("inf")) == 0
    assert parse_resource_int(float("nan")) == 0
    assert parse_resource_int("123²") == 0
    assert parse_resource_int("not-a-number") == 0

    with pytest.raises(ValueError):
        parse_resource_int("not-a-number", strict=True)
    with pytest.raises(ValueError):
        parse_resource_int(float("nan"), strict=True)
    with pytest.raises(ValueError):
        parse_resource_int("123²", strict=True)


def test_backpack_url_helpers():
    assert parse_backpack_urls(None) == []
    assert parse_backpack_urls("") == []
    assert parse_backpack_urls("javascript:alert(1)") == []
    assert parse_backpack_urls("/static/uploads/a.png") == ["/static/uploads/a.png"]
    assert parse_backpack_urls(
        '["/static/uploads/a.png", "javascript:bad", "/static/uploads/b.jpg"]'
    ) == ["/static/uploads/a.png", "/static/uploads/b.jpg"]

    assert serialize_backpack_urls([]) is None
    assert serialize_backpack_urls(["/static/uploads/a.png"]) == "/static/uploads/a.png"
    assert (
        serialize_backpack_urls(["/static/uploads/a.png", "/static/uploads/b.png"])
        == '["/static/uploads/a.png", "/static/uploads/b.png"]'
    )
