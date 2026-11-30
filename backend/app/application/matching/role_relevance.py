"""Whether a posting title is in the neighbourhood of what the candidate asked for.

A technology is not a title phrase. A candidate who asks for Python is looking
for the roles Python is hired for, so a title counts as relevant when it names
the technology, one of the roles that technology stands for (automation,
backend, full stack, AI, data), or a role word the candidate stated. This is
the behaviour a person expects from a job board search: asking for a language
brings back the roles that use it, not only postings that repeat the word in
their title.

A title outside those families still counts when the posting's own
requirements name the technology and the title is a plain engineering role.
That is what keeps "Software Engineer" postings that list Python, while a
"QA Engineer" or an internship stays out however often it names the language.

Nothing here scores fit: the answer is yes or no, and the caller decides what
a yes is worth.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Final

from app.application.job.search_matrix import (
    DEFAULT_ROLE_ALIASES,
    GENERAL_FAMILY,
    ROLE_FAMILIES,
    _family_for,
)
from app.domain.common.text_norm import KEYWORD_NORMALIZER

#: Title words that rule a posting out whatever else it says. These name a
#: different job, not a neighbouring one, and no request makes them a match.
HARD_OFF_TARGET_TITLE_WORDS: Final[frozenset[str]] = frozenset(
    {"intern", "internship", "trainee", "student", "apprentice"}
)

#: Title words that rule a posting out for a request that did not ask for
#: them. Someone searching for a QA role must still find one, so these are
#: only off-target when the title names nothing the candidate asked for.
SOFT_OFF_TARGET_TITLE_WORDS: Final[frozenset[str]] = frozenset(
    {"sales", "solutions", "recruiter", "support", "qa", "quality"}
)

#: The roles a technology is normally hired for, beyond its own name. The list
#: is explicit so a title word never arrives by accident, and it follows what a
#: candidate means by the technology: Python is not only "Python Engineer".
TECHNOLOGY_RELATED_ROLE_WORDS: Final[dict[str, tuple[str, ...]]] = {
    "python": (
        "automation",
        "backend",
        "fullstack",
        "stack",
        "ai",
        "ml",
        "machine",
        "learning",
        "data",
    ),
    "typescript": ("backend", "frontend", "fullstack", "stack", "node"),
    "javascript": ("backend", "frontend", "fullstack", "stack"),
    "node": ("backend", "fullstack", "stack"),
    "react": ("frontend", "fullstack", "stack"),
    "vue": ("frontend",),
    "angular": ("frontend",),
    "java": ("backend",),
    "kotlin": ("backend",),
    "go": ("backend",),
    "rust": ("backend",),
    "sql": ("data", "backend"),
    "postgres": ("data", "backend"),
    "postgresql": ("data", "backend"),
    "aws": ("devops", "backend"),
    "docker": ("devops",),
    "kubernetes": ("devops",),
    "terraform": ("devops",),
    "ml": ("data",),
    "tensorflow": ("data",),
    "pytorch": ("data",),
}

#: Neighbouring titles a stated role brings in when the exact wording has no
#: postings. A person asking for an AI engineer wants the ML engineer and the
#: forward deployed engineer too, the way a job board shows them. Keyed by the
#: role family of the stated role, so this works for any role, not only the
#: ones with a technology word.
FAMILY_NEIGHBOUR_TITLE_WORDS: Final[dict[str, tuple[str, ...]]] = {
    "data": (
        "ml",
        "machine",
        "learning",
        "llm",
        "genai",
        "generative",
        "nlp",
        "vision",
        "deep",
        "neural",
        "applied",
        "inference",
        "forward",
        "deployed",
        "research",
        "scientist",
        "ai",
    ),
    "backend": ("backend", "server", "api", "services", "platform", "fullstack", "stack"),
    "frontend": ("frontend", "front", "ui", "web", "react", "javascript", "typescript"),
    "devops": (
        "devops",
        "sre",
        "reliability",
        "platform",
        "infrastructure",
        "cloud",
        "observability",
    ),
    "mobile": ("mobile", "ios", "android", "swift", "kotlin", "flutter", "react", "app"),
    "security": (
        "security",
        "appsec",
        "infosec",
        "cyber",
        "penetration",
        "vulnerability",
        "threat",
        "iam",
        "soc",
    ),
    "qa": ("qa", "quality", "test", "testing", "sdet", "automation", "regression"),
    "design": ("design", "designer", "ux", "ui", "figma", "prototype", "wireframe", "research"),
    "product": ("product", "owner", "manager", "roadmap", "discovery", "growth"),
}

#: The words that count as evidence in a posting's own requirements when its
#: title is a plain engineering title. Only the words that name the role or its
#: practice: the words every description uses ("data", "model", "system") are
#: left out, or any posting would qualify.
FAMILY_DEMAND_WORDS: Final[dict[str, tuple[str, ...]]] = {
    "data": (
        "ml",
        "machine",
        "learning",
        "llm",
        "genai",
        "nlp",
        "vision",
        "neural",
        "inference",
        "ai",
        "pytorch",
        "tensorflow",
    ),
    "backend": ("backend", "api", "server", "microservice", "microservices", "rest", "graphql"),
    "frontend": ("frontend", "react", "vue", "angular", "css", "ui"),
    "devops": ("devops", "sre", "kubernetes", "terraform", "observability"),
    "mobile": ("ios", "android", "swift", "kotlin", "flutter", "react-native"),
    "security": ("security", "appsec", "infosec", "pentest", "vulnerability", "iam"),
    "qa": ("qa", "testing", "sdet", "automation", "regression"),
    "design": ("figma", "prototype", "wireframe", "usability"),
    "product": ("roadmap", "product", "discovery"),
}

#: Title words that name an engineering role without naming its family, so the
#: requirements have to carry the rest of the evidence.
GENERIC_ENGINEERING_WORDS: Final[frozenset[str]] = frozenset(
    {"engineer", "developer", "scientist", "analyst", "programmer"}
)

#: Words that carry no signal when matching a demand against a posting's own
#: requirements: every posting's description says "engineer" and "remote".
_FILLER_WORDS: Final[frozenset[str]] = frozenset(
    {
        "engineer",
        "engineering",
        "developer",
        "scientist",
        "analyst",
        "programmer",
        "senior",
        "sr",
        "junior",
        "jr",
        "mid",
        "staff",
        "lead",
        "principal",
        "head",
        "remote",
        "hybrid",
        "onsite",
        "job",
        "jobs",
        "role",
        "hiring",
        "the",
        "and",
        "or",
        "for",
        "with",
        "a",
        "an",
        "in",
        "of",
        "at",
        "to",
    }
)

#: Families the shared role keywords do not list, but that a title spells out.
_FAMILY_HINTS: Final[dict[str, str]] = {"reliability": "devops", "sre": "devops"}

_NORMALIZER = KEYWORD_NORMALIZER

#: The shared keyword sets, read once: the title words of a stated role's family.
_ROLE_FAMILY_KEYWORDS: Final[dict[str, frozenset[str]]] = {
    family: frozenset(keywords) for family, keywords in ROLE_FAMILIES.items()
}


def _tokens(value: str) -> frozenset[str]:
    return frozenset(_NORMALIZER.tokens(value))


@dataclass(frozen=True, slots=True)
class QueryRelevance:
    """What the candidate's roles and technologies stand for, in title words.

    `title_words` are the words that make a title relevant on its own;
    `families` are the role families those words belong to, used to decide
    whether a title that names no relevant word is still in scope;
    `demand_words` are the words the posting's requirements must name when the
    title alone is not enough.
    """

    title_words: frozenset[str]
    families: frozenset[str]
    demand_words: frozenset[str]
    #: The families the candidate's own role titles name, as opposed to the
    #: ones their skills imply. A posting in one of these is what they said
    #: they are; the rest is what they can do.
    primary_families: frozenset[str] = frozenset()
    #: The wording a source query can use when the candidate typed none:
    #: their stated roles first, then their technologies.
    phrase: str = ""

    @classmethod
    def build(
        cls,
        *,
        roles: Sequence[str] = (),
        technologies: Sequence[str] = (),
        query: str | None = None,
    ) -> QueryRelevance:
        """Read the stated roles, technologies and free text into title words."""
        title_words: set[str] = set()
        families: set[str] = set()
        primary: set[str] = set()
        demand: set[str] = set()

        for role in (item.strip() for item in roles if item and item.strip()):
            # "Engineer" and "developer" are not role words: every title has
            # one, so carrying them would make every posting a match. The
            # family of the role is read from the whole phrase, though.
            role_tokens = _tokens(role) - _FILLER_WORDS
            title_words |= role_tokens
            demand |= role_tokens
            _add_family(families, role)
            for alias in DEFAULT_ROLE_ALIASES.get(role.casefold(), ()):
                title_words |= _tokens(alias) - _FILLER_WORDS
            # The role's own family and its neighbouring titles, so a stated
            # role still finds the postings that spell it differently.
            family = _family_for(role)
            if family != GENERAL_FAMILY:
                primary.add(family)
                title_words |= _ROLE_FAMILY_KEYWORDS.get(family, frozenset())
                title_words |= set(FAMILY_NEIGHBOUR_TITLE_WORDS.get(family, ()))
                demand |= set(FAMILY_DEMAND_WORDS.get(family, ()))

        for technology in (item.strip() for item in technologies if item and item.strip()):
            technology_tokens = _tokens(technology)
            title_words |= technology_tokens
            demand |= technology_tokens - _FILLER_WORDS
            for token in technology_tokens:
                _add_family(families, token)
            for word in TECHNOLOGY_RELATED_ROLE_WORDS.get(technology.casefold(), ()):
                title_words.add(word)
                _add_family(families, word)

        if query and query.strip():
            query_tokens = _tokens(query) - _FILLER_WORDS
            title_words |= query_tokens
            demand |= query_tokens
            for token in query_tokens:
                _add_family(families, token)

        stated_roles = tuple(item.strip() for item in roles if item and item.strip())
        stated_technologies = tuple(item.strip() for item in technologies if item and item.strip())
        return cls(
            title_words=frozenset(title_words),
            families=frozenset(families),
            demand_words=frozenset(demand),
            primary_families=frozenset(primary),
            phrase=" ".join((*stated_roles, *stated_technologies)) or (query or "").strip(),
        )

    def empty(self) -> bool:
        """Whether the candidate stated nothing that could narrow a title."""
        return not self.title_words and not self.demand_words

    def names_a_role(self, text: str) -> bool:
        """Whether the wording itself names a role or technology the search knows."""
        return bool(_tokens(text) & self.title_words)

    def accepts(self, *, title: str, requirement_words: Iterable[str] = ()) -> bool:
        """Whether the posting may count as a role the candidate asked for."""
        if self.empty():
            return True
        title_tokens = _tokens(title or "")
        if not title_tokens or title_tokens & HARD_OFF_TARGET_TITLE_WORDS:
            return False
        if title_tokens & self.title_words:
            return True
        if title_tokens & SOFT_OFF_TARGET_TITLE_WORDS:
            return False
        if not title_tokens & GENERIC_ENGINEERING_WORDS or not self.demand_words:
            return False
        named = bool(_tokens(" ".join(requirement_words)) & self.demand_words)
        return named and self._title_in_scope(title_tokens)

    def _title_in_scope(self, title_tokens: frozenset[str]) -> bool:
        """Whether a plain engineering title sits in a family the candidate targets.

        A title that names no family at all ("Software Engineer") is in scope:
        it is the generic form of every role, and the requirements already
        named the technology. A title that names another family ("Site
        Reliability Engineer") is not.
        """
        found = {
            family
            for token in title_tokens
            if (family := _FAMILY_HINTS.get(token) or _family_for(token)) != GENERAL_FAMILY
        }
        return not found or bool(found & self.families)


def _add_family(families: set[str], value: str) -> None:
    family = _family_for(value)
    if family != GENERAL_FAMILY:
        families.add(family)
