"""The base ATS adapter: shared extraction and the selector strategy.

Every platform adapter inherits from `BaseATSAdapter`: the generic
form extraction (spec §25) and the selector strategy (spec §94) live
here, so a platform adapter declares only what makes its site
different - URL patterns, selector priority, confirmation markers.

Selector strategy (spec §94), in order:

1. **label-first**: `get_by_label` before any CSS or XPath, because a
   label is the one thing a form author writes *for* the user;
2. the fallback chain: ARIA role → label (partial) → placeholder →
   name attribute → stable id → data-testid;
3. the adapter's centralised platform selectors, then the
   extraction-time selector hint - both through the guard.

The guard rejects deep CSS selectors and absolute XPath before they
reach a page: a selector that depends on document structure breaks
the first time the vendor redesigns a page, and a selector that
silently stops matching is worse than an error.

Every fallback step is logged, so a review can reconstruct why a
field resolved the way it did - or why it was escalated to the user
instead of guessed.

All page interaction goes through the page object the engine passes
in (the `BrowserSession` port's page); this module holds no browser
state of its own.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any, ClassVar
from urllib.parse import urlparse

import structlog
from bs4 import BeautifulSoup
from bs4.element import NavigableString, Tag

from app.domain.ats.form import FieldResolution, ResolutionStrategy
from app.domain.common.errors import PermanentError
from app.domain.ports import (
    ApplicationField,
    ApplicationForm,
    FieldKind,
    InterruptReason,
    ValidationRule,
    ValidationRuleKind,
)

_log = structlog.get_logger()

#: A CSS selector may address at most this many compound selectors.
MAX_SELECTOR_DEPTH = 4

#: Input types that are controls, not fields.
_SKIPPED_INPUT_TYPES = frozenset({"hidden", "submit", "button", "image", "reset"})

#: HTML input type → field kind. `number` and `password` are text
#: controls: the distinction survives in `input_type`, and the kind
#: drives how an answer is filled, not what the answer means.
_INPUT_KINDS: Mapping[str, FieldKind] = {
    "text": FieldKind.TEXT,
    "email": FieldKind.EMAIL,
    "tel": FieldKind.PHONE,
    "url": FieldKind.URL,
    "search": FieldKind.TEXT,
    "number": FieldKind.TEXT,
    "password": FieldKind.TEXT,
    "date": FieldKind.DATE,
    "checkbox": FieldKind.CHECKBOX,
    "radio": FieldKind.RADIO,
    "file": FieldKind.FILE,
}

#: Field kind → implicit ARIA role, for the role-based fallback.
_ROLES: Mapping[FieldKind, str] = {
    FieldKind.TEXT: "textbox",
    FieldKind.EMAIL: "textbox",
    FieldKind.PHONE: "textbox",
    FieldKind.URL: "textbox",
    FieldKind.DATE: "textbox",
    FieldKind.TEXTAREA: "textbox",
    FieldKind.SELECT: "combobox",
    FieldKind.MULTISELECT: "listbox",
    FieldKind.CHECKBOX: "checkbox",
    FieldKind.RADIO: "radio",
    FieldKind.FILE: "button",
}

#: Field kinds filled with a text answer.
_TEXTUAL_KINDS = frozenset(
    {
        FieldKind.TEXT,
        FieldKind.EMAIL,
        FieldKind.PHONE,
        FieldKind.URL,
        FieldKind.DATE,
        FieldKind.TEXTAREA,
    }
)

#: How much a resolution strategy is trusted, for diagnostics.
_CONFIDENCE: Mapping[ResolutionStrategy, float] = {
    ResolutionStrategy.LABEL: 1.0,
    ResolutionStrategy.ARIA_ROLE: 0.95,
    ResolutionStrategy.LABEL_PARTIAL: 0.9,
    ResolutionStrategy.PLACEHOLDER: 0.85,
    ResolutionStrategy.NAME: 0.8,
    ResolutionStrategy.ID: 0.75,
    ResolutionStrategy.TEST_ID: 0.8,
    ResolutionStrategy.AUTOMATION_ID: 0.85,
    ResolutionStrategy.PLATFORM: 0.9,
    ResolutionStrategy.CSS: 0.6,
    ResolutionStrategy.XPATH: 0.5,
}

#: How much a label source is trusted, for the field's confidence.
_LABEL_CONFIDENCE: Mapping[str, float] = {
    "label": 1.0,
    "aria": 1.0,
    "placeholder": 0.9,
    "name": 0.8,
    "id": 0.7,
}

#: Buttons that advance a multi-step form.
_NEXT_RE = re.compile(r"\b(next|continue)\b", re.I)

#: Buttons that submit the final step.
_SUBMIT_RE = re.compile(r"\b(submit|send|apply|complete|finish)\b", re.I)

#: One-time-code inputs, with or without the autocomplete hint.
_CODE_RE = re.compile(r"\b(code|otp|verification)\b", re.I)

#: "We sent you a link" wording: no code input, the email itself is the step.
_EMAIL_LINK_RE = re.compile(
    r"\b(verify|confirm)\b.{0,40}\b(e-?mail|inbox)\b|\blink\b.{0,20}\b(e-?mail|inbox)\b",
    re.I | re.S,
)
#: Money is never part of an application. Card fields end the run.
_CARD_AUTOCOMPLETE = frozenset({"cc-number", "cc-exp", "cc-exp-month", "cc-exp-year", "cc-csc"})
#: A passport or licence upload is a step a human takes on purpose, or not at all.
_ID_DOC_RE = re.compile(
    r"\b(passport|national\s+id|identity\s+(card|document)|driver'?s?\s+licen[cs]e|id\s+card)\b",
    re.I,
)

#: Confirmation pages: the heading says the application arrived,
#: or thanks the candidate.
_CONFIRMATION_RE = re.compile(
    r"\b(application received|submission received|thank you|confirmation)\b"
    r"|\bapplication\b.*\b(submitted|received)\b",
    re.I,
)

#: Signatures of generated ids: long hex or digit runs.
_HEX_RUN_RE = re.compile(r"[0-9a-f]{8,}", re.I)
_DIGIT_RUN_RE = re.compile(r"\d{6,}")


def guard_selector(selector: str) -> str:
    """Refuse fragile selectors before they reach a page (spec §94).

    Deep CSS selectors and absolute XPath are rejected: they depend on
    document structure a vendor can change without notice. A selector
    that silently stops matching fills the wrong control or none at
    all, so refusing it is the correct failure mode.
    """
    if _is_absolute_xpath(selector):
        raise PermanentError(
            "absolute XPath selectors are not allowed",
            details={"selector": selector},
        )
    depth = _selector_depth(selector)
    if depth > MAX_SELECTOR_DEPTH:
        raise PermanentError(
            "deep CSS selectors are not allowed",
            details={"selector": selector, "depth": depth, "max_depth": MAX_SELECTOR_DEPTH},
        )
    return selector


def _is_absolute_xpath(selector: str) -> bool:
    """XPath is absolute when it starts at the document root."""
    return selector.startswith("/") or selector.startswith("(")


def _selector_depth(selector: str) -> int:
    """The number of compound selectors a CSS selector addresses.

    Attribute selectors and quoted strings are stripped first, so a
    value that happens to contain a combinator never counts as
    structure.
    """
    cleaned = re.sub(r"\[[^\]]*\]", "", selector)
    cleaned = re.sub(r'"[^"]*"', "", cleaned)
    cleaned = re.sub(r"'[^']*'", "", cleaned)
    return len([token for token in re.split(r"[\s>+~]+", cleaned) if token])


_PLAIN_ID_RE = re.compile(r"^[A-Za-z_][\w-]*$")


def _id_selector(field_id: str) -> str:
    """`#id` for a plain identifier, an attribute selector for the rest.

    Greenhouse ids such as ``question_123[]_456`` hold brackets, which are
    not valid in a ``#id`` selector.
    """
    if _PLAIN_ID_RE.match(field_id):
        return f"#{field_id}"
    return f"[id={json.dumps(field_id)}]"


def captcha_kind(html: str) -> str | None:
    """``"visible"``, ``"invisible"`` or None for the CAPTCHA a page embeds."""
    soup = BeautifulSoup(html, "html.parser")
    sources = [(_attr(frame, "src") or "") for frame in soup.find_all("iframe")]
    for source in sources:
        if "hcaptcha" in source:
            return "visible"
        if "recaptcha" in source and "size=invisible" not in source and "bframe" not in source:
            return "visible"
    for widget in soup.find_all(attrs={"data-sitekey": True}):
        if (_attr(widget, "data-size") or "").lower() != "invisible":
            return "visible"
    embedded = (
        any("recaptcha" in source for source in sources)
        or bool(soup.find_all(class_=re.compile(r"captcha", re.I)))
        or soup.find(id=re.compile(r"captcha", re.I)) is not None
    )
    return "invisible" if embedded else None


_CHALLENGE_JS = """
() => {
  const out = [];
  for (const f of document.querySelectorAll('iframe')) {
    const src = f.src || '';
    const title = (f.title || '').toLowerCase();
    const isRecaptcha = src.includes('recaptcha') &&
      (src.includes('bframe') || title.includes('challenge'));
    const isHcaptcha = src.includes('hcaptcha') && src.includes('challenge');
    if (!isRecaptcha && !isHcaptcha) continue;
    const r = f.getBoundingClientRect();
    let el = f, shown = r.width > 100 && r.height > 100;
    while (el && shown) {
      const st = getComputedStyle(el);
      if (st.visibility === 'hidden' || st.display === 'none' ||
          parseFloat(st.opacity) === 0) shown = false;
      el = el.parentElement;
    }
    if (shown) out.push(isHcaptcha ? 'hcaptcha' : 'recaptcha');
  }
  return out[0] || null;
}
"""


async def visible_captcha_challenge(page: Any) -> str | None:
    """``"recaptcha"`` or ``"hcaptcha"`` when a challenge is on screen now.

    An invisible, score-based widget keeps its challenge frame hidden and
    shows nothing unless it distrusts the visitor; only a challenge a person
    could actually see (or must solve) counts. Never solves anything.
    """
    try:
        found = await page.evaluate(_CHALLENGE_JS)
    except Exception:
        return None
    return found if found in ("recaptcha", "hcaptcha") else None


def _label_text(label: str) -> str:
    """The label as a page's accessibility tree names the control.

    A visible required marker ("Email*", "Salary *") is drawn beside the
    label text, not inside the control's accessible name, so a lookup that
    keeps it matches nothing.
    """
    return label.rstrip(" *\u00a0") or label


_QUESTION_ID_RE = re.compile(r"^question_\d+(\[\])?(_\d+)?$")


def _is_stable_id(field_id: str) -> bool:
    """A stable id is a human-chosen identifier, not a generated one.

    Vendors like Workday render ids at request time; a selector built
    on one breaks on the next page load. Long hex runs and long digit
    runs are the signature of a generated id.
    """
    if not field_id or len(field_id) > 64:
        return False
    if _QUESTION_ID_RE.match(field_id):
        # Greenhouse numbers each custom question once per posting.
        return True
    return _HEX_RUN_RE.search(field_id) is None and _DIGIT_RUN_RE.search(field_id) is None


def _attr(tag: Tag, name: str) -> str | None:
    """An attribute as a plain string, or None.

    BeautifulSoup types multi-valued attributes (like `class`) as
    lists; a form control's attributes are single-valued, so anything
    that is not a string is treated as absent.
    """
    value = tag.get(name)
    return value if isinstance(value, str) else None


def extract_form_from_html(html: str, *, step_index: int) -> ApplicationForm:
    """Map one page of HTML to an `ApplicationForm` (spec §25).

    Every control in the page's form becomes a field with its full
    metadata: label, placeholder, aria-label, input type, the options
    of its control kind, required status, validation rules, current
    value, section and step number. A control the extractor cannot
    resolve - an unknown input type, or one the page marks as
    unguessable - becomes `UNKNOWN` with `needs_user_review`, never a
    guess.
    """
    soup = BeautifulSoup(html, "html.parser")
    scope = soup.find("form") or soup.body or soup
    fields: list[ApplicationField] = []
    for index, control in enumerate(_controls(scope)):
        group = _radio_group(control, soup)
        if group is not None:
            fields.append(_radio_field(group, soup, step_index=step_index))
        else:
            fields.append(_extract_field(control, soup, step_index=step_index, index=index))
    next_label, submit_label = _button_labels(scope)
    return ApplicationForm(
        step_index=step_index,
        fields=tuple(fields),
        submit_label=submit_label,
        next_label=next_label,
        has_file_input=any(field.kind is FieldKind.FILE for field in fields),
        is_final_step=submit_label is not None and next_label is None,
    )


def _is_focus_shim(tag: Tag) -> bool:
    """An invisible helper input a component library adds beside a control.

    react-select renders a hidden, unfocusable, unnamed ``required`` input
    next to its real control; it is not a question and has no label.
    """
    ident = (_attr(tag, "id") or _attr(tag, "name") or "").lower()
    if ident.startswith(("g-recaptcha-response", "h-captcha-response")):
        # The token a CAPTCHA widget writes for the page itself; not a question.
        return True
    return (
        (_attr(tag, "aria-hidden") or "").lower() == "true"
        and _attr(tag, "tabindex") == "-1"
        and not _attr(tag, "id")
        and not _attr(tag, "name")
    )


def _controls(scope: Tag) -> list[Tag]:
    """Every fillable control in the scope, in document order.

    A radio group is one field, so only the first control of
    a group is kept: the group's remaining controls are its
    options, not separate fields.
    """
    controls: list[Tag] = []
    radio_groups: set[str] = set()
    for tag in scope.find_all(["input", "select", "textarea"]):
        if _is_focus_shim(tag):
            continue
        if tag.name == "input":
            input_type = (_attr(tag, "type") or "text").lower()
            if input_type in _SKIPPED_INPUT_TYPES:
                continue
            if input_type == "radio":
                name = _attr(tag, "name") or ""
                if name:
                    if name in radio_groups:
                        continue
                    radio_groups.add(name)
        controls.append(tag)
    return controls


def _radio_group(tag: Tag, soup: Tag) -> list[Tag] | None:
    """The radio group a control heads, when the group has
    more than one control. A lone radio is its own field."""
    if tag.name != "input" or (_attr(tag, "type") or "").lower() != "radio":
        return None
    name = _attr(tag, "name")
    if not name:
        return None
    group = soup.find_all("input", attrs={"type": "radio", "name": name})
    return group if len(group) > 1 else None


_FORM_CONTROL_WAIT_MS = 10_000
_FORM_SETTLE_WAIT_MS = 4_000


async def _await_form_controls(page: Any) -> None:
    """Best-effort wait for a rendered form control, then network idle."""
    try:
        await page.wait_for_selector(
            "input:not([type=hidden]), textarea, select", timeout=_FORM_CONTROL_WAIT_MS
        )
        await page.wait_for_load_state("networkidle", timeout=_FORM_SETTLE_WAIT_MS)
    except Exception:
        return


_BARE_CONSENT_LABELS = frozenset(
    {"confirm", "yes", "i agree", "agree", "i confirm", "accept", "i accept", "ok", "i consent"}
)


def _checkbox_question(tag: Tag, label: str) -> str:
    """Give a bare option ("Confirm") the question it answers.

    An option that only says "Confirm" or "I agree" means nothing without
    the legend of its fieldset, so the legend becomes the label. A
    self-describing option ("I require visa sponsorship") keeps its own.
    """
    if label.strip(" .*").lower() not in _BARE_CONSENT_LABELS:
        return label
    fieldset = tag.find_parent("fieldset")
    legend = fieldset.find("legend") if fieldset is not None else None
    question = legend.get_text(" ", strip=True) if legend is not None else ""
    return question or label


def _is_required(tag: Tag) -> bool:
    """Whether a control is mandatory.

    Native ``required`` is not the only signal: React-built boards
    (Greenhouse job-boards) mark mandatory inputs with
    ``aria-required="true"`` and no ``required`` attribute.
    """
    if tag.has_attr("required"):
        return True
    if (_attr(tag, "aria-required") or "").strip().lower() == "true":
        return True
    return _entry_title_is_required(tag)


_REQUIRED_CLASS = re.compile(r"(?:^|[_-])required(?:[_-]|$)", re.IGNORECASE)


def _entry_title_is_required(tag: Tag) -> bool:
    """Ashby marks a mandatory question on its title, not on the control.

    The control sits in a field entry (a ``*fieldEntry*`` / ``*field-entry*``
    wrapper) whose title label carries a ``required`` class.
    """
    for parent in tag.parents:
        classes = " ".join(parent.get("class") or []) if hasattr(parent, "get") else ""
        if "fieldentry" in classes.lower().replace("-", ""):
            return any(
                _REQUIRED_CLASS.search(cls)
                for label in parent.find_all("label", recursive=False)
                for cls in (label.get("class") or [])
            ) or any(
                _REQUIRED_CLASS.search(cls)
                for label in parent.find_all("label", limit=1)
                for cls in (label.get("class") or [])
            )
    return False


def _radio_field(group: list[Tag], soup: Tag, *, step_index: int) -> ApplicationField:
    """One field for a whole radio group.

    The group's name is its identity (stable across the
    group's controls), and the enclosing legend - not the
    first option's label - is its label. The field carries
    no single-control selector: filling a radio group
    resolves the *option's* control by the option's label.
    """
    head = group[0]
    name = _attr(head, "name") or ""
    options = tuple(label for label in (_label_for(member, soup)[0] for member in group) if label)
    label, label_source = _group_label(head, soup)
    return ApplicationField(
        field_id=_stable_id(name) or _field_id(head, 0),
        name=name or None,
        label=label,
        kind=FieldKind.RADIO,
        required=any(_is_required(member) for member in group),
        options=options,
        radio_options=options,
        current_value=_current_value(head),
        confidence=_LABEL_CONFIDENCE.get(label_source or "", 0.4),
        page_step=step_index,
        selector=None,
        section=_section_for(head),
        metadata=_metadata_for(head),
    )


def _group_label(tag: Tag, soup: Tag) -> tuple[str, str | None]:
    """A radio group's label: the enclosing legend, or the
    first option's label when the group has no legend."""
    fieldset = tag.find_parent("fieldset")
    if fieldset is not None:
        legend = fieldset.find("legend")
        if legend is not None:
            text = legend.get_text(strip=True)
            if text:
                return text, "label"
        named = _labelled_by(fieldset, soup)
        if named:
            return named, "label"
        # Ashby-style groups: no <legend>, the question is a direct-child
        # <label> that points at no member control.
        member_ids = {
            _attr(member, "id") for member in fieldset.find_all("input") if _attr(member, "id")
        }
        for child in fieldset.find_all("label", recursive=False):
            text = child.get_text(" ", strip=True)
            if text and _attr(child, "for") not in member_ids and child.find("input") is None:
                return text, "label"
    return _label_for(tag, soup)


