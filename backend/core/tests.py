import io
from datetime import date, timedelta
from io import StringIO
from PIL import Image
from unittest.mock import patch

from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.core import signing
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.core.management import call_command
from django.core.cache import cache
from django.db import connection
from django.db.migrations.recorder import MigrationRecorder
from django.test import SimpleTestCase, TestCase, override_settings
from django.core import mail
from django.db import DatabaseError, transaction
from django.utils import timezone
from django.core.management.base import CommandError
from rest_framework.test import APITestCase

from config.database import build_database_config
from config.deployment import build_deployment_security, validate_vercel_runtime
from config.email import CONSOLE_EMAIL_BACKEND, build_email_config
from config.security import DEVELOPMENT_SECRET_KEY, validate_secret_key
from .models import Activity, AppraisalPeriod, AppraisalSubmission, AppraisalSubmissionSnapshot, EvidenceDocument, Notification, AppraisalPolicy, AuditEvent, GoogleSSOLoginTicket
from .services import calculate_appraisal, record_audit_event, verify_audit_chain, scan_uploaded_file
from .validators import StrongPasswordValidator


User = get_user_model()


class DatabaseConfigurationTests(SimpleTestCase):
    def test_local_configuration_keeps_sqlite_as_the_default(self):
        database_config = build_database_config(
            database_url="",
            sqlite_path="local.sqlite3",
            debug=True,
        )

        self.assertEqual(database_config["ENGINE"], "django.db.backends.sqlite3")
        self.assertEqual(str(database_config["NAME"]), "local.sqlite3")

    def test_production_configuration_requires_postgresql(self):
        with self.assertRaisesMessage(ImproperlyConfigured, "DATABASE_URL must configure"):
            build_database_config(
                database_url="",
                sqlite_path="local.sqlite3",
                debug=False,
            )

    def test_postgresql_url_maps_connection_and_safe_options(self):
        database_config = build_database_config(
            database_url=(
                "postgresql://faculty-app@db.example.invalid:5432/faculty"
                "?sslmode=verify-full&connect_timeout=5"
            ),
            sqlite_path="local.sqlite3",
            debug=True,
            conn_max_age=30,
        )

        self.assertEqual(database_config["ENGINE"], "django.db.backends.postgresql")
        self.assertEqual(database_config["NAME"], "faculty")
        self.assertEqual(database_config["USER"], "faculty-app")
        self.assertEqual(database_config["HOST"], "db.example.invalid")
        self.assertEqual(database_config["PORT"], "5432")
        self.assertEqual(database_config["CONN_MAX_AGE"], 30)
        self.assertEqual(
            database_config["OPTIONS"],
            {"sslmode": "verify-full", "connect_timeout": 5},
        )

    def test_production_postgresql_requires_verified_tls(self):
        with self.assertRaisesMessage(ImproperlyConfigured, "sslmode=verify-full"):
            build_database_config(
                database_url="postgresql://faculty-app@db.example.invalid/faculty",
                sqlite_path="local.sqlite3",
                debug=False,
            )

        database_config = build_database_config(
            database_url=(
                "postgresql://faculty-app@db.example.invalid/faculty"
                "?sslmode=verify-full"
            ),
            sqlite_path="local.sqlite3",
            debug=False,
        )
        self.assertEqual(database_config["OPTIONS"]["sslmode"], "verify-full")

    def test_invalid_urls_fail_without_echoing_url_contents(self):
        marker = "sensitive-marker"
        with self.assertRaises(ImproperlyConfigured) as error:
            build_database_config(
                database_url=f"sqlite:///{marker}",
                sqlite_path="local.sqlite3",
                debug=True,
            )

        self.assertNotIn(marker, str(error.exception))

    def test_negative_connection_lifetime_is_rejected(self):
        with self.assertRaisesMessage(
            ImproperlyConfigured, "DATABASE_CONN_MAX_AGE cannot be negative"
        ):
            build_database_config(
                database_url="",
                sqlite_path="local.sqlite3",
                debug=True,
                conn_max_age=-1,
            )

    def test_postgresql_psycopg_scheme_and_health_checks_on_pooled_connections(self):
        database_config = build_database_config(
            database_url=(
                "postgresql+psycopg://faculty-app@db.example.invalid:5432/faculty"
                "?sslmode=verify-full&channel_binding=require&target_session_attrs=read-write"
            ),
            sqlite_path="local.sqlite3",
            debug=False,
            conn_max_age=60,
        )
        self.assertEqual(database_config["ENGINE"], "django.db.backends.postgresql")
        self.assertEqual(database_config["CONN_MAX_AGE"], 60)
        self.assertTrue(database_config["CONN_HEALTH_CHECKS"])
        self.assertEqual(database_config["OPTIONS"]["channel_binding"], "require")
        self.assertEqual(database_config["OPTIONS"]["target_session_attrs"], "read-write")

    def test_discrete_postgresql_env_vars_and_production_tls_without_leaking_secrets(self):
        secret_pw = "super-secret-pg-password-999"
        with self.assertRaises(ImproperlyConfigured) as missing_tls:
            build_database_config(
                database_url="",
                sqlite_path="local.sqlite3",
                debug=False,
                db_engine="postgresql",
                db_name="facultyadvance",
                db_user="faculty_app",
                db_password=secret_pw,
                db_host="pg.example.invalid",
                db_port="5432",
                db_sslmode="prefer",
            )
        self.assertNotIn(secret_pw, str(missing_tls.exception))

        cfg = build_database_config(
            database_url="",
            sqlite_path="local.sqlite3",
            debug=False,
            conn_max_age=45,
            db_engine="postgresql",
            db_name="facultyadvance",
            db_user="faculty_app",
            db_password=secret_pw,
            db_host="pg.example.invalid",
            db_port="5432",
            db_sslmode="verify-full",
            db_connect_timeout="10",
            db_application_name="facultyadvance-web",
        )
        self.assertEqual(cfg["ENGINE"], "django.db.backends.postgresql")
        self.assertEqual(cfg["NAME"], "facultyadvance")
        self.assertEqual(cfg["USER"], "faculty_app")
        self.assertEqual(cfg["HOST"], "pg.example.invalid")
        self.assertEqual(cfg["PORT"], "5432")
        self.assertTrue(cfg["CONN_HEALTH_CHECKS"])
        self.assertEqual(
            cfg["OPTIONS"],
            {"sslmode": "verify-full", "connect_timeout": 10, "application_name": "facultyadvance-web"},
        )


class EmailConfigurationTests(SimpleTestCase):
    def test_local_email_defaults_to_console_delivery(self):
        email_config = build_email_config(debug=True)

        self.assertEqual(email_config["EMAIL_BACKEND"], CONSOLE_EMAIL_BACKEND)
        self.assertEqual(email_config["DEFAULT_FROM_EMAIL"], "webmaster@localhost")

    def test_production_requires_explicit_non_console_delivery(self):
        with self.assertRaisesMessage(ImproperlyConfigured, "EMAIL_BACKEND"):
            build_email_config(debug=False)
        with self.assertRaisesMessage(ImproperlyConfigured, "console email backend"):
            build_email_config(
                debug=False,
                backend=CONSOLE_EMAIL_BACKEND,
                default_from_email="faculty@example.invalid",
            )

    def test_production_email_requires_sender_and_exclusive_transport_security(self):
        with self.assertRaisesMessage(ImproperlyConfigured, "DEFAULT_FROM_EMAIL"):
            build_email_config(debug=False, backend="custom.EmailBackend")
        with self.assertRaisesMessage(ImproperlyConfigured, "cannot both be enabled"):
            build_email_config(debug=True, use_tls=True, use_ssl=True)

    def test_smtp_backend_requires_a_host_and_complete_credentials(self):
        smtp = "django.core.mail.backends.smtp.EmailBackend"
        with self.assertRaisesMessage(ImproperlyConfigured, "EMAIL_HOST is required"):
            build_email_config(debug=False, backend=smtp, default_from_email="noreply@example.edu")
        with self.assertRaisesMessage(ImproperlyConfigured, "must be set together"):
            build_email_config(
                debug=False,
                backend=smtp,
                host="smtp.example.edu",
                username="mailer",
                default_from_email="noreply@example.edu",
            )

    def test_email_timeout_validation_and_default(self):
        cfg = build_email_config(debug=True)
        self.assertEqual(cfg["EMAIL_TIMEOUT"], 10)
        with self.assertRaisesMessage(ImproperlyConfigured, "EMAIL_TIMEOUT"):
            build_email_config(debug=True, timeout=0)


class ProductionSecretConfigurationTests(SimpleTestCase):
    def test_development_secret_is_rejected_when_debug_is_disabled(self):
        with self.assertRaisesMessage(ImproperlyConfigured, "SECRET_KEY"):
            validate_secret_key(DEVELOPMENT_SECRET_KEY, debug=False)

    def test_development_secret_remains_usable_locally(self):
        self.assertEqual(
            validate_secret_key(DEVELOPMENT_SECRET_KEY, debug=True),
            DEVELOPMENT_SECRET_KEY,
        )

class DeploymentSecurityTests(SimpleTestCase):
    def test_production_requires_https_origins(self):
        with self.assertRaisesMessage(ImproperlyConfigured, "must use HTTPS"):
            build_deployment_security(
                debug=False,
                allowed_hosts=["app.example.edu"],
                cors_origins=["http://app.example.edu"],
            )

    def test_production_enables_https_cookie_and_hsts_controls(self):
        config = build_deployment_security(
            debug=False,
            allowed_hosts=["app.example.edu"],
            cors_origins=["https://app.example.edu"],
            trust_proxy=True,
        )
        self.assertTrue(config["SECURE_SSL_REDIRECT"])
        self.assertTrue(config["SESSION_COOKIE_SECURE"])
        self.assertTrue(config["CSRF_COOKIE_SECURE"])
        self.assertEqual(config["SECURE_HSTS_SECONDS"], 31_536_000)
        self.assertEqual(config["SECURE_PROXY_SSL_HEADER"], ("HTTP_X_FORWARDED_PROTO", "https"))

    def test_production_accepts_multiple_https_frontend_origins(self):
        config = build_deployment_security(
            debug=False,
            allowed_hosts=["api.example.edu"],
            cors_origins=[
                "https://faculty.example.edu",
                "https://faculty-preview.vercel.app",
            ],
        )

        self.assertTrue(config["SECURE_SSL_REDIRECT"])

    def test_vercel_requires_production_mode_proxy_https_and_tls_redis(self):
        with self.assertRaisesMessage(ImproperlyConfigured, "DEBUG=True"):
            validate_vercel_runtime(debug=True, trust_proxy=True, redis_url="rediss://cache")
        with self.assertRaisesMessage(ImproperlyConfigured, "TRUST_PROXY_SSL_HEADER=True"):
            validate_vercel_runtime(debug=False, trust_proxy=False, redis_url="rediss://cache")
        with self.assertRaisesMessage(ImproperlyConfigured, "rediss://"):
            validate_vercel_runtime(debug=False, trust_proxy=True, redis_url="redis://cache")
        validate_vercel_runtime(debug=False, trust_proxy=True, redis_url="rediss://cache")

    def test_password_policy_enforces_length_and_character_variety(self):
        validator = StrongPasswordValidator()
        with self.assertRaises(ValidationError):
            validator.validate("Short123!")
        with self.assertRaises(ValidationError):
            validator.validate("abcdefghijkl")
        validator.validate("GoodPassword123!")

    def test_root_vercel_json_configures_frontend_and_backend_services(self):
        import json
        from pathlib import Path

        repo_root = Path(__file__).resolve().parents[2]
        config_path = repo_root / "vercel.json"
        self.assertTrue(config_path.is_file(), "Root vercel.json is required for Vercel Services.")
        data = json.loads(config_path.read_text(encoding="utf-8"))
        self.assertIn("services", data)
        self.assertNotIn("experimentalServices", data)
        self.assertNotIn("builds", data)
        self.assertEqual(data["services"]["frontend"]["root"], "frontend")
        self.assertEqual(data["services"]["backend"]["root"], "backend")
        fe_rewrites = data["services"]["frontend"].get("rewrites", [])
        self.assertTrue(
            any(r.get("source") == "/(.*)" and r.get("destination") == "/index.html" for r in fe_rewrites)
        )
        top_rewrites = data.get("rewrites", [])
        sources = [r.get("source") for r in top_rewrites]
        self.assertIn("/api/(.*)", sources)
        self.assertIn("/django-admin/(.*)", sources)
        self.assertIn("/static/(.*)", sources)
        self.assertEqual(sources[-1], "/(.*)")
        self.assertLess(sources.index("/api/(.*)"), sources.index("/(.*)"))
        self.assertLess(sources.index("/django-admin/(.*)"), sources.index("/(.*)"))
        self.assertLess(sources.index("/static/(.*)"), sources.index("/(.*)"))
        self.assertEqual(top_rewrites[sources.index("/api/(.*)")]["destination"], {"service": "backend"})
        self.assertEqual(top_rewrites[-1]["destination"], {"service": "frontend"})

    def test_wsgi_application_imports_cleanly(self):
        from config.wsgi import application

        self.assertTrue(callable(application))

    def test_frontend_origins_fallback_handles_blank_plural_env_var(self):
        from decouple import Config, Csv, RepositoryEnv
        import tempfile

        with tempfile.NamedTemporaryFile("w", suffix=".env", delete=False, encoding="utf-8") as tmp:
            tmp.write("FRONTEND_ORIGINS=\nFRONTEND_ORIGIN=https://facultyadvance.vercel.app\n")
            tmp_path = tmp.name
        try:
            cfg = Config(RepositoryEnv(tmp_path))
            raw = (
                cfg("FRONTEND_ORIGINS", default="").strip()
                or cfg("FRONTEND_ORIGIN", default="").strip()
            )
            self.assertEqual(Csv()(raw), ["https://facultyadvance.vercel.app"])
        finally:
            import os

            os.unlink(tmp_path)

    def test_production_accepts_an_explicit_secret(self):
        explicit_secret = "a" * 50
        self.assertEqual(
            validate_secret_key(explicit_secret, debug=False),
            explicit_secret,
        )


class DatabaseMigrationTests(TestCase):
    def test_core_initial_migration_is_applied(self):
        self.assertIn(
            ("core", "0001_initial"),
            MigrationRecorder(connection).applied_migrations(),
        )

    def test_read_only_migration_verifier_accepts_same_database(self):
        output = StringIO()

        call_command(
            "verify_database_migration",
            source_alias="default",
            target_alias="default",
            stdout=output,
        )

        self.assertIn("Matched row counts", output.getvalue())

    def test_no_pending_migrations_and_blank_unique_fields_normalize_to_null(self):
        out = StringIO()
        call_command("makemigrations", "core", check=True, dry_run=True, stdout=out)

        u1 = User.objects.create_user(username="pg_null_code_1", password="StrongPassword123!", employee_code="", orcid_id="")
        u2 = User.objects.create_user(username="pg_null_code_2", password="StrongPassword123!", employee_code="   ", orcid_id="   ")
        self.assertIsNone(u1.employee_code)
        self.assertIsNone(u2.employee_code)
        self.assertIsNone(u1.orcid_id)
        self.assertIsNone(u2.orcid_id)

    def test_postgresql_ddl_and_audit_trigger_sql_are_compatible(self):
        from importlib import import_module
        from unittest.mock import MagicMock
        from django.db import migrations as dj_migrations
        from django.db.backends.postgresql.base import DatabaseWrapper
        from django.db.migrations.loader import MigrationLoader

        pg_conn = DatabaseWrapper(
            {
                "ENGINE": "django.db.backends.postgresql",
                "NAME": "facultyadvance",
                "USER": "postgres",
                "PASSWORD": "",
                "HOST": "localhost",
                "PORT": "5432",
                "OPTIONS": {},
                "TIME_ZONE": "UTC",
                "CONN_HEALTH_CHECKS": False,
                "CONN_MAX_AGE": 0,
                "AUTOCOMMIT": True,
                "ATOMIC_REQUESTS": False,
            },
            alias="default",
        )
        from psycopg import sql as pg_sql

        pg_conn.__dict__["pg_version"] = 160000
        pg_conn.ensure_connection = lambda: None
        pg_conn.ops.compose_sql = (
            lambda query, params: query % tuple(pg_sql.quote(p, None) for p in params)
            if params
            else query
        )

        loader = MigrationLoader(None, ignore_no_migrations=True)
        leaf_nodes = loader.graph.leaf_nodes("core")
        self.assertEqual(len(leaf_nodes), 1)
        plan = loader.graph.forwards_plan(leaf_nodes[0])
        state = loader.project_state()
        collected = []
        for app_label, mig_name in plan:
            mig = loader.get_migration(app_label, mig_name)
            with pg_conn.schema_editor(collect_sql=True, atomic=False) as editor:
                for operation in mig.operations:
                    old_state = state.clone()
                    operation.state_forwards(app_label, state)
                    if not isinstance(operation, dj_migrations.RunPython):
                        operation.database_forwards(app_label, editor, old_state, state)
                if app_label == "core":
                    collected.extend(editor.collected_sql)

        full_sql = "\n".join(collected)
        self.assertIn('CREATE TABLE "core_user"', full_sql)
        self.assertIn("appraisal_period_end_after_start", full_sql)
        self.assertIn("unique_active_appraisal_period", full_sql)

        # Verify PostgreSQL PL/pgSQL trigger SQL in 0002
        mig_0002 = import_module("core.migrations.0002_user_email_verified_appraisalpolicy_and_more")
        executed_statements = []
        mock_cursor = MagicMock()
        mock_cursor.__enter__.return_value.execute.side_effect = lambda sql, *a: executed_statements.append(sql)
        mock_schema_editor = MagicMock()
        mock_schema_editor.connection.vendor = "postgresql"
        mock_schema_editor.connection.ops.quote_name.side_effect = lambda name: f'"{name}"'
        mock_schema_editor.connection.cursor.return_value = mock_cursor
        mig_0002.install_audit_immutability(None, mock_schema_editor)
        self.assertTrue(any("CREATE OR REPLACE FUNCTION core_auditevent_immutable()" in s for s in executed_statements))
        self.assertTrue(any("CREATE TRIGGER core_auditevent_no_update_delete" in s for s in executed_statements))


