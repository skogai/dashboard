"""Portable WSGI API and SQLite store for SkogAI Command."""

from __future__ import annotations

import argparse
import hmac
import json
import logging
import mimetypes
import os
import re
import sqlite3
import sys
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit
from wsgiref.simple_server import make_server

ROOT = Path(__file__).resolve().parent
SCHEMA = json.loads((ROOT / "schema.json").read_text())
STATUSES = SCHEMA["statuses"]
PRIORITIES = SCHEMA["priorities"]
FIELDS = ("projectId", "agentId", "relatedProjectId", "notes", "link", "next", "crew")
REFERENCES = {"projectId": "Project", "relatedProjectId": "Project", "agentId": "Agent"}
MAX_BODY = 1024 * 1024
ID_RE = re.compile(r"[A-Za-z0-9-]{1,80}\Z")


class Problem(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def now():
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="microseconds")
        .replace("+00:00", "Z")
    )


def record_id(value):
    return (
        isinstance(value, str)
        and bool(ID_RE.fullmatch(value))
        and value != "workspace-initialized"
    )


def validate(value, *, importing=False):
    if not isinstance(value, dict):
        raise Problem(400, "Invalid record.")
    kind = value.get("kind")
    title = value.get("title")
    if (
        not isinstance(kind, str)
        or kind not in STATUSES
        or not isinstance(title, str)
        or not title.strip()
        or len(title) > 250
    ):
        raise Problem(400, "Invalid record type or title.")
    if (
        value.get("status") not in STATUSES[kind]
        or value.get("priority") not in PRIORITIES
    ):
        raise Problem(400, "Invalid status or priority.")
    if any(
        not isinstance(value.get(key), str) or len(value[key]) > 30000 for key in FIELDS
    ):
        raise Problem(400, "Invalid record fields.")
    if value["link"]:
        try:
            url = urlsplit(value["link"])
            valid = (
                url.scheme.lower() in {"http", "https"}
                and bool(url.hostname)
                and url.username is None
                and url.password is None
            )
        except ValueError:
            valid = False
        if not valid:
            raise Problem(
                400, "Evidence link must be an HTTP(S) URL without credentials."
            )
    ident = value.get("id")
    if (
        not isinstance(ident, str)
        or (ident and not record_id(ident))
        or (importing and not ident)
    ):
        raise Problem(400, "Invalid record ID.")
    if not isinstance(value.get("updatedAt"), str):
        raise Problem(400, "Invalid record version.")
    for key in REFERENCES:
        if value[key] and not record_id(value[key]):
            raise Problem(400, "Invalid project or agent reference.")
    if kind in {"Project", "Agent"} and any(value[key] for key in REFERENCES):
        raise Problem(
            400,
            "Project and agent profiles must remain separate from work assignments.",
        )
    if kind != "Dependency" and value["relatedProjectId"]:
        raise Problem(400, "Only dependencies may link a second project.")
    if (
        kind == "Dependency"
        and value["projectId"]
        and value["projectId"] == value["relatedProjectId"]
    ):
        raise Problem(400, "A project cannot depend on itself.")
    return {
        **{k: value[k] for k in FIELDS},
        "id": ident,
        "kind": kind,
        "title": title.strip(),
        "status": value["status"],
        "priority": value["priority"],
        "updatedAt": value["updatedAt"],
    }


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""CREATE TABLE IF NOT EXISTS records (
                id TEXT PRIMARY KEY NOT NULL, kind TEXT NOT NULL,
                data TEXT NOT NULL, updated_at TEXT NOT NULL
            )""")

    @contextmanager
    def connect(self, *, write=False):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def all(db):
        rows = db.execute(
            "SELECT data, updated_at FROM records ORDER BY updated_at DESC, id"
        ).fetchall()
        return [
            dict(json.loads(row["data"]), updatedAt=row["updated_at"]) for row in rows
        ]

    def list(self):
        with self.connect() as db:
            return self.all(db)

    @staticmethod
    def references(entry, kinds):
        for key, kind in REFERENCES.items():
            ident = entry[key]
            if ident and kinds.get(ident) != kind:
                raise Problem(400, "A selected project or agent does not exist.")

    @staticmethod
    def insert(db, entry):
        db.execute(
            "INSERT INTO records (id,kind,data,updated_at) VALUES (?,?,?,?)",
            (
                entry["id"],
                entry["kind"],
                json.dumps(entry, ensure_ascii=False),
                entry["updatedAt"],
            ),
        )

    def save(self, payload):
        entry = validate(payload)
        with self.connect(write=True) as db:
            ident = entry["id"]
            if ident:
                row = db.execute(
                    "SELECT kind,updated_at FROM records WHERE id=?", (ident,)
                ).fetchone()
                if (
                    not row
                    or row["kind"] != entry["kind"]
                    or row["updated_at"] != entry["updatedAt"]
                ):
                    raise Problem(
                        409, "This record changed elsewhere. Reload before editing."
                    )
            else:
                ident = str(uuid.uuid4())
            self.references(
                entry,
                {
                    row["id"]: row["kind"]
                    for row in db.execute("SELECT id,kind FROM records")
                },
            )
            entry.update(id=ident, updatedAt=now())
            if payload["id"]:
                db.execute(
                    "UPDATE records SET data=?,updated_at=? WHERE id=?",
                    (json.dumps(entry, ensure_ascii=False), entry["updatedAt"], ident),
                )
            else:
                self.insert(db, entry)
            return entry

    def delete(self, payload):
        if (
            not isinstance(payload, dict)
            or not record_id(payload.get("id"))
            or not isinstance(payload.get("updatedAt"), str)
        ):
            raise Problem(400, "Invalid record ID or version.")
        ident, version = payload["id"], payload["updatedAt"]
        with self.connect(write=True) as db:
            entries = self.all(db)
            found = next((e for e in entries if e["id"] == ident), None)
            if not found or found["updatedAt"] != version:
                raise Problem(409, "Record changed. Reload and retry.")
            if any(
                e["id"] != ident and ident in (e[key] for key in REFERENCES)
                for e in entries
            ):
                raise Problem(
                    409,
                    "Remove linked assignments or records before deleting this entry.",
                )
            db.execute("DELETE FROM records WHERE id=?", (ident,))

    def import_records(self, payload):
        if not isinstance(payload, list):
            raise Problem(400, "Expected a JSON array from a workspace export.")
        records = [validate(value, importing=True) for value in payload]
        kinds = {e["id"]: e["kind"] for e in records}
        if len(kinds) != len(records):
            raise Problem(400, "Duplicate record IDs.")
        for entry in records:
            self.references(entry, kinds)
        with self.connect(write=True) as db:
            if db.execute("SELECT 1 FROM records LIMIT 1").fetchone():
                raise Problem(
                    409,
                    "Import requires an empty database. Existing records were not modified.",
                )
            for entry in records:
                try:
                    parsed = datetime.fromisoformat(
                        entry["updatedAt"].replace("Z", "+00:00")
                    )
                    if parsed.tzinfo is None:
                        raise ValueError
                    entry["updatedAt"] = (
                        parsed.astimezone(timezone.utc)
                        .isoformat(timespec="microseconds")
                        .replace("+00:00", "Z")
                    )
                except ValueError:
                    entry["updatedAt"] = now()
                self.insert(db, entry)
        return len(records)


def hostname(value):
    try:
        parts = urlsplit("//" + value)
        if (
            parts.username is not None
            or parts.password is not None
            or parts.path
            or parts.query
            or parts.fragment
        ):
            return ""
        _ = parts.port
        return (parts.hostname or "").lower()
    except ValueError:
        return ""


def create_app(db_path=None, dist_dir=None, allowed_hosts=None):
    store = Store(
        db_path
        or os.environ.get("SKOGAI_DB", str(ROOT / "instance" / "dashboard.sqlite3"))
    )
    dist = Path(dist_dir or ROOT / "dist").resolve()
    hosts = {
        h.strip().lower()
        for h in (
            allowed_hosts
            if allowed_hosts is not None
            else os.environ.get("SKOGAI_ALLOWED_HOSTS", "localhost,127.0.0.1,::1")
        ).split(",")
        if h.strip()
    }
    if not hosts or "*" in hosts:
        raise ValueError("SKOGAI_ALLOWED_HOSTS must contain explicit hostnames.")
    # Optional proxy-independent Basic Auth. Store the password outside the repository.
    password_path = os.environ.get("SKOGAI_PASSWORD_FILE")
    password = Path(password_path).read_text().rstrip("\r\n") if password_path else None
    username = os.environ.get("SKOGAI_USERNAME", "operator")
    if password_path and not password:
        raise ValueError("SKOGAI_PASSWORD_FILE is empty.")
    import base64

    expected_auth = (
        (
            "Basic " + base64.b64encode(f"{username}:{password}".encode()).decode()
        ).encode()
        if password is not None
        else None
    )

    def app(environ, start_response):
        method = environ.get("REQUEST_METHOD", "GET").upper()
        path = environ.get("PATH_INFO", "/")
        host = environ.get("HTTP_HOST", "")
        from http import HTTPStatus

        def respond(
            code, body, content_type="application/json; charset=utf-8", extra=()
        ):
            headers = [
                ("Content-Type", content_type),
                ("Content-Length", str(len(body))),
                ("Cache-Control", "no-store"),
                ("X-Content-Type-Options", "nosniff"),
                ("Referrer-Policy", "no-referrer"),
                (
                    "Content-Security-Policy",
                    "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
                ),
                *extra,
            ]
            start_response(f"{code} {HTTPStatus(code).phrase}", headers)
            return [body if method != "HEAD" else b""]

        def reply(code, value, extra=()):
            return respond(
                code, json.dumps(value, ensure_ascii=False).encode(), extra=extra
            )

        try:
            if not host or hostname(host) not in hosts:
                raise Problem(400, "Host is not allowed.")
            if path == "/healthz" and method in {"GET", "HEAD"}:
                return reply(200, {"ok": True})
            if expected_auth is not None and not hmac.compare_digest(
                environ.get("HTTP_AUTHORIZATION", "").encode(), expected_auth
            ):
                return reply(
                    401,
                    {"error": "Authentication required."},
                    [("WWW-Authenticate", 'Basic realm="SkogAI Dashboard"')],
                )
            if path == "/api/records":
                if method == "GET":
                    return reply(200, store.list())
                if method not in {"POST", "DELETE"}:
                    raise Problem(405, "Method not allowed.")
                origin = environ.get("HTTP_ORIGIN")
                if origin:
                    try:
                        parts = urlsplit(origin)
                    except ValueError:
                        raise Problem(403, "Invalid origin.")
                    if (
                        parts.scheme not in {"http", "https"}
                        or parts.netloc.lower() != host.lower()
                    ):
                        raise Problem(403, "Cross-origin write rejected.")
                if (
                    environ.get("CONTENT_TYPE", "").split(";", 1)[0].strip().lower()
                    != "application/json"
                ):
                    raise Problem(415, "Expected application/json.")
                try:
                    length = int(environ.get("CONTENT_LENGTH") or "0")
                except ValueError:
                    raise Problem(400, "Invalid content length.")
                if length < 1:
                    raise Problem(400, "Request body required.")
                if length > MAX_BODY:
                    raise Problem(413, "Request body too large.")
                try:
                    payload = json.loads(environ["wsgi.input"].read(length))
                except (ValueError, UnicodeDecodeError):
                    raise Problem(400, "Invalid JSON.")
                if method == "POST":
                    return reply(200, store.save(payload))
                store.delete(payload)
                return reply(200, {"ok": True})
            if method not in {"GET", "HEAD"}:
                raise Problem(405, "Method not allowed.")
            target = (
                dist / ("index.html" if path == "/" else path.lstrip("/"))
            ).resolve()
            if not target.is_relative_to(dist) or not target.is_file():
                raise Problem(
                    404,
                    "Not found. Run npm ci && npm run build to build the UI."
                    if path == "/"
                    else "Not found.",
                )
            mime = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            return respond(200, target.read_bytes(), mime)
        except Problem as exc:
            return reply(exc.status, {"error": str(exc)})
        except Exception:
            logging.exception("Dashboard request failed")
            return reply(500, {"error": "Internal server error."})

    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--db",
        default=os.environ.get(
            "SKOGAI_DB", str(ROOT / "instance" / "dashboard.sqlite3")
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help="Local development server (loopback only)")
    serve.add_argument("--port", type=int, default=3003)
    sub.add_parser("export", help="Write complete JSON export to stdout")
    importer = sub.add_parser(
        "import", help="Import a JSON workspace export into an empty DB"
    )
    importer.add_argument("file", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "serve":
            with make_server("127.0.0.1", args.port, create_app(args.db)) as httpd:
                print(f"Dashboard: http://127.0.0.1:{args.port}", flush=True)
                httpd.serve_forever()
        elif args.command == "export":
            print(json.dumps(Store(args.db).list(), ensure_ascii=False, indent=2))
        elif args.command == "import":
            count = Store(args.db).import_records(json.loads(args.file.read_text()))
            print(f"Imported {count} records.", file=sys.stderr)
    except Problem as exc:
        parser.exit(1, f"Error: {exc}\n")


if __name__ == "__main__":
    main()
