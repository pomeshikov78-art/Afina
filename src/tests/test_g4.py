"""Тесты G4: сценарный модуль DT-5, объяснения ИИ (G4.1), оптимизация OPT-01/LCC-01
как сервис (G4.2), Co-Simulation и суррогаты (G4.3), военно-технический профиль
ВТ-01…08 (G4.4), геймификация и полигон (G4.5), аналитика руководителя (G4.6).

Часть 1 — юнит-тесты модулей на Store в памяти.
Часть 2 — сквозные HTTP-тесты (порт 8496).
"""
import json, os, sys, tempfile, threading, time, unittest
import urllib.request, urllib.error, urllib.parse

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from afina.server.core import Store
from afina.twin import TwinService, ScenarioService, SCENARIO_KINDS
from afina.ai.explain import explain_calc, explain_issue, suggest_scenarios, AI_POLICY


def mem_store():
    return Store(":memory:")


def add_obj(st, oid, x=None, y=None, cls="COM"):
    st.x("INSERT INTO objects(id,project,class,name,x,y,z,attrs,source,recorded_at,created_by) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
         (oid, "P-1", cls, oid, x, y, None, "{}", "тест", time.time(), "тест"))


def add_tele(st, oid, metric, values):
    for i, v in enumerate(values):
        st.x("INSERT INTO telemetry(object_id,ts,metric,value,quality) VALUES(?,?,?,?,?)",
             (oid, time.time() + i, metric, float(v), "наблюдение"))


# ============ Часть 1: юнит-тесты G4.1 ============

class TestScenarioUnit(unittest.TestCase):
    def test_01_scenario_marked_as_estimate(self):
        """DT-5: сценарий выполняется, результат маркирован «оценка», базовая линия не меняется."""
        st = mem_store(); add_obj(st, "OBJ-S", x=1, y=2)
        add_tele(st, "OBJ-S", "load_pct", [40, 42, 44, 46])
        sc = ScenarioService(st)
        rec = sc.run("OBJ-S", "param", {"metric": "load_pct", "delta_pct": 25, "limit": 60}, by="тест")
        self.assertEqual(rec["status"], "done")
        self.assertEqual(rec["marked"], "оценка (не факт)")
        self.assertAlmostEqual(rec["result"]["param_scenario"]["projected"], 57.5)
        self.assertFalse(rec["result"]["param_scenario"]["limit_breached"])
        # телеметрия и объекты не изменены (DGT-002)
        self.assertEqual(st.q("SELECT COUNT(*) c FROM telemetry WHERE object_id='OBJ-S'")[0]["c"], 4)

    def test_02_insufficient_data_honest_refusal(self):
        """При недостатке данных — честный отказ с запросом данных, а не догадка."""
        st = mem_store(); add_obj(st, "OBJ-S2", x=1, y=2)
        add_tele(st, "OBJ-S2", "rssi_dbm", [-70])  # одна точка
        rec = ScenarioService(st).run("OBJ-S2", "trend", {"metric": "rssi_dbm"}, by="тест")
        self.assertEqual(rec["status"], "insufficient_data")
        self.assertIn("request", rec)
        # сценарий НЕ записан как выполненный
        self.assertEqual(len(ScenarioService(st).list("OBJ-S2")), 0)

    def test_03_unknown_kind_rejected(self):
        """Незарегистрированный вид сценария отклоняется (тихая подмена запрещена)."""
        st = mem_store(); add_obj(st, "OBJ-S3")
        rec = ScenarioService(st).run("OBJ-S3", "magic", {}, by="тест")
        self.assertEqual(rec["status"], "error")
        self.assertIn("не поддержан", rec["error"])

    def test_04_dt5_requires_validated_scenario(self):
        """DT-5 присваивается только после независимой проверки сценария; не «через голову»."""
        st = mem_store(); tw = TwinService(st); sc = ScenarioService(st)
        add_obj(st, "OBJ-D5", x=5, y=6)
        st.x("""INSERT INTO calcs(run_id,function,model,mode,level,inputs_hash,payload,status,result_ref,passport,created,finished,created_by)
                VALUES('R1','RF-03','SPM','E','L1','h',?,'done',NULL,'{}',?,?,'т')""",
             (json.dumps({"stations": ["OBJ-D5"]}), time.time(), time.time()))
        add_tele(st, "OBJ-D5", "rssi_dbm", [-70, -71, -72])
        st.x("INSERT INTO audit(ts,user_login,role,action,object,class,result,prev_hash,hash) VALUES(?,?,?,?,?,?,?,?,?)",
             (time.time(), "т", "-", "протокол отклонений проект↔факт (0 расхождений)", "OBJ-D5", "data", "-", "", ""))
        self.assertEqual(tw.dt_level("OBJ-D5")["level"], "DT-4")
        rec = sc.run("OBJ-D5", "trend", {"metric": "rssi_dbm", "horizon": 3}, by="тест")
        self.assertEqual(rec["status"], "done")
        # сценарий есть, но не проверен независимо — DT-5 не присваивается
        self.assertEqual(tw.dt_level("OBJ-D5")["level"], "DT-4")
        v = sc.validate(rec["id"], "верификатор", "сверка с ручным расчётом тренда")
        self.assertEqual(v["status"], "validated")
        self.assertEqual(tw.dt_level("OBJ-D5")["level"], "DT-5")
        # валидация без основания отклоняется
        rec2 = sc.run("OBJ-D5", "degradation", {"mtbf_h": 5000, "mttr_h": 6, "factor": 0.5}, by="тест")
        self.assertEqual(sc.validate(rec2["id"], "в", "")["status"], "error")

    def test_05_degradation_uses_rel_kernel(self):
        """Сценарий деградации считает доступность ядром REL-01, а не «на глаз»."""
        st = mem_store(); add_obj(st, "OBJ-R")
        rec = ScenarioService(st).run("OBJ-R", "degradation", {"mtbf_h": 10000, "mttr_h": 5, "factor": 0.5}, by="тест")
        d = rec["result"]["degradation"]
        self.assertAlmostEqual(d["availability_base"], 10000 / 10005, places=5)
        self.assertAlmostEqual(d["availability_degraded"], 5000 / 5005, places=5)
        self.assertLess(d["delta"], 0)


