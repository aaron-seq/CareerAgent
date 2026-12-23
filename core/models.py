"""
Pydantic data models for CareerAgent
All type-safe data structures for CV, jobs, contacts, emails, WhatsApp
"""

from datetime import datetime

from pydantic import BaseModel, Field, model_validator


class Experience(BaseModel):
    """Single work experience entry from CV"""

    title: str
    company: str
    duration: str
    achievements: list[str] = []
    metrics: list[str] = []
    technologies: list[str] = []


class Project(BaseModel):
    """Project with links and description"""

    name: str
    description: str
    technologies: list[str] = []
    link: str | None = None
    github: str | None = None
    impact: str | None = None


class CVProfile(BaseModel):
    """Parsed CV structure with all extracted information"""

    name: str | None = None
    email: str | None = None
    phone: str | None = None
    linkedin: str | None = None
    github: str | None = None
    portfolio: str | None = None
    summary: str | None = None
    experiences: list[Experience] = []
    projects: list[Project] = []
    skills: list[str] = []
    education: list[str] = []
    raw_text: str = ""


class JobPosting(BaseModel):
    """Job post structure with requirements and tech stack"""

    title: str
    company: str
    location: str | None = None
    url: str | None = None
    description: str = ""
    requirements: list[str] = []
    nice_to_have: list[str] = []
    tech_stack: list[str] = []
    problems: list[str] = []
    benefits: list[str] = []
    salary_range: str | None = None
    relevance_score: float = 0.0


class ContactCandidate(BaseModel):
    """Potential contact person with email confidence"""

    name: str
    role: str | None = None
    email: str | None = None
    email_confidence: str = "unknown"  # confirmed, guessed, unknown
    linkedin: str | None = None
    source: str = ""
    confidence_score: float = 0.0


class PersonalizationPlan(BaseModel):
    """Strategic plan for email personalization"""

    anchor_project: Project | None = None
    technical_hook: str = ""
    impact_hook: str = ""
    company_hook: str = ""
    shared_technologies: list[str] = []
    relevant_metrics: list[str] = []
    angle: str = "technical"  # technical, impact, product


class EmailDraft(BaseModel):
    """Generated email draft with metadata"""

    subject: str
    body: str
    recipient_email: str | None = None
    recipient_name: str | None = None
    job_title: str = ""
    company: str = ""
    personalization_plan: PersonalizationPlan | None = None
    word_count: int = 0
    created_at: datetime = Field(default_factory=datetime.now)
    gmail_draft_id: str | None = None

    @model_validator(mode="after")
    def calculate_word_count(self):
        """Calculate word count from body text after model initialization."""
        if self.body:
            self.word_count = len(self.body.split())
        return self


class WhatsAppDraft(BaseModel):
    """WhatsApp message template with click-to-chat URL"""

    message: str
    click_to_chat_url: str
    recipient_phone: str | None = None
    job_title: str = ""
    company: str = ""
    character_count: int = 0
    created_at: datetime = Field(default_factory=datetime.now)

    @model_validator(mode="after")
    def calculate_character_count(self):
        """Calculate character count from message after model initialization."""
        if self.message:
            self.character_count = len(self.message)
        return self


class QualityCheck(BaseModel):
    """Draft quality validation results"""

    has_metric: bool = False
    has_project_link: bool = False
    has_company_hook: bool = False
    has_clear_cta: bool = False
    under_word_limit: bool = False
    no_emojis: bool = False
    no_bullet_dashes: bool = False
    score: float = 0.0
    issues: list[str] = []
    passed: bool = False

    @model_validator(mode="after")
    def calculate_score_and_passed(self):
        """Calculate quality score and passed status after model initialization."""
        checks = [
            self.has_metric,
            self.has_project_link,
            self.has_company_hook,
            self.has_clear_cta,
            self.under_word_limit,
            self.no_emojis,
            self.no_bullet_dashes,
        ]
        self.score = sum(checks) / len(checks) * 100
        self.passed = self.score >= 70.0
        return self


class SearchQuery(BaseModel):
    """Job search query with filters"""

    query: str
    location: str | None = None
    remote: bool = False
    last_n_days: int | None = 30
    max_results: int = 20
