"""One curated vocabulary decides what counts as a skill in a posting (#10)."""

from __future__ import annotations

import pytest

from core import facade
from core.analytics import generate_interview_questions, interview_prep_note
from core.matching import HashingEmbedder, score_job
from core.models import CVProfile, Experience, JobPosting
from core.resume import tailor_resume
from core.resume.assessment import assess_resume, job_skills

SOFTWARE = JobPosting(
    title="Backend Engineer",
    company="Contoso Cloud",
    description=(
        "Contoso Cloud is on a mission to simplify invoicing for its clients.\n"
        "You will design REST APIs in Python and PostgreSQL, and deploy with "
        "Docker and Kubernetes. Our advisors visit your address.\n"
        "Private healthcare and a learning budget. See contoso.example."
    ),
)
NURSING = JobPosting(
    title="Registered Nurse",
    company="Lakeside Hospital",
    description=(
        "Lakeside Hospital seeks a compassionate nurse for rotating weekends.\n"
        "Deliver patient care, medication administration and wound care.\n"
        "BLS certification is required. Free parking."
    ),
)
ACCOUNTING = JobPosting(
    title="Staff Accountant",
    company="Adventure Finance",
    description=(
        "Own accounts payable, the general ledger and the month-end close.\n"
        "Prepare bank reconciliations under US GAAP in Excel. Summer Fridays."
    ),
)
SALES = JobPosting(
    title="Account Executive",
    company="Swift Transport",
    description=(
        "Swift Transport wants a hungry closer.\n"
        "Own lead generation, cold calling and the CRM. Uncapped commission."
    ),
)
WAREHOUSE = JobPosting(
    title="Warehouse Associate",
    company="Tailwind Logistics",
    description=(
        "Order picking, shipping and receiving, and cycle counting.\n"
        "A forklift licence helps. Safety boots provided."
    ),
)
TEACHING = JobPosting(
    title="Primary Teacher",
    company="Oakfield Primary",
    description="A welcoming school at the heart of its village.",
)


def _keywords(cv: CVProfile, job: JobPosting) -> set[str]:
    result = score_job(cv, job, embedder=HashingEmbedder())
    return set(result.matched_keywords) | set(result.missing_keywords)


@pytest.mark.parametrize(
    "job,expected",
    [
        (SOFTWARE, {"rest api", "python", "postgresql", "docker", "kubernetes"}),
        (
            NURSING,
            {"patient care", "medication administration", "wound care", "bls"},
        ),
        (
            ACCOUNTING,
            {
                "accounts payable",
                "general ledger",
                "month-end close",
                "account reconciliation",
                "gaap",
                "excel",
            },
        ),
        # The employer's own name is not a Swift requirement.
        (SALES, {"lead generation", "cold calling", "crm"}),
        (
            WAREHOUSE,
            {
                "order picking",
                "shipping and receiving",
                "cycle counting",
                "forklift operation",
            },
        ),
        (TEACHING, set()),
    ],
    ids=["software", "nursing", "accounting", "sales", "warehouse", "teaching"],
)
def test_only_recognized_skills_are_reported_across_fields(job, expected):
    assert _keywords(CVProfile(), job) == expected
    assert set(job_skills(job)) == expected


def test_requirement_sentences_do_not_become_word_lists():
    job = JobPosting(
        title="Engineer",
        company="Example",
        requirements=["5+ years shipping Python services with cross-functional teams"],
        nice_to_have=["Some exposure to Terraform"],
    )
    assert _keywords(CVProfile(), job) == {"python", "terraform"}


@pytest.mark.parametrize(
    "prose",
    [
        "You will excel.",
        "Excel at building relationships.",
        "Excel in a fast-paced team.",
        "We want people who excel, and you'll excel here.",
        "A manager who helps you excel.",
        "A chance to excel.",
        "React quickly to incidents.",
        "You react to customer needs.",
        "Customers expect a swift reply, swift response and swift resolution.",
        "Treat rust and corrosion; rust removal.",
    ],
)
def test_ordinary_words_are_not_read_as_technologies(prose):
    listed = JobPosting(title="Role", company="Example", requirements=[prose])
    described = JobPosting(title="Role", company="Example", description=prose)
    assert job_skills(listed) == job_skills(described) == []


