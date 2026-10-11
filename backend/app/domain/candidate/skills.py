"""Skill taxonomy and normalisation.

The taxonomy is the shared vocabulary between the CV, the job
description and the match scorer. Two rules make it safe:

* **Both forms are kept.** The raw string the candidate wrote is
  stored next to the canonical token, so a reviewer can see what was
  actually said and a later taxonomy version can re-map history.
* **Unknown is a proposal, not a drop.** A skill outside the taxonomy
  becomes a `SkillProposal` for the review list. Silently dropping it
  would hide real experience; silently inventing a canonical form
  would fabricate a claim.

The map is versioned: bump `SKILL_TAXONOMY_VERSION` when the taxonomy
changes, and stored facts keep the version they were normalised with.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Final, Literal

from app.domain.common.errors import PermanentError

#: Bump when `SKILL_TAXONOMY` or `SKILL_ALIASES` changes. Stored on
#: every normalised skill so a taxonomy migration can re-run.
SKILL_TAXONOMY_VERSION: Final[int] = 1

#: Canonical skills. Lower-case, hyphenated, stable identifiers.
SKILL_TAXONOMY: Final[frozenset[str]] = frozenset(
    {
        # Languages
        "python",
        "javascript",
        "typescript",
        "java",
        "kotlin",
        "scala",
        "go",
        "rust",
        "c",
        "c++",
        "c#",
        "ruby",
        "php",
        "swift",
        "r",
        "haskell",
        "elixir",
        "erlang",
        "lua",
        "perl",
        "shell",
        "sql",
        "graphql",
        "bash",
        # Python ecosystem
        "fastapi",
        "django",
        "flask",
        "pydantic",
        "sqlalchemy",
        "celery",
        "pytest",
        "pandas",
        "numpy",
        "scipy",
        "scikit-learn",
        "pytorch",
        "tensorflow",
        "keras",
        "langchain",
        "llama-index",
        "openai",
        "anthropic",
        # JS/TS ecosystem
        "react",
        "next.js",
        "vue",
        "svelte",
        "angular",
        "node.js",
        "express",
        "nestjs",
        "tailwind-css",
        # Data / infra
        "postgresql",
        "redis",
        "mongodb",
        "mysql",
        "elasticsearch",
        "kafka",
        "rabbitmq",
        "docker",
        "kubernetes",
        "terraform",
        "aws",
        "google-cloud-platform",
        "azure",
        "github-actions",
        "gitlab-ci",
        "linux",
        "nginx",
        # ML / AI
        "machine-learning",
        "deep-learning",
        "nlp",
        "computer-vision",
        "rag",
        "llm",
        "embeddings",
        "vector-search",
        "fine-tuning",
        "prompt-engineering",
        "agents",
        "evaluation",
        # Practices
        "git",
        "ci-cd",
        "tdd",
        "rest-api",
        "microservices",
        "event-driven",
        "system-design",
        "observability",
    }
)

#: Alias -> canonical. Keys are lower-case and punctuation-folded; the
#: normaliser folds input the same way before lookup, so "React.js",
#: "reactjs" and "React JS" all resolve.
SKILL_ALIASES: Final[dict[str, str]] = {
    # Python
    "python3": "python",
    "py": "python",
    "fast api": "fastapi",
    "pydantic v2": "pydantic",
    "gpt": "openai",
    "openai api": "openai",
    "claude": "anthropic",
    "anthropic api": "anthropic",
    "lang chain": "langchain",
    "llamaindex": "llama-index",
    # JS/TS
    "reactjs": "react",
    "react.js": "react",
    "react js": "react",
    "nextjs": "next.js",
    "next": "next.js",
    "node": "node.js",
    "nodejs": "node.js",
    "ts": "typescript",
    "tailwind": "tailwind-css",
    # Data / infra
    "postgres": "postgresql",
    "psql": "postgresql",
    "gcp": "google-cloud-platform",
    "google cloud": "google-cloud-platform",
    "gc": "google-cloud-platform",
    "amazon web services": "aws",
    "amazon": "aws",
    "k8s": "kubernetes",
    "gh actions": "github-actions",
    "github": "git",
    # ML / AI
    "ml": "machine-learning",
    "ai": "machine-learning",
    "artificial intelligence": "machine-learning",
    "retrieval augmented generation": "rag",
    "large language model": "llm",
    "llms": "llm",
    "vector db": "vector-search",
    "vector database": "vector-search",
    "prompting": "prompt-engineering",
    "agentic": "agents",
    "agent": "agents",
    # Practices
    "continuous integration": "ci-cd",
    "continuous deployment": "ci-cd",
    "test driven development": "tdd",
}


def _fold(value: str) -> str:
    """Fold a skill mention to its lookup key.

    Case-fold, strip punctuation, collapse whitespace. "React.js" and
    "react js" must produce the same key, so punctuation becomes a
    space before collapsing.
    """
    import re

    folded = value.strip().casefold()
    folded = re.sub(r"[^\w\s+#.-]+", " ", folded)
    folded = re.sub(r"\s+", " ", folded).strip()
    return folded


def canonical_skill(raw: str) -> str | None:
    """Resolve a raw skill mention to its canonical token.

    Returns `None` for anything the taxonomy does not know. `None` is
    the honest answer: the caller decides whether to propose it for
    review, and a wrong canonical form would be a fabricated claim.
    """
    if not raw or not raw.strip():
        return None
    folded = _fold(raw)
    if folded in SKILL_TAXONOMY:
        return folded
    # Multi-word canonical names ("machine-learning") are stored
    # hyphenated; a mention may arrive with spaces.
    hyphenated = folded.replace(" ", "-")
    if hyphenated in SKILL_TAXONOMY:
        return hyphenated
    return SKILL_ALIASES.get(folded) or SKILL_ALIASES.get(hyphenated)


def is_known_skill(canonical: str) -> bool:
    """Whether a canonical token is in the taxonomy."""
    return canonical in SKILL_TAXONOMY


@dataclass(frozen=True, slots=True)
class SkillProposal:
    """A skill the taxonomy does not know, queued for review.

    Spec §40 (engineering): missing skills route to a review list
    rather than being silently invented. The proposal carries the raw
    mention and why it was not resolved, so a human can map it or
    dismiss it.
    """

    raw: str
    reason: str

    @property
    def folded(self) -> str:
        return _fold(self.raw)


@dataclass(frozen=True, slots=True)
class NormalizedSkill:
    """One skill, raw and canonical, with its taxonomy version."""

    raw: str
    canonical: str | None
    is_known: bool
    taxonomy_version: int = SKILL_TAXONOMY_VERSION

    @property
    def display(self) -> str:
        return self.canonical or self.raw


class SkillCategory(StrEnum):
    """Where a skill sits in the candidate's toolkit.

    The split mirrors how job descriptions are written: a
    posting asks for a language, a framework built on it, or
    a tool that uses both, and the three are not
    interchangeable when scoring a match.
    """

    LANGUAGE = "language"
    FRAMEWORK = "framework"
    LIBRARY = "library"
    TOOL = "tool"
    PLATFORM = "platform"
    PRACTICE = "practice"
    DOMAIN = "domain"


#: Proficiency is self-reported. A model may not promote a
#: candidate to a level the CV does not state.
SkillProficiency = Literal["beginner", "intermediate", "advanced", "expert"]

_SKILL_PROFICIENCY: Final[frozenset[str]] = frozenset(
    {"beginner", "intermediate", "advanced", "expert"}
)


@dataclass(frozen=True, slots=True)
class Skill:
    """A canonical skill with its category and proficiency.

    `frameworks` records what the skill was used with ("python"
    with "django"), because a posting asking for "Python + Django"
    is a different claim from "Python + Flask".
    """

    name: str
    category: SkillCategory
    proficiency: SkillProficiency = "intermediate"
    frameworks: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise PermanentError("a skill must have a name")
        if self.proficiency not in _SKILL_PROFICIENCY:
            raise PermanentError(
                f"unknown proficiency {self.proficiency!r}",
                details={"name": self.name},
            )


class SkillNormalizer:
    """Maps raw skill mentions onto the canonical taxonomy.

    Stateless and deterministic: the same mention always resolves to
    the same canonical token, which is what makes stored facts
    comparable across a CV and a job description.
    """

    def normalize(self, raw: str) -> NormalizedSkill:
        cleaned = (raw or "").strip()
        canonical = canonical_skill(cleaned)
        return NormalizedSkill(
            raw=cleaned,
            canonical=canonical,
            is_known=canonical is not None,
        )

    def normalize_many(self, raws: list[str] | tuple[str, ...] | set[str]) -> list[NormalizedSkill]:
        """Normalise a collection, preserving first-seen order."""
        seen: set[str] = set()
        results: list[NormalizedSkill] = []
        for raw in raws:
            result = self.normalize(raw)
            key = result.canonical or _fold(result.raw)
            if key in seen:
                continue
            seen.add(key)
            results.append(result)
        return results

    def propose(self, result: NormalizedSkill) -> SkillProposal | None:
        """A review proposal for an unknown skill, or `None`."""
        if result.is_known:
            return None
        return SkillProposal(
            raw=result.raw,
            reason=(
                f"{result.raw!r} is not in the taxonomy "
                f"(version {SKILL_TAXONOMY_VERSION}); map it or dismiss it"
            ),
        )

    def proposals(self, results: list[NormalizedSkill]) -> list[SkillProposal]:
        """Proposals for every unknown skill in `results`."""
        return [p for p in (self.propose(r) for r in results) if p is not None]


__all__ = [
    "SKILL_ALIASES",
    "SKILL_TAXONOMY",
    "SKILL_TAXONOMY_VERSION",
    "NormalizedSkill",
    "Skill",
    "SkillCategory",
    "SkillNormalizer",
    "SkillProficiency",
    "SkillProposal",
    "canonical_skill",
    "is_known_skill",
]
