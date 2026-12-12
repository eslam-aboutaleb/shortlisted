"""Pasted Ashby postings retain the source identity used for verification."""

import pytest

from app.infrastructure.sources.ashby import AshbySource
from app.infrastructure.sources.generic import GenericSource
from app.interfaces.api.routers.mcp_facade import _source_for_url

pytestmark = pytest.mark.unit


def test_ashby_import_uses_native_board_with_consistent_company():
    source = _source_for_url("https://jobs.ashbyhq.com/supabase/posting/application")
    assert isinstance(source, AshbySource)
    assert source._board_slug == "supabase"
    assert source._company == "supabase"


def test_lookalike_host_stays_generic():
    assert isinstance(
        _source_for_url("https://jobs.ashbyhq.com.example.test/supabase/posting"),
        GenericSource,
    )
