# -*- coding: utf-8 -*-
"""unified/bridge/comm_sim.py — моделирование системы связи (уровень линии + сигнальный контур).

Сквозной детерминированный симулятор радиоканала для единой программы «Афина»:

  1. бюджет линии (FSPL + kTB) — формулы, СВЕРЕННЫЕ с вендором ENG6 v5.1.0
     побитово/с документированной точностью (XVER 343: CALC_LINK_PROP_DB
     Δ≤2.1e-4 дБ, NOISE_FLOOR_DB Δ=0.0, BER_QPSK/BER_16QAM Δ=0.0);
  2. канал: AWGN / рэлеевские замирания (аналитическая доступность
     P = exp(−γ_req/γ) против Монте-Карло — ещё одна измеряемая пара) /
     райсовские замирания;
  3. помехоустойчивость: BER без кодирования (формулы ENG6) + кросс-чек
     значения против самого вендора через зонд (node опционален);
  4. обнаружение сигнала в каждом режиме: энергетический ⇄ LR ⇄ нейросетевой
     обнаружители (signal_models.detection_experiment) — методика сравнения
     по [2] Перов/Соколов, [4] Ляликова, [7] Овчинников (см. 06_SIGNAL_MODELING.md).

Соглашение по SNR (фиксируется в протоколе):
  * бюджет линии даёт SNR на БЛОК (полоса приёма × время интеграции);
  * обнаружение работает с ПООТСЧЁТНЫМ SNR: γ_отсч = SNR_блок / N (выигрыш
    обработки узкополосного приёмника при некогерентном накоплении N отсчётов);
  * доступность/BER считаются по блочному SNR (критерий связности ENG6:
    SNR ≥ MODS.req для выбранной модуляции).

Детерминированность: все зерна ГСЧ фиксируются в протоколе; повтор запуска
даёт побитово идентичные результаты (проверяется тестом).

Запуск:  python3 comm_sim.py --out ../protocols
Не изменяет вендор ENG6 и код линии A.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import random
import sys
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(_REPO, "afina", "src"))

import signal_models as sm
from afina.eng6 import rf as py_rf   # формулы линии A — сверены с вендором (XVER 343)


def fspl_db(f_mhz: float, d_km: float) -> float:
    """FSPL (дБ) — вызов rf.path_loss_db линии A (пара XVER CALC_LINK_PROP_DB Δ≤2.1e-4).

    ВАЖНО: не переписывать формулу «от физики» — константа линии A/вендора
    (32.44…) отличается от точной 20lg(4π/c) на ~0.008 дБ; расхождение было бы
    незаметно на глаз, но ломает побитовую сверку. (Баг первой редакции comm_sim:
    sqrt из скорости света — пойман тестом test_fspl_matches_line_a.)
    """
    return py_rf.path_loss_db("FSPL", float(f_mhz), float(d_km), 30.0, 30.0)


def noise_floor_dbm(bw_khz: float, nf_db: float) -> float:
    """Шумовая площадка kTB (дБм) — константа линии A (XVER NOISE_FLOOR_DB Δ=0.0)."""
    return py_rf.K_BOLTZMANN_DB + 10.0 * math.log10(max(bw_khz * 1e3, 1.0)) + float(nf_db)


def link_budget(f_mhz: float, d_km: float, tx_dbm: float, tx_gain_dbi: float,
                rx_gain_dbi: float, bw_khz: float, nf_db: float,
                misc_loss_db: float = 0.0) -> Dict[str, float]:
    """Бюджет линии: FSPL → RX → шум → SNR на блок."""
    pl = fspl_db(f_mhz, d_km)
    rx = tx_dbm + tx_gain_dbi + rx_gain_dbi - pl - misc_loss_db
    noise = noise_floor_dbm(bw_khz, nf_db)
    return {"fspl_db": pl, "rx_dbm": rx, "noise_dbm": noise, "snr_db": rx - noise}


def availability_rayleigh(snr_db: float, req_db: float, n: int = 20000,
                          seed: int = 31337) -> Dict[str, float]:
    """Доступность линии в рэлеевском канале: аналитика ⇄ Монте-Карло.

    P(SNR·g ≥ req) = exp(−req_lin/snr_lin), g ~ Exp(1) — аналитическая формула;
    эмпирика — по выборке rayleigh_power_gains (то же зерно в протоколе).
    """
    snr_lin = 10.0 ** (snr_db / 10.0)
    req_lin = 10.0 ** (req_db / 10.0)
    analytic = math.exp(-req_lin / snr_lin) if snr_lin > 0 else 0.0
    gains = sm.rayleigh_power_gains(n, seed)
    emp = sum(1 for g in gains if snr_lin * g >= req_lin) / n
    return {"analytic": analytic, "empirical": emp, "delta": abs(analytic - emp), "n": n}


def mean_ber_fading(mod: str, snr_db: float, fading: str = "rayleigh",
                    n: int = 4000, seed: int = 424242, rice_k_db: float = 7.0) -> Dict[str, float]:
    """Средний BER по замираниям: E_g[ber(mod, SNR·g)] (численно, от зерна)."""
    if fading == "rayleigh":
        gains = sm.rayleigh_power_gains(n, seed)
    elif fading == "rice":
        gains = sm.rice_power_gains(n, rice_k_db, seed)
    else:
        gains = [1.0] * n
    snr_lin = 10.0 ** (snr_db / 10.0)
    bers = [sm.ber_uncoded(mod, 10.0 * math.log10(max(snr_lin * g, 1e-12))) for g in gains]
    return {"mean": sum(bers) / n, "flat": sm.ber_uncoded(mod, snr_db), "n": n}


def eng6_ber_crosscheck(mod: str, snr_dbs: List[float]) -> Optional[List[Dict[str, Any]]]:
    """Кросс-чек BER против вендора ENG6 через зонд (None если node недоступен)."""
    try:
        from backend_arc002 import Eng6ProbeBackend
        probe = Eng6ProbeBackend()
        payload = [{"model": "ber_uncoded", "mod": mod, "snr_db": s} for s in snr_dbs]
        rows = probe._eval_raw(payload)
        out = []
        for s, r in zip(snr_dbs, rows):
            if not r.get("ok"):
                continue
            py = sm.ber_uncoded(mod, s)
            out.append({"snr_db": s, "python": py, "eng6": r["value"], "delta": abs(py - float(r["value"]))})
        return out or None
    except Exception:
        return None


def simulate_comm_system(scenario: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Полный прогон моделирования системы связи. Возвращает протокольный словарь."""
    sc: Dict[str, Any] = {
        "f_mhz": 2400.0, "tx_dbm": 10.0, "tx_gain_dbi": 2.0, "rx_gain_dbi": 2.0,
        "bw_khz": 5000.0, "nf_db": 6.0, "misc_loss_db": 0.0, "mod": "QPSK",
        "distances_km": [0.3, 0.5, 1.0, 2.0, 5.0],
        "fading": "rayleigh", "seed": 20261101, "block_len": 64, "n_blocks": 400,
        "pfa_target": 0.05, "noise_kind": "awgn",
    }
    sc.update(scenario or {})
    mod = str(sc["mod"])
    req_db = sm.MODS_REQ_DB.get(mod, 11.0)
    seed = int(sc["seed"])

    rows: List[Dict[str, Any]] = []
    for i, d in enumerate(sc["distances_km"]):
        lb = link_budget(sc["f_mhz"], float(d), sc["tx_dbm"], sc["tx_gain_dbi"],
                         sc["rx_gain_dbi"], sc["bw_khz"], sc["nf_db"], sc["misc_loss_db"])
        snr = lb["snr_db"]
        avail = availability_rayleigh(snr, req_db, n=20000, seed=seed + 1000 + i) if sc["fading"] == "rayleigh" else None
        berb = mean_ber_fading(mod, snr, fading=sc["fading"], n=4000,
                               seed=seed + 5000 + i, rice_k_db=float(sc.get("rice_k_db", 7.0)))
        # обнаружение: поотсчётное SNR = SNR_блок / N (выигрыш обработки)
        snr_sample_db = 10.0 * math.log10(max(10.0 ** (snr / 10.0), 1e-12) / int(sc["block_len"]))
        det = sm.detection_experiment(snr_db=snr_sample_db, n_blocks=int(sc["n_blocks"]),
                                      block_len=int(sc["block_len"]),
                                      pfa_target=float(sc["pfa_target"]), seed=seed + i,
                                      noise_kind=str(sc["noise_kind"]),
                                      fading=None)   # детектор — в пределах блока; замирания учтены доступностью/BER
        rows.append({
            "d_km": float(d), **{k: round(v, 4) for k, v in lb.items()},
            "req_snr_db": req_db,
            "availability": ({"analytic": round(avail["analytic"], 4),
                              "empirical": round(avail["empirical"], 4),
                              "delta": round(avail["delta"], 4)} if avail else None),
            "ber": {"flat": berb["flat"], "fading_mean": berb["mean"]},
            "snr_per_sample_db": round(snr_sample_db, 2),
            "detection": {
                "energy": {"pd": det["energy"]["pd"], "pfa_emp": det["energy"]["pfa_emp"]},
                "likelihood": {"pd": det["likelihood"]["pd"], "pfa_emp": det["likelihood"]["pfa_emp"]},
                "neural": {"pd": det["neural"]["pd"], "pfa_emp": det["neural"]["pfa_emp"]},
            },
        })

    eng6 = eng6_ber_crosscheck(mod, sorted({r["snr_db"] for r in rows}))
    return {
        "doc": "ПРОТОКОЛ_SIM_SVYAZ",
        "rev": "rev1",
        "ts_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "scenario": sc,
        "conventions": {
            "snr_block": "бюджет линии: SNR на блок (полоса приёма)",
            "snr_sample": "обнаружение: γ_отсч = SNR_блок / block_len (выигрыш обработки)",
            "availability": f"P(SNR·g ≥ MODS.req[{mod}]={req_db} дБ), g~Exp(1) (рэлей)",
            "ber_fading_mean": "E_g[ber_uncoded(mod, SNR·g)] — численно, 4000 реализаций",
        },
        "xver_basis": "FSPL/kTB/BER — пары XVER 343 (CALC_LINK_PROP_DB Δ≤2.1e-4 дБ, "
                      "NOISE_FLOOR_DB Δ=0.0, BER_QPSK/16QAM Δ=0.0)",
        "method_basis": [
            "[2] Перов В.П., Соколов П.Г. — сравнительный анализ нейросетевых и статистических алгоритмов",
            "[4] Ляликова О.И. — модели нейросетевых обнаружителей сигналов (МЛП)",
            "[7] Овчинников В.В. — обнаружение/демодуляция при неизвестных статистиках (негауссовский шум)",
            "[9] Трофимов А.Д. — полигауссовские модели",
            "[12] Доросинский Л.Г., Жданов А.И. — классические методы и машинное обучение",
        ],
        "rows": rows,
        "eng6_crosscheck": eng6,
        "eng6_crosscheck_max_delta": (max(r["delta"] for r in eng6) if eng6 else None),
        "determinism": {"seeds": {"base": seed, "availability": "seed+1000+i",
                                  "ber": "seed+5000+i", "detection": "seed+i"},
                        "note": "повтор с теми же зернами побитово воспроизводим (тест test_comm_sim)"},
    }