class NotificationWorkflowTests(APITestCase):
    def setUp(self):
        self.faculty = User.objects.create_user(
            username="faculty_member",
            password="test-password",
            role=User.Role.FACULTY,
            department="Physics",
        )
        self.hod = User.objects.create_user(
            username="department_hod",
            password="test-password",
            role=User.Role.HOD,
            department="Physics",
        )
        self.admin = User.objects.create_user(
            username="university_admin",
            password="test-password",
            role=User.Role.ADMIN,
        )
        self.period = AppraisalPeriod.objects.create(
            name="Test appraisal period",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 12, 31),
            is_active=True,
        )
        self.policy = AppraisalPolicy.objects.create(
            period=self.period,
            version=1,
            rules={
                category: {"points_per_item": 2, "max_points": 5}
                for category, _ in Activity.Category.choices
            },
            status=AppraisalPolicy.Status.APPROVED,
            approved_by=self.admin,
            approved_at=timezone.now(),
        )

    def test_health_endpoint_is_public_and_confirms_database_readiness(self):
        response = self.client.get("/api/health/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, {"status": "ok"})

    def test_activity_verification_notifies_faculty(self):
        activity = Activity.objects.create(
            faculty=self.faculty,
            category=Activity.Category.PUBLICATION,
            title="Verified publication",
        )
        self.client.force_authenticate(self.hod)

        response = self.client.post(
            f"/api/activities/{activity.id}/verify/",
            {"verification_status": "VERIFIED", "reviewer_note": "Evidence checked."},
        )

        self.assertEqual(response.status_code, 200)
        notification = Notification.objects.get(user=self.faculty)
        self.assertIn("marked verified", notification.message)
        self.assertIn("Evidence checked.", notification.message)

    @override_settings(EVIDENCE_UPLOAD_MAX_BYTES=1024 * 1024)
    def test_evidence_upload_uses_configured_size_limit(self):
        activity = Activity.objects.create(
            faculty=self.faculty,
            category=Activity.Category.TEACHING,
            title="Upload limit test",
        )
        self.client.force_authenticate(self.faculty)

        response = self.client.post(
            f"/api/activities/{activity.pk}/evidence/",
            {
                "file": SimpleUploadedFile(
                    "evidence.pdf",
                    b"x" * (1024 * 1024 + 1),
                    content_type="application/pdf",
                )
            },
            format="multipart",
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data["detail"], "File must be 1 MB or smaller.")

    def test_submission_notifies_department_reviewers(self):
        self.client.force_authenticate(self.faculty)

        response = self.client.post(
            "/api/submissions/submit/",
            {"faculty_statement": "Annual academic summary"},
            format="json",
        )

        self.assertEqual(response.status_code, 201)
        self.assertTrue(Notification.objects.filter(user=self.hod, message__contains="submitted an appraisal").exists())
        self.assertTrue(Notification.objects.filter(user=self.admin, message__contains="submitted an appraisal").exists())
        self.assertTrue(Notification.objects.filter(user=self.faculty, message__contains="was submitted").exists())

    def test_mark_all_read_only_updates_current_users_notifications(self):
        own_notifications = [
            Notification.objects.create(user=self.faculty, message="First update"),
            Notification.objects.create(user=self.faculty, message="Second update"),
        ]
        other_notification = Notification.objects.create(user=self.hod, message="Private update")
        self.client.force_authenticate(self.faculty)

        response = self.client.post("/api/notifications/mark_all_read/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["unread_count"], 0)
        for notification in own_notifications:
            notification.refresh_from_db()
            self.assertTrue(notification.is_read)
        other_notification.refresh_from_db()
        self.assertFalse(other_notification.is_read)

    def test_notification_authorization_isolates_users_and_marks_individual_read(self):
        own_unread = Notification.objects.create(user=self.faculty, message="Faculty unread notice")
        own_read = Notification.objects.create(user=self.faculty, message="Faculty read notice", is_read=True)
        other_notice = Notification.objects.create(user=self.hod, message="HOD private notice")

        # Unauthenticated requests are rejected
        self.assertEqual(self.client.get("/api/notifications/").status_code, 401)
        self.assertEqual(self.client.get(f"/api/notifications/{own_unread.pk}/").status_code, 401)
        self.assertEqual(self.client.post(f"/api/notifications/{own_unread.pk}/mark_read/").status_code, 401)
        self.assertEqual(self.client.post("/api/notifications/mark_all_read/").status_code, 401)

        self.client.force_authenticate(self.faculty)

        # List returns only authenticated user's notifications + total unread_count
        list_res = self.client.get("/api/notifications/")
        self.assertEqual(list_res.status_code, 200)
        self.assertEqual(list_res.data["unread_count"], 1)
        returned_ids = [item["id"] for item in list_res.data["results"]]
        self.assertEqual(set(returned_ids), {own_unread.pk, own_read.pk})
        self.assertNotIn(other_notice.pk, returned_ids)

        # Read/unread filter works while keeping total unread_count accurate
        unread_filter_res = self.client.get("/api/notifications/", {"is_read": "false"})
        self.assertEqual(unread_filter_res.status_code, 200)
        self.assertEqual([item["id"] for item in unread_filter_res.data["results"]], [own_unread.pk])
        self.assertEqual(unread_filter_res.data["unread_count"], 1)

        # Cannot retrieve or mark_read another user's notification
        self.assertEqual(self.client.get(f"/api/notifications/{other_notice.pk}/").status_code, 404)
        self.assertEqual(self.client.post(f"/api/notifications/{other_notice.pk}/mark_read/").status_code, 404)
        other_notice.refresh_from_db()
        self.assertFalse(other_notice.is_read)

        # Mark individual own notification as read
        mark_res = self.client.post(f"/api/notifications/{own_unread.pk}/mark_read/")
        self.assertEqual(mark_res.status_code, 200)
        self.assertTrue(mark_res.data["is_read"])
        self.assertEqual(mark_res.data["unread_count"], 0)
        own_unread.refresh_from_db()
        self.assertTrue(own_unread.is_read)

    def test_workflow_notifications_include_types_and_valid_references(self):
        activity = Activity.objects.create(
            faculty=self.faculty,
            category=Activity.Category.PUBLICATION,
            title="Linked Journal Article",
            activity_date=date(2026, 5, 10),
        )
        self.client.force_authenticate(self.hod)
        verify_res = self.client.post(
            f"/api/activities/{activity.pk}/verify/",
            {"verification_status": "VERIFIED"},
            format="json",
        )
        self.assertEqual(verify_res.status_code, 200)

        self.client.force_authenticate(self.faculty)
        faculty_list = self.client.get("/api/notifications/").data["results"]
        self.assertEqual(len(faculty_list), 1)
        act_notif = faculty_list[0]
        self.assertEqual(act_notif["notification_type"], Notification.Type.ACTIVITY_VERIFICATION)
        self.assertEqual(act_notif["type_label"], "Activity verification")
        self.assertEqual(act_notif["reference_type"], "activity")
        self.assertEqual(act_notif["reference_id"], activity.pk)
        self.assertEqual(act_notif["target_path"], f"/activities?activity={activity.pk}")

        # If the referenced activity is deleted before submission, target_path clears cleanly
        activity.delete()
        refreshed = self.client.get(f"/api/notifications/{act_notif['id']}/").data
        self.assertIsNone(refreshed["reference_id"])
        self.assertIsNone(refreshed["target_path"])

        # Submit appraisal and verify submission references for faculty and HOD, then review
        sub_res = self.client.post(
            "/api/submissions/submit/",
            {"faculty_statement": "Ready for review"},
            format="json",
        )
        self.assertEqual(sub_res.status_code, 201)
        submission_id = sub_res.data["id"]

        self.client.force_authenticate(self.hod)
        hod_notifs = self.client.get("/api/notifications/").data["results"]
        self.assertEqual(hod_notifs[0]["notification_type"], Notification.Type.REVIEW_PENDING)
        self.assertEqual(hod_notifs[0]["target_path"], f"/reviews?submission={submission_id}")

        review_res = self.client.post(
            f"/api/submissions/{submission_id}/review/",
            {"decision": "APPROVED", "comments": "Strong academic record."},
            format="json",
        )
        self.assertEqual(review_res.status_code, 200)

        self.client.force_authenticate(self.faculty)
        latest_faculty_notifs = self.client.get("/api/notifications/").data["results"]
        self.assertEqual(latest_faculty_notifs[0]["notification_type"], Notification.Type.APPRAISAL_REVIEW)
        self.assertEqual(latest_faculty_notifs[0]["type_label"], "Appraisal decision")
        self.assertEqual(latest_faculty_notifs[0]["target_path"], f"/appraisal?submission={submission_id}")

    def test_profile_update_cannot_change_department_or_role(self):
        self.client.force_authenticate(self.hod)

        response = self.client.patch(
            "/api/auth/me/",
            {"department": "Another department", "role": User.Role.ADMIN, "phone": "1234567890"},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.hod.refresh_from_db()
        self.assertEqual(self.hod.department, "Physics")
        self.assertEqual(self.hod.role, User.Role.HOD)
        self.assertEqual(self.hod.phone, "1234567890")

    def test_google_scholar_profile_only_accepts_public_citation_urls(self):
        self.client.force_authenticate(self.faculty)
        valid = self.client.patch(
            "/api/auth/me/",
            {"google_scholar_url": "https://scholar.google.com/citations?user=abc123"},
            format="json",
        )
        self.assertEqual(valid.status_code, 200)
        self.faculty.refresh_from_db()
        self.assertEqual(self.faculty.google_scholar_url, "https://scholar.google.com/citations?user=abc123")

        invalid = self.client.patch(
            "/api/auth/me/",
            {"google_scholar_url": "https://example.com/citations?user=abc123"},
            format="json",
        )
        self.assertEqual(invalid.status_code, 400)

    def test_privacy_export_contains_only_authenticated_faculty_records(self):
        Activity.objects.create(
            faculty=self.faculty,
            category=Activity.Category.TEACHING,
            title="Faculty private activity",
        )
        other = User.objects.create_user(
            username="other_faculty",
            password="SecurePassword123!",
            role=User.Role.FACULTY,
        )
        Activity.objects.create(
            faculty=other,
            category=Activity.Category.TEACHING,
            title="Other private activity",
        )
        self.client.force_authenticate(self.faculty)

        response = self.client.get("/api/auth/me/export/")

        self.assertEqual(response.status_code, 200)
        titles = [item["title"] for item in response.data["activities"]]
        self.assertEqual(titles, ["Faculty private activity"])


class PolicyAndAuditTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username="policy_admin",
            password="SecurePassword123!",
            role=User.Role.ADMIN,
        )
        self.faculty = User.objects.create_user(
            username="policy_faculty",
            password="SecurePassword123!",
            role=User.Role.FACULTY,
        )
        self.period = AppraisalPeriod.objects.create(
            name="Policy scoring period",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 12, 31),
            is_active=True,
        )
        self.rules = {
            category: {"points_per_item": 3, "max_points": 5}
            for category, _ in Activity.Category.choices
        }

    def test_scoring_requires_an_approved_policy_and_applies_caps(self):
        Activity.objects.create(
            faculty=self.faculty,
            category=Activity.Category.PUBLICATION,
            title="First publication",
            activity_date=date(2026, 3, 1),
            verification_status=Activity.Verification.VERIFIED,
        )
        Activity.objects.create(
            faculty=self.faculty,
            category=Activity.Category.PUBLICATION,
            title="Second publication",
            activity_date=date(2026, 4, 1),
            verification_status=Activity.Verification.VERIFIED,
        )
        unconfigured = calculate_appraisal(self.faculty, self.period)
        self.assertFalse(unconfigured["policy"]["configured"])
        policy = AppraisalPolicy.objects.create(
            period=self.period,
            version=1,
            rules=self.rules,
            status=AppraisalPolicy.Status.APPROVED,
            approved_by=self.admin,
            approved_at=timezone.now(),
        )

        score = calculate_appraisal(self.faculty, self.period, policy)

        publication = next(row for row in score["breakdown"] if row["category"] == "PUBLICATION")
        self.assertEqual(publication["subtotal"], "5")
        self.assertEqual(score["policy"]["version"], 1)

    def test_approved_policy_cannot_be_changed_or_deleted(self):
        policy = AppraisalPolicy.objects.create(
            period=self.period,
            version=1,
            rules=self.rules,
            status=AppraisalPolicy.Status.APPROVED,
            approved_by=self.admin,
            approved_at=timezone.now(),
        )
        policy.rules["PUBLICATION"]["points_per_item"] = 100
        with self.assertRaisesMessage(ValidationError, "immutable"):
            policy.save()
        with self.assertRaisesMessage(ValidationError, "cannot be deleted"):
            policy.delete()

    def test_audit_chain_is_verifiable_and_database_rejects_mutation(self):
        event = record_audit_event(
            actor=self.admin,
            event_type="test_event",
            instance=self.faculty,
            details={"role": self.faculty.role},
        )
        self.assertTrue(verify_audit_chain())
        with self.assertRaises(DatabaseError), transaction.atomic():
            AuditEvent.objects.filter(pk=event.pk).update(event_type="changed")
        with self.assertRaises(DatabaseError), transaction.atomic():
            AuditEvent.objects.filter(pk=event.pk).delete()
        self.assertTrue(verify_audit_chain())


class PolicyApiTests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username="policy_api_admin",
            password="Admin-password-123!",
            role=User.Role.ADMIN,
        )
        self.period = AppraisalPeriod.objects.create(
            name="Policy API period",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 12, 31),
            is_active=True,
        )
        self.client.force_authenticate(self.admin)

    def test_admin_can_create_an_empty_policy_draft(self):
        response = self.client.post(
            "/api/policies/",
            {"period": self.period.pk, "version": 1, "rules": {}},
            format="json",
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["rules"], {})
        self.assertEqual(response.data["status"], AppraisalPolicy.Status.DRAFT)
        self.assertTrue(
            AppraisalPolicy.objects.filter(period=self.period, version=1).exists()
        )

    def test_invalid_policy_rules_return_a_validation_response(self):
        response = self.client.post(
            "/api/policies/",
            {
                "period": self.period.pk,
                "version": 1,
                "rules": {"invalid category!": {"points_per_item": 3}},
            },
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("rules", response.data)
        self.assertFalse(AppraisalPolicy.objects.exists())

    def test_save_approve_and_score_custom_category_extra_with_caps_and_history_preservation(self):
        faculty = User.objects.create_user(
            username="extra_faculty",
            password="Faculty-password-123!",
            role=User.Role.FACULTY,
            department="Physics",
            employee_code="EXT001",
            email_verified=True,
        )
        hod = User.objects.create_user(
            username="extra_hod",
            password="Hod-password-123!",
            role=User.Role.HOD,
            department="Physics",
            employee_code="HODEXT1",
            email_verified=True,
        )
        base_rules = {
            cat: {"points_per_item": 5, "max_points": 20, "is_enabled": True}
            for cat, _ in Activity.Category.choices
        }

        # Version 1 approved with predefined categories only, and faculty submits appraisal
        v1 = self.client.post(
            "/api/policies/",
            {"period": self.period.pk, "version": 1, "rules": base_rules},
            format="json",
        )
        self.assertEqual(v1.status_code, 201)
        self.assertEqual(
            self.client.post(f"/api/policies/{v1.data['id']}/approve/").status_code,
            200,
        )

        pub = Activity.objects.create(
            faculty=faculty,
            category=Activity.Category.PUBLICATION,
            title="Predefined publication",
            activity_date=date(2026, 5, 1),
            verification_status=Activity.Verification.VERIFIED,
        )
        self.client.force_authenticate(faculty)
        # Unknown unconfigured category cannot be submitted yet
        unconfigured = self.client.post(
            "/api/activities/",
            {
                "category": "EXTRA",
                "title": "Unconfigured extra activity",
                "activity_date": "2026-06-01",
            },
            format="json",
        )
        self.assertEqual(unconfigured.status_code, 400)
        self.assertIn("category", unconfigured.data)

        sub_v1 = self.client.post(
            "/api/submissions/submit/",
            {"faculty_statement": "V1 submission"},
            format="json",
        )
        self.assertEqual(sub_v1.status_code, 201)
        self.assertEqual(sub_v1.data["score_snapshot"]["total_score"], "5")

        # Admin creates Version 2 draft, saves custom EXTRA category with cap, and approves
        self.client.force_authenticate(self.admin)
        v2 = self.client.post(
            "/api/policies/",
            {"period": self.period.pk, "version": 2, "rules": {}},
            format="json",
        )
        self.assertEqual(v2.status_code, 201)
        v2_id = v2.data["id"]

        rules_with_extra = {
            **base_rules,
            "EXTRA": {
                "label": "Extra Academic Contribution",
                "points_per_item": 4,
                "max_points": 8,
                "is_enabled": True,
            },
        }
        saved = self.client.patch(
            f"/api/policies/{v2_id}/",
            {"rules": rules_with_extra},
            format="json",
        )
        self.assertEqual(saved.status_code, 200)
        self.assertIn("EXTRA", saved.data["rules"])

        # Unauthorized faculty and HOD cannot approve
        for non_admin in (faculty, hod):
            self.client.force_authenticate(non_admin)
            forbidden = self.client.post(f"/api/policies/{v2_id}/approve/")
            self.assertEqual(forbidden.status_code, 403)

        self.client.force_authenticate(self.admin)
        approved = self.client.post(f"/api/policies/{v2_id}/approve/")
        self.assertEqual(approved.status_code, 200)
        self.assertEqual(approved.data["status"], AppraisalPolicy.Status.APPROVED)
        self.assertTrue(
            AuditEvent.objects.filter(
                event_type="appraisal_policy_approved",
                object_id=str(v2_id),
            ).exists()
        )

        # Approved policy cannot be modified or re-approved
        self.assertEqual(
            self.client.patch(
                f"/api/policies/{v2_id}/",
                {"rules": base_rules},
                format="json",
            ).status_code,
            400,
        )
        self.assertEqual(self.client.post(f"/api/policies/{v2_id}/approve/").status_code, 400)

        # Historical v1 submission keeps its v1 policy and total score unchanged
        historical_sub = AppraisalSubmission.objects.get(pk=sub_v1.data["id"])
        self.assertEqual(historical_sub.policy.version, 1)
        self.assertEqual(historical_sub.score_snapshot["total_score"], "5")

        faculty2 = User.objects.create_user(
            username="extra_faculty_two",
            password="Faculty-password-123!",
            role=User.Role.FACULTY,
            department="Physics",
            employee_code="EXT002",
            email_verified=True,
        )
        Activity.objects.create(
            faculty=faculty2,
            category=Activity.Category.PUBLICATION,
            title="Predefined publication two",
            activity_date=date(2026, 5, 2),
            verification_status=Activity.Verification.VERIFIED,
        )

        # Second faculty submits EXTRA activities via dynamic category list & HOD verifies them
        self.client.force_authenticate(faculty2)
        cat_res = self.client.get("/api/criteria/categories/")
        self.assertEqual(cat_res.status_code, 200)
        extra_meta = next(row for row in cat_res.data if row["category"] == "EXTRA")
        self.assertEqual(extra_meta["label"], "Extra Academic Contribution")
        self.assertTrue(extra_meta["is_custom"])

        created_ids = []
        for idx in range(1, 4):
            act = self.client.post(
                "/api/activities/",
                {
                    "category": "EXTRA",
                    "title": f"Extra contribution {idx}",
                    "activity_date": f"2026-07-0{idx}",
                },
                format="json",
            )
            self.assertEqual(act.status_code, 201)
            self.assertEqual(act.data["category_label"], "Extra Academic Contribution")
            created_ids.append(act.data["id"])

        self.client.force_authenticate(hod)
        for act_id in created_ids:
            vres = self.client.post(
                f"/api/activities/{act_id}/verify/",
                {"verification_status": "VERIFIED"},
                format="json",
            )
            self.assertEqual(vres.status_code, 200)

        # Scoring calculates 3 * 4 = 12 capped at max_points = 8 + 5 (PUBLICATION) = 13
        self.client.force_authenticate(faculty2)
        score_res = self.client.get("/api/score/")
        self.assertEqual(score_res.status_code, 200)
        extra_row = next(row for row in score_res.data["breakdown"] if row["category"] == "EXTRA")
        self.assertEqual(extra_row["label"], "Extra Academic Contribution")
        self.assertEqual(extra_row["raw_subtotal"], "12")
        self.assertEqual(extra_row["max_points"], "8")
        self.assertTrue(extra_row["is_capped"])
        self.assertEqual(extra_row["subtotal"], "8")
        self.assertEqual(score_res.data["total_score"], "13")
        historical_sub.refresh_from_db()
        self.assertEqual(historical_sub.score_snapshot["total_score"], "5")

    def test_invalid_policy_definitions_and_malformed_json_return_400_atomically(self):
        # Malformed JSON payload returns 400 (never 500)
        malformed = self.client.post(
            "/api/policies/",
            "{not valid json",
            content_type="application/json",
        )
        self.assertEqual(malformed.status_code, 400)

        # Invalid custom definitions rejected with 400
        bad_payloads = [
            {"EXTRA": {"points_per_item": -2}},
            {"EXTRA": {"points_per_item": 5, "max_points": 2}},
            {"extra_lower": {"points_per_item": 5}},
            {"EXTRA": {"points_per_item": 5}, "extra": {"points_per_item": 3}},
        ]
        for bad_rules in bad_payloads:
            res = self.client.post(
                "/api/policies/",
                {"period": self.period.pk, "version": 1, "rules": bad_rules},
                format="json",
            )
            self.assertEqual(res.status_code, 400)
            self.assertIn("rules", res.data)

        # Missing predefined categories on approve returns 400 (not 500) and stays DRAFT
        draft = AppraisalPolicy.objects.create(
            period=self.period,
            version=1,
            rules={"EXTRA": {"points_per_item": 5, "max_points": 10}},
            status=AppraisalPolicy.Status.DRAFT,
        )
        incomplete_approve = self.client.post(f"/api/policies/{draft.pk}/approve/")
        self.assertEqual(incomplete_approve.status_code, 400)
        self.assertIn("rules", incomplete_approve.data)
        draft.refresh_from_db()
        self.assertEqual(draft.status, AppraisalPolicy.Status.DRAFT)
        self.assertIsNone(draft.approved_at)

    def test_automatic_policy_activation_supersedes_previous_recalculates_editable_and_rolls_back(self):
        from django.db import IntegrityError

        base_rules = {
            cat: {"points_per_item": 5, "max_points": 20, "is_enabled": True}
            for cat, _ in Activity.Category.choices
        }

        # 1. Draft created without explicit period automatically binds to active period and increments version
        auto_v1 = self.client.post("/api/policies/", {"rules": base_rules}, format="json")
        self.assertEqual(auto_v1.status_code, 201)
        self.assertEqual(auto_v1.data["period"], self.period.pk)
        self.assertEqual(auto_v1.data["version"], 1)
        self.assertEqual(auto_v1.data["lifecycle_status"], "DRAFT")

        # 2. Approving v1 automatically activates it for the active period
        act_v1 = self.client.post(f"/api/policies/{auto_v1.data['id']}/approve/")
        self.assertEqual(act_v1.status_code, 200)
        self.assertTrue(act_v1.data["is_active"])
        self.assertIsNotNone(act_v1.data["activated_at"])
        self.assertEqual(act_v1.data["approved_by"], self.admin.pk)
        self.assertEqual(act_v1.data["lifecycle_status"], "ACTIVE")

        # Prepare submitted/locked faculty + editable (REVISION) faculty + unsubmitted draft faculty
        submitted_faculty = User.objects.create_user(
            username="auto_sub_fac",
            password="Password-123!",
            role=User.Role.FACULTY,
            department="Physics",
            employee_code="ASF001",
            email_verified=True,
        )
        revision_faculty = User.objects.create_user(
            username="auto_rev_fac",
            password="Password-123!",
            role=User.Role.FACULTY,
            department="Physics",
            employee_code="ARF001",
            email_verified=True,
        )
        hod = User.objects.create_user(
            username="auto_hod",
            password="Password-123!",
            role=User.Role.HOD,
            department="Physics",
            employee_code="AHOD01",
            email_verified=True,
        )
        for fac in (submitted_faculty, revision_faculty):
            Activity.objects.create(
                faculty=fac,
                category=Activity.Category.PUBLICATION,
                title="Verified Paper",
                activity_date=date(2026, 6, 1),
                verification_status=Activity.Verification.VERIFIED,
            )

        self.client.force_authenticate(submitted_faculty)
        submitted_res = self.client.post(
            "/api/submissions/submit/",
            {"faculty_statement": "Locked under v1"},
            format="json",
        )
        self.assertEqual(submitted_res.status_code, 201)
        self.assertEqual(submitted_res.data["score_snapshot"]["total_score"], "5")

        self.client.force_authenticate(revision_faculty)
        rev_res = self.client.post(
            "/api/submissions/submit/",
            {"faculty_statement": "Will be editable"},
            format="json",
        )
        self.assertEqual(rev_res.status_code, 201)
        self.client.force_authenticate(hod)
        self.client.post(
            f"/api/submissions/{rev_res.data['id']}/review/",
            {"decision": "REVISION", "comments": "Needs update"},
            format="json",
        )

        # 3. Approve v2 (higher PUBLICATION points): activates v2, supersedes v1, updates editable, preserves submitted
        self.client.force_authenticate(self.admin)
        v2_rules = {
            **base_rules,
            "PUBLICATION": {"points_per_item": 15, "max_points": 30, "is_enabled": True},
            "EXTRA": {"label": "Extra Merit", "points_per_item": 4, "max_points": 8, "is_enabled": True},
        }
        auto_v2 = self.client.post("/api/policies/", {"rules": v2_rules}, format="json")
        self.assertEqual(auto_v2.status_code, 201)
        self.assertEqual(auto_v2.data["version"], 2)

        act_v2 = self.client.post(f"/api/policies/{auto_v2.data['id']}/approve/")
        self.assertEqual(act_v2.status_code, 200)
        self.assertTrue(act_v2.data["is_active"])
        self.assertEqual(act_v2.data["lifecycle_status"], "ACTIVE")

        v1_obj = AppraisalPolicy.objects.get(pk=auto_v1.data["id"])
        v2_obj = AppraisalPolicy.objects.get(pk=auto_v2.data["id"])
        self.assertFalse(v1_obj.is_active)
        self.assertIsNotNone(v1_obj.superseded_at)
        self.assertEqual(v1_obj.superseded_by_id, v2_obj.pk)
        self.assertEqual(v1_obj.status, AppraisalPolicy.Status.APPROVED)
        self.assertEqual(
            AppraisalPolicy.objects.filter(period=self.period, is_active=True).count(),
            1,
        )

        # Model & DB unique constraint enforce at most one active policy per period
        with self.assertRaises(ValidationError):
            AppraisalPolicy.objects.create(
                period=self.period,
                version=99,
                rules=base_rules,
                status=AppraisalPolicy.Status.APPROVED,
                is_active=True,
                approved_by=self.admin,
                approved_at=timezone.now(),
            )
        with self.assertRaises(IntegrityError), transaction.atomic():
            AppraisalPolicy.objects.bulk_create(
                [
                    AppraisalPolicy(
                        period=self.period,
                        version=99,
                        rules=base_rules,
                        status=AppraisalPolicy.Status.APPROVED,
                        is_active=True,
                        approved_by=self.admin,
                        approved_at=timezone.now(),
                    )
                ]
            )

        # Editable (REVISION) appraisal recalculated to v2 (15 pts), historical submitted stayed at v1 (5 pts)
        locked_sub = AppraisalSubmission.objects.get(pk=submitted_res.data["id"])
        editable_sub = AppraisalSubmission.objects.get(pk=rev_res.data["id"])
        self.assertEqual(locked_sub.policy_id, v1_obj.pk)
        self.assertEqual(str(locked_sub.total_score), "5.00")
        self.assertEqual(locked_sub.score_snapshot["total_score"], "5")
        self.assertEqual(editable_sub.policy_id, v2_obj.pk)
        self.assertEqual(str(editable_sub.total_score), "15.00")

        # Repeated/concurrent second approval fails cleanly with 400
        self.assertEqual(self.client.post(f"/api/policies/{v2_obj.pk}/approve/").status_code, 400)

        # 4. Future-period policy does not replace active period's effective policy and is SCHEDULED
        future_period = AppraisalPeriod.objects.create(
            name="Future Period 2027-28",
            start_date=date(2027, 1, 1),
            end_date=date(2027, 12, 31),
            is_active=False,
        )
        future_draft = self.client.post(
            "/api/policies/",
            {"period": future_period.pk, "rules": base_rules},
            format="json",
        )
        self.assertEqual(future_draft.status_code, 201)
        future_approved = self.client.post(f"/api/policies/{future_draft.data['id']}/approve/")
        self.assertEqual(future_approved.status_code, 200)
        self.assertEqual(future_approved.data["lifecycle_status"], "SCHEDULED")
        self.assertIsNone(future_approved.data["activated_at"])
        v2_obj.refresh_from_db()
        self.assertTrue(v2_obj.is_active)

        # 5. Cannot transfer an existing draft across periods
        v3_draft = self.client.post("/api/policies/", {"rules": v2_rules}, format="json")
        self.assertEqual(v3_draft.status_code, 201)
        transfer_attempt = self.client.patch(
            f"/api/policies/{v3_draft.data['id']}/",
            {"period": future_period.pk},
            format="json",
        )
        self.assertEqual(transfer_attempt.status_code, 400)
        self.assertIn("period", transfer_attempt.data)

        # 6. Transaction rollback on failure inside approval leaves v2_obj active and v3_draft as DRAFT
        with patch(
            "core.services.recalculate_editable_submissions_for_period",
            side_effect=RuntimeError("simulated db error"),
        ):
            with self.assertRaises(RuntimeError):
                self.client.post(f"/api/policies/{v3_draft.data['id']}/approve/")
        v2_obj.refresh_from_db()
        v3_obj = AppraisalPolicy.objects.get(pk=v3_draft.data["id"])
        self.assertTrue(v2_obj.is_active)
        self.assertIsNone(v2_obj.superseded_at)
        self.assertEqual(v3_obj.status, AppraisalPolicy.Status.DRAFT)
        self.assertFalse(v3_obj.is_active)

        # 7. Missing active period rejects draft auto-association, while explicit period approval remains valid
        self.period.is_active = False
        AppraisalPeriod.objects.filter(pk=self.period.pk).update(is_active=False)
        no_active_draft = self.client.post("/api/policies/", {"rules": base_rules}, format="json")
        self.assertEqual(no_active_draft.status_code, 400)
        self.assertIn("period", no_active_draft.data)
        inactive_approve = self.client.post(f"/api/policies/{v3_draft.data['id']}/approve/")
        self.assertEqual(inactive_approve.status_code, 200)
        self.assertTrue(inactive_approve.data["is_active"])
        self.assertIsNone(inactive_approve.data["activated_at"])
        v2_obj.refresh_from_db()
        self.assertFalse(v2_obj.is_active)
        self.assertEqual(v2_obj.superseded_by_id, v3_draft.data["id"])

    def test_policy_editing_revision_workflow_safe_deletion_archiving_and_permissions(self):
        base_rules = {
            cat: {"points_per_item": 5, "max_points": 20, "is_enabled": True}
            for cat, _ in Activity.Category.choices
        }
        faculty = User.objects.create_user(
            username="crud_faculty",
            password="Password-123!",
            role=User.Role.FACULTY,
            department="Physics",
            employee_code="CF001",
            email_verified=True,
        )
        hod = User.objects.create_user(
            username="crud_hod",
            password="Password-123!",
            role=User.Role.HOD,
            department="Physics",
            employee_code="CHOD01",
            email_verified=True,
        )

        # 1. Edit draft directly
        v1 = self.client.post("/api/policies/", {"rules": base_rules}, format="json")
        self.assertEqual(v1.status_code, 201)
        edited_rules = {**base_rules, "BOOK": {"points_per_item": 8, "max_points": 24, "is_enabled": True}}
        draft_edit = self.client.patch(f"/api/policies/{v1.data['id']}/", {"rules": edited_rules}, format="json")
        self.assertEqual(draft_edit.status_code, 200)
        self.assertEqual(draft_edit.data["rules"]["BOOK"]["points_per_item"], 8)

        # Approve v1 and submit an appraisal referencing v1
        self.assertEqual(self.client.post(f"/api/policies/{v1.data['id']}/approve/").status_code, 200)
        Activity.objects.create(
            faculty=faculty,
            category=Activity.Category.BOOK,
            title="Reference Textbook",
            activity_date=date(2026, 5, 10),
            verification_status=Activity.Verification.VERIFIED,
        )
        self.client.force_authenticate(faculty)
        sub_res = self.client.post("/api/submissions/submit/", {"faculty_statement": "v1 submission"}, format="json")
        self.assertEqual(sub_res.status_code, 201)
        self.assertEqual(sub_res.data["score_snapshot"]["total_score"], "8")

        # Non-admin users cannot revise, edit, or delete policies
        for non_admin in (faculty, hod):
            self.client.force_authenticate(non_admin)
            self.assertEqual(self.client.post(f"/api/policies/{v1.data['id']}/revise/").status_code, 403)
            self.assertEqual(self.client.delete(f"/api/policies/{v1.data['id']}/").status_code, 403)

        # 2. Revise approved policy -> creates new draft linked via parent_policy; historical v1 stays intact
        self.client.force_authenticate(self.admin)
        rev2 = self.client.post(f"/api/policies/{v1.data['id']}/revise/")
        self.assertEqual(rev2.status_code, 201)
        self.assertEqual(rev2.data["status"], AppraisalPolicy.Status.DRAFT)
        self.assertEqual(rev2.data["version"], 2)
        self.assertEqual(rev2.data["parent_policy"], v1.data["id"])

        rev2_rules = {
            **edited_rules,
            "EXTRA": {"label": "Extra Merit", "points_per_item": 6, "max_points": 12, "is_enabled": True},
        }
        self.assertEqual(
            self.client.patch(f"/api/policies/{rev2.data['id']}/", {"rules": rev2_rules}, format="json").status_code,
            200,
        )
        self.assertEqual(self.client.post(f"/api/policies/{rev2.data['id']}/approve/").status_code, 200)

        # Historical submission retains original v1 score and reference
        sub_obj = AppraisalSubmission.objects.get(pk=sub_res.data["id"])
        self.assertEqual(sub_obj.policy_id, v1.data["id"])
        self.assertEqual(sub_obj.score_snapshot["total_score"], "8")

        # Superseded v1 can also be revised into v3 draft
        rev3 = self.client.post(f"/api/policies/{v1.data['id']}/revise/")
        self.assertEqual(rev3.status_code, 201)
        self.assertEqual(rev3.data["parent_policy"], v1.data["id"])

        # 3. Permanently delete unused draft policy (v3)
        del_unused = self.client.delete(f"/api/policies/{rev3.data['id']}/")
        self.assertEqual(del_unused.status_code, 200)
        self.assertEqual(del_unused.data["action"], "deleted")
        self.assertFalse(AppraisalPolicy.objects.filter(pk=rev3.data["id"]).exists())

        # 4. Active unused policy (v2) deletion without confirmation fails 400; with confirm_no_effective_policy deletes
        blocked_active_del = self.client.delete(f"/api/policies/{rev2.data['id']}/")
        self.assertEqual(blocked_active_del.status_code, 400)

        # Create unused v4 approved & active, then delete with replacement=v1 -> activates v1
        rev4 = self.client.post(f"/api/policies/{rev2.data['id']}/revise/")
        self.assertEqual(rev4.status_code, 201)
        self.assertEqual(self.client.post(f"/api/policies/{rev4.data['id']}/approve/").status_code, 200)
        del_with_replacement = self.client.delete(
            f"/api/policies/{rev4.data['id']}/",
            {"replacement_policy": v1.data["id"]},
            format="json",
        )
        self.assertEqual(del_with_replacement.status_code, 200)
        self.assertEqual(del_with_replacement.data["action"], "deleted")
        self.assertTrue(AppraisalPolicy.objects.get(pk=v1.data["id"]).is_active)

        # 5. Referenced active policy (v1) is archived (not deleted), preserving submission FK and snapshot
        archive_res = self.client.delete(
            f"/api/policies/{v1.data['id']}/",
            {"replacement_policy": rev2.data["id"]},
            format="json",
        )
        self.assertEqual(archive_res.status_code, 200)
        self.assertEqual(archive_res.data["action"], "archived")
        v1_obj = AppraisalPolicy.objects.get(pk=v1.data["id"])
        self.assertEqual(v1_obj.status, AppraisalPolicy.Status.RETIRED)
        self.assertFalse(v1_obj.is_active)
        self.assertTrue(AppraisalPolicy.objects.get(pk=rev2.data["id"]).is_active)
        sub_obj.refresh_from_db()
        self.assertEqual(sub_obj.policy_id, v1.data["id"])
        self.assertEqual(sub_obj.score_snapshot["total_score"], "8")

        # Archiving or deleting active rev2 with explicit no-effective confirmation succeeds cleanly
        del_rev2 = self.client.delete(
            f"/api/policies/{rev2.data['id']}/",
            {"confirm_no_effective_policy": True},
            format="json",
        )
        self.assertEqual(del_rev2.status_code, 200)
        self.assertEqual(AppraisalPolicy.objects.filter(period=self.period, is_active=True).count(), 0)

class DataRetentionTests(TestCase):
    @override_settings(NOTIFICATION_RETENTION_DAYS=30)
    def test_retention_command_is_dry_run_unless_explicitly_applied(self):
        old_read = Notification.objects.create(user=User.objects.create_user(username="old_notice"), message="Read", is_read=True)
        Notification.objects.filter(pk=old_read.pk).update(created_at=timezone.now() - timedelta(days=45))
        unread = Notification.objects.create(user=old_read.user, message="Unread", is_read=False)
        output = StringIO()
        call_command("apply_data_retention", stdout=output)
        self.assertIn("Dry run", output.getvalue())
        self.assertTrue(Notification.objects.filter(pk=old_read.pk).exists())
        call_command("apply_data_retention", "--apply", stdout=StringIO())
        self.assertFalse(Notification.objects.filter(pk=old_read.pk).exists())
        self.assertTrue(Notification.objects.filter(pk=unread.pk).exists())

    @override_settings(NOTIFICATION_RETENTION_DAYS=0)
    def test_retention_command_requires_explicit_period(self):
        with self.assertRaises(CommandError):
            call_command("apply_data_retention")


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    PASSWORD_RESET_FRONTEND_URL="https://app.example.edu/reset-password",
    EMAIL_VERIFICATION_FRONTEND_URL="https://app.example.edu/verify-email",
    PUBLIC_REGISTRATION_ENABLED=True,
)
class AccountSecurityWorkflowTests(APITestCase):
    def setUp(self):
        cache.clear()
        mail.outbox.clear()

    @override_settings(DEBUG=True)
    @patch("core.views.send_email_verification", side_effect=Exception("mail unavailable"))
    def test_local_registration_survives_email_delivery_failure(self, send_email):
        response = self.client.post(
            "/api/auth/register/",
            {
                "username": "console_email_faculty",
                "email": "console_faculty@example.edu",
                "first_name": "Console",
                "last_name": "Faculty",
                "password": "SecurePassword123!",
                "employee_code": "CONSOLE001",
                "department": "Physics",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201)
        self.assertIn("Account created locally", str(response.data["detail"]))
        send_email.assert_called_once()

    def test_registration_requires_email_verification_before_token_login(self):
        response = self.client.post(
            "/api/auth/register/",
            {
                "username": "new_faculty",
                "email": "new_faculty@example.edu",
                "first_name": "New",
                "last_name": "Faculty",
                "password": "SecurePassword123!",
                "employee_code": "NEW001",
                "department": "Physics",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201)
        user = User.objects.get(username="new_faculty")
        self.assertFalse(user.email_verified)
        login = self.client.post(
            "/api/auth/token/",
            {"username": "new_faculty", "password": "SecurePassword123!"},
        )
        self.assertEqual(login.status_code, 400)
        token = signing.dumps(
            {"user_id": user.pk, "email": user.email},
            salt="facultyadvance.email-verification",
        )
        verified = self.client.post("/api/auth/verify-email/", {"token": token})
        self.assertEqual(verified.status_code, 200)
        login = self.client.post(
            "/api/auth/token/",
            {"username": "new_faculty", "password": "SecurePassword123!"},
        )
        self.assertEqual(login.status_code, 200)

    def test_password_reset_mail_issues_one_time_token(self):
        user = User.objects.create_user(
            username="reset_user",
            email="reset@example.edu",
            password="OldSecurePassword123!",
            email_verified=True,
        )
        response = self.client.post(
            "/api/auth/password-reset/", {"email": user.email}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(mail.outbox), 1)
        link = mail.outbox[0].body.splitlines()[-1]
        query = parse_qs(urlsplit(link).query)
        reset = self.client.post(
            "/api/auth/password-reset/confirm/",
            {
                "uid": query["uid"][0],
                "token": query["token"][0],
                "new_password": "NewSecurePassword456!",
            },
            format="json",
        )
        self.assertEqual(reset.status_code, 200)
        user.refresh_from_db()
        self.assertTrue(user.check_password("NewSecurePassword456!"))
        reused = self.client.post(
            "/api/auth/password-reset/confirm/",
            {
                "uid": query["uid"][0],
                "token": query["token"][0],
                "new_password": "AnotherSecurePassword789!",
            },
            format="json",
        )
        self.assertEqual(reused.status_code, 400)

    def test_registration_trims_fields_assigns_faculty_only_and_preserves_verification_login(self):
        response = self.client.post(
            "/api/auth/register/",
            {
                "username": "  trimmed_faculty  ",
                "email": "  Trimmed.Faculty@Example.EDU  ",
                "first_name": "  Asha  ",
                "last_name": "  Patel  ",
                "password": "FacultyStrongPass123!",
                "employee_code": "  FAC901  ",
                "department": "  Physics  ",
                "designation": "Assistant Professor",
                "role": "ADMIN",
                "is_staff": True,
                "is_superuser": True,
                "email_verified": True,
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201)
        user = User.objects.get(username="trimmed_faculty")
        self.assertEqual(user.email, "trimmed.faculty@example.edu")
        self.assertEqual(user.employee_code, "FAC901")
        self.assertEqual(user.department, "Physics")
        self.assertEqual(user.role, User.Role.FACULTY)
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)
        self.assertFalse(user.email_verified)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("https://app.example.edu/verify-email?token=", mail.outbox[0].body)

        unverified_login = self.client.post(
            "/api/auth/token/",
            {"username": "trimmed_faculty", "password": "FacultyStrongPass123!"},
            format="json",
        )
        self.assertEqual(unverified_login.status_code, 400)

        token = parse_qs(urlsplit(mail.outbox[0].body.splitlines()[-1]).query)["token"][0]
        verify_res = self.client.post("/api/auth/verify-email/", {"token": token}, format="json")
        self.assertEqual(verify_res.status_code, 200)

        verified_login = self.client.post(
            "/api/auth/token/",
            {"username": "trimmed_faculty", "password": "FacultyStrongPass123!"},
            format="json",
        )
        self.assertEqual(verified_login.status_code, 200)
        self.assertIn("access", verified_login.data)

    def test_registration_rejects_duplicate_username_email_and_employee_code(self):
        User.objects.create_user(
            username="existing_user",
            email="existing.faculty@example.edu",
            password="ExistingStrongPass123!",
            first_name="Existing",
            last_name="Faculty",
            employee_code="EMP500",
            department="Chemistry",
            role=User.Role.FACULTY,
            email_verified=True,
        )

        dup_username = self.client.post(
            "/api/auth/register/",
            {
                "username": " EXISTING_USER ",
                "email": "unique1@example.edu",
                "first_name": "Test",
                "last_name": "One",
                "password": "FacultyStrongPass123!",
                "employee_code": "EMP501",
                "department": "Physics",
            },
            format="json",
        )
        self.assertEqual(dup_username.status_code, 400)
        self.assertIn("username", dup_username.data)

        dup_email = self.client.post(
            "/api/auth/register/",
            {
                "username": "unique_user_1",
                "email": "EXISTING.FACULTY@example.edu",
                "first_name": "Test",
                "last_name": "Two",
                "password": "FacultyStrongPass123!",
                "employee_code": "EMP502",
                "department": "Physics",
            },
            format="json",
        )
        self.assertEqual(dup_email.status_code, 400)
        self.assertIn("email", dup_email.data)
        self.assertIn("already exists", str(dup_email.data["email"][0]))

        dup_code = self.client.post(
            "/api/auth/register/",
            {
                "username": "unique_user_2",
                "email": "unique2@example.edu",
                "first_name": "Test",
                "last_name": "Three",
                "password": "FacultyStrongPass123!",
                "employee_code": "emp500",
                "department": "Physics",
            },
            format="json",
        )
        self.assertEqual(dup_code.status_code, 400)
        self.assertIn("employee_code", dup_code.data)

    def test_registration_rejects_invalid_and_similar_passwords(self):
        short_res = self.client.post(
            "/api/auth/register/",
            {
                "username": "pw_short",
                "email": "pw_short@example.edu",
                "first_name": "Short",
                "last_name": "Pass",
                "password": "Short1!",
                "employee_code": "PW001",
                "department": "Physics",
            },
            format="json",
        )
        self.assertEqual(short_res.status_code, 400)
        self.assertIn("password", short_res.data)

        weak_classes = self.client.post(
            "/api/auth/register/",
            {
                "username": "pw_weak",
                "email": "pw_weak@example.edu",
                "first_name": "Weak",
                "last_name": "Classes",
                "password": "onlylowercaseletters",
                "employee_code": "PW002",
                "department": "Physics",
            },
            format="json",
        )
        self.assertEqual(weak_classes.status_code, 400)
        self.assertIn("password", weak_classes.data)

        similar_res = self.client.post(
            "/api/auth/register/",
            {
                "username": "ScholarAlpha99",
                "email": "scholar.alpha@example.edu",
                "first_name": "Scholar",
                "last_name": "Alpha",
                "password": "ScholarAlpha99!",
                "employee_code": "PW003",
                "department": "Physics",
            },
            format="json",
        )
        self.assertEqual(similar_res.status_code, 400)
        self.assertIn("password", similar_res.data)

    @override_settings(CORS_ALLOWED_ORIGINS=["http://localhost:5173", "http://127.0.0.1:5173"])
    def test_registration_cors_allows_configured_frontend_origin(self):
        preflight = self.client.options(
            "/api/auth/register/",
            HTTP_ORIGIN="http://localhost:5173",
            HTTP_ACCESS_CONTROL_REQUEST_METHOD="POST",
            HTTP_ACCESS_CONTROL_REQUEST_HEADERS="content-type",
        )
        self.assertIn(preflight.status_code, (200, 204))
        self.assertEqual(
            preflight.headers.get("Access-Control-Allow-Origin"),
            "http://localhost:5173",
        )

        post_res = self.client.post(
            "/api/auth/register/",
            {
                "username": "cors_faculty",
                "email": "cors_faculty@example.edu",
                "first_name": "Cors",
                "last_name": "Tester",
                "password": "CorsStrongPass123!",
                "employee_code": "CORS01",
                "department": "Physics",
            },
            format="json",
            HTTP_ORIGIN="http://localhost:5173",
        )
        self.assertEqual(post_res.status_code, 201)
        self.assertEqual(
            post_res.headers.get("Access-Control-Allow-Origin"),
            "http://localhost:5173",
        )

    @patch("core.views.time.time")
    def test_registration_failed_attempt_limit_cooldown_refresh_and_expiry(self, mock_time):
        now = 1_700_000_000.0
        mock_time.return_value = now
        invalid_payload = {
            "username": "cooldown_faculty",
            "email": "cooldown@example.edu",
            "first_name": "Cooldown",
            "last_name": "Tester",
            "password": "short",
            "employee_code": "CD001",
            "department": "Physics",
        }
        valid_payload = {
            **invalid_payload,
            "password": "CooldownStrongPass123!",
        }

        first = self.client.post("/api/auth/register/", invalid_payload, format="json")
        self.assertEqual(first.status_code, 400)
        self.assertEqual(first.data["failed_attempts"], 1)
        self.assertEqual(first.data["remaining_attempts"], 2)
        self.assertFalse(first.data["cooldown_active"])

        second = self.client.post("/api/auth/register/", invalid_payload, format="json")
        self.assertEqual(second.status_code, 400)
        self.assertEqual(second.data["failed_attempts"], 2)
        self.assertEqual(second.data["remaining_attempts"], 1)
        self.assertFalse(second.data["cooldown_active"])

        third = self.client.post("/api/auth/register/", invalid_payload, format="json")
        self.assertEqual(third.status_code, 400)
        self.assertEqual(third.data["failed_attempts"], 3)
        self.assertEqual(third.data["remaining_attempts"], 0)
        self.assertTrue(third.data["cooldown_active"])
        self.assertEqual(third.data["retry_after"], 30)
        self.assertEqual(third.headers.get("Retry-After"), "30")

        mock_time.return_value = now + 10.0
        fourth = self.client.post("/api/auth/register/", valid_payload, format="json")
        self.assertEqual(fourth.status_code, 429)
        self.assertEqual(fourth.headers.get("Retry-After"), "20")
        self.assertEqual(fourth.data["remaining_seconds"], 20)
        self.assertTrue(fourth.data["cooldown_active"])

        mock_time.return_value = now + 15.0
        refreshed = self.client.get("/api/auth/register/")
        self.assertEqual(refreshed.status_code, 200)
        self.assertTrue(refreshed.data["cooldown_active"])
        self.assertEqual(refreshed.data["retry_after"], 15)
        self.assertEqual(refreshed.headers.get("Retry-After"), "15")

        blocked_after_refresh = self.client.post("/api/auth/register/", valid_payload, format="json")
        self.assertEqual(blocked_after_refresh.status_code, 429)

        mock_time.return_value = now + 30.0
        expired_status = self.client.get("/api/auth/register/")
        self.assertEqual(expired_status.status_code, 200)
        self.assertFalse(expired_status.data["cooldown_active"])
        self.assertEqual(expired_status.data["failed_attempts"], 0)
        self.assertEqual(expired_status.data["remaining_attempts"], 3)

        recovered = self.client.post("/api/auth/register/", valid_payload, format="json")
        self.assertEqual(recovered.status_code, 201)

    def test_successful_registration_resets_attempt_counter_and_isolates_clients(self):
        client_a_invalid = {
            "username": "client_a",
            "email": "client_a@example.edu",
            "first_name": "Client",
            "last_name": "Alpha",
            "password": "weak",
            "employee_code": "CA001",
            "department": "Physics",
        }
        client_a_valid = {
            **client_a_invalid,
            "password": "ClientAlphaStrong123!",
        }
        client_b_invalid = {
            "username": "client_b",
            "email": "client_b@example.edu",
            "first_name": "Client",
            "last_name": "Beta",
            "password": "weak",
            "employee_code": "CB001",
            "department": "Chemistry",
        }

        for expected_remaining in (2, 1):
            fail_a = self.client.post(
                "/api/auth/register/",
                client_a_invalid,
                format="json",
                REMOTE_ADDR="10.0.0.10",
            )
            self.assertEqual(fail_a.status_code, 400)
            self.assertEqual(fail_a.data["remaining_attempts"], expected_remaining)

        status_b = self.client.get("/api/auth/register/", REMOTE_ADDR="10.0.0.20")
        self.assertEqual(status_b.status_code, 200)
        self.assertEqual(status_b.data["remaining_attempts"], 3)
        self.assertFalse(status_b.data["cooldown_active"])

        fail_b = self.client.post(
            "/api/auth/register/",
            client_b_invalid,
            format="json",
            REMOTE_ADDR="10.0.0.20",
        )
        self.assertEqual(fail_b.status_code, 400)
        self.assertEqual(fail_b.data["remaining_attempts"], 2)

        success_a = self.client.post(
            "/api/auth/register/",
            client_a_valid,
            format="json",
            REMOTE_ADDR="10.0.0.10",
        )
        self.assertEqual(success_a.status_code, 201)

        reset_a = self.client.get("/api/auth/register/", REMOTE_ADDR="10.0.0.10")
        self.assertEqual(reset_a.status_code, 200)
        self.assertEqual(reset_a.data["failed_attempts"], 0)
        self.assertEqual(reset_a.data["remaining_attempts"], 3)

    @patch("core.views.time.time")
    def test_existing_login_and_email_verification_unaffected_by_registration_cooldown(self, mock_time):
        mock_time.return_value = 1_700_000_500.0
        unverified_user = User.objects.create_user(
            username="pending_verify_user",
            email="pending.verify@example.edu",
            password="ExistingStrongPass123!",
            role=User.Role.FACULTY,
            email_verified=False,
        )
        token = signing.dumps(
            {"user_id": unverified_user.pk, "email": unverified_user.email},
            salt="facultyadvance.email-verification",
        )

        invalid_payload = {
            "username": "spam_reg",
            "email": "spam_reg@example.edu",
            "first_name": "Spam",
            "last_name": "Reg",
            "password": "bad",
            "employee_code": "SP001",
            "department": "Physics",
        }
        for _ in range(3):
            self.client.post("/api/auth/register/", invalid_payload, format="json")
        blocked = self.client.post("/api/auth/register/", invalid_payload, format="json")
        self.assertEqual(blocked.status_code, 429)

        verify_res = self.client.post("/api/auth/verify-email/", {"token": token}, format="json")
        self.assertEqual(verify_res.status_code, 200)

        login_res = self.client.post(
            "/api/auth/token/",
            {"username": "pending_verify_user", "password": "ExistingStrongPass123!"},
            format="json",
        )
        self.assertEqual(login_res.status_code, 200)
        self.assertIn("access", login_res.data)


class GoogleSSOWorkflowTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(
            username="google_faculty",
            email="faculty@university.example",
            password="ExistingSecurePassword123!",
            role="FACULTY",
        )

    @override_settings(
        GOOGLE_SSO_CLIENT_ID="",
        GOOGLE_SSO_CLIENT_SECRET="",
        GOOGLE_SSO_WORKSPACE_DOMAIN="",
        GOOGLE_SSO_REDIRECT_URI="",
    )
    def test_sso_start_fails_closed_until_configured(self):
        response = self.client.get("/api/auth/google/start/")
        self.assertEqual(response.status_code, 503)

    def test_login_ticket_is_single_use_and_returns_tokens(self):
        raw_ticket = "one-time-ticket-value"
        import hashlib

        ticket = GoogleSSOLoginTicket.objects.create(
            user=self.user,
            token_hash=hashlib.sha256(raw_ticket.encode("utf-8")).hexdigest(),
            expires_at=timezone.now() + timedelta(seconds=90),
        )
        response = self.client.post(
            "/api/auth/google/complete/", {"ticket": raw_ticket}, format="json"
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("access", response.data)
        self.assertIn("refresh", response.data)
        ticket.refresh_from_db()
        self.assertIsNotNone(ticket.consumed_at)

        replay = self.client.post(
            "/api/auth/google/complete/", {"ticket": raw_ticket}, format="json"
        )
        self.assertEqual(replay.status_code, 400)

    def test_expired_login_ticket_is_rejected(self):
        raw_ticket = "expired-one-time-ticket"
        import hashlib

        GoogleSSOLoginTicket.objects.create(
            user=self.user,
            token_hash=hashlib.sha256(raw_ticket.encode("utf-8")).hexdigest(),
            expires_at=timezone.now() - timedelta(seconds=1),
        )
        response = self.client.post(
            "/api/auth/google/complete/", {"ticket": raw_ticket}, format="json"
        )
        self.assertEqual(response.status_code, 400)


class MalwareScannerIntegrationTests(SimpleTestCase):
    class FakeClamdSocket:
        def __init__(self, scan_reply=b"stream: OK\0"):
            self.scan_reply = scan_reply
            self.calls = 0

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def settimeout(self, timeout):
            pass

        def sendall(self, payload):
            pass

        def recv(self, size):
            self.calls += 1
            if self.calls == 1:
                return b"PONG\0"
            return self.scan_reply if self.calls == 2 else b""

    @override_settings(MALWARE_SCANNER="clamd", CLAMD_HOST="scanner", CLAMD_PORT=3310, CLAMD_TIMEOUT=1)
    def test_clamd_clean_result_is_accepted(self):
        upload = SimpleUploadedFile("evidence.pdf", b"safe file")
        fake_socket = self.FakeClamdSocket()
        with patch("core.services.socket.create_connection", return_value=fake_socket):
            self.assertTrue(scan_uploaded_file(upload))

    @override_settings(MALWARE_SCANNER="clamd", CLAMD_HOST="scanner", CLAMD_PORT=3310, CLAMD_TIMEOUT=1)
    def test_clamd_infected_result_is_rejected(self):
        upload = SimpleUploadedFile("evidence.pdf", b"infected test payload")
        fake_socket = self.FakeClamdSocket(b"stream: Eicar-Test-Signature FOUND\0")
        with patch("core.services.socket.create_connection", return_value=fake_socket):
            self.assertFalse(scan_uploaded_file(upload))

    @override_settings(MALWARE_SCANNER="clamd", CLAMD_HOST="scanner", CLAMD_PORT=3310, CLAMD_TIMEOUT=1)
    def test_clamd_outage_fails_closed(self):
        upload = SimpleUploadedFile("evidence.pdf", b"safe file")
        with patch("core.services.socket.create_connection", side_effect=OSError("offline")):
            with self.assertRaises(RuntimeError):
                scan_uploaded_file(upload)

    @override_settings(MALWARE_SCANNER="clamd", CLAMD_HOST="scanner", CLAMD_PORT=3310, CLAMD_TIMEOUT=1)
    def test_clamd_unrecognized_reply_fails_closed(self):
        upload = SimpleUploadedFile("evidence.pdf", b"safe file")
        fake_socket = self.FakeClamdSocket(b"unrecognized response\0")
        with patch("core.services.socket.create_connection", return_value=fake_socket):
            with self.assertRaises(RuntimeError):
                scan_uploaded_file(upload)


class AppraisalSubmissionLockingTests(APITestCase):
    def setUp(self):
        self.faculty = User.objects.create_user(
            username="lock_faculty",
            password="SecurePassword123!",
            role=User.Role.FACULTY,
            department="Computer Science",
            employee_code="CS101",
            designation="Assistant Professor",
        )
        self.hod = User.objects.create_user(
            username="lock_hod",
            password="SecurePassword123!",
            role=User.Role.HOD,
            department="Computer Science",
            employee_code="CS001",
            designation="Professor & HOD",
        )
        self.admin = User.objects.create_user(
            username="lock_admin",
            password="SecurePassword123!",
            role=User.Role.ADMIN,
        )
        self.period = AppraisalPeriod.objects.create(
            name="AY 2026-27",
            start_date=date(2026, 4, 1),
            end_date=date(2027, 3, 31),
            is_active=True,
        )
        self.policy = AppraisalPolicy.objects.create(
            period=self.period,
            version=1,
            rules={
                category: {"points_per_item": 5, "max_points": 25}
                for category, _ in Activity.Category.choices
            },
            status=AppraisalPolicy.Status.APPROVED,
            approved_by=self.admin,
            approved_at=timezone.now(),
        )
        self.activity = Activity.objects.create(
            faculty=self.faculty,
            category=Activity.Category.PUBLICATION,
            title="Pre-submission paper",
            activity_date=date(2026, 6, 15),
        )

    def test_faculty_can_edit_activities_before_submission(self):
        self.client.force_authenticate(self.faculty)
        patch_res = self.client.patch(
            f"/api/activities/{self.activity.id}/",
            {"title": "Updated pre-submission paper"},
            format="json",
        )
        self.assertEqual(patch_res.status_code, 200)
        self.activity.refresh_from_db()
        self.assertEqual(self.activity.title, "Updated pre-submission paper")

        create_res = self.client.post(
            "/api/activities/",
            {
                "category": "PROJECT",
                "title": "New research project",
                "activity_date": "2026-07-01",
            },
            format="json",
        )
        self.assertEqual(create_res.status_code, 201)
        new_act_id = create_res.data["id"]

        del_res = self.client.delete(f"/api/activities/{new_act_id}/")
        self.assertEqual(del_res.status_code, 204)
        self.assertFalse(Activity.objects.filter(pk=new_act_id).exists())

    def test_faculty_cannot_edit_activities_after_submission(self):
        self.client.force_authenticate(self.faculty)
        sub_res = self.client.post(
            "/api/submissions/submit/",
            {"faculty_statement": "My annual appraisal"},
            format="json",
        )
        self.assertEqual(sub_res.status_code, 201)

        patch_res = self.client.patch(
            f"/api/activities/{self.activity.id}/",
            {"title": "Hacked Title"},
            format="json",
        )
        self.assertEqual(patch_res.status_code, 409)
        self.activity.refresh_from_db()
        self.assertEqual(self.activity.title, "Pre-submission paper")

        create_res = self.client.post(
            "/api/activities/",
            {
                "category": "PROJECT",
                "title": "Locked period project",
                "activity_date": "2026-08-01",
            },
            format="json",
        )
        self.assertEqual(create_res.status_code, 409)

        del_res = self.client.delete(f"/api/activities/{self.activity.id}/")
        self.assertEqual(del_res.status_code, 409)
        self.assertTrue(Activity.objects.filter(pk=self.activity.id).exists())

    def test_faculty_can_edit_activities_when_revision_is_requested(self):
        submission = AppraisalSubmission.objects.create(
            faculty=self.faculty,
            period=self.period,
            policy=self.policy,
            total_score=5,
            status=AppraisalSubmission.Status.SUBMITTED,
        )
        submission.status = AppraisalSubmission.Status.REVISION
        submission.save()

        self.client.force_authenticate(self.faculty)
        patch_res = self.client.patch(
            f"/api/activities/{self.activity.id}/",
            {"title": "Revised title after feedback"},
            format="json",
        )
        self.assertEqual(patch_res.status_code, 200)
        self.activity.refresh_from_db()
        self.assertEqual(self.activity.title, "Revised title after feedback")

        create_res = self.client.post(
            "/api/activities/",
            {
                "category": "FDP",
                "title": "FDP during revision",
                "activity_date": "2026-09-01",
            },
            format="json",
        )
        self.assertEqual(create_res.status_code, 201)

    def test_faculty_cannot_edit_activities_after_resubmission(self):
        submission = AppraisalSubmission.objects.create(
            faculty=self.faculty,
            period=self.period,
            policy=self.policy,
            total_score=5,
            status=AppraisalSubmission.Status.REVISION,
        )
        self.client.force_authenticate(self.faculty)
        resub_res = self.client.post(
            "/api/submissions/submit/",
            {"faculty_statement": "Resubmitted with updates"},
            format="json",
        )
        self.assertEqual(resub_res.status_code, 200)
        submission.refresh_from_db()
        self.assertEqual(submission.status, AppraisalSubmission.Status.SUBMITTED)

        patch_res = self.client.patch(
            f"/api/activities/{self.activity.id}/",
            {"title": "Cannot change after resubmission"},
            format="json",
        )
        self.assertEqual(patch_res.status_code, 409)

    def test_crossref_import_cannot_bypass_submission_locking(self):
        AppraisalSubmission.objects.create(
            faculty=self.faculty,
            period=self.period,
            policy=self.policy,
            total_score=5,
            status=AppraisalSubmission.Status.SUBMITTED,
        )
        self.client.force_authenticate(self.faculty)

        fake_crossref_response = {
            "message": {
                "title": ["Published Work in Locked Period"],
                "author": [{"given": "Test", "family": "Author"}],
                "published-print": {"date-parts": [[2026, 7, 20]]},
                "container-title": ["Journal of Testing"],
                "DOI": "10.1000/locked.crossref.doi",
            }
        }
        with patch("requests.get") as mock_get:
            mock_get.return_value.status_code = 200
            mock_get.return_value.json.return_value = fake_crossref_response
            res = self.client.post(
                "/api/research/crossref/import/",
                {"doi": "10.1000/locked.crossref.doi"},
                format="json",
            )
            self.assertEqual(res.status_code, 409)

    def test_evidence_upload_cannot_bypass_submission_locking(self):
        AppraisalSubmission.objects.create(
            faculty=self.faculty,
            period=self.period,
            policy=self.policy,
            total_score=5,
            status=AppraisalSubmission.Status.SUBMITTED,
        )
        self.client.force_authenticate(self.faculty)
        upload = SimpleUploadedFile("evidence.pdf", b"%PDF-1.4 sample content", content_type="application/pdf")
        res = self.client.post(
            f"/api/activities/{self.activity.id}/evidence/",
            {"file": upload},
            format="multipart",
        )
        self.assertEqual(res.status_code, 409)

    def test_faculty_cannot_change_department_or_employee_code(self):
        self.client.force_authenticate(self.faculty)
        res = self.client.patch(
            "/api/auth/me/",
            {
                "department": "Mechanical Engineering",
                "employee_code": "ME999",
                "designation": "Dean",
                "first_name": "NewFirst",
                "phone": "9998887776",
            },
            format="json",
        )
        self.assertEqual(res.status_code, 200)
        self.faculty.refresh_from_db()
        self.assertEqual(self.faculty.department, "Computer Science")
        self.assertEqual(self.faculty.employee_code, "CS101")
        self.assertEqual(self.faculty.designation, "Assistant Professor")
        self.assertEqual(self.faculty.first_name, "NewFirst")
        self.assertEqual(self.faculty.phone, "9998887776")

    def test_hod_cannot_change_department_or_role(self):
        self.client.force_authenticate(self.hod)
        res = self.client.patch(
            "/api/auth/me/",
            {
                "department": "Civil Engineering",
                "role": User.Role.ADMIN,
                "first_name": "NewHodName",
            },
            format="json",
        )
        self.assertEqual(res.status_code, 200)
        self.hod.refresh_from_db()
        self.assertEqual(self.hod.department, "Computer Science")
        self.assertEqual(self.hod.role, User.Role.HOD)
        self.assertEqual(self.hod.first_name, "NewHodName")

    def test_reviewer_verification_still_works_after_submission(self):
        AppraisalSubmission.objects.create(
            faculty=self.faculty,
            period=self.period,
            policy=self.policy,
            total_score=0,
            status=AppraisalSubmission.Status.SUBMITTED,
        )
        self.client.force_authenticate(self.hod)
        res = self.client.post(
            f"/api/activities/{self.activity.id}/verify/",
            {
                "verification_status": "VERIFIED",
                "reviewer_note": "Verified by HOD successfully.",
            },
            format="json",
        )
        self.assertEqual(res.status_code, 200)
        self.activity.refresh_from_db()
        self.assertEqual(self.activity.verification_status, Activity.Verification.VERIFIED)
        self.assertEqual(self.activity.reviewer_note, "Verified by HOD successfully.")

    def test_activities_in_unrelated_period_remain_editable(self):
        AppraisalSubmission.objects.create(
            faculty=self.faculty,
            period=self.period,
            policy=self.policy,
            total_score=5,
            status=AppraisalSubmission.Status.SUBMITTED,
        )
        old_activity = Activity.objects.create(
            faculty=self.faculty,
            category=Activity.Category.TEACHING,
            title="Previous year course",
            activity_date=date(2025, 5, 10),
        )
        self.client.force_authenticate(self.faculty)
        res = self.client.patch(
            f"/api/activities/{old_activity.id}/",
            {"title": "Updated previous year course"},
            format="json",
        )
        self.assertEqual(res.status_code, 200)
        old_activity.refresh_from_db()
        self.assertEqual(old_activity.title, "Updated previous year course")

    def test_activity_edits_before_submission(self):
        """Faculty can freely edit activities before submitting an appraisal."""
        self.client.force_authenticate(self.faculty)
        res = self.client.patch(
            f"/api/activities/{self.activity.id}/",
            {"title": "Updated Before Submission", "description": "New details added"},
            format="json",
        )
        self.assertEqual(res.status_code, 200)
        self.activity.refresh_from_db()
        self.assertEqual(self.activity.title, "Updated Before Submission")
        self.assertEqual(self.activity.description, "New details added")

    def test_activity_deletion_before_submission(self):
        """Faculty can delete their own activities before submitting an appraisal."""
        self.client.force_authenticate(self.faculty)
        res = self.client.delete(f"/api/activities/{self.activity.id}/")
        self.assertEqual(res.status_code, 204)
        self.assertFalse(Activity.objects.filter(pk=self.activity.id).exists())

    def test_activity_edits_after_submission(self):
        """Faculty cannot edit activities after submitting an appraisal."""
        AppraisalSubmission.objects.create(
            faculty=self.faculty,
            period=self.period,
            policy=self.policy,
            total_score=5,
            status=AppraisalSubmission.Status.SUBMITTED,
        )
        self.client.force_authenticate(self.faculty)
        res = self.client.patch(
            f"/api/activities/{self.activity.id}/",
            {"title": "Attempted Edit After Submission"},
            format="json",
        )
        self.assertEqual(res.status_code, 409)
        self.activity.refresh_from_db()
        self.assertEqual(self.activity.title, "Pre-submission paper")

    def test_activity_deletion_after_submission(self):
        """Faculty cannot delete activities after submitting an appraisal."""
        AppraisalSubmission.objects.create(
            faculty=self.faculty,
            period=self.period,
            policy=self.policy,
            total_score=5,
            status=AppraisalSubmission.Status.SUBMITTED,
        )
        self.client.force_authenticate(self.faculty)
        res = self.client.delete(f"/api/activities/{self.activity.id}/")
        self.assertEqual(res.status_code, 409)
        self.assertTrue(Activity.objects.filter(pk=self.activity.id).exists())

    def test_unauthorized_attempts_to_bypass_locking(self):
        """Attempts to bypass locking via date change, resubmission, other faculty, or model calls are blocked."""
        submission = AppraisalSubmission.objects.create(
            faculty=self.faculty,
            period=self.period,
            policy=self.policy,
            total_score=5,
            status=AppraisalSubmission.Status.SUBMITTED,
        )
        # 1. Other faculty cannot edit or delete the activity (403)
        other_faculty = User.objects.create_user(
            username="other_faculty_lock",
            password="SecurePassword123!",
            role=User.Role.FACULTY,
            department="Computer Science",
        )
        self.client.force_authenticate(other_faculty)
        res = self.client.patch(
            f"/api/activities/{self.activity.id}/",
            {"title": "Hacked by other"},
            format="json",
        )
        self.assertIn(res.status_code, [403, 404])

        # 2. Moving an unlocked activity into a locked period is rejected (409)
        unlocked_activity = Activity.objects.create(
            faculty=self.faculty,
            category=Activity.Category.TEACHING,
            title="Future activity",
            activity_date=date(2028, 1, 1),
        )
        self.client.force_authenticate(self.faculty)
        res = self.client.patch(
            f"/api/activities/{unlocked_activity.id}/",
            {"activity_date": "2026-06-15"},
            format="json",
        )
        self.assertEqual(res.status_code, 409)

        # 3. Direct model-level save/delete by faculty is blocked with ValidationError
        with self.assertRaises(ValidationError):
            self.activity.title = "Direct bypass attempt"
            self.activity.save()

        with self.assertRaises(ValidationError):
            self.activity.delete()

        # 4. Attempting to modify submitted appraisal via resubmission is blocked (409)
        res = self.client.post(
            "/api/submissions/submit/",
            {"faculty_statement": "Altered statement"},
            format="json",
        )
        self.assertEqual(res.status_code, 409)

        # 5. Activity helpers correctly identify appraisal period and submission
        self.assertEqual(self.activity.get_appraisal_period(), self.period)
        self.assertEqual(self.activity.get_submission(), submission)
        self.assertTrue(self.activity.is_locked())



class EvidenceSecurityTests(APITestCase):
    def setUp(self):
        self.cs_faculty = User.objects.create_user(
            username="cs_faculty",
            password="SecurePassword123!",
            role=User.Role.FACULTY,
            department="Computer Science",
        )
        self.math_faculty = User.objects.create_user(
            username="math_faculty",
            password="SecurePassword123!",
            role=User.Role.FACULTY,
            department="Mathematics",
        )
        self.cs_hod = User.objects.create_user(
            username="cs_hod",
            password="SecurePassword123!",
            role=User.Role.HOD,
            department="Computer Science",
        )
        self.math_hod = User.objects.create_user(
            username="math_hod",
            password="SecurePassword123!",
            role=User.Role.HOD,
            department="Mathematics",
        )
        self.admin = User.objects.create_user(
            username="evidence_admin",
            password="SecurePassword123!",
            role=User.Role.ADMIN,
        )
        self.activity = Activity.objects.create(
            faculty=self.cs_faculty,
            category=Activity.Category.PUBLICATION,
            title="CS Research Paper",
            activity_date=date(2026, 5, 10),
        )

    def _create_image_bytes(self, format="PNG"):
        buf = io.BytesIO()
        Image.new("RGB", (20, 20), color="blue").save(buf, format=format)
        return buf.getvalue()

    def test_valid_pdf_upload(self):
        self.client.force_authenticate(self.cs_faculty)
        pdf_file = SimpleUploadedFile("cert.pdf", b"%PDF-1.4 sample pdf content\n%%EOF", content_type="application/pdf")
        res = self.client.post(
            f"/api/activities/{self.activity.id}/evidence/",
            {"file": pdf_file},
            format="multipart",
        )
        self.assertEqual(res.status_code, 201)
        evidence = EvidenceDocument.objects.get(pk=res.data["id"])
        self.assertEqual(evidence.original_name, "cert.pdf")
        self.assertTrue(evidence.file.name.endswith(".pdf"))
        self.assertNotIn("cert.pdf", evidence.file.name)

    def test_valid_image_upload(self):
        self.client.force_authenticate(self.cs_faculty)
        png_bytes = self._create_image_bytes("PNG")
        img_file = SimpleUploadedFile("photo.png", png_bytes, content_type="image/png")
        res = self.client.post(
            f"/api/activities/{self.activity.id}/evidence/",
            {"file": img_file},
            format="multipart",
        )
        self.assertEqual(res.status_code, 201)
        evidence = EvidenceDocument.objects.get(pk=res.data["id"])
        self.assertEqual(evidence.original_name, "photo.png")
        self.assertTrue(evidence.file.name.endswith(".png"))

        jpg_bytes = self._create_image_bytes("JPEG")
        jpg_file = SimpleUploadedFile("diagram.jpg", jpg_bytes, content_type="image/jpeg")
        res_jpg = self.client.post(
            f"/api/activities/{self.activity.id}/evidence/",
            {"file": jpg_file},
            format="multipart",
        )
        self.assertEqual(res_jpg.status_code, 201)

    def test_invalid_file_extension(self):
        self.client.force_authenticate(self.cs_faculty)
        bad_file = SimpleUploadedFile("script.sh", b"#!/bin/bash\necho hello", content_type="text/x-shellscript")
        res = self.client.post(
            f"/api/activities/{self.activity.id}/evidence/",
            {"file": bad_file},
            format="multipart",
        )
        self.assertEqual(res.status_code, 400)
        self.assertIn("detail", res.data)

        bad_exe = SimpleUploadedFile("program.exe", b"%PDF-1.4 fake", content_type="application/octet-stream")
        res_exe = self.client.post(
            f"/api/activities/{self.activity.id}/evidence/",
            {"file": bad_exe},
            format="multipart",
        )
        self.assertEqual(res_exe.status_code, 400)

    def test_invalid_file_contents(self):
        self.client.force_authenticate(self.cs_faculty)
        fake_pdf = SimpleUploadedFile("broken.pdf", b"NOT A VALID PDF CONTENT", content_type="application/pdf")
        res = self.client.post(
            f"/api/activities/{self.activity.id}/evidence/",
            {"file": fake_pdf},
            format="multipart",
        )
        self.assertEqual(res.status_code, 400)

        corrupted_png = SimpleUploadedFile("broken.png", b"CORRUPTED BYTES", content_type="image/png")
        res_png = self.client.post(
            f"/api/activities/{self.activity.id}/evidence/",
            {"file": corrupted_png},
            format="multipart",
        )
        self.assertEqual(res_png.status_code, 400)

        png_bytes = self._create_image_bytes("PNG")
        mismatched_file = SimpleUploadedFile("mismatch.jpg", png_bytes, content_type="image/jpeg")
        res_mismatch = self.client.post(
            f"/api/activities/{self.activity.id}/evidence/",
            {"file": mismatched_file},
            format="multipart",
        )
        self.assertEqual(res_mismatch.status_code, 400)

    def test_file_larger_than_10_mb(self):
        self.client.force_authenticate(self.cs_faculty)
        oversized = SimpleUploadedFile(
            "large.pdf",
            b"%PDF-1.4 " + b"0" * (10 * 1024 * 1024 + 10),
            content_type="application/pdf",
        )
        res = self.client.post(
            f"/api/activities/{self.activity.id}/evidence/",
            {"file": oversized},
            format="multipart",
        )
        self.assertEqual(res.status_code, 400)
        self.assertIn("10 MB or smaller", res.data.get("detail", ""))

    def test_faculty_accessing_another_faculty_file(self):
        pdf_file = SimpleUploadedFile("paper.pdf", b"%PDF-1.4 content", content_type="application/pdf")
        evidence = EvidenceDocument.objects.create(
            activity=self.activity,
            file=pdf_file,
            original_name="paper.pdf",
        )
        self.client.force_authenticate(self.math_faculty)
        res = self.client.get(f"/api/evidence/{evidence.id}/download/")
        self.assertEqual(res.status_code, 403)

    def test_hod_accessing_same_department_evidence(self):
        pdf_file = SimpleUploadedFile("cs_paper.pdf", b"%PDF-1.4 content", content_type="application/pdf")
        evidence = EvidenceDocument.objects.create(
            activity=self.activity,
            file=pdf_file,
            original_name="cs_paper.pdf",
        )
        self.client.force_authenticate(self.cs_hod)
        res = self.client.get(f"/api/evidence/{evidence.id}/download/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(b"".join(res.streaming_content), b"%PDF-1.4 content")

    def test_hod_accessing_another_department_evidence(self):
        pdf_file = SimpleUploadedFile("cs_paper.pdf", b"%PDF-1.4 content", content_type="application/pdf")
        evidence = EvidenceDocument.objects.create(
            activity=self.activity,
            file=pdf_file,
            original_name="cs_paper.pdf",
        )
        self.client.force_authenticate(self.math_hod)
        res = self.client.get(f"/api/evidence/{evidence.id}/download/")
        self.assertEqual(res.status_code, 403)

    def test_administrator_accessing_evidence(self):
        pdf_file = SimpleUploadedFile("cross_dept.pdf", b"%PDF-1.4 cross dept content", content_type="application/pdf")
        evidence = EvidenceDocument.objects.create(
            activity=self.activity,
            file=pdf_file,
            original_name="cross_dept.pdf",
        )
        self.client.force_authenticate(self.admin)
        res = self.client.get(f"/api/evidence/{evidence.id}/download/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(b"".join(res.streaming_content), b"%PDF-1.4 cross dept content")

    def test_unauthenticated_download_attempt(self):
        pdf_file = SimpleUploadedFile("open.pdf", b"%PDF-1.4 public content", content_type="application/pdf")
        evidence = EvidenceDocument.objects.create(
            activity=self.activity,
            file=pdf_file,
            original_name="open.pdf",
        )
        self.client.logout()
        res = self.client.get(f"/api/evidence/{evidence.id}/download/")
        self.assertEqual(res.status_code, 401)
        preview_res = self.client.get(f"/api/evidence/{evidence.id}/preview/")
        self.assertEqual(preview_res.status_code, 401)

    def test_multiple_evidence_upload_metadata_and_no_public_media_exposure(self):
        self.client.force_authenticate(self.cs_faculty)
        pdf_file = SimpleUploadedFile("certificate.pdf", b"%PDF-1.4 cert\n%%EOF", content_type="application/pdf")
        png_file = SimpleUploadedFile("award_photo.png", self._create_image_bytes("PNG"), content_type="image/png")

        res = self.client.post(
            f"/api/activities/{self.activity.id}/evidence/",
            {"files": [pdf_file, png_file]},
            format="multipart",
        )
        self.assertEqual(res.status_code, 201)
        self.assertEqual(res.data["count"], 2)

        act_res = self.client.get(f"/api/activities/{self.activity.id}/")
        self.assertEqual(act_res.status_code, 200)
        evidence_list = act_res.data["evidence"]
        self.assertEqual(len(evidence_list), 2)

        by_name = {item["original_name"]: item for item in evidence_list}
        self.assertEqual(by_name["certificate.pdf"]["file_type"], "PDF")
        self.assertEqual(by_name["certificate.pdf"]["content_type"], "application/pdf")
        self.assertTrue(by_name["certificate.pdf"]["previewable"])
        self.assertEqual(by_name["award_photo.png"]["file_type"], "PNG")
        self.assertTrue(by_name["award_photo.png"]["previewable"])

        for item in evidence_list:
            self.assertIn(f"/api/evidence/{item['id']}/download/", item["file"])
            self.assertIn(f"/api/evidence/{item['id']}/preview/", item["preview_url"])
            self.assertNotIn("/media/", item["file"])
            self.assertNotIn("/media/", item["preview_url"])

    def test_declared_content_type_and_empty_file_validation(self):
        self.client.force_authenticate(self.cs_faculty)

        wrong_mime = SimpleUploadedFile("valid.pdf", b"%PDF-1.4 content", content_type="text/html")
        res_mime = self.client.post(
            f"/api/activities/{self.activity.id}/evidence/",
            {"file": wrong_mime},
            format="multipart",
        )
        self.assertEqual(res_mime.status_code, 400)
        self.assertIn("content type", res_mime.data["detail"].lower())

        empty_pdf = SimpleUploadedFile("empty.pdf", b"", content_type="application/pdf")
        res_empty = self.client.post(
            f"/api/activities/{self.activity.id}/evidence/",
            {"file": empty_pdf},
            format="multipart",
        )
        self.assertEqual(res_empty.status_code, 400)
        self.assertIn("empty", res_empty.data["detail"].lower())

        # Unauthorized users (other faculty and HOD) cannot upload onto cs_faculty's activity
        for actor in (self.math_faculty, self.cs_hod):
            self.client.force_authenticate(actor)
            denied = self.client.post(
                f"/api/activities/{self.activity.id}/evidence/",
                {"file": SimpleUploadedFile("x.pdf", b"%PDF-1.4 ok", content_type="application/pdf")},
                format="multipart",
            )
            self.assertEqual(denied.status_code, 403)

    def test_preview_permissions_and_unlocked_evidence_deletion(self):
        pdf_file = SimpleUploadedFile("preview_doc.pdf", b"%PDF-1.4 preview content", content_type="application/pdf")
        evidence = EvidenceDocument.objects.create(
            activity=self.activity,
            file=pdf_file,
            original_name="preview_doc.pdf",
        )

        # Owner, same-department HOD, and Admin can preview inline with nosniff & private cache headers
        for allowed_user in (self.cs_faculty, self.cs_hod, self.admin):
            self.client.force_authenticate(allowed_user)
            prev = self.client.get(f"/api/evidence/{evidence.id}/preview/")
            self.assertEqual(prev.status_code, 200)
            self.assertIn("inline", prev["Content-Disposition"])
            self.assertEqual(prev["X-Content-Type-Options"], "nosniff")
            self.assertEqual(prev["Cache-Control"], "private, no-store")
            list(prev.streaming_content)

        # Other faculty and other-department HOD are denied preview
        for denied_user in (self.math_faculty, self.math_hod):
            self.client.force_authenticate(denied_user)
            prev = self.client.get(f"/api/evidence/{evidence.id}/preview/")
            self.assertEqual(prev.status_code, 403)

        # Other faculty and HOD cannot delete evidence
        for denied_actor in (self.math_faculty, self.cs_hod):
            self.client.force_authenticate(denied_actor)
            del_denied = self.client.delete(f"/api/evidence/{evidence.id}/")
            self.assertEqual(del_denied.status_code, 403)

        # Locked submission blocks faculty from deleting evidence (409)
        period = AppraisalPeriod.objects.create(
            name="2026 Evidence Lock",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 12, 31),
            is_active=True,
        )
        submission = AppraisalSubmission.objects.create(
            faculty=self.cs_faculty,
            period=period,
            status=AppraisalSubmission.Status.SUBMITTED,
            total_score=0,
        )
        self.client.force_authenticate(self.cs_faculty)
        locked_del = self.client.delete(f"/api/evidence/{evidence.id}/")
        self.assertEqual(locked_del.status_code, 409)

        # When unlocked (REVISION), owning faculty can delete evidence
        submission.status = AppraisalSubmission.Status.REVISION
        submission.save()
        unlocked_del = self.client.delete(f"/api/evidence/{evidence.id}/")
        self.assertEqual(unlocked_del.status_code, 204)
        self.assertFalse(EvidenceDocument.objects.filter(pk=evidence.id).exists())


class DepartmentSecurityTests(APITestCase):
    def setUp(self):
        self.faculty = User.objects.create_user(
            username="faculty_dept_sec",
            email="faculty_dept_sec@example.edu",
            password="SecurePassword123!",
            role=User.Role.FACULTY,
            department="Computer Science",
            employee_code="DEP001",
            first_name="Jane",
            phone="1112223333",
            email_verified=True,
        )
        self.hod = User.objects.create_user(
            username="hod_dept_sec",
            email="hod_dept_sec@example.edu",
            password="SecurePassword123!",
            role=User.Role.HOD,
            department="Computer Science",
            employee_code="HODDEP001",
            email_verified=True,
        )
        self.admin = User.objects.create_user(
            username="admin_dept_sec",
            email="admin_dept_sec@example.edu",
            password="SecurePassword123!",
            role=User.Role.ADMIN,
            department="Administration",
            employee_code="ADMDEP001",
            email_verified=True,
        )

    def test_faculty_attempting_to_change_their_department_via_profile(self):
        """Faculty cannot change their department via PATCH /api/auth/me/."""
        self.client.force_authenticate(self.faculty)
        res = self.client.patch(
            "/api/auth/me/",
            {"department": "Mechanical Engineering"},
            format="json",
        )
        self.assertEqual(res.status_code, 200)
        self.faculty.refresh_from_db()
        self.assertEqual(self.faculty.department, "Computer Science")

    def test_faculty_updating_permitted_profile_fields(self):
        """Faculty can update permitted fields (first_name, phone) while department remains unchanged."""
        self.client.force_authenticate(self.faculty)
        res = self.client.patch(
            "/api/auth/me/",
            {
                "first_name": "Janet",
                "phone": "9998887776",
                "department": "Civil Engineering",
            },
            format="json",
        )
        self.assertEqual(res.status_code, 200)
        self.faculty.refresh_from_db()
        self.assertEqual(self.faculty.first_name, "Janet")
        self.assertEqual(self.faculty.phone, "9998887776")
        self.assertEqual(self.faculty.department, "Computer Science")

    def test_authorized_administrator_changing_a_department(self):
        """Authorized administrator can update a faculty member's department via /api/users/{id}/."""
        self.client.force_authenticate(self.admin)
        res = self.client.patch(
            f"/api/users/{self.faculty.id}/",
            {"department": "Electrical Engineering"},
            format="json",
        )
        self.assertEqual(res.status_code, 200)
        self.faculty.refresh_from_db()
        self.assertEqual(self.faculty.department, "Electrical Engineering")

    def test_unauthorized_faculty_attempting_department_change_via_admin_api(self):
        """Faculty user attempting department change via /api/users/{id}/ receives 403."""
        self.client.force_authenticate(self.faculty)
        res = self.client.patch(
            f"/api/users/{self.faculty.id}/",
            {"department": "Electrical Engineering"},
            format="json",
        )
        self.assertEqual(res.status_code, 403)
        self.faculty.refresh_from_db()
        self.assertEqual(self.faculty.department, "Computer Science")

    def test_unauthorized_hod_attempting_department_change_via_admin_api(self):
        """HOD user attempting department change via /api/users/{id}/ receives 403."""
        self.client.force_authenticate(self.hod)
        res = self.client.patch(
            f"/api/users/{self.faculty.id}/",
            {"department": "Electrical Engineering"},
            format="json",
        )
        self.assertEqual(res.status_code, 403)
        self.faculty.refresh_from_db()
        self.assertEqual(self.faculty.department, "Computer Science")

    def test_unauthenticated_user_attempting_department_change(self):
        """Unauthenticated user attempting department change receives 401."""
        res = self.client.patch(
            f"/api/users/{self.faculty.id}/",
            {"department": "Electrical Engineering"},
            format="json",
        )
        self.assertEqual(res.status_code, 401)
        self.faculty.refresh_from_db()
        self.assertEqual(self.faculty.department, "Computer Science")


class AppraisalRevisionWorkflowTests(APITestCase):
    """
    Tests for the controlled appraisal revision and resubmission workflow:
    - Draft -> Submitted -> Revision Requested -> Edited -> Resubmitted -> Reviewed
    - Mandatory reviewer comments for revision
    - Preservation of previous review comments and decisions
    - Permission checks on revision requests and editing locked records
    - Prevention of faculty manually altering submission status
    """

    def setUp(self):
        self.period = AppraisalPeriod.objects.create(
            name="2026-2027",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 12, 31),
            is_active=True,
        )
        self.dept_cs = "Computer Science"
        self.dept_ee = "Electrical Engineering"

        self.faculty = User.objects.create_user(
            username="faculty_rev",
            email="faculty_rev@example.com",
            password="StrongPassword123!",
            role=User.Role.FACULTY,
            department=self.dept_cs,
            employee_code="EMP-REV-01",
        )
        self.hod_cs = User.objects.create_user(
            username="hod_rev_cs",
            email="hod_rev_cs@example.com",
            password="StrongPassword123!",
            role=User.Role.HOD,
            department=self.dept_cs,
            employee_code="EMP-HOD-01",
        )
        self.hod_other = User.objects.create_user(
            username="hod_rev_other",
            email="hod_rev_other@example.com",
            password="StrongPassword123!",
            role=User.Role.HOD,
            department=self.dept_ee,
            employee_code="EMP-HOD-02",
        )
        self.admin = User.objects.create_user(
            username="admin_rev",
            email="admin_rev@example.com",
            password="StrongPassword123!",
            role=User.Role.ADMIN,
            department=self.dept_cs,
            employee_code="EMP-ADM-01",
        )

        all_rules = {category: {"points_per_item": 10} for category, _ in Activity.Category.choices}
        self.policy = AppraisalPolicy.objects.create(
            period=self.period,
            version=1,
            rules=all_rules,
            status=AppraisalPolicy.Status.APPROVED,
            approved_by=self.admin,
            approved_at=timezone.now(),
        )

        self.activity = Activity.objects.create(
            faculty=self.faculty,
            category=Activity.Category.PUBLICATION,
            title="Initial Research Paper",
            activity_date=date(2026, 6, 1),
        )

    def test_full_appraisal_revision_and_resubmission_lifecycle(self):
        """
        Lifecycle: Draft -> Submitted -> Revision Requested -> Edited -> Resubmitted -> Reviewed
        """
        # 1. Draft phase: faculty can edit
        self.client.force_authenticate(self.faculty)
        res = self.client.patch(
            f"/api/activities/{self.activity.id}/",
            {"title": "Draft Research Paper"},
            format="json",
        )
        self.assertEqual(res.status_code, 200)

        # 2. Submitted phase: activities become locked
        res = self.client.post("/api/submissions/submit/", {"faculty_statement": "My initial submission"}, format="json")
        self.assertEqual(res.status_code, 201)
        sub_id = res.data["id"]

        # Attempt to edit while submitted -> 409
        res = self.client.patch(
            f"/api/activities/{self.activity.id}/",
            {"title": "Attempted Edit While Submitted"},
            format="json",
        )
        self.assertEqual(res.status_code, 409)

        # 3. Revision Requested: HOD requests revision with comment
        self.client.force_authenticate(self.hod_cs)
        rev_res = self.client.post(
            f"/api/submissions/{sub_id}/review/",
            {"decision": "REVISION", "comments": "Please update your publication details and attach certificate."},
            format="json",
        )
        self.assertEqual(rev_res.status_code, 200)
        self.assertEqual(rev_res.data["status"], "REVISION")

        # 4. Edited phase: faculty can edit during revision
        self.client.force_authenticate(self.faculty)
        res = self.client.patch(
            f"/api/activities/{self.activity.id}/",
            {"title": "Revised Research Paper With Full Journal Citation"},
            format="json",
        )
        self.assertEqual(res.status_code, 200)
        self.activity.refresh_from_db()
        self.assertEqual(self.activity.title, "Revised Research Paper With Full Journal Citation")

        # 5. Resubmitted phase: faculty resubmits, appraisal and activities re-lock
        res = self.client.post(
            "/api/submissions/submit/",
            {"faculty_statement": "Updated publications as requested by HOD."},
            format="json",
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["status"], "SUBMITTED")

        # Confirm activity is re-locked
        res = self.client.patch(
            f"/api/activities/{self.activity.id}/",
            {"title": "Edit After Resubmission"},
            format="json",
        )
        self.assertEqual(res.status_code, 409)

        # 6. Reviewed phase: HOD approves final submission
        self.client.force_authenticate(self.hod_cs)
        final_res = self.client.post(
            f"/api/submissions/{sub_id}/review/",
            {"decision": "APPROVED", "comments": "Revisions accepted. Well done."},
            format="json",
        )
        self.assertEqual(final_res.status_code, 200)
        self.assertEqual(final_res.data["status"], "APPROVED")

        # Preserves both review decisions/comments
        reviews = final_res.data["reviews"]
        self.assertEqual(len(reviews), 2)
        decisions = [r["decision"] for r in reviews]
        self.assertIn("REVISION", decisions)
        self.assertIn("APPROVED", decisions)

    def test_revision_requires_mandatory_comments(self):
        """HOD requesting revision without comments gets 400 validation error."""
        self.client.force_authenticate(self.faculty)
        res = self.client.post("/api/submissions/submit/", {}, format="json")
        sub_id = res.data["id"]

        self.client.force_authenticate(self.hod_cs)
        # Empty comments
        res = self.client.post(
            f"/api/submissions/{sub_id}/review/",
            {"decision": "REVISION", "comments": ""},
            format="json",
        )
        self.assertEqual(res.status_code, 400)
        self.assertIn("mandatory", res.data["detail"].lower())

        # Whitespace-only comments
        res = self.client.post(
            f"/api/submissions/{sub_id}/review/",
            {"decision": "REVISION", "comments": "   "},
            format="json",
        )
        self.assertEqual(res.status_code, 400)

        # Valid non-empty comments succeeds
        res = self.client.post(
            f"/api/submissions/{sub_id}/review/",
            {"decision": "REVISION", "comments": "Specific changes needed"},
            format="json",
        )
        self.assertEqual(res.status_code, 200)

    def test_unauthorized_users_cannot_request_revision(self):
        """Faculty or HOD from another department cannot request revision."""
        self.client.force_authenticate(self.faculty)
        res = self.client.post("/api/submissions/submit/", {}, format="json")
        sub_id = res.data["id"]

        # Faculty cannot review their own submission
        res = self.client.post(
            f"/api/submissions/{sub_id}/review/",
            {"decision": "REVISION", "comments": "Faculty trying to review"},
            format="json",
        )
        self.assertEqual(res.status_code, 403)

        # HOD from another department cannot review (filtered out of queryset or 403)
        self.client.force_authenticate(self.hod_other)
        res = self.client.post(
            f"/api/submissions/{sub_id}/review/",
            {"decision": "REVISION", "comments": "HOD other department"},
            format="json",
        )
        self.assertIn(res.status_code, [403, 404])

    def test_faculty_cannot_manually_change_submission_status(self):
        """Faculty cannot patch or post status directly to bypass review."""
        self.client.force_authenticate(self.faculty)
        res = self.client.post("/api/submissions/submit/", {}, format="json")
        sub_id = res.data["id"]

        # Attempt to patch status
        res = self.client.patch(
            f"/api/submissions/{sub_id}/",
            {"status": "REVISION"},
            format="json",
        )
        # SubmissionViewSet is ReadOnlyModelViewSet so patch is 405 Method Not Allowed
        self.assertEqual(res.status_code, 405)

        # Attempt to call review action
        res = self.client.post(
            f"/api/submissions/{sub_id}/review/",
            {"decision": "REVISION", "comments": "Hacking status"},
            format="json",
        )
        self.assertEqual(res.status_code, 403)

    def test_activities_in_other_periods_remain_isolated_during_revision(self):
        """Revision only unlocks activities within the submitted period."""
        # Create an earlier period with an approved submission
        earlier_period = AppraisalPeriod.objects.create(
            name="2025-2026",
            start_date=date(2025, 1, 1),
            end_date=date(2025, 12, 31),
            is_active=False,
        )
        AppraisalSubmission.objects.create(
            faculty=self.faculty,
            period=earlier_period,
            status=AppraisalSubmission.Status.APPROVED,
            total_score=10,
        )
        earlier_activity = Activity.objects.create(
            faculty=self.faculty,
            category=Activity.Category.PUBLICATION,
            title="Earlier Year Publication",
            activity_date=date(2025, 6, 1),
        )

        # Submit active period and request revision
        self.client.force_authenticate(self.faculty)
        res = self.client.post("/api/submissions/submit/", {}, format="json")
        sub_id = res.data["id"]

        self.client.force_authenticate(self.hod_cs)
        self.client.post(
            f"/api/submissions/{sub_id}/review/",
            {"decision": "REVISION", "comments": "Revise active period."},
            format="json",
        )

        # Faculty can edit current period activity
        self.client.force_authenticate(self.faculty)
        res = self.client.patch(
            f"/api/activities/{self.activity.id}/",
            {"title": "Edited Active Activity"},
            format="json",
        )
        self.assertEqual(res.status_code, 200)

        # Faculty CANNOT edit earlier period activity (it is locked by its own approved submission)
        res = self.client.patch(
            f"/api/activities/{earlier_activity.id}/",
            {"title": "Attempted Edit on Earlier Activity"},
            format="json",
        )
        self.assertEqual(res.status_code, 409)

    def test_faculty_review_history_permissions_ordering_and_immutability(self):
        from .models import Review
        from django.core.exceptions import ValidationError as DjangoValidationError

        other_faculty = User.objects.create_user(
            username="other_faculty_rev",
            email="other_faculty_rev@example.com",
            password="StrongPassword123!",
            role=User.Role.FACULTY,
            department=self.dept_cs,
            employee_code="EMP-REV-02",
        )

        # Unauthenticated access is blocked
        self.assertEqual(self.client.get("/api/submissions/").status_code, 401)

        # 1. Faculty submits v1
        self.client.force_authenticate(self.faculty)
        sub_res = self.client.post(
            "/api/submissions/submit/",
            {"faculty_statement": "Initial v1 submission"},
            format="json",
        )
        self.assertEqual(sub_res.status_code, 201)
        sub_id = sub_res.data["id"]

        # 2. HOD marks UNDER_REVIEW, then requests REVISION #1
        self.client.force_authenticate(self.hod_cs)
        self.client.post(
            f"/api/submissions/{sub_id}/review/",
            {"decision": "UNDER_REVIEW", "comments": "Initial screening started."},
            format="json",
        )
        self.client.post(
            f"/api/submissions/{sub_id}/review/",
            {"decision": "REVISION", "comments": "Please attach FDP attendance certificate."},
            format="json",
        )

        # 3. Faculty resubmits v2 -> HOD requests REVISION #2 -> Faculty resubmits v3 -> Admin APPROVES
        self.client.force_authenticate(self.faculty)
        self.assertEqual(
            self.client.post(
                "/api/submissions/submit/",
                {"faculty_statement": "Uploaded FDP certificate (v2)"},
                format="json",
            ).status_code,
            200,
        )
        self.client.force_authenticate(self.hod_cs)
        self.client.post(
            f"/api/submissions/{sub_id}/review/",
            {"decision": "REVISION", "comments": "Also clarify journal volume number."},
            format="json",
        )
        self.client.force_authenticate(self.faculty)
        self.assertEqual(
            self.client.post(
                "/api/submissions/submit/",
                {"faculty_statement": "Added journal volume number (v3)"},
                format="json",
            ).status_code,
            200,
        )
        self.client.force_authenticate(self.admin)
        final_res = self.client.post(
            f"/api/submissions/{sub_id}/review/",
            {"decision": "APPROVED", "comments": "All revisions verified and approved."},
            format="json",
        )
        self.assertEqual(final_res.status_code, 200)

        # 4. Owning faculty retrieves full review history & snapshots in deterministic order
        self.client.force_authenticate(self.faculty)
        detail_res = self.client.get(f"/api/submissions/{sub_id}/")
        self.assertEqual(detail_res.status_code, 200)
        self.assertEqual(detail_res.data["status"], "APPROVED")
        reviews = detail_res.data["reviews"]
        self.assertEqual(
            [r["decision"] for r in reviews],
            ["APPROVED", "REVISION", "REVISION", "UNDER_REVIEW"],
        )
        self.assertEqual(reviews[0]["reviewer_name"], "admin_rev")
        self.assertEqual(reviews[0]["decision_label"], "Approved")
        self.assertEqual(reviews[0]["comments"], "All revisions verified and approved.")
        self.assertTrue(all(r.get("created_at") for r in reviews))
        self.assertEqual(len(detail_res.data["snapshots"]), 3)

        # 5. Another faculty member and out-of-department HOD cannot access this history
        self.client.force_authenticate(other_faculty)
        other_list = self.client.get("/api/submissions/")
        self.assertEqual(other_list.status_code, 200)
        self.assertEqual(other_list.data["results"], [])
        self.assertEqual(self.client.get(f"/api/submissions/{sub_id}/").status_code, 404)

        self.client.force_authenticate(self.hod_other)
        self.assertEqual(self.client.get(f"/api/submissions/{sub_id}/").status_code, 404)

        # 6. Historical Review rows cannot be overwritten or deleted in place
        existing_review = Review.objects.filter(submission_id=sub_id).first()
        existing_review.comments = "Tampered comment"
        with self.assertRaises(DjangoValidationError):
            existing_review.save()
        with self.assertRaises(DjangoValidationError):
            existing_review.delete()


class AppraisalScoreSnapshotTests(APITestCase):
    """
    Tests covering centralized score calculation, verification/rejection rules,
    editable appraisal recalculation, immutable score snapshots, preservation of
    locked submission scores, revision resubmission snapshot history, and API security.
    """

    @classmethod
    def setUpTestData(cls):
        cls.dept = "Computer Science"
        cls.period = AppraisalPeriod.objects.create(
            name="2026-2027-Score",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 12, 31),
            is_active=True,
        )
        cls.faculty = User.objects.create_user(
            username="faculty_score",
            email="faculty_score@example.com",
            password="StrongPassword123!",
            role=User.Role.FACULTY,
            department=cls.dept,
            employee_code="EMP-SCR-01",
        )
        cls.hod = User.objects.create_user(
            username="hod_score",
            email="hod_score@example.com",
            password="StrongPassword123!",
            role=User.Role.HOD,
            department=cls.dept,
            employee_code="EMP-SCR-HOD",
        )
        cls.admin = User.objects.create_user(
            username="admin_score",
            email="admin_score@example.com",
            password="StrongPassword123!",
            role=User.Role.ADMIN,
            department=cls.dept,
            employee_code="EMP-SCR-ADM",
        )
        rules = {category: {"points_per_item": 5} for category, _ in Activity.Category.choices}
        rules[Activity.Category.PUBLICATION] = {"points_per_item": 10, "max_points": 25}
        rules[Activity.Category.PROJECT] = {"points_per_item": 15}
        cls.policy = AppraisalPolicy.objects.create(
            period=cls.period,
            version=1,
            rules=rules,
            status=AppraisalPolicy.Status.APPROVED,
            approved_by=cls.admin,
            approved_at=timezone.now(),
        )

    def test_pending_and_rejected_excluded_and_verified_follows_policy_caps(self):
        Activity.objects.create(
            faculty=self.faculty,
            category=Activity.Category.PUBLICATION,
            title="Pending Paper",
            activity_date=date(2026, 2, 1),
            verification_status=Activity.Verification.PENDING,
        )
        Activity.objects.create(
            faculty=self.faculty,
            category=Activity.Category.PROJECT,
            title="Rejected Project",
            activity_date=date(2026, 2, 15),
            verification_status=Activity.Verification.REJECTED,
        )
        for idx in range(3):
            Activity.objects.create(
                faculty=self.faculty,
                category=Activity.Category.PUBLICATION,
                title=f"Verified Paper {idx + 1}",
                activity_date=date(2026, 3, 1 + idx),
                verification_status=Activity.Verification.VERIFIED,
            )

        self.client.force_authenticate(self.faculty)
        res = self.client.get("/api/score/")
        self.assertEqual(res.status_code, 200)
        # 3 verified publications * 10 = 30, capped at max_points=25; pending & rejected = 0
        self.assertEqual(res.data["total_score"], "25")
        pub_row = next(r for r in res.data["breakdown"] if r["category"] == "PUBLICATION")
        proj_row = next(r for r in res.data["breakdown"] if r["category"] == "PROJECT")
        self.assertEqual(pub_row["verified_count"], 3)
        self.assertEqual(pub_row["subtotal"], "25")
        self.assertEqual(proj_row["verified_count"], 0)
        self.assertEqual(proj_row["subtotal"], "0")

    def test_activity_changes_recalculate_editable_appraisal_during_revision(self):
        act1 = Activity.objects.create(
            faculty=self.faculty,
            category=Activity.Category.PUBLICATION,
            title="Verified Pub",
            activity_date=date(2026, 4, 10),
            verification_status=Activity.Verification.VERIFIED,
        )
        act2 = Activity.objects.create(
            faculty=self.faculty,
            category=Activity.Category.PROJECT,
            title="Pending Project",
            activity_date=date(2026, 5, 10),
            verification_status=Activity.Verification.PENDING,
        )

        # Submit (10.00) -> HOD requests revision
        self.client.force_authenticate(self.faculty)
        sub_res = self.client.post("/api/submissions/submit/", {"faculty_statement": "Initial"}, format="json")
        self.assertEqual(sub_res.status_code, 201)
        sub_id = sub_res.data["id"]

        self.client.force_authenticate(self.hod)
        self.client.post(
            f"/api/submissions/{sub_id}/review/",
            {"decision": "REVISION", "comments": "Update activities and get project verified."},
            format="json",
        )

        # 1. HOD verifies act2 while in REVISION -> submission.total_score becomes 10 + 15 = 25.00
        self.client.post(
            f"/api/activities/{act2.id}/verify/",
            {"verification_status": "VERIFIED"},
            format="json",
        )
        submission = AppraisalSubmission.objects.get(pk=sub_id)
        self.assertEqual(str(submission.total_score), "25.00")

        # 2. Faculty changes act1 category from PUBLICATION (10) to SEMINAR (5) -> 5 + 15 = 20.00
        self.client.force_authenticate(self.faculty)
        patch_res = self.client.patch(
            f"/api/activities/{act1.id}/",
            {"category": Activity.Category.SEMINAR},
            format="json",
        )
        self.assertEqual(patch_res.status_code, 200)
        submission.refresh_from_db()
        self.assertEqual(str(submission.total_score), "20.00")

        # 3. HOD rejects act2 -> score drops to 5.00
        self.client.force_authenticate(self.hod)
        self.client.post(
            f"/api/activities/{act2.id}/verify/",
            {"verification_status": "REJECTED"},
            format="json",
        )
        submission.refresh_from_db()
        self.assertEqual(str(submission.total_score), "5.00")

        # 4. Faculty deletes act1 -> score drops to 0.00
        self.client.force_authenticate(self.faculty)
        del_res = self.client.delete(f"/api/activities/{act1.id}/")
        self.assertEqual(del_res.status_code, 204)
        submission.refresh_from_db()
        self.assertEqual(str(submission.total_score), "0.00")

    def test_submitted_score_and_snapshot_preserved_during_locked_review(self):
        act1 = Activity.objects.create(
            faculty=self.faculty,
            category=Activity.Category.PUBLICATION,
            title="Verified Pub 1",
            activity_date=date(2026, 6, 1),
            verification_status=Activity.Verification.VERIFIED,
        )
        act2 = Activity.objects.create(
            faculty=self.faculty,
            category=Activity.Category.PROJECT,
            title="Pending Project 2",
            activity_date=date(2026, 6, 10),
            verification_status=Activity.Verification.PENDING,
        )

        self.client.force_authenticate(self.faculty)
        sub_res = self.client.post("/api/submissions/submit/", {"faculty_statement": "Locked snapshot test"}, format="json")
        self.assertEqual(sub_res.status_code, 201)
        sub_id = sub_res.data["id"]
        self.assertEqual(sub_res.data["total_score"], "10.00")
        self.assertEqual(sub_res.data["score_snapshot"]["total_score"], "10")
        self.assertEqual(sub_res.data["score_snapshot"]["verified_activity_ids"], [act1.id])
        self.assertEqual(len(sub_res.data["snapshots"]), 1)

        # While SUBMITTED (locked), HOD verifies act2 and rejects act1, and moves to UNDER_REVIEW then APPROVED
        self.client.force_authenticate(self.hod)
        self.client.post(f"/api/activities/{act2.id}/verify/", {"verification_status": "VERIFIED"}, format="json")
        self.client.post(f"/api/activities/{act1.id}/verify/", {"verification_status": "REJECTED"}, format="json")

        under_review = self.client.post(
            f"/api/submissions/{sub_id}/review/",
            {"decision": "UNDER_REVIEW", "comments": "Checking records"},
            format="json",
        )
        self.assertEqual(under_review.status_code, 200)
        self.assertEqual(under_review.data["total_score"], "10.00")

        approved = self.client.post(
            f"/api/submissions/{sub_id}/review/",
            {"decision": "APPROVED", "comments": "Approved as submitted"},
            format="json",
        )
        self.assertEqual(approved.status_code, 200)
        self.assertEqual(approved.data["total_score"], "10.00")
        self.assertEqual(approved.data["score_snapshot"]["total_score"], "10")
        self.assertEqual(approved.data["score_snapshot"]["verified_activity_ids"], [act1.id])

        # Model-level immutability check on locked submission and snapshot
        submission = AppraisalSubmission.objects.get(pk=sub_id)
        submission.total_score = 999
        with self.assertRaises(ValidationError):
            submission.save()

        snap = AppraisalSubmissionSnapshot.objects.get(submission=submission, version_number=1)
        snap.total_score = 999
        with self.assertRaises(ValidationError):
            snap.save()
        with self.assertRaises(ValidationError):
            snap.delete()

    def test_revision_and_resubmission_generates_new_snapshot_preserving_history(self):
        act1 = Activity.objects.create(
            faculty=self.faculty,
            category=Activity.Category.PUBLICATION,
            title="Initial Verified Paper",
            activity_date=date(2026, 3, 15),
            verification_status=Activity.Verification.VERIFIED,
        )

        # Submit v1 (score = 10.00)
        self.client.force_authenticate(self.faculty)
        res1 = self.client.post("/api/submissions/submit/", {"faculty_statement": "Version 1 statement"}, format="json")
        self.assertEqual(res1.status_code, 201)
        sub_id = res1.data["id"]
        self.assertEqual(res1.data["total_score"], "10.00")
        self.assertEqual(res1.data["score_snapshot"]["version_number"], 1)

        # HOD requests revision
        self.client.force_authenticate(self.hod)
        rev = self.client.post(
            f"/api/submissions/{sub_id}/review/",
            {"decision": "REVISION", "comments": "Add your funded project and resubmit."},
            format="json",
        )
        self.assertEqual(rev.status_code, 200)
        # Snapshot v1 is still preserved during revision
        self.assertEqual(rev.data["score_snapshot"]["version_number"], 1)
        self.assertEqual(rev.data["score_snapshot"]["total_score"], "10")

        # Faculty adds project during revision, HOD verifies it (+15 -> 25.00)
        self.client.force_authenticate(self.faculty)
        new_act = self.client.post(
            "/api/activities/",
            {
                "category": "PROJECT",
                "title": "DST Funded Project",
                "activity_date": "2026-08-10",
            },
            format="json",
        )
        self.assertEqual(new_act.status_code, 201)
        act2_id = new_act.data["id"]

        self.client.force_authenticate(self.hod)
        self.client.post(
            f"/api/activities/{act2_id}/verify/",
            {"verification_status": "VERIFIED"},
            format="json",
        )

        # Faculty resubmits -> generates Snapshot v2 (25.00) and preserves Snapshot v1 + review history
        self.client.force_authenticate(self.faculty)
        res2 = self.client.post(
            "/api/submissions/submit/",
            {"faculty_statement": "Version 2 revised statement"},
            format="json",
        )
        self.assertEqual(res2.status_code, 200)
        self.assertEqual(res2.data["status"], "SUBMITTED")
        self.assertEqual(res2.data["total_score"], "25.00")
        self.assertEqual(res2.data["score_snapshot"]["version_number"], 2)
        self.assertEqual(res2.data["score_snapshot"]["total_score"], "25")
        self.assertEqual(sorted(res2.data["score_snapshot"]["verified_activity_ids"]), sorted([act1.id, act2_id]))

        snapshots = res2.data["snapshots"]
        self.assertEqual(len(snapshots), 2)
        v2_snap = next(s for s in snapshots if s["version_number"] == 2)
        v1_snap = next(s for s in snapshots if s["version_number"] == 1)
        self.assertEqual(v1_snap["total_score"], "10.00")
        self.assertEqual(v1_snap["faculty_statement"], "Version 1 statement")
        self.assertEqual(v2_snap["total_score"], "25.00")
        self.assertEqual(v2_snap["faculty_statement"], "Version 2 revised statement")
        self.assertEqual(len(res2.data["reviews"]), 1)
        self.assertEqual(res2.data["reviews"][0]["decision"], "REVISION")

    def test_unauthorized_score_modification_prevented(self):
        # 1. Faculty cannot self-verify an activity on create or update
        self.client.force_authenticate(self.faculty)
        act_res = self.client.post(
            "/api/activities/",
            {
                "category": "PUBLICATION",
                "title": "Unverified Paper",
                "activity_date": "2026-05-01",
                "verification_status": "VERIFIED",
            },
            format="json",
        )
        self.assertEqual(act_res.status_code, 201)
        self.assertEqual(act_res.data["verification_status"], "PENDING")
        act_id = act_res.data["id"]

        verify_attempt = self.client.post(
            f"/api/activities/{act_id}/verify/",
            {"verification_status": "VERIFIED"},
            format="json",
        )
        self.assertEqual(verify_attempt.status_code, 403)

        # 2. Faculty cannot spoof total_score or score_snapshot during submit
        sub_res = self.client.post(
            "/api/submissions/submit/",
            {
                "faculty_statement": "Spoof attempt",
                "total_score": "500.00",
                "score_snapshot": {"total_score": "500"},
                "status": "APPROVED",
            },
            format="json",
        )
        self.assertEqual(sub_res.status_code, 201)
        self.assertEqual(sub_res.data["total_score"], "0.00")
        self.assertEqual(sub_res.data["score_snapshot"]["total_score"], "0")
        self.assertEqual(sub_res.data["status"], "SUBMITTED")
        sub_id = sub_res.data["id"]

        # 3. Direct PATCH/PUT on /api/submissions/{id}/ is disallowed for all roles
        for actor in (self.faculty, self.hod, self.admin):
            self.client.force_authenticate(actor)
            patch_res = self.client.patch(
                f"/api/submissions/{sub_id}/",
                {"total_score": "999.00"},
                format="json",
            )
            self.assertEqual(patch_res.status_code, 405)

        # 4. Reviewer cannot spoof total_score via review action
        self.client.force_authenticate(self.hod)
        rev_res = self.client.post(
            f"/api/submissions/{sub_id}/review/",
            {"decision": "APPROVED", "comments": "Looks good", "total_score": "999.00"},
            format="json",
        )
        self.assertEqual(rev_res.status_code, 200)
        self.assertEqual(rev_res.data["total_score"], "0.00")


class SingleActiveAppraisalPeriodTests(APITestCase):
    """
    Tests for single-active-appraisal-period enforcement:
    - Activating a new period safely deactivates the previous period while preserving history
    - Attempting multiple active periods (API/model auto-deactivation + DB UniqueConstraint)
    - Validating start/end dates and preventing overlapping periods
    - Submissions with no active period
    - Submissions with an active period & preventing submissions outside the active period
    """

    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_user(
            username="period_admin",
            email="period_admin@example.com",
            password="StrongPassword123!",
            role=User.Role.ADMIN,
            department="Computer Science",
            employee_code="EMP-PRD-ADM",
        )
        cls.hod = User.objects.create_user(
            username="period_hod",
            email="period_hod@example.com",
            password="StrongPassword123!",
            role=User.Role.HOD,
            department="Computer Science",
            employee_code="EMP-PRD-HOD",
        )
        cls.faculty = User.objects.create_user(
            username="period_faculty",
            email="period_faculty@example.com",
            password="StrongPassword123!",
            role=User.Role.FACULTY,
            department="Computer Science",
            employee_code="EMP-PRD-FAC",
        )
        cls.rules = {category: {"points_per_item": 10} for category, _ in Activity.Category.choices}

    def _approve_policy(self, period):
        return AppraisalPolicy.objects.create(
            period=period,
            version=1,
            rules=self.rules,
            status=AppraisalPolicy.Status.APPROVED,
            approved_by=self.admin,
            approved_at=timezone.now(),
        )

    def test_activating_new_period_deactivates_existing_period_and_preserves_history(self):
        period_1 = AppraisalPeriod.objects.create(
            name="AY 2025-2026",
            start_date=date(2025, 4, 1),
            end_date=date(2026, 3, 31),
            is_active=True,
        )
        policy_1 = self._approve_policy(period_1)
        Activity.objects.create(
            faculty=self.faculty,
            category=Activity.Category.PUBLICATION,
            title="2025 Verified Paper",
            activity_date=date(2025, 9, 10),
            verification_status=Activity.Verification.VERIFIED,
        )
        self.client.force_authenticate(self.faculty)
        sub_1_res = self.client.post("/api/submissions/submit/", {"faculty_statement": "AY 2025-26"}, format="json")
        self.assertEqual(sub_1_res.status_code, 201)

        # Admin creates an inactive period, then activates it via API
        self.client.force_authenticate(self.admin)
        create_res = self.client.post(
            "/api/periods/",
            {
                "name": "AY 2026-2027",
                "start_date": "2026-04-01",
                "end_date": "2027-03-31",
                "is_active": False,
            },
            format="json",
        )
        self.assertEqual(create_res.status_code, 201)
        period_2_id = create_res.data["id"]

        activate_res = self.client.post(f"/api/periods/{period_2_id}/activate/", format="json")
        self.assertEqual(activate_res.status_code, 200)
        self.assertTrue(activate_res.data["is_active"])

        period_1.refresh_from_db()
        period_2 = AppraisalPeriod.objects.get(pk=period_2_id)
        self.assertFalse(period_1.is_active)
        self.assertTrue(period_2.is_active)
        self.assertEqual(AppraisalPeriod.objects.filter(is_active=True).count(), 1)

        # Historical period, policy, and submission remain intact; deleting referenced period archives it cleanly
        self.assertTrue(AppraisalPolicy.objects.filter(pk=policy_1.pk).exists())
        self.assertTrue(AppraisalSubmission.objects.filter(period=period_1, faculty=self.faculty).exists())
        del_res = self.client.delete(f"/api/periods/{period_1.pk}/")
        self.assertEqual(del_res.status_code, 200)
        self.assertEqual(del_res.data["action"], "archived")
        period_1.refresh_from_db()
        self.assertTrue(period_1.is_archived)
        self.assertFalse(period_1.is_active)
        self.assertTrue(AppraisalPolicy.objects.filter(pk=policy_1.pk).exists())
        self.assertTrue(AppraisalSubmission.objects.filter(period=period_1, faculty=self.faculty).exists())

    def test_attempting_multiple_active_periods_is_prevented_at_api_and_database_levels(self):
        from django.db import IntegrityError

        p1 = AppraisalPeriod.objects.create(
            name="Period One",
            start_date=date(2025, 1, 1),
            end_date=date(2025, 12, 31),
            is_active=True,
        )

        # Non-admins cannot create or activate periods
        for user in (self.faculty, self.hod):
            self.client.force_authenticate(user)
            res = self.client.post(
                "/api/periods/",
                {"name": "Unauthorized", "start_date": "2026-01-01", "end_date": "2026-12-31", "is_active": True},
                format="json",
            )
            self.assertEqual(res.status_code, 403)

        # Creating a second period with is_active=True via API deactivates p1 so only one is active
        self.client.force_authenticate(self.admin)
        res = self.client.post(
            "/api/periods/",
            {"name": "Period Two", "start_date": "2026-01-01", "end_date": "2026-12-31", "is_active": True},
            format="json",
        )
        self.assertEqual(res.status_code, 201)
        p1.refresh_from_db()
        self.assertFalse(p1.is_active)
        self.assertEqual(AppraisalPeriod.objects.filter(is_active=True).count(), 1)

        # Attempting to bypass save() via bulk QuerySet.update to set multiple active periods hits DB UniqueConstraint
        with self.assertRaises(IntegrityError), transaction.atomic():
            AppraisalPeriod.objects.filter(pk__in=[p1.pk, res.data["id"]]).update(is_active=True)

        self.assertEqual(AppraisalPeriod.objects.filter(is_active=True).count(), 1)

    def test_invalid_dates_and_overlapping_periods_rejected_without_disrupting_active_period(self):
        from django.db import IntegrityError

        active = AppraisalPeriod.objects.create(
            name="Active 2026",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 12, 31),
            is_active=True,
        )
        self.client.force_authenticate(self.admin)

        # 1. end_date before start_date
        bad_order = self.client.post(
            "/api/periods/",
            {"name": "Reversed Dates", "start_date": "2027-12-31", "end_date": "2027-01-01", "is_active": True},
            format="json",
        )
        self.assertEqual(bad_order.status_code, 400)
        self.assertIn("end_date", bad_order.data)

        # 2. end_date equal to start_date
        same_day = self.client.post(
            "/api/periods/",
            {"name": "Zero Length", "start_date": "2027-05-01", "end_date": "2027-05-01", "is_active": True},
            format="json",
        )
        self.assertEqual(same_day.status_code, 400)

        # 3. Overlapping date range with existing period (attempting with is_active=True)
        overlap = self.client.post(
            "/api/periods/",
            {"name": "Overlapping 2026", "start_date": "2026-06-01", "end_date": "2027-05-31", "is_active": True},
            format="json",
        )
        self.assertEqual(overlap.status_code, 400)

        # Existing active period remains active and untouched after failed attempts
        active.refresh_from_db()
        self.assertTrue(active.is_active)

        # 4. DB CheckConstraint rejects direct QuerySet.update with end_date <= start_date
        with self.assertRaises(IntegrityError), transaction.atomic():
            AppraisalPeriod.objects.filter(pk=active.pk).update(end_date=date(2025, 1, 1))

    def test_submissions_rejected_when_no_active_period_exists(self):
        inactive = AppraisalPeriod.objects.create(
            name="Inactive 2026",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 12, 31),
            is_active=False,
        )
        self._approve_policy(inactive)

        self.client.force_authenticate(self.faculty)
        res = self.client.post("/api/submissions/submit/", {"faculty_statement": "Should fail"}, format="json")
        self.assertEqual(res.status_code, 400)
        self.assertIn("No active appraisal period", res.data["detail"])
        self.assertEqual(AppraisalSubmission.objects.count(), 0)

    def test_submissions_with_active_period_and_prevention_outside_active_period(self):
        old_period = AppraisalPeriod.objects.create(
            name="Closed 2025",
            start_date=date(2025, 1, 1),
            end_date=date(2025, 12, 31),
            is_active=False,
        )
        old_policy = self._approve_policy(old_period)

        active_period = AppraisalPeriod.objects.create(
            name="Active 2026",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 12, 31),
            is_active=True,
        )
        self._approve_policy(active_period)

        # Verified activities in 2025 (10 pts) and 2026 (20 pts)
        Activity.objects.create(
            faculty=self.faculty,
            category=Activity.Category.PUBLICATION,
            title="2025 Paper",
            activity_date=date(2025, 5, 1),
            verification_status=Activity.Verification.VERIFIED,
        )
        for idx in range(2):
            Activity.objects.create(
                faculty=self.faculty,
                category=Activity.Category.PUBLICATION,
                title=f"2026 Paper {idx + 1}",
                activity_date=date(2026, 5, 1 + idx),
                verification_status=Activity.Verification.VERIFIED,
            )

        self.client.force_authenticate(self.faculty)

        # Explicitly attempting to submit against the inactive 2025 period is rejected
        wrong_period_res = self.client.post(
            "/api/submissions/submit/",
            {"period": old_period.pk, "faculty_statement": "Trying closed period"},
            format="json",
        )
        self.assertEqual(wrong_period_res.status_code, 400)
        self.assertIn("currently active appraisal period", wrong_period_res.data["detail"])

        # Service-level attempt to submit against inactive period also raises ValidationError
        from .services import submit_or_resubmit_appraisal
        with self.assertRaises(ValidationError):
            submit_or_resubmit_appraisal(
                faculty=self.faculty,
                period=old_period,
                policy=old_policy,
                faculty_statement="Direct service call",
            )

        # Submitting deterministically selects active_period and scores only 2026 verified activities (20.00)
        ok_res = self.client.post(
            "/api/submissions/submit/",
            {"faculty_statement": "Active period submission"},
            format="json",
        )
        self.assertEqual(ok_res.status_code, 201)
        self.assertEqual(ok_res.data["period"], active_period.pk)
        self.assertEqual(ok_res.data["period_name"], "Active 2026")
        self.assertEqual(ok_res.data["total_score"], "20.00")


