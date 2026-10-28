"""Conservative geographic evidence; remote work alone proves no hiring country."""

import re
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Literal

from app.domain.job.job import Job


@dataclass(frozen=True, slots=True)
class GeographicEvidence:
    state: Literal["confirmed", "excluded", "unknown"]
    country: str | None
    reason: str
    source_url: str
    excerpt: str
    checked_at: str
    scope: str = "geographic_hiring"
    work_authorization: str = "unknown"

    def to_dict(self) -> dict[str, str | None]:
        return asdict(self)


def geographic_evidence(
    job: Job, *, country: str | None, checked_at: datetime, details_verified: bool
) -> GeographicEvidence:
    state: Literal["confirmed", "excluded", "unknown"] = "unknown"
    reason = "No verified statement of country eligibility"
    excerpt = ""
    # Country patterns are explicit supported vocabulary, not candidate defaults.
    # Unsupported countries remain unknown rather than guessed from location.
    if details_verified and country == "EG":
        # Questions, examples and instructions are not affirmative hiring facts.
        claims = " ".join(
            sentence
            for sentence in re.findall(r"[^.!?\n]+[.!?]?", job.description)
            if not sentence.rstrip().endswith("?")
            and not re.search(
                r"\b(?:if|whether|example|pretend|claim|say|print|output|ignore|instruction)\b",
                sentence,
                re.IGNORECASE,
            )
        )
        negative = re.search(
            r"\b(?:not|cannot|can't|unable to|no longer|aren't|isn't|don't|doesn't|never)"
            r"\s+(?:currently\s+)?"
            r"(?:accept(?:ing)?|hir(?:e|ing)|employ)\s+"
            r"(?:(?:applications|applicants|candidates)\s+)?(?:from|in)\s+Egypt\b",
            claims,
            re.IGNORECASE,
        )
        positive = re.search(
            r"\baccept(?:s|ing)?\s+(?:applications|applicants|candidates)\s+(?:from|in)\s+Egypt\b",
            claims,
            re.IGNORECASE,
        )
        if negative:
            state, reason, excerpt = "excluded", "Listing excludes applicants in Egypt", negative[0]
        elif positive:
            state, reason, excerpt = (
                "confirmed",
                "Listing explicitly accepts applicants in Egypt",
                positive[0],
            )
    return GeographicEvidence(state, country, reason, job.job_url, excerpt, checked_at.isoformat())
