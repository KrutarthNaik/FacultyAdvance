# Implementation Status — FacultyAdvance

## Features Implemented
- **Faculty Profile Management Interface & Self-Service Validation:**
  - Upgraded the React `Profile` view (`frontend/src/App.jsx`) to display and edit all permitted personal, contact, and scholarly fields (`first_name`, `last_name`, `email`, `phone`, `orcid_id`, `google_scholar_url`) while displaying institution-managed fields (`username`, `role`, `employee_code`, `department`, `designation`) in a dedicated read-only panel.
  - Added automatic reload on mount, post-save reload from `GET /api/auth/me/`, manual **Reload profile** and **Reset changes** actions, structured success feedback (including email re-verification notice when email changes), and both top-level alert and per-field inline validation errors.
  - Hardened `UserSerializer` and `MeView` (`backend/core/serializers.py`, `backend/core/views.py`) with `self_service` read-only enforcement, read-only `email_verified` status exposure, blank-string-to-`NULL` normalization for `orcid_id`, format validation for phone/ORCID/Google Scholar URL, and duplicate email/ORCID checks.
- **Backend Root URL (`/`) Status & Routing Fix:**
  - Added public `BackendRootView` at `""` (`/`) in `backend/config/urls.py` returning `200 OK` (`503` if DB unreachable) with application status and endpoint map while preserving `/django-admin/` and `/api/`.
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
- `frontend/src/App.jsx`: Implemented complete faculty profile management UI with permitted personal & scholarly fields, read-only institutional panel, inline/banner validation errors, success messages, and persisted profile reload.
- `frontend/src/styles.css`: Added `.field-error`, `.readonly-input`, and `input[aria-invalid="true"]` styles consistent with the design system.
- `frontend/src/App.test.jsx`: Added Vitest tests verifying permitted profile editing, persisted reload, read-only institutional fields, and validation error display.
- `backend/core/serializers.py`: Enhanced `UserSerializer` with `self_service` read-only guards, `email_verified` read-only field, and validation for `first_name`, `last_name`, `email`, `phone`, `orcid_id`, and `google_scholar_url`.
- `backend/core/views.py`: Updated `MeView` to pass `self_service=True`, refresh persisted user state, and record `changed_fields` in audit events.
- `backend/core/tests.py`: Added `FacultyProfileManagementTests` covering permitted edits, reload persistence, blank/invalid/duplicate validation, and privilege escalation prevention.
- `IMPLEMENTATION_STATUS.md`: Updated implementation status.

## Database Migrations
- None required (`User` already contains all profile fields; migrations `0008` and `0009` remain applied).

## Tests Performed
- **Django System Check:** `python manage.py check` — 0 issues.
- **Backend Profile & Security Test Suites:** `python manage.py test core.tests.FacultyProfileManagementTests core.tests.DepartmentSecurityTests` — 9/9 passed (`18.977s`).
- **Frontend Vitest Suite:** `npm --prefix FacultyAdvance\frontend test` — 6/6 passed (`App.test.jsx`).
- **Frontend Production Build:** `npm --prefix FacultyAdvance\frontend run build` — Vite v5.4.21 built cleanly with 0 errors (`1643 modules transformed`).

## Known Limitations
- Git CLI executable is not installed on the system PATH in this Windows environment (`CommandNotFoundException: git`), preventing automated execution of `git commit` and `git push`.

## Remaining Tasks
- Multi-tier institutional hierarchy and committee review stages.
- Full 3-legged ORCID OAuth work synchronization.
