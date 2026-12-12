#!/usr/bin/env python3
"""Offline quality gates plus optional real SQL/browser acceptance journeys.

backend/.venv/bin/python scripts/benchmark_reliability.py --output work/benchmark.json --full
Set APP_TEST__DATABASE_URL and REDIS_TEST_PORT to disposable infrastructure.
No production employer submission or paid model call is performed.
"""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from datetime import UTC, datetime
import json
from pathlib import Path
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.application.capabilities.external import CATALOG
from app.application.capabilities.reads import application_progress
from app.application.candidate.host_parse import prepare_cv_parse, record_cv_parse
from app.application.job.diagnostics import search_diagnostics
from app.domain.candidate.career import ResumeDocument
from app.domain.common.ids import CandidateId, ResumeId
from app.domain.job.remote_eligibility import assess_remote_eligibility
from app.domain.resume.tailoring import extract_blocks
from app.infrastructure.db.uow import InMemoryUnitOfWork
from app.infrastructure.resume.rendering import build_render_blocks
from app.interfaces.mcp.tool_groups import focused_tools


async def run() -> dict:
    dataset = json.loads((ROOT / "tests/fixtures/reliability/journeys.json").read_text())
    cases = []
    false_eligible = 0
    false_excluded = 0
    for case in dataset["eligibility"]:
        started = time.perf_counter()
        result = assess_remote_eligibility(
            case["text"],
            candidate_country=case["country"],
            posting_url="https://employer.invalid/job",
            observed_at=datetime.now(UTC),
            source_name="fixture",
            verified=True,
        )
        false_eligible += result.status == "ELIGIBLE" and case["expected"] != "ELIGIBLE"
        false_excluded += result.status != "ELIGIBLE" and case["expected"] == "ELIGIBLE"
        cases.append(
            {
                "id": case["id"],
                "passed": result.status == case["expected"],
                "actual": result.status,
                "expected": case["expected"],
                "latency_ms": round((time.perf_counter() - started) * 1000, 3),
            }
        )
    parse_payloads = []
    for case in dataset["cv_layouts"]:
        started = time.perf_counter()
        doc = ResumeDocument(
            id=ResumeId("cv"),
            candidate_id=CandidateId("benchmark"),
            filename="cv.pdf",
            content_type="application/pdf",
            content_hash="fixture-hash",
            storage_object_id="local",
            size_bytes=len(case["text"]),
            text=case["text"],
        )
        async with InMemoryUnitOfWork() as uow:
            await uow.repositories.resumes.add(doc)
            await uow.commit()
            task = await prepare_cv_parse(uow, doc.candidate_id, doc.id)
            refs = [line["id"] for line in task["lines"] if line["section"] == "skill"] or [3]
            reply = {
                "content_hash": doc.content_hash,
                "fields": {},
                "facts": [{"category": "skill", "line_ids": refs}],
            }
            await record_cv_parse(uow, doc.candidate_id, doc.id, **reply)
            cached = await prepare_cv_parse(uow, doc.candidate_id, doc.id)
            parse_payloads.append(
                {
                    "id": case["id"],
                    "task_estimated_tokens": len(json.dumps(task)) // 4,
                    "reply_estimated_tokens": len(json.dumps(reply)) // 4,
                    "cached_estimated_tokens": len(json.dumps(cached)) // 4,
                }
            )
        blocks = build_render_blocks(extract_blocks(case["text"]))
        rendered = " ".join(
            " ".join([block.name or "", block.heading or "", *(line.text for line in block.lines)])
            for block in blocks
        )
        tokens = lambda value: Counter(re.findall(r"\w+", value.casefold()))
        preserved = tokens(case["text"]) == tokens(rendered)
        cases.append(
            {
                "id": "cv-" + case["id"],
                "passed": preserved and cached["already_parsed"],
                "word_preservation": preserved,
                "latency_ms": round((time.perf_counter() - started) * 1000, 3),
            }
        )
    for kind, health, expected in [
        (
            "timeout",
            {"feed": {"last_fetch_status": "failed", "last_error": "deadline exceeded"}},
            "source_failure",
        ),
        ("unavailable", {"feed": {"last_fetch_status": "unavailable"}}, "source_unavailable"),
        ("no-matches", {"feed": {"last_fetch_status": "ok"}}, "no_matches"),
    ]:
        result = search_diagnostics(
            jobs=[],
            excluded=[],
            source_health=health,
            sources_queried=0 if kind == "unavailable" else 1,
        )
        cases.append({"id": "search-" + kind, "passed": result["outcome"] == expected})
    from types import SimpleNamespace
    from app.domain.ports import ApplicationStatus

    for status, confirmed in [
        ("READY_FOR_REVIEW", False),
        ("DRY_RUN_COMPLETED", False),
        ("SUBMITTING", False),
        ("SUBMISSION_UNCERTAIN", False),
        ("SUBMITTED", True),
    ]:
        record = SimpleNamespace(
            status=ApplicationStatus(status),
            submitted_at=datetime.now(UTC) if confirmed else None,
            confirmation_evidence={"receipt": "fixture"} if confirmed else None,
        )
        progress = application_progress(record)
        cases.append(
            {
                "id": "application-" + status.lower(),
                "passed": progress["submission_confirmed"] == confirmed
                and (
                    status not in {"SUBMITTING", "SUBMISSION_UNCERTAIN"}
                    or progress["requires_reconciliation"]
                ),
            }
        )
    descriptors = [tool.descriptor() for tool in CATALOG]
    schema_sizes = {
        group: len(json.dumps(focused_tools(descriptors, group))) // 4
        for group in ("all", "search", "cv", "apply", "review")
    }
    return {
        "dataset_version": dataset["version"],
        "cases": cases,
        "false_eligible": false_eligible,
        "false_excluded": false_excluded,
        "passed": all(case["passed"] for case in cases) and false_eligible == 0,
        "tool_schema_estimated_tokens": schema_sizes,
        "cv_payloads": parse_payloads,
        "token_method": "JSON characters / 4; estimate, excludes host system context",
        "production_submissions": 0,
        "paid_provider_calls": 0,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=ROOT / "var/reliability-benchmark.json")
    parser.add_argument("--full", action="store_true")
    args = parser.parse_args()
    result = asyncio.run(run())
    if args.full:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        junit = args.output.with_suffix(".junit.xml")
        log = args.output.with_suffix(".acceptance.log")
        started = time.perf_counter()
        with log.open("w") as stream:
            run_result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "-c",
                    "pyproject.toml",
                    "-m",
                    "",
                    "../tests/integration/test_mcp_client_workflow.py",
                    "../tests/integration/test_mcp_stdio.py",
                    "../tests/unit/application/application/test_submit.py",
                    "../tests/integration/test_mcp_discovery_workflow.py",
                    "../tests/integration/test_host_cv_parse_sql.py",
                    "../tests/browser/test_application_flow.py",
                    "../tests/browser/test_submission.py",
                    "../tests/browser/test_interrupts.py",
                    "../tests/browser/test_tailoring_roundtrip.py",
                    "--tb=short",
                    f"--junitxml={junit.resolve()}",
                ],
                cwd=ROOT / "backend",
                stdout=stream,
                stderr=subprocess.STDOUT,
            )
        suites = ET.parse(junit).getroot() if junit.exists() else None
        totals = (
            {
                key: sum(int(suite.get(key, "0")) for suite in suites.findall("testsuite"))
                for key in ("tests", "failures", "errors", "skipped")
            }
            if suites is not None
            else {}
        )
        result["acceptance"] = {
            "exit_code": run_result.returncode,
            "duration_seconds": round(time.perf_counter() - started, 2),
            **totals,
            "log": str(log),
            "junit": str(junit),
        }
        result["passed"] = result["passed"] and run_result.returncode == 0
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2))
    print(
        json.dumps(
            {
                "passed": result["passed"],
                "output": str(args.output),
                "cases": len(result["cases"]),
                "false_eligible": result["false_eligible"],
            }
        )
    )
    raise SystemExit(0 if result["passed"] else 1)


if __name__ == "__main__":
    main()
