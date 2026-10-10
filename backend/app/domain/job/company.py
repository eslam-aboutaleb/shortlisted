"""Company normalisation (spec §9).

Two spellings of one employer must always produce one key, and two
different employers must never produce the same key. The key is a
projection: NFKD fold, diacritics stripped, case folded, punctuation
and whitespace removed, and trailing tokens stripped in two tiers.
Legal wrappers (`Inc.`, `LLC`, `S.A.`) are dropped unconditionally
because they carry no identity; business descriptors (`Technologies`,
`Services`, `Group`) are dropped only while a token that names an
employer rather than a category survives below them, so "Acme
Services" and "Acme" share one key while "Data Services", "Data
Group" and "Data" keep three.

The registry layers user-editable aliases and parent/subsidiary
relations on top of the key. The match modes are deliberately
orthogonal: a parent relation never implies a subsidiary relation
and vice versa, so a subsidiary is excluded only when the
`subsidiary` mode says so (spec §9).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from enum import StrEnum
from typing import Final

from app.domain.common.errors import PermanentError

#: Jurisdictional wrappers: `Inc.`, `LLC`, `GmbH`, `S.A.`, `Pty Ltd`.
#: They carry no identity, so "Acme Inc." and "Acme" are one employer
#: and a trailing run of them is always strippable - including the
#: degenerate case where the whole name is nothing but a wrapper
#: (": Inc" folds to "inc", which must reduce to "" like ":" does).
_LEGAL_TOKENS: Final[frozenset[str]] = frozenset(
    {
        "inc",
        "llc",
        "ltd",
        "limited",
        "plc",
        "gmbh",
        "ag",
        "ab",
        "asa",
        "oyj",
        "oy",
        "jsc",
        "bhd",
        "tbk",
        "pt",
        "kg",
        "se",
        "sc",
        "sl",
        "slu",
        "sro",
        "kft",
        "doo",
        "eurl",
        "sas",
        "sasu",
        "sarl",
        "srl",
        "bv",
        "nv",
        "sa",
        "corp",
        "corporation",
        "co",
        "company",
        # Constituent tokens of multi-word legal forms:
        # "S. de R.L.", "S.p.A.", "S.A.", "Pty Ltd", "Sdn Bhd", "de CV".
        "s",
        "p",
        "a",
        "r",
        "l",
        "de",
        "cv",
        "pty",
        "sdn",
    }
)

#: Business descriptors. Unlike a legal wrapper these are often the
#: distinctive half of a name, so they are dropped from the tail only
#: when a token that names an employer rather than a category survives
#: below them: "Acme Services" and "Acme" are one employer, while
#: "Data Services" and "Data Group" are two.
_DESCRIPTOR_TOKENS: Final[frozenset[str]] = frozenset(
    {
        "technologies",
        "enterprises",
        "industries",
        "consulting",
        "solutions",
        "services",
        "ventures",
        "partners",
        "capital",
        "holdings",
        "software",
        "group",
        "labs",
    }
)

#: Category words that name a kind of business rather than a brand. A
#: name built only from them - "Data Services", "Tech Group" - has no
#: distinctive token, so nothing is stripped and the whole name stays in
#: the key instead of collapsing onto its head word. The list is a
#: documented heuristic, not an exhaustive lexicon: an unlisted word
#: simply keeps its descriptor, which is the safe direction.
_GENERIC_HEAD_WORDS: Final[frozenset[str]] = frozenset(
    {
        "data",
        "tech",
        "digital",
        "cloud",
        "cyber",
        "ai",
        "analytics",
        "insights",
        "systems",
        "media",
        "global",
        "it",
        "network",
        "security",
    }
)

#: Everything that describes a category rather than an employer.
_DESCRIPTIVE_TOKENS: Final[frozenset[str]] = _DESCRIPTOR_TOKENS | _GENERIC_HEAD_WORDS

_PUNCT_RE: Final[re.Pattern[str]] = re.compile(r"[^\w\s]", flags=re.UNICODE)
_WHITESPACE_RE: Final[re.Pattern[str]] = re.compile(r"\s+")


def _fold(name: str) -> str:
    """NFKD fold: diacritics out, case down, punctuation to whitespace."""
    folded = unicodedata.normalize("NFKD", name).casefold()
    stripped = "".join(ch for ch in folded if not unicodedata.combining(ch))
    no_punct = _PUNCT_RE.sub(" ", stripped)
    return _WHITESPACE_RE.sub(" ", no_punct).strip()


def _strip_tail(tokens: list[str]) -> list[str]:
    """Drop the trailing tokens that name no employer.

    A legal wrapper goes whenever one remains after it. A business
    descriptor goes only while a token naming an employer rather than a
    category survives below it: "Acme Services" keeps nothing, while
    "Data Services" keeps both words. The two rules interleave because
    removing a descriptor can expose a wrapper, and removing a wrapper
    can expose a descriptor ("Acme Technologies Inc.").
    """
    stripped = list(tokens)
    while len(stripped) > 1 and (
        stripped[-1] in _LEGAL_TOKENS
        or (
            stripped[-1] in _DESCRIPTOR_TOKENS
            and any(token not in _DESCRIPTIVE_TOKENS for token in stripped[:-1])
        )
    ):
        stripped.pop()
    return stripped


def company_key(name: str) -> str:
    """The dedup key for a company name.

    Stripping is token-wise and ordered:

    1. A trailing legal wrapper (`Inc.`, `LLC`, `S.A.`) is dropped,
       repeatedly, because it carries no identity at all.
    2. A trailing business descriptor (`Technologies`, `Services`,
       `Group`) is dropped only while a token naming an employer rather
       than a category survives below it.
    3. What remains is joined without whitespace or punctuation, which
       makes it safe as a hash input, and a key that names no employer
       at all (a single wrapper or descriptor) reduces to "".

    Step 2 is what keeps "Data Services", "Data Group" and "Data" three
    different employers; without it they all stripped down to "data",
    and a company-level exclude of one hit all three. A name that is
    nothing but wrappers still reduces to "", so the projection stays
    idempotent.
    """
    tokens = _fold(name).split()
    if not tokens:
        return ""
    key = "".join(_strip_tail(tokens))
    # A name that reduced to a single wrapper or descriptor names no
    # employer and reduces to "", exactly as ": Inc" and ":" both do.
    # The joined form is checked, not the token list, because the
    # space-free key can be a wrapper even when the folded form was not
    # ("c o" folds to "c o" but keys to "co").
    if key in _LEGAL_TOKENS or key in _DESCRIPTOR_TOKENS:
        return ""
    return key


class MatchMode(StrEnum):
    """How far a company match reaches (spec §9).

    The modes are orthogonal: `parent` walks the parent chain upward,
    `subsidiary` walks the subsidiary tree downward, and neither
    implies the other.
    """

    EXACT = "exact"
    NORMALIZED = "normalized"
    PARENT = "parent"
    SUBSIDIARY = "subsidiary"


class CompanyRegistry:
    """User-editable alias/parent/subsidiary registry.

    Entries are keyed by `company_key`, so "Google LLC" and "google"
    are the same registry entry. Relations are stored as edges and
    walked with a visited set, so a cyclic or self-referential
    registry cannot loop.
    """

    def __init__(self, entries: Sequence[tuple[str, str, str]] | None = None) -> None:
        # alias key -> canonical key
        self._aliases: dict[str, str] = {}
        # child key -> parent keys
        self._parent_edges: dict[str, set[str]] = {}
        # parent key -> subsidiary keys
        self._subsidiary_edges: dict[str, set[str]] = {}
        for kind, first, second in entries or ():
            if kind == "alias":
                self.add_alias(first, second)
            elif kind == "parent":
                self.add_parent(first, second)
            elif kind == "subsidiary":
                self.add_subsidiary(first, second)
            else:
                raise PermanentError(
                    f"unknown registry entry kind {kind!r}: "
                    "expected 'alias', 'parent' or 'subsidiary'"
                )

    def add_alias(self, alias: str, canonical: str) -> None:
        """Register `alias` as another spelling of `canonical`."""
        self._aliases[company_key(alias)] = company_key(canonical)

    def add_parent(self, parent: str, child: str) -> None:
        """Register `parent` as a parent company of `child`."""
        self._parent_edges.setdefault(company_key(child), set()).add(company_key(parent))

    def add_subsidiary(self, parent: str, subsidiary: str) -> None:
        """Register `subsidiary` as a subsidiary of `parent`."""
        self._subsidiary_edges.setdefault(company_key(parent), set()).add(company_key(subsidiary))

    def resolve(self, key: str) -> str:
        """Follow alias chains to the canonical key, cycle-safe."""
        seen: set[str] = set()
        current = key
        while current in self._aliases and current not in seen:
            seen.add(current)
            current = self._aliases[current]
        return current

    def matches(self, a: str, b: str, *, mode: MatchMode = MatchMode.NORMALIZED) -> bool:
        """Whether `a` and `b` are the same employer under `mode`."""
        if mode is MatchMode.EXACT:
            return a.strip() == b.strip()
        left = self.resolve(company_key(a))
        right = self.resolve(company_key(b))
        if left == right:
            return True
        if mode is MatchMode.NORMALIZED:
            return False
        if mode is MatchMode.PARENT:
            return left in self._ancestors(right)
        if mode is MatchMode.SUBSIDIARY:
            return left in self._descendants(right)
        raise PermanentError(f"unknown match mode {mode!r}")

    def _ancestors(self, key: str) -> set[str]:
        """Every parent up the chain, cycle-safe."""
        found: set[str] = set()
        stack = [key]
        while stack:
            current = stack.pop()
            for parent in self._parent_edges.get(current, ()):
                if parent not in found:
                    found.add(parent)
                    stack.append(parent)
        return found

    def _descendants(self, key: str) -> set[str]:
        """Every subsidiary down the tree, cycle-safe."""
        found: set[str] = set()
        stack = [key]
        while stack:
            current = stack.pop()
            for subsidiary in self._subsidiary_edges.get(current, ()):
                if subsidiary not in found:
                    found.add(subsidiary)
                    stack.append(subsidiary)
        return found


class CompanyNormalizer:
    """Normalises company names, delegating registry decisions.

    `normalize` resolves aliases so a posting from an alias and one
    from the canonical name dedup to the same employer.
    """

    def __init__(self, registry: CompanyRegistry | None = None) -> None:
        self._registry = registry if registry is not None else CompanyRegistry()

    @property
    def registry(self) -> CompanyRegistry:
        return self._registry

    def normalize(self, name: str) -> str:
        """The canonical dedup key, aliases resolved."""
        return self._registry.resolve(company_key(name))

    def matches(self, a: str, b: str, *, mode: MatchMode = MatchMode.NORMALIZED) -> bool:
        return self._registry.matches(a, b, mode=mode)


__all__ = [
    "CompanyNormalizer",
    "CompanyRegistry",
    "MatchMode",
    "company_key",
]
