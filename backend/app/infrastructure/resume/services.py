"""Shared encrypted storage and artifact validation adapters for API and workers."""

import asyncio
from typing import Any

from app.config.settings import Settings
from app.domain.ports import Storage
from app.infrastructure.crypto.cipher import AesGcmCipher, EnvMasterKeyProvider
from app.infrastructure.resume.ats_validation import validate_ats_artifact
from app.infrastructure.storage.local import LocalStorage


def build_resume_storage(settings: Settings) -> Storage:
    return LocalStorage(
        root=settings.storage.local_root,
        cipher=AesGcmCipher(EnvMasterKeyProvider(settings.security.master_key)),
    )


class AtsValidationAdapter:
    async def validate(self, pdf_bytes: bytes, *, filename: str) -> dict[str, Any]:
        report = await asyncio.to_thread(validate_ats_artifact, pdf_bytes, filename=filename)
        return report.as_dict()