class BackendRootRoutingTests(APITestCase):
    """Tests for the root backend status endpoint and preserved top-level routes."""

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="routing_user",
            email="routing_user@example.com",
            password="StrongPassword123!",
            role=User.Role.FACULTY,
            department="Computer Science",
            employee_code="EMP-RTE-01",
        )

    def test_root_url_returns_public_backend_status_without_sensitive_data(self):
        res = self.client.get("/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(
            res.data,
            {
                "application": "FacultyAdvance",
                "service": "backend",
                "status": "ok",
                "endpoints": {
                    "api": "/api/",
                    "health": "/api/health/",
                    "admin": "/django-admin/",
                },
            },
        )
        serialized = str(res.data).lower()
        for sensitive_key in ("secret", "password", "database_url", "sqlite"):
            self.assertNotIn(sensitive_key, serialized)

    def test_root_url_reports_unavailable_on_database_error(self):
        with patch("core.views.connection.ensure_connection", side_effect=DatabaseError("db down")):
            res = self.client.get("/")
        self.assertEqual(res.status_code, 503)
        self.assertEqual(res.data["status"], "unavailable")

    def test_django_admin_and_api_routes_remain_intact(self):
        admin_res = self.client.get("/django-admin/", follow=True)
        self.assertEqual(admin_res.status_code, 200)
        self.assertContains(admin_res, "Django administration")

        health_res = self.client.get("/api/health/")
        self.assertEqual(health_res.status_code, 200)
        self.assertEqual(health_res.data, {"status": "ok"})

        unauth_api_res = self.client.get("/api/")
        self.assertEqual(unauth_api_res.status_code, 401)

        self.client.force_authenticate(self.user)
        auth_api_res = self.client.get("/api/")
        self.assertEqual(auth_api_res.status_code, 200)
        self.assertIn("activities", auth_api_res.data)
        self.assertIn("submissions", auth_api_res.data)


