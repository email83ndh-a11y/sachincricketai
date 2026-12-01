# Production operations

## Database backups

The application has a manual backup endpoint. For scheduled backups, run the
maintenance script from cron or the deployment scheduler, with the same
PostgreSQL environment variables used by the API:

```cron
0 2 * * * cd /path/to/cricket-ai && ./venv/bin/python scripts/database_maintenance.py >> logs/db-maintenance.log 2>&1
```

The command writes a plain SQL dump under `database/backups/`, verifies it is
non-empty, and removes `cricket_*.sql` files older than 30 days. Set a different
retention period with `--retention-days N`. The backup directory is intentionally
git-ignored; copy backups to encrypted, access-controlled off-site storage using
the deployment's approved storage mechanism.

Run a restore smoke test at least monthly against the latest dump:

```cron
0 3 1 * * cd /path/to/cricket-ai && ./venv/bin/python scripts/database_maintenance.py --restore-test >> logs/db-restore-test.log 2>&1
```

Restore testing creates a uniquely named disposable database, restores into it,
checks that public tables were created, and drops only that generated database.
The PostgreSQL role must be allowed to create and drop databases. The script
never restores over the configured application database.

## CI and deployment

GitHub Actions runs the unit suite and a separate PostgreSQL job that repeats
schema initialization/migrations and exercises the isolated restore path.
Continuous deployment is not configured in GitHub Actions; deploy the Render
Blueprint through Render after connecting the repository and setting provider
secrets.

The repository includes a Render Blueprint (`render.yaml`) for a free demo
deployment. It creates a web service and a free PostgreSQL database in
Singapore; Render's free database is temporary and expires, so do not use it
for production or irreplaceable user data. The API serves the frontend from
the same origin in deployment. Before launching, connect the repository in
Render, review the Blueprint, and add provider secrets such as SMTP and
Razorpay in the Render dashboard. Promote the database to a persistent paid
plan before a public launch, and import/verify the required cricket data.

Use `/health` as a process liveness probe and `/ready` as a traffic-readiness
probe. `/health` remains HTTP 200 while reporting database health in its
payload; `/ready` returns HTTP 503 when database schema initialization,
required startup steps, or current database health fail. The notification
worker is not started when the database schema cannot initialize.

## Historical data validation

The application uses PostgreSQL as its runtime data store. A zero-byte
`database/cricket_ai.db` SQLite placeholder is not evidence of a populated
dataset. Import the Cricsheet IPL JSON archive first, then use
`python backend/import_data.py --validate-db --report reports/database-validation.json`
or the admin `/admin/data-validation` endpoint to review season coverage,
completed matches without deliveries, duplicate delivery coordinates, possible
duplicate match metadata, and player-master gaps. The report is diagnostic and
does not delete or repair records. It cannot certify seasons missing from the
upstream archive.

## Monitoring, cache, and API responses

Unhandled backend errors are logged with a request ID; callers receive a
generic error and can share that ID with support. Admins can inspect paginated
`/admin/error-logs`, `/admin/audit-logs`, and `/admin/data-validation` reports.
The audit report supports an optional `action` query; both audit and data
validation responses are schema-validated by FastAPI. The data validation
report shows actual imported season coverage and anomalies without changing
data. It cannot certify full historical coverage unless the complete upstream
IPL archive has first been imported.

The existing PostgreSQL cache is shared across application workers, so Redis
is not required for the current cache behavior. Consider Redis only after
measuring cache/query latency and confirming that deployment operates multiple
workers or needs lower-latency shared caching.

## Payments and privacy

Payment failure webhooks and user data export/deletion flows are implemented.
Refund policy and the exact payment-gateway refund workflow still require an
operator decision and provider credentials; no refund is initiated by CI.
