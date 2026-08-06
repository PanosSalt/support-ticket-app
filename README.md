# Support Ticket App

A Streamlit support-desk application running as a Databricks App, reading and
writing an existing Lakebase (Databricks Postgres) schema through SQLAlchemy.

The app issues **no DDL** — `support_app.tickets` and `support_app.ticket_messages`
are expected to already exist and already hold data.

## Layout

| File | Responsibility |
|---|---|
| `app.py` | Streamlit UI: metrics, filters, ticket table, detail panel, forms |
| `db.py` | Engine, OAuth token rotation, transaction scope |
| `models.py` | ORM mapping onto the existing `support_app` tables |
| `crud.py` | Queries and mutations; no transaction control |
| `app.yaml` | Databricks Apps manifest |

## How authentication works

Lakebase identities don't have fixed passwords. They authenticate with an OAuth
credential minted by the Databricks SDK that **expires after 60 minutes**, so the
password can't be read once at startup.

`db.py` registers a SQLAlchemy `do_connect` listener that injects a freshly minted
token as the password on every *new physical connection*. Connections already in
the pool are untouched, which is correct — Postgres authenticates only at connect
time, so an open connection stays valid past token expiry. Tokens are cached for 50
minutes so a busy pool doesn't hammer the control plane.

Deployed, the identity is the app's service principal. Locally it's whoever ran
`databricks auth login`. Same code path, different identity.

Two Lakebase flavors are supported, selected by which variable is set:

| Flavor | Variable | SDK call |
|---|---|---|
| Lakebase Autoscaling (projects) | `ENDPOINT_NAME` | `w.postgres.generate_database_credential(endpoint=...)` |
| Lakebase database instance | `DB_INSTANCE_NAME` | `w.database.generate_database_credential(request_id=..., instance_names=[...])` |

If neither is set, `PGPASSWORD` is used as a plain password so the app can run
against a local Postgres.

## Schema

Confirmed from the live `support_app` tables (Lakebase Autoscaling, project
`lakebase-support-app`, branch `production`):

```sql
tickets (
  ticket_id           BIGINT PRIMARY KEY GENERATED ALWAYS AS IDENTITY,
  title               TEXT NOT NULL,
  description         TEXT NOT NULL,
  status              VARCHAR(30) NOT NULL,
  priority            VARCHAR(20) NOT NULL,
  category            VARCHAR(50),
  created_by          VARCHAR(100),
  assigned_to         VARCHAR(100),
  created_at          TIMESTAMP NOT NULL,
  modified_at         TIMESTAMP,
  modified_by         VARCHAR(100),
  resolution_summary  TEXT
)

ticket_messages (
  message_id    BIGINT PRIMARY KEY GENERATED ALWAYS AS IDENTITY,
  ticket_id     BIGINT NOT NULL REFERENCES tickets(ticket_id) ON DELETE CASCADE,
  message_text  TEXT NOT NULL,
  author        VARCHAR(100),
  created_at    TIMESTAMP NOT NULL
)
```

Three things this settles in the code:

- **`GENERATED ALWAYS AS IDENTITY`, not a plain `nextval()` default** — Postgres
  rejects an explicit value in the INSERT list entirely, not just a `NULL` one.
  `models.py` declares both primary keys with SQLAlchemy's `Identity(always=True)`
  so they're never included. No sequence grant is needed for this: `INSERT` on the
  table is sufficient privilege for an identity column (unlike a table using an
  explicit `nextval('some_seq')` default, which does need a separate grant on the
  sequence).
- **Plain `TIMESTAMP`, not `TIMESTAMPTZ`** — `crud._now()` already writes naive
  UTC, so no change needed there.
- **`ON DELETE CASCADE` at the FK** — `models.py` maps the `messages` relationship
  with `passive_deletes=True`, so deleting a ticket issues one `DELETE` and lets
  Postgres remove the thread, instead of the ORM loading every message first.

