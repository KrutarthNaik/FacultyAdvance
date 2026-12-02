# Implementation Status — FacultyAdvance

## Features Implemented
- **Backend Root URL (`/`) Status & Routing Fix:**
  - Added public `BackendRootView` at `""` (`/`) in `backend/config/urls.py` sharing database-connectivity verification (`_database_is_available()`) with `HealthCheckView`.
  - Returns `200 OK` (`503 Service Unavailable` if DB is unreachable) with `application`, `service`, `status`, and available endpoint paths (`/api/`, `/api/health/`, `/django-admin/`) without exposing secrets or environment details, while preserving `/django-admin/` and `/api/`.
- **Single Active Appraisal Period Enforcement:**
  - Enforced at both the application layer (`AppraisalPeriod.clean()`, `AppraisalPeriod.save()`, `AppraisalPeriod.activate()`) and the database layer (`UniqueConstraint` on `is_active=True` and `CheckConstraint` enforcing `end_date > start_date`) that at most one `AppraisalPeriod` can be active simultaneously.
  - Validated `start_date < end_date` and prevented overlapping period date ranges before deactivating any previously active period; disabled period deletion to preserve historical periods and submissions.
  - Centralized deterministic period selection (`get_active_appraisal_period()`) and rejected submissions targeting inactive or mismatched periods.
- **Appraisal Score Recalculation & Immutable Score Snapshots:**
  - Centralized appraisal score calculation, editable-appraisal recalculation, snapshot construction, and submission/resubmission persistence in `backend/core/services.py`; excluded `PENDING` and `REJECTED` activities; preserved locked submission scores/snapshots; versioned snapshots across revisions.
- **Controlled Appraisal Revision and Resubmission Workflow:**
  - Distinct `REVISION` status in `Draft -> Submitted -> Revision Requested -> Edited -> Resubmitted -> Reviewed` with mandatory reviewer comments, period-isolated editing, automatic re-locking on resubmission, and preserved review history.
- **Frontend Appraisal Lock UX Improvement:**
  - Upfront appraisal lock detection in `Activities` and `Research`, disabled activity creation/import when locked, informational lock banners, and normalized error handling.
- **Appraisal Activity Locking After Submission (Backend):**
  - Backend and model-level immutability for faculty activities belonging to locked appraisal submissions.
- **Department Modification Restriction & Authorized Administrator Assignment:**
  - Read-only `department` on self-service profile APIs (`/api/auth/me/`) for non-admins; admin-only updates via `/api/users/{id}/` with audit logging.

## Files Modified
- `backend/config/urls.py`: Registered `BackendRootView` at `""` (`/`) alongside `django-admin/` and `api/`.
- `backend/core/views.py`: Added `_database_is_available()` and `BackendRootView`, shared with `HealthCheckView`.
- `backend/core/tests.py`: Added `BackendRootRoutingTests` verifying `/`, DB-unavailable `503` behavior, `/django-admin/`, `/api/health/`, and `/api/`.
- `IMPLEMENTATION_STATUS.md`: Updated implementation status.

## Database Migrations
- None required for the root routing fix (`0008` and `0009` from earlier tasks remain applied).

## Tests Performed
- **Django System Check:** `python manage.py check` — 0 issues.
- **Root Routing & Health Check Suites:** `python manage.py test core.tests.BackendRootRoutingTests core.tests.NotificationWorkflowTests` — 11/11 passed (`47.669s`).
- **Live Endpoint Verification:**
  - `http://127.0.0.1:8000/` -> `HTTP 200` (`{"application":"FacultyAdvance","service":"backend","status":"ok","endpoints":{"api":"/api/","health":"/api/health/","admin":"/django-admin/"}}`)
  - `http://127.0.0.1:8000/django-admin/` -> `HTTP 302` -> `/django-admin/login/` (`HTTP 200`, Django Admin login page)
  - `http://127.0.0.1:8000/api/` -> `HTTP 401` unauthenticated (`{"detail":"Authentication credentials were not provided."}`) / `HTTP 200` DRF API root when authenticated
  - `http://localhost:5173/` -> `HTTP 200` (FacultyAdvance Vite React SPA)

## Known Limitations
- Git CLI executable is not installed on the system PATH in this Windows environment (`CommandNotFoundException: git`), preventing automated execution of `git commit` and `git push`.

## Remaining Tasks
- Multi-tier institutional hierarchy and committee review stages.
- Full 3-legged ORCID OAuth work synchronization.