def _extract_field(tag: Tag, soup: Tag, *, step_index: int, index: int) -> ApplicationField:
    field_id = _field_id(tag, index)
    label, label_source = _label_for(tag, soup)
    kind, input_type = _kind_for(tag)
    if kind is FieldKind.CHECKBOX:
        label = _checkbox_question(tag, label)
    return ApplicationField(
        field_id=field_id,
        name=_attr(tag, "name"),
        label=label,
        placeholder=_attr(tag, "placeholder"),
        aria_label=_attr(tag, "aria-label"),
        input_type=input_type,
        kind=kind,
        required=_is_required(tag),
        options=_options_for(tag, soup),
        current_value=_current_value(tag),
        confidence=_LABEL_CONFIDENCE.get(label_source or "", 0.4),
        page_step=step_index,
        selector=_id_selector(field_id) if _is_stable_id(field_id) else None,
        select_options=_select_options(tag),
        radio_options=_group_options(tag, soup, "radio"),
        checkbox_options=_group_options(tag, soup, "checkbox"),
        validation_rules=_validation_rules(tag),
        section=_section_for(tag),
        metadata=_metadata_for(tag),
    )


_PER_LOAD_PREFIX = re.compile(r"^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}_")


def _stable_id(value: str) -> str:
    """An id without the random per-page-load UUID some boards prefix on it.

    Ashby prefixes radio names and checkbox ids with a fresh UUID on every
    load; an answer keyed to that id would match nothing on the next load,
    which is the load a real submission runs on.
    """
    return _PER_LOAD_PREFIX.sub("", value)


