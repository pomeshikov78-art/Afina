# -*- coding: utf-8 -*-
"""unified/bridge/signal_models.py — сигнальный контур единой программы «Афина».

Моделирование системы связи на уровне статистической радиотехники:
канал (AWGN / рэлеевские и райсовские замирания / полигауссовские помехи),
обнаружение сигнала (классический энергетический обнаружитель Неймана—Пирсона,
обнаружитель отношения правдоподобия для известной смеси, нейросетевой
обнаружитель на многослойном перцептроне) и помехоустойчивость (BER
без кодирования — формулы, сверенные с вендором ENG6 побитово, XVER 343).

Методическая опора (unified/docs/05_BIBLIOGRAPHY.md, нумерация оттуда):
  [2] Перов В.П., Соколов П.Г. — сравнительный анализ нейросетевых
      и статистических алгоритмов обнаружения: модуль сравнивает энергетический
      обнаружитель и МЛП-обнаружитель по Pd/Pfa на одних выборках;
  [4] Ляликова О.И. — модели нейросетевых обнаружителей: МЛП (tanh-скрытый
      слой, сигмоидный выход, обратное распространение), обучение с фиксированным
      зерном — детерминировано;
  [7] Овчинников В.В. — работа при неизвестных/негауссовских статистиках:
      полигауссовская помеха, LR-обнаружитель для ИЗВЕСТНОЙ смеси против
      энергетического (рассогласованного) — измеряемое преимущество;
  [9] Трофимов А.Д. — полигауссовские модели: смесь Σ w_k·N(μ_k, σ_k);
  [12] Доросинский Л.Г., Жданов А.И. — классические методы и машинное обучение
      совместно: BER-формулы ENG6 (классика) сверяются с Python-реализацией
      через XVER, нейросетевой и статистический пути даются одним протоколом.

Честные ограничения (фиксируются в протоколах):
  * масштаб учебно-инженерный: МЛП — 1 скрытый слой, чистый Python (stdlib),
    без GPU; это демонстрация методики [2][4], а не замена специализированных
    DSP-пакетов;
  * нейросетевой обнаружитель обучается под конкретную обстановку (SNR, канал,
    статистика помехи) — обобщение на другие обстановки НЕ заявляется
    (переобучение на новую обстановку штатно, в духе структурно-параметрического
    синтеза [6]);
  * сигнальная модель упрощённая: детерминированная амплитуда в блоке
    (когерентный случай без несущей фазы); доплер/ИКХ-каналы — вне объёма;
  * нейросетевая оптимальная фильтрация [1] не реализована (требует
    пространства состояний) — зарегистрированный зазор, см. 06_SIGNAL_MODELING.md;
  * все генераторы — от фиксированного зерна random.Random(seed): повтор
    эксперимента побитово воспроизводим.

Не изменяет: вендор ENG6, код линии A (формулы RF используются через
backend_arc002/py_rf как есть).
"""
from __future__ import annotations

import math
import random
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

# ---------------------------------------------------------------------------
# Q-функция и BER (формулы ENG6.berUncoded — пара XVER BER_QPSK/BER_16QAM, Δ=0.0)
# ---------------------------------------------------------------------------

_SQRT2 = math.sqrt(2.0)


def q_func(x: float) -> float:
    """Q(x) = 0.5·erfc(x/√2) — хвост стандартной нормали (libm-точность)."""
    return 0.5 * math.erfc(x / _SQRT2)


def ber_uncoded(mod: str, snr_db: float) -> float:
    """BER без кодирования — формулы вендора ENG6 v5.1.0 (berUncoded6).

    Воспроизведены дословно и сверены побитово (XVER BER_QPSK/BER_16QAM Δ=0.0):
      BPSK/QPSK/GMSK: Q(√(2γ));  8PSK: (2/3)·Q(0.9·√(2γ));
      16QAM: 0.75·Q(√(2γ)/√5);  64QAM: (7/6)·Q(√(2γ)/√21)·... — как в вендоре.
    """
    n = math.sqrt(2.0 * (10.0 ** (float(snr_db) / 10.0)))
    mod_u = str(mod).upper()
    if mod_u in ("BPSK", "QPSK", "GMSK"):
        return q_func(n)
    if mod_u == "8PSK":
        return (2.0 / 3.0) * q_func(n * 0.9)
    if mod_u == "16QAM":
        return 0.75 * q_func(n / math.sqrt(5.0))
    if mod_u == "64QAM":
        return 0.875 * q_func(n / math.sqrt(21.0)) * (2.0 / 3.0)
    return q_func(n)   # 256QAM/PI4DQPSK и пр. — базовая ветвь вендора


