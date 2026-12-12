"""Compose provider registrations without copying framework implementations."""

from collections.abc import Sequence
from importlib.util import find_spec

from app.application.connections.providers import CapabilityProviderFactory, source_provider_id
from app.config.settings import BrowserSettings, Settings
from app.domain.connections.capability import ServiceType
from app.domain.ports import JobSource, LLMProvider
from app.infrastructure.browser.manager import BrowserManagerFactory
from app.infrastructure.crypto.document_parser import CompositeDocumentParser


def build_capability_provider_factory(
    *,
    settings: Settings | None,
    sources: Sequence[JobSource] = (),
    llm: LLMProvider | None = None,
    model_injected: bool = False,
) -> CapabilityProviderFactory:
    factory = CapabilityProviderFactory(
        supported_services=frozenset({ServiceType.SEARCH, ServiceType.MODELS})
    )
    for source in sources:

        def existing_source(current: JobSource = source) -> JobSource:
            return current

        factory.register(
            ServiceType.SEARCH,
            source_provider_id(source),
            builder=existing_source,
            configured=source.is_configured,
            scopes=frozenset({"search", "inspect_job"}),
            test_only=bool(getattr(source, "test_only", False)),
        )

    async def model_configured() -> bool:
        return bool(
            llm is not None
            and (
                model_injected
                or (
                    settings
                    and (
                        settings.llm.api_key.strip()
                        or (settings.llm.gateway_mode == "proxy" and settings.llm.proxy_url.strip())
                        or settings.llm.gateway_mode == "codex"
                    )
                )
            )
        )

    factory.register(
        ServiceType.MODELS,
        (
            "codex-host"
            if settings and settings.llm.gateway_mode == "codex"
            else "litellm-proxy"
            if settings and settings.llm.gateway_mode == "proxy"
            else "litellm"
        ),
        builder=lambda: llm,
        configured=model_configured,
        scopes=frozenset(
            {"generate"}
            if settings
            and settings.llm.gateway_mode == "codex"
            and settings.llm.embedding_mode != "local"
            else {"generate", "embed"}
        ),
        test_only=bool(getattr(llm, "test_only", False)),
    )
    if find_spec("playwright") is not None:
        factory.register(
            ServiceType.BROWSER,
            "playwright",
            builder=lambda: BrowserManagerFactory(
                settings=settings.browser if settings else BrowserSettings()
            ),
            configured=_installed,
            scopes=frozenset({"inspect", "fill", "upload"}),
        )
    if find_spec("pypdf") is not None:
        factory.register(
            ServiceType.CV_PARSER,
            "document-parser",
            builder=CompositeDocumentParser,
            configured=_installed,
            scopes=frozenset({"parse"}),
        )
    return factory


async def _installed() -> bool:
    return True
