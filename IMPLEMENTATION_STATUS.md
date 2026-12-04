# Implementation Status — FacultyAdvance

## Features Implemented
- **Production-Readiness & Security Configuration Verification:**
  - Verified environment-based `SECRET_KEY` (`validate_secret_key` rejecting the development key or `< 50` chars when `DEBUG=False`), `DEBUG` guard, `ALLOWED_HOSTS` enforcement, HTTPS-only `CORS_ALLOWED_ORIGINS` / `CSRF_TRUSTED_ORIGINS`, file upload validation + private `/api/evidence/{id}/preview|download/` permissions (no `/media/` public route), DRF global + scoped throttling (`auth`, `registration`, `email`), and HTTPS password-reset/email-verification URLs.
  - Added a concise pre-launch checklist in `docs/production-checklist.md` and linked it from `README.md`.
- **PostgreSQL Environment Configuration & Migration Compatibility:**
  - Extended `build_database_config` (`backend/config/database.py`) and `backend/config/settings.py` to configure PostgreSQL via either `DATABASE_URL` (`postgres://`, `postgresql://`, `postgresql+psycopg://`, including `sslmode`, `sslrootcert`, `sslcert`, `sslkey`, `connect_timeout`, `application_name`, `channel_binding`, `target_session_attrs`) or discrete `DB_*` environment variables (`DB_ENGINE`, `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT`, `DB_SSLMODE`, `DB_SSLROOTCERT`, `DB_SSLCERT`, `DB_SSLKEY`, `DB_CONNECT_TIMEOUT`, `DB_APPLICATION_NAME`), plus `DATABASE_CONN_MAX_AGE` and automatic `CONN_HEALTH_CHECKS` (`DATABASE_CONN_HEALTH_CHECKS`) when pooling is enabled.
  - Preserved `backend/db.sqlite3` as the automatic default in local development (`DEBUG=True` with PostgreSQL variables unset) and enforced `sslmode=verify-full` with non-leaking validation errors when `DEBUG=False`.
  - Verified `psycopg[binary]>=3.2,<4.0` in `backend/requirements.txt` (no unnecessary dependencies added, no Docker changes, no frontend changes).
  - Hardened PostgreSQL schema & runtime compatibility: normalized blank `User.employee_code` and `User.orcid_id` values to `NULL` (`backend/core/models.py`, `backend/core/serializers.py`) to avoid empty-string `UNIQUE` collisions, and made the PostgreSQL PL/pgSQL audit immutability trigger in `0002` idempotent (`CREATE OR REPLACE FUNCTION` + `DROP TRIGGER IF EXISTS`).
  - Updated `backend/.env.example` with non-secret PostgreSQL placeholders and added concise PostgreSQL setup instructions in `README.md` and `docs/postgresql-migration.md`.
- **Institutional Appraisal Analytics, CSV Exports & Consolidated Department/University Reports (`/reports`):**
  - Added `build_institutional_analytics` (`backend/core/services.py`) using database `aggregate()` / `values().annotate()` for submission, pending (`SUBMITTED` + `UNDER_REVIEW` + `REVISION`), revision-requested, approved, and rejected counts, department-wise statistics (`faculty_count`, `submission_count`, `pending_count`, `revision_count`, `approved_count`, `rejected_count`, `average_score`, `total_score`), and category-wise verified score breakdowns reusing stored `score_snapshot["breakdown"]` / `calculate_appraisal` without duplicating scoring rules.
  - Extended `DashboardView` (`GET /api/dashboard/?period=&department=&status=&search=`) and `SubmissionViewSet` (`GET /api/submissions/export_csv/` with formula-injection sanitization and `GET /api/submissions/consolidated_pdf/` reusing ReportLab, audited as `appraisal_csv_exported` and `consolidated_report_exported`).
  - Enforced strict role/department scoping: `FACULTY` cannot access exports or institutional analytics (`403`); `HOD` users are strictly scoped to their assigned department (`403` if requesting another department); only `ADMIN` users can view university-wide cross-department analytics and filter across departments.
  - Added `<ReportsAnalytics />` (`frontend/src/App.jsx`, `frontend/src/styles.css`) for reviewers and administrators with period/department/status filters, KPI cards, lightweight CSS horizontal bar charts, department comparison table, CSV export, and consolidated PDF download.
