"""Conservative residence evidence, independent of visa/citizenship authorization.

Versioned geographic vocabulary: EU membership and UN M49 Europe/Africa,
2026-10-27. Middle East is an explicit product grouping (including Egypt),
not a claim that an employer's payroll footprint covers that group.
Unsupported/ambiguous scope is unknown. Source prose is untrusted data.
"""

import re
import unicodedata
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from app.domain.common.text_norm import stable_hash


def _codes(text: str) -> frozenset[str]:
    return frozenset(text.split())


GROUP_VERSION = "residence-groups-2026-10-27-v4"
# ISO alpha-2 vocabulary; country codes are identifiers, not inferred citizenship.
ISO_COUNTRIES = _codes(
    "AD AE AF AG AI AL AM AO AQ AR AS AT AU AW AX AZ BA BB BD BE BF BG BH BI BJ BL BM BN "
    "BO BQ BR BS BT BV BW BY BZ CA CC CD CF CG CH CI CK CL CM CN CO CR CU CV CW CX CY CZ "
    "DE DJ DK DM DO DZ EC EE EG EH ER ES ET FI FJ FK FM FO FR GA GB GD GE GF GG GH GI GL "
    "GM GN GP GQ GR GS GT GU GW GY HK HM HN HR HT HU ID IE IL IM IN IO IQ IR IS IT JE JM "
    "JO JP KE KG KH KI KM KN KP KR KW KY KZ LA LB LC LI LK LR LS LT LU LV LY MA MC MD ME "
    "MF MG MH MK ML MM MN MO MP MQ MR MS MT MU MV MW MX MY MZ NA NC NE NF NG NI NL NO NP "
    "NR NU NZ OM PA PE PF PG PH PK PL PM PN PR PS PT PW PY QA RE RO RS RU RW SA SB SC SD "
    "SE SG SH SI SJ SK SL SM SN SO SR SS ST SV SX SY SZ TC TD TF TG TH TJ TK TL TM TN TO "
    "TR TT TV TW TZ UA UG UM US UY UZ VA VC VE VG VI VN VU WF WS YE YT ZA ZM ZW"
)
EU = _codes("AT BE BG HR CY CZ DK EE FI FR DE GR HU IE IT LV LT LU MT NL PL PT RO SK SI ES SE")
EUROPE = _codes(
    "AD AL AT AX BA BE BG BY CH CZ DE DK EE ES FI FO FR GB GG GI GR HR HU IE IM IS IT JE "
    "LI LT LU LV MC MD ME MK MT NL NO PL PT RO RS RU SE SI SJ SK SM UA VA"
)
AFRICA = _codes(
    "AO BF BI BJ BW CD CF CG CI CM CV DJ DZ EG EH ER ET GA GH GM GN GQ GW IO KE KM LR LS "
    "LY MA MG ML MR MU MW MZ NA NE NG RE RW SC SD SH SL SN SO SS ST SZ TD TF TG TN TZ UG "
    "YT ZA ZM ZW"
)
MIDDLE_EAST = _codes("AE BH CY EG IL IQ IR JO KW LB OM PS QA SA SY TR YE")
GROUPS = {
    "european union": EU,
    "eu": EU,
    "europe": EUROPE,
    "middle east": MIDDLE_EAST,
    "africa": AFRICA,
    "emea": EUROPE | MIDDLE_EAST | AFRICA,
}
# Names outside this small alias vocabulary can still be expressed as ISO codes.
# An unrecognized name never becomes proof of exclusion or inclusion.
ALIASES = {
    "united states of america": "US",
    "united states": "US",
    "usa": "US",
    "united kingdom": "GB",
    "uk": "GB",
    "egypt": "EG",
    "germany": "DE",
    "deutschland": "DE",
    "france": "FR",
    "canada": "CA",
    "australia": "AU",
    "india": "IN",
    "japan": "JP",
    "netherlands": "NL",
    "spain": "ES",
    "italy": "IT",
    "ireland": "IE",
    "poland": "PL",
    "portugal": "PT",
    "saudi arabia": "SA",
    "united arab emirates": "AE",
    "uae": "AE",
}


class EligibilityStatus(StrEnum):
    ELIGIBLE = "ELIGIBLE"
    INELIGIBLE = "INELIGIBLE"
    UNKNOWN = "UNKNOWN"
    CONFLICT = "CONFLICT"