class FacultyProfileManagementTests(APITestCase):
    """Tests for self-service faculty profile viewing, editing, validation, and permission guards."""

    @classmethod
    def setUpTestData(cls):
        cls.faculty = User.objects.create_user(
            username="prof_faculty",
            email="prof_faculty@example.edu",
            first_name="Meera",
            last_name="Iyer",
            password="StrongPassword123!",
            role=User.Role.FACULTY,
            department="Computer Engineering",
            designation="Associate Professor",
            employee_code="FAC-PROF-01",
            phone="+91 98765 43210",
            email_verified=True,
        )
        cls.other_user = User.objects.create_user(
            username="prof_other",
            email="prof_other@example.edu",
            password="StrongPassword123!",
            role=User.Role.FACULTY,
            department="Physics",
            orcid_id="0000-0002-1825-0097",
            email_verified=True,
        )

    def test_faculty_can_view_and_update_permitted_profile_fields_and_reload(self):
        self.client.force_authenticate(self.faculty)

        get_res = self.client.get("/api/auth/me/")
        self.assertEqual(get_res.status_code, 200)
        self.assertEqual(get_res.data["department"], "Computer Engineering")
        self.assertTrue(get_res.data["email_verified"])

        patch_res = self.client.patch(
            "/api/auth/me/",
            {
                "first_name": "Dr. Meera",
                "last_name": "Iyer-Rao",
                "phone": "+91 91234 56789",
                "orcid_id": "0000-0001-5109-3700",
                "google_scholar_url": "https://scholar.google.com/citations?user=AbCdEf123",
            },
            format="json",
        )
        self.assertEqual(patch_res.status_code, 200)

        reloaded = self.client.get("/api/auth/me/")
        self.assertEqual(reloaded.status_code, 200)
        self.assertEqual(reloaded.data["first_name"], "Dr. Meera")
        self.assertEqual(reloaded.data["last_name"], "Iyer-Rao")
        self.assertEqual(reloaded.data["phone"], "+91 91234 56789")
        self.assertEqual(reloaded.data["orcid_id"], "0000-0001-5109-3700")
        self.assertEqual(
            reloaded.data["google_scholar_url"],
            "https://scholar.google.com/citations?user=AbCdEf123",
        )

        # Clearing optional ORCID stores NULL rather than colliding on empty strings
        clear_res = self.client.patch("/api/auth/me/", {"orcid_id": ""}, format="json")
        self.assertEqual(clear_res.status_code, 200)
        self.assertIsNone(clear_res.data["orcid_id"])

    def test_profile_validation_rejects_invalid_and_duplicate_inputs(self):
        self.client.force_authenticate(self.faculty)

        bad_blank = self.client.patch(
            "/api/auth/me/",
            {"first_name": "   ", "last_name": "", "phone": "123"},
            format="json",
        )
        self.assertEqual(bad_blank.status_code, 400)
        self.assertIn("first_name", bad_blank.data)
        self.assertIn("last_name", bad_blank.data)
        self.assertIn("phone", bad_blank.data)

        bad_ids = self.client.patch(
            "/api/auth/me/",
            {
                "orcid_id": "invalid-orcid",
                "google_scholar_url": "https://example.com/profile",
                "email": "PROF_OTHER@example.edu",
            },
            format="json",
        )
        self.assertEqual(bad_ids.status_code, 400)
        self.assertIn("orcid_id", bad_ids.data)
        self.assertIn("google_scholar_url", bad_ids.data)
        self.assertIn("email", bad_ids.data)

        dup_orcid = self.client.patch(
            "/api/auth/me/",
            {"orcid_id": "0000-0002-1825-0097"},
            format="json",
        )
        self.assertEqual(dup_orcid.status_code, 400)
        self.assertIn("orcid_id", dup_orcid.data)

    def test_faculty_cannot_escalate_role_department_or_permissions_via_profile(self):
        self.client.force_authenticate(self.faculty)
        res = self.client.patch(
            "/api/auth/me/",
            {
                "first_name": "UpdatedName",
                "department": "Administration",
                "role": "ADMIN",
                "designation": "Vice Chancellor",
                "employee_code": "ADM-001",
                "is_staff": True,
                "is_superuser": True,
                "email_verified": False,
            },
            format="json",
        )
        self.assertEqual(res.status_code, 200)
        self.faculty.refresh_from_db()
        self.assertEqual(self.faculty.first_name, "UpdatedName")
        self.assertEqual(self.faculty.department, "Computer Engineering")
        self.assertEqual(self.faculty.role, User.Role.FACULTY)
        self.assertEqual(self.faculty.designation, "Associate Professor")
        self.assertEqual(self.faculty.employee_code, "FAC-PROF-01")
        self.assertFalse(self.faculty.is_staff)
        self.assertFalse(self.faculty.is_superuser)
        self.assertTrue(self.faculty.email_verified)







