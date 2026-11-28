"""Browser egress guard.

The single security boundary that stops a hostile page - or a prompt injection
inside a job description - from making the browser reach the rest of the
machine. Every request the page makes passes through here first.

Denied, unconditionally:

* any scheme other than ``http``/``https`` (so ``file://``, ``ftp://``,
  ``data:``, ``javascript:``, ``ws://``);
* link-local and cloud metadata addresses (``169.254.0.0/16``, and the
  ``fd00:ec2::/32`` and ``fe80::/10`` equivalents);
* loopback and RFC1918 space, so the page cannot talk to the Postgres and
  Redis instances this application itself depends on;
* any host not on the run's allow-list.

The allow-list is per run and built from the ATS host plus the CDNs that host
actually declares. It is an allow-list, never a deny-list: a new origin is
blocked until someone adds it deliberately.

Only the main frame's top-level navigation is *enforced* strictly. Sub-resource
requests (images, fonts, trackers) are also checked, but a blocked sub-resource
aborts only that request so one third-party asset cannot make a real
application unusable. A blocked top-level navigation aborts the whole load.
"""

from __future__ import annotations

import ipaddress
import logging
from dataclasses import dataclass, field
from enum import StrEnum
from urllib.parse import urlparse

from app.config.settings import BrowserSettings
from app.domain.common.errors import BlockedError, PermanentError
from app.infrastructure.observability.metrics import BROWSER_EGRESS_BLOCKED


class DenialReason(StrEnum):
    """Why a request was refused. Recorded in the metric label."""

    SCHEME = "scheme"
    LINK_LOCAL = "link_local"
    LOOPBACK = "loopback"
    PRIVATE = "private"
    NOT_ALLOWED = "not_allowed"
    AUTOMATION_PROHIBITED = "automation_prohibited"
    MALFORMED = "malformed"


@dataclass(frozen=True, slots=True)
class EgressDecision:
    """Outcome for one URL."""

    allowed: bool
    url: str
    host: str | None = None
    reason: DenialReason | None = None
    detail: str = ""

    def __bool__(self) -> bool:
        return self.allowed

    @property
    def reason_name(self) -> str:
        """The denial reason as a string.

        Raises when the request was allowed: an allowed decision has no reason,
        so reaching for one is a bug at the call site, not a silent `unknown`.
        """
        if self.reason is None:
            raise PermanentError("an allowed egress decision has no reason")
        return self.reason.value


#: Ranges a job page must never reach. Loopback and RFC1918 are here because
#: this application *runs* Postgres on loopback and a page that reached it
#: could read or destroy the candidate's data.
_LOG = logging.getLogger(__name__)

