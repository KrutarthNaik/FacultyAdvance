# Production Configuration Checklist — FacultyAdvance

Use this checklist before deploying FacultyAdvance with `DEBUG=False`. Never commit real secrets, `.env` files, or production credentials to source control.

## 1. Core Django & Secrets
- [ ] `DEBUG=False`
- [ ] `SECRET_KEY` set via environment variable to a cryptographically random value of **at least 50 characters** (the development default is rejected when `DEBUG=False`).
- [ ] `ALLOWED_HOSTS` set to the exact production domain(s) (no `*` wildcard).

## 2. HTTPS, CORS & CSRF
- [ ] `FRONTEND_ORIGINS` (or `FRONTEND_ORIGIN`) uses `https://` only.
- [ ] `CSRF_TRUSTED_ORIGINS` uses `https://` only.
- [ ] `TRUST_PROXY_SSL_HEADER=True` when running behind a TLS-terminating reverse proxy or Vercel.
- [ ] `SECURE_SSL_REDIRECT`, `SESSION_COOKIE_SECURE`, `CSRF_COOKIE_SECURE`, and `SECURE_HSTS_SECONDS` (1 year) are enabled automatically when `DEBUG=False`.

## 3. Database (PostgreSQL)
- [ ] `DATABASE_URL` (or `DB_*` variables) configured for PostgreSQL with `sslmode=verify-full`.
- [ ] `DATABASE_CONN_MAX_AGE` reviewed for your worker/pooling setup (`DATABASE_CONN_HEALTH_CHECKS` enables automatically when `> 0`).
- [ ] `python manage.py migrate` executed against the target database.

## 4. Evidence Uploads & Private File Storage
- [ ] `USE_S3_STORAGE=True` with a **private** bucket (public access blocked, encryption enabled) and `AWS_STORAGE_BUCKET_NAME`, `AWS_S3_REGION_NAME`, and credentials/workload identity configured.
- [ ] `/media/` is not publicly mounted; all evidence previews and downloads go through authenticated `/api/evidence/{id}/preview/` and `/api/evidence/{id}/download/` endpoints.
- [ ] `EVIDENCE_UPLOAD_MAX_BYTES` set appropriately (`4 MiB` max on Vercel Functions; `10 MiB` default elsewhere).

## 5. Authentication, Password Reset & Throttling
- [ ] `PUBLIC_REGISTRATION_ENABLED=False` in production unless institutional self-registration is intended.
- [ ] `EMAIL_BACKEND`, `DEFAULT_FROM_EMAIL`, and SMTP credentials configured (console backend is rejected when `DEBUG=False`).
- [ ] `PASSWORD_RESET_FRONTEND_URL` and `EMAIL_VERIFICATION_FRONTEND_URL` set to `https://` URLs.
- [ ] API throttling rates reviewed (`API_ANON_RATE`, `API_USER_RATE`, `AUTH_RATE`, `REGISTRATION_RATE`, `EMAIL_ACTION_RATE`) and `REDIS_URL` (`rediss://`) configured for shared rate-limit state on multi-instance/serverless deployments.

## 6. Pre-Launch Verification
- [ ] Run `python manage.py check --deploy` with production environment variables set.
- [ ] Run `python manage.py test` and verify `/api/health/` returns `{"status": "ok"}`.