def _field_id(tag: Tag, index: int) -> str:
    """The control's stable identifier: its id, its name, or a
    deterministic synthesis from its position."""
    for attribute in ("id", "name"):
        value = _attr(tag, attribute)
        if value:
            return _stable_id(value)
    label, _ = _label_for(tag, tag.parent if tag.parent is not None else tag)
    slug = re.sub(r"[^a-z0-9]+", "-", label.strip().lower()).strip("-")
    return f"{slug or 'field'}-{index}"


def _visible_text(tag: Tag) -> str:
    """A tag's text without decorative `<svg>` content.

    An icon's `<desc>` fallback ("SVGs not supported by this browser"
    on Workable) is text to a parser and nothing to a person, and it
    would otherwise become part of an option's or a question's label.
    """
    parts = [
        str(piece)
        for piece in tag.descendants
        if isinstance(piece, NavigableString) and piece.find_parent("svg") is None
    ]
    return "".join(parts).strip()


def _labelled_by(tag: Tag, soup: Tag) -> str:
    """The text of the elements `aria-labelledby` names, in order."""
    ids = (_attr(tag, "aria-labelledby") or "").split()
    texts = []
    for element_id in ids:
        target = soup.find(id=element_id)
        if target is not None:
            text = _visible_text(target)
            if text:
                texts.append(text)
    return " ".join(texts)


