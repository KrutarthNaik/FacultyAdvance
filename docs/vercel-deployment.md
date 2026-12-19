# Deploy FacultyAdvance on Vercel

FacultyAdvance supports **single-project Vercel Services (Beta, recommended)** using the repository root [vercel.json](../vercel.json), which builds and deploys both the Vite frontend (`frontend/`) and Django backend (`backend/`) together on a single HTTPS domain (compatible with Hobby and Pro plans). An optional two-project layout (`frontend/` and `backend/` as separate Vercel projects) also remains supported using `frontend/vercel.json`.

This repository does not contain service credentials or an institutional domain; those must be created and configured in the provider dashboards.

Vercel runs Django as a Python Function. Its filesystem is ephemeral, so the
production configuration below requires managed PostgreSQL, Redis and private
S3-compatible storage. The Django app must not use local SQLite or local media
for deployed data. The backend pins Python 3.12 and uses Vercel's native Django
WSGI detection; the Dockerfile is for container hosting and is not used by the
Vercel Function runtime.

## 1. Provision persistent services

Create:

- A managed PostgreSQL database with TLS and a connection string that uses
  `sslmode=verify-full`. Prefer the database provider's serverless/pooler URL
  for function deployments. The project validates this TLS mode.
- A managed Redis-compatible cache. Django REST Framework throttling uses this
  shared cache; use its TLS `rediss://` connection URL. Per-process memory
  caches are not reliable across serverless instances.
- A private S3-compatible bucket with public access blocked, encryption, and
  lifecycle/backups approved by the institution.
- An approved production email service and sender domain.

Never put credentials in the repository or the frontend `VITE_*` variables.
Add backend secrets through the Vercel backend project's Environment Variables.

## 2. Single-project Vercel Services setup (recommended)

Import the repository into Vercel and leave **Root Directory** at the repository root (`.`). Vercel reads [vercel.json](../vercel.json) to configure both services:
- **`frontend`** (`root: "frontend"`, `framework: "vite"`, `outputDirectory: "dist"`, SPA rewrite to `/index.html`)
- **`backend`** (`root: "backend"`, `framework: "django"`)

Top-level rewrites send `/api`, `/api/*`, `/django-admin`, `/django-admin/*`, and `/static/*` to Django and all remaining paths to the Vite SPA. Security headers (`X-Content-Type-Options`, `Referrer-Policy`, `X-Frame-Options`, `Strict-Transport-Security`, `Permissions-Policy`) are applied at the top level.

Add the **required** environment variables below in **Vercel Project Settings -> Environment Variables**:

| Variable | Value |
|---|---|
| `DEBUG` | `False` |
| `VERCEL` | Set automatically by Vercel (`1`); do not set manually |
| `SECRET_KEY` | At least 50 random characters, stored as a Secret |
| `DATABASE_URL` | Managed PostgreSQL URL with `sslmode=verify-full` (Secret) |
| `DATABASE_CONN_MAX_AGE` | `0` unless the selected managed pooler recommends otherwise |
| `REDIS_URL` | TLS Redis URL using `rediss://` (Secret) |
| `USE_S3_STORAGE` | `True` |
| `AWS_STORAGE_BUCKET_NAME` | Private bucket name |
| `AWS_S3_REGION_NAME` | Bucket region |
| `AWS_S3_ENDPOINT_URL` | Optional HTTPS endpoint URL for Cloudflare R2 / Backblaze B2 / MinIO |
| `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` | Storage credentials (Secrets), or provider workload identity |
| `EMAIL_BACKEND` | Approved Django email backend (`django.core.mail.backends.smtp.EmailBackend`) |
| `DEFAULT_FROM_EMAIL` | Verified sender address |
| `EMAIL_HOST` / `EMAIL_PORT` | SMTP host and port when using Django's SMTP backend |
| `EMAIL_HOST_USER` / `EMAIL_HOST_PASSWORD` | SMTP credentials (Secrets) when required by the provider |
| `EMAIL_USE_TLS` / `EMAIL_USE_SSL` | Enable the provider's required transport security (never both) |
| `EMAIL_TIMEOUT` | `10` (prevents hung serverless invocations if SMTP stalls) |
| `PUBLIC_REGISTRATION_ENABLED` | `False` unless institution explicitly approves self-registration |