**Status/priority vocabulary** is confirmed from the seed data: `status` is
lowercase (`open`, `in_progress`, `resolved`), `priority` is capitalized (`Low`,
`Medium`, `High`, `Critical`). This matches the constants at the top of `crud.py`
exactly, so the dashboard's named counters (Open / In progress / Resolved /
Critical) work as-is. If a future status value shows up that the constants don't
cover, it still surfaces in the caption under the metrics row rather than
vanishing, and sidebar filters are unaffected either way since they read their
options from live data.

## One-time database grants

Service principals inherit nothing by default. Run this in the Lakebase SQL
editor, substituting your app's `DATABRICKS_CLIENT_ID` (from the app's
**Environment** tab):

```sql
CREATE EXTENSION IF NOT EXISTS databricks_auth;

SELECT databricks_create_role('<DATABRICKS_CLIENT_ID>', 'service_principal');

GRANT CONNECT ON DATABASE databricks_postgres TO "<DATABRICKS_CLIENT_ID>";
GRANT USAGE ON SCHEMA support_app TO "<DATABRICKS_CLIENT_ID>";
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA support_app
  TO "<DATABRICKS_CLIENT_ID>";
```

No sequence grant is needed — both primary keys are `GENERATED ALWAYS AS
IDENTITY`, and `INSERT` on the table covers those.

## Local development

```bash
pip install -r requirements.txt
databricks auth login

export PGHOST="<your-endpoint-hostname>"
export PGDATABASE="databricks_postgres"
export PGUSER="you@example.com"        # your email, NOT the service principal
export PGPORT="5432"
export PGSSLMODE="require"
export ENDPOINT_NAME="projects/<p>/branches/<b>/endpoints/<e>"

streamlit run app.py
```

On Windows PowerShell use `$env:PGHOST = "..."` instead of `export`.

Your own Postgres role needs the same grants as the service principal.

## Deploy

`app.yaml` holds no real hostnames or IDs -- `PGHOST`, `PGUSER`, and
`ENDPOINT_NAME` are wired up as secret-backed resources (`valueFrom`) instead
of literal values, so nothing environment-specific needs to go in git.

One-time setup, storing the real values as Databricks secrets instead:

```bash
databricks secrets create-scope support-app
databricks secrets put-secret support-app pghost         # e.g. ep-xxxx.database.<region>.cloud.databricks.com
databricks secrets put-secret support-app pguser          # the app's service principal client ID
databricks secrets put-secret support-app endpoint-name    # projects/<p>/branches/<b>/endpoints/<e>
```

Then, in the app's page in the Databricks Apps UI: **App resources** ->
**+ Add resource** -> **Secret**, pick scope `support-app` and the matching
key, and set the resource key to `pghost` / `pguser` / `endpoint-name` so it
lines up with the `valueFrom` names in `app.yaml`. (If using a Lakebase
database instance instead of Autoscaling, keep exactly one of `ENDPOINT_NAME`
/ `DB_INSTANCE_NAME` uncommented, and add a `db-instance-name` secret instead.)

```bash
databricks sync . /Workspace/Users/<your-email>/databricks-support-app
databricks apps deploy <app-name> \
  --source-code-path /Workspace/Users/<your-email>/databricks-support-app
```

## Test checklist

Run in this order — each step proves something the next one assumes:

1. Metrics are non-zero → the status/priority constants match the real data.
2. Sidebar filters change the row count → filtering reaches SQL.
3. Selecting a row opens its message thread.
4. Posting a message appends it and bumps `modified_at`.
5. Changing a status moves the metric counters.
6. Creating a ticket succeeds → the identity column and table grants are in place.
7. Deleting a test ticket removes its messages too.
8. **Token rotation** — the only failure that appears exclusively in production.
   Leave the app idle past 60 minutes, then interact: a new pooled connection must
   mint a fresh token rather than raise an auth error. Force it early by lowering
   `_TOKEN_TTL_SECONDS` in `db.py` to `60`, or by calling `db.reset_token_cache()`.
9. Deployed, `created_by` on a new ticket shows the signed-in user, not
   `local-user` — that confirms the Apps proxy headers are being read.
