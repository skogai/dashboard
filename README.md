# SkogAI Dashboard

A self-hostable project and crew coordination workspace, migrated from SkogAI Command. The interface and record vocabulary are preserved. **No ChatGPT Sites runtime, Cloudflare Worker, D1, hosted API, or connected-account requirement.**

## Run

```sh
docker compose up --build -d
```

Open [http://127.0.0.1:8080](http://127.0.0.1:8080). The default deployment binds the host port to loopback and runs an unprivileged Python process. Override the host port with `DASHBOARD_PORT=8081` if needed.

The database is stored in the Compose named volume `dashboard-data` at `/data/dashboard.sqlite3`. Rebuilding or restarting preserves records. Do not run `docker compose down -v` unless you intend to delete that data.

### Native development (without Docker)

Node 22.13+ (24 recommended), npm, Python 3.12+.

```sh
npm ci && npm run build && python3 dashboard.py serve
```

Open the same address. The native dev server listens only on 127.0.0.1. Records persist under `instance/`; set `SKOGAI_DB` to an absolute path for another location. For frontend development run `npm run dev` in a second terminal; Vite proxies API requests to the Python server on port 8080.

### Access boundary

By default there is no login: the loopback binding is intentional, for a single operator. Do **not** make this port public or expose the container directly to an untrusted network. For remote access, put it behind your existing authenticated HTTPS reverse proxy (e.g. Cloudflare Access via Traefik). Preserve the requested Host header and set `SKOGAI_ALLOWED_HOSTS=localhost,127.0.0.1,dashboard.example.com` in the Compose environment. Do not use wildcard hosts. Ensure only the authenticated proxy can reach the container. Browser writes must be same-origin JSON; the API does not enable CORS.

Optional Basic Auth for a local service or HTTPS proxy: configure `SKOGAI_USERNAME` (defaults to `operator`) and `SKOGAI_PASSWORD_FILE` pointing to an externally mounted, read-only password file readable by UID 10001. In Compose, add these environment variables and a read-only secret mount via a local override. Basic Auth is not encrypted by itself; use TLS for any remote connection. No passwords, tokens, or mounts of host agent homes or Docker socket are required.

## Existing Site data

Start with an empty workspace, or migrate your existing data:

1. In the hosted workspace, choose **All repositories**, then **Export → JSON**. Keep the export private.
2. With the new dashboard running, import the entire JSON export into the empty database:

   ```sh
   docker compose exec -T dashboard python dashboard.py import /dev/stdin < skogai-workspace.json
   ```

   Native equivalent: `python3 dashboard.py import skogai-workspace.json`.

   Import is transactional, keeps record IDs and links, validates references, and rejects nonempty databases. A filtered project export may omit referenced records, so use a complete workspace export.

3. Refresh the dashboard and confirm the project and agent records.

The hosted Site is separate and is not modified or synchronized. No real records, personal notes or credentials are checked into this repository.

## Backups / transfer

Export consistent JSON to a private file:

```sh
docker compose exec -T dashboard python dashboard.py export > workspace.export.json
```

Or use the interface's Markdown and JSON exports. For a database-level backup, stop writers and copy the SQLite database consistently using SQLite's backup API; do not copy only a live WAL-mode database file. Keep backup and import files outside Git.

## Structure

- `src/`: Vite + React/TypeScript interface, no server-side React framework or platform-specific code.
- `schema.json`: shared record statuses, priority values and closed states.
- `dashboard.py`: dependency-free WSGI application, transactional SQLite storage and import/export CLI.
- `Dockerfile`, `compose.yaml`: static frontend built in a separate Node stage; Python + Gunicorn at runtime.
- `tests/`: API contract, persistence, reference integrity, import, and access-boundary tests.

`GET /api/records` returns the record list. `POST /api/records` creates a record when `id` is empty, otherwise updates the existing record using its current `updatedAt`. `DELETE /api/records` requires `id` and the current `updatedAt`; linked parents cannot be deleted until their references are removed. `GET /healthz` provides a process health check.

Projects and agents have independent status. Goals, dependencies, work, changes, reviews, decisions and actions are separate records linked to projects and optionally to agents. Evidence links and Markdown notes are manual; GitHub synchronization and runtime agent orchestration are deliberately not included in this baseline.

## Verify

```sh
python3 -m unittest discover -s tests -v
npm ci && npm run build
```