def _label_for(tag: Tag, soup: Tag) -> tuple[str, str | None]:
    """The control's label and how it was found.

    A `<label for>` is the strongest signal, then a wrapping label,
    then the accessibility and form attributes. The source decides
    the field's confidence: a label the author wrote is trusted, an
    id is not.
    """
    control_id = _attr(tag, "id")
    if control_id:
        for label in soup.find_all("label", attrs={"for": control_id}):
            text = _visible_text(label)
            if text:
                return text, "label"
    wrapping = tag.find_parent("label")
    if wrapping is not None:
        text = _visible_text(wrapping)
        if text:
            return text, "label"
    named = _labelled_by(tag, soup)
    if named:
        return named, "label"
    for attribute, source in (
        ("aria-label", "aria"),
        ("placeholder", "placeholder"),
        ("name", "name"),
        ("id", "id"),
    ):
        value = _attr(tag, attribute)
        if value:
            return value, source
    return "", None


def _kind_for(tag: Tag) -> tuple[FieldKind, str | None]:
    """The control's kind and raw input type.

    A control the page marks `data-mystery` is one the extractor
    must not guess: it stays `UNKNOWN` and is escalated to the user.
    """
    if tag.name == "textarea":
        return FieldKind.TEXTAREA, None
    if tag.name == "select":
        if tag.has_attr("multiple"):
            return FieldKind.MULTISELECT, None
        return FieldKind.SELECT, None
    input_type = (_attr(tag, "type") or "text").lower()
    if _attr(tag, "data-mystery") == "true":
        return FieldKind.UNKNOWN, input_type
    return _INPUT_KINDS.get(input_type, FieldKind.UNKNOWN), input_type


def _select_options(tag: Tag) -> tuple[str, ...]:
    """A select's options. Placeholder options (empty value) are
    presentation, not choices, and are excluded."""
    if tag.name != "select":
        return ()
    return tuple(
        option.get_text(strip=True)
        for option in tag.find_all("option")
        if option.get_text(strip=True) and _attr(option, "value") != ""
    )


def _group_options(tag: Tag, soup: Tag, input_type: str) -> tuple[str, ...]:
    """The labels of every control in a radio or checkbox group.

    A group is the set of controls sharing the control's name; a
    lone checkbox has no group and therefore no options.
    """
    if tag.name != "input" or (_attr(tag, "type") or "").lower() != input_type:
        return ()
    name = _attr(tag, "name")
    if not name:
        return ()
    group = soup.find_all("input", attrs={"type": input_type, "name": name})
    if len(group) < 2:
        return ()
    return tuple(label for label in (_label_for(member, soup)[0] for member in group) if label)


