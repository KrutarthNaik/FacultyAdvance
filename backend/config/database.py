from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from django.core.exceptions import ImproperlyConfigured


_SUPPORTED_SCHEMES = {
    "postgres",
    "postgresql",
    "postgresql+psycopg",
}
_SUPPORTED_QUERY_OPTIONS = {
    "application_name",
    "channel_binding",
    "connect_timeout",
    "sslcert",
    "sslkey",
    "sslmode",
    "sslrootcert",
    "target_session_attrs",
}
_SUPPORTED_SSL_MODES = {
    "disable",
    "allow",
    "prefer",
    "require",
    "verify-ca",
    "verify-full",
}
_SUPPORTED_CHANNEL_BINDINGS = {
    "disable",
    "prefer",
    "require",
}
_POSTGRES_ENGINE_ALIASES = {
    "postgres",
    "postgresql",
    "django.db.backends.postgresql",
}
_SQLITE_ENGINE_ALIASES = {
    "sqlite",
    "sqlite3",
    "django.db.backends.sqlite3",
}


def build_database_config(
    database_url="",
    sqlite_path="db.sqlite3",
    debug=True,
    conn_max_age=0,
    conn_health_checks=None,
    *,
    db_engine="",
    db_name="",
    db_user="",
    db_password="",
    db_host="",
    db_port="",
    db_sslmode="",
    db_sslrootcert="",
    db_sslcert="",
    db_sslkey="",
    db_connect_timeout="",
    db_application_name="",
):
    if conn_max_age < 0:
        raise ImproperlyConfigured("DATABASE_CONN_MAX_AGE cannot be negative.")

    cleaned_url = (database_url or "").strip()
    if cleaned_url:
        return _postgres_url_config(
            cleaned_url,
            conn_max_age=conn_max_age,
            conn_health_checks=conn_health_checks,
            debug=debug,
        )

    cleaned_engine = (db_engine or "").strip().lower()
    has_discrete_pg = bool(
        cleaned_engine in _POSTGRES_ENGINE_ALIASES
        or (not cleaned_engine and ((db_host or "").strip() or (db_name or "").strip()))
    )
    if cleaned_engine and cleaned_engine not in (_POSTGRES_ENGINE_ALIASES | _SQLITE_ENGINE_ALIASES):
        raise ImproperlyConfigured(
            "DB_ENGINE must specify sqlite3 (development only) or postgresql."
        )

    if has_discrete_pg:
        return _discrete_postgres_config(
            db_name=db_name,
            db_user=db_user,
            db_password=db_password,
            db_host=db_host,
            db_port=db_port,
            db_sslmode=db_sslmode,
            db_sslrootcert=db_sslrootcert,
            db_sslcert=db_sslcert,
            db_sslkey=db_sslkey,
            db_connect_timeout=db_connect_timeout,
            db_application_name=db_application_name,
            conn_max_age=conn_max_age,
            conn_health_checks=conn_health_checks,
            debug=debug,
        )

    if not debug:
        raise ImproperlyConfigured(
            "DATABASE_URL must configure PostgreSQL when DEBUG is disabled."
        )
    return {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": Path(sqlite_path),
    }


def _validate_and_finalize_options(options, *, debug, source_label):
    if options.get("sslmode") and options["sslmode"] not in _SUPPORTED_SSL_MODES:
        raise ImproperlyConfigured(f"{source_label} has an unsupported sslmode.")
    if not debug and options.get("sslmode") != "verify-full":
        raise ImproperlyConfigured(
            f"Production {source_label} must explicitly set sslmode=verify-full."
        )
    if options.get("channel_binding") and options["channel_binding"] not in _SUPPORTED_CHANNEL_BINDINGS:
        raise ImproperlyConfigured(f"{source_label} has an unsupported channel_binding.")
    if "connect_timeout" in options:
        try:
            timeout = int(options["connect_timeout"])
        except (TypeError, ValueError):
            raise ImproperlyConfigured(
                f"{source_label} connect_timeout must be a positive integer."
            ) from None
        if timeout < 1:
            raise ImproperlyConfigured(
                f"{source_label} connect_timeout must be a positive integer."
            )
        options["connect_timeout"] = timeout
    return options