- **Configurable Appraisal Criteria & Enriched Category Score Breakdown:**
  - Extended `AppraisalCriterion` (`backend/core/models.py`, migration `0012`) with optional `max_points` (category-wise maximum cap; `null` for uncapped) and model/serializer validation rejecting negative points, negative caps, `max_points < points_per_item` for enabled categories, and unknown categories across both `AppraisalCriterion` and `AppraisalPolicy`.
  - Upgraded `CriterionViewSet` (`backend/core/views.py`) to an admin-only `ModelViewSet` with audit logging (`appraisal_criterion_created`, `appraisal_criterion_updated`) plus `POST /api/criteria/apply_to_period/` (`appraisal_criteria_published`) to mint an approved period `AppraisalPolicy` version from configured university criteria without hardcoding UGC/CAS numbers.
  - Updated `calculate_appraisal` (`backend/core/services.py`) so verified activities remain the sole scoring basis, approved period policies take precedence (preserving immutable `AppraisalSubmissionSnapshot` compatibility), configured `AppraisalCriterion` rows serve as the fallback when no period policy is published yet, and each category breakdown row exposes `raw_subtotal`, `max_points`, `is_capped`, and `is_enabled` alongside `points_per_item` and `subtotal`.
  - Added inline criteria configuration & active-period publishing in `AdminCriteriaTab` (`/administration`), a structured per-category points/cap table + `"Load university criteria"` helper in `CriteriaManagement` (`/criteria`), and cap/disabled badges + total row in the faculty `Score breakdown` panel (`frontend/src/App.jsx`, `frontend/src/styles.css`).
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
- *(Production security configuration)* `docs/production-checklist.md`, `README.md`, `IMPLEMENTATION_STATUS.md`.
- *(PostgreSQL configuration support)* `backend/config/database.py`, `backend/config/settings.py`, `backend/core/models.py`, `backend/core/serializers.py`, `backend/core/migrations/0002_user_email_verified_appraisalpolicy_and_more.py`, `backend/core/tests.py` (`DatabaseConfigurationTests`, `DatabaseMigrationTests`), `backend/.env.example`, `README.md`, `docs/postgresql-migration.md`, `IMPLEMENTATION_STATUS.md`.
- *(Institutional analytics & exports)* `backend/core/services.py` (`build_institutional_analytics`), `backend/core/views.py` (`_resolve_institutional_scope_and_filters`, `DashboardView`, `SubmissionViewSet.export_csv`, `SubmissionViewSet.consolidated_pdf`), `backend/core/tests.py` (`InstitutionalAnalyticsAndExportTests`), `frontend/src/App.jsx` (`ReportsAnalytics`, reviewer `Dashboard` summary, nav + `/reports` route), `frontend/src/styles.css`, `frontend/src/App.test.jsx`, `IMPLEMENTATION_STATUS.md`.
- *(Configurable appraisal criteria)* `backend/core/models.py`, `backend/core/migrations/0012_appraisalcriterion_max_points.py`, `backend/core/serializers.py`, `backend/core/services.py`, `backend/core/views.py`, `backend/core/tests.py` (`ConfigurableAppraisalCriteriaTests`), `frontend/src/App.jsx`, `frontend/src/styles.css`, `frontend/src/App.test.jsx`, `IMPLEMENTATION_STATUS.md`.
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
- `core/migrations/0012_appraisalcriterion_max_points.py` (applied cleanly via `manage.py migrate`).
- `core/migrations/0011_alter_review_options.py` (applied cleanly via `manage.py migrate`).

## Tests Performed
- **Production security configuration (latest):** `manage.py check` — 0 issues; `manage.py test core.tests.ProductionSecretConfigurationTests core.tests.DeploymentSecurityTests core.tests.EmailConfigurationTests core.tests.AccountSecurityWorkflowTests core.tests.EvidenceSecurityTests` — 28/28 passed (`OK`).
- **PostgreSQL configuration & migration compatibility (latest):** `manage.py check` — 0 issues; `manage.py makemigrations --check --dry-run` — no pending changes; `manage.py test core.tests.DatabaseConfigurationTests core.tests.DatabaseMigrationTests core.tests.DeploymentSecurityTests` — 18/18 passed (`OK`), including PostgreSQL DDL compilation across all `core` migrations (`0001`–`0012`) and PL/pgSQL audit trigger SQL verification.
- **Institutional analytics & exports (latest):** `manage.py check` — 0 issues; `manage.py test core.tests.InstitutionalAnalyticsAndExportTests core.tests.AdministratorDashboardPermissionTests` — 8/8 passed (`OK`); `npm --prefix FacultyAdvance\frontend test` — 16/16 passed; `npm --prefix FacultyAdvance\frontend run build` — Vite built cleanly (1643 modules, 0 errors).
- **Configurable appraisal criteria (latest):** `manage.py check` — 0 issues; `manage.py test core.tests.ConfigurableAppraisalCriteriaTests core.tests.PolicyAndAuditTests core.tests.PolicyApiTests core.tests.AppraisalScoreSnapshotTests` — 13/13 passed; `npm --prefix FacultyAdvance\frontend test` — 15/15 passed; `npm --prefix FacultyAdvance\frontend run build` — Vite built cleanly (1643 modules, 0 errors).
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