def _options_for(tag: Tag, soup: Tag) -> tuple[str, ...]:
    """The field's options: the select's, or the group's."""
    if tag.name == "select":
        return _select_options(tag)
    if tag.name == "input":
        input_type = (_attr(tag, "type") or "").lower()
        if input_type in ("radio", "checkbox"):
            return _group_options(tag, soup, input_type)
    return ()


def _current_value(tag: Tag) -> str | None:
    """The value the control currently holds, if any."""
    if tag.name == "select":
        for option in tag.find_all("option"):
            if option.has_attr("selected"):
                return option.get_text(strip=True) or None
        return None
    if tag.name == "input" and (_attr(tag, "type") or "").lower() in ("checkbox", "radio"):
        if tag.has_attr("checked"):
            return _attr(tag, "value") or "on"
        return None
    return _attr(tag, "value")


def _validation_rules(tag: Tag) -> tuple[ValidationRule, ...]:
    """The declarative constraints the control carries."""
    rules: list[ValidationRule] = []
    for attribute, kind in (
        ("minlength", ValidationRuleKind.MIN_LENGTH),
        ("maxlength", ValidationRuleKind.MAX_LENGTH),
        ("min", ValidationRuleKind.MIN),
        ("max", ValidationRuleKind.MAX),
        ("pattern", ValidationRuleKind.PATTERN),
    ):
        value = _attr(tag, attribute)
        if value is not None:
            rules.append(ValidationRule(kind=kind, value=value))
    return tuple(rules)


def _section_for(tag: Tag) -> str | None:
    """The fieldset legend the control belongs to, if any."""
    fieldset = tag.find_parent("fieldset")
    if fieldset is None:
        return None
    legend = fieldset.find("legend")
    if legend is None:
        return None
    return legend.get_text(strip=True)


def _metadata_for(tag: Tag) -> dict[str, Any]:
    """The attributes an answerer may need, preserved verbatim."""
    metadata: dict[str, Any] = {}
    for attribute in ("autocomplete", "inputmode", "accept", "aria-describedby"):
        value = _attr(tag, attribute)
        if value is not None:
            metadata[attribute] = value
    # Workday's stable identifier: the automation-id
    # strategy resolves through it.
    automation_id = _attr(tag, "data-automation-id")
    if automation_id is not None:
        metadata["automation_id"] = automation_id
    if tag.name == "select":
        metadata["option_values"] = tuple(
            _attr(option, "value") or "" for option in tag.find_all("option")
        )
    return metadata


def _button_labels(scope: Tag) -> tuple[str | None, str | None]:
    """The `(next, submit)` button labels, in reading order."""
    next_label: str | None = None
    submit_label: str | None = None
    for button in _buttons(scope):
        text = button.get_text(" ", strip=True)
        if next_label is None and _NEXT_RE.search(text):
            next_label = text
        if submit_label is None and _SUBMIT_RE.search(text):
            submit_label = text
    return next_label, submit_label


def _buttons(scope: Tag) -> list[Tag]:
    """Every button in the scope, in document order."""
    buttons: list[Tag] = []
    for tag in scope.find_all(["button", "input"]):
        if tag.name == "button":
            if (_attr(tag, "type") or "submit") in ("submit", "button"):
                buttons.append(tag)
        elif (_attr(tag, "type") or "text").lower() in ("submit", "button"):
            buttons.append(tag)
    return buttons


def _is_application_page(html: str) -> bool:
    soup = BeautifulSoup(html, "html.parser")
    scope = soup.find("form") or soup.body or soup
    return bool(_controls(scope))


def _is_confirmation_page(html: str) -> bool:
    """A confirmation page says so in a heading, or in body text on
    a page that no longer has any form controls."""
    soup = BeautifulSoup(html, "html.parser")
    headings = [heading.get_text(" ", strip=True) for heading in soup.find_all(["h1", "h2", "h3"])]
    if any(_CONFIRMATION_RE.search(heading) for heading in headings):
        return True
    body = soup.body.get_text(" ", strip=True) if soup.body is not None else ""
    scope = soup.find("form") or soup.body or soup
    return bool(_CONFIRMATION_RE.search(body)) and not _controls(scope)


def _detect_wall(soup: Any) -> InterruptReason | None:
    """The non-credential wall this page forces, or None to proceed.

    Read after the credential checks: a page with card fields is not a
    form to fill, a passport upload is not a resume field, and "check
    your inbox" is not a login. Each wall names itself so the resume
    prompt can say exactly what is waiting.
    """
    for tag in soup.find_all("input"):
        autocomplete = (_attr(tag, "autocomplete") or "").lower()
        if autocomplete in _CARD_AUTOCOMPLETE:
            return InterruptReason.PAYMENT_REQUIRED
    for tag in soup.find_all("input", attrs={"type": "file"}):
        label, _ = _label_for(tag, soup)
        if _ID_DOC_RE.search(label):
            return InterruptReason.ID_UPLOAD_REQUIRED
    text = soup.get_text(" ", strip=True)
    if _EMAIL_LINK_RE.search(text) and soup.find("input", attrs={"type": "password"}) is None:
        return InterruptReason.EMAIL_VERIFICATION_REQUIRED
    return None