class TestExplainUnit(unittest.TestCase):
    def test_01_explain_calc_structure(self):
        """AI-001: ответ содержит источники, версии, допущения, ограничения, статус."""
        passport = {"function": "RF-03", "model_id": "SPM", "model_version": "1.0.0", "mode": "Engineering",
                    "level": "L1", "inputs": {"stations": 2, "cell_m": 50}, "inputs_hash": "abc123def456",
                    "status": "done", "uncertainty_db": {"data": 2.0, "numeric": 0.1, "model_params": 1.5, "physical_model": 3.0},
                    "crs": "WGS84", "applicability": {"model_domain_ok": True}}
        e = explain_calc(passport)
        self.assertEqual(e["status"], "ok")
        for key in ("sources", "versions", "assumptions", "limitations", "confirmation_status"):
            self.assertIn(key, e)
        self.assertTrue(any("ТЗ §4.5.4 RF-03" in s.get("section", "") for s in e["sources"]))
        self.assertIn("данные: ±2.0 дБ", e["answer"])
        self.assertTrue(any("не подменяет расчётное ядро" in l for l in e["limitations"]))

    def test_02_explain_without_passport_requests_data(self):
        """При недостатке данных ИИ запрашивает данные (п. 4.10.2)."""
        e = explain_calc({})
        self.assertEqual(e["status"], "insufficient_data")
        self.assertIn("Запрашиваю данные", e["answer"])

    def test_03_explain_issue_and_unknown(self):
        e = explain_issue("loop", {"detail": "A→B→A"})
        self.assertEqual(e["status"], "ok")
        self.assertIn("A→B→A", e["answer"])
        self.assertTrue(e["limitations"])
        u = explain_issue("несуществующий")
        self.assertEqual(u["status"], "insufficient_data")

    def test_04_suggest_scenarios_data_driven(self):
        """Предложения сценариев — по фактической наполненности данных."""
        s = suggest_scenarios({"id": "OBJ-X"}, {"rssi_dbm": {"value": -70}}, has_calc=True)
        self.assertEqual(s["status"], "ok")
        kinds = {x["kind"] for x in s["suggestions"]}
        self.assertTrue(kinds <= set(SCENARIO_KINDS))
        empty = suggest_scenarios({"id": "OBJ-Y"}, {}, has_calc=False)
        self.assertTrue(any(x["data_needed"] for x in empty["suggestions"]))
        none = suggest_scenarios(None, {})
        self.assertEqual(none["status"], "insufficient_data")

    def test_05_policy_prohibitions_present(self):
        """Запреты §4.10.2 присутствуют в политике каждого объяснения."""
        self.assertTrue(any("не изменяет утверждённую конфигурацию" in p for p in AI_POLICY))
        self.assertTrue(any("не подтверждает техническую исправность" in p for p in AI_POLICY))
        self.assertTrue(any("не подменяет расчётное ядро" in p for p in AI_POLICY))


# ============ Часть 1б: юнит-тесты G4.2 (OPT-01/LCC-01) ============

