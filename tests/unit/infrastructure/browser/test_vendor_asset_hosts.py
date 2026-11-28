"""An ATS's own CDN is declared per vendor so its single-page form can paint."""

from __future__ import annotations

from app.infrastructure.browser.routes import EgressPolicy, vendor_asset_hosts


def test_ashby_pages_may_load_their_script_cdn_and_the_invisible_captcha() -> None:
    hosts = vendor_asset_hosts("jobs.ashbyhq.com")
    assert {"cdn.ashbyprd.com", "www.recaptcha.net"} <= hosts
    policy = EgressPolicy.for_run(target_host="jobs.ashbyhq.com", extra_hosts=hosts)
    assert policy.check("https://cdn.ashbyprd.com/assets/app.js").allowed


def test_greenhouse_boards_get_their_own_cdn() -> None:
    assert "job-boards.cdn.greenhouse.io" in vendor_asset_hosts("job-boards.greenhouse.io")


def test_an_unknown_host_gets_nothing_extra() -> None:
    assert vendor_asset_hosts("careers.example.com") == set()
    assert vendor_asset_hosts("evilashbyhq.com") == set()


def test_ashby_may_reach_its_own_upload_bucket() -> None:
    host = "ashbyhq-infra-prd-main-app-uploaded-files-us-east-1.s3.us-east-1.amazonaws.com"
    assert host in vendor_asset_hosts("jobs.ashbyhq.com")
