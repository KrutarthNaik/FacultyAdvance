# Implementation Status — FacultyAdvance

## Features Implemented
- **Faculty Activity Editing & Deletion (Frontend):**
  - Connected existing backend `PATCH /api/activities/{id}/`, `DELETE /api/activities/{id}/`, and `POST /api/activities/{id}/evidence/` APIs to the faculty `Activities` interface in `frontend/src/App.jsx`.
  - Reused the single `activity-form` component for both creation and editing, prepopulating saved fields (`category`, `activity_date`, `title`, `authors`, `journal_or_venue`, `doi`, `organizer`, `role_or_level`, `description`) and displaying current attached evidence metadata.
  - Added an accessible confirmation modal dialog (`role="dialog"`) before deleting eligible activities, refreshing the activity list and lock state after create, update, and delete operations.
  - Added status-aware row actions (`Edit` and `Delete` for editable records; `Locked` badge with actions withheld for locked appraisal records), reviewer note display, `REVISION` status banner, and inline + banner API validation/conflict error handling.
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
- `frontend/src/App.jsx`: Added activity edit mode reusing the existing activity form, prepopulation of saved fields, delete confirmation dialog, per-item & active-period lock/revision awareness, field-level & banner API error display, and list refresh after mutations.
- `frontend/src/App.test.jsx`: Added Vitest coverage for activity editing, prepopulation, validation error display, confirmation-dialog deletion, locked-period action prevention, and revision-requested unlocking.
- `IMPLEMENTATION_STATUS.md`: Updated implementation status.

## Database Migrations
- None required (existing backend `ActivityViewSet` CRUD endpoints and `0008`/`0009` migrations are reused).

## Tests Performed
- **Frontend Vitest Suite:** `npm --prefix FacultyAdvance\frontend test` — 8/8 passed (`App.test.jsx`), including activity edit prepopulation, API validation error handling, delete confirmation modal, `REVISION` unlocking, and locked-state action blocking.
- **Frontend Production Build:** `npm --prefix FacultyAdvance\frontend run build` — Vite v5.4.21 built cleanly with 0 errors (`1643 modules transformed`).

## Known Limitations
- Git CLI executable is not installed on the system PATH in this Windows environment (`CommandNotFoundException: git`), preventing automated execution of `git commit` and `git push`.

## Remaining Tasks
- Multi-tier institutional hierarchy and committee review stages.
- Full 3-legged ORCID OAuth work synchronization.
