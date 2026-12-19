"""unified/bridge/neuro_filter.py — нейросетевая оптимальная фильтрация [1].

Источник: Ефименко В.А., Харисов В.Н., Стребков В.В. (2000) — нейросетевые
алгоритмы оптимальной фильтрации в пространстве состояний (рекуррентные
структуры). Методическая опора та же, что у обнаружения (проход №10, [2][4]):
классический статистически оптимальный путь и нейросетевой путь считаются
НЕЗАВИСИМО на одних выборках и сравниваются протоколом.

Модель пространства состояний (скалярный гаусс-марковский процесс):
    x_t = a·x_{t−1} + w_t,   w_t ~ N(0, q²)      (эволюция)
    y_t = x_t + v_t,          v_t ~ N(0, r²)      (наблюдение)

Пути фильтрации:
  * kalman_filter — классический фильтр Калмана: для линейно-гауссовой модели
    статистически ОПТИМАЛЕН (минимум СКО); рекурсия predict/update, скалярный
    коэффициент усиления из уравнения Риккати;
  * ElmanFilter — рекуррентная сеть Элмана (контекстные единицы, [1]):
        h_t = tanh(W_ih·y_t + W_hh·h_{t−1} + b_h);  x̂_t = w_o·h_t + b_o
    обучение BPTT (MSE по истинному состоянию), детерминированно от зерна.

Сценарии эксперимента (каждому — измеряемый результат):
  linear_gaussian — модель совпадает с предположениями Калмана:
                    ожидается RMSE_nn ≈ RMSE_kalman (нейросеть приближается
                    к статистически оптимальной, как в [4] для обнаружения);
  nonlinear       — эволюция x_t = a·x_{t−1} + c·tanh(2x_{t−1}) + w,
                    a=0.5, c=0.2 (устойчивый дрейф: a+2c=0.9<1; насыщение
                    существенно при |x|≳1): Калман знает линейную часть a,
                    но не нелинейный член — рассогласование модели (эффект [7]);
  heavy_tail      — шум наблюдения полигауссовский [9] (тяжёлый хвост):
                    Калман рассогласован (гауссово предположение).

stdlib-only, детерминированно (random.Random(seed)), вендор и линия A
не изменяются. Протокол: ПРОТОКОЛ_FILT_NEURO_<ts>.json/.md (--out).
"""
from __future__ import annotations

import argparse
import json
import math
import os
import random
import time
from typing import Any, Dict, List, Sequence, Tuple

VERSION = "1.0.0"


# ---------- пространство состояний ----------

def gm_trajectories(n_seq: int, n_steps: int, a: float, q: float, r: float,
                    seed: int, dynamics: str = "linear",
                    noise: str = "gauss", c_nl: float = 0.6) -> List[Tuple[List[float], List[float]]]:
    """Детерминированные траектории (x, y) гаусс-марковского процесса.

    dynamics: linear | nonlinear (x_t = a·x_{t−1} + c·tanh(2x_{t−1}) + w)
    noise:    gauss | polygauss (0.85·N(0,r²) + 0.15·N(0,(3.5r)²) — [9])
    """
    rng = random.Random(seed)
    stat_std = q / math.sqrt(max(1e-9, 1.0 - a * a))
    out = []
    for _ in range(n_seq):
        x = rng.gauss(0.0, stat_std)
        xs, ys = [x], []
        for _t in range(n_steps):
            v = rng.gauss(0.0, r) if noise == "gauss" else (
                rng.gauss(0.0, r) if rng.random() < 0.85 else rng.gauss(0.0, 3.5 * r))
            ys.append(x + v)
            w = rng.gauss(0.0, q)
            x = a * x + w if dynamics == "linear" else a * x + c_nl * math.tanh(2.0 * x) + w
            xs.append(x)
        # ys[t] наблюдает x_t ДО шага эволюции: пары (x_t, y_t), t=0..n_steps-1
        out.append((xs[:n_steps], ys))
    return out


def _rmse(est: Sequence[float], true: Sequence[float]) -> float:
    return math.sqrt(sum((e - t) ** 2 for e, t in zip(est, true)) / len(true))


# ---------- классический путь: фильтр Калмана (оптимум для linear_gaussian) ----------

def kalman_filter(ys: Sequence[float], a: float, q: float, r: float,
                  x0: float = 0.0, p0: float | None = None) -> List[float]:
    """Скалярный фильтр Калмана: predict/update, усиление из Риккати.

    Для линейно-гауссовой модели — статистически оптимальная оценка (минимум СКО).
    q, r — СКО процесса и наблюдения (не дисперсии).
    """
    qv, rv = q * q, r * r
    x = x0
    p = p0 if p0 is not None else qv / max(1e-9, 1.0 - a * a)
    out = []
    for y in ys:
        # update (наблюдение y_t относится к текущему x_t)
        k = p / (p + rv)
        x = x + k * (y - x)
        p = (1.0 - k) * p
        out.append(x)
        # predict к следующему шагу
        x = a * x
        p = a * a * p + qv
    return out


