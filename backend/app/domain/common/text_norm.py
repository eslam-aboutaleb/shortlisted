"""Text normalisation and fingerprinting.

The job pipeline depends on one property above all others: normalising twice
must equal normalising once (idempotence). Without it, every re-import of the
same posting computes a different fingerprint, dedup silently fails, and the
dashboard fills with duplicates. `hypothesis` asserts this directly in
`tests/unit/domain/test_text_normalizer.py`.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from enum import StrEnum

# Format and zero-width characters that carry no textual meaning. They must be
# removed *before* tokenisation: left in place they split a word in two, which
# silently degrades keyword retrieval and lets an obfuscated posting evade
# deduplication. Written as explicit escapes, never literal characters: a literal
# "؜-‏" is the RANGE U+061C-U+200F, which erases every Arabic,
# Devanagari, Thai, Tibetan, Georgian and Cherokee character - all non-Latin
# postings would collapse to the same empty fingerprint.
#   U+00AD soft hyphen, U+061C Arabic letter mark, U+200B..U+200F zero-width
#   and directional marks, U+202A..U+202E bidi overrides, U+2060..U+2064,
#   U+FEFF BOM, U+FFA0 halfwidth hangul filler.
_INVISIBLE_RE = re.compile("[\u00ad\u061c\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff\uffa0]")
_PUNCT_RE = re.compile(r"[^\w\s]", flags=re.UNICODE)
_WHITESPACE_RE = re.compile(r"\s+")
# Split on a non-alphanumeric boundary; a hyphen is not a word boundary because
# "full-stack" and "full stack" must normalise identically.
_TOKEN_SPLIT_RE = re.compile(r"[^\w]+", flags=re.UNICODE)

_STOPWORDS = frozenset(
    [
        "a",
        "an",
        "the",
        "and",
        "or",
        "but",
        "if",
        "then",
        "than",
        "that",
        "this",
        "these",
        "those",
        "of",
        "in",
        "on",
        "at",
        "to",
        "for",
        "with",
        "from",
        "by",
        "as",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "being",
        "do",
        "does",
        "did",
        "will",
        "would",
        "shall",
        "should",
        "can",
        "could",
        "may",
        "might",
        "must",
        "we",
        "you",
        "your",
        "our",
        "their",
        "it",
        "its",
        "his",
        "her",
        "they",
        "them",
    ]
)

# Corporate suffixes: dropping them makes "Acme Inc." and "Acme" the same
# employer, which is what dedup needs.
_COMPANY_SUFFIXES = re.compile(
    r"[,\s]+(inc|inc\.|llc|ltd|ltd\.|limited|plc|gmbh|ag|bv|nv|sarl|srl|spa|"
    r"corp|corp\.|corporation|co|co\.|company|group|holdings|technologies|"
    r"labs|software|solutions|services)\.?$",
    flags=re.IGNORECASE,
)
_PUNCT_ONLY_RE = re.compile(r"^[^\w]+$", flags=re.UNICODE)


class JobStatus(StrEnum):
    """Lifecycle of a discovered posting."""

    DISCOVERED = "DISCOVERED"
    NORMALIZED = "NORMALIZED"
    ENRICHED = "ENRICHED"
    SCORED = "SCORED"
    SHORTLISTED = "SHORTLISTED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"
    APPLIED = "APPLIED"
    WITHDRAWN = "WITHDRAWN"


class Seniority(StrEnum):
    """Seniority band. Ordering is used for `at_least` comparisons."""

    INTERN = "INTERN"
    ENTRY = "ENTRY"
    JUNIOR = "JUNIOR"
    MID = "MID"
    SENIOR = "SENIOR"
    STAFF = "STAFF"
    PRINCIPAL = "PRINCIPAL"
    LEAD = "LEAD"
    DIRECTOR = "DIRECTOR"
    EXECUTIVE = "EXECUTIVE"
    UNKNOWN = "UNKNOWN"

    @property
    def rank(self) -> int:
        return _SENIORITY_RANK[self]

    def at_least(self, other: Seniority) -> bool:
        """True when self is at or above `other`.

        `UNKNOWN` never satisfies a floor. A posting we could not classify must
        not pass a seniority filter on a guess.
        """
        if self is Seniority.UNKNOWN or other is Seniority.UNKNOWN:
            return False
        return self.rank >= other.rank


_SENIORITY_RANK: dict[Seniority, int] = {
    Seniority.INTERN: 0,
    Seniority.ENTRY: 1,
    Seniority.JUNIOR: 2,
    Seniority.MID: 3,
    Seniority.SENIOR: 4,
    Seniority.LEAD: 5,
    Seniority.STAFF: 6,
    Seniority.PRINCIPAL: 7,
    Seniority.DIRECTOR: 8,
    Seniority.EXECUTIVE: 9,
    Seniority.UNKNOWN: -1,
}

#: Ordered so a scan can match the most specific band first: "senior staff" must
#: not be captured as "senior".
_SENIORITY_PATTERNS: tuple[tuple[Seniority, re.Pattern[str]], ...] = (
    (Seniority.EXECUTIVE, re.compile(r"\b(chief|cto|ceo|cio|cfo|coo|vp|vice\s+president)\b", re.I)),
    (Seniority.DIRECTOR, re.compile(r"\b(director|head\s+of)\b", re.I)),
    (Seniority.PRINCIPAL, re.compile(r"\b(principal|distinguished|fellow)\b", re.I)),
    (Seniority.STAFF, re.compile(r"\bstaff\b", re.I)),
    (Seniority.LEAD, re.compile(r"\b(lead|tech\s+lead|team\s+lead)\b", re.I)),
    (Seniority.SENIOR, re.compile(r"\b(senior|sr\.?)\b", re.I)),
    (Seniority.INTERN, re.compile(r"\b(intern|internship|trainee|apprentice)\b", re.I)),
    (Seniority.JUNIOR, re.compile(r"\b(junior|jr\.?|graduate|entry[\s-]level|associate)\b", re.I)),
    (Seniority.MID, re.compile(r"\b(mid[\s-]?level|intermediate)\b", re.I)),
)


class TextNormalizer:
    """Deterministic text folding for matching, dedup and fingerprinting.

    All methods are pure and idempotent by construction: every step is a
    projection (strip invisibles, fold case, drop punctuation, collapse
    whitespace) and projections applied twice equal projections applied once.
    """

    def __init__(self, *, remove_stopwords: bool = False) -> None:
        self._remove_stopwords = remove_stopwords

    def normalize(self, text: str) -> str:
        """Fold to a canonical comparable form.

        NFKC then casefold handles ligatures, full-width forms and German sharp s.
        Invisible marks are removed *before* casefolding so that zero-width
        joiners cannot split a word.
        """
        if not text:
            return ""
        folded = unicodedata.normalize("NFKC", text)
        folded = _INVISIBLE_RE.sub("", folded)
        folded = folded.casefold()
        folded = _PUNCT_RE.sub(" ", folded)
        return _WHITESPACE_RE.sub(" ", folded).strip()

    def normalize_key(self, text: str) -> str:
        """Normalise to a form suitable for a hash or equality key.

        Drops all whitespace as well as punctuation, so "Acme, Inc." and
        "acme inc" collapse to the same key.
        """
        return self.normalize(text).replace(" ", "")

    def tokens(self, text: str) -> list[str]:
        """Split into ordered, de-duplicated comparable tokens."""
        normalized = self.normalize(text)
        raw = _TOKEN_SPLIT_RE.split(normalized)
        if self._remove_stopwords:
            raw = [t for t in raw if t not in _STOPWORDS]
        # dict preserves insertion order while removing duplicates.
        return list(dict.fromkeys(t for t in raw if t))

    def normalize_company(self, name: str) -> str:
        """Fold a company name to its dedup key, dropping corporate suffixes."""
        folded = _INVISIBLE_RE.sub("", unicodedata.normalize("NFKC", name or ""))
        stripped = _PUNCT_ONLY_RE.sub(" ", folded).strip()
        previous = None
        # Repeat: "Acme Inc. Ltd" needs two passes to reduce to "Acme".
        while stripped and stripped != previous:
            previous = stripped
            stripped = _COMPANY_SUFFIXES.sub("", stripped).strip()
        return self.normalize_key(stripped)

    def detect_seniority(self, text: str) -> Seniority:
        """Best-effort seniority band from a title and description.

        Returns `UNKNOWN` rather than guessing when nothing matches: seniority
        feeds a hard filter, and a false positive there is worse than an
        unknown.
        """
        if not text:
            return Seniority.UNKNOWN
        for seniority, pattern in _SENIORITY_PATTERNS:
            if pattern.search(text):
                return seniority
        return Seniority.UNKNOWN

    def similarity_key(self, *parts: str | None) -> str:
        """Join parts into one canonical key, ignoring absent parts."""
        return "|".join(self.normalize_key(p) for p in parts if p and p.strip())


def stable_hash(*parts: str, length: int = 40) -> str:
    """SHA-256 over NUL-separated parts, hex-truncated to `length`.

    NUL separation prevents the concatenation ambiguity where ("ab", "c") and
    ("a", "bc") would otherwise collide.
    """
    digest = hashlib.sha256()
    for part in parts:
        digest.update(part.encode("utf-8"))
        digest.update(b"\x00")
    return digest.hexdigest()[:length]


#: Process-wide instance for call sites that do not need custom options.
DEFAULT_NORMALIZER = TextNormalizer()
#: Keyword variant used by the keyword side of hybrid retrieval.
KEYWORD_NORMALIZER = TextNormalizer(remove_stopwords=True)


__all__ = [
    "DEFAULT_NORMALIZER",
    "KEYWORD_NORMALIZER",
    "JobStatus",
    "Seniority",
    "TextNormalizer",
    "stable_hash",
]
