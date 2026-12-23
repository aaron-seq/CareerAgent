"""Tests for the real-dataset fetch script.

The script reaches official government sources, so every network call is
mocked. What matters here is that it fails *loudly* rather than leaving a
truncated or wrong file behind that would silently poison sponsor lookups.
"""

from __future__ import annotations

import re

import httpx
import pytest
import respx

from scripts import fetch_datasets

UK_CSV = (
    "Organisation Name,Town/City,County,Type & Rating,Route\n"
    "Acme Robotics Ltd,London,,Worker (A rating),Skilled Worker\n"
)

NEW_CSV = "Organisation Name\nSynthetic Works Ltd\nExample Labs Ltd\n"
URL = "https://assets.example.com/register.csv"


class _Stream(httpx.SyncByteStream):
    """A response body that runs a callback after its first chunk."""

    def __init__(self, first: bytes, then, rest: bytes = b""):
        self._parts = (first, then, rest)

    def __iter__(self):
        first, then, rest = self._parts
        yield first
        then()
        yield rest


def _interrupt():
    raise httpx.ReadError("connection reset")


@pytest.fixture
def dataset(tmp_path):
    """A working dataset, alone in its directory."""
    dest = tmp_path / "data" / "visa_sponsors.csv"
    dest.parent.mkdir()
    dest.write_text(UK_CSV, encoding="utf-8")
    return dest


@respx.mock
def test_find_uk_csv_url_scrapes_landing_page():
    respx.get(fetch_datasets.UK_LANDING_PAGE).mock(
        return_value=httpx.Response(
            200,
            text='<a href="https://assets.gov.uk/register-2026.csv">Download</a>',
        )
    )
    with fetch_datasets._client() as client:
        assert (
            fetch_datasets.find_uk_csv_url(client)
            == "https://assets.gov.uk/register-2026.csv"
        )


@respx.mock
def test_find_uk_csv_url_raises_when_layout_changes():
    respx.get(fetch_datasets.UK_LANDING_PAGE).mock(
        return_value=httpx.Response(200, text="<p>no downloads here</p>")
    )
    with fetch_datasets._client() as client:
        with pytest.raises(RuntimeError, match="No CSV link"):
            fetch_datasets.find_uk_csv_url(client)


@respx.mock
def test_download_and_verify_roundtrip(tmp_path):
    respx.get("https://assets.gov.uk/register.csv").mock(
        return_value=httpx.Response(200, text=UK_CSV)
    )
    dest = tmp_path / "visa_sponsors.csv"
    with fetch_datasets._client() as client:
        written, employers = fetch_datasets.download(
            "https://assets.gov.uk/register.csv", dest, client
        )
    assert written == len(UK_CSV)
    assert employers == 1
    assert dest.exists()
    assert fetch_datasets.verify(dest) == 1  # one employer parsed


@respx.mock
def test_download_rejects_empty_body(tmp_path):
    respx.get("https://assets.gov.uk/empty.csv").mock(
        return_value=httpx.Response(200, content=b"")
    )
    dest = tmp_path / "out.csv"
    with fetch_datasets._client() as client:
        with pytest.raises(RuntimeError, match="0 bytes"):
            fetch_datasets.download("https://assets.gov.uk/empty.csv", dest, client)
    # Neither a dataset nor a partial file is left behind.
    assert list(tmp_path.iterdir()) == []


@respx.mock
def test_verify_rejects_file_without_employers(tmp_path):
    dest = tmp_path / "bad.csv"
    dest.write_text("Organisation Name\n", encoding="utf-8")  # header only
    with pytest.raises(RuntimeError, match="no employer names"):
        fetch_datasets.verify(dest)


@respx.mock
def test_main_reports_network_failure(tmp_path, capsys):
    respx.get(fetch_datasets.UK_LANDING_PAGE).mock(
        side_effect=httpx.ConnectError("offline")
    )
    code = fetch_datasets.main(["--uk", "--out", str(tmp_path / "x.csv")])
    assert code == 1
    assert "Download failed" in capsys.readouterr().err


