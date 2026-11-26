"""Property-based tests for URL canonicalization (spec §3.4).

`test_fingerprint.py` asserts the URL shapes a human thought of. This
file asserts the rules `canonicalize_url` states in its own docstring,
over URLs nobody thought of, because canonicalization is the dedup key:
"two postings that differ only in tracking or case are the same job", and
the same property in reverse - a canonical form that quietly drops
something that *is* identity - silently merges two different jobs into one
application.

The rules, from the module docstring:

* tracking parameters are dropped, the remaining query is sorted, the
  host and scheme are lower-cased, trailing slashes and the fragment are
  removed, and a URL without a scheme is treated as HTTPS;
* canonicalizing twice equals canonicalizing once, so a re-import never
  computes a different fingerprint (`text_norm`'s docstring makes the
  same argument about the normalizer);
* the canonical form never loses an identity query parameter, and the
  only parameter it ever drops is one whose lower-cased name is in
  `TRACKING_PARAMS`;
* the canonical form re-parses to the same components it was built from,
  with no fragment, a lower-cased scheme and host, and no trailing slash
  on the path.

Where the module deliberately stops is encoded rather than wished away:
a trailing dot on the host is *not* folded and an IPv6 literal is not
re-compressed, so those are pinned as documented limitations instead of
being asserted as equivalences the module never promised.

One rule is violated today. `urlsplit` raises `ValueError` on a
malformed IPv6 bracket, and `canonicalize_url` does not catch it, so a
posting whose source hands over `https://[oops` takes down
`JobFingerprint.compute` - the ingestion path that its own docstring
calls "best-effort and total". It is recorded as a strict xfail with the
minimized example so the gate stays green while the defect stays
visible; fixing the module fails the test.

`deadline=None` because a 200 ms/example default makes a property suite
flaky on a loaded machine. `derandomize=True` with `database=None`
makes every run identical and writes nothing to `.hypothesis/`. No
health check is suppressed in this file.
"""

from __future__ import annotations

from urllib.parse import parse_qsl, urlencode, urlsplit

import pytest
from hypothesis import Phase, given, settings
from hypothesis import strategies as st

from app.domain.job.fingerprint import TRACKING_PARAMS, JobFingerprint, canonicalize_url

# `Phase.explain` is dropped on the xfail property for the same reason
# as in `test_salary_parser_properties.py`: pytest's assertion-rewriting
# explainer costs seconds per falsifying property, and the minimized
# example is pinned deterministically in its own test.
_GIVEN = settings(
    max_examples=100,
    deadline=None,
    derandomize=True,
    database=None,
)
_GIVEN_XFAIL = settings(
    max_examples=40,
    deadline=None,
    derandomize=True,
    database=None,
    phases=(Phase.generate, Phase.shrink),
)

pytestmark = pytest.mark.unit

#: Hosts: labels, mixed case, punycode, an optional trailing dot (which
#: the module does not fold - see the pinned test), an optional port.
_LABEL = st.text(
    alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-",
    min_size=1,
    max_size=8,
)

_TLD = st.sampled_from(["com", "org", "net", "io", "co.uk", "de", "dev", "jobs"])

_host = st.builds(
    lambda labels, tld: ".".join([*labels, tld]),
    st.lists(_LABEL, min_size=1, max_size=2),
    _TLD,
)

#: A path built from characters RFC 3986 allows unescaped in `pchar`
#: plus "/" and "%", so percent-encoding and non-ASCII both appear. A raw
#: "?" would start a query and a raw "#" a fragment, so neither is in the
#: alphabet - the boundary is the URL syntax's job, not this suite's.
_PATH_SEGMENT = st.text(
    alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._~!$&'()*+,;=:@/%\u00e9\u4e2d",
    min_size=1,
    max_size=12,
)
_path = st.lists(_PATH_SEGMENT, min_size=1, max_size=3).map(
    lambda segments: "/" + "/".join(segments)
)

#: Query parameters, including repeated keys, blank values, non-ASCII
#: values and values that need percent-encoding.
_IDENTITY_KEY = st.text(
    alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-",
    min_size=1,
    max_size=8,
).filter(lambda key: key.lower() not in TRACKING_PARAMS)