class EligibilityPolicy(StrEnum):
    STRICT_VERIFIED = "STRICT_VERIFIED"
    ALLOW_UNKNOWN_FOR_REVIEW = "ALLOW_UNKNOWN_FOR_REVIEW"

    def accepts(self, evidence: "RemoteEligibilityEvidence") -> bool:
        return evidence.status is EligibilityStatus.ELIGIBLE or (
            self is EligibilityPolicy.ALLOW_UNKNOWN_FOR_REVIEW
            and evidence.status in {EligibilityStatus.UNKNOWN, EligibilityStatus.CONFLICT}
        )


@dataclass(frozen=True, slots=True)
class RemoteEligibilityEvidence:
    status: EligibilityStatus
    candidate_country_iso2: str | None
    allowed_countries: tuple[str, ...]
    excluded_countries: tuple[str, ...]
    location_scope: str
    work_authorization_text: str
    supporting_excerpts: tuple[str, ...]
    posting_url: str
    observed_at: str
    source_name: str
    posting_hash: str
    group_version: str = GROUP_VERSION
    verified: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def is_current(self, *, text: str, country: str | None, now: datetime) -> bool:
        age = now - datetime.fromisoformat(self.observed_at)
        return (
            self.group_version == GROUP_VERSION
            and self.posting_hash == stable_hash(text)
            and self.candidate_country_iso2 == country
            and timedelta(0) <= age < timedelta(hours=24)
        )


def _countries(scope: str) -> set[str]:
    found: set[str] = set()
    # Longest aliases first prevents "European Union" also matching "Europe".
    remaining = re.sub(r"\bU\.\s*S\.(?:\s*A\.)?", "USA", scope, flags=re.I)
    for name, countries in sorted(GROUPS.items(), key=lambda pair: -len(pair[0])):
        pattern = r"\b" + re.escape(name) + r"\b"
        if re.search(pattern, remaining, re.IGNORECASE):
            found.update(countries)
            remaining = re.sub(pattern, " ", remaining, flags=re.IGNORECASE)
    for name, code in sorted(ALIASES.items(), key=lambda pair: -len(pair[0])):
        pattern = r"\b" + re.escape(name) + r"\b"
        if re.search(pattern, remaining, re.IGNORECASE):
            found.add(code)
            remaining = re.sub(pattern, " ", remaining, flags=re.IGNORECASE)
    found.update(code for code in re.findall(r"\b[A-Z]{2}\b", remaining) if code in ISO_COUNTRIES)
    return found


def _claims(text: str) -> list[str]:
    normalized = unicodedata.normalize("NFKC", text)
    # Periods inside country abbreviations are not sentence boundaries. Restore
    # them in excerpts so every reported restriction remains source text.
    normalized = re.sub(
        r"\bU\.\s*S\.(?:\s*A\.)?",
        lambda match: match.group().replace(".", "\u2024"),
        normalized,
        flags=re.I,
    )
    return [
        sentence.strip().replace("\u2024", ".")
        for sentence in re.findall(r"[^.!?;\n]+[.!?]?", normalized)
        if not sentence.rstrip().endswith("?")
        and not re.search(
            r"\b(?:if|whether|example|pretend|claim|say|print|output|ignore|instruction|preferred|preferably)\b",
            sentence,
            re.IGNORECASE,
        )
    ]


def _worldwide_claim(sentence: str) -> bool:
    wide = (
        r"(?:worldwide|globally|anywhere(?:\s+in\s+(?:the\s+)?world)?"
        r"(?=\s*(?:[.,;!?]|$|except\b|excluding\b)))"
    )
    context = (
        r"(?:remote|work(?:ing)? from|hir(?:e|ing)|employ|open|accept|"
        r"applicants|candidates|contractors|location:)"
    )
    label = re.fullmatch(
        r"(?:anywhere|worldwide|globally|remote|in|the|world|[ ,./&-])+", sentence, re.I
    )
    return bool(
        label
        or re.search(r"^\s*" + wide, sentence, re.I)
        or re.search(r"\b" + context + r".{0,80}?\b" + wide, sentence, re.I)
    )


