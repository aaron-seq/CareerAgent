"""The shared write rule: publish a complete file, or leave everything as it was."""

from __future__ import annotations

import logging
import os
from unittest.mock import Mock

import pytest

from core.atomic import atomic_write
from core.db import crypto


@pytest.mark.parametrize("previous", [None, b"old content"])
def test_publishes_complete_private_file(tmp_path, windows_file_locks, previous):
    path = tmp_path / "artifact.json"
    if previous is not None:
        path.write_bytes(previous)
        path.chmod(0o644)

    with atomic_write(path) as file:
        file.write(b"new content")
        assert (path.read_bytes() if path.exists() else None) == previous
        (staged,) = set(tmp_path.iterdir()) - {path}
        assert staged.name.startswith(".artifact-")
        assert staged.stat().st_mode & 0o777 == 0o600

    assert path.read_bytes() == b"new content"
    assert path.stat().st_mode & 0o777 == 0o600
    assert list(tmp_path.iterdir()) == [path]
    assert len(windows_file_locks) == 1


@pytest.mark.parametrize("previous", [None, b"old content"])
@pytest.mark.parametrize("error", [OSError("disk full"), KeyboardInterrupt()])
def test_failure_in_the_block_changes_nothing(
    tmp_path, windows_file_locks, error, previous
):
    path = tmp_path / "artifact.json"
    if previous is not None:
        path.write_bytes(previous)
    unrelated = tmp_path / ".artifact-other.part"
    unrelated.write_bytes(b"another writer")

    with pytest.raises(type(error)) as caught:
        with atomic_write(path) as file:
            file.write(b"partial")
            raise error

    assert caught.value is error
    assert (path.read_bytes() if path.exists() else None) == previous
    assert set(tmp_path.iterdir()) - {path} == {unrelated}


@pytest.mark.parametrize("step", ["fsync", "replace"])
def test_failure_while_publishing_changes_nothing(
    tmp_path, monkeypatch, windows_file_locks, step
):
    path = tmp_path / "artifact.json"
    path.write_bytes(b"old content")
    monkeypatch.setattr(os, step, Mock(side_effect=OSError("disk full")))
    with pytest.raises(OSError, match="disk full"):
        with atomic_write(path) as file:
            file.write(b"new content")
    assert path.read_bytes() == b"old content"
    assert list(tmp_path.iterdir()) == [path]


def test_real_short_write_reports_the_first_error(tmp_path, disk_full):
    """Closing the handle flushes again and fails again; that must not win."""
    path = tmp_path / "artifact.json"
    with disk_full(limit=1024), pytest.raises(OSError) as caught:
        with atomic_write(path) as file:
            file.write(b"x" * 1000)  # buffered: fails only when flushed
            file.write(b"y" * 1000)
    assert caught.value.__context__ is None
    assert list(tmp_path.iterdir()) == []


def test_failed_key_write_leaves_no_key_fragment(tmp_path, monkeypatch, disk_full):
    monkeypatch.delenv(crypto.ENV_KEY, raising=False)
    monkeypatch.setenv("CAREERAGENT_KEY_PATH", str(tmp_path / ".careeragent_key"))
    crypto._get_key.cache_clear()
    try:
        with disk_full(limit=10), pytest.raises(OSError):
            crypto.encrypt("synthetic")
        assert list(tmp_path.iterdir()) == []
        # The next attempt creates a complete key.
        assert crypto.decrypt(crypto.encrypt("synthetic")) == "synthetic"
    finally:
        crypto._get_key.cache_clear()


def test_failed_cleanup_is_logged_without_hiding_the_write_error(
    tmp_path, monkeypatch, caplog
):
    path = tmp_path / "email_Example.json"
    monkeypatch.setattr(os, "unlink", Mock(side_effect=PermissionError("in use")))
    with caplog.at_level(logging.WARNING, logger="core.atomic"):
        with pytest.raises(ValueError, match="bad payload"):
            with atomic_write(path):
                raise ValueError("bad payload")
    (record,) = caplog.records
    assert "PermissionError" in record.getMessage()
    assert "email_Example" not in record.getMessage()