class AdministratorDashboardPermissionTests(APITestCase):
    """Administrative APIs used by the React administrator dashboard."""

    def setUp(self):
        self.admin = User.objects.create_user(
            username="dash_admin", email="dash_admin@example.edu", password="SecurePassword123!",
            role=User.Role.ADMIN, department="Administration", employee_code="DADM1", email_verified=True,
        )
        self.hod = User.objects.create_user(
            username="dash_hod", email="dash_hod@example.edu", password="SecurePassword123!",
            role=User.Role.HOD, department="Physics", employee_code="DHOD1", email_verified=True,
        )
        self.faculty = User.objects.create_user(
            username="dash_faculty", email="dash_faculty@example.edu", password="SecurePassword123!",
            role=User.Role.FACULTY, department="Physics", employee_code="DFAC1",
            first_name="Zoya", last_name="Khan", email_verified=True,
        )
        self.other_faculty = User.objects.create_user(
            username="dash_other", email="dash_other@example.edu", password="SecurePassword123!",
            role=User.Role.FACULTY, department="Chemistry", employee_code="DFAC2", email_verified=True,
        )
        self.period = AppraisalPeriod.objects.create(
            name="Dash period", start_date=date(2026, 4, 1), end_date=date(2027, 3, 31), is_active=True,
        )

    def test_unauthenticated_requests_are_rejected(self):
        for url in ("/api/users/", "/api/periods/", "/api/criteria/"):
            self.assertEqual(self.client.get(url).status_code, 401, url)
        self.assertEqual(self.client.post("/api/periods/", {}, format="json").status_code, 401)

    def test_faculty_and_hod_cannot_use_administrative_apis(self):
        for actor in (self.faculty, self.hod):
            self.client.force_authenticate(actor)
            self.assertEqual(self.client.get("/api/users/").status_code, 403)
            self.assertEqual(self.client.get(f"/api/users/{self.other_faculty.pk}/").status_code, 403)
            self.assertEqual(
                self.client.patch(
                    f"/api/users/{self.other_faculty.pk}/", {"department": "Hacked"}, format="json"
                ).status_code,
                403,
            )
            self.assertEqual(self.client.get("/api/criteria/").status_code, 403)
            self.assertEqual(
                self.client.post(
                    "/api/periods/",
                    {"name": "Illicit", "start_date": "2028-04-01", "end_date": "2029-03-31"},
                    format="json",
                ).status_code,
                403,
            )
            self.assertEqual(
                self.client.patch(f"/api/periods/{self.period.pk}/", {"name": "Renamed"}, format="json").status_code,
                403,
            )
            self.assertEqual(self.client.post(f"/api/periods/{self.period.pk}/activate/").status_code, 403)
        self.other_faculty.refresh_from_db()
        self.assertEqual(self.other_faculty.department, "Chemistry")
        self.period.refresh_from_db()
        self.assertEqual(self.period.name, "Dash period")
        # Periods remain readable (needed by faculty workflows) but not writable.
        self.client.force_authenticate(self.faculty)
        self.assertEqual(self.client.get("/api/periods/").status_code, 200)

    def test_admin_lists_filters_and_searches_accounts_by_role(self):
        self.client.force_authenticate(self.admin)
        faculty_list = self.client.get("/api/users/", {"role": "FACULTY"})
        self.assertEqual(faculty_list.status_code, 200)
        self.assertEqual(
            {u["username"] for u in faculty_list.data["results"]}, {"dash_faculty", "dash_other"}
        )
        hod_list = self.client.get("/api/users/", {"role": "HOD"})
        self.assertEqual([u["username"] for u in hod_list.data["results"]], ["dash_hod"])
        searched = self.client.get("/api/users/", {"role": "FACULTY", "search": "Zoya"})
        self.assertEqual([u["username"] for u in searched.data["results"]], ["dash_faculty"])
        # An unrecognised role filter is ignored rather than breaking the listing.
        self.assertEqual(self.client.get("/api/users/", {"role": "bogus"}).status_code, 200)
        for row in faculty_list.data["results"]:
            self.assertNotIn("password", row)

    def test_admin_department_assignment_is_audited_and_scoped(self):
        self.client.force_authenticate(self.admin)
        response = self.client.patch(
            f"/api/users/{self.faculty.pk}/", {"department": "Mathematics"}, format="json"
        )
        self.assertEqual(response.status_code, 200)
        self.faculty.refresh_from_db()
        self.assertEqual(self.faculty.department, "Mathematics")
        self.assertEqual(self.faculty.role, User.Role.FACULTY)
        event = AuditEvent.objects.filter(event_type="account_updated", object_id=str(self.faculty.pk)).last()
        self.assertIsNotNone(event)
        self.assertIn("department", event.details["changed_fields"])

    def test_admin_manages_periods_and_lists_criteria(self):
        self.client.force_authenticate(self.admin)
        created = self.client.post(
            "/api/periods/",
            {"name": "AY 2028-29", "start_date": "2028-04-01", "end_date": "2029-03-31"},
            format="json",
        )
        self.assertEqual(created.status_code, 201)
        self.assertFalse(created.data["is_active"])
        edited = self.client.patch(
            f"/api/periods/{created.data['id']}/", {"name": "AY 2028-29 (revised)"}, format="json"
        )
        self.assertEqual(edited.status_code, 200)
        self.assertEqual(edited.data["name"], "AY 2028-29 (revised)")
        invalid = self.client.post(
            "/api/periods/",
            {"name": "Bad dates", "start_date": "2030-04-01", "end_date": "2030-03-01"},
            format="json",
        )
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(self.client.get("/api/criteria/").status_code, 200)


