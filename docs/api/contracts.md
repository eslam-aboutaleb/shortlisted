# Executable API contracts

The complete inventory is stored in `route-inventory.json`; regenerate it with `PYTHONPATH=backend backend/.venv/bin/python scripts/api_route_inventory.py`. Contract tests compare that file with the current application. The route inventory is built from FastAPI's registered route contexts and OpenAPI operations. Contract tests reject repeated verb/path pairs, repeated operation IDs and stale scaffold registrations. Source configuration and compliance administration are deliberately absent from the public schema; `GET /api/assistant/capabilities` reports `source_administration` as `unavailable` with reason `NOT_SUPPORTED`.

| Advertised operation | Handler / existing application service | Persisted evidence | Tests |
| --- | --- | --- | --- |
| `GET /api/resumes` | `resumes.list_resumes` | Candidate-owned resume rows | `tests/integration/test_resumes_api.py` |
| `POST /api/profile/facts` | `profile.create_fact` / `create_manual_fact` | Server-owned USER provenance and exact user-input evidence; application use disabled pending review | `tests/integration/test_profile_fact_create.py` |
| `GET /api/resumes/{resume_id}/versions` | `resumes.list_versions` / `read_resume_history` | Actual document lineage, immutable tailoring receipt IDs, timestamps and owner-scoped storage existence | `tests/integration/test_resume_versions_list.py` |
| `POST /api/resumes/{resume_id}/versions` | `resumes.create_version` / existing variant use case | A real derived document with its parent and label | `tests/integration/test_resumes_api.py`, `tests/integration/test_resume_versions_list.py` |
| `POST /api/resumes/{resume_id}/pdf` | `resumes.render_pdf` / existing renderer | Stored, validated PDF and immutable tailoring version | `tests/integration/test_resumes_api.py` |
| Source/compliance administration | Not advertised; requires a future privileged administration port | Public callers cannot change deployment restrictions | `tests/integration/test_source_compliance_api.py` |

History distinguishes selectable CV documents from immutable tailoring receipts. A receipt is not itself an application-selectable resume ID. File availability is checked through the existing owner-scoped storage port; it is not inferred from a filename or a nonempty storage reference. History returns neither full CV text nor storage object references.

Manual facts accept a statement and supported title/organization, not arbitrary evidence IDs or claimed CV provenance. They are recorded as user-authored and are excluded from application use until explicitly reviewed through the existing fact-edit flow. Creation does not certify a CV-derived or model-inferred claim.

Changed API surfaces are additionally checked through `frontend/e2e-acceptance/api-contract-integration.spec.ts`, which reads real persisted history from the UI, reloads it, checks mobile/desktop accessibility and records screenshots. Existing MCP preparation tests cover explicitly selected CV ownership and durable command receipts; broader application-selection persistence remains part of the workspace/convergence work.
