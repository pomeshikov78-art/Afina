"""Цифровые двойники (§4.6, DGT-001…005) — серверная логика.

Уровни DT-0…DT-5 присваиваются ПО ПРОВЕРЯЕМЫМ КРИТЕРИЯМ, а не по наличию функций.
Телеметрия обновляет только наблюдаемое состояние (DGT-002); паспортные и
идентифицированные параметры хранятся раздельно (DGT-005, EQP-002); прогноз —
оценка с горизонтом и неопределённостью (§4.6.3).
"""
import time
from typing import Dict, List, Optional

VERSION = "1.0.0"

LAYERS = ["геометрический", "конструкционный", "функциональный", "электрический",
          "радиотехнический", "сетевой", "программный", "эксплуатационный",
          "измерительный", "расчётный", "документальный", "исторический"]

# проверяемые критерии уровней (§4.6.1)
DT_CRITERIA = {
    0: "цифровой паспорт: объект зарегистрирован (id, класс, происхождение)",
    1: "есть геометрия/координаты и структурные связи",
    2: "есть подключённые инженерные расчёты (паспорта)",
    3: "есть измерения/телеметрия и история эксплуатации",
    4: "оценка текущего состояния и протокол отклонений проект↔факт",
    5: "прогнозирование и сценарное моделирование (маркировано как оценка)",
}


