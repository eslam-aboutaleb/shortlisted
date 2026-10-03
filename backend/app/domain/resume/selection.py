"""Resume selection strategies (master plan §2.4.3).

Three deterministic strategies, in decreasing order of sophistication:

* `BestMatchStrategy` — semantic: embeds the job description and every
  resume and picks the highest cosine similarity. Needs an
  `EmbeddingProvider`.
* `RoleFamilyStrategy` — structural: scores role-family keyword overlap
  (backend/frontend/data/devops) between the JD and each resume.
* `GeneralStrategy` — fallback: plain keyword overlap, first resume on
  a tie.

All three are deterministic: the same inputs must always yield the
same resume, because re-running an application must not send a
different CV. No randomness anywhere.

The selection layer sees a resume's label, not its full text: the
text lives in storage behind `Resume.file_ref`, and the label is the
meaning-bearing name the candidate gave the variant.
"""

from __future__ import annotations

import math

from app.domain.common.text_norm import KEYWORD_NORMALIZER
from app.domain.ports import EmbeddingProvider
from app.domain.resume.resume import Resume


class BestMatchStrategy:
    """Picks the resume whose embedding is closest to the job description."""

    def __init__(self, embeddings: EmbeddingProvider) -> None:
        self._embeddings = embeddings

    async def select(self, job_description: str, resumes: tuple[Resume, ...]) -> Resume | None:
        """Return the highest-cosine-similarity resume, or None if empty."""
        if not resumes:
            return None
        query_vector = await self._embeddings.embed_query(job_description)
        vectors = await self._embeddings.embed_documents([resume.label for resume in resumes])
        best: Resume | None = None
        best_score = -math.inf
        for resume, vector in zip(resumes, vectors, strict=True):
            score = _cosine_similarity(query_vector, vector)
            if score > best_score:
                best_score = score
                best = resume
        return best


class GeneralStrategy:
    """Keyword-overlap fallback: the most JD keywords in the label wins."""

    async def select(self, job_description: str, resumes: tuple[Resume, ...]) -> Resume | None:
        """Return the resume with the most keyword overlap, or None if empty."""
        if not resumes:
            return None
        jd_tokens = frozenset(KEYWORD_NORMALIZER.tokens(job_description))
        best: Resume | None = None
        best_score = -1
        for resume in resumes:
            score = len(jd_tokens & frozenset(KEYWORD_NORMALIZER.tokens(resume.label)))
            if score > best_score:
                best_score = score
                best = resume
        return best


class RoleFamilyStrategy:
    """Scores role-family overlap: backend, frontend, data, devops."""

    async def select(self, job_description: str, resumes: tuple[Resume, ...]) -> Resume | None:
        """Return the resume in the JD's role family, or None if empty."""
        if not resumes:
            return None
        jd_hits = _family_hits(frozenset(KEYWORD_NORMALIZER.tokens(job_description)))
        best: Resume | None = None
        best_score = -1
        for resume in resumes:
            resume_hits = _family_hits(frozenset(KEYWORD_NORMALIZER.tokens(resume.label)))
            score = _family_score(jd_hits, resume_hits)
            if score > best_score:
                best_score = score
                best = resume
        return best


#: Role families as keyword sets. A token belongs to at most one family;
#: ambiguous tokens stay out so a family match is a real signal.
_ROLE_FAMILIES: dict[str, frozenset[str]] = {
    "backend": frozenset(
        {
            "backend",
            "server",
            "api",
            "database",
            "sql",
            "python",
            "java",
            "kotlin",
            "go",
            "rust",
            "node",
            "microservice",
            "microservices",
            "rest",
            "graphql",
            "cache",
            "queue",
        }
    ),
    "frontend": frozenset(
        {
            "frontend",
            "front",
            "ui",
            "ux",
            "javascript",
            "typescript",
            "react",
            "vue",
            "angular",
            "css",
            "html",
            "design",
            "accessibility",
            "responsive",
        }
    ),
    "data": frozenset(
        {
            "data",
            "analytics",
            "analyst",
            "ml",
            "machine",
            "learning",
            "ai",
            "pipeline",
            "etl",
            "warehouse",
            "statistics",
            "statistical",
            "model",
            "models",
        }
    ),
    "devops": frozenset(
        {
            "devops",
            "infrastructure",
            "infra",
            "cloud",
            "kubernetes",
            "docker",
            "ci",
            "cd",
            "deploy",
            "deployment",
            "terraform",
            "sre",
            "monitoring",
            "observability",
            "linux",
        }
    ),
}


def _family_hits(tokens: frozenset[str]) -> dict[str, int]:
    """Per-family count of how many family keywords `tokens` contain."""
    hits: dict[str, int] = {}
    for family, keywords in _ROLE_FAMILIES.items():
        count = len(tokens & keywords)
        if count:
            hits[family] = count
    return hits


def _family_score(jd_hits: dict[str, int], resume_hits: dict[str, int]) -> int:
    """Dot product of per-family hit counts: shared families, weighted."""
    return sum(count * resume_hits.get(family, 0) for family, count in jd_hits.items())


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    """Cosine similarity in ``[-1, 1]``; a zero vector scores 0."""
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


__all__ = ["BestMatchStrategy", "GeneralStrategy", "RoleFamilyStrategy"]
