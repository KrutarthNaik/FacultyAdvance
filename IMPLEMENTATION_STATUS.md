# Implementation Status — FacultyAdvance

## Features Implemented
- **Appraisal Activity Locking After Submission:**
  - Enforced backend validation ensuring activities associated with a submitted appraisal (`SUBMITTED`, `UNDER_REVIEW`, `APPROVED`, `REJECTED`) cannot be edited or deleted by faculty.
  - Added helper methods `get_appraisal_period()` and `get_submission()` to the `Activity` model to identify the appraisal period and submission associated with each activity.
  - Exposed `is_locked` as a read-only field in `ActivitySerializer` for client clarity.
  - Ensured `Activity.save()` and `Activity.delete()` accept `actor` parameter, guaranteeing model-level immutability for faculty while preserving reviewer actions (verification/notes) and administrator administrative actions.
  - Prevented moving activities into locked periods via date changes, importing publications into locked periods via Crossref, and uploading evidence to locked activities.
  - Preserved faculty ability to create, edit, and delete activities in unsubmitted (editable) appraisal periods or when revision is requested.
  - Enforced access rules ensuring HODs and administrators retain their authorized review/oversight capabilities without permitting unauthorized faculty bypasses.
- **Department Modification Restriction & Authorized Administrator Assignment:**
  - Enforced backend-level protection preventing faculty and HOD users from altering their department assignment through self-service profile APIs (`/api/auth/me/`).
  - Added dynamic role-aware permission handling in `UserSerializer` where `department` (and `role`, `employee_code`, `designation`) remain strictly read-only for non-admin users.
  - Implemented an authorized administrative endpoint via `UserViewSet` (`/api/users/{id}/`) protected by `IsAdminRole` allowing only authorized administrators to change user department assignments, with audit event logging (`account_updated`).
  - Preserved faculty self-service updates for permitted personal profile fields (`first_name`, `last_name`, `email`, `phone`, `google_scholar_url`, `orcid_id`).

## Files Modified
- `backend/core/models.py`: Added `get_appraisal_period()`, `get_submission()`, and enhanced `is_locked`, `save()`, `delete()` on `Activity` with `actor` support.
- `backend/core/views.py`: Updated `ActivityViewSet.perform_update` and `perform_destroy` to forward `actor=self.request.user`; enforced 409 conflict responses on locked activity updates/deletions.
- `backend/core/serializers.py`: Added `is_locked` to `ActivitySerializer`.
- `backend/core/tests.py`: Added comprehensive tests covering activity edits before submission, activity deletion before submission, activity edits after submission, activity deletion after submission, and unauthorized attempts to bypass locking.
- `IMPLEMENTATION_STATUS.md`: Updated status tracking document.

## Database Migrations
- None required (existing models and database fields are reused).

## Tests Performed
- **Django System Check:** `python manage.py check` — 0 issues.
- **Migration Check:** `python manage.py makemigrations --check --dry-run` — 0 changes detected.
- **Locking & Security Test Suite:** `python manage.py test core.tests.AppraisalSubmissionLockingTests core.tests.EvidenceSecurityTests core.tests.DepartmentSecurityTests` — 31 tests passed:
  - `test_activity_edits_before_submission`: PASS
  - `test_activity_deletion_before_submission`: PASS
  - `test_activity_edits_after_submission`: PASS
  - `test_activity_deletion_after_submission`: PASS
  - `test_unauthorized_attempts_to_bypass_locking`: PASS
  - `test_faculty_can_edit_activities_before_submission`: PASS
  - `test_faculty_cannot_edit_activities_after_submission`: PASS
  - `test_faculty_can_edit_activities_when_revision_is_requested`: PASS
  - `test_faculty_cannot_edit_activities_after_resubmission`: PASS
  - `test_crossref_import_cannot_bypass_submission_locking`: PASS
  - `test_evidence_upload_cannot_bypass_submission_locking`: PASS
  - `test_reviewer_verification_still_works_after_submission`: PASS
  - `test_activities_in_unrelated_period_remain_editable`: PASS
  - `DepartmentSecurityTests` (6 tests): PASS
  - `EvidenceSecurityTests` (10 tests): PASS
- **Frontend Production Build:** `npm run build` in `frontend` — Vite production build completed successfully (1643 modules transformed).

## Known Limitations
- Git CLI executable is not installed on the system PATH in this environment, preventing automated execution of `git commit` and `git push`.
- The full multi-step revision and appraisal workflow (e.g. committee re-evaluation) is beyond the current scope.

## Remaining Tasks
- Full multi-step revision workflow and committee appraisal lifecycle.
- Multi-tier institutional hierarchy modeling.
- Full 3-legged ORCID OAuth work synchronization.