def kalman_steady_state(a: float, q: float, r: float) -> Dict[str, float]:
    """Аналитический стационарный режим: апостериорная дисперсия и усиление.

    P_pred = a²·P_post + q²; P_post = P_pred·r²/(P_pred+r²) — неподвижная точка.
    """
    qv, rv = q * q, r * r
    p = qv / max(1e-9, 1.0 - a * a)
    for _ in range(1000):
        k = p / (p + rv)
        post = (1.0 - k) * p
        nxt = a * a * post + qv
        if abs(nxt - p) < 1e-14:
            p = nxt
            break
        p = nxt
    k = p / (p + rv)
    post = (1.0 - k) * p
    return {"p_pred": p, "p_post": post, "gain": k, "rmse_theory": math.sqrt(post)}


# ---------- нейросетевой путь: рекуррентная сеть Элмана [1] ----------

class ElmanFilter:
    """Рекуррентный фильтр Элмана: контекст h_{t−1} — пространство состояний сети.

    h_t = tanh(W_ih·y_t + W_hh·h_{t−1} + b_h);  x̂_t = w_o·h_t + b_o.
    Обучение: BPTT, MSE по истинному x_t, SGD с клиппингом градиента.
    Полностью детерминирован при фиксированном seed.
    """

    def __init__(self, n_hidden: int = 6, seed: int = 20261219):
        self.n_hidden = n_hidden
        self.seed = seed
        rng = random.Random(seed)
        s = 0.3
        self.W_ih = [rng.uniform(-s, s) for _ in range(n_hidden)]
        self.W_hh = [[rng.uniform(-s, s) for _ in range(n_hidden)] for _ in range(n_hidden)]
        self.b_h = [0.0] * n_hidden
        self.w_o = [rng.uniform(-s, s) for _ in range(n_hidden)]
        self.b_o = 0.0
        self.y_scale = 1.0

    def _forward_seq(self, ys: Sequence[float]) -> Tuple[List[float], List[List[float]]]:
        h = [0.0] * self.n_hidden
        outs, hs = [], []
        for y in ys:
            yn = y / self.y_scale
            z = [self.W_ih[i] * yn + sum(self.W_hh[i][j] * h[j] for j in range(self.n_hidden))
                 + self.b_h[i] for i in range(self.n_hidden)]
            h = [math.tanh(v) for v in z]
            hs.append(h)
            outs.append(sum(self.w_o[i] * h[i] for i in range(self.n_hidden)) + self.b_o)
        return outs, hs

    def predict(self, ys: Sequence[float]) -> List[float]:
        return self._forward_seq(ys)[0]

    def fit(self, data: Sequence[Tuple[Sequence[float], Sequence[float]]],
            epochs: int = 120, lr: float = 0.05, clip: float = 5.0,
            lr_decay: float = 0.995) -> Dict[str, Any]:
        """BPTT по траекториям. data: [(xs_true, ys_obs)]. Возвращает журнал обучения."""
        # нормировка входа по СКО наблюдений (устойчивость обучения)
        all_y = [y for _xs, ys in data for y in ys]
        my = sum(all_y) / len(all_y)
        self.y_scale = math.sqrt(sum((y - my) ** 2 for y in all_y) / len(all_y)) or 1.0
        rng = random.Random(self.seed + 1)
        n = self.n_hidden
        first_loss = last_loss = None
        for ep in range(epochs):
            order = list(range(len(data)))
            rng.shuffle(order)
            gW_ih = [0.0] * n
            gW_hh = [[0.0] * n for _ in range(n)]
            gb_h = [0.0] * n
            gw_o = [0.0] * n
            gb_o = 0.0
            loss_sum = 0.0
            cnt = 0
            for idx in order:
                xs, ys = data[idx]
                T = len(ys)
                outs, hs = self._forward_seq(ys)
                # обратный проход по времени
                dh_next = [0.0] * n
                for t in range(T - 1, -1, -1):
                    e = outs[t] - xs[t]
                    loss_sum += e * e
                    cnt += 1
                    do = 2.0 * e / T
                    for i in range(n):
                        gw_o[i] += do * hs[t][i]
                    gb_o += do
                    dh = [do * self.w_o[i] + dh_next[i] for i in range(n)]
                    hprev = hs[t - 1] if t > 0 else [0.0] * n
                    yn = ys[t] / self.y_scale
                    dz = [dh[i] * (1.0 - hs[t][i] ** 2) for i in range(n)]
                    for i in range(n):
                        gW_ih[i] += dz[i] * yn
                        gb_h[i] += dz[i]
                        for j in range(n):
                            gW_hh[i][j] += dz[i] * hprev[j]
                    dh_next = [sum(self.W_hh[i][j] * dz[i] for i in range(n)) for j in range(n)]
            # клиппинг по глобальной норме + шаг SGD (усреднение по траекториям)
            nseq = len(data)
            flat = gW_ih + gb_h + gw_o + [gb_o] + [v for row in gW_hh for v in row]
            norm = math.sqrt(sum(v * v for v in flat)) or 1.0
            scale = min(1.0, clip / norm) / nseq
            step = lr * scale
            for i in range(n):
                self.W_ih[i] -= step * gW_ih[i]
                self.b_h[i] -= step * gb_h[i]
                self.w_o[i] -= step * gw_o[i]
                for j in range(n):
                    self.W_hh[i][j] -= step * gW_hh[i][j]
            self.b_o -= step * gb_o
            last_loss = loss_sum / max(1, cnt)
            if first_loss is None:
                first_loss = last_loss
            lr *= lr_decay
        return {"epochs": epochs, "loss_first": first_loss, "loss_last": last_loss,
                "y_scale": self.y_scale, "n_hidden": n, "seed": self.seed}