# требуемое SNR для модуляций (ENG6.MODS.req) — для критерия связности
MODS_REQ_DB: Dict[str, float] = {
    "BPSK": 8.0, "QPSK": 11.0, "8PSK": 15.0, "16QAM": 18.0,
    "64QAM": 24.0, "256QAM": 30.0, "GMSK": 10.0, "PI4DQPSK": 12.5,
}


# ---------------------------------------------------------------------------
# Генераторы (детерминированные, stdlib)
# ---------------------------------------------------------------------------

def normal_pairs(n: int, rng: random.Random) -> List[Tuple[float, float]]:
    """n пар стандартных нормалей (Бокс—Мюллер, от данного ГСЧ)."""
    out: List[Tuple[float, float]] = []
    for _ in range(n):
        u1 = rng.random() or 1e-12          # защита от log(0)
        u2 = rng.random()
        r = math.sqrt(-2.0 * math.log(u1))
        th = 2.0 * math.pi * u2
        out.append((r * math.cos(th), r * math.sin(th)))
    return out


def rayleigh_power_gains(n: int, seed: int) -> List[float]:
    """Мощностные усиления рэлеевского канала |h|² ~ Exp(1) (глубокие замирания)."""
    rng = random.Random(seed)
    return [-(math.log(u or 1e-12)) for u in (rng.random() for _ in range(n))]


def rice_power_gains(n: int, k_db: float, seed: int) -> List[float]:
    """Мощностные усиления райсовского канала |h|², фактор K (дБ), E[|h|²]=1.

    h = a + c·CN(0,1), где a=√(K/(K+1)), c=√(1/(K+1)), CN(0,1)=(x+jy)/√2,
    x,y ~ N(0,1) → |h|² = (a + c·x/√2)² + (c·y/√2)². K→∞ даёт |h|²→1 (нет замираний).
    """
    k_lin = 10.0 ** (float(k_db) / 10.0)
    a = math.sqrt(k_lin / (k_lin + 1.0))
    c = math.sqrt(1.0 / (k_lin + 1.0)) / math.sqrt(2.0)
    rng = random.Random(seed)
    return [(a + c * x) ** 2 + (c * y) ** 2 for x, y in normal_pairs(n, rng)]


def polygaussian_samples(n: int, components: Sequence[Tuple[float, float, float]],
                         seed: int) -> List[float]:
    """Выборка полигауссовской смеси Σ w_k·N(μ_k, σ_k) [9].

    components: [(w, mu, sigma), …], Σw = 1. Реализация: выбор компоненты
    по равномерному ГСЧ, затем Бокс—Мюллер — всё от одного зерна.
    """
    ws = [float(c[0]) for c in components]
    total = sum(ws)
    if abs(total - 1.0) > 1e-9:
        raise ValueError(f"веса смеси должны давать 1.0, получено {total}")
    cum: List[float] = []
    acc = 0.0
    for w in ws:
        acc += w
        cum.append(acc)
    rng = random.Random(seed)
    out: List[float] = []
    for x, _y in normal_pairs(n, rng):   # вторая нормаль пары отбрасывается (детерминизм важнее экономии ГСЧ)
        u = rng.random()
        idx = next((i for i, c in enumerate(cum) if u <= c), len(cum) - 1)
        _, mu, sigma = components[idx]
        out.append(float(mu) + float(sigma) * x)
    return out


# ---------------------------------------------------------------------------
# Блочная модель наблюдения: y_i = A + n_i (H1) или n_i (H0), i=1..N
# ---------------------------------------------------------------------------

