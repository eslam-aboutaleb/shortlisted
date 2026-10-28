"""Build a final-value snapshot from the owned plan and the live browser."""

import base64
import json
from dataclasses import asdict
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from app.domain.application.authorization import snapshot_hash
from app.domain.common.errors import NeedsUserActionError


async def final_snapshot(
    *, record: Any, job: Any, entry: Any, resumes: Any, resume_id: str | None
) -> dict[str, Any]:
    if entry is None or entry.outcome is None or entry.outcome.pause is not None:
        raise NeedsUserActionError(
            "Fill the application and resolve its questions before final review."
        )
    plan = entry.outcome.plan
    selected = str(plan.resume_id) if plan.resume_id else None
    if resume_id is not None and selected != resume_id:
        raise NeedsUserActionError(
            "The selected CV differs from the attached CV. Refill and review the application."
        )
    resume = next((item for item in resumes if str(item.id) == selected), None)
    if selected and resume is None:
        raise NeedsUserActionError("The attached CV is no longer available.")
    page = entry.run.driver.page
    form = await entry.run.adapter.extract_form(page, step_index=entry.run.checkpoint.step_index)
    if await entry.run.adapter.detect_auth_requirement(
        page
    ) or await entry.run.adapter.detect_captcha(page):
        raise NeedsUserActionError(
            "Resolve the employer login or challenge before reviewing submission."
        )
    live_values = await page.evaluate(
        """() => Array.from(document.querySelectorAll('input,select,textarea'))
          .filter(el => !['password','hidden','submit','button'].includes(el.type))
          .map(el => ({name: el.name, id: el.id,
            value: el.type === 'file'
              ? Array.from(el.files || []).map(file => file.name).join(', ')
              : ['checkbox','radio'].includes(el.type)
                ? (el.checked ? el.value : '') : el.value}))"""
    )

    def observed_value(field: Any) -> str | None:
        matching = [
            value
            for value in live_values
            if value["name"] == (field.name or field.field_id) or value["id"] == field.field_id
        ]
        return (
            ", ".join(str(value["value"]) for value in matching if value["value"])
            if matching
            else field.current_value
        )

    url = urlsplit(str(page.url))
    recipient = urlunsplit((url.scheme, url.netloc, url.path, url.query, ""))
    observed = [
        {
            "id": field.field_id,
            "label": field.label,
            "kind": field.kind.value,
            "required": field.required,
            "value": observed_value(field),
        }
        for field in form.fields
    ]
    current_by_id = {field["id"]: field["value"] for field in observed}
    if any(
        field.required and field.kind.value != "FILE" and not observed_value(field)
        for field in form.fields
    ):
        raise NeedsUserActionError(
            "Required values are blank on the employer form. Complete them before final review."
        )
    fields = [
        {
            **asdict(field),
            "answer": current_by_id.get(field.field_id, field.answer)
            if field.kind.value != "FILE"
            else field.answer,
        }
        for field in plan.fields
    ]
    return {
        "candidate_id": str(record.candidate_id),
        "application_id": str(record.id),
        "job_id": str(record.job_id),
        "employer": job.company,
        "posting_url": job.apply_url or job.url,
        "recipient": recipient,
        "origin": f"{url.scheme}://{url.netloc}",
        "resume_id": selected,
        "resume_hash": resume.content_hash if resume else None,
        "resume_label": resume.label if resume else None,
        "fields": fields,
        "observed_fields": observed,
        "attachments": [str(item) for item in entry.outcome.attachments],
    }


def preview_token(snapshot: dict[str, Any], now: datetime, signer: Any) -> str:
    data = json.dumps(
        {
            "purpose": "submission-preview-v1",
            "candidate": snapshot["candidate_id"],
            "application": snapshot["application_id"],
            "hash": snapshot_hash(snapshot),
            "expires": int((now + timedelta(minutes=10)).timestamp()),
        },
        sort_keys=True,
    ).encode()
    return base64.urlsafe_b64encode(data).decode() + "." + str(signer.sign(data))


def verify_preview(token: str | None, snapshot: dict[str, Any], now: datetime, signer: Any) -> None:
    try:
        encoded, signature = (token or "").rsplit(".", 1)
        data = base64.urlsafe_b64decode(encoded)
        if not signer.verify(data, signature):
            raise ValueError("signature")
        payload = json.loads(data)
        if (
            payload["purpose"] != "submission-preview-v1"
            or payload["candidate"] != snapshot["candidate_id"]
            or payload["application"] != snapshot["application_id"]
            or payload["hash"] != snapshot_hash(snapshot)
            or payload["expires"] <= now.timestamp()
        ):
            raise ValueError("scope or version")
    except (ValueError, KeyError, TypeError) as exc:
        raise NeedsUserActionError(
            "Review the final application preview again before approving."
        ) from exc
