"""Durable discovery handlers reuse the shared owned discovery and refresh services."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from app.application.capabilities.delivery import OperationContext, OperationHandler
from app.application.capabilities.external import ErrorCode, ToolError, truncate_text
from app.application.capabilities.reads import public_job
from app.application.capabilities.screening import excluded_company_name
from app.application.connections.effective import EffectiveCapability, guard_sources
from app.application.job.diagnostics import search_diagnostics
from app.application.job.discovery_loop import discover_until_target, open_to_remote_candidate
from app.application.job.refresh import refresh_owned_listings
from app.application.job.search_workflow import search_owned_jobs
from app.application.matching.profile_relevance import query_from_profile, query_from_resume_text
from app.application.matching.role_expansion import expand_role_titles
from app.application.matching.role_relevance import QueryRelevance
from app.domain.candidate.profile import CandidateProfile
from app.domain.common.ids import CandidateId, JobId
from app.domain.connections.capability import ServiceType
from app.domain.job.remote_eligibility import ISO_COUNTRIES
from app.domain.job.user_decision import EXCLUDE_COMPANY
from app.domain.ports import EventBus, FXRateProvider, JobSource, LLMProvider, UnitOfWork

#: An empty profile, so a discovery search reads "nothing stated" rather than
#: branching on a missing one.
_NO_PROFILE = CandidateProfile()


@dataclass
class OperationCapabilityResolver:
    context: OperationContext

    async def resolve(
        self,
        service: ServiceType,
        *,
        configured: bool,
        provider_id: str | None = None,
        required_scope: str | None = None,
    ) -> EffectiveCapability:
        # This additional wrapper checks operation cancellation. The shared
        # search workflow applies the account/provider resolver separately.
        del provider_id, required_scope
        if service is not ServiceType.SEARCH:
            return EffectiveCapability(False, configured, False, False, "Unsupported operation")
        await self.context.check_cancelled()
        return EffectiveCapability(True, configured, True, configured, None)


@dataclass
class DiscoveryCommands:
    uow_factory: Callable[[], UnitOfWork]
    sources: tuple[JobSource, ...]
    fx: FXRateProvider
    events: EventBus
    #: Optional: only used when a search asks for model-assisted role expansion,
    #: so a keyless deployment keeps working from the families alone.
    llm: LLMProvider | None = None

    def handlers(self) -> dict[str, OperationHandler]:
        return {"search_jobs": self.search, "verify_job": self.verify}

    async def search(self, context: OperationContext) -> dict[str, Any]:
        await context.check_cancelled()
        country = context.record.arguments.get("eligibility_country")
        if country and country not in ISO_COUNTRIES:
            raise ToolError(ErrorCode.INVALID_ARGUMENTS, "Choose an ISO residence country.")
        run_key = f"mcp:{context.record.id}"
        await context.checkpoint({"run_key": run_key, "phase": "discovery"})
        guarded = guard_sources(self.sources, OperationCapabilityResolver(context))
        owner = CandidateId(context.record.principal)

        target_set = bool(context.record.arguments.get("target"))
        skipped = await self._skipped_companies(context)
        passes = 0

        async def one_pass(args: dict[str, Any]) -> dict[str, Any]:
            nonlocal passes
            passes += 1
            return await search_owned_jobs(
                candidate_id=owner,
                args=args,
                uow_factory=self.uow_factory,
                sources=guarded,
                fx=self.fx,
                events=self.events,
                run_key=f"{run_key}:pass{passes}" if target_set else run_key,
            )

        target = context.record.arguments.get("target")
        loop_info: dict[str, Any] | None = None
        if target:
            result, loop_info = await self._until_target(
                context, one_pass, guarded, owner, int(target), skipped=skipped
            )
        else:
            result = await one_pass(context.record.arguments)
        await context.check_cancelled()
        jobs = []
        async with self.uow_factory() as uow:
            for item in result.get("jobs", [])[:10]:
                record = await uow.repositories.jobs.get(
                    JobId(str(item["id"])), candidate_id=CandidateId(context.record.principal)
                )
                if record is None or excluded_company_name(record.company, skipped):
                    continue
                applied = await uow.repositories.applications.has_confirmed_submission(
                    candidate_id=CandidateId(context.record.principal),
                    job_id=record.id,
                )
                jobs.append(
                    {
                        **public_job(record),
                        "verification": item["verification"],
                        "ranking": item["ranking"],
                        "evidence_excerpt": truncate_text(
                            item.get("evidence", {}).get("excerpt"), 1000
                        )[0],
                        "already_seen": record.discovered_at < context.record.created_at,
                        "already_applied": applied,
                    }
                )
        return {
            "status": result["status"],
            "run_key": run_key,
            "jobs": jobs,
            "sources_queried": result.get("sources_queried", 0),
            "matches_found": len(jobs),
            "source_health": result.get("source_health", {}),
            "excluded_jobs": result.get("excluded_jobs", [])[:20],
            "diagnostics": result.get("diagnostics", {}),
            "errors": result.get("errors", [])[:5],
            "untrusted_fields": ["jobs"],
            "submitted": False,
            **({"discovery": loop_info} if loop_info is not None else {}),
        }

    async def _skipped_companies(self, context: OperationContext) -> tuple[str, ...]:
        """Companies to leave out: the saved exclusions plus this search's own list."""
        asked = tuple(str(v) for v in context.record.arguments.get("exclude_companies") or ())
        async with self.uow_factory() as uow:
            stored = await uow.repositories.settings.get(CandidateId(context.record.principal))
        saved = tuple(stored[0].excluded_companies.names) if stored else ()
        decided = await self._decided_companies(context.record.principal)
        return (*saved, *decided, *asked)

    async def _own_choices(
        self, context: OperationContext, owner: CandidateId
    ) -> tuple[str | None, bool, QueryRelevance]:
        """The candidate's own residence, remote-only and role choices for this search.

        The search's arguments win over the saved preferences. With nothing
        chosen the answer is "no country, not remote-only, no role words", so
        nothing is filtered out on the tool's say-so.
        """
        args = context.record.arguments
        async with self.uow_factory() as uow:
            stored = await uow.repositories.settings.get(owner)
        saved = stored[0] if stored else None
        country = args.get("eligibility_country") or (saved.eligibility_country if saved else None)
        asked = {str(v).upper() for v in args.get("workplace_types") or ()}
        remote_only = (
            asked == {"REMOTE"}
            if asked
            else saved is not None and {w.value for w in saved.workplace_types} == {"REMOTE"}
        )
        roles = tuple(str(v) for v in args.get("roles") or ()) or (
            tuple(saved.included_roles) if saved else ()
        )
        if args.get("expand_roles_with_model") and roles:
            roles = await self._expanded_roles(roles)
        technologies = tuple(str(v) for v in args.get("technologies") or ()) or (
            tuple(saved.technologies) if saved else ()
        )
        query = str(args.get("query") or "") or None
        relevance = QueryRelevance.build(
            roles=roles,
            technologies=technologies,
            query=query,
        )
        if relevance.empty():
            # Discovery mode: the candidate sent a CV and named no role, so the
            # profile decides what to look for.
            relevance = query_from_profile(await self._profile(owner))
        if relevance.empty():
            # The CV is stored the moment it is uploaded; the profile needs a
            # model to extract it. Reading the parsed text means discovery
            # works before that model has run, and still works if it never does.
            text = await self._resume_text(owner)
            if text:
                relevance = query_from_resume_text(text)
        return country, remote_only, relevance

    async def _resume_text(self, owner: CandidateId) -> str:
        """The parsed text of the candidate's original CV, if one is stored."""
        async with self.uow_factory() as uow:
            document = await uow.repositories.resumes.get_original(candidate_id=owner)
        return document.text if document is not None else ""

    async def _expanded_roles(self, roles: tuple[str, ...]) -> tuple[str, ...]:
        """The stated roles plus the neighbouring titles a model offers.

        Off unless the search asked for it and a model is configured. Any
        failure keeps the stated roles untouched: the families already answer
        most titles, and a search must not fail because a model is down.
        """
        if self.llm is None:
            return roles
        extra: list[str] = []
        for role in roles[:3]:
            extra.extend(await self._titles_for(role))
        return (*roles, *extra)

    async def _titles_for(self, role: str) -> tuple[str, ...]:
        """One role's neighbouring titles; empty when the model cannot answer."""
        assert self.llm is not None
        try:
            return await expand_role_titles(self.llm, role)
        except Exception:  # a model must never break a search
            return ()

    async def _profile(self, owner: CandidateId) -> CandidateProfile:
        """The stored profile a discovery search may read its roles from."""
        async with self.uow_factory() as uow:
            return await uow.repositories.candidate_profiles.get(owner) or _NO_PROFILE

    async def _decided_companies(self, principal: str) -> tuple[str, ...]:
        """Companies the user excluded through a stored decision."""
        async with self.uow_factory() as uow:
            rows = await uow.repositories.user_decisions.list(
                principal, kind=EXCLUDE_COMPANY, limit=500
            )
        return tuple(row.subject for row in rows)

    async def _until_target(
        self,
        context: OperationContext,
        one_pass: Any,
        guarded: tuple[Any, ...],
        owner: CandidateId,
        target: int,
        *,
        skipped: tuple[str, ...] = (),
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Search again, rotating wording and sources, until enough jobs qualify.

        A job qualifies when the search did not exclude it, hiring is not
        known to exclude the candidate's country, it is not already applied
        to, and its title is a role the candidate asked for or a neighbouring
        one the posting's own requirements back up. Nothing here submits
        anything.
        """

        country, remote_only, relevance = await self._own_choices(context, owner)

        async def qualifies(item: dict[str, Any]) -> bool:
            if (item.get("verification") or {}).get("geographic_hiring") == "excluded":
                return False
            ranking = item.get("ranking") or {}
            if not relevance.accepts(
                title=str(item.get("title") or ""),
                requirement_words=ranking.get("requirement_matches") or (),
            ):
                return False
            if not open_to_remote_candidate(item, country=country, remote_only=remote_only):
                return False
            if excluded_company_name(str(item.get("company") or ""), skipped):
                return False
            async with self.uow_factory() as uow:
                return not await uow.repositories.applications.has_confirmed_submission(
                    candidate_id=owner, job_id=JobId(str(item["id"]))
                )

        async def progress(entry: dict[str, Any]) -> None:
            await context.checkpoint({"run_key": f"mcp:{context.record.id}", **entry})
            await context.check_cancelled()

        looped = await discover_until_target(
            one_pass,
            qualifies,
            base_args={
                **context.record.arguments,
                # A discovery search names no role, so the profile's own
                # wording stands in for the query a source is asked for. A
                # placeholder the caller sent ("jobs") names no role either, so
                # it does not get to waste the rounds.
                "query": _source_query(context.record.arguments.get("query"), relevance),
                "remote_open_only": bool(country or remote_only),
                "primary_role_families": sorted(relevance.primary_families),
            },
            source_names=[source.name for source in guarded],
            target=target,
            progress=progress,
        )
        result = {
            "status": "partial"
            if looped.errors
            else "completed"
            if looped.sources_queried
            else "unavailable",
            "jobs": looped.jobs,
            "sources_queried": looped.sources_queried,
            "errors": looped.errors,
            "source_health": looped.source_health,
            "excluded_jobs": looped.excluded_jobs,
            "diagnostics": search_diagnostics(
                jobs=looped.jobs,
                excluded=looped.excluded_jobs,
                source_health=looped.source_health,
                sources_queried=looped.sources_queried,
                fetched=looped.fetched_observations,
                filtered=looped.filtered_observations,
                errors=looped.errors,
            ),
        }
        return result, {
            "target": looped.target,
            "target_met": looped.target_met,
            "stopped_because": looped.stopped_because,
            "rounds": looped.rounds,
        }

    async def verify(self, context: OperationContext) -> dict[str, Any]:
        await context.check_cancelled()
        country = context.record.arguments.get("eligibility_country")
        if country and country not in ISO_COUNTRIES:
            raise ToolError(ErrorCode.INVALID_ARGUMENTS, "Choose an ISO residence country.")
        owner = CandidateId(context.record.principal)
        async with self.uow_factory() as uow:
            record = await uow.repositories.jobs.get(
                JobId(context.record.arguments["job_id"]),
                candidate_id=owner,
            )
            if record is None:
                raise ToolError(ErrorCode.NOT_FOUND, "No such job.")
            await context.checkpoint({"job_id": str(record.id), "phase": "verification"})
            refreshed = (
                await refresh_owned_listings(
                    [record],
                    sources=guard_sources(self.sources, OperationCapabilityResolver(context)),
                    uow_factory=self.uow_factory,
                    uow=uow,
                    country=country,
                )
            )[0]
            await uow.commit()
        evidence = refreshed.raw_source_data.get("agent_listing_evidence", {})
        return {
            "job": public_job(refreshed),
            "verification": {
                "state": evidence.get("status", "unknown"),
                "checked_at": evidence.get("checked_at"),
                "availability": "unknown",
                "source": evidence.get("source", refreshed.source),
            },
            "geographic_eligibility": evidence.get("geographic_eligibility"),
            "untrusted_fields": ["job.title", "job.company"],
        }


def _source_query(stated: Any, relevance: QueryRelevance) -> str:
    """The wording a source is asked for: the caller's, when it names a role."""
    query = str(stated or "").strip()
    if query and not relevance.empty() and relevance.names_a_role(query):
        return query
    return relevance.phrase or query or "jobs"
