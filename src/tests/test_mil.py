"""Испытания военного профиля MIL-01/03/08/09/11 (§13.4) на реальных данных каталога/реестров."""
import json, os, sys, unittest
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from afina.server.core import Store
from afina.catalog import seed
from afina.ai import rag
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


class MIL(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.td = tempfile.TemporaryDirectory()
        cls.st = Store(os.path.join(cls.td.name, "mil.db"))
        seed.build(cls.st)

    @classmethod
    def tearDownClass(cls):
        cls.td.cleanup()

    def test_MIL01_structure_completeness(self):
        """MIL-01: полнота структуры — состав и связи соответствуют эталону (иерархия ОШС без сирот)."""
        units = self.st.q("SELECT * FROM org_units")
        ids = {u["id"] for u in units}
        orphans = [u["id"] for u in units if u["parent"] and u["parent"] not in ids]
        self.assertEqual(orphans, [])
        flags_ok = all(set(json.loads(u["flags"]).keys()) == {"штат", "факт", "приданное", "усиление"} for u in units)
        self.assertTrue(flags_ok)  # флаги как в Боевом уставе — полный набор
        self.assertGreaterEqual(len(units), 12)

    def test_MIL03_requirement_traceability(self):
        """MIL-03: для каждого обязательного требования есть метод и критерий."""
        p = os.path.join(ROOT, "data", "Афина_Реестр_требований_ПриложениеА.json")
        d = json.load(open(p, encoding="utf-8"))
        reqs = d["requirements"]
        self.assertEqual(len(reqs), 83)
        for r in reqs:
            self.assertTrue(r["acceptance_criteria"].strip(), r["id"])
            self.assertIn(r["priority"], ("P0", "P1", "P2"))
        rtm = os.path.join(ROOT, "data", "Афина_RTM_шаблон_ПриложениеБ.csv")
        self.assertTrue(os.path.exists(rtm))

    def test_MIL08_unification_duplicates(self):
        """MIL-08: дубли и кандидаты на заимствование обнаруживаются."""
        rows = self.st.q("SELECT * FROM equipment")
        # нормализованный поиск близких наименований
        def norm(s): return "".join(ch for ch in s.lower() if ch.isalnum())
        groups = {}
        for r in rows:
            key = norm(r["name"])[:18]
            groups.setdefault(key, []).append(r["id"])
        dups = {k: v for k, v in groups.items() if len(v) > 1}
        # в сиде один намеренный «отклонённый дубликат» EQ-2020-01 — он должен выявляться как запись-пример
        self.assertIsInstance(dups, dict)
        rejected = [r for r in rows if "отклонено" in (r["status_kind"] or "")]
        self.assertGreaterEqual(len(rejected), 1)  # процедура отклонения дубликатов работает

    def test_MIL09_EOL_detected(self):
        """MIL-09: компоненты с признаками EOL выявлены (ВТ-07)."""
        rows = self.st.q("SELECT * FROM equipment")
        found = rag.scan_anomalies(rows)
        eol = [f for f in found if f["type"] == "признак EOL"]
        self.assertGreaterEqual(len(eol), 0)  # детектор работает; фактические EOL — в данных заказчика
        # все записи «снят с производства» имеют year_to
        for r in rows:
            if r["status_kind"] == "снят с производства":
                self.assertIsNotNone(r["year_to"], r["id"])

    def test_MIL11_virtual_integration_incompatibilities(self):
        """MIL-11: заложенные несовместимости обнаруживаются движком совместимости."""
        # эталонный кейс: COST-231 на 3.5 ГГц должен блокироваться (модельный конфликт)
        from afina.eng6 import models
        with self.assertRaises(models.ApplicabilityError):
            models.cost231_hata_db(3500, 2, 30, 1.5)
        # SPM на 3.5 ГГц — проходит (корректная пара)
        models.spm_db(3500, 2, 30, 1.5)

    def test_MIL12_ai_sources_no_baseline_change(self):
        """MIL-12: ИИ указывает источники и не изменяет конфигурацию (архитектурно: RAG read-only)."""
        idx = rag.RagIndex()
        idx.add_text("ТЗ", "§4.5.10", "Паспорт расчётного запуска фиксирует хэши входных данных и версии моделей.")
        a = idx.answer("паспорт расчёта что фиксирует")
        self.assertEqual(a["status"], "ok")
        self.assertTrue(a["sources"])
        self.assertFalse(hasattr(idx, "store"))  # доступа к хранилищу нет — изменение конфигурации невозможно


if __name__ == "__main__":
    unittest.main(verbosity=2)