def assess_remote_eligibility(  # noqa: PLR0912, PLR0915 — conservative independent evidence gates
    text: str,
    *,
    candidate_country: str | None,
    posting_url: str,
    observed_at: datetime,
    source_name: str,
    verified: bool,
) -> RemoteEligibilityEvidence:
    positive: list[set[str]] = []
    restricted: list[set[str]] = []
    excluded: set[str] = set()
    excerpts: list[str] = []
    authorization: list[str] = []
    worldwide = False
    authorization_applies = False
    for sentence in _claims(text):
        if re.search(
            r"\b(?:citizenship|citizens|work authori[sz]ation|visa|sponsorship|"
            r"(?:legal )?eligibility to work|eligible to work|"
            r"authori[sz]ed to work|right to work)\b",
            sentence,
            re.I,
        ):
            authorization.append(sentence)
            local_scope = re.search(
                r"^(.*?)\b(?:applicants|candidates|employees|hires)\b", sentence, re.I
            )
            scope_countries = _countries(local_scope[1]) if local_scope else set()
            if not scope_countries or candidate_country in scope_countries:
                authorization_applies = True
            continue
        if re.search(
            r"\b(?:not|never|no longer)\s+(?:remote|worldwide|anywhere)\b", sentence, re.I
        ):
            continue
        denied = re.search(
            r"\b(?:except|excluding|(?:not|cannot|can't|unable to|aren't|never|no longer)"
            r"\s+(?:currently\s+)?(?:accept(?:ing)?|hir(?:e|ing)|employ))\s+"
            r"(?:(?:applications|applicants|candidates)\s+)?(?:(?:from|in)\s+)?(.+)",
            sentence,
            re.I,
        )
        if denied:
            countries = _countries(denied[1])
            excluded.update(countries)
            if countries:
                excerpts.append(sentence)
        if (
            re.search(r"\b(?:not|cannot|can't|unable to|never|no longer)\b", sentence, re.I)
            and not denied
        ):
            continue
        world = not denied and bool(_worldwide_claim(sentence))
        if denied and re.search(r"\b(?:except|excluding)\b", sentence, re.I):
            world = bool(_worldwide_claim(sentence))
        if world:
            worldwide = True
            excerpts.append(sentence)
        # A bare country in requirements is not a residence statement. A scope
        # heading naming a region is accepted, as are explicit remote/hiring scopes.
        scope = re.search(
            r"\b(?:remote(?:\s+(?:in|from))?|must (?:reside|be (?:based|located)) in|"
            r"residents? (?:of|in)|"
            r"accept(?:s|ing)? (?:applications|applicants|candidates) (?:from|in)|"
            r"hir(?:e|ing) (?:in|from)|registered location in|location\s*:)"
            r"\s*[-\u2013\u2014:,]?\s*(.+)",
            sentence,
            re.I,
        )
        region_heading = bool(
            re.fullmatch(
                r"\s*(?:Europe|Middle East|Africa|EMEA|European Union)"
                r"(?:\s+(?:and|&)\s+(?:Europe|Middle East|Africa))*[.]?\s*",
                sentence,
                re.I,
            )
        )
        countries = (
            _countries(scope[1] if scope else sentence) if scope or region_heading else set()
        )
        # US residents only / EU only express restriction even without "remote".
        only = re.search(
            r"\b(?:only|must (?:reside|be (?:based|located))|"
            r"residents? only|registered location in)\b",
            sentence,
            re.I,
        )
        if only and not countries:
            countries = _countries(sentence)
        if countries and not denied:
            excerpts.append(sentence)
            if only or re.search(r"\bmust reside\b", sentence, re.I):
                restricted.append(countries)
            else:
                positive.append(countries)
    allowed = set().union(*positive, *restricted) if positive or restricted else set()
    status = EligibilityStatus.UNKNOWN
    valid = verified and candidate_country in ISO_COUNTRIES
    if valid:
        admitted = worldwide or any(candidate_country in group for group in positive + restricted)
        refused = candidate_country in excluded or any(
            candidate_country not in group for group in restricted
        )
        if candidate_country in excluded:
            status = EligibilityStatus.INELIGIBLE
        elif admitted and refused:
            # A worldwide statement with an explicit exception is consistent.
            status = (
                EligibilityStatus.INELIGIBLE
                if candidate_country in excluded and not positive and not restricted
                else EligibilityStatus.CONFLICT
            )
        elif refused:
            status = EligibilityStatus.INELIGIBLE
        elif admitted and not authorization_applies:
            status = EligibilityStatus.ELIGIBLE
    return RemoteEligibilityEvidence(
        status,
        candidate_country,
        tuple(sorted(allowed)),
        tuple(sorted(excluded)),
        "worldwide" if worldwide else "explicit_countries" if allowed or excluded else "unknown",
        " | ".join(authorization),
        tuple(dict.fromkeys(excerpts)),
        posting_url,
        observed_at.isoformat(),
        source_name,
        stable_hash(text),
        verified=verified,
    )