def make_blocks(n_blocks: int, block_len: int, signal_amp: float,
                noise_sampler: Callable[[int, int], Sequence[float]],
                seed: int, fading_gains: Optional[Sequence[float]] = None) -> List[List[float]]:
    """Пакет блоков наблюдения. signal_amp=0 → чистый шум (H0).

    noise_sampler(n, seed) — генератор шумовых выборок длины n (детерминированный).
    fading_gains — мощностные усиления на блок (amplitude = √g); None → без замираний.
    """
    rng_stream_seed = seed
    noises = noise_sampler(n_blocks * block_len, rng_stream_seed)
    blocks: List[List[float]] = []
    for b in range(n_blocks):
        g = 1.0 if fading_gains is None else max(float(fading_gains[b]), 0.0)
        amp = float(signal_amp) * math.sqrt(g)
        base = b * block_len
        blocks.append([amp + noises[base + i] for i in range(block_len)])
    return blocks


def energy_statistic(block: Sequence[float]) -> float:
    """T = (1/N)·Σ y_i² — достаточная статистика энергетического обнаружителя."""
    return sum(v * v for v in block) / max(len(block), 1)


def block_features(block: Sequence[float]) -> List[float]:
    """Признаки блока для нейросетевого обнаружителя [4]:
    mean (знаковое среднее — когерентная составляющая, достаточная статистика
    при известной амплитуде в AWGN), T (энергия), M4 = E[y⁴]/T² (форма
    распределения — различает гауссовский шум и тяжёлые хвосты [7][9]),
    M1 = E[|y|]/√T. МЛП сам выбирает взвешенную комбинацию — в AWGN должен
    приблизиться к LR, при негауссовской помехе — компенсировать рассогласование."""
    n = max(len(block), 1)
    mean = sum(block) / n
    t2 = sum(v * v for v in block) / n
    t4 = sum(v ** 4 for v in block) / n
    t1 = sum(abs(v) for v in block) / n
    m4 = (t4 / (t2 * t2)) if t2 > 1e-18 else 0.0
    m1 = (t1 / math.sqrt(t2)) if t2 > 1e-18 else 0.0
    return [mean, t2, m4, m1]


# ---------------------------------------------------------------------------
# Обнаружитель 1: энергетический (Нейман—Пирсон, калибровка порога Монте-Карло)
# ---------------------------------------------------------------------------

class EnergyDetector:
    """Классический энергетический обнаружитель: решение T ≥ θ.

    Порог θ калибруется Монте-Карло по H0-выборке под целевую Pfa
    (квантиль 1−Pfa) — без предположений о виде распределения T.
    Статистический эталон для сравнения с нейросетевым путём [2][12].
    """

    def __init__(self, threshold: float):
        self.threshold = float(threshold)

    @classmethod
    def calibrate(cls, h0_blocks: Sequence[Sequence[float]], pfa_target: float) -> "EnergyDetector":
        stats = sorted(energy_statistic(b) for b in h0_blocks)
        n = len(stats)
        idx = min(max(int(math.ceil((1.0 - float(pfa_target)) * n)) - 1, 0), n - 1)
        return cls(stats[idx])

    def decide(self, block: Sequence[float]) -> bool:
        return energy_statistic(block) >= self.threshold

    def pd_pfa(self, h0: Sequence[Sequence[float]], h1: Sequence[Sequence[float]]) -> Dict[str, float]:
        pfa = sum(1 for b in h0 if self.decide(b)) / max(len(h0), 1)
        pd = sum(1 for b in h1 if self.decide(b)) / max(len(h1), 1)
        return {"pfa_emp": pfa, "pd": pd, "threshold": self.threshold}


# ---------------------------------------------------------------------------
# Обнаружитель 2: отношение правдоподобия для известной полигауссовской смеси [7][9]
# ---------------------------------------------------------------------------

