import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from wsgiref.util import setup_testing_defaults

from dashboard import create_app, Store, Problem, STATUSES

def entry(kind, title, **fields):
    return dict(id="", kind=kind, title=title, status=STATUSES[kind][0],
                priority="Normal", projectId="", agentId="", relatedProjectId="",
                notes="", link="", next="", crew="", updatedAt="", **{}) | fields

class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db = self.root / "workspace.sqlite3"
        self.dist = self.root / "dist"
        self.dist.mkdir()
        (self.dist / "index.html").write_text("<html>Dashboard</html>")
        self.app = create_app(self.db, self.dist, "localhost,127.0.0.1")

    def tearDown(self):
        self.temp.cleanup()

    def request(self, method="GET", path="/api/records", payload=None, app=None, **headers):
        env = {}
        setup_testing_defaults(env)
        raw = json.dumps(payload).encode() if payload is not None else b""
        env.update(REQUEST_METHOD=method, PATH_INFO=path, HTTP_HOST="localhost:8080",
                   CONTENT_TYPE="application/json", CONTENT_LENGTH=str(len(raw)),
                   **{"wsgi.input": io.BytesIO(raw)})
        env.update(headers)
        response = {}
        def start(status, headers):
            response.update(status=int(status.split()[0]), headers=dict(headers))
        body = b"".join((app or self.app)(env, start))
        if response["headers"]["Content-Type"].startswith("application/json"):
            body = json.loads(body)
        return response["status"], body, response["headers"]

    def add(self, kind, title, **fields):
        status, body, _ = self.request("POST", payload=entry(kind, title, **fields))
        self.assertEqual(status, 200, body)
        return body

    def test_create_update_persist_and_separate_assignment(self):
        self.assertEqual(self.request()[1], [])
        project = self.add("Project", "example/project")
        agent = self.add("Agent", "worker")
        work = self.add("Work", "Review goals", projectId=project["id"], agentId=agent["id"])
        work["status"] = "Done"
        code, updated, _ = self.request("POST", payload=work)
        self.assertEqual(code, 200)
        self.assertEqual(updated["status"], "Done")
        self.assertEqual(self.request("POST", payload=work)[0], 409)
        app = create_app(self.db, self.dist, "localhost")
        records = {r["id"]: r for r in self.request(app=app)[1]}
        self.assertEqual(records[project["id"]]["status"], "Unverified")
        self.assertEqual(records[agent["id"]]["status"], "Unverified")
        self.assertEqual(records[work["id"]]["status"], "Done")
        self.assertEqual(self.request("DELETE", payload=project)[0], 409)
        self.assertEqual(self.request("DELETE", payload=updated)[0], 200)
        self.assertEqual(self.request("DELETE", payload=project)[0], 200)

    def test_all_record_kinds_and_validation(self):
        project = self.add("Project", "example/one")
        other = self.add("Project", "example/two")
        agent = self.add("Agent", "worker")
        for kind in STATUSES:
            if kind not in {"Project", "Agent"}:
                self.add(kind, kind, projectId=project["id"], agentId=agent["id"],
                         **({"relatedProjectId": other["id"]} if kind == "Dependency" else {}))
        self.assertEqual(self.request("POST", payload=entry("Work", "bad", status="Merged"))[0], 400)
        self.assertEqual(self.request("POST", payload=entry("Work", "bad", projectId="missing"))[0], 400)
        self.assertEqual(self.request("POST", payload=entry("Dependency", "bad", projectId=project["id"], relatedProjectId=project["id"]))[0], 400)
        self.assertEqual(self.request("POST", payload=entry("Goal", "bad", link="javascript:alert(1)"))[0], 400)

    def test_import_atomic_and_non_overwriting(self):
        project = self.add("Project", "example/project")
        agent = self.add("Agent", "worker")
        self.add("Work", "Test", projectId=project["id"], agentId=agent["id"])
        source = self.request()[1]
        migrated = Store(self.root / "migrated.db")
        self.assertEqual(migrated.import_records(source), 3)
        self.assertEqual({e["id"] for e in migrated.list()}, {e["id"] for e in source})
        with self.assertRaises(Problem):
            migrated.import_records(source)
        empty = Store(self.root / "empty.db")
        bad = [dict(source[0], projectId="nonexistent")]
        with self.assertRaises(Problem):
            empty.import_records(bad)
        self.assertEqual(empty.list(), [])

    def test_host_origin_and_content_type(self):
        self.assertEqual(self.request(HTTP_HOST="evil.example")[0], 400)
        payload = entry("Project", "example/project")
        self.assertEqual(self.request("POST", payload=payload, HTTP_ORIGIN="https://evil.example")[0], 403)
        self.assertEqual(self.request("POST", payload=payload, CONTENT_TYPE="text/plain")[0], 415)
        self.assertEqual(self.request("POST", payload=payload, HTTP_ORIGIN="http://localhost:8080")[0], 200)
        self.assertEqual(self.request(path="/healthz")[0], 200)
        code, body, headers = self.request(path="/")
        self.assertEqual(code, 200)
        self.assertIn(b"Dashboard", body)
        self.assertIn("Content-Security-Policy", headers)
        self.assertEqual(self.request(path="/../workspace.sqlite3")[0], 404)

    def test_optional_auth(self):
        password = self.root / "password"
        password.write_text("test-only")
        with patch.dict(os.environ, {"SKOGAI_PASSWORD_FILE": str(password)}):
            app = create_app(self.db, self.dist, "localhost")
        self.assertEqual(self.request(app=app)[0], 401)
        self.assertEqual(self.request(app=app, HTTP_AUTHORIZATION="Basic b3BlcmF0b3I6dGVzdC1vbmx5")[0], 200)
        self.assertEqual(self.request(path="/healthz", app=app)[0], 200)

if __name__ == "__main__":
    unittest.main()