def _postgres_url_config(database_url, *, conn_max_age, conn_health_checks, debug):
    try:
        parsed = urlsplit(database_url)
        port = parsed.port
    except ValueError:
        raise ImproperlyConfigured(
            "DATABASE_URL is not a valid PostgreSQL connection URL."
        ) from None

    if parsed.scheme not in _SUPPORTED_SCHEMES:
        raise ImproperlyConfigured(
            "DATABASE_URL must use the postgres, postgresql, or postgresql+psycopg scheme."
        )
    if not parsed.hostname or not parsed.path.strip("/"):
        raise ImproperlyConfigured(
            "DATABASE_URL must include a database name and hostname."
        )

    query = parse_qs(parsed.query, keep_blank_values=True)
    unsupported_options = set(query) - _SUPPORTED_QUERY_OPTIONS
    if unsupported_options:
        raise ImproperlyConfigured(
            "DATABASE_URL contains unsupported query options: "
            + ", ".join(sorted(unsupported_options))
        )
    if any(len(values) != 1 for values in query.values()):
        raise ImproperlyConfigured("DATABASE_URL query options cannot be repeated.")

    options = _validate_and_finalize_options(
        {name: values[0] for name, values in query.items()},
        debug=debug,
        source_label="DATABASE_URL",
    )

    database_config = {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": unquote(parsed.path.lstrip("/")),
        "USER": unquote(parsed.username or ""),
        "PASSWORD": unquote(parsed.password or ""),
        "HOST": parsed.hostname,
        "PORT": str(port or ""),
        "CONN_MAX_AGE": conn_max_age,
        "CONN_HEALTH_CHECKS": bool(conn_max_age > 0) if conn_health_checks is None else bool(conn_health_checks),
    }
    if options:
        database_config["OPTIONS"] = options
    return database_config


def _discrete_postgres_config(
    *,
    db_name,
    db_user,
    db_password,
    db_host,
    db_port,
    db_sslmode,
    db_sslrootcert,
    db_sslcert,
    db_sslkey,
    db_connect_timeout,
    db_application_name,
    conn_max_age,
    conn_health_checks,
    debug,
):
    cleaned_name = (db_name or "").strip()
    cleaned_host = (db_host or "").strip()
    if not cleaned_name or not cleaned_host:
        raise ImproperlyConfigured(
            "PostgreSQL configuration requires both DB_NAME and DB_HOST when DATABASE_URL is not set."
        )

    cleaned_port = str(db_port or "").strip()
    if cleaned_port:
        try:
            port_num = int(cleaned_port)
        except ValueError:
            raise ImproperlyConfigured("DB_PORT must be a valid TCP port number.") from None
        if port_num < 1 or port_num > 65535:
            raise ImproperlyConfigured("DB_PORT must be between 1 and 65535.")

    raw_options = {}
    if (db_sslmode or "").strip():
        raw_options["sslmode"] = db_sslmode.strip()
    if (db_sslrootcert or "").strip():
        raw_options["sslrootcert"] = db_sslrootcert.strip()
    if (db_sslcert or "").strip():
        raw_options["sslcert"] = db_sslcert.strip()
    if (db_sslkey or "").strip():
        raw_options["sslkey"] = db_sslkey.strip()
    if str(db_connect_timeout or "").strip():
        raw_options["connect_timeout"] = str(db_connect_timeout).strip()
    if (db_application_name or "").strip():
        raw_options["application_name"] = db_application_name.strip()

    options = _validate_and_finalize_options(
        raw_options,
        debug=debug,
        source_label="DB_SSLMODE / PostgreSQL configuration",
    )

    database_config = {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": cleaned_name,
        "USER": (db_user or "").strip(),
        "PASSWORD": db_password or "",
        "HOST": cleaned_host,
        "PORT": cleaned_port or "5432",
        "CONN_MAX_AGE": conn_max_age,
        "CONN_HEALTH_CHECKS": bool(conn_max_age > 0) if conn_health_checks is None else bool(conn_health_checks),
    }
    if options:
        database_config["OPTIONS"] = options
    return database_config