class LikelihoodRatioDetector:
    """LR-обнаружитель для ИЗВЕСТНОЙ смеси шума: Λ = Σ_i ln p1(y_i)/p0(y_i).

    p0 = Σ w_k N(μ_k, σ_k); p1 = та же смесь, сдвинутая на амплитуду A.
    Оптимален при точном знании статистик — верхняя граница для сравнения;
    энергетический обнаружитель при негауссовской помехе рассогласован [7].
    """

    def __init__(self, components: Sequence[Tuple[float, float, float]],
                 amplitude: float, threshold: float):
        self.components = [tuple(float(x) for x in c) for c in components]
        self.amplitude = float(amplitude)
        self.threshold = float(threshold)

    def _mix_pdf(self, y: float, shift: float) -> float:
        s = 0.0
        for w, mu, sigma in self.components:
            z = (y - shift - mu) / sigma
            s += w * math.exp(-0.5 * z * z) / (sigma * math.sqrt(2.0 * math.pi))
        return max(s, 1e-300)

    def statistic(self, block: Sequence[float]) -> float:
        return sum(math.log(self._mix_pdf(y, self.amplitude) / self._mix_pdf(y, 0.0))
                   for y in block)

    @classmethod
    def calibrate(cls, components: Sequence[Tuple[float, float, float]], amplitude: float,
                  h0_blocks: Sequence[Sequence[float]], pfa_target: float) -> "LikelihoodRatioDetector":
        det = cls(components, amplitude, 0.0)
        stats = sorted(det.statistic(b) for b in h0_blocks)
        n = len(stats)
        idx = min(max(int(math.ceil((1.0 - float(pfa_target)) * n)) - 1, 0), n - 1)
        det.threshold = stats[idx]
        return det

    def decide(self, block: Sequence[float]) -> bool:
        return self.statistic(block) >= self.threshold

    def pd_pfa(self, h0: Sequence[Sequence[float]], h1: Sequence[Sequence[float]]) -> Dict[str, float]:
        pfa = sum(1 for b in h0 if self.decide(b)) / max(len(h0), 1)
        pd = sum(1 for b in h1 if self.decide(b)) / max(len(h1), 1)
        return {"pfa_emp": pfa, "pd": pd, "threshold": self.threshold}


# ---------------------------------------------------------------------------
# Многослойный перцептрон (чистый Python, детерминированное обучение) [4]
# ---------------------------------------------------------------------------

class MLP:
    """Двухслойный перцептрон: вход → tanh(скрытый) → sigmoid(выход).

    Обучение — стохастический градиентный спуск с обратным распространением
    ошибки; инициализация весов и порядок выборок — от зерна seed
    (воспроизводимость обязательна: то же зерно → те же веса побитово).
    Масштаб учебный [4]; структурный выбор (число нейронов) — по критерию
    Pd на контрольной выборке, в духе структурно-параметрического синтеза [6].
    """

    def __init__(self, n_in: int, n_hidden: int = 4, seed: int = 0, lr: float = 0.05):
        rng = random.Random(seed)
        self.n_in = n_in
        self.n_hidden = n_hidden
        self.lr = lr
        lim1 = 1.0 / math.sqrt(n_in)
        self.w1 = [[rng.uniform(-lim1, lim1) for _ in range(n_in)] for _ in range(n_hidden)]
        self.b1 = [rng.uniform(-lim1, lim1) for _ in range(n_hidden)]
        lim2 = 1.0 / math.sqrt(n_hidden)
        self.w2 = [rng.uniform(-lim2, lim2) for _ in range(n_hidden)]
        self.b2 = rng.uniform(-lim2, lim2)
        # нормировка входов (среднее/сигма по обучающей выборке)
        self.mu: List[float] = [0.0] * n_in
        self.sd: List[float] = [1.0] * n_in

    def _norm(self, x: Sequence[float]) -> List[float]:
        return [(x[i] - self.mu[i]) / self.sd[i] for i in range(self.n_in)]

    def _forward(self, x: Sequence[float]) -> Tuple[List[float], float]:
        h = [math.tanh(sum(self.w1[j][i] * x[i] for i in range(self.n_in)) + self.b1[j])
             for j in range(self.n_hidden)]
        z = sum(self.w2[j] * h[j] for j in range(self.n_hidden)) + self.b2
        y = 1.0 / (1.0 + math.exp(-max(min(z, 35.0), -35.0)))
        return h, y

    def score(self, x: Sequence[float]) -> float:
        xn = self._norm(x)
        return self._forward(xn)[1]

    def fit(self, X: Sequence[Sequence[float]], y: Sequence[int],
            epochs: int = 200, seed: Optional[int] = None) -> "MLP":
        n = len(X)
        if n == 0:
            return self
        # нормировка по обучающей выборке
        for i in range(self.n_in):
            col = [float(r[i]) for r in X]
            m = sum(col) / n
            var = sum((v - m) ** 2 for v in col) / max(n - 1, 1)
            self.mu[i] = m
            self.sd[i] = math.sqrt(var) if var > 1e-18 else 1.0
        Xn = [self._norm(r) for r in X]
        order_rng = random.Random(seed if seed is not None else 0)
        for _ep in range(int(epochs)):
            order = list(range(n))
            order_rng.shuffle(order)
            for idx in order:
                x = Xn[idx]
                target = float(y[idx])
                h, out = self._forward(x)
                # dL/dout для MSE: (out − target); сигмоид: out(1−out)
                d_out = (out - target) * out * (1.0 - out)
                for j in range(self.n_hidden):
                    d_h = d_out * self.w2[j] * (1.0 - h[j] * h[j])
                    self.w2[j] -= self.lr * d_out * h[j]
                    for i in range(self.n_in):
                        self.w1[j][i] -= self.lr * d_h * x[i]
                    self.b1[j] -= self.lr * d_h
                self.b2 -= self.lr * d_out
        return self

    def weights(self) -> Dict[str, Any]:
        return {"w1": [list(r) for r in self.w1], "b1": list(self.b1),
                "w2": list(self.w2), "b2": self.b2,
                "mu": list(self.mu), "sd": list(self.sd)}


