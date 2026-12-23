"""Tests for CV parsing.

Focus: the model must never be left to guess a contact URL. A CV renders
its links as anchor text ("Github") with the URL only in the PDF annotation
layer; when that layer was dropped the model invented a plausible-looking
profile URL from the candidate's name. Fabricated credentials are a hard no
(CLAUDE.md guardrail 4), and a guessed link 404s in front of a recruiter.
"""

import logging
from unittest.mock import MagicMock, Mock, patch

import pytest

from core.cv_parser import MAX_CV_CHARS, CVParser
from core.llm import LLMError


def _llm_returning(payload):
    llm = Mock()
    llm.generate_json.return_value = dict(payload)
    return llm


def _prompt_sent(llm):
    return llm.generate_json.call_args[0][0]


class TestHyperlinkRecovery:
    def test_links_reach_the_prompt(self):
        """Real URLs must be in the model's input, not inferred from a name"""
        llm = _llm_returning({"name": "Aaron Sequeira"})
        parser = CVParser(llm)

        parser.parse_text(
            "Aaron Sequeira\nSoftware Engineer\n" + "x" * 60,
            links=["https://github.com/aaron-seq", "https://linkedin.com/in/a"],
        )

        prompt = _prompt_sent(llm)
        assert "https://github.com/aaron-seq" in prompt
        assert "https://linkedin.com/in/a" in prompt

    def test_links_survive_truncation_of_a_long_cv(self):
        """Contact links sit at the end of a CV - naive truncation drops them"""
        llm = _llm_returning({"name": "A"})
        parser = CVParser(llm)

        parser.parse_text("y" * 30000, links=["https://github.com/aaron-seq"])

        assert "https://github.com/aaron-seq" in _prompt_sent(llm)

    def test_no_links_section_when_there_are_none(self):
        llm = _llm_returning({"name": "A"})
        parser = CVParser(llm)

        parser.parse_text("z" * 200, links=[])

        # Matches the appended block's header, not rule 2's mention of it.
        assert "real URLs behind" not in _prompt_sent(llm)

    @patch("core.cv_parser.pdfplumber.open")
    def test_extracts_and_dedupes_annotation_urls(self, mock_open):
        """Repeated project links appear once, in document order"""
        page = MagicMock()
        page.hyperlinks = [
            {"uri": "https://github.com/aaron-seq"},
            {"uri": "https://linkedin.com/in/a"},
            {"uri": "https://github.com/aaron-seq"},
        ]
        mock_open.return_value.__enter__.return_value.pages = [page]

        urls = CVParser(Mock())._extract_hyperlinks_from_pdf("cv.pdf")

        assert urls == ["https://github.com/aaron-seq", "https://linkedin.com/in/a"]

    @patch("core.cv_parser.pdfplumber.open", side_effect=OSError("unreadable"))
    def test_link_extraction_failure_is_non_fatal(self, mock_open):
        """A PDF with no annotation layer still parses, just without links"""
        assert CVParser(Mock())._extract_hyperlinks_from_pdf("cv.pdf") == []


class TestTruncation:
    def test_dropped_text_is_reported_and_logged_by_size_only(self, caplog):
        parser = CVParser(_llm_returning({"name": "A"}))
        cv_text = "Private synthetic CV " + "x" * MAX_CV_CHARS

        with caplog.at_level(logging.DEBUG, logger="core.cv_parser"):
            parser.parse_text(cv_text)

        assert parser.omitted_chars == len("Private synthetic CV ")
        (warning,) = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert str(len(cv_text)) in warning.getMessage()
        assert "Private" not in caplog.text

    def test_profile_keeps_text_the_model_did_not_see(self):
        """Evidence checks search raw_text; a fact on the last page counts."""
        llm = _llm_returning({"name": "A"})
        cv_text = "x" * MAX_CV_CHARS + " Certified in Kubernetes"

        profile = CVParser(llm).parse_text(cv_text, links=["https://example.com/me"])

        assert "Certified in Kubernetes" in profile.raw_text
        assert "https://example.com/me" in profile.raw_text
        prompt = llm.generate_json.call_args.args[0]
        assert "Certified in Kubernetes" not in prompt

    def test_complete_cv_reports_nothing_omitted_even_after_a_long_one(self, caplog):
        parser = CVParser(_llm_returning({"name": "A"}))
        assert parser.omitted_chars == 0
        parser.parse_text("x" * (MAX_CV_CHARS + 1))
        assert parser.omitted_chars == 1
        caplog.clear()
        # Links are added after the cut and must not count as omitted text.
        parser.parse_text("x" * MAX_CV_CHARS, links=["https://example.com/me"])
        assert parser.omitted_chars == 0
        assert not caplog.records


class TestProviderErrors:
    def test_actionable_provider_message_is_kept(self):
        llm = Mock()
        llm.generate_json.side_effect = LLMError("Free-tier rate limit hit. Wait.")
        with pytest.raises(ValueError, match="CV parsing failed: Free-tier rate limit"):
            CVParser(llm).parse_text("Synthetic candidate profile. " * 10)


class TestPromptGuardrails:
    def test_prompt_forbids_inventing_urls(self):
        """The rule the fix depends on must stay in the prompt"""
        from core.prompts import CV_PARSE_PROMPT

        assert "NEVER invent a URL" in CV_PARSE_PROMPT
        # The old placeholder taught the model to fill in a fake username.
        assert "github.com/username" not in CV_PARSE_PROMPT


def _write_pdf(path, lines):
    """Build a small text-layer PDF with fpdf2 - no binary fixture checked in."""
    from fpdf import FPDF

    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=12)
    for line in lines:
        pdf.cell(0, 10, line, new_x="LMARGIN", new_y="NEXT")
    pdf.output(str(path))


class TestPdfTextExtraction:
    """Real extraction from a generated PDF, covering both engines."""

    LINES = ["Aaron Sequeira", "Software Engineer", "Python SQLModel Streamlit"]

    def test_pdfplumber_extracts_text(self, tmp_path):
        pdf_path = tmp_path / "cv.pdf"
        _write_pdf(pdf_path, self.LINES)

        text = CVParser(Mock())._extract_text_from_pdf(str(pdf_path))

        for line in self.LINES:
            assert line in text

    @patch("core.cv_parser.pdfplumber.open", side_effect=OSError("plumber broke"))
    def test_pypdf_fallback_extracts_text(self, mock_open, tmp_path):
        """When pdfplumber fails, the pypdf fallback must still read the text"""
        pdf_path = tmp_path / "cv.pdf"
        _write_pdf(pdf_path, self.LINES)

        text = CVParser(Mock())._extract_text_from_pdf(str(pdf_path))

        for line in self.LINES:
            assert line in text

    def test_fallback_uses_maintained_pypdf(self):
        """PyPDF2 is deprecated; the fallback must be pypdf (issue #21)"""
        import pypdf

        import core.cv_parser as cv_parser

        assert cv_parser.PdfReader is pypdf.PdfReader
        assert not hasattr(cv_parser, "PyPDF2")