class ConfigurableAppraisalCriteriaTests(APITestCase):
    """Tests configurable category points, category max caps, validation, breakdown, and snapshot compatibility."""

    def setUp(self):
        self.admin = User.objects.create_user(
            username="crit_admin",
            email="crit_admin@example.edu",
            password="SecurePassword123!",
            role=User.Role.ADMIN,
            department="Administration",
            email_verified=True,
        )
        self.hod = User.objects.create_user(
            username="crit_hod",
            email="crit_hod@example.edu",
            password="SecurePassword123!",
            role=User.Role.HOD,
            department="Physics",
            email_verified=True,
        )
        self.faculty = User.objects.create_user(
            username="crit_faculty",
            email="crit_faculty@example.edu",
            password="SecurePassword123!",
            role=User.Role.FACULTY,
            department="Physics",
            email_verified=True,
        )
        self.period = AppraisalPeriod.objects.create(
            name="AY 2026-27 Criteria",
            start_date=date(2026, 4, 1),
            end_date=date(2027, 3, 31),
            is_active=True,
        )

    def test_non_admins_cannot_modify_or_publish_criteria(self):
        for actor in (self.faculty, self.hod):
            self.client.force_authenticate(actor)
            self.assertEqual(
                self.client.post(
                    "/api/criteria/",
                    {"category": "PUBLICATION", "points_per_item": "12.00", "max_points": "30.00"},
                    format="json",
                ).status_code,
                403,
            )
            self.assertEqual(self.client.post("/api/criteria/apply_to_period/", {}, format="json").status_code, 403)

    def test_invalid_criteria_and_policy_rules_are_rejected_with_clear_errors(self):
        self.client.force_authenticate(self.admin)

        # Negative points_per_item
        neg_pts = self.client.post(
            "/api/criteria/",
            {"category": "PUBLICATION", "points_per_item": "-5.00"},
            format="json",
        )
        self.assertEqual(neg_pts.status_code, 400)
        self.assertIn("points_per_item", neg_pts.data)

        # Negative max_points
        neg_cap = self.client.post(
            "/api/criteria/",
            {"category": "PUBLICATION", "points_per_item": "10.00", "max_points": "-1.00"},
            format="json",
        )
        self.assertEqual(neg_cap.status_code, 400)
        self.assertIn("max_points", neg_cap.data)

        # max_points smaller than points_per_item when enabled
        cap_lt_pts = self.client.post(
            "/api/criteria/",
            {"category": "PUBLICATION", "points_per_item": "15.00", "max_points": "10.00", "is_enabled": True},
            format="json",
        )
        self.assertEqual(cap_lt_pts.status_code, 400)
        self.assertIn("max_points", cap_lt_pts.data)

        # Invalid category identifier
        bad_cat = self.client.post(
            "/api/criteria/",
            {"category": "invalid category!", "points_per_item": "5.00"},
            format="json",
        )
        self.assertEqual(bad_cat.status_code, 400)
        self.assertIn("category", bad_cat.data)

        # Policy draft with max_points < points_per_item is also rejected
        bad_policy = self.client.post(
            "/api/policies/",
            {"period": self.period.pk, "version": 1, "rules": {"PUBLICATION": {"points_per_item": 12, "max_points": 6}}},
            format="json",
        )
        self.assertEqual(bad_policy.status_code, 400)
        self.assertIn("rules", bad_policy.data)

    def test_configured_criteria_caps_verified_basis_and_snapshot_compatibility(self):
        self.client.force_authenticate(self.admin)

        # Configure university rules: PUBLICATION = 12 pts (max 25), PROJECT = 15 pts (uncapped), SEMINAR = 4 pts (disabled)
        pub_c = self.client.post(
            "/api/criteria/",
            {"category": "PUBLICATION", "points_per_item": "12.00", "max_points": "25.00", "is_enabled": True},
            format="json",
        )
        self.assertEqual(pub_c.status_code, 201)
        proj_c = self.client.post(
            "/api/criteria/",
            {"category": "PROJECT", "points_per_item": "15.00", "max_points": None, "is_enabled": True},
            format="json",
        )
        self.assertEqual(proj_c.status_code, 201)
        sem_c = self.client.post(
            "/api/criteria/",
            {"category": "SEMINAR", "points_per_item": "4.00", "max_points": "20.00", "is_enabled": False},
            format="json",
        )
        self.assertEqual(sem_c.status_code, 201)

        # Create 3 verified publications (3 * 12 = 36 -> capped at 25), 1 pending publication (ignored),
        # 1 verified project (15), 1 rejected project (ignored), 1 verified seminar (disabled -> 0)
        for idx in range(3):
            Activity.objects.create(
                faculty=self.faculty,
                category=Activity.Category.PUBLICATION,
                title=f"Verified Pub {idx + 1}",
                activity_date=date(2026, 6, 1 + idx),
                verification_status=Activity.Verification.VERIFIED,
            )
        Activity.objects.create(
            faculty=self.faculty,
            category=Activity.Category.PUBLICATION,
            title="Pending Pub",
            activity_date=date(2026, 6, 10),
            verification_status=Activity.Verification.PENDING,
        )
        Activity.objects.create(
            faculty=self.faculty,
            category=Activity.Category.PROJECT,
            title="Verified Grant",
            activity_date=date(2026, 7, 1),
            verification_status=Activity.Verification.VERIFIED,
        )
        Activity.objects.create(
            faculty=self.faculty,
            category=Activity.Category.PROJECT,
            title="Rejected Grant",
            activity_date=date(2026, 7, 5),
            verification_status=Activity.Verification.REJECTED,
        )
        Activity.objects.create(
            faculty=self.faculty,
            category=Activity.Category.SEMINAR,
            title="Verified Seminar",
            activity_date=date(2026, 8, 1),
            verification_status=Activity.Verification.VERIFIED,
        )

        # Before publishing a policy, configured criteria fallback computes 25 + 15 + 0 = 40
        self.client.force_authenticate(self.faculty)
        pre_score = self.client.get("/api/score/").data
        self.assertTrue(pre_score["policy"]["configured"])
        self.assertEqual(pre_score["total_score"], "40")
        pub_row = next(r for r in pre_score["breakdown"] if r["category"] == "PUBLICATION")
        self.assertEqual(pub_row["verified_count"], 3)
        self.assertEqual(pub_row["points_per_item"], "12")
        self.assertEqual(pub_row["raw_subtotal"], "36")
        self.assertEqual(pub_row["max_points"], "25")
        self.assertTrue(pub_row["is_capped"])
        self.assertEqual(pub_row["subtotal"], "25")
        sem_row = next(r for r in pre_score["breakdown"] if r["category"] == "SEMINAR")
        self.assertFalse(sem_row["is_enabled"])
        self.assertEqual(sem_row["subtotal"], "0")

        # Admin publishes configured criteria to active period -> mints Policy v1
        self.client.force_authenticate(self.admin)
        pub_policy = self.client.post("/api/criteria/apply_to_period/", {}, format="json")
        self.assertEqual(pub_policy.status_code, 201)
        self.assertEqual(pub_policy.data["version"], 1)
        self.assertEqual(pub_policy.data["status"], "APPROVED")

        # Faculty submits appraisal -> snapshot v1 records 40.00 and remains immutable when v2 criteria change
        self.client.force_authenticate(self.faculty)
        sub_res = self.client.post("/api/submissions/submit/", {"faculty_statement": "Annual claim"}, format="json")
        self.assertEqual(sub_res.status_code, 201)
        sub_id = sub_res.data["id"]
        self.assertEqual(sub_res.data["total_score"], "40.00")
        self.assertEqual(sub_res.data["score_snapshot"]["total_score"], "40")
        self.assertEqual(sub_res.data["score_snapshot"]["version_number"], 1)
        self.assertEqual(len(sub_res.data["snapshots"]), 1)

        # Admin updates PUBLICATION max_points to 40 and publishes Policy v2; locked submission stays at 40.00
        self.client.force_authenticate(self.admin)
        self.assertEqual(
            self.client.patch(
                f"/api/criteria/{pub_c.data['id']}/",
                {"max_points": "40.00"},
                format="json",
            ).status_code,
            200,
        )
        v2_policy = self.client.post("/api/criteria/apply_to_period/", {}, format="json")
        self.assertEqual(v2_policy.status_code, 201)
        self.assertEqual(v2_policy.data["version"], 2)

        locked_sub = AppraisalSubmission.objects.get(pk=sub_id)
        self.assertEqual(str(locked_sub.total_score), "40.00")
        self.assertEqual(locked_sub.score_snapshot["total_score"], "40")

        # Live indicative score reflects v2 (36 + 15 = 51)
        self.client.force_authenticate(self.faculty)
        live_score = self.client.get("/api/score/").data
        self.assertEqual(live_score["total_score"], "51")
        self.assertEqual(live_score["policy"]["version"], 2)


