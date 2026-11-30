# Implementation Status — FacultyAdvance

## Features Implemented
- **Frontend Appraisal Lock UX Improvement:**
  - Integrated appraisal lock status detection within `Activities` and `Research` components using existing `submissions/`, `periods/`, and `is_locked` attributes.
  - Locked states identified per backend rules (`SUBMITTED`, `UNDER_REVIEW`, `APPROVED`, `REJECTED`). Unsubmitted periods and `REVISION` states remain fully editable.
  - Disabled and hid the activity creation flow (`Add activity` button disabled with locked indicator; Add Activity form modal prevented from opening).
  - Disabled publication import actions (`Import to my activities` button in `Research` marked locked with descriptive tooltip).
  - Replaced raw JSON error output (such as `JSON.stringify(e.response?.data)`) with clean, user-friendly normalized messages and alert banners.
  - Displayed a persistent, accessible informational banner when locked:
    *"Your appraisal has been submitted and is currently locked. Activities cannot be modified unless your HOD requests a revision."*
  - Added `.alert.info` and `.alert.warn` styling in `frontend/src/styles.css` matching the design system.
  - Preserved existing functionality: viewing/downloading existing activities and evidence remains completely functional; reviewer and admin flows unaffected.
- **Appraisal Activity Locking After Submission (Backend):**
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
- `frontend/src/App.jsx`: Updated `Activities` and `Research` components to detect appraisal locked status, hide/disable activity addition & publication import, replace raw JSON error rendering with `apiErrorMessage` and structured alert banners, and show a user-friendly locked notice.
- `frontend/src/styles.css`: Added `.alert.info` and `.alert.warn` styles for clean informational banners.
- `backend/core/models.py`: Added `get_appraisal_period()`, `get_submission()`, and enhanced `is_locked`, `save()`, `delete()` on `Activity` with `actor` support.
- `backend/core/views.py`: Updated `ActivityViewSet.perform_update` and `perform_destroy` to forward `actor=self.request.user`; enforced 409 conflict responses on locked activity updates/deletions.
- `backend/core/serializers.py`: Added `is_locked` to `ActivitySerializer`.
- `backend/core/tests.py`: Added comprehensive tests covering activity edits before submission, activity deletion before submission, activity edits after submission, activity deletion after submission, and unauthorized attempts to bypass locking.
- `IMPLEMENTATION_STATUS.md`: Updated status tracking document.

## Database Migrations
- None required (existing models and database fields are reused).

## Tests Performed
- **Frontend Production Build:** `npm run build` in `frontend` — Vite v5.4.21 production build succeeded with 0 errors (`1643 modules transformed`, dist generated).
- **Backend Test Suite:** `python manage.py test core.tests.AppraisalSubmissionLockingTests` — 15 tests ran in 48.28s, 100% PASS:
  - `test_activities_in_unrelated_period_remain_editable`: PASS
  - `test_activity_deletion_after_submission`: PASS
  - `test_activity_deletion_before_submission`: PASS
  - `test_activity_edits_after_submission`: PASS
  - `test_activity_edits_before_submission`: PASS
  - `test_crossref_import_cannot_bypass_submission_locking`: PASS
  - `test_evidence_upload_cannot_bypass_submission_locking`: PASS
  - `test_faculty_can_edit_activities_before_submission`: PASS
  - `test_faculty_can_edit_activities_when_revision_is_requested`: PASS
  - `test_faculty_cannot_edit_activities_after_resubmission`: PASS
  - `test_faculty_cannot_edit_activities_after_submission`: PASS
  - `test_model_level_delete_protection_enforced_for_faculty`: PASS
  - `test_model_level_save_protection_enforced_for_faculty`: PASS
  - `test_reviewer_verification_still_works_after_submission`: PASS
  - `test_unauthorized_attempts_to_bypass_locking`: PASS
- **Django System Check:** `python manage.py check` — 0 issues identified.

## Known Limitations
- Git CLI executable is not installed on the system PATH in this environment, preventing automated execution of `git commit` and `git push`.
- The full multi-step revision and appraisal workflow (e.g. committee re-evaluation) is beyond the current scope.

## Remaining Tasks
- Full multi-step revision workflow and committee appraisal lifecycle.
- Multi-tier institutional hierarchy modeling.
- Full 3-legged ORCID OAuth work synchronization.
