"""Ask a model for the neighbouring titles of a role the families do not know.

The role families are free, deterministic and always on. They cannot know
every job title, so an optional, opt-in step asks the configured model for the
titles a person would expect beside the one they typed. It is off unless the
caller turns it on, and it never runs without a model, so a keyless user still
gets the families.

A model answer is untrusted text. Every title is checked before it is used:
one line, short, plain, and it must name a role rather than describe one. A
failure of any kind leaves the stated roles exactly as they were: a search
must not depend on a model being reachable.
"""

from __future__ import annotations

from typing import Any, Final

from app.domain.ports import LLMMessage, LLMProvider, LLMRequest

#: The prompt version recorded with every call, so a change is visible in the
#: budget ledger and in the answer audit.
PROMPT_VERSION: Final[str] = "role-expansion-v1"

#: How many neighbouring titles one role may contribute.
MAX_EXPANDED_TITLES: Final[int] = 8

#: How long a returned title may be. A title is a phrase; anything longer is a
#: description, and a description is not a job title.
MAX_TITLE_CHARS: Final[int] = 80

#: How many words a returned title may have. "Forward Deployed Engineer" is a
#: title; "Engineer who will work across the whole stack" is a description.
MAX_TITLE_WORDS: Final[int] = 8

_RESPONSE_SCHEMA: Final[dict[str, Any]] = {
    "type": "object",
    "properties": {
        "titles": {
            "type": "array",
            "items": {"type": "string", "maxLength": MAX_TITLE_CHARS},
            "maxItems": MAX_EXPANDED_TITLES,
        }
    },
    "required": ["titles"],
    "additionalProperties": False,
}

_PROMPT: Final[str] = (
    "A candidate is searching for jobs with the title {role!r}. "
    "List the job titles a person with that role would also accept, as a job "
    "board shows them: neighbouring titles, not descriptions. Answer with the "
    "titles only, one per entry, at most {limit}."
)


async def expand_role_titles(
    llm: LLMProvider, role: str, *, limit: int = MAX_EXPANDED_TITLES
) -> tuple[str, ...]:
    """The neighbouring titles a model offers for one role, cleaned and bounded."""
    request = LLMRequest(
        purpose="role_expansion",
        messages=[LLMMessage(role="user", content=_PROMPT.format(role=role, limit=limit))],
        prompt_version=PROMPT_VERSION,
        response_schema=_RESPONSE_SCHEMA,
        max_tokens=300,
        temperature=0,
    )
    response = await llm.complete_structured(request, _RESPONSE_SCHEMA)
    offered = (response.parsed or {}).get("titles") or []
    return clean_titles(offered, limit=limit)


def clean_titles(values: Any, *, limit: int = MAX_EXPANDED_TITLES) -> tuple[str, ...]:
    """Keep the answers that read as job titles, in the order the model gave them."""
    kept: list[str] = []
    seen: set[str] = set()
    for value in values if isinstance(values, list) else ():
        if not isinstance(value, str):
            continue
        title = " ".join(value.split())
        if not title or len(title) > MAX_TITLE_CHARS:
            continue
        if len(title.split()) > MAX_TITLE_WORDS:
            continue
        if any(marker in title for marker in ("<", ">", "{", "}")):
            continue
        if title.casefold() in seen:
            continue
        seen.add(title.casefold())
        kept.append(title)
        if len(kept) == limit:
            break
    return tuple(kept)
