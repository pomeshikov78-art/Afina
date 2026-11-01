# -*- coding: utf-8 -*-
"""unified/bridge/tests/test_comm_sim.py — тесты моделирования системы связи (проход №10).

Ключевые защиты:
  * fspl_db/noise_floor_dbm сверяются с py_rf линии A (пара XVER) — ловит
    ошибки констант (баг первой редакции: sqrt из скорости света);
  * детерминизм simulate_comm_system (повтор побитово);
  * аналитика доступности ⇄ Монте-Карло (Δ ≤ 0.02);
  * кросс-чек BER против вендора ENG6 (Δ ≤ 1e-6; skip без node);
  * здравый смысл: SNR убывает с расстоянием, доступность монотонна.
"""
import math
import os
import shutil
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
BRIDGE = os.path.dirname(HERE)
REPO = os.path.dirname(os.path.dirname(BRIDGE))
sys.path.insert(0, BRIDGE)
sys.path.insert(0, os.path.join(REPO, "afina", "src"))

import comm_sim  # noqa: E402

HAS_NODE = shutil.which("node") is not None

FAST_SCENARIO = {
    "f_mhz": 2400.0, "tx_dbm": 10.0, "tx_gain_dbi": 2.0, "rx_gain_dbi": 2.0,
    "bw_khz": 5000.0, "nf_db": 6.0, "mod": "QPSK",
    "distances_km": [1.0, 2.0], "fading": "rayleigh", "seed": 555,
    "block_len": 32, "n_blocks": 150, "pfa_target": 0.05, "noise_kind": "awgn",
}


class TestLinkFormulas(unittest.TestCase):
    def test_fspl_matches_line_a(self):
        """fspl_db ⇄ py_rf.path_loss_db('FSPL') — та же пара, что XVER (Δ≤2.1e-4)."""
        from afina.eng6 import rf as py_rf
        for f, d in ((150.0, 1.0), (450.0, 5.0), (2400.0, 0.3), (5800.0, 20.0)):
            a = comm_sim.fspl_db(f, d)
            b = py_rf.path_loss_db("FSPL", f, d, 30.0, 30.0)
            self.assertAlmostEqual(a, b, delta=2.1e-4, msg=f"FSPL {f} МГц {d} км")

    def test_noise_floor_matches_line_a(self):
        from afina.eng6 import rf as py_rf
        for bw_khz, nf in ((25.0, 3.0), (5000.0, 6.0), (36000.0, 10.0)):
            a = comm_sim.noise_floor_dbm(bw_khz, nf)
            b = py_rf.K_BOLTZMANN_DB + 10.0 * math.log10(bw_khz * 1e3) + nf
            self.assertAlmostEqual(a, b, places=9, msg=f"kTB {bw_khz} кГц NF {nf}")

    def test_budget_sanity(self):
        lb = comm_sim.link_budget(2400.0, 1.0, 10.0, 2.0, 2.0, 5000.0, 6.0)
        self.assertAlmostEqual(lb["fspl_db"], 100.05, delta=0.05)
        # −174 + 10·lg(5·10⁶) + 6 = −101.010 (не ровно −101!)
        self.assertAlmostEqual(lb["noise_dbm"], -101.0103, delta=0.001)
        self.assertAlmostEqual(lb["snr_db"], lb["rx_dbm"] - lb["noise_dbm"], places=9)
        lb2 = comm_sim.link_budget(2400.0, 2.0, 10.0, 2.0, 2.0, 5000.0, 6.0)
        self.assertLess(lb2["snr_db"], lb["snr_db"] - 5.9)   # 2× расстояние → −6 дБ


class TestAvailabilityAndBer(unittest.TestCase):
    def test_availability_analytic_vs_mc(self):
        av = comm_sim.availability_rayleigh(15.0, 11.0, n=20000, seed=1)
        self.assertAlmostEqual(av["analytic"], math.exp(-10 ** 1.1 / 10 ** 1.5), places=9)
        self.assertLessEqual(av["delta"], 0.02)

    def test_availability_limits(self):
        hi = comm_sim.availability_rayleigh(40.0, 11.0, n=5000, seed=2)
        lo = comm_sim.availability_rayleigh(0.0, 11.0, n=5000, seed=2)
        self.assertGreater(hi["analytic"], 0.99)
        self.assertLess(lo["analytic"], 0.09)

    def test_ber_fading_worse_than_flat(self):
        r = comm_sim.mean_ber_fading("QPSK", 12.0, fading="rayleigh", n=3000, seed=3)
        self.assertGreater(r["mean"], r["flat"])   # замирания ухудшают средний BER


class TestSimulate(unittest.TestCase):
    def test_determinism(self):
        a = comm_sim.simulate_comm_system(FAST_SCENARIO)
        b = comm_sim.simulate_comm_system(FAST_SCENARIO)
        a.pop("ts_utc"); b.pop("ts_utc")
        self.assertEqual(a, b)

    def test_protocol_shape(self):
        rep = comm_sim.simulate_comm_system(FAST_SCENARIO)
        for k in ("doc", "rev", "scenario", "conventions", "xver_basis",
                  "method_basis", "rows", "determinism"):
            self.assertIn(k, rep)
        self.assertEqual(rep["doc"], "ПРОТОКОЛ_SIM_SVYAZ")
        for r in rep["rows"]:
            self.assertIn("availability", r)
            self.assertIn("detection", r)
            for det in ("energy", "likelihood", "neural"):
                self.assertIn(det, r["detection"])
                self.assertGreaterEqual(r["detection"][det]["pd"], 0.0)
                self.assertLessEqual(r["detection"][det]["pd"], 1.0)
        md = comm_sim.protocol_markdown(rep)
        self.assertIn("Честные ограничения", md)
        self.assertIn("Кросс-чек BER", md)

    def test_snr_decreases_with_distance(self):
        rep = comm_sim.simulate_comm_system(FAST_SCENARIO)
        snrs = [r["snr_db"] for r in rep["rows"]]
        self.assertTrue(all(a > b for a, b in zip(snrs, snrs[1:])))

    @unittest.skipUnless(HAS_NODE, "node недоступен")
    def test_eng6_crosscheck(self):
        rep = comm_sim.simulate_comm_system(FAST_SCENARIO)
        cc = rep.get("eng6_crosscheck")
        self.assertTrue(cc, "кросс-чек с вендором должен выполниться при доступном node")
        self.assertLessEqual(rep["eng6_crosscheck_max_delta"], 1e-6)


if __name__ == "__main__":
    unittest.main()