class TestOptUnit(unittest.TestCase):
    def test_01_hard_constraint_blocks_best(self):
        """ENG-006: вариант, нарушающий обязательное ограничение, не может быть «лучшим»."""
        from afina.eng6.opt import optimize
        r = optimize(
            [{"id": "A", "cost": 100, "cover": 80}, {"id": "B", "cost": 10, "cover": 99}],
            [{"key": "cost", "name": "Стоимость", "direction": "min"},
             {"key": "cover", "name": "Покрытие", "direction": "max", "hard_min": 90}],
            [{"type": "numeric_bound", "field": "cost", "min": 50}])
        self.assertEqual(r["feasible_count"], 0)
        self.assertEqual(r["rejected_count"], 2)
        self.assertIsNone(r["best"])
        self.assertTrue(all(x["reason"] for x in r["rejected"]))

    def test_02_pareto_and_weights_separated(self):
        """Парето-фронт и взвешенное ранжирование — разные результаты; противоречие отмечено."""
        from afina.eng6.opt import optimize
        r = optimize(
            [{"id": "A", "cost": 100, "cover": 80}, {"id": "B", "cost": 60, "cover": 60},
             {"id": "C", "cost": 120, "cover": 70}],
            [{"key": "cost", "name": "Стоимость", "direction": "min", "weight": 3},
             {"key": "cover", "name": "Покрытие", "direction": "max", "weight": 1}])
        self.assertEqual(set(r["pareto_front"]), {"A", "B"})   # C доминируется A
        self.assertIn(r["best"]["id"], ("A", "B"))

    def test_03_unknown_constraint_type_rejected(self):
        from afina.eng6.opt import declarative_constraints
        with self.assertRaises(ValueError):
            declarative_constraints([{"type": "магия", "field": "x"}])

    def test_04_lcc_math(self):
        """LCC-01: TCO = CAPEX + PV(OPEX) − PV(утилизация); чувствительность ±20 %."""
        from afina.eng6.opt import lcc
        r = lcc(capex=1000.0, years=2, opex_per_year=100.0, discount=0.0, disposal=50.0)
        self.assertAlmostEqual(r["tco"], 1000 + 200 - 50)
        self.assertGreater(r["tco_sensitivity"]["plus20_opex"], r["tco"])
        self.assertLess(r["tco_sensitivity"]["minus20_opex"], r["tco"])


# ============ Часть 2: сквозные HTTP-тесты G4 ============
PORT = 8496
BASE = f"http://127.0.0.1:{PORT}/api/v1"


