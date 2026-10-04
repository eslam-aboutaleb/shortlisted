"""The source registry: explicit plugin registration (spec §58).

Registration is explicit — composition-root code registers a
source, and nothing imports itself — so an unvetted adapter
can never load. A compliance policy, when injected, gates
every registration through the spec §11 allow-list.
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


class SourceRegistry:
    """The plugin registry. Implements the `Registry` port."""

    def __init__(self, *, compliance: CompliancePolicy | None = None) -> None:
        self._compliance = compliance
        self._job_sources: dict[str, JobSource] = {}
        self._ats_adapters: dict[str, ATSAdapter] = {}
        self._fx_provider: FXRateProvider | None = None
        self._notification_provider: NotificationProvider | None = None

    def register_job_source(
        self, source: JobSource, *, mode: SourceMode = SourceMode.SEARCH
    ) -> None:
        """Register a source. A duplicate name is an error.

        `mode` declares how the source will be used; the
        compliance policy rejects a registration the spec
        forbids (an unlisted source, or LinkedIn in search
        mode) before the source is stored.
        """
        if self._compliance is not None:
            self._compliance.require_registrable(source.name, mode=mode)
        if source.name in self._job_sources:
            raise PermanentError(
                f"a job source named {source.name!r} is already registered",
                details={"name": source.name},
            )
        self._job_sources[source.name] = source

    def unregister_job_source(self, name: str) -> None:
        """Remove a source by name; an unknown name is a no-op."""
        self._job_sources.pop(name, None)

    def get_job_source(self, name: str) -> JobSource:
        try:
            return self._job_sources[name]
        except KeyError:
            raise PermanentError(
                f"no job source named {name!r} is registered",
                details={"name": name},
            ) from None

    def job_sources(self) -> Sequence[JobSource]:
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