class InstitutionalAnalyticsAndExportTests(APITestCase):
    """Tests university/department analytics accuracy, HOD department scoping, CSV export, and consolidated PDF."""

    def setUp(self):
        self.admin = User.objects.create_user(
            username="rep_admin",
            email="rep_admin@example.edu",
            password="SecurePassword123!",
            role=User.Role.ADMIN,
            department="Administration",
            email_verified=True,
        )
        self.hod_physics = User.objects.create_user(
            username="rep_hod_phy",
            email="rep_hod_phy@example.edu",
            password="SecurePassword123!",
            role=User.Role.HOD,
            department="Physics",
            email_verified=True,
        )
        self.fac_phy_1 = User.objects.create_user(
            username="rep_phy_1",
            email="rep_phy_1@example.edu",
            password="SecurePassword123!",
            role=User.Role.FACULTY,
            first_name="Anita",
            last_name="Rao",
            employee_code="PHY01",
            department="Physics",
            email_verified=True,
        )
        self.fac_phy_2 = User.objects.create_user(
            username="rep_phy_2",
            email="rep_phy_2@example.edu",
            password="SecurePassword123!",
            role=User.Role.FACULTY,
            first_name="Vikram",
            last_name="Sen",
            employee_code="PHY02",
            department="Physics",
            email_verified=True,
        )
        self.fac_phy_unsub = User.objects.create_user(
            username="rep_phy_3",
            email="rep_phy_3@example.edu",
            password="SecurePassword123!",
            role=User.Role.FACULTY,
            employee_code="PHY03",
            department="Physics",
            email_verified=True,
        )
        self.fac_chem_1 = User.objects.create_user(
            username="rep_chem_1",
            email="rep_chem_1@example.edu",
            password="SecurePassword123!",
            role=User.Role.FACULTY,
            first_name="Neha",
            last_name="Verma",
            employee_code="CHM01",
            department="Chemistry",
            email_verified=True,
        )
        self.fac_chem_2 = User.objects.create_user(
            username="rep_chem_2",
            email="rep_chem_2@example.edu",
            password="SecurePassword123!",
            role=User.Role.FACULTY,
            first_name="Karan",
            last_name="Patel",
            employee_code="CHM02",
            department="Chemistry",
            email_verified=True,
        )
        self.period = AppraisalPeriod.objects.create(
            name="AY 2026-27 Reports",
            start_date=date(2026, 4, 1),
            end_date=date(2027, 3, 31),
            is_active=True,
        )
        rules = {cat: {"points_per_item": 5} for cat, _ in Activity.Category.choices}
        rules["PUBLICATION"] = {"points_per_item": 10, "max_points": 25}
        rules["PROJECT"] = {"points_per_item": 15}
        self.policy = AppraisalPolicy.objects.create(
            period=self.period,
            version=1,
            rules=rules,
            status=AppraisalPolicy.Status.APPROVED,
            approved_by=self.admin,
            approved_at=timezone.now(),
        )

        # fac_phy_1: 3 verified publications (capped at 25) + 1 verified project (15) = 40 -> APPROVED
        for idx in range(3):
            Activity.objects.create(
                faculty=self.fac_phy_1,
                category="PUBLICATION",
                title=f"Phy Pub {idx + 1}",
                activity_date=date(2026, 5, 1 + idx),
                verification_status="VERIFIED",
            )
        Activity.objects.create(
            faculty=self.fac_phy_1,
            category="PROJECT",
            title="Phy Project",
            activity_date=date(2026, 6, 1),
            verification_status="VERIFIED",
        )
        self.client.force_authenticate(self.fac_phy_1)
        sub_phy_1 = self.client.post("/api/submissions/submit/", {"faculty_statement": "Anita summary"}, format="json").data["id"]

        # fac_phy_2: 1 verified publication (10) -> REVISION
        Activity.objects.create(
            faculty=self.fac_phy_2,
            category="PUBLICATION",
            title="Vikram Pub",
            activity_date=date(2026, 5, 20),
            verification_status="VERIFIED",
        )
        self.client.force_authenticate(self.fac_phy_2)
        sub_phy_2 = self.client.post("/api/submissions/submit/", {"faculty_statement": "Vikram summary"}, format="json").data["id"]

        # fac_chem_1: 1 verified project (15) -> REJECTED
        Activity.objects.create(
            faculty=self.fac_chem_1,
            category="PROJECT",
            title="Chem Project",
            activity_date=date(2026, 7, 1),
            verification_status="VERIFIED",
        )
        self.client.force_authenticate(self.fac_chem_1)
        sub_chem_1 = self.client.post("/api/submissions/submit/", {"faculty_statement": "Neha summary"}, format="json").data["id"]

        # fac_chem_2: 0 verified -> SUBMITTED (pending)
        self.client.force_authenticate(self.fac_chem_2)
        self.client.post("/api/submissions/submit/", {"faculty_statement": "Karan summary"}, format="json")

        # Admin records review decisions (including a formula-like comment for CSV injection sanitization test)
        self.client.force_authenticate(self.admin)
        self.client.post(f"/api/submissions/{sub_phy_1}/review/", {"decision": "APPROVED", "comments": "Excellent work."}, format="json")
        self.client.post(f"/api/submissions/{sub_phy_2}/review/", {"decision": "REVISION", "comments": "=SUM(1,2) Attach proof"}, format="json")
        self.client.post(f"/api/submissions/{sub_chem_1}/review/", {"decision": "REJECTED", "comments": "Incomplete claim."}, format="json")

    def test_faculty_and_unauthenticated_cannot_access_exports_or_university_stats(self):
        self.client.logout()
        self.assertEqual(self.client.get("/api/submissions/export_csv/").status_code, 401)
        self.assertEqual(self.client.get("/api/submissions/consolidated_pdf/").status_code, 401)

        self.client.force_authenticate(self.fac_phy_1)
        self.assertEqual(self.client.get("/api/submissions/export_csv/").status_code, 403)
        self.assertEqual(self.client.get("/api/submissions/consolidated_pdf/").status_code, 403)
        dash = self.client.get("/api/dashboard/").data
        self.assertNotIn("department_stats", dash)

    def test_admin_university_analytics_department_breakdown_and_filtered_exports(self):
        self.client.force_authenticate(self.admin)
        res = self.client.get("/api/dashboard/")
        self.assertEqual(res.status_code, 200)
        d = res.data
        self.assertEqual(d["scope"], "university")
        self.assertEqual(d["faculty_count"], 5)
        self.assertEqual(d["submission_count"], 4)
        self.assertEqual(d["submitted_count"], 1)
        self.assertEqual(d["revision_count"], 1)
        self.assertEqual(d["pending_count"], 2)  # 1 SUBMITTED + 1 REVISION
        self.assertEqual(d["approved_count"], 1)
        self.assertEqual(d["rejected_count"], 1)
        # Total score across 4 submissions = 40 + 10 + 15 + 0 = 65; average = 16.25
        self.assertEqual(d["score_summary"]["total_score"], "65")
        self.assertEqual(d["score_summary"]["average_score"], "16.25")

        by_dept = {row["department"]: row for row in d["department_stats"]}
        self.assertEqual(set(by_dept.keys()), {"Chemistry", "Physics"})
        self.assertEqual(by_dept["Physics"]["faculty_count"], 3)
        self.assertEqual(by_dept["Physics"]["submission_count"], 2)
        self.assertEqual(by_dept["Physics"]["approved_count"], 1)
        self.assertEqual(by_dept["Physics"]["revision_count"], 1)
        self.assertEqual(by_dept["Physics"]["average_score"], "25")
        self.assertEqual(by_dept["Chemistry"]["rejected_count"], 1)
        self.assertEqual(by_dept["Chemistry"]["pending_count"], 1)

        by_cat = {row["category"]: row for row in d["category_breakdown"]}
        # PUBLICATION: 25 (capped on Anita) + 10 (Vikram) = 35; PROJECT: 15 + 15 = 30
        self.assertEqual(by_cat["PUBLICATION"]["total_points"], "35")
        self.assertEqual(by_cat["PROJECT"]["total_points"], "30")

        # Filtered CSV export for status=APPROVED
        csv_res = self.client.get("/api/submissions/export_csv/", {"status": "APPROVED"})
        self.assertEqual(csv_res.status_code, 200)
        self.assertIn("text/csv", csv_res["Content-Type"])
        csv_text = csv_res.content.decode("utf-8")
        self.assertIn("PHY01", csv_text)
        self.assertNotIn("CHM01", csv_text)

        # Consolidated PDF report
        pdf_res = self.client.get("/api/submissions/consolidated_pdf/", {"department": "Physics"})
        self.assertEqual(pdf_res.status_code, 200)
        self.assertEqual(pdf_res["Content-Type"], "application/pdf")
        self.assertTrue(pdf_res.content.startswith(b"%PDF-"))

    def test_hod_is_restricted_to_own_department_in_analytics_and_exports(self):
        self.client.force_authenticate(self.hod_physics)

        res = self.client.get("/api/dashboard/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["scope"], "department")
        self.assertEqual(res.data["scope_department"], "Physics")
        self.assertEqual(res.data["faculty_count"], 3)
        self.assertEqual(res.data["submission_count"], 2)
        self.assertEqual([r["department"] for r in res.data["department_stats"]], ["Physics"])

        # Cross-department requests are forbidden for HOD
        self.assertEqual(self.client.get("/api/dashboard/", {"department": "Chemistry"}).status_code, 403)
        self.assertEqual(self.client.get("/api/submissions/export_csv/", {"department": "Chemistry"}).status_code, 403)
        self.assertEqual(self.client.get("/api/submissions/consolidated_pdf/", {"department": "Chemistry"}).status_code, 403)

        # Own-department CSV export excludes Chemistry and neutralizes spreadsheet formula injection
        csv_res = self.client.get("/api/submissions/export_csv/")
        self.assertEqual(csv_res.status_code, 200)
        csv_body = csv_res.content.decode("utf-8")
        self.assertIn("PHY01", csv_body)
        self.assertIn("PHY02", csv_body)
        self.assertNotIn("CHM01", csv_body)
        self.assertIn("'=SUM(1,2) Attach proof", csv_body)

        # Own-department consolidated PDF succeeds
        pdf_res = self.client.get("/api/submissions/consolidated_pdf/")
        self.assertEqual(pdf_res.status_code, 200)
        self.assertTrue(pdf_res.content.startswith(b"%PDF-"))


class PeriodPolicySynchronizationTests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username="sync_admin",
            password="Password-123!",
            role=User.Role.ADMIN,
            employee_code="SADM01",
            email_verified=True,
        )
        self.hod = User.objects.create_user(
            username="sync_hod",
            password="Password-123!",
            role=User.Role.HOD,
            department="Chemistry",
            employee_code="SHOD01",
            email_verified=True,
        )
        self.faculty = User.objects.create_user(
            username="sync_faculty",
            password="Password-123!",
            role=User.Role.FACULTY,
            department="Chemistry",
            employee_code="SFAC01",
            email_verified=True,
        )
        self.period_1 = AppraisalPeriod.objects.create(
            name="AY 2025-26",
            start_date=date(2025, 4, 1),
            end_date=date(2026, 3, 31),
            is_active=True,
        )
        self.period_2 = AppraisalPeriod.objects.create(
            name="AY 2026-27",
            start_date=date(2026, 4, 1),
            end_date=date(2027, 3, 31),
            is_active=False,
        )
        self.period_3 = AppraisalPeriod.objects.create(
            name="AY 2027-28",
            start_date=date(2027, 4, 1),
            end_date=date(2028, 3, 31),
            is_active=False,
        )
        self.base_rules = {
            cat: {"points_per_item": 2, "max_points": 20, "is_enabled": True}
            for cat, _ in Activity.Category.choices
        }

    def test_period_activation_synchronizes_effective_policies_scoring_and_history(self):
        from core.services import get_effective_policy

        self.client.force_authenticate(self.admin)

        # 1. Policy approval for current active period (period_1 v1 then superseded by v2)
        p1_v1_draft = self.client.post(
            "/api/policies/",
            {
                "period": self.period_1.pk,
                "rules": {**self.base_rules, "PUBLICATION": {"points_per_item": 5, "max_points": 20, "is_enabled": True}},
            },
            format="json",
        )
        self.assertEqual(p1_v1_draft.status_code, 201)
        p1_v1 = self.client.post(f"/api/policies/{p1_v1_draft.data['id']}/approve/")
        self.assertEqual(p1_v1.status_code, 200)
        self.assertTrue(p1_v1.data["is_active"])
        self.assertIsNotNone(p1_v1.data["activated_at"])

        p1_v2_draft = self.client.post(
            "/api/policies/",
            {
                "period": self.period_1.pk,
                "rules": {**self.base_rules, "PUBLICATION": {"points_per_item": 10, "max_points": 25, "is_enabled": True}},
            },
            format="json",
        )
        self.assertEqual(p1_v2_draft.status_code, 201)
        p1_v2 = self.client.post(f"/api/policies/{p1_v2_draft.data['id']}/approve/")
        self.assertEqual(p1_v2.status_code, 200)
        self.assertEqual(get_effective_policy(self.period_1).pk, p1_v2.data["id"])
        p1_v1_obj = AppraisalPolicy.objects.get(pk=p1_v1.data["id"])
        self.assertFalse(p1_v1_obj.is_active)
        self.assertEqual(p1_v1_obj.superseded_by_id, p1_v2.data["id"])
        self.assertEqual(AppraisalPolicy.objects.filter(period=self.period_1, is_active=True).count(), 1)

        # 2. Policy approval for inactive period_2 (custom category + different points) does NOT displace active period_1
        p2_rules = {
            **self.base_rules,
            "PUBLICATION": {"points_per_item": 20, "max_points": 30, "is_enabled": True},
            "GRANT_LEAD": {"label": "Grant Leadership", "points_per_item": 12, "max_points": 12, "is_enabled": True},
        }
        p2_draft = self.client.post(
            "/api/policies/",
            {"period": self.period_2.pk, "rules": p2_rules},
            format="json",
        )
        self.assertEqual(p2_draft.status_code, 201)
        p2_approved = self.client.post(f"/api/policies/{p2_draft.data['id']}/approve/")
        self.assertEqual(p2_approved.status_code, 200)
        self.assertTrue(p2_approved.data["is_active"])
        self.assertIsNone(p2_approved.data["activated_at"])
        self.assertEqual(get_effective_policy(self.period_1).pk, p1_v2.data["id"])
        self.assertEqual(get_effective_policy(self.period_2).pk, p2_approved.data["id"])

        # Add verified activities in period_1 and period_2
        Activity.objects.create(
            faculty=self.faculty,
            category="PUBLICATION",
            title="AY25 Paper 1",
            activity_date=date(2025, 9, 10),
            verification_status=Activity.Verification.VERIFIED,
        )
        Activity.objects.create(
            faculty=self.faculty,
            category="PUBLICATION",
            title="AY26 Paper 1",
            activity_date=date(2026, 8, 1),
            verification_status=Activity.Verification.VERIFIED,
        )
        Activity.objects.create(
            faculty=self.faculty,
            category="PUBLICATION",
            title="AY26 Paper 2",
            activity_date=date(2026, 9, 1),
            verification_status=Activity.Verification.VERIFIED,
        )
        Activity.objects.create(
            faculty=self.faculty,
            category="GRANT_LEAD",
            title="AY26 Grant Lead",
            activity_date=date(2026, 10, 1),
            verification_status=Activity.Verification.VERIFIED,
        )
        Activity.objects.create(
            faculty=self.faculty,
            category="GRANT_LEAD",
            title="AY26 Grant Lead 2 (capped)",
            activity_date=date(2026, 10, 15),
            verification_status=Activity.Verification.VERIFIED,
        )

        # Faculty submits appraisal under period_1 (10 pts)
        self.client.force_authenticate(self.faculty)
        sub_p1 = self.client.post(
            "/api/submissions/submit/",
            {"faculty_statement": "Period 1 locked submission"},
            format="json",
        )
        self.assertEqual(sub_p1.status_code, 201)
        self.assertEqual(sub_p1.data["score_snapshot"]["total_score"], "10")

        # 3. Switching active period from period_1 to period_2 synchronizes score, dashboard, and categories
        self.client.force_authenticate(self.admin)
        act_p2 = self.client.post(f"/api/periods/{self.period_2.pk}/activate/", format="json")
        self.assertEqual(act_p2.status_code, 200)
        self.assertTrue(act_p2.data["is_active"])
        self.assertFalse(act_p2.data["already_active"])
        self.assertTrue(act_p2.data["has_effective_policy"])
        self.assertEqual(act_p2.data["effective_policy_id"], p2_approved.data["id"])
        self.assertIsNotNone(act_p2.data["effective_policy_activated_at"])
        self.assertIsNone(act_p2.data["policy_warning"])

        self.period_1.refresh_from_db()
        self.assertFalse(self.period_1.is_active)
        self.assertEqual(AppraisalPeriod.objects.filter(is_active=True).count(), 1)

        # 4. Duplicate activation does not create duplicate policies or duplicate audit events
        audit_before = AuditEvent.objects.filter(event_type="appraisal_period_activated", object_id=str(self.period_2.pk)).count()
        dup_act = self.client.post(f"/api/periods/{self.period_2.pk}/activate/", format="json")
        self.assertEqual(dup_act.status_code, 200)
        self.assertTrue(dup_act.data["already_active"])
        self.assertEqual(AppraisalPolicy.objects.filter(period=self.period_2).count(), 1)
        audit_after = AuditEvent.objects.filter(event_type="appraisal_period_activated", object_id=str(self.period_2.pk)).count()
        self.assertEqual(audit_before, audit_after)

        # Verify faculty score, dashboard, and custom categories reflect period_2's policy (30 + 12 = 42)
        self.client.force_authenticate(self.faculty)
        score_p2 = self.client.get("/api/score/")
        self.assertEqual(score_p2.status_code, 200)
        self.assertEqual(score_p2.data["policy"]["id"], p2_approved.data["id"])
        self.assertEqual(score_p2.data["total_score"], "42")

        dash_p2 = self.client.get("/api/dashboard/")
        self.assertEqual(dash_p2.status_code, 200)
        self.assertEqual(dash_p2.data["active_period"]["id"], self.period_2.pk)
        self.assertEqual(dash_p2.data["effective_policy"]["id"], p2_approved.data["id"])
        self.assertEqual(dash_p2.data["score"]["total_score"], "42")

        cats_p2 = self.client.get("/api/criteria/categories/")
        self.assertEqual(cats_p2.status_code, 200)
        self.assertIn("GRANT_LEAD", {c["category"] for c in cats_p2.data})

        # Historical submission in period_1 remains untouched at 10.00 under period_1 v2
        locked_p1 = AppraisalSubmission.objects.get(pk=sub_p1.data["id"])
        self.assertEqual(locked_p1.policy_id, p1_v2.data["id"])
        self.assertEqual(str(locked_p1.total_score), "10.00")

        # 5. Activating period_3 (no approved policy) never borrows period_1/period_2 policies or auto-creates drafts
        self.client.force_authenticate(self.admin)
        # Create an unapproved draft for period_3 to verify DRAFT is never treated as effective
        self.client.post("/api/policies/", {"period": self.period_3.pk, "rules": self.base_rules}, format="json")
        act_p3 = self.client.post(f"/api/periods/{self.period_3.pk}/activate/", format="json")
        self.assertEqual(act_p3.status_code, 200)
        self.assertFalse(act_p3.data["has_effective_policy"])
        self.assertIsNone(act_p3.data["effective_policy_id"])
        self.assertIn("No approved appraisal policy", act_p3.data["policy_warning"])
        self.assertEqual(AppraisalPolicy.objects.filter(period=self.period_3).count(), 1)
        self.assertIsNone(get_effective_policy(self.period_3))

        self.client.force_authenticate(self.faculty)
        score_p3 = self.client.get("/api/score/")
        self.assertEqual(score_p3.status_code, 200)
        self.assertFalse(score_p3.data["policy"]["configured"])
        self.assertIsNone(score_p3.data["policy"]["id"])
        self.assertEqual(score_p3.data["total_score"], "0")
        dash_p3 = self.client.get("/api/dashboard/")
        self.assertEqual(dash_p3.status_code, 200)
        self.assertFalse(dash_p3.data["active_period"]["has_effective_policy"])
        self.assertIsNone(dash_p3.data["effective_policy"])

        # Submitting under period_3 is rejected cleanly because no approved policy exists
        blocked_sub = self.client.post("/api/submissions/submit/", {"faculty_statement": "No policy"}, format="json")
        self.assertEqual(blocked_sub.status_code, 400)


