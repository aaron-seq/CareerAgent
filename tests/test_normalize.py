"""The identity key keeps the region a remote role is limited to."""

from __future__ import annotations

import pytest

from core.normalize import compute_dedup_key, normalize_location


@pytest.mark.parametrize(
    "location",
    [
        "Remote",
        "remote",
        "Fully Remote",
        "100% remote",
        "Anywhere",
        "Remote - Anywhere",
        "Work from home",
        "Work from anywhere",
        "Worldwide",
    ],
)
def test_unqualified_remote_is_one_place(location):
    assert normalize_location(location) == "remote"


@pytest.mark.parametrize(
    ("location", "expected"),
    [
        ("Remote - US", "remote us"),
        ("US Remote", "remote us"),
        ("Remote (United States)", "remote us"),
        ("Remote in the USA", "remote us"),
        ("Work from home, U.S.", "remote us"),
        ("Remote - UK", "remote uk"),
        ("United Kingdom (Remote)", "remote uk"),
        ("Remote, EMEA", "remote emea"),
        ("Berlin or Remote", "remote berlin or"),
    ],
)
def test_remote_keeps_its_region(location, expected):
    assert normalize_location(location) == expected


@pytest.mark.parametrize(
    ("location", "expected"),
    [
        (None, ""),
        ("", ""),
        ("Berlin", "berlin"),
        ("London, UK", "london uk"),
        ("San Francisco, CA, USA", "san francisco"),
        ("Hybrid - New York", "hybrid new"),
        ("Zürich", "z rich"),
    ],
)
def test_places_that_are_not_remote_keep_their_stored_form(location, expected):
    assert normalize_location(location) == expected


def test_remote_vacancies_in_two_countries_have_two_keys():
    us = compute_dedup_key("Engineer", "Acme Inc", "Remote - US")
    uk = compute_dedup_key("Engineer", "Acme Inc", "Remote - UK")
    assert (us, uk) == ("engineer|acme|remote us", "engineer|acme|remote uk")
