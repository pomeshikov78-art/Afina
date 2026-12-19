"""Тесты XVER-пары ESM_PDET: ENG6.esmPdet ⇄ Нейман—Пирсон (радиомониторинг [8]).

OBS-16 закрыт: спаривание выполнено на мини-сценарии emitter/detector (объекты).
OBS-17 (новый): вендор вычисляет Q(√(2γ)−thr) = 1 − Pd — комплементарность
измерена и задокументирована; ALIGNED применяет XVER-ESM-COMPLEMENT (b → 1−b).
Вендор не изменяется (§9.3.1 Доп. №2).
"""
import math
import os
import shutil
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from backend_arc002 import (ALIGNMENTS, PAIRED_MODELS, Eng6ProbeBackend,  # noqa: E402
                            PythonRefBackend, verify_arc002)

HAS_NODE = shutil.which("node") is not None


def esm_point(f=900.0, d=5.0, h_em=30.0, h_det=10.0, tx=30.0, tx_g=6.0,
              det_g=6.0, sens=-80.0, gamma=12.0):
    return {"model": "ESM_PDET", "f_mhz": f, "d_km": d,
            "h_em_m": h_em, "h_det_m": h_det,
            "tx_dbm": tx, "tx_gain_dbi": tx_g,
            "det_gain_dbi": det_g, "det_sens_dbm": sens, "gamma": gamma}


class TestEsmPythonSide(unittest.TestCase):
    """Python-сторона: физическая Pd по Нейману—Пирсону на примитивах линии A."""

    def setUp(self):
        self.b = PythonRefBackend()

    def test_monotone_decreasing_with_distance(self):
        # сильный сигнал близко → Pd≈1; далеко → Pd≈0 (физика, а не инверсия вендора)
        pds = [self.b.evaluate(esm_point(d=d)) for d in (1.0, 5.0, 12.0, 20.0)]
        self.assertGreater(pds[0], 0.99)
        self.assertLess(pds[-1], 0.01)
        for hi, lo in zip(pds, pds[1:]):
            self.assertGreaterEqual(hi, lo)

    def test_higher_threshold_lower_pd(self):
        lo = self.b.evaluate(esm_point(gamma=6.0))
        hi = self.b.evaluate(esm_point(gamma=12.0))
        self.assertGreater(lo, hi)

    def test_sens_semantics(self):
        # sens на 10 дБ выше (хуже детектор) → l на 10 дБ ниже → Pd ниже.
        # Точка с промежуточным SNR (d=20 км, thr=6): без насыщения Pd≈1.
        good = self.b.evaluate(esm_point(d=20.0, sens=-100.0, gamma=6.0))
        bad = self.b.evaluate(esm_point(d=20.0, sens=-90.0, gamma=6.0))
        self.assertGreater(good, bad)
        self.assertLess(bad, 0.9)

    def test_range_and_determinism(self):
        p = esm_point()
        v1, v2 = self.b.evaluate(p), self.b.evaluate(p)
        self.assertEqual(v1, v2)
        self.assertGreaterEqual(v1, 0.0)
        self.assertLessEqual(v1, 1.0)