_IDENTITY_VALUE = st.text(
    alphabet="abcdefghijklmnopqrstuvwxyz0123456789 .+&=%\u00e9\u4e2d",
    min_size=0,
    max_size=10,
)

_TRACKING_KEY = st.sampled_from(sorted(TRACKING_PARAMS))

_pairs = st.lists(
    st.tuples(
        st.one_of(_IDENTITY_KEY, _TRACKING_KEY),
        _IDENTITY_VALUE,
    ),
    min_size=0,
    max_size=4,
)

_SCHEME = st.sampled_from(["https", "http", "HTTPS", "Http"])
_PORT = st.sampled_from(["", ":443", ":8080", ":8443"])


def _build(scheme: str, host: str, path: str, pairs: list[tuple[str, str]]) -> str:
    query = urlencode(pairs, doseq=True)
    return f"{scheme}://{host}{path}" + (f"?{query}" if query else "")


_urls = st.builds(_build, _SCHEME, _host, _path, _pairs)


def _query_pairs(url: str) -> list[tuple[str, str]]:
    return parse_qsl(urlsplit(url).query, keep_blank_values=True)


# --------------------------------------------------------------------------
# Rule: canonicalizing twice equals canonicalizing once.
# --------------------------------------------------------------------------


@given(url=_urls)
@_GIVEN
def test_canonicalisation_is_idempotent(url: str) -> None:
    """Rule: `canonicalize(canonicalize(u)) == canonicalize(u)`.

    The whole dedup argument rests on this. A canonical form that is not
    a fixed point means re-importing a posting computes a new
    fingerprint, and the dashboard fills with duplicates - the exact
    failure `text_norm` calls out for the normalizer.
    """
    once = canonicalize_url(url)
    assert canonicalize_url(once) == once


@given(
    padding=st.lists(st.sampled_from([" ", "\t", "\n", "\r", "\v", "\f"]), max_size=3),
    host=_host,
    path=_path,
    pairs=_pairs,
)
@_GIVEN
def test_surrounding_ascii_whitespace_never_changes_the_canonical_form(
    padding: list[str], host: str, path: str, pairs: list[tuple[str, str]]
) -> None:
    """Rule: ASCII padding is not part of a URL's identity.

    `canonicalize_url` strips ASCII whitespace only - deliberately, so
    that a Unicode whitespace character at the end of a path is kept as
    a path character (see `test_fingerprint.py`). This asserts the half
    that is padding actually behaves as padding.
    """
    url = _build("https", host, path, pairs)
    padded = f"{''.join(padding)}{url}{''.join(reversed(padding))}"
    assert canonicalize_url(padded) == canonicalize_url(url)


# --------------------------------------------------------------------------
# Rule: tracking parameters are not identity.
# --------------------------------------------------------------------------


@given(
    host=_host,
    path=_path,
    pairs=_pairs,
    tracking=st.lists(
        st.tuples(_TRACKING_KEY, st.sampled_from(["x", "abc123", "", "a b"])),
        min_size=1,
        max_size=4,
    ),
    order=st.integers(min_value=0, max_value=2),
)
@_GIVEN
def test_tracking_parameters_never_change_identity(
    host: str,
    path: str,
    pairs: list[tuple[str, str]],
    tracking: list[tuple[str, str]],
    order: int,
) -> None:
    """Rule: appending tracking parameters leaves the canonical form equal.

    Every real posting arrives with a `utm_source` and an `fbclid` on it,
    and the same posting from two sources carries different ones. The
    parameters are inserted at the front, the back and the middle so
    position cannot leak identity either.
    """
    clean = _build("https", host, path, pairs)
    noise = urlencode(tracking)
    noisy = {
        0: f"{clean}?{noise}" if not _query_pairs(clean) else f"{clean}&{noise}",
        1: f"https://{host}{path}?{noise}" + (f"&{urlencode(pairs)}" if pairs else ""),
        2: clean + f"#{noise}",
    }[order]
    assert canonicalize_url(noisy) == canonicalize_url(clean)