# ---------- единый эксперимент (методика [2][4]: одни выборки, два пути) ----------

def filter_experiment(scenario: str = "linear_gaussian", seed: int = 20261219,
                      n_seq: int = 32, n_steps: int = 48, n_hidden: int = 6,
                      epochs: int = 160, a: float = 0.9, q: float = 0.3,
                      r: float = 0.5) -> Dict[str, Any]:
    """Калман ⇄ Элман на ОДНИХ траекториях; RMSE по истинному состоянию.

    scenario: linear_gaussian | nonlinear | heavy_tail (см. модуль).
    Обучающая и контрольная выборки независимы (seed и seed+1000).
    """
    dyn = "nonlinear" if scenario == "nonlinear" else "linear"
    noise = "polygauss" if scenario == "heavy_tail" else "gauss"
    c_nl = 0.6
    if scenario == "nonlinear":
        # устойчивая нелинейная эволюция: a+2c < 1 (иначе процесс расходится
        # и задача фильтрации вырождается — измерено в первой редакции)
        a, c_nl = 0.5, 0.2
    train = gm_trajectories(n_seq, n_steps, a, q, r, seed, dynamics=dyn,
                            noise=noise, c_nl=c_nl)
    test = gm_trajectories(max(8, n_seq // 2), n_steps, a, q, r, seed + 1000,
                           dynamics=dyn, noise=noise, c_nl=c_nl)
    net = ElmanFilter(n_hidden=n_hidden, seed=seed)
    log = net.fit(train, epochs=epochs)
    rmse_k = []
    rmse_n = []
    for xs, ys in test:
        rmse_k.append(_rmse(kalman_filter(ys, a, q, r), xs))
        rmse_n.append(_rmse(net.predict(ys), xs))
    mk = sum(rmse_k) / len(rmse_k)
    mn = sum(rmse_n) / len(rmse_n)
    theory = kalman_steady_state(a, q, r)
    return {
        "scenario": scenario, "seed": seed,
        "model": {"a": a, "q": q, "r": r, "dynamics": dyn, "noise": noise,
                  **({"c_nl": c_nl} if dyn == "nonlinear" else {})},
        "grid": {"n_seq": n_seq, "n_steps": n_steps, "n_hidden": n_hidden, "epochs": epochs},
        "rmse_kalman": round(mk, 6), "rmse_nn": round(mn, 6),
        "ratio_nn_to_kalman": round(mn / mk, 4) if mk else None,
        "kalman_theory": {k: round(v, 6) for k, v in theory.items()},
        "train_log": {k: (round(v, 6) if isinstance(v, float) else v) for k, v in log.items()},
        "n_test": len(test),
    }


def run_protocol(out_dir: str, seed: int = 20261219) -> Dict[str, Any]:
    """Протокол FILT_NEURO: три сценария, вердикт по измеряемым критериям.

    Критерии (регрессионные пороги, фиксируются в протоколе):
      linear_gaussian: ratio ≤ 1.35 (нейросеть приближается к оптимуму [4]);
      nonlinear / heavy_tail: ratio < 1.0 (деградация рассогласованной классики [7]).
    """
    t0 = time.time()
    scenarios = {}
    for sc in ("linear_gaussian", "nonlinear", "heavy_tail"):
        scenarios[sc] = filter_experiment(sc, seed=seed)
    lg = scenarios["linear_gaussian"]["ratio_nn_to_kalman"]
    nl = scenarios["nonlinear"]["ratio_nn_to_kalman"]
    ht = scenarios["heavy_tail"]["ratio_nn_to_kalman"]
    checks = {
        "nn_approximates_optimum_linear_gaussian": lg is not None and lg <= 1.35,
        "nn_beats_mismatched_kalman_nonlinear": nl is not None and nl < 1.0,
        "nn_beats_mismatched_kalman_heavy_tail": ht is not None and ht < 1.0,
    }
    proto = {
        "document": "ПРОТОКОЛ FILT_NEURO — нейросетевая оптимальная фильтрация [1] ⇄ Калман",
        "protocol_version": VERSION,
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "method": "пространство состояний (гаусс-марковский процесс); классический "
                  "оптимум (Калман) и рекуррентная сеть Элмана (BPTT) на одних "
                  "траекториях; RMSE по истинному состоянию; методика [2][4], эффекты [7][9]",
        "sources": ["[1] Ефименко, Харисов, Стребков (2000)", "[2] Перов, Соколов (2001)",
                    "[4] Ляликова (2011)", "[7] Овчинников (2009)", "[9] Трофимов (2011)"],
        "seed": seed,
        "criteria": {"linear_gaussian_ratio_max": 1.35,
                     "mismatched_ratio_max_exclusive": 1.0},
        "scenarios": scenarios,
        "checks": checks,
        "verdict": "PASS" if all(checks.values()) else "DEGRADED",
        "elapsed_s": round(time.time() - t0, 1),
        "honest_limits": "масштаб учебно-инженерный (чистый Python, без numpy/GPU); "
                         "сеть обучается под сценарий, обобщение между сценариями не "
                         "заявляется; Калман оптимален ТОЛЬКО в linear_gaussian — "
                         "в остальных сценариях он рассогласован намеренно (эффект [7])",
    }
    os.makedirs(out_dir, exist_ok=True)
    ts = time.strftime("%Y%m%d_%H%M%S")
    jp = os.path.join(out_dir, f"ПРОТОКОЛ_FILT_NEURO_{ts}.json")
    mp = os.path.join(out_dir, f"ПРОТОКОЛ_FILT_NEURO_{ts}.md")
    with open(jp, "w", encoding="utf-8") as f:
        json.dump(proto, f, ensure_ascii=False, indent=1)
    lines = [
        "# ПРОТОКОЛ FILT_NEURO — нейросетевая оптимальная фильтрация [1] ⇄ Калман",
        "",
        f"Дата: {proto['generated_at']} · зерно: {seed} · вердикт: **{proto['verdict']}**",
        "",
        "Модель: x_t = a·x_{t−1} (+ c·tanh(2x) в nonlinear) + w_t; y_t = x_t + v_t;"
        " параметры каждого сценария — в таблице и JSON (q=0.3, r=0.5).",
        "Пути: фильтр Калмана (оптимум для линейно-гауссовой модели) ⇄ сеть Элмана",
        "(рекуррентная, контекст = пространство состояний, BPTT) — одни траектории,",
        "независимые обучение/контроль (seed и seed+1000).",
        "",
        "| Сценарий | RMSE Калман | RMSE Элман | Отношение | Критерий |",
        "|---|---:|---:|---:|---|",
    ]
    for sc, res in scenarios.items():
        crit = ("≤1.35 (оптимум [4])" if sc == "linear_gaussian"
                else "<1.0 (рассогласование [7])")
        lines.append(f"| {sc} | {res['rmse_kalman']} | {res['rmse_nn']} "
                     f"| {res['ratio_nn_to_kalman']} | {crit} |")
    lines += ["", "Проверки:"] + [f"* {k}: {'✅' if v else '❌'}" for k, v in checks.items()]
    lines += ["", f"Теория Калмана (стационар): {scenarios['linear_gaussian']['kalman_theory']}",
              "", proto["honest_limits"], "",
              "Вендор ENG6 и линия A не изменялись. Повторный запуск с тем же зерном "
              "обязан дать идентичные значения (детерминированность)."]
    with open(mp, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    proto["_paths"] = {"json": jp, "md": mp}
    return proto


def main() -> int:
    ap = argparse.ArgumentParser(description="Нейрофильтрация [1]: Калман ⇄ Элман, протокол")
    ap.add_argument("--out", default=os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "protocols"))
    ap.add_argument("--seed", type=int, default=20261219)
    args = ap.parse_args()
    proto = run_protocol(args.out, seed=args.seed)
    for sc, res in proto["scenarios"].items():
        print(f"{sc}: RMSE калман {res['rmse_kalman']} · Элман {res['rmse_nn']} "
              f"· отношение {res['ratio_nn_to_kalman']}")
    print(f"вердикт: {proto['verdict']} · {proto['elapsed_s']} с · {proto['_paths']['json']}")
    return 0 if proto["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