_BLOCKED_NETWORKS: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] = (
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),  # link-local, incl. cloud metadata
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.0.0.0/24"),
    ipaddress.ip_network("192.0.2.0/24"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("198.18.0.0/15"),
    ipaddress.ip_network("224.0.0.0/4"),
    ipaddress.ip_network("240.0.0.0/4"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("::ffff:0:0/96"),  # IPv4-mapped, so ::ffff:169.254.169.254 is caught
    ipaddress.ip_network("::/128"),
)


def _classify_host(host: str) -> tuple[DenialReason | None, str]:
    """Return the denial reason for a literal IP host, or None if it is fine."""
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return None, ""  # a name, not an address; the allow-list decides
    unpacked = address
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        unpacked = address.ipv4_mapped
    if unpacked.is_link_local:
        return DenialReason.LINK_LOCAL, "link-local or cloud metadata address"
    if unpacked.is_loopback:
        return DenialReason.LOOPBACK, "loopback address"
    if unpacked.is_private or unpacked.is_reserved or unpacked.is_multicast:
        return DenialReason.PRIVATE, "private, reserved or multicast address"
    for network in _BLOCKED_NETWORKS:
        if unpacked in network:
            return DenialReason.PRIVATE, f"address inside {network}"
    return None, ""


@dataclass(slots=True)
class EgressPolicy:
    """Per-run allow-list. Mutated only by explicitly declaring a host.

    Loopback is allowed **per port**, never per host. `localhost` covers every
    port on the machine, and this application runs Postgres on loopback: a
    host-level allowance would let a job page read or destroy the candidate's
    data. Only ports the operator names - the dev UI, the local API, the fake
    ATS - are reachable.
    """

    allowed_hosts: set[str] = field(default_factory=set)
    allowed_loopback_ports: frozenset[int] = frozenset()
    # True only on the opt-in LinkedIn source's own runs (spec §11): the
    # network-boundary deny below exists so no ATS run can ever drift into
    # LinkedIn automation, and opting the source in must not widen that.
    allow_linkedin: bool = False

    @classmethod
    def for_run(
        cls,
        *,
        target_host: str,
        extra_hosts: set[str] | None = None,
        settings: BrowserSettings | None = None,
        allow_linkedin: bool = False,
    ) -> EgressPolicy:
        """Build the policy for one application run.

        `target_host` is the ATS host the plan validated. `extra_hosts` is the
        set of CDNs that host actually declared, collected during planning -
        not a wildcard. `allow_linkedin` is the LinkedIn source's alone;
        application runs never pass it.
        """
        hosts = {target_host.lower()}
        if extra_hosts:
            hosts |= {h.lower() for h in extra_hosts}
        if settings is not None:
            # Only the operator-declared dev origins; never inferred.
            hosts |= {h.lower() for h in settings.always_allowed_hosts}
            ports = frozenset(int(value) for value in settings.allowed_local_ports)
        else:
            ports = frozenset()
        return cls(
            allowed_hosts=hosts,
            allowed_loopback_ports=ports,
            allow_linkedin=allow_linkedin,
        )

    def with_hosts(self, *hosts: str) -> EgressPolicy:
        """Return a copy with additional hosts allowed."""
        return EgressPolicy(
            allowed_hosts={*self.allowed_hosts, *(h.lower() for h in hosts)},
            allowed_loopback_ports=self.allowed_loopback_ports,
            allow_linkedin=self.allow_linkedin,
        )

    # -- the decision ------------------------------------------------------

    def check(self, url: str) -> EgressDecision:  # noqa: PLR0911 - one refusal per rule
        """Decide whether `url` may be fetched."""
        try:
            parsed = urlparse(url)
        except ValueError as exc:
            return EgressDecision(False, url, reason=DenialReason.MALFORMED, detail=str(exc))

        scheme = (parsed.scheme or "").lower()
        if scheme not in {"http", "https"}:
            return EgressDecision(
                False,
                url,
                reason=DenialReason.SCHEME,
                detail=f"scheme {scheme or '(none)'!r} is not http(s)",
            )

        try:
            host = (parsed.hostname or "").lower().rstrip(".")
        except ValueError as exc:
            return EgressDecision(False, url, reason=DenialReason.MALFORMED, detail=str(exc))
        if not host:
            return EgressDecision(
                False, url, reason=DenialReason.MALFORMED, detail="no host in URL"
            )

        # LinkedIn's own current policy prohibits third-party browser
        # automation. Enforce this at the network boundary as well as at the
        # application entry point so redirects, frames and subresources can
        # never turn a supported ATS run into LinkedIn automation. The one
        # allowed caller is the opt-in LinkedIn source's own run, whose
        # policy carries the flag the operator's decision granted.
        if not self.allow_linkedin and (
            host in {"linkedin.com", "linkedin.cn"}
            or host.endswith((".linkedin.com", ".linkedin.cn"))
        ):
            return EgressDecision(
                False,
                url,
                host,
                DenialReason.AUTOMATION_PROHIBITED,
                "LinkedIn does not allow third-party browser automation; continue there manually",
            )

        is_localhost = host in {"localhost", "127.0.0.1", "::1"}
        port = parsed.port  # None for the default https/http port
        if is_localhost:
            if port not in self.allowed_loopback_ports:
                return EgressDecision(
                    False,
                    url,
                    host,
                    DenialReason.LOOPBACK,
                    f"loopback port {port or 'default'} is not allowed on this run",
                )
            return EgressDecision(True, url, host)

        reason, detail = _classify_host(host)
        if reason is not None:
            return EgressDecision(False, url, host, reason, detail)

        if host not in self.allowed_hosts:
            return EgressDecision(
                False,
                url,
                host,
                DenialReason.NOT_ALLOWED,
                f"{host} is not on this run's allow-list",
            )

        return EgressDecision(True, url, host)

    def require(self, url: str) -> str:
        """Return `url`, or raise `BlockedError` naming the rule."""
        decision = self.check(url)
        if decision.allowed:
            return url
        raise BlockedError(
            f"blocked by egress policy: {decision.detail}",
            details={"url": url, "host": decision.host},
            rule=f"egress_{decision.reason_name}",
        )


#: The guard must never raise into a page-load callback: it aborts the request
#: and records the decision. Unhandled exceptions inside a Playwright route
#: handler surface as confusing navigation timeouts.
def make_route_handler(policy: EgressPolicy, *, on_decision: object = None) -> object:
    """Build a Playwright route handler that enforces `policy`.

    `on_decision`, if given, is called as `fn(decision, is_navigation)` for every
    refused request so the run can be failed or logged with the reason.
    """

    async def handler(route: object, request: object) -> None:
        url = getattr(request, "url", "")
        decision = policy.check(str(url))
        if decision.allowed:
            await route.continue_()  # type: ignore[attr-defined]
            return
        BROWSER_EGRESS_BLOCKED.labels(reason=decision.reason_name).inc()
        _LOG.warning("egress blocked: %s (%s)", str(url)[:200], decision.reason_name)
        # Abort in both cases. For a top-level navigation that stops the load
        # dead, which is what we want: the run must not sit on an error page and
        # try to "fill" it. For a sub-resource it costs one missing asset, which
        # is preferable to a guard with an allow path an injected script can
        # reach. The distinction is reported to the caller, not branched on here.
        await route.abort("blockedbyclient")  # type: ignore[attr-defined]
        is_navigation = bool(getattr(request, "is_navigation_request", lambda: False)())
        if callable(on_decision):
            on_decision(decision, is_navigation)

    return handler


__all__ = [
    "DenialReason",
    "EgressDecision",
    "EgressPolicy",
    "make_route_handler",
]


#: The CDNs an ATS's own pages cannot render without, keyed by the vendor's
#: host suffix. Declared per vendor, never inferred and never a wildcard: a
#: single-page board whose script bundle is refused paints an empty form.
_RECAPTCHA_HOSTS = frozenset({"www.google.com", "www.gstatic.com", "www.recaptcha.net"})
VENDOR_ASSET_HOSTS: dict[str, frozenset[str]] = {
    "ashbyhq.com": frozenset(
        {
            "cdn.ashbyprd.com",
            "app.ashbyhq.com",
            # Where Ashby's own form sends the CV. Without it the upload
            # looks fine on the page and the form reports "Resume missing".
            "ashbyhq-infra-prd-main-app-uploaded-files-us-east-1.s3.us-east-1.amazonaws.com",
        }
    )
    | _RECAPTCHA_HOSTS,
    "greenhouse.io": frozenset({"job-boards.cdn.greenhouse.io"}) | _RECAPTCHA_HOSTS,
}


def vendor_asset_hosts(target_host: str) -> set[str]:
    """The declared asset hosts of the ATS that serves `target_host`."""
    host = target_host.lower().rstrip(".")
    found: set[str] = set()
    for suffix, hosts in VENDOR_ASSET_HOSTS.items():
        if host == suffix or host.endswith("." + suffix):
            found |= hosts
    return found