@given(key=_TRACKING_KEY, value=_IDENTITY_VALUE)
@_GIVEN
def test_a_tracking_key_is_dropped_in_any_case(key: str, value: str) -> None:
    """Rule: the tracking test is on the lower-cased name.

    `?UTM_SOURCE=x` and `?utm_source=x` are the same parameter, so both
    must go; otherwise the tracking set would only work on the spelling
    one ad platform happens to use.
    """
    for spelling in (key, key.upper(), key.lower(), key.title()):
        url = f"https://example.com/jobs/1?{spelling}={urlencode({'': value})[1:]}"
        assert canonicalize_url(url) == "https://example.com/jobs/1", spelling


# --------------------------------------------------------------------------
# Rule: the canonical form never loses an identity parameter.
# --------------------------------------------------------------------------


@given(pairs=st.lists(st.tuples(_IDENTITY_KEY, _IDENTITY_VALUE), max_size=6))
@_GIVEN
def test_the_canonical_form_never_loses_an_identity_parameter(
    pairs: list[tuple[str, str]],
) -> None:
    """Rule: every non-tracking parameter survives canonicalization.

    Direction matters: this is a subset assertion, so a canonicalizer
    that dropped one parameter would fail even though "the URL still has
    a query". A lost `gh_jid` is a lost job identity - the dedup key
    would merge two different requisitions.
    """
    url = _build("https", "example.com", "/jobs/1", pairs)
    canonical = canonicalize_url(url)
    surviving = _query_pairs(canonical)
    for key, value in pairs:
        assert (key, value) in surviving, (
            f"{key}={value} was dropped from {canonical!r}"
        )


@given(
    pairs=st.lists(
        st.tuples(st.one_of(_IDENTITY_KEY, _TRACKING_KEY), _IDENTITY_VALUE), max_size=6
    )
)
@_GIVEN
def test_exactly_the_tracking_parameters_are_dropped(
    pairs: list[tuple[str, str]],
) -> None:
    """Rule: the surviving query is the sorted non-tracking parameters.

    The precise form of "tracking parameters are dropped": no parameter
    vanishes for any other reason, repeated keys keep every occurrence,
    a blank value keeps its key, and the survivors come out sorted.
    """
    url = _build("https", "example.com", "/jobs/1", pairs)
    canonical = canonicalize_url(url)
    expected = sorted(
        (key, value) for key, value in pairs if key.lower() not in TRACKING_PARAMS
    )
    assert _query_pairs(canonical) == expected
    assert urlsplit(canonical).query == urlencode(expected, doseq=True)


# --------------------------------------------------------------------------
# Rule: the canonical form has the shape the docstring describes.
# --------------------------------------------------------------------------


@given(url=_urls)
@_GIVEN
def test_the_canonical_form_has_the_documented_shape(url: str) -> None:
    """Rule: no fragment, lower-cased scheme and host, no trailing slash.

    Each clause is one of the four things the docstring says is removed
    or folded, asserted separately so a regression names which one.
    """
    canonical = canonicalize_url(url)
    parts = urlsplit(canonical)
    assert parts.fragment == ""
    assert parts.scheme == parts.scheme.lower()
    assert parts.netloc == parts.netloc.lower()
    assert not parts.path.endswith("/")
    assert canonical == canonicalize_url(canonical)


@given(
    host=_host,
    path=_path,
    pairs=_pairs,
    scheme=_SCHEME,
    extra_slash=st.booleans(),
)
@_GIVEN
def test_the_components_survive_canonicalization(
    host: str, path: str, pairs: list[tuple[str, str]], scheme: str, extra_slash: bool
) -> None:
    """Rule: only case, tracking, trailing slashes and the fragment change.

    The path is the one component that must survive byte for byte
    otherwise: `canonicalize_url` does not case-fold it and does not
    decode percent-encoding, so a job id written `%2Fjobs%2F1` stays
    exactly that.
    """
    url = _build(scheme, host, path + ("/" if extra_slash else ""), pairs)
    parts = urlsplit(canonicalize_url(url))
    # The path is the one component that must survive otherwise intact:
    # `canonicalize_url` neither case-folds it nor decodes
    # percent-encoding, so `%2Fjobs%2F1` stays exactly that.
    assert parts.path == path.rstrip("/")
    assert parts.netloc == host.lower()
    assert parts.scheme == scheme.lower()


# --------------------------------------------------------------------------
# Rule: equivalent spellings collapse to one canonical form.
# --------------------------------------------------------------------------