def test_main_requires_a_source():
    with pytest.raises(SystemExit):
        fetch_datasets.main([])


@respx.mock
@pytest.mark.parametrize(
    "response, message",
    [
        (lambda: httpx.Response(200, text="Organisation Name\n"), "no employer names"),
        (
            lambda: httpx.Response(200, text="<!DOCTYPE html>\n<p>Sign in</p>\n"),
            "not a recognized sponsor CSV",
        ),
        (  # one line longer than the csv module's field limit
            lambda: httpx.Response(200, text="<html>" + "x" * 200_000),
            "not a recognized sponsor CSV",
        ),
        (lambda: httpx.Response(200, content=b""), "0 bytes"),
        (lambda: httpx.Response(503, text="unavailable"), "Download failed"),
        (
            lambda: httpx.Response(
                200, stream=_Stream(NEW_CSV.encode() * 20_000, _interrupt)
            ),
            "Download failed",
        ),
    ],
    ids=["header-only", "html", "minified-html", "empty", "http-error", "interrupted"],
)
def test_failed_refresh_keeps_the_working_dataset(
    dataset, capsys, windows_file_locks, response, message
):
    """#99: a 200 response is not proof of a usable register."""
    respx.get(URL).mock(return_value=response())

    code = fetch_datasets.main(["--uk", "--url", URL, "--out", str(dataset)])

    assert code == 1
    assert dataset.read_text(encoding="utf-8") == UK_CSV
    assert list(dataset.parent.iterdir()) == [dataset]
    error = capsys.readouterr().err
    assert message in error
    assert len(error) < 1000  # the page itself is not echoed back


@respx.mock
def test_valid_refresh_replaces_the_dataset(dataset, capsys):
    respx.get(URL).mock(return_value=httpx.Response(200, text=NEW_CSV))

    assert fetch_datasets.main(["--uk", "--url", URL, "--out", str(dataset)]) == 0

    assert dataset.read_text(encoding="utf-8") == NEW_CSV
    assert list(dataset.parent.iterdir()) == [dataset]
    assert re.search(r"\b2 employers", capsys.readouterr().out)
    # A public register, possibly fetched by another account than the app's.
    assert dataset.stat().st_mode & 0o777 == 0o644


@respx.mock
def test_disk_full_is_reported_and_keeps_the_working_dataset(
    dataset, capsys, disk_full
):
    respx.get(URL).mock(return_value=httpx.Response(200, text=NEW_CSV * 5_000))
    with disk_full():
        code = fetch_datasets.main(["--uk", "--url", URL, "--out", str(dataset)])
    assert code == 1
    assert "Error:" in capsys.readouterr().err
    assert dataset.read_text(encoding="utf-8") == UK_CSV
    assert list(dataset.parent.iterdir()) == [dataset]


@respx.mock
def test_concurrent_downloads_do_not_share_a_temporary_file(dataset):
    other = "https://assets.example.com/other.csv"
    slow = NEW_CSV.encode()

    with fetch_datasets._client() as client:

        def finish_another_download():
            fetch_datasets.download(other, dataset, client)
            assert dataset.read_text(encoding="utf-8") == UK_CSV * 2

        respx.get(other).mock(return_value=httpx.Response(200, text=UK_CSV * 2))
        respx.get(URL).mock(
            return_value=httpx.Response(
                200, stream=_Stream(slow[:20], finish_another_download, slow[20:])
            )
        )
        fetch_datasets.download(URL, dataset, client)

    assert dataset.read_bytes() == slow
    assert list(dataset.parent.iterdir()) == [dataset]


def test_main_reports_an_unusable_url(tmp_path, capsys):
    code = fetch_datasets.main(
        [
            "--uk",
            "--url",
            "https://example.com:port/x.csv",
            "--out",
            str(tmp_path / "x.csv"),
        ]
    )
    assert code == 1
    assert "Download failed" in capsys.readouterr().err