class NeuralDetector:
    """Нейросетевой обнаружитель [2][4]: МЛП по признакам блока + порог по Pfa.

    Обучение — на размеченных блоках конкретной обстановки (SNR/канал/шум);
    порог калибруется Монте-Карло по H0-счетам под целевую Pfa — сравнение
    с энергетическим обнаружителем корректно по Нейману—Пирсону.
    """

    def __init__(self, mlp: MLP, threshold: float):
        self.mlp = mlp
        self.threshold = float(threshold)

    @classmethod
    def train(cls, train_blocks: Sequence[Sequence[float]], train_labels: Sequence[int],
              calib_h0_blocks: Sequence[Sequence[float]], pfa_target: float,
              n_hidden: int = 4, epochs: int = 200, lr: float = 0.05, seed: int = 0) -> "NeuralDetector":
        X = [block_features(b) for b in train_blocks]
        mlp = MLP(n_in=len(X[0]) if X else 4, n_hidden=n_hidden, seed=seed, lr=lr).fit(X, train_labels, epochs=epochs, seed=seed)
        scores = sorted(mlp.score(block_features(b)) for b in calib_h0_blocks)
        n = len(scores)
        idx = min(max(int(math.ceil((1.0 - float(pfa_target)) * n)) - 1, 0), n - 1)
        return cls(mlp, scores[idx])

    def score(self, block: Sequence[float]) -> float:
        return self.mlp.score(block_features(block))

    def decide(self, block: Sequence[float]) -> bool:
        return self.score(block) >= self.threshold

    def pd_pfa(self, h0: Sequence[Sequence[float]], h1: Sequence[Sequence[float]]) -> Dict[str, float]:
        pfa = sum(1 for b in h0 if self.decide(b)) / max(len(h0), 1)
        pd = sum(1 for b in h1 if self.decide(b)) / max(len(h1), 1)
        return {"pfa_emp": pfa, "pd": pd, "threshold": self.threshold}


# ---------------------------------------------------------------------------
# Эксперимент обнаружения: единая выборка для всех трёх путей
# ---------------------------------------------------------------------------

