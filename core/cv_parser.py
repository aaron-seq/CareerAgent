"""
CV parser with PDF extraction and LLM-based structuring
Supports both PDF and plain text input
"""

import logging
import tempfile
from pathlib import Path

import pdfplumber
from pypdf import PdfReader

from .llm import LLMError, LocalLLMClient
from .models import CVProfile
from .prompts import CV_PARSE_PROMPT

logger = logging.getLogger(__name__)

# Approx. 3000 tokens: keeps a request inside small context windows and quotas.
MAX_CV_CHARS = 12_000


class CVParser:
    """Parse CV from PDF or text and extract structured data"""

    def __init__(self, llm_client: LocalLLMClient):
        self.llm = llm_client
        #: Characters at the end of the last CV that the model never saw.
        self.omitted_chars = 0

    def parse_pdf(self, pdf_path: str) -> CVProfile:
        """Parse CV from PDF file"""
        text = self._extract_text_from_pdf(pdf_path)
        return self.parse_text(text, links=self._extract_hyperlinks_from_pdf(pdf_path))

    def parse_pdf_bytes(self, content: bytes) -> CVProfile:
        """Parse an upload using a private temporary file, always cleaning it."""
        file = tempfile.NamedTemporaryFile(
            prefix="careeragent-cv-", suffix=".pdf", delete=False
        )
        temporary = Path(file.name)
        try:
            with file:
                file.write(content)
            return self.parse_pdf(str(temporary))
        finally:
            temporary.unlink(missing_ok=True)

    def parse_text(self, cv_text: str, links: list[str] | None = None) -> CVProfile:
        """Parse CV from plain text using LLM.

        ``links`` carries URLs recovered from the PDF's annotation layer. They
        are appended *after* truncation so a long CV can never push the
        contact links out of the prompt. ``omitted_chars`` tells the caller how
        much was cut, so a partly read CV is not presented as complete. The
        profile keeps the whole text, which later checks search for evidence.
        """
        if not cv_text or len(cv_text.strip()) < 50:
            raise ValueError("CV text is too short or empty")

        whole_text = cv_text
        self.omitted_chars = max(0, len(cv_text) - MAX_CV_CHARS)
        if self.omitted_chars:
            logger.warning(
                "CV text of %d chars exceeds the limit; the last %d were not parsed",
                len(cv_text),
                self.omitted_chars,
            )
            cv_text = cv_text[:MAX_CV_CHARS]

        if links:
            listed = "\n".join(f"- {url}" for url in links)
            appendix = (
                "\n\nDOCUMENT LINKS (real URLs behind the hyperlink labels above; "
                "the visible text shows only labels such as 'Github'):\n" + listed
            )
            cv_text += appendix
            whole_text += appendix

        # Use LLM to extract structured data
        prompt = CV_PARSE_PROMPT.format(cv_text=cv_text)

        try:
            # Size only: the prompt is the CV itself and must never be logged.
            logger.debug("Sending %d chars of CV text to the LLM", len(cv_text))
            cv_data = self.llm.generate_json(prompt, temperature=0.2)
            logger.debug("LLM response received and parsed")
            cv_data["raw_text"] = whole_text

            # Validate with Pydantic
            profile = CVProfile(**cv_data)
            if not any(
                [
                    profile.name,
                    profile.summary,
                    profile.skills,
                    profile.experiences,
                    profile.projects,
                    profile.education,
                ]
            ):
                raise ValueError("The model returned no candidate profile fields.")
            return profile

        except LLMError as e:
            raise ValueError(f"CV parsing failed: {e}") from e
        except Exception as e:
            raise ValueError(
                "CV parsing failed. Check the selected model and connection, then retry."
            ) from e

    def _extract_text_from_pdf(self, pdf_path: str) -> str:
        """Extract text from PDF using multiple methods"""
        text = ""

        # Try pdfplumber first (better for complex layouts)
        try:
            with pdfplumber.open(pdf_path) as pdf:
                for page in pdf.pages:
                    page_text = page.extract_text()
                    if page_text:
                        text += page_text + "\n\n"

            if text.strip():
                return text.strip()
        except Exception as e:
            # No exc_info here or below: PDF errors quote the file's content.
            logger.warning(
                "pdfplumber extraction failed; falling back to pypdf (%s)",
                type(e).__name__,
            )

        # Fallback to pypdf (the maintained successor to PyPDF2)
        try:
            with open(pdf_path, "rb") as file:
                pdf_reader = PdfReader(file)
                for pdf_page in pdf_reader.pages:
                    page_text = pdf_page.extract_text()
                    if page_text:
                        text += page_text + "\n\n"

            if text.strip():
                return text.strip()
        except Exception as e:
            logger.warning("pypdf extraction failed (%s)", type(e).__name__)

        raise ValueError(
            "Could not extract text from PDF. File may be scanned image or corrupted."
        )

    def _extract_hyperlinks_from_pdf(self, pdf_path: str) -> list[str]:
        """Recover URLs from the PDF's link-annotation layer.

        A CV usually renders contact links as anchor text -- the visible word
        is "Github" while the URL lives only in the annotation. extract_text()
        drops that layer, so without this the model is asked for a github
        field with no github URL anywhere in its input, and fills the gap by
        inventing one from the candidate's name. Fabricated credentials are a
        hard no (CLAUDE.md guardrail 4), so the real URLs must reach the model.
        """
        urls: list[str] = []
        try:
            with pdfplumber.open(pdf_path) as pdf:
                for page in pdf.pages:
                    for link in page.hyperlinks or []:
                        uri = link.get("uri")
                        if uri and uri not in urls:
                            urls.append(uri)
        except Exception as e:  # non-fatal: parsing still works without links
            logger.warning(
                "PDF hyperlink extraction failed; continuing without links (%s)",
                type(e).__name__,
            )

        return urls