def call(method, path, body=None, token=None, expect=None):
    data = json.dumps(body).encode() if body is not None else None
    path = urllib.parse.quote(path, safe="/?&=%")
    req = urllib.request.Request(BASE + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            code, res = r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        code, res = e.code, json.loads(e.read().decode() or "{}")
    if expect is not None:
        assert code == expect, f"{method} {path}: ожидался {expect}, получен {code}: {res}"
    return code, res


class TestG4E2E(unittest.TestCase):
    httpd = None

    @classmethod
    def setUpClass(cls):
        from afina.server.app import create_server
        cls.td = tempfile.TemporaryDirectory()
        db = os.path.join(cls.td.name, "g4.db")
        cls.httpd, cls.app = create_server(db_path=db, port=PORT)
        cls.th = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.th.start()
        time.sleep(0.3)
        call("POST", "/register", {"login": "admin", "password": "s3cr3t!", "role": "Администратор системы"}, expect=200)
        cls.at = call("POST", "/login", {"login": "admin", "password": "s3cr3t!"}, expect=200)[1]["token"]
        call("POST", "/register", {"login": "eng1", "password": "p1", "role": "Инженер-расчётчик"}, token=cls.at, expect=200)
        call("POST", "/register", {"login": "ver1", "password": "p2", "role": "Инженер-верификатор"}, token=cls.at, expect=200)
        cls.et = call("POST", "/login", {"login": "eng1", "password": "p1"}, expect=200)[1]["token"]
        cls.vt = call("POST", "/login", {"login": "ver1", "password": "p2"}, expect=200)[1]["token"]

    @classmethod
    def tearDownClass(cls):
        if cls.httpd:
            cls.httpd.shutdown(); cls.httpd.server_close()
        cls.td.cleanup()

    def test_01_scenario_e2e_and_dt5(self):
        call("POST", "/objects", {"id": "OBJ-G4", "class": "COM", "x": 10, "y": 20, "client_id": "g4-1"},
             token=self.et, expect=200)
        for i, v in enumerate([50, 52, 54, 56]):
            call("POST", "/telemetry", {"object_id": "OBJ-G4", "metric": "load_pct", "value": v, "ts": time.time() + i},
                 token=self.et, expect=200)
        r = call("POST", "/twins/OBJ-G4/scenario", {"kind": "param", "params": {"metric": "load_pct", "delta_pct": 20, "limit": 80}},
                 token=self.et, expect=200)[1]
        self.assertEqual(r["status"], "done")
        self.assertEqual(r["marked"], "оценка (не факт)")
        lst = call("GET", "/scenarios?object_id=OBJ-G4", token=self.et, expect=200)[1]["scenarios"]
        self.assertEqual(len(lst), 1)
        # валидация сценария — только роль с правом verify (RBAC)
        code, _ = call("POST", f"/scenarios/{lst[0]['id']}/validate", {"basis": "сверка"}, token=self.et)
        self.assertEqual(code, 403)
        v = call("POST", f"/scenarios/{lst[0]['id']}/validate", {"basis": "сверка с ручным расчётом"},
                 token=self.vt, expect=200)[1]
        self.assertEqual(v["status"], "validated")

    def test_02_ai_explain_suggest_and_disable(self):
        e = call("POST", "/ai/explain", {"passport": {"function": "RF-03", "model_id": "SPM", "model_version": "1.0.0",
                                                      "status": "done", "inputs": {}, "uncertainty_db": {"data": 2.0}}},
                 token=self.et, expect=200)[1]
        self.assertEqual(e["status"], "ok")
        self.assertTrue(e["limitations"])
        sg = call("POST", "/ai/suggest", {"object_id": "OBJ-G4"}, token=self.et, expect=200)[1]
        self.assertEqual(sg["status"], "ok")
        self.assertTrue(sg["suggestions"])
        # AI-003: отключение ИИ не ломает ГИС/ядро
        self.app.ai_enabled = False
        d = call("POST", "/ai/explain", {"passport": {}}, token=self.et, expect=200)[1]
        self.assertEqual(d["status"], "disabled")
        d2 = call("POST", "/ai/ask", {"q": "что такое RF-03?"}, token=self.et, expect=200)[1]
        self.assertEqual(d2["status"], "disabled")
        h = call("GET", "/twins/OBJ-G4", token=self.et, expect=200)[1]
        self.assertIn("dt", h)  # двойник работает без ИИ
        self.app.ai_enabled = True

    def test_03_opt01_lcc01_as_service(self):
        """G4.2: OPT-01 и LCC-01 — через очередь расчётов, с паспортом и аудитом."""
        j = call("POST", "/calc", {"function": "OPT-01",
                                   "variants": [{"id": "В1", "cost": 100, "cover": 80, "vendor": "РФ"},
                                                {"id": "В2", "cost": 40, "cover": 97, "vendor": "неизвестен"},
                                                {"id": "В3", "cost": 130, "cover": 75, "vendor": "РФ"}],
                                   "criteria": [{"key": "cost", "name": "Стоимость", "direction": "min", "weight": 2, "hard_max": 150},
                                                {"key": "cover", "name": "Покрытие %", "direction": "max", "weight": 1, "hard_min": 60}],
                                   "constraints": [{"type": "subset_of", "field": "vendor", "values": ["РФ"]}]},
                 token=self.et, expect=202)[1]
        for _ in range(50):
            st = call("GET", f"/calc/{j['job_id']}", token=self.et, expect=200)[1]
            if st["status"] in ("done", "error"): break
            time.sleep(0.1)
        self.assertEqual(st["status"], "done")
        res = st["result"]
        self.assertEqual(res["feasible_count"], 2)
        self.assertEqual(res["rejected"][0]["variant"]["id"], "В2")
        self.assertIn("вне допустимого множества", res["rejected"][0]["reason"])
        self.assertNotIn("В2", res["pareto_front"])
        self.assertEqual(res["passport"]["function"], "OPT-01")
        # LCC-01
        j2 = call("POST", "/calc", {"function": "LCC-01", "capex": 1000000, "years": 10,
                                    "opex_per_year": 120000, "discount": 0.08},
                  token=self.et, expect=202)[1]
        for _ in range(50):
            st2 = call("GET", f"/calc/{j2['job_id']}", token=self.et, expect=200)[1]
            if st2["status"] in ("done", "error"): break
            time.sleep(0.1)
        self.assertEqual(st2["status"], "done")
        self.assertIn("tco", st2["result"])
        self.assertIn("tco_sensitivity", st2["result"])
        # незарегистрированная функция по-прежнему отклоняется (тихая подмена запрещена)
        call("POST", "/calc", {"function": "MAGIC-99"}, token=self.et, expect=400)


if __name__ == "__main__":
    unittest.main(verbosity=2)
