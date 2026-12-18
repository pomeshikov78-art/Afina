"""Регрессии P1-01…P1-05: XSS-стоки, RBAC, body-limit, logout, lockout."""
import http.client
import json
import os
import re
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from afina.server.app import API, create_server

PORT = 8501
BASE = f"http://127.0.0.1:{PORT}{API}"


def call(method, path, body=None, token=None, expect=None):
    data = json.dumps(body).encode() if body is not None else None
    path = urllib.parse.quote(path, safe="/?&=%")
    req = urllib.request.Request(BASE + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            code, res = r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        code, res = e.code, json.loads(e.read().decode() or "{}")
    if expect is not None:
        assert code == expect, f"{method} {path}: ожидался {expect}, получен {code}: {res}"
    return code, res


class SecurityHardeningE2E(unittest.TestCase):
    httpd = None

    @classmethod
    def setUpClass(cls):
        cls.td = tempfile.TemporaryDirectory()
        db = os.path.join(cls.td.name, "sec.db")
        cls.httpd, cls.app = create_server(db_path=db, port=PORT)
        cls.th = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.th.start()
        time.sleep(0.3)

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.td.cleanup()

    def test_01_bootstrap_rbac_and_logout(self):
        call("POST", "/register", {"login": "admin", "password": "s3cr3t!", "role": "Администратор системы"}, expect=200)
        admin = call("POST", "/login", {"login": "admin", "password": "s3cr3t!"}, expect=200)[1]["token"]
        call("POST", "/register", {"login": "designer", "password": "p1", "role": "Проектировщик"}, token=admin, expect=200)
        call("POST", "/register", {"login": "auditor", "password": "p2", "role": "Аудитор"}, token=admin, expect=200)
        dt = call("POST", "/login", {"login": "designer", "password": "p1"}, expect=200)[1]["token"]
        au = call("POST", "/login", {"login": "auditor", "password": "p2"}, expect=200)[1]["token"]

        # Аудитор — read-only: не двигает замечание и не пишет телеметрию.
        z = call("POST", "/zam", {"title": "Проверить XSS"}, token=dt, expect=200)[1]
        call("POST", f"/zam/{z['id']}/advance", {"to": "Проверено"}, token=au, expect=403)
        call("POST", "/telemetry", {"object_id": "OBJ-X", "metric": "rssi", "value": 1}, token=au, expect=403)
        call("POST", f"/zam/{z['id']}/advance", {"to": "Устранено"}, token=dt, expect=200)

        # Logout действительно отзывает сессию.
        call("POST", "/logout", {}, token=dt, expect=200)
        call("GET", "/objects", token=dt, expect=401)

        # Повторные неудачи входа — 429 после порога.
        for _ in range(4):
            call("POST", "/login", {"login": "designer", "password": "wrong"}, expect=401)
        code, res = call("POST", "/login", {"login": "designer", "password": "wrong"}, expect=429)
        self.assertIn("попыток", res["error"])

    def test_02_body_limits_and_invalid_json(self):
        # 9 МБ > AFINA_MAX_BODY_BYTES (8 МБ) — 413 без чтения тела в обработчик.
        # Отправляем только заголовок: сервер обязан ответить 413 ДО чтения тела.
        # (urllib с 9 МБ телом может получить broken pipe, если сервер закрывает
        # соединение раньше, чем клиент дописал тело — это гонка клиента, не сервера.)
        conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=5)
        conn.putrequest("POST", API + "/login", skip_accept_encoding=True)
        conn.putheader("Content-Length", str(9 * 1024 * 1024))
        conn.putheader("Content-Type", "application/json")
        conn.endheaders()
        r = conn.getresponse()
        self.assertEqual(r.status, 413)
        r.read()
        conn.close()

        # Невалидный JSON — 400, а не обрыв соединения.
        code, res = call("POST", "/login", None, expect=None) if False else (None, None)
        req = urllib.request.Request(BASE + "/login", data=b"{not json", method="POST")
        req.add_header("Content-Type", "application/json")
        try:
            urllib.request.urlopen(req, timeout=10)
            self.fail("ожидался 400")
        except urllib.error.HTTPError as e:
            self.assertEqual(e.code, 400)

    def test_03_negative_content_length_is_rejected(self):
        conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=5)
        conn.putrequest("POST", API + "/login", skip_accept_encoding=True)
        conn.putheader("Content-Length", "-1")
        conn.putheader("Content-Type", "application/json")
        conn.endheaders()
        r = conn.getresponse()
        self.assertEqual(r.status, 400)
        r.read()
        conn.close()

    def test_03b_validation_errors_are_4xx(self):
        # P2-02: мусорная телеметрия и произвольный статус — 400, не 500.
        if not self.app.store.q("SELECT id FROM users WHERE login='validator'"):
            self.app.store.register_user("validator", "p3", "Проектировщик")
        dt = call("POST", "/login", {"login": "validator", "password": "p3"}, expect=200)[1]["token"]
        call("POST", "/telemetry", {}, token=dt, expect=400)
        call("POST", "/telemetry", {"object_id": "O", "metric": "rssi", "value": "NaN"}, token=dt, expect=400)
        call("POST", "/telemetry", {"object_id": "O", "metric": "rssi", "value": 1.5, "ts": "2026-12-19T00:00:00Z"}, token=dt, expect=200)
        z = call("POST", "/zam", {"title": "Валидация статуса"}, token=dt, expect=200)[1]
        call("POST", f"/zam/{z['id']}/advance", {"to": "Произвольный"}, token=dt, expect=400)
        # P2-12: client_id с другим телом — 409, а не молчаливый replay.
        call("POST", "/calc", {"function": "RF-03", "client_id": "idem-1", "stations": [],
                               "width_m": 100, "height_m": 100, "cell_m": 50}, token=dt, expect=202)
        call("POST", "/calc", {"function": "RF-03", "client_id": "idem-1", "stations": [],
                               "width_m": 200, "height_m": 100, "cell_m": 50}, token=dt, expect=409)

    def test_04_client_escapes_registry_sinks(self):
        root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "client", "index.html"))
        with open(root, encoding="utf-8") as f:
            html = f.read()
        # Стоки реестров должны пропускать поля через esc(), а не конкатенировать сырое.
        self.assertIn("esc(o.name)", html)
        self.assertIn("esc(z.title)", html)
        self.assertIn("esc(n.title)", html)
        self.assertIn("esc(a.user_login)", html)
        self.assertNotIn("'+o.name+'", html)
        # R-04: inline-обработчики заменены на data-act, CSP не требует unsafe-inline.
        self.assertNotIn("onclick=", html)
        self.assertIn("data-act=", html)

    def test_05_plan_run_read_model(self):
        """R-05: рабочее место читает полный план из платформы, не из ENG6."""
        bridge = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..",
                                              "unified", "bridge"))
        sys.path.insert(0, bridge)
        import platform_db

        if not self.app.store.q("SELECT id FROM users WHERE login='admin'"):
            call("POST", "/register", {"login": "admin", "password": "s3cr3t!",
                                       "role": "Администратор системы"}, expect=200)
        token = call("POST", "/login", {"login": "admin", "password": "s3cr3t!"},
                     expect=200)[1]["token"]

        response = {
            "status": "PARTIAL",
            "metrics": {"grade": "B", "demandsSatisfied": 1, "demandsTotal": 1},
            "core": {"engineVersion": "5.1.0", "engineSha256": "a" * 64},
            "plan": {"deployedUnits": [{"nodeId": "N1", "nodeType": "cp", "unitId": "U1",
                                        "condition": "green", "lat": 55.7, "lng": 37.6,
                                        "cost": 10, "wave": 0, "startMin": 0}],
                     "activeLinks": [], "rejectedLinks": [],
                     "routes": [], "schedule": {"makespanMin": 5}},
            "diagnostics": {"issues": []},
        }
        tables = {
            "map_object": [{"object_id": "N1", "object_type": "cp", "unit_id": "U1",
                            "condition": "green", "geo_lat": 55.7, "geo_lng": 37.6,
                            "cost": 10, "wave_index": 0, "start_min": 0}],
            "link_line": [], "link_rejected": [], "route": [],
            "deployment_wave": [{"wave_index": 0, "t_start_min": 0, "t_end_min": 5,
                                 "duration_min": 5, "crews_used": 1,
                                 "items": [{"nodeId": "N1"}]}],
            "schedule_summary": [{"makespan_min": 5, "crews": 1, "crew_util_pct": 50,
                                  "critical_path": ["N1"]}],
            "issues": [{"sev": "warn", "code": "T", "message": "test"}],
            "metrics": [{"grade": "B", "demandsSatisfied": 1}],
        }
        conn = platform_db.connect(self.app.store.path)
        try:
            platform_db.save_run(conn, "RUN-T1", {"topology": {"nodes": []}}, response,
                                 {"run_id": "RUN-T1", "status": "done"}, tables)
        finally:
            conn.close()

        code, out = call("GET", "/plan/runs/RUN-T1", token=token, expect=200)
        self.assertEqual(code, 200)
        self.assertEqual(out["run_id"], "RUN-T1")
        self.assertEqual(out["plan"]["deployedUnits"][0]["nodeId"], "N1")
        self.assertEqual(out["plan"]["schedule"]["makespanMin"], 5)
        self.assertEqual(out["plan"]["schedule"]["waves"][0]["items"][0]["nodeId"], "N1")
        self.assertEqual(out["tables"]["map_object"], 1)
        self.assertEqual(out["passport"]["run_id"], "RUN-T1")
        call("GET", "/plan/runs/RUN-UNKNOWN", token=token, expect=404)

    def test_06_workspace_is_served_by_platform(self):
        """R-05 шаг 3: UI отдаётся same-origin, ENG6 напрямую не вызывается."""
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/workspace", timeout=10) as r:
            self.assertEqual(r.status, 200)
            html = r.read().decode("utf-8")
            self.assertIn("afina:plan-request", html)
            self.assertIn("Platform API", html)
            self.assertNotIn("/api/v1/plan/sync", html)
            self.assertNotIn("engineUrl", html)
            self.assertNotIn("onclick=", html)
            csp = r.headers.get("Content-Security-Policy", "")
            self.assertIn("frame-ancestors 'none'", csp)
            nonce = re.search(r"script-src 'nonce-([^']+)'", csp)
            self.assertIsNotNone(nonce, csp)
            self.assertNotIn("unsafe-inline", csp.split("script-src", 1)[1].split(";", 1)[0])
            self.assertIn(f'nonce="{nonce.group(1)}"', html)
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/", timeout=10) as r:
            csp = r.headers.get("Content-Security-Policy", "")
            html = r.read().decode("utf-8")
            self.assertIn("frame-ancestors 'self'", csp)
            self.assertEqual(r.headers.get("X-Frame-Options"), "SAMEORIGIN")
            self.assertNotIn("onclick=", html)
            nonce = re.search(r"script-src 'nonce-([^']+)'", csp)
            self.assertIsNotNone(nonce, csp)
            self.assertNotIn("unsafe-inline", csp.split("script-src", 1)[1].split(";", 1)[0])
            self.assertIn(f'nonce="{nonce.group(1)}"', html)

    def test_07_object_versioning_and_history(self):
        """R-06: существующий объект не перезаписывается без version; история хранит старую версию."""
        if not self.app.store.q("SELECT id FROM users WHERE login='admin'"):
            call("POST", "/register", {"login": "admin", "password": "s3cr3t!",
                                       "role": "Администратор системы"}, expect=200)
        admin = call("POST", "/login", {"login": "admin", "password": "s3cr3t!"},
                     expect=200)[1]["token"]
        if not self.app.store.q("SELECT id FROM users WHERE login='ver'"):
            call("POST", "/register", {"login": "ver", "password": "v1",
                                       "role": "Инженер-расчётчик"}, token=admin, expect=200)
        token = call("POST", "/login", {"login": "ver", "password": "v1"}, expect=200)[1]["token"]

        r1 = call("POST", "/objects", {"id": "OBJ-V1", "class": "COM", "name": "old",
                                       "x": 1, "y": 2}, token=token, expect=200)[1]
        self.assertEqual(r1["version"], 1)
        self.assertFalse(r1["updated"])
        self.assertGreater(r1["valid_from"], 0)
        self.assertIsNone(r1["valid_to"])
        # без version — отказ, а не молчаливая перезапись
        code, res = call("POST", "/objects", {"id": "OBJ-V1", "name": "silent"}, token=token)
        self.assertEqual(code, 409)
        self.assertEqual(res["current_version"], 1)
        # явное обновление с ожидаемой версией
        r2 = call("POST", "/objects", {"id": "OBJ-V1", "name": "new", "x": 9, "y": 8,
                                       "version": 1}, token=token, expect=200)[1]
        self.assertEqual(r2["version"], 2)
        self.assertTrue(r2["updated"])
        self.assertGreaterEqual(r2["valid_from"], r1["valid_from"])
        # устаревшая версия — 409
        code, res = call("POST", "/objects", {"id": "OBJ-V1", "name": "stale",
                                              "version": 1}, token=token)
        self.assertEqual(code, 409)
        self.assertEqual(res["current_version"], 2)
        # два конкурентных обновления с одной версией — ровно один 200 и один 409
        results = []

        def updater(name):
            results.append(call("POST", "/objects", {"id": "OBJ-V1", "name": name,
                                                     "version": 2}, token=token)[0])

        threads = [threading.Thread(target=updater, args=(n,)) for n in ("race-a", "race-b")]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        self.assertEqual(sorted(results), [200, 409])
        hist = call("GET", "/objects/OBJ-V1/history", token=token, expect=200)[1]
        self.assertGreaterEqual(hist["count"], 1)
        old = hist["history"][0]
        self.assertEqual(old["action"], "update")
        self.assertEqual(old["payload"]["name"], "old")
        self.assertEqual(old["payload"]["version"], 1)
        # R-06: старый интервал закрыт моментом новой версии, текущий — открыт
        self.assertEqual(old["payload"]["valid_to"], r2["valid_from"])
        self.assertGreaterEqual(old["payload"]["valid_to"], old["payload"]["valid_from"])
        self.assertEqual(hist["current"]["valid_to"], None)
        # после конкурентных обновлений текущая версия уже 3; интервал открыт
        self.assertGreaterEqual(hist["current"]["valid_from"], r2["valid_from"])


