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


def test_streamlit_does_not_report_usage():
    assert CONFIG["browser"]["gatherUsageStats"] is False


def test_only_this_computer_can_open_the_app():
    assert CONFIG["server"]["address"] == "localhost"


def test_button_labels_wrap_instead_of_being_cut():
    """The board columns are too narrow for "Move to Screening" on one line."""
    rule = CSS[CSS.index(".stButton > button p {") :].split("}")[0]
    assert "white-space: normal" in rule


def test_page_content_starts_below_the_header_bar():
    """The bar is 3.75rem high and covers what is above that, such as a message."""
    rules = re.findall(
        r"stMainBlockContainer\"\] \{\s+padding(?:-top)?: ([\d.]+)rem", CSS
    )
    assert len(rules) == 2  # any width, and phones
    assert min(map(float, rules)) >= 3.75


def test_the_first_start_asks_no_questions():
    """On a desktop Streamlit would wait in the terminal for an email address."""
    assert CONFIG["server"]["showEmailPrompt"] is False