class BaseATSAdapter:
    """Shared adapter behaviour. Subclasses declare vendor specifics.

    A subclass centralises its vendor knowledge in three class
    attributes (spec §94): `SELECTOR_CHAIN` (which attributes its
    pages maintain, in priority order), `FIELD_SELECTORS` (known
    CSS selectors for semantic field names) and `ids_are_stable`
    (whether the vendor's ids are human-chosen). Everything else -
    extraction, filling, detection - is inherited unchanged.
    """

    name = "ats"
    host_patterns: tuple[str, ...] = ()
    capabilities = frozenset({"fill", "navigate"})

    #: Selector priority. Subclasses reorder to prefer the attribute
    #: their vendor actually maintains.
    SELECTOR_CHAIN: ClassVar[tuple[ResolutionStrategy, ...]] = (
        ResolutionStrategy.LABEL,
        ResolutionStrategy.ARIA_ROLE,
        ResolutionStrategy.LABEL_PARTIAL,
        ResolutionStrategy.PLACEHOLDER,
        ResolutionStrategy.NAME,
        ResolutionStrategy.ID,
        ResolutionStrategy.TEST_ID,
    )

    #: Vendor-specific CSS selectors, centralised here (spec §94).
    #: Keys are semantic field names; every selector passes the guard.
    FIELD_SELECTORS: ClassVar[Mapping[str, str]] = {}

    #: False when the vendor renders ids at request time (Workday):
    #: the ID strategy is then skipped entirely.
    ids_are_stable: ClassVar[bool] = True

    # -- URL handling ------------------------------------------------------

    def can_handle(self, url: str) -> bool:
        """True when the URL's host is one of the adapter's hosts."""
        host = urlparse(url).hostname or ""
        return any(
            host == pattern or host.endswith(f".{pattern}") for pattern in self.host_patterns
        )

    # -- detection ---------------------------------------------------------

    async def detect_application(self, page: Any) -> bool:
        """True when the page holds a form with fillable controls."""
        return _is_application_page(await page.content())

    async def detect_auth_requirement(self, page: Any) -> InterruptReason | None:
        """The interrupt this page forces, or None to proceed.

        A password input means the flow is at a login; a one-time-code
        input - with or without the autocomplete hint - means an OTP.
        """
        soup = BeautifulSoup(await page.content(), "html.parser")
        if soup.find("input", attrs={"type": "password"}) is not None:
            return InterruptReason.LOGIN_REQUIRED
        if soup.find("input", attrs={"autocomplete": "one-time-code"}) is not None:
            return InterruptReason.OTP_REQUIRED
        for tag in soup.find_all("input", attrs={"inputmode": "numeric"}):
            label, _ = _label_for(tag, soup)
            if _CODE_RE.search(label):
                return InterruptReason.OTP_REQUIRED
        return _detect_wall(soup)

    async def detect_captcha(self, page: Any) -> bool:
        """True when the page shows a CAPTCHA challenge a person would have to solve.

        An invisible, score-based widget (reCAPTCHA badge, ``size=invisible``)
        asks nothing of the candidate, so it is not a stop: the form is filled
        and submitted as usual, and only a challenge that actually appears
        halts the run. Visible widgets and hCaptcha do.
        """
        return captcha_kind(await page.content()) == "visible"

    async def detect_submission(self, page: Any) -> bool:
        """True when the page confirms the application was received."""
        return _is_confirmation_page(await page.content())

    # -- extraction --------------------------------------------------------

    async def extract_form(self, page: Any, *, step_index: int) -> ApplicationForm:
        """Map the page's DOM to typed fields (spec §25).

        Single-page-app boards (Ashby, newer Greenhouse) paint the form
        after ``domcontentloaded``; reading the DOM at that moment yields
        an empty form. Wait, bounded, for the first control and for the
        network to settle. A page that never shows a control still gets
        read, so a genuinely empty page reports as empty, not as an error.
        """
        await _await_form_controls(page)
        return extract_form_from_html(await page.content(), step_index=step_index)

    # -- the selector strategy (spec §94) --------------------------------

    async def resolve_field(self, page: Any, field: ApplicationField) -> FieldResolution:
        """Resolve one field to a page control, recording every step.

        Asynchronous because the count that decides whether a strategy hit is
        a Playwright coroutine: a resolver that asked a real page
        synchronously would fall through every strategy and report a field as
        unresolved.
        """
        resolution, _ = await self._resolve(page, field)
        return resolution

    async def _resolve(self, page: Any, field: ApplicationField) -> tuple[FieldResolution, Any]:
        """The selector strategy: the chain, then the guarded fallbacks."""
        attempts: list[ResolutionStrategy] = []
        for strategy in self.SELECTOR_CHAIN:
            probe = self._probe(page, strategy, field)
            if probe is None:
                continue
            attempts.append(strategy)
            locator, description = probe
            if await locator.count() == 1:
                return self._resolved(field, strategy, description, attempts), locator
            _log.info(
                "ats.selector.fallback",
                field_id=field.field_id,
                strategy=strategy.value,
                selector=description,
            )
        for key in (field.name, field.field_id):
            if not key or key not in self.FIELD_SELECTORS:
                continue
            attempts.append(ResolutionStrategy.PLATFORM)
            selector = guard_selector(self.FIELD_SELECTORS[key])
            locator = page.locator(selector)
            if await locator.count() == 1:
                return (
                    self._resolved(field, ResolutionStrategy.PLATFORM, selector, attempts),
                    locator,
                )
            _log.info(
                "ats.selector.fallback",
                field_id=field.field_id,
                strategy=ResolutionStrategy.PLATFORM.value,
                selector=selector,
            )
            break
        if field.selector and not field.selector.startswith("#"):
            strategy = (
                ResolutionStrategy.XPATH
                if _is_absolute_xpath(field.selector) or field.selector.startswith(".//")
                else ResolutionStrategy.CSS
            )
            attempts.append(strategy)
            selector = guard_selector(field.selector)
            locator = page.locator(selector)
            if await locator.count() == 1:
                return self._resolved(field, strategy, selector, attempts), locator
            _log.info(
                "ats.selector.fallback",
                field_id=field.field_id,
                strategy=strategy.value,
                selector=selector,
            )
        _log.info(
            "ats.selector.unresolved",
            field_id=field.field_id,
            attempts=[attempt.value for attempt in attempts],
        )
        return (
            FieldResolution(field_id=field.field_id, resolved=False, attempts=tuple(attempts)),
            None,
        )

    def _probe(
        self, page: Any, strategy: ResolutionStrategy, field: ApplicationField
    ) -> tuple[Any, str] | None:
        """One chain step: `(locator, description)`, or None when the
        strategy does not apply to this field."""
        probe: tuple[Any, str] | None = None
        if strategy is ResolutionStrategy.LABEL:
            text = _label_text(field.label)
            probe = (page.get_by_label(text), f"get_by_label({text!r})")
        elif strategy is ResolutionStrategy.ARIA_ROLE:
            role = _ROLES.get(field.kind)
            if role is not None:
                probe = (page.get_by_role(role), f"get_by_role({role!r})")
        elif strategy is ResolutionStrategy.LABEL_PARTIAL:
            text = _label_text(field.label)
            probe = (
                page.get_by_label(text, exact=False),
                f"get_by_label({text!r}, exact=False)",
            )
        elif strategy is ResolutionStrategy.PLACEHOLDER and field.placeholder:
            probe = (
                page.get_by_placeholder(field.placeholder),
                f"get_by_placeholder({field.placeholder!r})",
            )
        elif strategy is ResolutionStrategy.NAME and field.name:
            selector = f"[name={json.dumps(field.name)}]"
            probe = (page.locator(selector), selector)
        elif (
            strategy is ResolutionStrategy.ID
            and self.ids_are_stable
            and _is_stable_id(field.field_id)
        ):
            selector = _id_selector(field.field_id)
            probe = (page.locator(selector), selector)
        elif strategy is ResolutionStrategy.TEST_ID:
            probe = (
                page.get_by_test_id(field.field_id),
                f"get_by_test_id({field.field_id!r})",
            )
        elif strategy is ResolutionStrategy.AUTOMATION_ID:
            automation_id = field.metadata.get("automation_id")
            if not isinstance(automation_id, str) or not automation_id:
                return None
            selector = f"[data-automation-id='{automation_id}']"
            probe = (page.locator(selector), selector)
        return probe

    def _resolved(
        self,
        field: ApplicationField,
        strategy: ResolutionStrategy,
        selector: str,
        attempts: list[ResolutionStrategy],
    ) -> FieldResolution:
        resolution = FieldResolution(
            field_id=field.field_id,
            resolved=True,
            strategy=strategy,
            selector=selector,
            confidence=_CONFIDENCE.get(strategy, 0.5),
            attempts=tuple(attempts),
        )
        _log.info(
            "ats.selector.resolved",
            field_id=field.field_id,
            strategy=strategy.value,
            selector=selector,
        )
        return resolution

    # -- filling -----------------------------------------------------------

    async def fill_field(self, page: Any, field: ApplicationField, answer: str) -> None:
        """Fill one field with a prevalidated answer.

        The dispatch is on the field's kind: textual controls are
        filled, selects are chosen, checkboxes and radios are toggled.
        An `UNKNOWN` field is never guessed, and a `FILE` field is
        never filled here - the engine attaches a stored resume
        through the `BrowserSession` port, because the caller never
        supplies a filesystem path.
        """
        if field.kind is FieldKind.FILE:
            raise PermanentError(
                "file fields are filled through the BrowserSession resume upload",
                details={"field_id": field.field_id},
            )
        if field.kind is FieldKind.RADIO and field.radio_options:
            await _fill_radio(page, field, answer)
            return
        resolution, locator = await self._resolve(page, field)
        if locator is None:
            raise PermanentError(
                f"no selector resolved for field {field.field_id!r}",
                details={
                    "field_id": field.field_id,
                    "attempts": [attempt.value for attempt in resolution.attempts],
                },
            )
        await _fill_locator(locator, field, answer)

    async def fill_unresolved(self, page: Any, field: ApplicationField, answer: str) -> None:
        """Fill a control the extractor could not classify.

        `fill_field` dispatches on the field's kind, and an `UNKNOWN`
        kind is refused there because the engine would be guessing how
        to fill the control. A field the candidate answered by name is
        not a guess: the pause showed them this control's label, they
        chose the words, and the walk resolved the control's selector.
        Their answer is typed into it directly - and a control that
        turns out not to hold text fails here, loudly, rather than
        silently receiving a value it cannot keep.
        """
        resolution, locator = await self._resolve(page, field)
        if locator is None:
            raise PermanentError(
                f"no selector resolved for field {field.field_id!r}",
                details={
                    "field_id": field.field_id,
                    "attempts": [attempt.value for attempt in resolution.attempts],
                },
            )
        await locator.fill(answer)

    async def navigate_next(self, page: Any) -> bool:
        """Click the form's next button. False when there is none."""
        soup = BeautifulSoup(await page.content(), "html.parser")
        scope = soup.find("form") or soup.body or soup
        for button in _buttons(scope):
            text = button.get_text(" ", strip=True)
            if not _NEXT_RE.search(text):
                continue
            locator = page.get_by_role("button", name=text)
            if await locator.count() > 0:
                await locator.click()
                return True
        return False

    async def submit(self, page: Any) -> bool:
        """Click the form's submit control. False when there is none."""
        soup = BeautifulSoup(await page.content(), "html.parser")
        scope = soup.find("form") or soup.body or soup
        for button in _buttons(scope):
            text = button.get_text(" ", strip=True)
            if not _SUBMIT_RE.search(text):
                continue
            locator = page.get_by_role("button", name=text)
            if await locator.count() > 0:
                await locator.click()
                return True
        return False

    # -- account creation --------------------------------------------------

    async def signup_form(self, page: Any) -> ApplicationForm | None:
        """The page's plain email signup form, or None when there is none.

        "Plain" is the whole design: an email input, at most one password
        input, and nothing else required. OAuth buttons, phone fields,
        CAPTCHA-laden flows and anything that wants a document are not
        plain, and a form that is not plain is a wall, not a form.
        """
        soup = BeautifulSoup(await page.content(), "html.parser")
        form = soup.find("form")
        if form is None:
            return None
        emails = form.find_all("input", attrs={"type": "email"})
        passwords = form.find_all("input", attrs={"type": "password"})
        if len(emails) != 1 or len(passwords) > 1:
            return None
        fields: list[ApplicationField] = []
        for tag in form.find_all(["input", "select", "textarea"]):
            kind = (_attr(tag, "type") or "text").lower()
            if kind in {"hidden", "submit", "button", "checkbox"}:
                continue
            label, _ = _label_for(tag, soup)
            required = tag.has_attr("required")
            if required and kind not in {"email", "password"}:
                return None
            fields.append(
                ApplicationField(
                    field_id=_attr(tag, "id") or _attr(tag, "name") or f"field-{len(fields)}",
                    label=label or kind,
                    kind=FieldKind.TEXT,
                    required=required,
                    input_type=kind,
                )
            )
        scope = form
        button = next(
            (b.get_text(" ", strip=True) for b in _buttons(scope) if b.get_text(" ", strip=True)),
            "",
        )
        return ApplicationForm(fields=tuple(fields), submit_label=button, has_file_input=False)

    async def signup(self, page: Any, *, email: str, password: str) -> bool:
        """Fill and submit the plain signup form. False when there is none.

        The caller's credentials come from wherever the candidate keeps
        them; the adapter's job is only to type them into the two fields
        a plain form has and click its button.
        """
        form = await self.signup_form(page)
        if form is None:
            return False
        for field in form.fields:
            answer = email if field.input_type == "email" else password
            await self.fill_field(page, field, answer)
        if form.submit_label:
            locator = page.get_by_role("button", name=form.submit_label)
            if await locator.count() > 0:
                await locator.click()
                return True
        return False

    async def captcha_challenge(self, page: Any) -> str | None:
        """The visible CAPTCHA challenge on screen, or None."""
        return await visible_captcha_challenge(page)

    async def confirmation_text(self, page: Any) -> str:
        """The confirmation message the page shows, or ''."""
        soup = BeautifulSoup(await page.content(), "html.parser")
        for heading in soup.find_all(["h1", "h2", "h3"]):
            text = heading.get_text(" ", strip=True)
            if _CONFIRMATION_RE.search(text):
                return text
        body = soup.body.get_text(" ", strip=True) if soup.body is not None else ""
        match = _CONFIRMATION_RE.search(body)
        return body[match.start() : match.end() + 80].strip() if match else ""


