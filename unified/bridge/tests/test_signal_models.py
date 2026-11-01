# -*- coding: utf-8 -*-
"""unified/bridge/tests/test_signal_models.py — тесты сигнального контура (проход №10).

Проверяют: Q-функцию и BER-формулы (против эталонов и вендора), генераторы
каналов (статистика + детерминизм), МЛП (обучаемость, воспроизводимость),
обнаружители (калибровка Pfa, монотонность Pd, преимущество NN/LR над
энергетическим при полигауссовской помехе [7]), детерминизм эксперимента.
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

import signal_models as sm  # noqa: E402

HAS_NODE = shutil.which("node") is not None


class TestQFuncAndBer(unittest.TestCase):
    def test_q_reference(self):
        self.assertAlmostEqual(sm.q_func(0.0), 0.5, places=12)
        self.assertAlmostEqual(sm.q_func(1.959964), 0.025, places=6)
        self.assertAlmostEqual(sm.q_func(4.472136), 3.872e-06, delta=1e-9)

    def test_ber_reference(self):
        # QPSK@10дБ = Q(√20) ≈ 3.8721e-6 — эталон из вендора ENG6 (берUncoded)
        self.assertAlmostEqual(sm.ber_uncoded("QPSK", 10.0), 3.872108e-06, delta=1e-11)
        # 16QAM@10дБ: 0.75·Q(√(20)/√5)=0.75·Q(2) ≈ 0.0170626
        self.assertAlmostEqual(sm.ber_uncoded("16QAM", 10.0), 0.01706260, delta=1e-8)
        # BPSK == QPSK == GMSK в формулах ENG6
        for m in ("BPSK", "GMSK"):
            self.assertAlmostEqual(sm.ber_uncoded(m, 7.0), sm.ber_uncoded("QPSK", 7.0), places=15)
        # монотонность: BER убывает с SNR
        seq = [sm.ber_uncoded("QPSK", s) for s in (0, 3, 6, 9, 12, 15)]
        self.assertTrue(all(a > b for a, b in zip(seq, seq[1:])))

    def test_mods_req(self):
        self.assertEqual(sm.MODS_REQ_DB["QPSK"], 11.0)   # ENG6.MODS.req
        self.assertEqual(sm.MODS_REQ_DB["16QAM"], 18.0)

    @unittest.skipUnless(HAS_NODE, "node недоступен")
    def test_ber_matches_vendor(self):
        """BER Python ⇄ ENG6.berUncoded через зонд — побитово в допуске XVER."""
        from backend_arc002 import Eng6ProbeBackend
        probe = Eng6ProbeBackend()
        for mod in ("QPSK", "16QAM"):
            rows = probe._eval_raw([{"model": "ber_uncoded", "mod": mod, "snr_db": s}
                                    for s in (0.0, 5.0, 10.0, 15.0, 20.0)])
            for s, r in zip((0.0, 5.0, 10.0, 15.0, 20.0), rows):
                self.assertTrue(r.get("ok"), r)
                self.assertAlmostEqual(sm.ber_uncoded(mod, s), float(r["value"]), delta=1e-6,
                                       msg=f"{mod}@{s}дБ")


class TestGenerators(unittest.TestCase):
    def test_rayleigh_stats_and_determinism(self):
        g = sm.rayleigh_power_gains(20000, 42)
        g2 = sm.rayleigh_power_gains(20000, 42)
        self.assertEqual(g, g2)                                  # детерминизм
        mean = sum(g) / len(g)
        self.assertAlmostEqual(mean, 1.0, delta=0.05)            # E[|h|²]=1
        self.assertTrue(all(v >= 0 for v in g))

    def test_rice_limits(self):
        # K→∞ (40 дБ): замираний почти нет, g≈1
        g = sm.rice_power_gains(5000, 40.0, 7)
        mean = sum(g) / len(g)
        var = sum((v - mean) ** 2 for v in g) / len(g)
        self.assertAlmostEqual(mean, 1.0, delta=0.02)
        self.assertLess(var, 0.01)
        # K→−∞ дБ (−30 дБ = k_lin 0.001) → рэлей: E[g]=1, var≈1
        # (ВНИМАНИЕ: K=0 дБ — это k_lin=1, НЕ рэлей; var(g)=0.75 — проверено)
        g0 = sm.rice_power_gains(20000, -30.0, 7)
        mean0 = sum(g0) / len(g0)
        var0 = sum((v - mean0) ** 2 for v in g0) / len(g0)
        self.assertAlmostEqual(mean0, 1.0, delta=0.05)
        self.assertAlmostEqual(var0, 1.0, delta=0.15)
        # K=0 дБ (k_lin=1): var = 4a²c²+4c⁴ = 0.75 — аналитика райса
        gk = sm.rice_power_gains(20000, 0.0, 7)
        meank = sum(gk) / len(gk)
        vark = sum((v - meank) ** 2 for v in gk) / len(gk)
        self.assertAlmostEqual(meank, 1.0, delta=0.05)
        self.assertAlmostEqual(vark, 0.75, delta=0.08)

    def test_polygaussian_second_moment(self):
        comps = [(0.9, 0.0, 1.0), (0.1, 0.0, 3.0)]   # E[x²] = 0.9·1 + 0.1·9 = 1.8
        x = sm.polygaussian_samples(30000, comps, 5)
        x2 = sm.polygaussian_samples(30000, comps, 5)
        self.assertEqual(x, x2)                       # детерминизм
        m2 = sum(v * v for v in x) / len(x)
        self.assertAlmostEqual(m2, 1.8, delta=0.1)
        with self.assertRaises(ValueError):
            sm.polygaussian_samples(10, [(0.5, 0, 1), (0.4, 0, 1)], 1)   # Σw≠1


class TestMlp(unittest.TestCase):
    def test_xor_learnable_and_deterministic(self):
        X = [[0.0, 0.0], [0.0, 1.0], [1.0, 0.0], [1.0, 1.0]]
        y = [0, 1, 1, 0]
        m1 = sm.MLP(2, 4, seed=3, lr=0.3).fit(X, y, epochs=800, seed=3)
        m2 = sm.MLP(2, 4, seed=3, lr=0.3).fit(X, y, epochs=800, seed=3)
        self.assertEqual(m1.weights(), m2.weights())          # воспроизводимость обучения
        ok = sum(1 for xi, yi in zip(X, y) if (m1.score(xi) >= 0.5) == bool(yi))
        self.assertEqual(ok, 4, "XOR должен быть выучен")

    def test_different_seed_diverges_or_converges(self):
        # разные зёрна — разные траектории весов (не обязаны совпадать побитово)
        X = [[0.0, 0.0], [0.0, 1.0], [1.0, 0.0], [1.0, 1.0]]
        y = [0, 1, 1, 0]
        a = sm.MLP(2, 4, seed=1).fit(X, y, epochs=100, seed=1).weights()
        b = sm.MLP(2, 4, seed=2).fit(X, y, epochs=100, seed=2).weights()
        self.assertNotEqual(a["w1"], b["w1"])


class TestDetectors(unittest.TestCase):
    def test_energy_pfa_calibration(self):
        sampler = sm.awgn_noise(1.0)
        h0 = sm.make_blocks(2000, 48, 0.0, sampler, 11)
        det = sm.EnergyDetector.calibrate(h0, 0.05)
        pfa = sum(1 for b in h0 if det.decide(b)) / len(h0)
        self.assertAlmostEqual(pfa, 0.05, delta=0.015)

    def test_pd_monotonic_in_snr(self):
        pds = []
        for snr in (-14.0, -11.0, -8.0, -5.0):
            r = sm.detection_experiment(snr_db=snr, n_blocks=250, block_len=48, seed=5)
            pds.append(r["energy"]["pd"])
        self.assertTrue(all(a <= b + 0.03 for a, b in zip(pds, pds[1:])),
                        f"Pd энергетического должен расти с SNR: {pds}")

    def test_nn_beats_energy_in_polygauss(self):
        """Ключевой эффект [2][7]: при полигауссовской помехе NN ≫ энергетического."""
        r = sm.detection_experiment(snr_db=-10.0, n_blocks=400, block_len=64, seed=99,
                                    noise_kind="polygauss",
                                    pg_components=[(0.85, 0.0, 1.0), (0.15, 0.0, 3.5)])
        self.assertGreater(r["neural"]["pd"], r["energy"]["pd"] + 0.3,
                           f"NN должен превосходить энергетический: {r['neural']} vs {r['energy']}")
        self.assertGreaterEqual(r["likelihood"]["pd"], r["neural"]["pd"] - 0.1,
                                "LR (известные статистики) — ориентир оптимальности")

    def test_nn_approaches_lr_in_awgn(self):
        """В AWGN МЛП приближается к LR [4]: |Pd_nn − Pd_lr| ≤ 0.08."""
        r = sm.detection_experiment(snr_db=-11.0, n_blocks=400, block_len=64, seed=77)
        self.assertLessEqual(abs(r["neural"]["pd"] - r["likelihood"]["pd"]), 0.08,
                             f"NN ≈ LR в AWGN: {r['neural']['pd']} vs {r['likelihood']['pd']}")

    def test_experiment_determinism(self):
        a = sm.detection_experiment(snr_db=-10.0, n_blocks=120, block_len=32, seed=9)
        b = sm.detection_experiment(snr_db=-10.0, n_blocks=120, block_len=32, seed=9)
        self.assertEqual(a, b)

    def test_pfa_targets_respected(self):
        r = sm.detection_experiment(snr_db=-9.0, n_blocks=400, block_len=64, seed=3, pfa_target=0.1)
        for k in ("energy", "likelihood", "neural"):
            self.assertLessEqual(r[k]["pfa_emp"], 0.14, f"{k}: Pfa вышла за целевую+МК-дрейф")


if __name__ == "__main__":
    unittest.main()
