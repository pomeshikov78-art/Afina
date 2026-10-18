"""OPT-01 многокритериальная оптимизация с жёсткими ограничениями (§4.5.4, ENG-006).

Вариант, нарушающий обязательное ограничение, НЕ может быть «лучшим»:
сначала фильтрация до допустимого множества, затем Парето-ранжирование.
LCC-01: TCO с чувствительностью.
"""
from typing import List, Dict, Callable, Optional
from dataclasses import dataclass

VERSION = "1.0.0"


@dataclass
class Criterion:
    key: str
    name: str
    direction: str          # 'min' | 'max'
    weight: float = 1.0
    hard_min: Optional[float] = None   # жёсткое ограничение
    hard_max: Optional[float] = None


def feasible(variants: List[Dict], criteria: List[Criterion],
             constraints: List[Callable[[Dict], Optional[str]]] = None) -> Dict:
    """Разделение: допустимые / отклонённые (с причиной — ENG-006, 3DM-003)."""
    ok, rejected = [], []
    for v in variants:
        reason = None
        for c in criteria:
            val = v.get(c.key)
            if val is None:
                reason = f"{c.key}: значение «не определено» — вариант не оценивается"; break
            if c.hard_min is not None and val < c.hard_min:
                reason = f"{c.name}: {val} < жёсткий минимум {c.hard_min}"; break
            if c.hard_max is not None and val > c.hard_max:
                reason = f"{c.name}: {val} > жёсткий максимум {c.hard_max}"; break
        if reason is None and constraints:
            for fn in constraints:
                reason = fn(v)
                if reason: break
        (rejected.append({"variant": v, "reason": reason}) if reason else ok.append(v))
    return {"feasible": ok, "rejected": rejected}


def pareto_front(variants: List[Dict], criteria: List[Criterion]) -> List[str]:
    """Недоминируемое множество по всем критериям."""
    front = []
    for a in variants:
        dominated = False
        for b in variants:
            if a is b: continue
            better_eq = all(
                (b[c.key] <= a[c.key]) if c.direction == "min" else (b[c.key] >= a[c.key])
                for c in criteria)
            strictly = any(
                (b[c.key] < a[c.key]) if c.direction == "min" else (b[c.key] > a[c.key])
                for c in criteria)
            if better_eq and strictly:
                dominated = True; break
        if not dominated:
            front.append(a.get("id", str(a)))
    return front


def rank_weighted(variants: List[Dict], criteria: List[Criterion]) -> List[Dict]:
    """Взвешенное ранжирование допустимых вариантов (нормировка min-max)."""
    if not variants: return []
    norm = {}
    for c in criteria:
        vals = [v[c.key] for v in variants]
        lo, hi = min(vals), max(vals)
        # фиксация c/lo/hi значениями по умолчанию — защита от late-binding замыканий
        norm[c.key] = (lambda x, c=c, lo=lo, hi=hi: 0.5 if hi == lo else ((hi - x) / (hi - lo) if c.direction == "min" else (x - lo) / (hi - lo)))
    wsum = sum(c.weight for c in criteria) or 1.0
    out = []
    for v in variants:
        score = sum(c.weight * norm[c.key](v[c.key]) for c in criteria) / wsum
        out.append({**v, "score": round(score, 4)})
    out.sort(key=lambda x: -x["score"])
    return out


def lcc(capex: float, years: int, opex_per_year: float, discount: float = 0.08,
        disposal: float = 0.0) -> Dict:
    """LCC-01: TCO + чувствительность к opex ±20 %."""
    pv_opex = sum(opex_per_year / (1 + discount) ** t for t in range(1, years + 1))
    tco = capex + pv_opex - disposal / (1 + discount) ** years
    tco_hi = capex + sum(opex_per_year * 1.2 / (1 + discount) ** t for t in range(1, years + 1)) - disposal / (1 + discount) ** years
    tco_lo = capex + sum(opex_per_year * 0.8 / (1 + discount) ** t for t in range(1, years + 1)) - disposal / (1 + discount) ** years
    return {"tco": round(tco, 1), "tco_sensitivity": {"minus20_opex": round(tco_lo, 1), "plus20_opex": round(tco_hi, 1)},
            "years": years, "discount": discount}