if __name__ == "__main__":
    unittest.main()


class QueuePersistenceRace(unittest.TestCase):
    """P1-06: параллельные _save не должны терять queue.json (был общий .tmp)."""

    def test_concurrent_save_is_atomic(self):
        from afina.eng6.runner import CalcQueue
        with tempfile.TemporaryDirectory() as td:
            q = CalcQueue(persist_path=os.path.join(td, "queue.json"), workers=0)
            q.submit("RF-03", {"stations": []})
            errors = []

            def writer():
                try:
                    for _ in range(40):
                        q._save()
                except Exception as e:  # noqa: BLE001 — тест фиксирует любой сбой
                    errors.append(repr(e))

            threads = [threading.Thread(target=writer) for _ in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(errors, [])
            data = json.load(open(os.path.join(td, "queue.json"), encoding="utf-8"))
            self.assertEqual(len(data["jobs"]), 1)


class ObjectVersionMigration(unittest.TestCase):
    """R-06: старая БД без version мигрирует без потери строк."""

    def test_old_objects_table_gets_version_default(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "old.db")
            db = sqlite3.connect(path)
            db.executescript("""
                CREATE TABLE objects(id TEXT PRIMARY KEY, project TEXT, class TEXT, name TEXT,
                  x REAL, y REAL, z REAL, attrs TEXT, ts_code TEXT, dat_status TEXT,
                  source TEXT, recorded_at REAL, created_by TEXT);
                INSERT INTO objects(id,name) VALUES('OLD-1','legacy');
            """)
            db.commit(); db.close()
            from afina.server.core import Store
            st = Store(path)
            row = st.q("SELECT * FROM objects WHERE id='OLD-1'")[0]
            self.assertEqual(row["version"], 1)
            self.assertEqual(row["name"], "legacy")


class HistoryVersioning(unittest.TestCase):
    """P1-08: перезапись объекта не должна быть молчаливой — старая версия в history."""

    def test_object_overwrite_is_recorded(self):
        from afina.server.core import Store
        with tempfile.TemporaryDirectory() as td:
            st = Store(os.path.join(td, "h.db"))
            st.x("INSERT INTO objects(id,project,class,name,x,y,attrs,created_by) VALUES(?,?,?,?,?,?,?,?)",
                 ("O-1", "P", "COM", "old", 1, 2, "{}", "alice"))
            self.assertTrue(st.record_history("objects", "O-1", "overwrite", "bob"))
            st.x("INSERT OR REPLACE INTO objects(id,project,class,name,x,y,attrs,created_by) VALUES(?,?,?,?,?,?,?,?)",
                 ("O-1", "P", "COM", "new", 9, 9, "{}", "bob"))
            rows = st.q("SELECT * FROM history WHERE entity='objects' AND entity_id='O-1'")
            self.assertEqual(len(rows), 1)
            old = json.loads(rows[0]["payload"])
            self.assertEqual(old["name"], "old")
            self.assertEqual(old["created_by"], "alice")
            self.assertEqual(rows[0]["actor"], "bob")