On single-project Vercel Services, the following **auto-derive from Vercel's injected HTTPS hostnames** (`VERCEL_PROJECT_PRODUCTION_URL`, `VERCEL_BRANCH_URL`, `VERCEL_URL`) and only need to be set explicitly when attaching custom domains or deploying as two separate projects:
- `TRUST_PROXY_SSL_HEADER` (defaults to `True` when `VERCEL=1`)
- `ALLOWED_HOSTS`, `FRONTEND_ORIGINS`, `CSRF_TRUSTED_ORIGINS`
- `PASSWORD_RESET_FRONTEND_URL` (`https://<domain>/reset-password`)
- `EMAIL_VERIFICATION_FRONTEND_URL` (`https://<domain>/verify-email`)
- `GOOGLE_SSO_REDIRECT_URI` / `GOOGLE_SSO_FRONTEND_CALLBACK` (when Google SSO is configured)
- `VITE_API_URL` (leave unset or set to `/api/` for same-origin calls) and `VITE_EVIDENCE_UPLOAD_MAX_MB` (defaults to `4` on Vercel)

The backend refuses to start on Vercel with `DEBUG=True`, without `TRUST_PROXY_SSL_HEADER=True`, or without a TLS Redis URL. `DEBUG=False` also requires production PostgreSQL, an explicit email backend/sender and private S3 storage, so configure these before the first deployment build. Select a Function region close to the PostgreSQL provider to reduce database latency.

Vercel Functions default to 4.5 MB request and response bodies. A 20 MiB request
limit is available in public beta for Python functions with Fluid Compute and
Performance 4 GB memory enabled. This app keeps the safer default: evidence
uploads are limited to 4 MiB with multipart overhead margin. Keep
`EVIDENCE_UPLOAD_MAX_BYTES` at or below `4194304`; larger uploads require the
beta configuration or a direct-to-object-storage upload flow.

## 3. Migrate schema and provision users

Do not run schema migrations from each serverless request. Before sending
traffic to a deployment, execute migrations once against the configured
database using a trusted operator environment with the backend's production
environment variables:

```powershell
python manage.py migrate --noinput
python manage.py check --deploy
```

Run these commands once from a trusted operator machine or CI job configured
with the exact backend environment variables and the production database URL.
Do not run them during every Function invocation. Use the same `requirements`
environment and Python 3.12 runtime as the deployed backend.

The current deployment policy deliberately leaves HSTS subdomain inclusion and
browser preload disabled because it cannot assert that every subdomain is
HTTPS-only. Django may report `security.W005` and `security.W021`; review them
against the institution's domain policy rather than enabling preload blindly.

Use the approved, rehearsed SQLite-to-PostgreSQL process if transferring real
records; `migrate` only creates the schema and does not copy local data.
Provision an administrator securely, then create approved policy versions.
Do not run `seed_demo` in production.

## 4. Optional separate two-project deployment

If you prefer independent frontend and backend deployments instead of Vercel Services, create two Vercel projects pointing to the same repository:
- **Backend project**: Root Directory `backend`, plus explicit `ALLOWED_HOSTS`, `FRONTEND_ORIGINS`, `CSRF_TRUSTED_ORIGINS`, `TRUST_PROXY_SSL_HEADER=True`, `PASSWORD_RESET_FRONTEND_URL`, and `EMAIL_VERIFICATION_FRONTEND_URL`.
- **Frontend project**: Root Directory `frontend`, Framework `Vite`, Build `npm run build`, Output `dist` (uses `frontend/vercel.json`), with:

| Variable | Value |
|---|---|
| `VITE_API_URL` | `https://<backend-domain>/api/` |
| `VITE_EVIDENCE_UPLOAD_MAX_MB` | `4` |

### Optional Google Workspace sign-in

