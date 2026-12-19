"""Тесты нейрофильтрации [1]: пространство состояний, Калман ⇄ Элман (BPTT).

Регрессионные пороги — защита измеренных эффектов протокола FILT_NEURO
(проход №11, зерно 20261219): linear_gaussian ratio 1.027 (≤1.35),
nonlinear 0.940 (<1.0), heavy_tail 0.962 (<1.0). Пороги не подгоняются
под результат: при деградации обучения тест обязан упасть.
"""
import math
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import neuro_filter as nf  # noqa: E402

SEED = 20261219
SMALL = dict(n_seq=16, n_steps=32, n_hidden=5, epochs=90)


class TestStateSpace(unittest.TestCase):
    def test_gm_deterministic(self):
        t1 = nf.gm_trajectories(4, 20, 0.9, 0.3, 0.5, SEED)
        t2 = nf.gm_trajectories(4, 20, 0.9, 0.3, 0.5, SEED)
        self.assertEqual(t1, t2)
        t3 = nf.gm_trajectories(4, 20, 0.9, 0.3, 0.5, SEED + 1)
        self.assertNotEqual(t1, t3)

    def test_nonlinear_drift_stable(self):
        # устойчивый дрейф a+2c<1: траектории не расходятся (первая редакция
        # с a=0.9, c=0.6 давала расходимость — зафиксировано в журнале прохода)
        tr = nf.gm_trajectories(8, 200, 0.5, 0.3, 0.5, SEED, dynamics="nonlinear", c_nl=0.2)
        for xs, _ys in tr:
            self.assertLess(max(abs(x) for x in xs), 10.0)

    def test_kalman_steady_state_riccati(self):
        ss = nf.kalman_steady_state(0.9, 0.3, 0.5)
        a, q, r = 0.9, 0.3, 0.5
        # неподвижная точка Риккати: p_pred = a²·p_post + q²; gain = p_pred/(p_pred+r²)
        self.assertAlmostEqual(ss["p_pred"], a * a * ss["p_post"] + q * q, places=9)
        self.assertAlmostEqual(ss["gain"], ss["p_pred"] / (ss["p_pred"] + r * r), places=9)
        self.assertAlmostEqual(ss["rmse_theory"], math.sqrt(ss["p_post"]), places=9)

    def test_kalman_rmse_near_theory(self):
        tr = nf.gm_trajectories(64, 60, 0.9, 0.3, 0.5, SEED)
        errs = [nf._rmse(nf.kalman_filter(ys, 0.9, 0.3, 0.5), xs) for xs, ys in tr]
        emp = sum(errs) / len(errs)
        theory = nf.kalman_steady_state(0.9, 0.3, 0.5)["rmse_theory"]
        self.assertAlmostEqual(emp, theory, delta=0.15 * theory)

    def test_kalman_beats_raw_observations(self):
        tr = nf.gm_trajectories(16, 60, 0.9, 0.3, 0.5, SEED)
        k = sum(nf._rmse(nf.kalman_filter(ys, 0.9, 0.3, 0.5), xs) for xs, ys in tr)
        raw = sum(nf._rmse(ys, xs) for xs, ys in tr)
        self.assertLess(k, raw)


class TestElman(unittest.TestCase):
    def test_deterministic_fit_and_predict(self):
        data = nf.gm_trajectories(6, 24, 0.9, 0.3, 0.5, SEED)
        n1, n2 = nf.ElmanFilter(4, SEED), nf.ElmanFilter(4, SEED)
        l1, l2 = n1.fit(data, epochs=12), n2.fit(data, epochs=12)
        self.assertEqual(l1, l2)
        self.assertEqual(n1.predict(data[0][1]), n2.predict(data[0][1]))

    def test_fit_reduces_loss(self):
        data = nf.gm_trajectories(12, 32, 0.9, 0.3, 0.5, SEED)
        net = nf.ElmanFilter(5, SEED)
        log = net.fit(data, epochs=60)
        self.assertLess(log["loss_last"], log["loss_first"])

    def test_nn_approximates_optimum_linear_gaussian(self):
        # эффект [4]: в линейно-гауссовом случае нейросеть приближается к
        # статистически оптимальному Калману (измерено 1.027…1.043)
        r = nf.filter_experiment("linear_gaussian", seed=SEED, **SMALL)
        self.assertLessEqual(r["ratio_nn_to_kalman"], 1.35)

    def test_nn_beats_mismatched_nonlinear(self):
        # эффект [7]: Калман не знает нелинейный член дрейфа — деградация классики
        r = nf.filter_experiment("nonlinear", seed=SEED, **SMALL)
        self.assertLess(r["ratio_nn_to_kalman"], 1.0)

    def test_nn_beats_mismatched_heavy_tail(self):
        # эффект [7][9]: полигауссовский шум наблюдения; полный конфиг
        # (на лёгком 90 эпох эффект неустойчив — измерено 1.012, честно)
        r = nf.filter_experiment("heavy_tail", seed=SEED)
        self.assertLess(r["ratio_nn_to_kalman"], 1.0)


class TestProtocol(unittest.TestCase):
    def test_protocol_pass_and_files(self):
        with tempfile.TemporaryDirectory() as td:
            proto = nf.run_protocol(td, seed=SEED)
            self.assertEqual(proto["verdict"], "PASS")
            self.assertTrue(all(proto["checks"].values()))
            self.assertTrue(os.path.exists(proto["_paths"]["json"]))
            self.assertTrue(os.path.exists(proto["_paths"]["md"]))
            self.assertEqual(set(proto["scenarios"]),
                             {"linear_gaussian", "nonlinear", "heavy_tail"})

    def test_protocol_deterministic_values(self):
        # детерминированность: повтор с тем же зерном даёт идентичные RMSE
        r1 = nf.filter_experiment("linear_gaussian", seed=SEED, **SMALL)
        r2 = nf.filter_experiment("linear_gaussian", seed=SEED, **SMALL)
        self.assertEqual(r1["rmse_kalman"], r2["rmse_kalman"])
        self.assertEqual(r1["rmse_nn"], r2["rmse_nn"])


if __name__ == "__main__":
    unittest.main()