@unittest.skipUnless(HAS_NODE, "node недоступен")
class TestEsmVendorPair(unittest.TestCase):
    """Живой вендор: объекты сценария, комплементарность RAW, PASS в ALIGNED."""

    def setUp(self):
        self.a = PythonRefBackend()
        self.b = Eng6ProbeBackend()

    def test_probe_finite_with_objects(self):
        # OBS-16: на скалярах NaN; зонд строит объекты emitter/detector → finite [0,1]
        v = self.b.evaluate(esm_point())
        self.assertTrue(math.isfinite(v))
        self.assertGreaterEqual(v, 0.0)
        self.assertLessEqual(v, 1.0)

    def test_raw_complement_measured(self):
        # RAW-факт OBS-17: Pd_python + esmPdet_vendor = 1 (в допуске erfc-аппроксимаций)
        for p in (esm_point(d=1.0), esm_point(d=5.0), esm_point(d=20.0),
                  esm_point(f=2400.0, d=2.0, tx=40.0, tx_g=0.0, sens=-100.0, gamma=6.0),
                  esm_point(f=100.0, d=0.5, tx=40.0, tx_g=0.0, sens=-100.0, gamma=6.0)):
            pa, pb = self.a.evaluate(p), self.b.evaluate(p)
            self.assertAlmostEqual(pa + pb, 1.0, delta=2e-6,
                                   msg=f"комплементарность нарушена: {p}")

    def test_vendor_inversion_direction(self):
        # инверсия вендора: близко (сильный сигнал) → esmPdet≈0; далеко → ≈1
        near = self.b.evaluate(esm_point(d=1.0))
        far = self.b.evaluate(esm_point(d=20.0))
        self.assertLess(near, 0.01)
        self.assertGreater(far, 0.99)

    def test_branch_boundary_1500_1501(self):
        # 1500 МГц — Hata-ветка; 1501 МГц — FSPL-ветка; обе согласуются после complement
        for f in (1500.0, 1501.0):
            p = esm_point(f=f, d=5.0)
            pa = self.a.evaluate(p)
            pb = 1.0 - self.b.evaluate(p)
            self.assertAlmostEqual(pa, pb, delta=1e-6, msg=f"f={f}")

    def test_clamps_f_d_l(self):
        # клампы вендора: f≥30 МГц, d≥0.1 км (FSPL-ветка), l∈[−60,60] дБ
        edges = (
            esm_point(f=10.0, d=0.01),                                   # f→30, d→0.1, l>+60
            esm_point(f=5800.0, d=50.0, tx=10.0, tx_g=0.0,
                      det_g=0.0, sens=-60.0),                            # l<−60
            esm_point(f=2400.0, d=0.05, tx=40.0, tx_g=0.0,
                      sens=-100.0, gamma=6.0),                           # d→0.1, l>+60
        )
        for p in edges:
            pa = self.a.evaluate(p)
            pb = 1.0 - self.b.evaluate(p)
            self.assertAlmostEqual(pa, pb, delta=1e-6, msg=f"краевой режим: {p}")

    def test_aligned_stage_pass(self):
        grid = [esm_point(f=f, d=d)
                for f in (150.0, 900.0, 1500.0)
                for d in (1.0, 5.0, 20.0)]
        grid += [esm_point(f=2400.0, d=2.0, tx=40.0, tx_g=0.0, sens=-100.0, gamma=6.0),
                 esm_point(f=10.0, d=0.01),
                 esm_point(f=5800.0, d=50.0, tx=10.0, tx_g=0.0, det_g=0.0, sens=-60.0)]
        proto = verify_arc002(self.a, self.b, grid)
        self.assertEqual(proto["verdict"], "PASS")
        rows = proto["stages"]["aligned"]["rows"]
        self.assertTrue(all(r["verdict"] == "CONSISTENT" for r in rows))
        self.assertTrue(all(r.get("alignment_id") == "XVER-ESM-COMPLEMENT" for r in rows))
        # RAW при этом НЕ в допуске (комплементарность — измеренный факт, не подгонка)
        raw_bad = [r for r in proto["stages"]["raw"]["rows"]
                   if r["verdict"] not in ("CONSISTENT",)]
        self.assertGreater(len(raw_bad), 0)

    def test_alignment_registered(self):
        self.assertIn("ESM_PDET", PAIRED_MODELS)
        self.assertIn("ESM_PDET", ALIGNMENTS)
        self.assertTrue(ALIGNMENTS["ESM_PDET"]["b_complement"])
        self.assertEqual(ALIGNMENTS["ESM_PDET"]["id"], "XVER-ESM-COMPLEMENT")


if __name__ == "__main__":
    unittest.main()
