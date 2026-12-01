# Implementation Status — FacultyAdvance

## Features Implemented
- **Appraisal Score Recalculation & Immutable Score Snapshots:**
  - Centralized appraisal score calculation, editable-appraisal recalculation, snapshot construction, and submission/resubmission persistence in `backend/core/services.py` (`get_approved_policy`, `calculate_appraisal`, `build_score_snapshot`, `recalculate_submission_score`, `recalculate_editable_submissions`, `recalculate_editable_submissions_for_period`, `submit_or_resubmit_appraisal`).
  - Strictly excluded `PENDING` and `REJECTED` activities from appraisal totals; `VERIFIED` activities are calculated according to the approved period policy (`points_per_item` and optional `max_points` cap).
  - Triggered automatic score recalculation on editable appraisals (`status == REVISION`) whenever activities are created, updated (including category or date changes across periods), verified/rejected, or deleted, as well as when a submission enters `REVISION` or a period policy is approved.
  - Saved structured score snapshots (`score_snapshot` on `AppraisalSubmission` and append-only `AppraisalSubmissionSnapshot` versioned records) capturing total score, category breakdown, policy metadata, verified activity IDs/records, and timestamp on submission.
  - Preserved submitted scores and snapshots during locked review states (`SUBMITTED`, `UNDER_REVIEW`, `APPROVED`, `REJECTED`), removing post-submission score mutation during locked verification and enforcing model-level immutability on locked submissions and `AppraisalSubmissionSnapshot` records.
  - Generated new versioned `AppraisalSubmissionSnapshot` records on resubmission after revision while preserving prior snapshots and review history (`reviews`).
  - Prevented unauthorized score modification across APIs (`total_score`, `score_snapshot`, and `snapshots` strictly read-only; ignored in `/submit/` and `/review/` payloads; direct `PATCH`/`PUT` blocked).
- **Controlled Appraisal Revision and Resubmission Workflow:**
  - Distinct `REVISION` status integrated into `Draft -> Submitted -> Revision Requested -> Edited -> Resubmitted -> Reviewed` with mandatory reviewer comments, period-isolated editing, automatic re-locking on resubmission, preserved review history, and frontend revision/resubmission UX.
- **Frontend Appraisal Lock UX Improvement:**
  - Upfront appraisal lock detection in `Activities` and `Research`, disabled activity creation/import when locked, accessible lock informational banners, and normalized error handling without raw JSON rendering.
- **Appraisal Activity Locking After Submission (Backend):**
  - Backend and model-level immutability for faculty activities belonging to locked appraisal submissions while preserving reviewer verification and admin oversight.
- **Department Modification Restriction & Authorized Administrator Assignment:**
  - Read-only `department` on self-service profile APIs (`/api/auth/me/`) for non-admins; authorized admin-only department updates via `UserViewSet` (`/api/users/{id}/`) with audit logging.

## Files Modified
- `backend/core/models.py`: Added `LOCKED_STATUSES`, `EDITABLE_STATUSES`, `score_snapshot`, and locked-score immutability validation on `AppraisalSubmission`; added immutable `AppraisalSubmissionSnapshot` model; wired `Activity.save()` and `Activity.delete()` to recalculate editable submissions.
- `backend/core/services.py`: Centralized appraisal scoring, editable submission recalculation, snapshot construction, and atomic submission/resubmission snapshot persistence.
- `backend/core/serializers.py`: Added `SubmissionSnapshotSerializer` and exposed read-only `score_snapshot` and `snapshots` on `SubmissionSerializer`.
- `backend/core/views.py`: Updated `ActivityViewSet.verify` to preserve locked submission scores, `SubmissionViewSet.submit_appraisal` to use `submit_or_resubmit_appraisal`, `SubmissionViewSet.review` to recalculate upon `REVISION`, and `AppraisalPolicyViewSet.approve` to recalculate editable submissions.
- `backend/core/admin.py`: Registered read-only `AppraisalSubmissionSnapshot` admin and marked submission score/snapshot fields read-only.
- `backend/core/migrations/0008_appraisalsubmission_score_snapshot_and_more.py`: Added `AppraisalSubmission.score_snapshot` and `AppraisalSubmissionSnapshot`.
- `backend/core/tests.py`: Added `AppraisalScoreSnapshotTests` covering verification/rejection rules, editable recalculation, locked snapshot preservation, resubmission snapshot history, and unauthorized score modification attempts.
- `IMPLEMENTATION_STATUS.md`: Updated implementation status.

## Database Migrations
- `core/migrations/0008_appraisalsubmission_score_snapshot_and_more.py`:
  - Adds `score_snapshot` (`JSONField`) to `AppraisalSubmission`.
  - Creates `AppraisalSubmissionSnapshot` with unique `(submission, version_number)` constraint to preserve historical submission snapshots across revisions.

## Tests Performed
- **Django System & Migration Checks:**
  - `python manage.py check` — 0 issues.
  - `python manage.py makemigrations --check --dry-run` — No changes detected.
- **Score Snapshot Test Suite:**
  - `python manage.py test core.tests.AppraisalScoreSnapshotTests` — 5/5 passed:
    - `test_pending_and_rejected_excluded_and_verified_follows_policy_caps`: PASS
    - `test_activity_changes_recalculate_editable_appraisal_during_revision`: PASS
    - `test_submitted_score_and_snapshot_preserved_during_locked_review`: PASS
    - `test_revision_and_resubmission_generates_new_snapshot_preserving_history`: PASS
    - `test_unauthorized_score_modification_prevented`: PASS
- **Regression Test Suites:**
  - `python manage.py test core.tests.DatabaseMigrationTests core.tests.NotificationWorkflowTests core.tests.PolicyApiTests core.tests.AppraisalSubmissionLockingTests core.tests.AppraisalRevisionWorkflowTests` — 32/32 passed.

## Known Limitations
- Git CLI executable is not installed on the system PATH in this Windows environment (`CommandNotFoundException: git`), preventing automated execution of `git commit` and `git push`.
- Advanced multi-tier scoring formulas beyond `points_per_item` and `max_points` remain out of scope.

## Remaining Tasks
- Multi-tier institutional hierarchy and committee review stages.
- Full 3-legged ORCID OAuth work synchronization.