async def _fill_combobox(locator: Any, answer: str) -> None:
    """Type into an autocomplete and pick the suggestion that names the answer.

    Typed text alone is not a value: the widget only accepts a chosen option,
    so a suggestion whose text contains the answer's first part is clicked.
    No matching suggestion is an error, never a guess at another option.
    """
    page = locator.page
    await locator.click()
    await locator.fill("")
    await locator.press_sequentially(answer.split(",")[0].strip(), delay=40)
    options = page.get_by_role("option")
    wanted = answer.split(",")[0].strip().lower()
    try:
        await options.first.wait_for(state="visible", timeout=8_000)
    except Exception as error:
        raise PermanentError(
            f"no suggestion appeared for {answer!r}", details={"answer": answer}
        ) from error
    texts = [(await options.nth(i).inner_text()).strip() for i in range(await options.count())]
    full = answer.strip().lower()
    pick = next((i for i, t in enumerate(texts) if t.lower() == full), None)
    if pick is None:
        pick = next((i for i, t in enumerate(texts) if wanted in t.lower()), None)
    if pick is None:
        raise PermanentError(
            f"no suggestion matches {answer!r}", details={"suggestions": texts[:8]}
        )
    await options.nth(pick).click()


async def _fill_locator(locator: Any, field: ApplicationField, answer: str) -> None:
    """Fill one resolved locator, dispatching on the field's kind."""
    kind = field.kind
    if kind in _TEXTUAL_KINDS:
        if (await locator.get_attribute("role") or "").lower() == "combobox":
            await _fill_combobox(locator, answer)
        else:
            await locator.fill(answer)
    elif kind in (FieldKind.SELECT, FieldKind.MULTISELECT):
        await locator.select_option(answer)
    elif kind in (FieldKind.CHECKBOX, FieldKind.RADIO):
        if _is_truthy(answer):
            await locator.check()
        else:
            await locator.uncheck()
    else:
        raise PermanentError(
            f"cannot fill a {kind.value} field with a text answer",
            details={"field_id": field.field_id, "kind": kind.value},
        )


