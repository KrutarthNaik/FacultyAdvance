# Implementation Status — FacultyAdvance

## Features Implemented
- **Activity Evidence Management & Secure Preview/Download:**
  - Displayed all evidence documents associated with an activity across the `Activities` table, `Edit activity` form, and `Reviews` modal (`<EvidenceList />`, `<EvidenceRow />`), showing file type badges (`PDF`, `PNG`, `JPEG`) and original filenames.
  - Added secure inline preview (`GET /api/evidence/{id}/preview/`, `<EvidencePreviewModal />`) for supported types (`PDF` via `<iframe>`, `PNG`/`JPEG` via `<img>`) streamed over authenticated `Blob` requests with `Content-Disposition: inline`, `X-Content-Type-Options: nosniff`, `Cache-Control: private, no-store`, and a sandboxed `Content-Security-Policy`—avoiding query-string tokens, public `/media/` URLs, or exposed filesystem paths.
  - Preserved authorized attachment download (`GET /api/evidence/{id}/download/`) and added authorized evidence removal (`DELETE /api/evidence/{id}/`) for owning faculty when the appraisal period is unlocked (`409 Conflict` when locked) or administrators, recorded in `AuditLog`.
  - Extended `POST /api/activities/{id}/evidence/` and the `Activities` form to support multi-file uploads (`files` / `file`) using the existing `EvidenceDocument` foreign-key relationship without schema changes or breaking single-file callers.
  - Strengthened client-side and backend upload validation: non-empty size check, `EVIDENCE_UPLOAD_MAX_BYTES` size cap enforcement, allowed extension check (`.pdf`, `.png`, `.jpg`, `.jpeg`), declared MIME `content_type` verification, binary `%PDF-` signature / Pillow image header format verification, and existing `scan_uploaded_file` hook.
  - Enforced strict access control across upload, delete, preview, and download: faculty may only access/manage their own documents, HOD reviewers may only preview/download evidence for faculty in their assigned department, and administrators have authorized cross-department access.
- **Faculty Activity Editing & Deletion (Frontend):**
  - Connected existing backend `PATCH /api/activities/{id}/`, `DELETE /api/activities/{id}/`, and `POST /api/activities/{id}/evidence/` APIs to the faculty `Activities` interface in `frontend/src/App.jsx` reusing the single `activity-form` component, confirmation dialog deletion, and lock/revision-aware actions.
- **Faculty Profile Management Interface & Self-Service Validation:**
  - Full React `Profile` management UI with permitted personal & scholarly fields, read-only institutional panel, persisted reload, reset changes, validation errors, and `MeView`/`UserSerializer` self-service guards.
- **Backend Root URL (`/`) Status & Routing Fix:**
  - Public `BackendRootView` at `""` (`/`) in `backend/config/urls.py` returning `200 OK` (`503` if DB unreachable) with application status and endpoint map while preserving `/django-admin/` and `/api/`.
- **Single Active Appraisal Period Enforcement:**
  - Application and database-level (`UniqueConstraint` on `is_active=True`, `CheckConstraint` on `end_date > start_date`) enforcement of a single active `AppraisalPeriod`, non-overlapping date validation, safe atomic deactivation, deterministic period selection, and active-period submission guards.
- **Appraisal Score Recalculation & Immutable Score Snapshots:**
  - Centralized appraisal score calculation, editable-appraisal recalculation, snapshot construction, and versioned `AppraisalSubmissionSnapshot` persistence in `backend/core/services.py`; preserved locked submission scores.
- **Controlled Appraisal Revision and Resubmission Workflow:**
  - Distinct `REVISION` status in `Draft -> Submitted -> Revision Requested -> Edited -> Resubmitted -> Reviewed` with mandatory reviewer comments, period-isolated editing, automatic re-locking, and preserved review history.
- **Frontend Appraisal Lock UX & Backend Activity Locking:**
  - Upfront appraisal lock detection in `Activities` and `Research`, disabled activity creation/import when locked, informational lock banners, and backend/model-level immutability.
- **Department Modification Restriction & Authorized Administrator Assignment:**
  - Read-only `department` on self-service profile APIs (`/api/auth/me/`); admin-only updates via `/api/users/{id}/` with audit logging.

## Files Modified
- `backend/core/serializers.py`: Updated `EvidenceSerializer` to return `id`, `original_name`, `file_type`, `content_type`, `previewable`, `file` (authorized download route), `preview_url` (authorized inline preview route), and `uploaded_at` without exposing storage paths or public URLs.
- `backend/core/views.py`: Added `_check_evidence_read_access`, `_stream_evidence_response`, `_validate_single_evidence_upload`, `EvidencePreviewView`, and `EvidenceDetailView`; updated `EvidenceUploadView` for multi-file atomic uploads, strict ownership/lock checks, and extension + MIME + magic-byte/header validation.
- `backend/core/urls.py`: Registered `evidence/<int:evidence_id>/` (`evidence-detail`) and `evidence/<int:evidence_id>/preview/` (`evidence-preview`).
- `backend/core/tests.py`: Expanded `EvidenceSecurityTests` with coverage for multi-file uploads, serializer path non-exposure, declared MIME/empty-file validation, preview role/department permissions, and unlocked vs. locked evidence deletion.
- `frontend/src/App.jsx`: Added multi-file evidence selection, client-side upload validation, staged file management, `<EvidenceList />`, `<EvidenceRow />`, and `<EvidencePreviewModal />` across `Activities` and `Reviews`.
- `frontend/src/styles.css`: Added minimal styles for evidence rows, file-type pills, staged file chips, and preview modal frames.
- `frontend/src/App.test.jsx`: Added Vitest coverage for multi-file evidence display, file-type badges, and secure blob preview lifecycle.
- `IMPLEMENTATION_STATUS.md`: Updated implementation status.

## Database Migrations
- None required (`EvidenceDocument` already uses a many-to-one `ForeignKey` to `Activity` via `related_name="evidence"`, preserving all existing single-file records).

## Tests Performed
- **Django System Check:** `python FacultyAdvance\backend\manage.py check` — 0 issues.
- **Backend Evidence, Lock & Workflow Tests:** `python FacultyAdvance\backend\manage.py test core.tests.EvidenceSecurityTests core.tests.NotificationWorkflowTests core.tests.AppraisalSubmissionLockingTests` — 36/36 passed (`OK`).
- **Frontend Vitest Suite:** `npm --prefix FacultyAdvance\frontend test` — 9/9 passed (`App.test.jsx`).
- **Frontend Production Build:** `npm --prefix FacultyAdvance\frontend run build` — Vite v5.4.21 built cleanly in 5.12s (`1643 modules transformed`, 0 errors).

## Known Limitations
- Git CLI executable is not installed on the system PATH in this Windows environment (`CommandNotFoundException: git`), preventing automated execution of `git commit` and `git push`.

## Remaining Tasks
- Multi-tier institutional hierarchy and committee review stages.
- Full 3-legged ORCID OAuth work synchronization.
