# Implementation Status — FacultyAdvance

## Features Implemented
- **Single Active Appraisal Period Enforcement:**
  - Enforced at both the application layer (`AppraisalPeriod.clean()`, `AppraisalPeriod.save()`, `AppraisalPeriod.activate()`) and the database layer (`UniqueConstraint` on `is_active=True` and `CheckConstraint` enforcing `end_date > start_date`) that at most one `AppraisalPeriod` can be active simultaneously.
  - Validated `start_date < end_date` and prevented overlapping period date ranges before deactivating any previously active period, ensuring failed validations never disrupt the currently active period.
  - Atomically deactivated the existing active period whenever a valid new period is created/updated with `is_active=True` or activated via `POST /api/periods/{id}/activate/`, preserving all historical appraisal periods, policies, and submissions (`DELETE` disabled on `PeriodViewSet` and `PeriodAdmin`).
  - Added admin-protected period management endpoints on `PeriodViewSet` (`POST /api/periods/`, `PATCH`/`PUT /api/periods/{id}/`, `POST /api/periods/{id}/activate/` with audit logging) while keeping `GET /api/periods/` accessible to all authenticated users.
  - Centralized deterministic period selection in `get_active_appraisal_period()` (`order_by("-start_date", "-id")`) and `Activity.get_appraisal_period()`, and prevented submissions outside the active period (`POST /api/submissions/submit/` and `submit_or_resubmit_appraisal` reject inactive or mismatched periods).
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
- `backend/core/models.py`: Added `end_date > start_date` `CheckConstraint`, partial `UniqueConstraint` on `is_active=True`, overlap/date validation in `clean()`, safe atomic deactivation in `save()` / `activate()`, and deterministic ordering on `AppraisalPeriod` and `Activity.get_appraisal_period()`.
- `backend/core/services.py`: Added `get_active_appraisal_period()` and enforced active-period / matching-policy validation in `submit_or_resubmit_appraisal()`.
- `backend/core/serializers.py`: Updated `PeriodSerializer` with explicit `start_date`/`end_date` validation and `DjangoValidationError` normalization.
- `backend/core/views.py`: Added `PeriodViewSet` (with admin-only create/update/`activate` and no delete), and updated `SubmissionViewSet.submit_appraisal`, `ScoreView`, and `DashboardView` to use `get_active_appraisal_period()` and reject inactive-period submissions.
- `backend/core/urls.py`: Registered `PeriodViewSet` under `/api/periods/`.
- `backend/core/admin.py`: Disabled deletion and added audit logging on `PeriodAdmin`.
- `backend/core/migrations/0009_alter_appraisalperiod_options_and_more.py`: Added safe `RunPython` normalization of any duplicate active periods followed by `appraisal_period_end_after_start` and `unique_active_appraisal_period` constraints.
- `backend/core/tests.py`: Added `SingleActiveAppraisalPeriodTests`.
- `IMPLEMENTATION_STATUS.md`: Updated implementation status.

## Database Migrations
- `core/migrations/0009_alter_appraisalperiod_options_and_more.py`:
  - Safely normalizes any pre-existing multiple `is_active=True` rows (keeping only the latest period active without deleting records).
  - Updates `AppraisalPeriod` ordering to `["-start_date", "-id"]`.
  - Adds `CheckConstraint` `appraisal_period_end_after_start` (`end_date > start_date`).
  - Adds partial `UniqueConstraint` `unique_active_appraisal_period` (`fields=("is_active",)`, `condition=Q(is_active=True)`).
- `core/migrations/0008_appraisalsubmission_score_snapshot_and_more.py`:
  - Adds `AppraisalSubmission.score_snapshot` and `AppraisalSubmissionSnapshot`.

## Tests Performed
- **Django System & Migration Checks:**
  - `python manage.py check` — 0 issues.
  - `python manage.py makemigrations --check --dry-run` — No changes detected.
- **Single Active Appraisal Period Test Suite:**
  - `python manage.py test core.tests.SingleActiveAppraisalPeriodTests` — 5/5 passed (`4.764s`):
    - `test_activating_new_period_deactivates_existing_period_and_preserves_history`: PASS
    - `test_attempting_multiple_active_periods_is_prevented_at_api_and_database_levels`: PASS
    - `test_invalid_dates_and_overlapping_periods_rejected_without_disrupting_active_period`: PASS
    - `test_submissions_rejected_when_no_active_period_exists`: PASS
    - `test_submissions_with_active_period_and_prevention_outside_active_period`: PASS
- **Regression Test Suites:**
  - `python manage.py test core.tests.DatabaseMigrationTests core.tests.NotificationWorkflowTests core.tests.PolicyApiTests core.tests.AppraisalScoreSnapshotTests core.tests.AppraisalSubmissionLockingTests core.tests.AppraisalRevisionWorkflowTests` — 37/37 passed (`174.070s`).

## Known Limitations
- Git CLI executable is not installed on the system PATH in this Windows environment (`CommandNotFoundException: git`), preventing automated execution of `git commit` and `git push`.

## Remaining Tasks
- Multi-tier institutional hierarchy and committee review stages.
- Full 3-legged ORCID OAuth work synchronization.
