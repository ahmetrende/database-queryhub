"""display_time: stored UTC shown in the display timezone, with its label."""

from datetime import datetime, timezone

import pytest

from queryhub import display_time


@pytest.fixture
def zone(monkeypatch):
    def set_zone(name):
        monkeypatch.setattr(display_time.cfg, "get_setting",
                            lambda key, default=None: name if key == "web_display_timezone" else default)
    return set_zone


AT = datetime(2026, 12, 6, 16, 56, tzinfo=timezone.utc)


def test_istanbul_shows_tr(zone):
    zone("Europe/Istanbul")
    assert display_time.stamp(AT) == "2026-12-06 19:56 TR"


def test_default_is_utc(zone):
    zone(None)
    assert display_time.stamp(AT) == "2026-12-06 16:56 UTC"


def test_an_unknown_zone_falls_back_to_utc(zone):
    zone("Mars/Olympus")
    assert display_time.stamp(AT) == "2026-12-06 16:56 UTC"


def test_a_zone_with_letters_keeps_them(zone):
    zone("Europe/Berlin")
    assert display_time.stamp(AT) == "2026-12-06 17:56 CET"


def test_half_hour_offsets(zone):
    zone("Asia/Tehran")
    assert display_time.stamp(AT) == "2026-12-06 20:26 UTC+3:30"


def test_naive_and_iso_input_read_as_utc(zone):
    zone("Europe/Istanbul")
    assert display_time.stamp(AT.replace(tzinfo=None)) == "2026-12-06 19:56 TR"
    assert display_time.stamp("2026-12-06T16:56:00+00:00") == "2026-12-06 19:56 TR"
    assert display_time.stamp("2026-12-06T16:56:00Z") == "2026-12-06 19:56 TR"


def test_no_value_is_empty(zone):
    zone("Europe/Istanbul")
    assert display_time.stamp(None) == ""
    assert display_time.stamp("") == ""


def test_a_custom_format(zone):
    zone("Europe/Istanbul")
    assert display_time.stamp(AT, "%d %b %Y %H:%M") == "06 Dec 2026 19:56 TR"


def test_the_approval_line_uses_the_display_zone(zone):
    from queryhub import executor
    zone("Europe/Istanbul")
    assert executor._fmt_approve_ts({"decided_at": AT}) == " @ `2026-12-06 19:56 TR`"
