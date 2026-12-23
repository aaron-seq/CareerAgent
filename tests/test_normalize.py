"""The identity key: what it tells apart, and what must never move."""

from __future__ import annotations

import re

import pytest

from core.normalize import (
    compute_dedup_key,
    normalize_company_name,
    normalize_location,
    normalize_title,
)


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
        ("San Francisco, CA, USA", "san francisco ca usa"),
        ("US, CA, Santa Clara", "us ca santa clara"),
        ("Hybrid - New York", "hybrid new york"),
        ("Zürich", "z rich"),
    ],
)
def test_places_that_are_not_remote_keep_every_word(location, expected):
    assert normalize_location(location) == expected


def test_places_in_other_scripts_stay_distinct():
    places = ["東京", "大阪", "東京 Office", "大阪 Office", "Москва", "Αθήνα", None]
    places += ["Санкт-Петербург", "دبي", "الرياض", "मुंबई", "दिल्ली"]
    assert len({normalize_location(place) for place in places}) == len(places)
    assert normalize_location("МОСКВА, Россия") == normalize_location("Москва Россия")


def test_remote_vacancies_in_two_countries_have_two_keys():
    us = compute_dedup_key("Engineer", "Acme Inc", "Remote - US")
    uk = compute_dedup_key("Engineer", "Acme Inc", "Remote - UK")
    assert (us, uk) == ("engineer|acme|remote us", "engineer|acme|remote uk")


@pytest.mark.parametrize(
    ("title", "company", "key"),
    [
        ("Senior Engineer (m/f/d)", "Acme, Inc.", "senior engineer m f d|acme|"),
        (
            "Développeur Sénior",
            "Société Générale",
            "d veloppeur s nior|soci t g n rale|",
        ),
        ("Kỹ sư phần mềm", "Ørsted A/S", "k s ph n m m|rsted a s|"),
        (
            "Straßenbauer \u2764\ufe0f 1ª",
            "The Coca-Cola Co",
            "stra enbauer 1|coca cola|",
        ),
        ("Engineer Ⅱ, R&D", "3M", "engineer r d|3m|"),
        ("C Developer", "The Limited", "c developer||"),
        ("Engineer", "Acme 株式会社", "engineer|acme|"),
        # A sign that is not part of a language name is still punctuation.
        ("Sales + Marketing #12", "A+ Tutors", "sales marketing 12|a tutors|"),
        ("Engineer#7, 5+ years", "Disney+", "engineer 7 5 years|disney|"),
    ],
)
def test_latin_titles_and_names_keep_their_stored_key(title, company, key):
    assert compute_dedup_key(title, company) == key


def test_no_latin_character_changes_a_stored_key():
    for code in (*range(0x20, 0x370), *range(0x1D00, 0x1F00), *range(0x2000, 0x2C00)):
        if chr(code) in "+#":
            continue
        text = f"ab{chr(code)}cd {chr(code)}"
        stored = " ".join(re.sub("[^a-z0-9 ]", " ", text.lower()).split())
        assert normalize_title(text) == stored, hex(code)
        assert normalize_company_name(text) == stored, hex(code)
        # A place of up to two words also keeps its key.
        place = f"Ab{chr(code)}cd"
        stored = " ".join(re.sub("[^a-z0-9 ]", " ", place.lower()).split()[:2])
        assert normalize_location(place) == stored, hex(code)


def test_programming_languages_are_different_titles():
    titles = ["C Developer", "C++ Developer", "C# Developer", "F# Developer"]
    assert len({normalize_title(title) for title in titles}) == 4
    assert normalize_title("Developer (C/C++)") == normalize_title("developer c, c++")
    assert normalize_title("C++エンジニア") != normalize_title("C#エンジニア")
    # Full-width forms, as Japanese text has them.
    assert normalize_title("Ｃ＋＋エンジニア") == normalize_title("C++エンジニア")
    assert normalize_title("Ｃ＃エンジニア") == normalize_title("C#エンジニア")


def test_titles_in_other_scripts_stay_distinct():
    titles = ["営業", "開発", "Engineer (営業)", "Engineer (開発)", "Engineer"]
    titles += ["Инженер", "Бухгалтер", "مهندس", "محاسب", "डेवलपर", "डिज़ाइनर"]
    assert len({normalize_title(title) for title in titles}) == len(titles)
    # Case, punctuation and accents make no difference, as in a location.
    assert normalize_title("ИНЖЕНЕР, Montréal") == normalize_title("инженер montreal")


def test_companies_in_other_scripts_keep_their_own_name():
    names = ["トヨタ", "ソニー", "Ромашка", "Яндекс"]
    assert len({normalize_company_name(name) for name in names}) == 4
    assert normalize_company_name("«РОМАШКА»") == normalize_company_name("Ромашка")
    assert normalize_company_name("トヨタ Inc.") == normalize_company_name("トヨタ")
