# Implementation Status — FacultyAdvance

## Features Implemented
- **University Administrator Dashboard (`/administration`, ADMIN only):**
  - New `AdminDashboard` in `frontend/src/App.jsx` with four tabs reusing existing APIs: **Faculty accounts** and **HOD accounts** (`GET /api/users/?role=&search=&page=`, paginated, searchable), per-account **department assignment** (`PATCH /api/users/{id}/`, audited as `account_updated`), **Appraisal periods** listing/creation/editing/activation (`/api/periods/`, `/activate/`), and **Appraisal criteria** listing (`GET /api/criteria/`) with a link to the existing policy editor (`/criteria`) for scoring management.
  - Only backend change: optional `role` filter on `UserViewSet.get_queryset` (`backend/core/views.py`); no new endpoints, models, or migrations. All endpoints remain `IsAdminRole`; period reads stay open to authenticated users as before.
  - Sidebar link and route are rendered only for administrators; faculty/HOD visiting `/administration` are redirected to the overview and the users API is never called.
- **Appraisal Reviewer Feedback & Chronological Decision History (Faculty Interface):**
  - Enforced append-only immutability (`Review.save()` / `Review.delete()`) and deterministic newest-first ordering (`ordering = ["-created_at", "-id"]`, migration `0011`) on `Review` in `backend/core/models.py` so historical reviewer decisions and comments can never be overwritten.
  - Enriched `ReviewSerializer` (`backend/core/serializers.py`) with `reviewer_name` (full name with username fallback), `reviewer_role`, and `decision_label`, and prefetched `reviews__reviewer` and `snapshots` in `SubmissionViewSet` and `DashboardView` (`backend/core/views.py`) while enforcing strict faculty ownership isolation (`404` for other users' appraisal records).
  - Implemented `<AppraisalDecisionHistory />` and `buildAppraisalTimeline()` in `frontend/src/App.jsx` (`My appraisal`):
    - Displays the current appraisal status alongside a prominent **Latest reviewer decision** card (decision badge, reviewer name & role, formatted decision timestamp, reviewer comments, and total decision/revision counts).
    - Displays actionable **Revision instructions** (`Revision requested — action required`) with reviewer quote, timestamp, step-by-step guidance, and a direct link to `/activities` when an appraisal is in `REVISION` status.
    - Renders a chronological status & feedback timeline combining initial/revised submission snapshots (`v1`, `v2`, ...) with every reviewer decision (`Under review`, numbered `Revision requested (#N)` with `Previous revision request` badges, `Approved`, `Rejected`), timestamps, and comments.
    - Enhanced the `Submission history` table with decision timestamps, revision request counts, and period-level history switching, plus a concise latest-decision summary in the faculty `Overview` dashboard `Appraisal snapshot` card.
- **Notification Center & Workflow Reference Linking:**
  - Topbar bell popover, sidebar unread badge, dashboard notifications panel, filterable `/notifications` center (`All` / `Unread` / `Read`), valid activity/submission deep links, and automatic post-action refresh.
- **Activity Evidence Management & Secure Preview/Download:**
  - Multi-file evidence display with file-type badges, secure inline blob preview (`GET /api/evidence/{id}/preview/`), authorized download, unlocked evidence deletion (`DELETE /api/evidence/{id}/`), and extension/MIME/header/size upload validation.
- **Faculty Activity Editing & Deletion (Frontend):**
  - Connected `PATCH /api/activities/{id}/`, `DELETE /api/activities/{id}/`, and `POST /api/activities/{id}/evidence/` reusing the single `activity-form`, delete confirmation modal, and lock/revision-aware actions.
- **Faculty Profile Management Interface & Self-Service Validation:**
  - Full React `Profile` management UI with permitted personal & scholarly fields, read-only institutional panel, persisted reload, validation errors, and `MeView`/`UserSerializer` self-service guards.
- **Backend Root URL (`/`) Status & Routing Fix:**
  - Public `BackendRootView` at `""` (`/`) in `backend/config/urls.py` returning `200 OK` (`503` if DB unreachable) with application status and endpoint map while preserving `/django-admin/` and `/api/`.
- **Single Active Appraisal Period Enforcement:**
  - Application and database-level (`UniqueConstraint` on `is_active=True`, `CheckConstraint` on `end_date > start_date`) enforcement of a single active `AppraisalPeriod`, non-overlapping date validation, and safe atomic activation.
- **Appraisal Score Recalculation & Immutable Score Snapshots:**
  - Centralized appraisal score calculation, editable-appraisal recalculation, and immutable versioned `AppraisalSubmissionSnapshot` persistence in `backend/core/services.py`.
- **Controlled Appraisal Revision and Resubmission Workflow:**
  - Distinct `REVISION` status in `Draft -> Submitted -> Revision Requested -> Edited -> Resubmitted -> Reviewed` with mandatory reviewer comments, period-isolated editing, automatic re-locking, and preserved review history.
- **Frontend Appraisal Lock UX & Backend Activity Locking:**
  - Upfront appraisal lock detection in `Activities` and `Research`, disabled activity creation/import when locked, informational lock banners, and backend/model-level immutability.
- **Department Modification Restriction & Authorized Administrator Assignment:**
  - Read-only `department` on self-service profile APIs (`/api/auth/me/`); admin-only updates via `/api/users/{id}/` with audit logging.

## Files Modified
- *(Admin dashboard)* `backend/core/views.py` (role filter on `UserViewSet`), `backend/core/tests.py` (`AdministratorDashboardPermissionTests`), `frontend/src/App.jsx` (`AdminDashboard`, `AdminAccountsTab`, `AdminPeriodsTab`, `AdminCriteriaTab`, nav + route), `frontend/src/App.test.jsx` (admin dashboard + access-hiding tests), `IMPLEMENTATION_STATUS.md`.
- `backend/core/models.py`: Added deterministic `["-created_at", "-id"]` ordering and immutability guards on `Review`.
- `backend/core/migrations/0011_alter_review_options.py`: Metadata migration for `Review` ordering.
- `backend/core/serializers.py`: Added `reviewer_name` fallback, `reviewer_role`, and `decision_label` to `ReviewSerializer`.
- `backend/core/views.py`: Added explicit `IsAuthenticated` and `reviews__reviewer` prefetching on `SubmissionViewSet` and `DashboardView`.
- `backend/core/tests.py`: Added `test_faculty_review_history_permissions_ordering_and_immutability` in `AppraisalRevisionWorkflowTests`.
- `frontend/src/App.jsx`: Added `buildAppraisalTimeline`, `<AppraisalDecisionHistory />`, prominent latest decision card, revision instructions callout, period history selection in `Appraisal`, and latest-decision summary in `Dashboard`.
- `frontend/src/styles.css`: Styled latest decision card, revision instructions callout, and chronological decision timeline.
- `frontend/src/App.test.jsx`: Added Vitest tests for prominent latest decision, previous revision requests, chronological timeline, and revision-requested instructions.
- `IMPLEMENTATION_STATUS.md`: Updated implementation status.

## Database Migrations
- `core/migrations/0011_alter_review_options.py` (applied cleanly via `manage.py migrate`).

## Tests Performed
- **Admin dashboard (latest):** `manage.py test core.tests.AdministratorDashboardPermissionTests core.tests.DepartmentSecurityTests core.tests.SingleActiveAppraisalPeriodTests` — 16/16 passed; `npm --prefix FacultyAdvance\frontend test` — 14/14 passed; `npm --prefix FacultyAdvance\frontend run build` — Vite built cleanly (1643 modules).
- **Django System Check:** `python FacultyAdvance\backend\manage.py check` — 0 issues.
- **Backend Review History & Permission Tests:** `python FacultyAdvance\backend\manage.py test core.tests.AppraisalRevisionWorkflowTests` — 6/6 passed (`OK`).
- **Frontend Vitest Suite:** `npm --prefix FacultyAdvance\frontend test` — 12/12 passed (`App.test.jsx`).
- **Frontend Production Build:** `npm --prefix FacultyAdvance\frontend run build` — Vite v5.4.21 built cleanly (`1643 modules transformed`, 0 errors).

## Known Limitations
- Git CLI executable is not installed on the system PATH in this Windows environment (`CommandNotFoundException: git`), preventing automated execution of `git commit` and `git push`.

## Remaining Tasks
- Multi-tier institutional hierarchy and committee review stages.
- Full 3-legged ORCID OAuth work synchronization.
