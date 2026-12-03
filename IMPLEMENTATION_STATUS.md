# Implementation Status — FacultyAdvance

## Features Implemented
- **Notification Center & Workflow Reference Linking:**
  - Extended `Notification` (`backend/core/models.py`, migration `0010`) with non-destructive `notification_type` (`GENERAL`, `ACTIVITY_VERIFICATION`, `APPRAISAL_SUBMITTED`, `REVIEW_PENDING`, `APPRAISAL_REVIEW`) and nullable `activity` / `submission` foreign keys (`on_delete=SET_NULL`).
  - Updated `NotificationSerializer` (`backend/core/serializers.py`) to expose `notification_type`, `type_label`, `reference_type`, `reference_id`, `target_path`, and `target_label` only when a valid, existing, role/department-authorized record exists (automatically clearing `target_path` if an activity is deleted or scope changes, and providing type-label fallback for legacy rows).
  - Updated `NotificationViewSet` (`backend/core/views.py`) to strictly isolate notifications to `request.user`, support `?is_read=true|false` filtering, and return accurate cross-page `unread_count` on `list`, `mark_read`, and `mark_all_read`.
  - Connected workflow notification creation in `ActivityViewSet.verify`, `SubmissionViewSet.submit_appraisal`, and `SubmissionViewSet.review` to attach `notification_type` and `activity` / `submission` references without introducing email or WebSocket infrastructure.
  - Built the React Notification Center (`frontend/src/App.jsx`, `frontend/src/styles.css`):
    - Topbar `<NotificationCenterMenu />` bell button + popover accessible from the main dashboard and all authenticated views, displaying unread count badge, quick refresh, mark-read / mark-all-read actions, and recent items.
    - Sidebar unread count badge on `Notifications` and a `Recent notifications` section on the `Overview` dashboard for both faculty and reviewers.
    - Full `/notifications` Notification Center page with `All` / `Unread` / `Read` filter tabs, pagination, read/unread badges, type badges, date-time timestamps, contextual deep links (`/activities?activity={id}`, `/appraisal?submission={id}`, `/reviews?submission={id}` with row highlighting / review modal auto-open), and live notification refresh after appraisal submission, activity verification, and review decisions.
- **Activity Evidence Management & Secure Preview/Download:**
  - Displayed all evidence documents per activity with file-type badges, secure inline blob preview (`GET /api/evidence/{id}/preview/`), authorized download, unlocked evidence deletion (`DELETE /api/evidence/{id}/`), multi-file atomic upload, and extension/MIME/header/size validation.
- **Faculty Activity Editing & Deletion (Frontend):**
  - Connected `PATCH /api/activities/{id}/`, `DELETE /api/activities/{id}/`, and `POST /api/activities/{id}/evidence/` to `Activities` reusing the single `activity-form`, delete confirmation modal, and lock/revision-aware actions.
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
- `backend/core/models.py`: Added `Notification.Type` choices, `notification_type`, and nullable `activity` / `submission` foreign keys (`on_delete=SET_NULL`).
- `backend/core/migrations/0010_alter_notification_options_notification_activity_and_more.py`: Additive schema migration for `Notification` type and optional activity/submission references.
- `backend/core/serializers.py`: Expanded `NotificationSerializer` with `notification_type`, `type_label`, `reference_type`, `reference_id`, `target_path`, and `target_label`.
- `backend/core/views.py`: Wired workflow notification types/references and enhanced `NotificationViewSet` with strict per-user isolation, `is_read` filtering, and `unread_count` metadata.
- `backend/core/tests.py`: Added authorization, user-isolation, `mark_read` / `mark_all_read`, `is_read` filter, and valid/deleted reference link tests to `NotificationWorkflowTests`.
- `frontend/src/App.jsx`: Added topbar `<NotificationCenterMenu />`, sidebar unread badge, `Overview` dashboard notifications section, enhanced `/notifications` center, deep-link highlighting/opening, and post-action notification state refresh.
- `frontend/src/styles.css`: Added styling for topbar notification bell/popover, badges, filter tabs, read/unread notification cards, and highlighted deep-linked rows.
- `frontend/src/App.test.jsx`: Added Vitest coverage for dashboard notification center access, unread count updates, type/timestamp/link display, `mark_read`, and `mark_all_read`.
- `IMPLEMENTATION_STATUS.md`: Updated implementation status.

## Database Migrations
- `core/migrations/0010_alter_notification_options_notification_activity_and_more.py` (applied cleanly via `manage.py migrate`).

## Tests Performed
- **Django System Check:** `python FacultyAdvance\backend\manage.py check` — 0 issues.
- **Backend Notification & Retention Tests:** `python FacultyAdvance\backend\manage.py test core.tests.NotificationWorkflowTests core.tests.DataRetentionTests` — 12/12 passed (`OK`).
- **Frontend Vitest Suite:** `npm --prefix FacultyAdvance\frontend test` — 10/10 passed (`App.test.jsx`).
- **Frontend Production Build:** `npm --prefix FacultyAdvance\frontend run build` — Vite v5.4.21 built cleanly (`1643 modules transformed`, 0 errors).

## Known Limitations
- Git CLI executable is not installed on the system PATH in this Windows environment (`CommandNotFoundException: git`), preventing automated execution of `git commit` and `git push`.

## Remaining Tasks
- Multi-tier institutional hierarchy and committee review stages.
- Full 3-legged ORCID OAuth work synchronization.