@given(
    host=_host,
    path=_path,
    pairs=_pairs,
    scheme=st.sampled_from(["http", "https"]),
)
@_GIVEN
def test_equivalent_spellings_collapse_to_one_canonical_form(
    host: str, path: str, pairs: list[tuple[str, str]], scheme: str
) -> None:
    """Rule: the spellings a source actually produces are one posting.

    Upper-case scheme and host, a trailing slash, a fragment, an absent
    scheme, tracking parameters and reversed query order all describe
    the same posting, so all of them must land on one canonical form.
    This is the §3.4.1 "one job, three sources, one fingerprint" rule in
    its URL-shaped form.
    """
    query = urlencode(pairs, doseq=True)
    variants = (
        f"{scheme}://{host}{path}" + (f"?{query}" if query else ""),
        f"{scheme.upper()}://{host.upper()}{path}/" + (f"?{query}" if query else ""),
        f"{scheme}://{host}{path}" + (f"?{query}" if query else "") + "#apply",
        f"{scheme}://{host}{path}?utm_source=linkedin&fbclid=x"
        + (f"&{query}" if query else ""),
        f"{scheme}://{host}{path}"
        + (f"?{urlencode(list(reversed(pairs)), doseq=True)}" if pairs else ""),
    )
    assert len({canonicalize_url(variant) for variant in variants}) == 1


@given(host=_host, path=_path, pairs=_pairs)
@_GIVEN
def test_a_scheme_less_url_is_the_https_spelling(
    host: str, path: str, pairs: list[tuple[str, str]]
) -> None:
    """Rule: no scheme is treated as HTTPS - and only as HTTPS.

    A source that hands over a bare `host/path` means the https posting.
    It does *not* mean the http one, so this pins the default exactly
    rather than treating "no scheme" as scheme-agnostic identity.
    """
    query = urlencode(pairs, doseq=True)
    suffix = f"?{query}" if query else ""
    assert canonicalize_url(f"{host}{path}{suffix}") == canonicalize_url(
        f"https://{host}{path}{suffix}"
    )
    assert canonicalize_url(f"{host}{path}{suffix}") != canonicalize_url(
        f"http://{host}{path}{suffix}"
    )


@given(host=_host, path=_path, pairs=_pairs)
@_GIVEN
def test_equivalent_spellings_fingerprint_identically(
    host: str, path: str, pairs: list[tuple[str, str]]
) -> None:
    """Rule: the fingerprint property above holds through the fingerprint.

    The dedup table keys on `JobFingerprint.primary`, so two spellings
    collapsing in `canonicalize_url` only helps if the fingerprint
    collapses with them.
    """
    query = urlencode(pairs, doseq=True)
    clean = f"https://{host}{path}" + (f"?{query}" if query else "")
    noisy = (
        f"HTTPS://{host.upper()}{path}//?utm_campaign=q1&gclid=z"
        + (f"&{query}" if query else "")
        + "#apply"
    )
    assert JobFingerprint.primary(
        company="Acme Inc", title="Senior AI Engineer", url=clean
    ) == JobFingerprint.primary(company="ACME", title="senior ai engineer", url=noisy)


# --------------------------------------------------------------------------
# Rule: IPv6 literals.
# --------------------------------------------------------------------------


@given(
    groups=st.lists(st.integers(min_value=0, max_value=0xFFFF), min_size=8, max_size=8),
    port=st.sampled_from(["", ":80", ":8443"]),
    path=_path,
)
@_GIVEN
def test_ipv6_literals_keep_their_brackets_and_port(
    groups: list[int], port: str, path: str
) -> None:
    """Rule: an IPv6 literal survives with its brackets and its port.

    `urlsplit` hands the bracketed literal over in `netloc`, which the
    canonicalizer lower-cases whole. For an IPv6 address that is right -
    its hex digits are case-insensitive - but the brackets and the port
    are structure, not identity noise, and a canonical form that dropped
    them would merge two services on one host.
    """
    literal = "[" + ":".join(f"{group:04x}" for group in groups) + "]"
    canonical = canonicalize_url(f"http://{literal}{port}/{path}")
    kept = path.rstrip("/")
    assert canonical == f"http://{literal}{port}" + (f"/{kept}" if kept else "")