def protocol_markdown(rep: Dict[str, Any]) -> str:
    sc = rep["scenario"]
    L: List[str] = []
    A = L.append
    A("# ПРОТОКОЛ_SIM_SVYAZ — моделирование системы связи (rev1)")
    A("")
    A(f"- **UTC**: {rep['ts_utc']}")
    A(f"- **Сценарий**: f={sc['f_mhz']} МГц, P={sc['tx_dbm']} дБм, G={sc['tx_gain_dbi']}/{sc['rx_gain_dbi']} дБи, "
      f"B={sc['bw_khz']} кГц, NF={sc['nf_db']} дБ, мод={sc['mod']} (req {rep['rows'][0]['req_snr_db']} дБ), "
      f"канал={sc['fading']}, шум={sc['noise_kind']}, N={sc['block_len']}, Pfa={sc['pfa_target']}, seed={sc['seed']}")
    A(f"- **Опора**: {rep['xver_basis']}")
    A(f"- **Методика**: {'; '.join(rep['method_basis'])}")
    A("")
    A("| d, км | FSPL, дБ | RX, дБм | SNR, дБ | Доступность (аналит./МК) | BER flat | BER ср. (замир.) | Pd энерг./LR/NN |")
    A("|---|---|---|---|---|---|---|---|")
    for r in rep["rows"]:
        av = f"{r['availability']['analytic']:.3f}/{r['availability']['empirical']:.3f}" if r["availability"] else "—"
        dd = r["detection"]
        A(f"| {r['d_km']} | {r['fspl_db']:.1f} | {r['rx_dbm']:.1f} | {r['snr_db']:.1f} | {av} | "
          f"{r['ber']['flat']:.3e} | {r['ber']['fading_mean']:.3e} | "
          f"{dd['energy']['pd']:.3f}/{dd['likelihood']['pd']:.3f}/{dd['neural']['pd']:.3f} |")
    A("")
    if rep.get("eng6_crosscheck"):
        A(f"## Кросс-чек BER против вендора ENG6 (зонд): max Δ = {rep['eng6_crosscheck_max_delta']:.3e}")
        for r in rep["eng6_crosscheck"]:
            A(f"- SNR={r['snr_db']:.2f} дБ: python={r['python']:.6e} eng6={r['eng6']:.6e} Δ={r['delta']:.3e}")
    else:
        A("## Кросс-чек BER против ENG6: node недоступен — ПРОВЕРКА НЕ ВЫПОЛНЕНА (offline-режим)")
    A("")
    A("## Соглашения")
    for k, v in rep["conventions"].items():
        A(f"- **{k}**: {v}")
    A("")
    A("## Честные ограничения")
    A("- масштаб учебно-инженерный: МЛП 4 признака × 4 нейрона, stdlib, без GPU;")
    A("- нейросетевой обнаружитель обучается под конкретную обстановку (обобщение не заявляется);")
    A("- сигнальная модель: детерминированная амплитуда в блоке, без доплера/ИКХ;")
    A("- доступность по рэлею аналитическая — для райса/полигаусса только МК;")
    A("- нейросетевая фильтрация [1] — зазор (см. 06_SIGNAL_MODELING.md).")
    return "\n".join(L) + "\n"


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Моделирование системы связи (протокол SIM_SVYAZ)")
    ap.add_argument("--out", default=None, help="каталог протоколов (default: unified/protocols)")
    ap.add_argument("--scenario", default=None, help="JSON-файл сценария (опционально)")
    args = ap.parse_args(argv)
    here = os.path.dirname(os.path.abspath(__file__))
    out_dir = args.out or os.path.abspath(os.path.join(here, "..", "protocols"))
    os.makedirs(out_dir, exist_ok=True)
    sc = None
    if args.scenario:
        with open(args.scenario, encoding="utf-8") as fh:
            sc = json.load(fh)
    rep = simulate_comm_system(sc)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    jp = os.path.join(out_dir, f"ПРОТОКОЛ_SIM_SVYAZ_{stamp}.json")
    mp = os.path.join(out_dir, f"ПРОТОКОЛ_SIM_SVYAZ_{stamp}.md")
    with open(jp, "w", encoding="utf-8") as fh:
        json.dump(rep, fh, ensure_ascii=False, indent=2)
    with open(mp, "w", encoding="utf-8") as fh:
        fh.write(protocol_markdown(rep))
    print(f"SIM_SVYAZ: {len(rep['rows'])} режимов · eng6_max_delta={rep['eng6_crosscheck_max_delta']}")
    print(f"протокол: {jp}")
    print(f"          {mp}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
