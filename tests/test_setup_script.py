"""The one-command setup picks a reviewed lock where one exists."""

import subprocess
from typing import NamedTuple

import pytest

from scripts import setup


@pytest.mark.parametrize("version", setup.SUPPORTED)
@pytest.mark.parametrize("runtime", [False, True])
def test_linux_x86_uses_an_existing_hash_checked_lock(version, runtime):
    args = setup.install_args(version, "Linux", "x86_64", runtime)

    assert "--require-hashes" in args
    assert (setup.ROOT / args[-1]).is_file()


@pytest.mark.parametrize(
    ("system", "machine"),
    [("Darwin", "arm64"), ("Windows", "AMD64"), ("Linux", "aarch64")],
)
def test_platforms_without_a_reviewed_lock_resolve_requirements(system, machine):
    args = setup.install_args((3, 12), system, machine, runtime=False)

    assert "--require-hashes" not in args
    assert (setup.ROOT / args[-1]).name == "requirements-test.txt"


class _Version(NamedTuple):
    major: int
    minor: int
    micro: int


@pytest.mark.parametrize("version", [(3, 10, 14), (3, 11, 4), (3, 14, 0)])
def test_unsupported_python_stops_before_creating_anything(
    version, monkeypatch, capsys
):
    monkeypatch.setattr(setup.sys, "version_info", _Version(*version))
    monkeypatch.setattr(setup.venv, "create", lambda *a, **k: pytest.fail("created"))

    assert setup.main([]) == 1
    message = capsys.readouterr().err
    assert "needs Python 3.11.5 or newer" in message
    assert ".".join(map(str, version)) in message


def test_existing_environment_for_another_python_is_kept(monkeypatch, tmp_path, capsys):
    python = tmp_path / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.touch()
    monkeypatch.setattr(setup, "ROOT", tmp_path)
    monkeypatch.setattr(setup.platform, "system", lambda: "Linux")
    monkeypatch.setattr(
        setup.subprocess,
        "run",
        lambda command, **k: subprocess.CompletedProcess(command, 0, "3.9\n", ""),
    )

    assert setup.main([]) == 1
    assert "Remove or rename .venv" in capsys.readouterr().err
    assert python.exists()


def test_a_half_made_environment_does_not_block_the_next_try(monkeypatch, tmp_path):
    """Ubuntu without python3-venv stops here; .venv then had Python but no pip."""

    def create(env_dir, **options):
        (env_dir / "bin").mkdir(parents=True)
        (env_dir / "bin" / "python").touch()
        raise SystemExit(1)

    monkeypatch.setattr(setup, "ROOT", tmp_path)
    monkeypatch.setattr(setup.venv, "create", create)

    with pytest.raises(SystemExit):
        setup.main([])
    assert not (tmp_path / ".venv").exists()


def test_failed_install_is_reported(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(setup, "ROOT", tmp_path)
    monkeypatch.setattr(setup.venv, "create", lambda *a, **k: None)
    monkeypatch.setattr(
        setup.subprocess,
        "run",
        lambda command, **k: subprocess.CompletedProcess(command, 2),
    )

    assert setup.main([]) == 2
    captured = capsys.readouterr()
    assert "Installation failed" in captured.err
    assert "Ready" not in captured.out