@given(
    groups=st.lists(st.integers(min_value=0, max_value=0xFFFF), min_size=8, max_size=8),
    path=_path,
)
@_GIVEN
def test_ipv6_hex_case_folds_but_the_address_does_not(
    groups: list[int], path: str
) -> None:
    """Rule: two spellings of one IPv6 address collapse on case alone.

    This is the boundary of the canonicalizer: hex case folds because the
    address is the same address, but `::1` and `0:0:0:0:0:0:0:1` are also
    the same address and are *not* folded - the module does not promise to
    re-compress an IPv6 literal, so this property deliberately does not
    ask for it (see the pinned limitation test).
    """
    lower = "[" + ":".join(f"{group:04x}" for group in groups) + "]"
    upper = lower.upper()
    assert canonicalize_url(f"http://{lower}/{path}") == canonicalize_url(
        f"http://{upper}/{path}"
    )


def test_an_ipv6_literal_is_not_recompressed() -> None:
    """The documented limitation, pinned: no IPv6 normalisation.

    `::1` and `0:0:0:0:0:0:0:1` are one address and stay two canonical
    forms. RFC 5952 canonicalisation is a real improvement, but the
    module's promise is host case-folding, and silently widening it is
    not this suite's call - pinning the current behaviour makes adding it
    deliberate.
    """
    assert canonicalize_url("http://[::1]/jobs/1") != canonicalize_url(
        "http://[0:0:0:0:0:0:0:1]/jobs/1"
    )


def test_a_trailing_dot_on_the_host_is_not_folded() -> None:
    """The documented limitation, pinned: only host *case* is folded.

    RFC 3986 treats `example.com` and `example.com.` as the same host, so
    a trailing-dot URL from one source will not dedup against the
    dotless one. Recorded here so the gap is visible rather than
    discovered later in production.
    """
    assert canonicalize_url("https://example.com./jobs/1") != canonicalize_url(
        "https://example.com/jobs/1"
    )


# --------------------------------------------------------------------------
# Rule: canonicalization is a total function of its input.
#
# Known violation today - see the module docstring.
# --------------------------------------------------------------------------

_XFAIL_BRACKET = (
    "DEFECT: urlsplit raises ValueError('Invalid IPv6 URL') on a malformed "
    "IPv6 bracket and canonicalize_url does not catch it, so one hostile "
    "or broken URL from a source aborts JobFingerprint.compute - the "
    "ingestion path documented as 'best-effort and total'. Minimized "
    "example in test_a_malformed_ipv6_bracket_raises."
)


@pytest.mark.xfail(strict=True, reason=_XFAIL_BRACKET)
@given(
    bracket=st.sampled_from(
        ["[", "]", "[]", "[::1", "[v1.fe80::a+en1]", "[[", "][", "[:]"]
    ),
    path=_path,
)
@_GIVEN_XFAIL
def test_canonicalisation_never_raises(bracket: str, path: str) -> None:
    """Rule: canonicalization answers every string with a string.

    `JobFingerprint.compute` degrades on its own when a posting has no
    URL and no external id, so a URL it cannot parse must degrade the
    same way rather than raise into the discovery pipeline.
    """
    canonical = canonicalize_url(f"https://{bracket}{path}")
    assert isinstance(canonical, str)
    assert canonicalize_url(canonical) == canonical


@pytest.mark.xfail(strict=True, reason=_XFAIL_BRACKET)
def test_a_malformed_ipv6_bracket_raises() -> None:
    """Minimized falsifying example for totality.

    `https://[oops` makes `urlsplit` raise before `canonicalize_url` can
    return anything. Traceback: `canonicalize_url` -> `urlsplit` ->
    `ValueError: Invalid IPv6 URL`. `JobFingerprint.primary` ->
    `canonicalize_url`, and `JobFingerprint.compute` is called from
    `application/job/discovery.py::normalize_raw_job` on an
    untrusted `raw.url`.
    """
    assert canonicalize_url("https://[oops/jobs/1") == "https://[oops/jobs/1"


def test_canonicalisation_of_a_degenerate_url_is_still_a_string() -> None:
    """The other end of the input space: empty, whitespace and punctuation."""
    for url in ("", "   ", "!", "https://", "/jobs/1", "http://:80"):
        assert isinstance(canonicalize_url(url), str)
    assert canonicalize_url("") == canonicalize_url("   ")