Google SSO supports existing accounts only. In Google Cloud, create a Web
OAuth client and register `https://<app-or-backend-domain>/api/auth/google/callback/`
as an authorized redirect URI. Set `GOOGLE_SSO_CLIENT_ID`,
`GOOGLE_SSO_CLIENT_SECRET`, and `GOOGLE_SSO_WORKSPACE_DOMAIN` on Vercel (and set
`GOOGLE_SSO_REDIRECT_URI` / `GOOGLE_SSO_FRONTEND_CALLBACK` explicitly when using
custom domains or two separate projects). Keep the client secret server-side only.
SSO matches a verified Google Workspace email to exactly one active existing
account; it does not provision accounts or assign institutional roles/departments.

On Vercel builds, `vite.config.js` allows empty or relative `/api/` values for
same-origin Vercel Services, and rejects non-HTTPS or localhost explicit URLs.
After changing `VITE_*` variables, redeploy because Vite embeds them at build time.

## 5. Deployment order, monitoring & rollback

### Recommended deployment order (Single-project Vercel Services)
1. Provision managed PostgreSQL (`sslmode=verify-full`), TLS Redis (`rediss://`), private S3 bucket, and SMTP credentials.
2. Import the repository into Vercel with Root Directory `.` (reads root `vercel.json`), configure the required environment variables above, and deploy.
3. From a trusted operator shell/CI with the production env vars set, run:
   `python manage.py migrate --noinput` and `python manage.py check --deploy`, then create the initial verified administrator account via `createsuperuser` or provisioning script.
4. If attaching a custom domain or enabling Google SSO, add the exact custom domain to `ALLOWED_HOSTS`, `FRONTEND_ORIGINS`, `CSRF_TRUSTED_ORIGINS`, and callback URLs (`PASSWORD_RESET_FRONTEND_URL`, `EMAIL_VERIFICATION_FRONTEND_URL`, `GOOGLE_SSO_*`), then redeploy.

### Verify deployment

After deploy:

1. Visit `https://<backend-domain>/api/health/`; expect `200` and `{"status":"ok"}`.
2. Check the frontend login screen and API sign-in request in browser developer
   tools; verify there are no CORS, CSRF, or mixed-content errors.
3. Test email verification and reset delivery, account provisioning, policy
   creation/approval, a small evidence upload/download (`<= 4 MiB`), and a PDF report.
4. Confirm uploaded objects remain available after a new deployment, and verify
   that bucket objects are not publicly readable.
5. Test the production configuration with `python manage.py check --deploy`.

### Monitoring, backups & rollback
- **Vercel Logs**: Inspect backend errors (`core`, `django.request`, `django.security` emitted via stdout/stderr) in **Vercel Dashboard -> Backend Project -> Logs** or with `vercel logs <deployment-url>` via Vercel CLI.
- **Database Backups**: Enable automated point-in-time recovery (PITR) or scheduled `pg_dump --format=custom --no-owner` snapshots before running any schema migration; periodically test restores into a staging branch.
- **Rollback**: Use **Vercel Dashboard -> Deployments -> Instant Rollback** on the affected frontend or backend project to revert code within seconds. Always author backwards-compatible, additive Django migrations so an instant code rollback does not break against newly migrated PostgreSQL columns.
- **Vercel Serverless Limitations & Container Alternative**:
  - **Payload Size**: Vercel Functions enforce a 4.5 MB request/response body cap (`EVIDENCE_UPLOAD_MAX_BYTES` defaults to 4 MiB).
  - **Malware Scanning**: ClamAV (`MALWARE_SCANNER=clamd|clamscan`) cannot run inside Vercel Python Functions and defaults to `disabled`. If 10 MB+ direct uploads or inline ClamAV scanning are mandatory, deploy the `backend/Dockerfile` to a container platform (Google Cloud Run, Render, Railway, or Fly.io) alongside the Vercel Vite frontend.

Vercel can host the frontend and Django Function, but this guide does not
provision external services, transfer production data, select institutional
SSO/scoring/retention policies, or constitute production acceptance testing.

## References

- [Vercel Services (Beta)](https://vercel.com/docs/services)
- [Vercel Django deployment](https://vercel.com/docs/frameworks/full-stack/django)
- [Vite on Vercel](https://vercel.com/docs/frameworks/frontend/vite)
- [Vercel Function limits](https://vercel.com/docs/functions/limitations)
