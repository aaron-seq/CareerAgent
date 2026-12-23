"""Readability rules of the dark theme that a browser is not needed to check."""

import re
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CSS = (ROOT / "assets" / "style.css").read_text(encoding="utf-8")
CONFIG = tomllib.loads((ROOT / ".streamlit" / "config.toml").read_text("utf-8"))
COLORS = dict(re.findall(r"--([a-z-]+): (#[0-9A-Fa-f]{6});", CSS))


def _luminance(color: str) -> float:
    channels = [int(color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    red, green, blue = (
        c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels
    )
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


@pytest.mark.parametrize("text", ["text", "muted", "faint"])
@pytest.mark.parametrize("surface", ["ink", "panel", "panel-raised"])
def test_text_colors_reach_aa_contrast(text, surface):
    light, dark = _luminance(COLORS[text]), _luminance(COLORS[surface])
    assert (light + 0.05) / (dark + 0.05) >= 4.5


def test_captions_are_not_faded_below_that_contrast():
    """Streamlit draws captions at 60% opacity, which undoes the color above."""
    rule = CSS[CSS.index('[data-testid="stCaptionContainer"]') :].split("}")[0]
    assert "opacity: 1" in rule and "color: var(--muted)" in rule


def test_a_local_app_offers_no_deploy_button():
    assert CONFIG["client"]["toolbarMode"] == "viewer"


def test_a_local_app_talks_only_to_this_computer():
    """Streamlit otherwise listens on every interface and reports usage."""
    assert CONFIG["server"]["address"] == "localhost"
    assert CONFIG["browser"]["gatherUsageStats"] is False
