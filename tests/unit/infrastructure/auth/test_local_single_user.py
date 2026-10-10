"""Unit tests for local single-user authentication.

The local-first model is one candidate behind a loopback-bound API, with an
optional shared token that exists so a browser tab on another site cannot
drive the API. What is pinned here is the part that goes wrong quietly:
`require_token` used to be stored and then ignored, so a deployment that asked
for a token and configured none ran with no authentication at all and looked
exactly like one that had not asked. It now refuses to start, and the token
itself is never exposed - not in an error, not in a repr.
"""

from __future__ import annotations

import pytest

from app.config.settings import ConfigurationError
from app.domain.common.errors import NeedsUserActionError
from app.infrastructure.auth.local_single_user import (
    TOKEN_HEADER,
    LocalSingleUserAuth,
    normalize_headers,
)

pytestmark = pytest.mark.unit


class TestRequireToken:
    def test_requiring_a_token_without_one_fails_fast(self) -> None:
        """A token that was asked for and never supplied is not "no token", it
        is a misconfiguration that would silently disable authentication."""
        with pytest.raises(ConfigurationError, match="APP_AUTH__REQUIRE_TOKEN"):
            LocalSingleUserAuth(api_token="", require_token=True)

    def test_requiring_a_token_with_one_is_enforced(self) -> None:
        auth = LocalSingleUserAuth(api_token="s3cret", require_token=True)

        assert auth.is_token_required is True

    def test_an_unset_token_and_no_requirement_stays_open(self) -> None:
        """Local-first: the default is the loopback-only API with no token."""
        auth = LocalSingleUserAuth()

        assert auth.is_token_required is False

    def test_a_configured_token_is_enforced_even_without_the_requirement(self) -> None:
        """Setting a token and leaving it inert would be a nasty surprise."""
        assert LocalSingleUserAuth(api_token="s3cret").is_token_required is True


class TestAuthenticate:
    async def test_the_candidate_authenticates_with_no_token_configured(self) -> None:
        principal = await LocalSingleUserAuth().authenticate({})

        assert principal is not None
        assert principal.is_local is True

    async def test_a_missing_token_is_a_pause_not_a_refusal(self) -> None:
        auth = LocalSingleUserAuth(api_token="s3cret", require_token=True)

        with pytest.raises(NeedsUserActionError) as paused:
            await auth.authenticate({})

        assert TOKEN_HEADER in paused.value.prompt

    async def test_a_wrong_token_is_rejected(self) -> None:
        auth = LocalSingleUserAuth(api_token="s3cret", require_token=True)

        with pytest.raises(NeedsUserActionError):
            await auth.authenticate({"x-api-token": "wrong"})

    async def test_the_right_token_authenticates_the_only_candidate(self) -> None:
        auth = LocalSingleUserAuth(api_token="s3cret", require_token=True)

        principal = await auth.authenticate({TOKEN_HEADER: "s3cret"})

        assert principal is not None
        assert str(principal.candidate_id) == "local-candidate"

    async def test_the_header_is_matched_case_insensitively(self) -> None:
        auth = LocalSingleUserAuth(api_token="s3cret")

        assert await auth.authenticate({"X-API-Token": "s3cret"}) is not None


class TestRepr:
    def test_the_token_is_never_reprs(self) -> None:
        assert "s3cret" not in repr(LocalSingleUserAuth(api_token="s3cret"))


class TestNormalizeHeaders:
    def test_a_mapping_is_flattened_to_strings(self) -> None:
        assert normalize_headers({"X-API-Token": "s3cret"}) == {"X-API-Token": "s3cret"}

    def test_an_empty_object_stays_empty(self) -> None:
        assert normalize_headers(None) == {}
