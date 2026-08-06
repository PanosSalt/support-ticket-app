"""Database connectivity for the support ticket app.

Lakebase (Databricks Postgres) does not use a fixed password.  Identities
authenticate with an OAuth credential that expires after 60 minutes, so the
password cannot be read once at import time -- it has to be minted for every new
physical connection.  The ``do_connect`` hook below does exactly that, and is the
SQLAlchemy equivalent of the custom ``psycopg.Connection`` subclass shown in the
Databricks Apps documentation.

Two Lakebase flavors exist and they expose different SDK calls:

* Lakebase Autoscaling (projects) -- set ``ENDPOINT_NAME`` to the compute resource
  name, e.g. ``projects/<p>/branches/<b>/endpoints/<e>``.
* Lakebase database instance     -- set ``DB_INSTANCE_NAME`` to the instance name.

Whichever variable is present decides how the credential is generated.  If neither
is set, a plain ``PGPASSWORD``/``DB_PASSWORD`` is used so the app can run against a
local Postgres during development.
"""

from __future__ import annotations

import os
import threading
import time
import uuid
from contextlib import contextmanager

from sqlalchemy import URL, create_engine, event
from sqlalchemy.orm import sessionmaker

# Lakebase credentials live for 60 minutes.  Refresh well before that so a token
# minted just before the boundary is still valid when the connection is opened.
_TOKEN_TTL_SECONDS = 50 * 60

_token_lock = threading.Lock()
_cached_token: str | None = None
_token_expires_at: float = 0.0

_engine = None
_engine_lock = threading.Lock()

_SessionLocal = None


def _env(*names: str, default: str | None = None, required: bool = False) -> str | None:
    """First non-empty value among ``names``.

    Databricks Apps and the Lakebase "Connect" modal both use the standard ``PG*``
    names; the ``DB_*`` aliases are accepted so a local ``.env`` can use either.
    """
    for name in names:
        value = os.environ.get(name)
        if value:
            return value
    if required:
        raise RuntimeError(
            "Missing required environment variable. Set one of: " + ", ".join(names)
        )
    return default


def _generate_token() -> str:
    """Mint a fresh Lakebase OAuth credential for the current identity.

    Deployed, the current identity is the app's service principal.  Locally it is
    whoever ran ``databricks auth login``.  The code path is identical.
    """
    endpoint_name = _env("ENDPOINT_NAME")
    instance_name = _env("DB_INSTANCE_NAME", "PGINSTANCE")

    if not endpoint_name and not instance_name:
        static_password = _env("PGPASSWORD", "DB_PASSWORD")
        if static_password:
            return static_password
        raise RuntimeError(
            "No database credential source configured. Set ENDPOINT_NAME (Lakebase "
            "Autoscaling), DB_INSTANCE_NAME (Lakebase database instance), or "
            "PGPASSWORD (plain Postgres)."
        )

    from databricks.sdk import WorkspaceClient

    workspace = WorkspaceClient()

    if endpoint_name:
        credential = workspace.postgres.generate_database_credential(
            endpoint=endpoint_name
        )
    else:
        credential = workspace.database.generate_database_credential(
            request_id=str(uuid.uuid4()),
            instance_names=[instance_name],
        )

    return credential.token


def _get_token() -> str:
    """Cached wrapper around :func:`_generate_token`.

    Without the cache every new pooled connection would hit the control plane.
    The lock keeps concurrent Streamlit sessions from minting duplicates.
    """
    global _cached_token, _token_expires_at

    now = time.monotonic()
    if _cached_token and now < _token_expires_at:
        return _cached_token

    with _token_lock:
        # Re-check: another thread may have refreshed while we waited.
        now = time.monotonic()
        if _cached_token and now < _token_expires_at:
            return _cached_token

        _cached_token = _generate_token()
        _token_expires_at = now + _TOKEN_TTL_SECONDS

    return _cached_token


def _build_url() -> URL:
    """Connection URL with no password -- the token is injected per connection."""
    return URL.create(
        drivername="postgresql+psycopg",
        username=_env("PGUSER", "DB_USER", required=True),
        host=_env("PGHOST", "DB_HOST", required=True),
        port=int(_env("PGPORT", "DB_PORT", default="5432")),
        database=_env("PGDATABASE", "DB_NAME", required=True),
        query={"sslmode": _env("PGSSLMODE", "DB_SSLMODE", default="require")},
    )


def get_engine():
    """Lazily built process-wide engine.

    Built on first use rather than at import so that importing :mod:`crud` or
    :mod:`models` does not require a configured environment.
    """
    global _engine

    if _engine is not None:
        return _engine

    with _engine_lock:
        if _engine is not None:
            return _engine

        engine = create_engine(
            _build_url(),
            pool_pre_ping=True,
            pool_size=5,
            max_overflow=5,
            future=True,
        )

        @event.listens_for(engine, "do_connect")
        def _inject_oauth_token(dialect, conn_rec, cargs, cparams):
            # Fires for every new physical connection, never for one checked out
            # of the pool.  Existing connections are unaffected by token expiry:
            # Postgres authenticates only at connect time.
            cparams["password"] = _get_token()
            return None

        _engine = engine

    return _engine


def get_session():
    """A new ORM session.  Prefer :func:`session_scope` for anything that writes."""
    global _SessionLocal

    if _SessionLocal is None:
        _SessionLocal = sessionmaker(
            bind=get_engine(),
            autoflush=False,
            autocommit=False,
            # Streamlit renders ORM objects after the session closes; without this
            # every attribute access would raise DetachedInstanceError.
            expire_on_commit=False,
        )

    return _SessionLocal()


@contextmanager
def session_scope():
    """Transaction boundary: commit on success, roll back on failure, always close.

    The rollback matters -- a failed statement leaves the connection in an aborted
    transaction, and returning it to the pool in that state breaks the next caller.
    """
    session = get_session()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def reset_token_cache() -> None:
    """Drop the cached credential so the next connection mints a fresh one."""
    global _cached_token, _token_expires_at

    with _token_lock:
        _cached_token = None
        _token_expires_at = 0.0