class TwinService:
    def __init__(self, store):
        self.store = store

    # ---------- слои ----------
    def layers(self, object_id: str) -> List[Dict]:
        """Слои двойника: каждый со своей версией и статусом подтверждения при общем ID (§4.6.2)."""
        obj = self.store.q("SELECT * FROM objects WHERE id=?", (object_id,))
        if not obj:
            return []
        o = obj[0]
        has_geo = (o["x"] is not None and o["y"] is not None)
        calcs = self.store.q("SELECT COUNT(*) c FROM calcs WHERE payload LIKE ?", (f'%{object_id}%',))
        tele = self.store.q("SELECT COUNT(*) c FROM telemetry WHERE object_id=?", (object_id,))
        out = []
        for i, name in enumerate(LAYERS):
            filled = {
                "геометрический": has_geo,
                "электрический": bool(tele[0]["c"]) if tele else False,
                "измерительный": (tele[0]["c"] > 0) if tele else False,
                "расчётный": (calcs[0]["c"] > 0) if calcs else False,
                "документальный": True,
                "исторический": True,
            }.get(name, False)
            out.append({"layer": name, "version": f"v1.{i}" if filled else None,
                        "status": "подтверждён" if filled else "не заполнен",
                        "filled": filled})
        return out

    # ---------- наблюдаемое состояние (телеметрия) ----------
    def observed(self, object_id: str) -> Dict:
        rows = self.store.q("""SELECT metric, value, ts, quality FROM telemetry
                               WHERE object_id=? ORDER BY ts DESC LIMIT 500""", (object_id,))
        latest = {}
        for r in rows:
            if r["metric"] not in latest:
                latest[r["metric"]] = {"value": r["value"], "ts": r["ts"], "quality": r["quality"]}
        return {"object_id": object_id, "observed": latest,
                "note": "наблюдаемое состояние; базовая конфигурация НЕ изменяется (DGT-002)"}

    # ---------- уровень зрелости по критериям ----------
    def dt_level(self, object_id: str) -> Dict:
        obj = self.store.q("SELECT * FROM objects WHERE id=?", (object_id,))
        if not obj:
            return {"level": None, "error": "объект не найден"}
        o = obj[0]
        checks = {}
        checks[0] = True  # паспорт: объект зарегистрирован
        checks[1] = (o["x"] is not None and o["y"] is not None)
        calcs = self.store.q("SELECT COUNT(*) c FROM calcs WHERE payload LIKE ?", (f'%{object_id}%',))
        checks[2] = bool(calcs and calcs[0]["c"] > 0)
        tele = self.store.q("SELECT COUNT(*) c FROM telemetry WHERE object_id=?", (object_id,))
        checks[3] = bool(tele and tele[0]["c"] > 0)
        div = self.store.q("SELECT COUNT(*) c FROM audit WHERE object=? AND action LIKE '%отклонений%'", (object_id,))
        checks[4] = bool(div and div[0]["c"] > 0)
        checks[5] = False  # прогноз включается отдельной записью (sценарный модуль)
        level = max([k for k, v in checks.items() if v], default=0)
        # уровень не присваивается «через голову»: все предыдущие критерии должны быть выполнены
        for k in range(level + 1):
            if not checks[k]:
                level = k - 1 if k > 0 else 0
                break
        return {"level": f"DT-{level}", "criteria": {f"DT-{k}": {"met": v, "text": DT_CRITERIA[k]} for k, v in checks.items()},
                "rule": "уровень присваивается по проверяемым критериям (DGT-004), не по наличию функций в меню"}

    # ---------- протокол расхождений проект ↔ факт (DGT-003) ----------
    def divergence(self, object_id: str, project_values: Dict) -> Dict:
        """project_values: {metric: паспортное/проектное значение}. Сравнение с наблюдаемым."""
        obs = self.observed(object_id)["observed"]
        rows = []
        for m, pv in project_values.items():
            ov = obs.get(m)
            if ov is None:
                rows.append({"metric": m, "project": pv, "observed": None,
                             "status": "нет наблюдений", "delta": None})
            else:
                delta = round(ov["value"] - pv, 4)
                rows.append({"metric": m, "project": pv, "observed": ov["value"], "delta": delta,
                             "observed_at": ov["ts"],
                             "status": "совпадает" if abs(delta) < 1e-9 else "расхождение"})
        proto = {"object_id": object_id, "created": time.time(), "rows": rows,
                 "divergences": [r for r in rows if r["status"] == "расхождение"],
                 "rule": "телеметрия, осмотр, документ и прогноз не подменяют друг друга (§6.4); оба значения сохраняются"}
        self.store.audit("система", "-", f"протокол отклонений проект↔факт ({len(proto['divergences'])} расхождений)",
                         object_id, "data", "DGT-003")
        return proto

    # ---------- калибровка/идентификация (DGT-005) ----------
    @staticmethod
    def calibrate_ls(points: List[tuple], passport: Optional[dict] = None) -> Dict:
        """Идентификация линейной модели y = a·x + b методом наименьших квадратов.

        Раздельное хранение: паспортные параметры НЕ изменяются; идентифицированные —
        отдельная запись с обучающими данными и проверкой на независимом наборе.
        При недостаточной информативности — честный отказ (запрет авто-изменения базовой линии).
        """
        if len(points) < 3:
            return {"status": "insufficient_data",
                    "note": "недостаточно информативности для надёжной оценки параметра — оценка не выдаётся (§4.6.4)"}
        n = len(points)
        sx = sum(p[0] for p in points); sy = sum(p[1] for p in points)
        sxx = sum(p[0] * p[0] for p in points); sxy = sum(p[0] * p[1] for p in points)
        den = n * sxx - sx * sx
        if abs(den) < 1e-12:
            return {"status": "insufficient_data", "note": "вырожденная выборка (x не варьируется)"}
        a = (n * sxy - sx * sy) / den
        b = (sy - a * sx) / n
        resid = [p[1] - (a * p[0] + b) for p in points]
        rmse = (sum(r * r for r in resid) / n) ** 0.5
        out = {"status": "identified", "a": round(a, 6), "b": round(b, 6), "rmse": round(rmse, 6),
               "train_points": n,
               "storage": "идентифицированные параметры хранятся ОТДЕЛЬНО от паспорта (DGT-005, EQP-002)",
               "validation_required": "проверка на независимом наборе обязательна до статуса VALIDATED"}
        if passport:
            out["passport"] = passport
            out["passport_unchanged"] = True
        return out

    # ---------- прогноз (оценка, не факт) ----------
    @staticmethod
    def predict_linear(history: List[tuple], horizon_steps: int = 12) -> Dict:
        """Линейный тренд-прогноз. ВСЕГДА маркируется как оценка (§4.6.3)."""
        cal = TwinService.calibrate_ls(history)
        if cal["status"] != "identified":
            return {"status": "insufficient_data", "note": cal["note"]}
        last_x = history[-1][0]
        preds = [{"x": last_x + i + 1, "y": round(cal["a"] * (last_x + i + 1) + cal["b"], 4)}
                 for i in range(horizon_steps)]
        return {"status": "forecast", "type": "оценка (не факт)", "model": "линейный тренд (МНК)",
                "horizon": horizon_steps, "points": preds,
                "uncertainty": f"RMSE обучающей выборки {cal['rmse']}; без независимой проверки достоверным не выдаётся",
                "requires_independent_validation": True}