async def _radio_label(radio: Any) -> str:
    """The accessible name of one radio input: its label, else its value."""
    return str(
        await radio.evaluate(
            "el => el.labels && el.labels.length "
            "? el.labels[0].textContent.trim() "
            ": (el.getAttribute('aria-label') || el.value || '')"
        )
        or ""
    )


async def _fill_radio(page: Any, field: ApplicationField, answer: str) -> None:
    """Fill a radio group: the answer names an option, and the option's
    own control inside this group is what gets checked.

    Scoping matters: an option label like "Email" can also label a text
    field on the same form, and Yes/No groups repeat their labels across
    questions. Checking the wrong control sends the wrong answer to an
    employer, so the search stays inside the group the extractor named,
    and any ambiguity is refused rather than guessed.
    """
    wanted = answer.strip().lower()
    if field.name:
        grouped = page.locator(f'input[type="radio"][name="{field.name}"]')
        count = await grouped.count()
        if count:
            matches = []
            for index in range(count):
                radio = grouped.nth(index)
                label = (await _radio_label(radio)).strip().lower()
                value = (await radio.get_attribute("value") or "").strip().lower()
                if wanted in (label, value):
                    matches.append(radio)
            if len(matches) == 1:
                await matches[0].check()
                return
            raise PermanentError(
                f"{answer!r} matches {len(matches)} options of field {field.field_id!r}"
                if matches
                else f"{answer!r} is not an option of field {field.field_id!r}",
                details={
                    "field_id": field.field_id,
                    "options": list(field.radio_options),
                },
            )
    locator = page.get_by_role("radio", name=answer)
    count = await locator.count()
    if count != 1:
        raise PermanentError(
            f"{answer!r} matches {count} radio controls on the page; "
            f"refusing to guess for field {field.field_id!r}"
            if count
            else f"{answer!r} is not an option of field {field.field_id!r}",
            details={
                "field_id": field.field_id,
                "options": list(field.radio_options),
            },
        )
    await locator.check()


def _is_truthy(answer: str) -> bool:
    return answer.strip().lower() in ("yes", "true", "1", "on", "y", "t")


__all__ = [
    "MAX_SELECTOR_DEPTH",
    "BaseATSAdapter",
    "extract_form_from_html",
    "guard_selector",
    "visible_captcha_challenge",
]
