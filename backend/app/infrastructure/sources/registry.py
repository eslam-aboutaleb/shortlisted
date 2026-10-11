"""The source registry: explicit plugin registration (spec §58).

Registration is explicit — composition-root code registers a
source, and nothing imports itself — so an unvetted adapter
can never load. A compliance policy, when injected, gates
every registration through the spec §11 allow-list.

A registration is identified by the *pair* `(name, identity)`.
`name` is the port's identity and the kind the allow-list
matches: `greenhouse`, `lever`, whatever an adapter reports, and
what `RawJob.source`, the API and the dedup keys all read.
`identity` says which board of that kind this registration is
about, so a deployment that watches five Greenhouse boards
registers five sources instead of one. The pair is the key
because the kind alone cannot tell them apart, and the two are
kept separate because collapsing them would put a board token
into domain data that is supposed to name a kind.
"""

from __future__ import annotations

from collections.abc import Sequence

from app.domain.common.errors import PermanentError
from app.domain.ports import (
    ATSAdapter,
    FXRateProvider,
    JobSource,
    NotificationProvider,
)
from app.infrastructure.sources.compliance import (
    CompliancePolicy,
    SourceMode,
)


def _self_described_identity(source: JobSource) -> str:
    """The identity a source describes for itself, or "" when it describes none.

    `JobSource` declares `name` and nothing else, and it is a
    domain port this layer does not get to widen: which board of
    that kind an adapter watches is wiring, not the port's
    identity. So a source *may* answer with a public `identity`
    attribute — `GreenhouseSource` reports its board token — and
    one that does not simply registers under its kind alone,
    exactly as it did before. A caller holding such a source
    states the identity itself instead.
    """
    return str(getattr(source, "identity", "") or "")


class SourceRegistry:
    """The plugin registry. Implements the `Registry` port."""

    def __init__(self, *, compliance: CompliancePolicy | None = None) -> None:
        self._compliance = compliance
        self._job_sources: dict[tuple[str, str], JobSource] = {}
        self._ats_adapters: dict[str, ATSAdapter] = {}
        self._fx_provider: FXRateProvider | None = None
        self._notification_provider: NotificationProvider | None = None

    def register_job_source(
        self,
        source: JobSource,
        *,
        mode: SourceMode = SourceMode.SEARCH,
        identity: str = "",
    ) -> None:
        """Register a source under `(name, identity)`. A repeat is an error.

        `mode` declares how the source will be used; the
        compliance policy rejects a registration the spec
        forbids (an unlisted kind, or LinkedIn in search
        mode) before the source is stored.

        `identity` is the board of that kind this registration is
        about, and is what makes N boards of one kind N
        registrations instead of one. Left empty it is read from
        the source itself, so every existing caller is unchanged
        and a source that describes no identity registers under
        its name alone. Repeating a *pair* is still refused — one
        registration per board — and a distinct identity is never
        confused for a duplicate: nothing may silently register
        fewer sources than the caller asked for.
        """
        board = identity or _self_described_identity(source)
        key = (source.name, board)
        if self._compliance is not None:
            self._compliance.require_registrable(source.name, mode=mode, identity=board)
        if key in self._job_sources:
            raise PermanentError(
                f"a job source named {source.name!r} with identity {board!r} is already registered",
                details={"name": source.name, "identity": board},
            )
        self._job_sources[key] = source

    def unregister_job_source(self, name: str) -> None:
        """Remove a source by name; an unknown name is a no-op.

        Every identity of that name goes with it: the port's
        identity is the name, so a caller that unregisters a kind
        unregisters all of its boards.
        """
        for key in tuple(self._job_sources):
            if key[0] == name:
                del self._job_sources[key]

    def get_job_source(self, name: str, *, identity: str | None = None) -> JobSource:
        """A source registered under `name`, by name or by pair.

        A name is a kind, and a deployment may register several
        boards under one, so looking a source up by name alone
        answers with the *first* one registered — which is the
        order the deployment listed its boards in. That is the
        honest answer a name can give, and it is stable; a caller
        that needs one specific board passes the identity it was
        registered with and gets that board or nothing.
        """
        for (registered, board), source in self._job_sources.items():
            if registered != name:
                continue
            if identity is None or board == identity:
                return source
        subject = f"named {name!r}" if identity is None else f"named {name!r} as {identity!r}"
        raise PermanentError(
            f"no job source {subject} is registered",
            details={"name": name, "identity": identity or ""},
        )

    def job_sources(self) -> Sequence[JobSource]:
        """Every registered source, in registration order, one per identity."""
        return tuple(self._job_sources.values())

    async def configured_sources(self) -> tuple[JobSource, ...]:
        """The registered sources that are ready to use."""
        configured = []
        for source in self._job_sources.values():
            if await source.is_configured():
                configured.append(source)
        return tuple(configured)

    def register_ats(self, adapter: ATSAdapter) -> None:
        self._ats_adapters[adapter.name] = adapter

    def ats_for(self, url: str) -> ATSAdapter | None:
        for adapter in self._ats_adapters.values():
            if adapter.can_handle(url):
                return adapter
        return None

    def register_fx_provider(self, provider: FXRateProvider) -> None:
        self._fx_provider = provider

    def register_notification_provider(self, provider: NotificationProvider) -> None:
        self._notification_provider = provider


__all__ = ["SourceRegistry"]
