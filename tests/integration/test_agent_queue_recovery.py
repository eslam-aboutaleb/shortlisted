"""Real Redis delivery and worker loss over the production batch loop."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest
from celery import Celery
from redis import Redis
from tests.integration.test_agent_baseline_sql import (  # noqa: F401
    batch,
    engine,
    migrated_database,
)

from app.domain.automation.batch import BatchRunStatus
from app.domain.ports import OperationMode
from app.workers.batch import TASK_NAME

# ruff: noqa: F811
pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]


async def test_redis_redelivery_after_worker_loss_keeps_one_application_per_job(
    batch, migrated_database, tmp_path
):
    run, factory = batch
    broker_url = f"redis://127.0.0.1:{os.environ.get('REDIS_TEST_PORT', '6379')}/14"
    broker = Redis.from_url(broker_url, socket_connect_timeout=2, socket_timeout=2)
    assert broker.ping(), "Phase 0 requires a real Redis broker"
    queue = "baseline-" + uuid.uuid4().hex
    barrier = queue + ":barrier"
    producer = Celery("baseline-producer", broker=broker_url)
    processes = []
    files = []

    def worker():
        output = (tmp_path / f"worker-{len(processes)}.log").open("w")
        files.append(output)
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "celery",
                "-A",
                "tests.fixtures.batch_queue_app:app",
                "worker",
                "--pool=solo",
                "--concurrency=1",
                "-Q",
                queue,
                "--without-gossip",
                "--without-mingle",
                "--without-heartbeat",
                "--loglevel=WARNING",
            ],
            cwd=ROOT,
            stdout=output,
            stderr=subprocess.STDOUT,
            env={
                **os.environ,
                "PYTHONPATH": str(ROOT / "backend") + os.pathsep + str(ROOT),
                "BASELINE_DATABASE_URL": migrated_database,
                "BASELINE_BROKER_URL": broker_url,
            },
        )
        processes.append(process)
        return process

    try:
        first = worker()
        producer.send_task(
            "baseline.prepare",
            args=[str(run.id), str(run.candidate_id), barrier],
            queue=queue,
        )
        deadline = time.monotonic() + 20
        while not broker.exists(barrier + ":entered"):
            assert first.poll() is None, (tmp_path / "worker-0.log").read_text()
            assert time.monotonic() < deadline, (tmp_path / "worker-0.log").read_text()
            await asyncio.sleep(0.1)
        first.kill()
        await asyncio.to_thread(first.wait, timeout=5)
        broker.set(barrier + ":released", "1", ex=60)
        second = worker()
        deadline = time.monotonic() + 30
        while True:
            async with factory() as uow:
                current = await uow.repositories.batch_runs.get(
                    run.id, candidate_id=run.candidate_id
                )
                await uow.commit()
            if current.status == BatchRunStatus.NEEDS_ATTENTION:
                break
            assert second.poll() is None, (tmp_path / "worker-1.log").read_text()
            assert time.monotonic() < deadline, (tmp_path / "worker-1.log").read_text()
            await asyncio.sleep(0.2)
        async with factory() as uow:
            applications = await uow.repositories.applications.list_by_status(
                candidate_id=run.candidate_id
            )
            assert len(applications.items) == 2
            assert current.succeeded == 0
    finally:
        for process in processes:
            if process.poll() is None:
                process.terminate()
                try:
                    await asyncio.to_thread(process.wait, timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    await asyncio.to_thread(process.wait, timeout=5)
        for output in files:
            output.close()
        broker.delete(
            queue, barrier + ":entered", barrier + ":released", barrier + ":continue"
        )
        broker.close()
        producer.close()


async def test_acceptance_worker_consumes_a_real_production_preparation_batch(
    batch, migrated_database, tmp_path
):
    run, factory = batch
    broker_url = f"redis://127.0.0.1:{os.environ.get('REDIS_TEST_PORT', '6379')}/14"
    queue = "acceptance-" + uuid.uuid4().hex
    producer = Celery("acceptance-producer", broker=broker_url)
    logfile = tmp_path / "acceptance-worker.log"
    with logfile.open("w") as output:
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "celery",
            "-A",
            "tests.fixtures.acceptance_worker:celery_app",
            "worker",
            "--pool=solo",
            "--concurrency=1",
            "-Q",
            queue,
            "--without-gossip",
            "--without-mingle",
            "--without-heartbeat",
            "--loglevel=WARNING",
            cwd=ROOT,
            stdout=output,
            stderr=subprocess.STDOUT,
            env={
                **os.environ,
                "PYTHONPATH": str(ROOT / "backend") + os.pathsep + str(ROOT),
                "APP_DATABASE__URL": migrated_database,
                "APP_DATABASE__SYNC_URL": migrated_database.replace(
                    "+asyncpg", "+psycopg"
                ),
                "APP_QUEUE__REDIS_URL": broker_url,
            },
        )
        try:
            producer.send_task(
                TASK_NAME, args=[str(run.id), str(run.candidate_id)], queue=queue
            )
            deadline = time.monotonic() + 30
            while True:
                async with factory() as uow:
                    current = await uow.repositories.batch_runs.get(
                        run.id, candidate_id=run.candidate_id
                    )
                    await uow.commit()
                if current.status == BatchRunStatus.NEEDS_ATTENTION:
                    break
                assert process.returncode is None, logfile.read_text()
                assert time.monotonic() < deadline, logfile.read_text()
                await asyncio.sleep(0.2)
            async with factory() as uow:
                items = await uow.repositories.batch_runs.list_items(run.id)
                applications = await uow.repositories.applications.list_by_status(
                    candidate_id=run.candidate_id
                )
                assert len(applications.items) == 2
                assert all(item.application_id is not None for item in items)
                assert all(
                    record.mode == OperationMode.PREPARE_ONLY
                    for record in applications.items
                )
                assert current.succeeded == 0
        finally:
            if process.returncode is None:
                process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), timeout=5)
                except TimeoutError:
                    process.kill()
                    await asyncio.wait_for(process.wait(), timeout=5)
            producer.close()
            broker = Redis.from_url(
                broker_url, socket_connect_timeout=2, socket_timeout=2
            )
            broker.delete(queue)
            broker.close()
