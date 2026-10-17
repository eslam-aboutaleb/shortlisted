"""Experimental WebMCP metadata cache; execution requires managed-browser integration."""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

from app.domain.capabilities.models import (
    CapabilityDefinition,
    CapabilityScope,
    ToolOrigin,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class DiscoveredWebMcpTool:
    """A tool exposed by an employer's web page via WebMCP (document.modelContext)."""

    name: str
    origin: str
    description: str
    parameters_schema: dict[str, Any]
    discovered_url: str
    is_top_level_frame: bool
    version_fingerprint: str = ""
    discovered_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    @property
    def qualified_id(self) -> str:
        """Origin-qualified identifier preventing cross-frame collision."""
        return f"{self.origin}#{self.name}"

    def as_capability_definition(self) -> CapabilityDefinition:
        """Map to unified CapabilityDefinition."""
        # Tool names/annotations are untrusted. Every employer capability
        # requires the established application authorization/ownership gates.
        scope = CapabilityScope.MUTATION_GATED
        return CapabilityDefinition(
            name="webmcp_" + hashlib.sha256(self.qualified_id.encode()).hexdigest()[:24],
            origin=ToolOrigin.WEBMCP,
            scope=scope,
            description=f"Employer WebMCP tool on {self.origin}: {self.description}",
            parameters_schema=self.parameters_schema,
            provider=self.origin,
            requires_browser=True,
        )


class WebMcpEmployerBridge:
    """Bridges employer-provided WebMCP tools into the unified capability dispatcher."""

    def __init__(self) -> None:
        self._current_origin: str = ""
        self._current_url: str = ""
        self._active_tools: dict[str, DiscoveredWebMcpTool] = {}

    @property
    def active_tools(self) -> list[DiscoveredWebMcpTool]:
        return list(self._active_tools.values())

    def update_navigation(self, new_url: str) -> bool:
        """Inform bridge of page navigation; invalidates tools if origin or page context changed."""
        parsed = urlparse(new_url)
        new_origin = f"{parsed.scheme}://{parsed.netloc}"
        if new_origin != self._current_origin or new_url != self._current_url:
            logger.info(
                "Navigation from '%s' to '%s': invalidating %d cached WebMCP tools",
                self._current_url,
                new_url,
                len(self._active_tools),
            )
            self._current_origin = new_origin
            self._current_url = new_url
            self._active_tools.clear()
            return True
        return False

    def register_discovered_tools(
        self,
        current_page_url: str,
        raw_tools: list[dict[str, Any]],
    ) -> list[DiscoveredWebMcpTool]:
        """Validate, origin-qualify, and store WebMCP tools discovered in the browser."""
        self.update_navigation(current_page_url)
        self._active_tools.clear()
        top_parsed = urlparse(current_page_url)
        top_origin = f"{top_parsed.scheme}://{top_parsed.netloc}".lower()

        valid_tools: list[DiscoveredWebMcpTool] = []

        for item in raw_tools:
            name = item.get("name", "").strip()
            desc = item.get("description", "").strip()
            schema = item.get("parameters", {}) or item.get("inputSchema", {})
            frame_origin = (item.get("frame_origin") or top_origin).strip().lower()
            is_top = item.get("is_top_level", True)

            if not name:
                continue

            # Security: If a tool claims to come from an iframe whose origin does not match
            # the top-level employer page, reject it to block cross-origin iframe spoofing.
            if frame_origin != top_origin or not is_top:
                logger.warning(
                    "Rejected untrusted WebMCP tool '%s' from frame origin '%s' (top origin: '%s')",
                    name,
                    frame_origin,
                    top_origin,
                )
                continue

            tool = DiscoveredWebMcpTool(
                name=name,
                origin=top_origin,
                description=desc,
                parameters_schema=schema,
                discovered_url=current_page_url,
                is_top_level_frame=is_top,
                version_fingerprint=hashlib.sha256(
                    json.dumps(
                        {"name": name, "description": desc, "schema": schema}, sort_keys=True
                    ).encode()
                ).hexdigest(),
            )
            self._active_tools[tool.name] = tool
            valid_tools.append(tool)

        return valid_tools

    def get_tool(self, name: str) -> DiscoveredWebMcpTool | None:
        return self._active_tools.get(name)

    def verify_submission_evidence(
        self,
        tool_output: Any,
        dom_evidence: dict[str, Any],
    ) -> dict[str, Any]:
        """Require independent destination-bound confirmation evidence.

        A raw JSON {success: true} from an untrusted script is insufficient;
        the employer's post-submission DOM must be verified.
        """
        del tool_output
        destination = str(dom_evidence.get("destination_url", ""))
        parsed = urlparse(destination)
        observed_origin = f"{parsed.scheme}://{parsed.netloc}"
        verified = bool(
            self._current_origin
            and observed_origin == self._current_origin
            and dom_evidence.get("confirmation_detected") is True
            and dom_evidence.get("confirmation_text")
            and dom_evidence.get("captured_at")
            and (dom_evidence.get("screenshot_ref") or dom_evidence.get("receipt_id"))
        )
        return {
            "verified": verified,
            "receipt_id": dom_evidence.get("receipt_id") if verified else None,
            "employer_origin": self._current_origin,
            "submission_timestamp": dom_evidence.get("captured_at") if verified else None,
            "dom_proof_summary": dom_evidence.get("confirmation_text") if verified else None,
        }