@pytest.mark.parametrize(
    "prose, expected",
    [
        ("proficient in excel", ["excel"]),
        ("sql, excel, powerpoint", ["sql", "excel"]),
        ("word and excel in the office, plus Microsoft Excel in finance", ["excel"]),
        ("Export reports to Excel.", ["excel"]),
        ("experience with react and typescript", ["react", "typescript"]),
        ("exposure to react, ideally react native", ["react"]),
        ("ios apps in swift or kotlin", ["swift", "kotlin"]),
        ("a swift developer who has written rust", ["swift", "rust"]),
        ("You will excel in our team; excel skills needed.", ["excel"]),
    ],
)
def test_casually_written_technologies_are_recognized(prose, expected):
    job = JobPosting(title="Role", company="Example", description=prose)
    assert job_skills(job) == expected
    cv = CVProfile(skills=[prose])
    assert score_job(cv, job, HashingEmbedder()).missing_keywords == []


def test_nothing_recognized_is_said_rather_than_invented():
    cv = CVProfile(skills=["Python"], summary="Teacher in a village school.")
    result = score_job(cv, TEACHING, HashingEmbedder())
    assert result.matched_keywords == result.missing_keywords == []
    assert "No recognized skills" in result.note
    # Similarity is the only signal left, so it is the whole score.
    assert result.semantic > 0
    assert result.score == round(100 * result.semantic, 1)
    assert score_job(CVProfile(), SOFTWARE, HashingEmbedder()).note is None


def test_note_reaches_the_card_only_with_a_current_score(temp_db):
    cv = CVProfile(skills=["Python"])
    facade.persist_manual_job(TEACHING)
    assert facade.top_jobs(cv=cv)[0]["match_note"] is None  # not scored yet
    facade.refresh_matches(cv)
    assert "No recognized skills" in facade.top_jobs(cv=cv)[0]["match_note"]
    assert facade.top_jobs()[0]["match_note"] is None


def test_aliases_phrases_and_titles_count_as_cv_evidence():
    cv = CVProfile(
        skills=["K8s", "Postgres", "Snowflake data warehouse", "Kubernets typo"],
        experiences=[
            Experience(
                title="Machine Learning Engineer",
                company="Docker",  # an employer, not a skill claim
                duration="2y",
                achievements=["Designed RESTful APIs."],
            )
        ],
    )
    job = JobPosting(
        title="Engineer",
        company="Example",
        tech_stack=[
            "Kubernetes",
            "PostgreSQL",
            "Snowflake",
            "Machine Learning",
            "REST APIs",
            "Docker",
        ],
    )
    result = score_job(cv, job, HashingEmbedder())
    assert result.missing_keywords == ["docker"]


def test_misspelled_cv_skill_still_matches():
    job = JobPosting(title="SRE", company="X", tech_stack=["Kubernetes"])
    result = score_job(CVProfile(skills=["Kuberntes"]), job, HashingEmbedder())
    assert result.matched_keywords == ["kubernetes"]


def test_tailoring_recognizes_multiword_and_aliased_skills():
    cv = CVProfile(skills=["Python", "Machine Learning", "K8s"])
    job = JobPosting(
        title="Engineer",
        company="Example",
        tech_stack=["Machine learning", "Kubernetes"],
    )
    tailored, report = tailor_resume(cv, job, embedder=HashingEmbedder())
    assert report.emphasized_skills == ["Machine Learning", "K8s"]
    assert tailored.skills[-1] == "Python"


def test_assessment_and_matching_agree_on_what_a_posting_asks_for():
    alignment = assess_resume(CVProfile(), SALES)["job_match"]
    assert set(alignment["missing"]) == set(job_skills(SALES))


# --------------------------------------------------------------------------- #
# Interview prep
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("job", [SOFTWARE, NURSING, ACCOUNTING, SALES, WAREHOUSE])
def test_interview_prep_asks_about_skills_found_in_the_description(job):
    questions = generate_interview_questions(job)
    specific = [q for q in questions if q.startswith("Walk me through")]
    assert 3 <= len(specific) <= 5
    assert all(any(skill in q for skill in job_skills(job)) for q in specific)
    assert interview_prep_note(job) is None


def test_interview_prep_follows_the_order_the_posting_uses():
    assert job_skills(SOFTWARE)[:2] == ["rest api", "python"]
    assert "rest api" in generate_interview_questions(SOFTWARE)[0]


def test_interview_prep_says_when_it_is_only_generic():
    assert not any(
        q.startswith("Walk me through") for q in generate_interview_questions(TEACHING)
    )
    assert "general" in (facade.interview_prep_note(TEACHING) or "")


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Python and Docker, no degree required", ["python", "docker"]),
        ("SQL and Excel (no prior experience needed)", ["sql", "excel"]),
        ("Python, no Java", ["python"]),
        # Still about the skills before the comma.
        ("Java and Python, not required", []),
        ("Java, no longer used", []),
        ("No Java, Python or SQL needed", []),
    ],
)
def test_a_closing_no_phrase_does_not_discard_the_skills_before_it(text, expected):
    job = JobPosting(title="Analyst", company="Acme", description=text)
    assert job_skills(job) == expected