def awgn_noise(sigma: float = 1.0):
    def sampler(n: int, seed: int) -> List[float]:
        rng = random.Random(seed)
        out: List[float] = []
        for x, y in normal_pairs(n // 2 + n % 2, rng):
            out.append(sigma * x)
            out.append(sigma * y)
        return out[:n]
    return sampler


def polygauss_noise(components: Sequence[Tuple[float, float, float]]):
    def sampler(n: int, seed: int) -> List[float]:
        return polygaussian_samples(n, components, seed)
    return sampler


def detection_experiment(snr_db: float, n_blocks: int = 500, block_len: int = 64,
                         pfa_target: float = 0.05, seed: int = 12345,
                         noise_kind: str = "awgn",
                         pg_components: Optional[Sequence[Tuple[float, float, float]]] = None,
                         noise_sigma: float = 1.0,
                         fading: Optional[str] = None, fading_seed: Optional[int] = None,
                         rice_k_db: float = 7.0,
                         nn_hidden: int = 4, nn_epochs: int = 60,
                         nn_train_blocks: int = 400) -> Dict[str, Any]:
    """Сравнительный эксперимент обнаружения: энергетический ⇄ LR ⇄ нейросетевой.

    snr_db — ПООТСЧЁТНОЕ энергетическое SNR γ: A = √(2γ)·σ (амплитуда сигнала
    на отсчёт); выигрыш обработки растёт с block_len (интересная область
    Pd∈(0.1…0.9) — примерно −15…−8 дБ при N=64, см. протокол моделирования).
    Одна и та же H0/H1-выборка подаётся всем обнаружителям; пороги — под одну
    целевую Pfa (Монте-Карло). Порог нейросетевого пути калибруется по
    НЕЗАВИСИМОЙ H0-выборке (seed+3), чтобы Pd/Pfa не были самоподтверждением.
    """
    gamma = 10.0 ** (float(snr_db) / 10.0)
    amp = math.sqrt(2.0 * gamma) * noise_sigma     # A²/2 = γσ² → энерг. SNR на отсчёт
    if noise_kind == "awgn":
        sampler = awgn_noise(noise_sigma)
        comps = [(1.0, 0.0, noise_sigma)]
    elif noise_kind == "polygauss":
        comps = [tuple(map(float, c)) for c in (pg_components or [(0.9, 0.0, 1.0), (0.1, 0.0, 3.0)])]
        sampler = polygauss_noise(comps)
        # эффективная σ смеси для эквивалентного SNR: E[n²] = Σ w_k(μ_k²+σ_k²)
        var = sum(w * (mu * mu + s * s) for w, mu, s in comps)
        noise_sigma_eff = math.sqrt(var)
        amp = math.sqrt(2.0 * gamma) * noise_sigma_eff
    else:
        raise ValueError(f"неизвестный вид шума: {noise_kind}")

    fg: Optional[List[float]] = None
    if fading == "rayleigh":
        fg = rayleigh_power_gains(n_blocks * 2, fading_seed if fading_seed is not None else seed + 777)
    elif fading == "rice":
        fg = rice_power_gains(n_blocks * 2, rice_k_db, fading_seed if fading_seed is not None else seed + 777)

    h0 = make_blocks(n_blocks, block_len, 0.0, sampler, seed)
    h1 = make_blocks(n_blocks, block_len, amp, sampler, seed + 1,
                     fading_gains=(fg[:n_blocks] if fg else None))

    ed = EnergyDetector.calibrate(h0, pfa_target)
    res_ed = ed.pd_pfa(h0, h1)

    lr = LikelihoodRatioDetector.calibrate(comps, amp, h0, pfa_target)
    res_lr = lr.pd_pfa(h0, h1)

    n_tr = min(int(nn_train_blocks), n_blocks // 2)
    train_blocks = list(h0[:n_tr]) + list(h1[:n_tr])
    train_labels = [0] * n_tr + [1] * n_tr
    # независимая калибровочная H0-выборка для порога нейросетевого пути
    calib_h0 = make_blocks(max(n_blocks // 2, 400), block_len, 0.0, sampler, seed + 3)
    nd = NeuralDetector.train(train_blocks, train_labels, calib_h0,
                              pfa_target, n_hidden=nn_hidden, epochs=nn_epochs, seed=seed)
    res_nd = nd.pd_pfa(h0, h1)

    return {
        "snr_db": float(snr_db), "n_blocks": n_blocks, "block_len": block_len,
        "pfa_target": pfa_target, "seed": seed, "noise_kind": noise_kind,
        "pg_components": [list(c) for c in comps], "fading": fading,
        "nn_epochs": nn_epochs, "nn_train_blocks": n_tr, "nn_hidden": nn_hidden,
        "energy": res_ed, "likelihood": res_lr, "neural": res_nd,
    }