class AppraisalPeriodManagementTests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username="pm_admin",
            password="Password-123!",
            role=User.Role.ADMIN,
            employee_code="PMA01",
            email_verified=True,
        )
        self.hod = User.objects.create_user(
            username="pm_hod",
            password="Password-123!",
            role=User.Role.HOD,
            department="Physics",
            employee_code="PMH01",
            email_verified=True,
        )
        self.faculty = User.objects.create_user(
            username="pm_faculty",
            password="Password-123!",
            role=User.Role.FACULTY,
            department="Physics",
            employee_code="PMF01",
            email_verified=True,
        )
        self.rules = {
            cat: {"points_per_item": 6, "max_points": 30, "is_enabled": True}
            for cat, _ in Activity.Category.choices
        }

    def test_admin_period_crud_validation_activation_safe_delete_archive_and_permissions(self):
        # 1. Create active and inactive periods as admin
        self.client.force_authenticate(self.admin)
        p1_res = self.client.post(
            "/api/periods/",
            {"name": "AY 2025-26", "start_date": "2025-04-01", "end_date": "2026-03-31", "is_active": True},
            format="json",
        )
        self.assertEqual(p1_res.status_code, 201)
        p1_id = p1_res.data["id"]

        p2_res = self.client.post(
            "/api/periods/",
            {"name": "AY 2026-27", "start_date": "2026-04-01", "end_date": "2027-03-31", "is_active": False},
            format="json",
        )
        self.assertEqual(p2_res.status_code, 201)
        p2_id = p2_res.data["id"]

        # 2. Unauthorized users (FACULTY, HOD) rejected on create, edit, activate, and delete
        for user in (self.faculty, self.hod):
            self.client.force_authenticate(user)
            self.assertEqual(
                self.client.post(
                    "/api/periods/",
                    {"name": "Blocked", "start_date": "2028-01-01", "end_date": "2028-12-31"},
                    format="json",
                ).status_code,
                403,
            )
            self.assertEqual(
                self.client.patch(f"/api/periods/{p2_id}/", {"name": "Hacked"}, format="json").status_code,
                403,
            )
            self.assertEqual(self.client.post(f"/api/periods/{p2_id}/activate/").status_code, 403)
            self.assertEqual(self.client.delete(f"/api/periods/{p2_id}/").status_code, 403)

        # 3. Date validation: reversed dates and overlapping ranges rejected on edit
        self.client.force_authenticate(self.admin)
        bad_dates = self.client.patch(
            f"/api/periods/{p2_id}/",
            {"start_date": "2027-05-01", "end_date": "2027-01-01"},
            format="json",
        )
        self.assertEqual(bad_dates.status_code, 400)
        overlap_dates = self.client.patch(
            f"/api/periods/{p2_id}/",
            {"start_date": "2026-01-01", "end_date": "2027-03-31"},
            format="json",
        )
        self.assertEqual(overlap_dates.status_code, 400)

        # 4. Edit both active and inactive appraisal periods cleanly
        edit_active = self.client.patch(
            f"/api/periods/{p1_id}/",
            {"name": "AY 2025-26 Revised", "end_date": "2026-03-20"},
            format="json",
        )
        self.assertEqual(edit_active.status_code, 200)
        self.assertEqual(edit_active.data["name"], "AY 2025-26 Revised")
        self.assertEqual(edit_active.data["end_date"], "2026-03-20")

        edit_inactive = self.client.patch(
            f"/api/periods/{p2_id}/",
            {"name": "AY 2026-27 Updated", "end_date": "2027-03-25"},
            format="json",
        )
        self.assertEqual(edit_inactive.status_code, 200)
        self.assertEqual(edit_inactive.data["name"], "AY 2026-27 Updated")

        # 5. Approve policy for period 2 and activate period 2 -> resolves effective policy automatically
        draft_p2 = self.client.post(
            "/api/policies/",
            {"period": p2_id, "rules": self.rules},
            format="json",
        )
        self.assertEqual(draft_p2.status_code, 201)
        approved_p2 = self.client.post(f"/api/policies/{draft_p2.data['id']}/approve/")
        self.assertEqual(approved_p2.status_code, 200)

        act_p2 = self.client.post(f"/api/periods/{p2_id}/activate/")
        self.assertEqual(act_p2.status_code, 200)
        self.assertTrue(act_p2.data["is_active"])
        self.assertEqual(act_p2.data["effective_policy_id"], approved_p2.data["id"])
        self.assertEqual(act_p2.data["effective_policy_version"], 1)
        self.assertFalse(AppraisalPeriod.objects.get(pk=p1_id).is_active)

        # 6. Safe deletion of unused period (p1 has 0 submissions and 0 policies)
        del_p1 = self.client.delete(f"/api/periods/{p1_id}/")
        self.assertEqual(del_p1.status_code, 200)
        self.assertEqual(del_p1.data["action"], "deleted")
        self.assertFalse(AppraisalPeriod.objects.filter(pk=p1_id).exists())

        # 7. Active period p2 (with submission & policy) requires replacement or explicit confirmation
        Activity.objects.create(
            faculty=self.faculty,
            category="PUBLICATION",
            title="PM Paper",
            activity_date=date(2026, 8, 10),
            verification_status=Activity.Verification.VERIFIED,
        )
        self.client.force_authenticate(self.faculty)
        sub_res = self.client.post("/api/submissions/submit/", {"faculty_statement": "Preserve me"}, format="json")
        self.assertEqual(sub_res.status_code, 201)

        self.client.force_authenticate(self.admin)
        p3_res = self.client.post(
            "/api/periods/",
            {"name": "AY 2027-28", "start_date": "2027-04-01", "end_date": "2028-03-31", "is_active": False},
            format="json",
        )
        self.assertEqual(p3_res.status_code, 201)
        p3_id = p3_res.data["id"]

        blocked_active_del = self.client.delete(f"/api/periods/{p2_id}/", format="json")
        self.assertEqual(blocked_active_del.status_code, 400)

        # Archiving active referenced period p2 with replacement p3 preserves submission/policy and activates p3
        archive_p2 = self.client.delete(
            f"/api/periods/{p2_id}/",
            {"replacement_period": p3_id},
            format="json",
        )
        self.assertEqual(archive_p2.status_code, 200)
        self.assertEqual(archive_p2.data["action"], "archived")
        p2_obj = AppraisalPeriod.objects.get(pk=p2_id)
        p3_obj = AppraisalPeriod.objects.get(pk=p3_id)
        self.assertTrue(p2_obj.is_archived)
        self.assertIsNotNone(p2_obj.archived_at)
        self.assertFalse(p2_obj.is_active)
        self.assertTrue(p3_obj.is_active)
        self.assertTrue(AppraisalPolicy.objects.filter(pk=approved_p2.data["id"]).exists())
        self.assertEqual(str(AppraisalSubmission.objects.get(pk=sub_res.data["id"]).total_score), "6.00")

        # Archived period cannot be activated or deleted a second time
        self.assertEqual(self.client.post(f"/api/periods/{p2_id}/activate/").status_code, 400)
        self.assertEqual(self.client.delete(f"/api/periods/{p2_id}/", format="json").status_code, 400)

        # Deleting active unused p3 without replacement requires explicit confirm_no_active_period=True
        self.assertEqual(self.client.delete(f"/api/periods/{p3_id}/", format="json").status_code, 400)
        confirm_del_p3 = self.client.delete(
            f"/api/periods/{p3_id}/",
            {"confirm_no_active_period": True},
            format="json",
        )
        self.assertEqual(confirm_del_p3.status_code, 200)
        self.assertEqual(confirm_del_p3.data["action"], "deleted")
        self.assertEqual(AppraisalPeriod.objects.filter(is_active=True).count(), 0)


class ProductionHardeningTests(APITestCase):
    def setUp(self):
        self.faculty = User.objects.create_user(
            username="prod_fac",
            password="StrongPassword-123!",
            role=User.Role.FACULTY,
            department="Computer Science",
            employee_code="PF001",
            email="prod_fac@example.edu",
            email_verified=True,
        )
        self.admin = User.objects.create_user(
            username="prod_adm",
            password="StrongPassword-123!",
            role=User.Role.ADMIN,
            employee_code="PA001",
            email="prod_adm@example.edu",
            email_verified=True,
        )
        self.period = AppraisalPeriod.objects.create(
            name="AY 2026-27",
            start_date=date(2026, 4, 1),
            end_date=date(2027, 3, 31),
            is_active=True,
        )
        rules = {
            cat: {"points_per_item": 5, "max_points": 20, "is_enabled": True}
            for cat, _ in Activity.Category.choices
        }
        policy = AppraisalPolicy.objects.create(
            period=self.period,
            version=1,
            rules=rules,
            status=AppraisalPolicy.Status.APPROVED,
            is_active=True,
            approved_by=self.admin,
            approved_at=timezone.now(),
            activated_at=timezone.now(),
        )
        self.submission = AppraisalSubmission.objects.create(
            faculty=self.faculty,
            period=self.period,
            policy=policy,
            status=AppraisalSubmission.Status.SUBMITTED,
            total_score=0,
        )

    def test_external_research_endpoints_validate_inputs_and_do_not_leak_exception_text(self):
        import requests as py_requests

        self.client.force_authenticate(self.faculty)

        bad_orcid = self.client.get("/api/research/orcid/profile/", {"orcid_id": "../admin/secret"})
        self.assertEqual(bad_orcid.status_code, 400)
        self.assertIn("ORCID iD", bad_orcid.data["detail"])

        bad_doi = self.client.post("/api/research/crossref/import/", {"doi": "javascript:alert(1)"}, format="json")
        self.assertEqual(bad_doi.status_code, 400)
        self.assertIn("valid DOI", bad_doi.data["detail"])

        with patch("core.views.requests.get", side_effect=py_requests.Timeout("internal host timeout 10.0.0.5")):
            orcid_search = self.client.get("/api/research/orcid/search/", {"q": "machine learning"})
            self.assertEqual(orcid_search.status_code, 502)
            self.assertNotIn("error", orcid_search.data)
            self.assertNotIn("10.0.0.5", str(orcid_search.data))

            orcid_profile = self.client.get("/api/research/orcid/profile/", {"orcid_id": "0000-0002-1825-0097"})
            self.assertEqual(orcid_profile.status_code, 502)
            self.assertNotIn("error", orcid_profile.data)
            self.assertNotIn("10.0.0.5", str(orcid_profile.data))

            crossref_search = self.client.get("/api/research/crossref/", {"q": "neural"})
            self.assertEqual(crossref_search.status_code, 502)
            self.assertNotIn("error", crossref_search.data)
            self.assertNotIn("10.0.0.5", str(crossref_search.data))

            crossref_import = self.client.post(
                "/api/research/crossref/import/",
                {"doi": "10.1000/test.doi"},
                format="json",
            )
            self.assertEqual(crossref_import.status_code, 400)
            self.assertNotIn("error", crossref_import.data)
            self.assertNotIn("10.0.0.5", str(crossref_import.data))

    def test_sensitive_export_endpoints_include_no_store_and_nosniff_headers(self):
        self.client.force_authenticate(self.faculty)
        export_res = self.client.get("/api/auth/me/export/")
        self.assertEqual(export_res.status_code, 200)
        self.assertEqual(export_res["Cache-Control"], "private, no-store")
        self.assertEqual(export_res["X-Content-Type-Options"], "nosniff")

        sub_pdf = self.client.get(f"/api/submissions/{self.submission.pk}/pdf/")
        self.assertEqual(sub_pdf.status_code, 200)
        self.assertEqual(sub_pdf["Cache-Control"], "private, no-store")
        self.assertEqual(sub_pdf["X-Content-Type-Options"], "nosniff")

        self.client.force_authenticate(self.admin)
        csv_res = self.client.get("/api/submissions/export_csv/")
        self.assertEqual(csv_res.status_code, 200)
        self.assertEqual(csv_res["Cache-Control"], "private, no-store")
        self.assertEqual(csv_res["X-Content-Type-Options"], "nosniff")

        cons_pdf = self.client.get("/api/submissions/consolidated_pdf/")
        self.assertEqual(cons_pdf.status_code, 200)
        self.assertEqual(cons_pdf["Cache-Control"], "private, no-store")
        self.assertEqual(cons_pdf["X-Content-Type-Options"], "nosniff")

    def test_logout_blacklists_refresh_token(self):
        token_res = self.client.post(
            "/api/auth/token/",
            {"username": "prod_fac", "password": "StrongPassword-123!"},
            format="json",
        )
        self.assertEqual(token_res.status_code, 200)
        access = token_res.data["access"]
        refresh = token_res.data["refresh"]

        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")
        logout_res = self.client.post("/api/auth/logout/", {"refresh": refresh}, format="json")
        self.assertEqual(logout_res.status_code, 200)

        self.client.credentials()
        refresh_after = self.client.post("/api/auth/token/refresh/", {"refresh": refresh}, format="json")
        self.assertEqual(refresh_after.status_code, 401)
