# ЕДИНАЯ ПРОГРАММА «АФИНА» — совмещение двух линий в один продукт

**Основание:** план совмещения из разбора репозитория от 26.10.2026 (`Afina_РАЗБОР_2026-10-26.md`, раздел 6) ·
**Ветка:** `unified-platform` · **Принцип:** «Афина» — платформа и единая точка входа, ENG6-PLAN — вычислительный контур.

Единая программа соединяет две независимые линии репозитория **без переписывания ядер**
(ADR-001 линии B: вендор ENG6 — единственный источник истины по математике;
линия A остаётся верификатором и fallback режима Б):

| | Линия A · `../afina/` | Линия B · `../eng6-service/` | Роль в единой программе |
|---|---|---|---|
| Платформа | СПО «Афина NextGen» (Python 3.11 stdlib-only): ГИС, каталог 1940–2036, ОШС, ЦД, RBAC, аудит-хэш-цепочка, ИИ-RAG, ВТ, геймификация, клиент WebGL | — | Единая точка входа, данные, роли, аудит, паспорта |
| Математика | ENG6+ (10 моделей: RF-01…09, NET/PWR/THM/REL/OPT/LCC) | **ENG6 v5.1.0** (вендор, 151 модель MLIB, sha256 `adb610c9…`) + планировщик MILP (11 фаз) | Канон расчёта — ENG6-JS; Python — независимый верификатор (ARC-002) и fallback |
| Сервис | REST :8470 (scrypt+HMAC, RBAC, очередь) | REST :8080 (4 рубежа backpressure, Prometheus, аудит NDJSON) | Sidecar-архитектура: platform → engine |

## Структура `unified/`

```
unified/
├── bridge/                     интеграционный мост (ядро совмещения)
│   ├── eng6_js_client.py       REST-клиент контура ENG6-PLAN: конформанс-гейт К-04,
│   │                           Retry-After, X-Requestor, sync/async/auto (UNIF-01)
│   ├── eng6_probe.mjs          зонд вендора ENG6: примитивы PROP.* + точный
│   │                           canonicalHash ядра (без сервера — режим Б)
│   ├── backend_arc002.py       абстракция вычислительного бэкенда: PythonRef ⇄ Eng6Probe
│   │                           ⇄ Eng6PlanService; паспорт с отпечатками обоих путей (UNIF-04)
│   ├── xverify.py              стенд кросс-верификации XVER, двухстадийный протокол
│   │                           RAW→ALIGNED, 219 точек (UNIF-02, закрывает P0 ARC-002;
│   │                           композитный уровень — настоящий ENG6.calcLink)
│   ├── datamodel_map.py        Прил. Г (19 сущностей) ⇄ контракт ENG6-PLAN, прямой и
│   │                           обратный ход в плоские таблицы К-03 (UNIF-03)
│   ├── plan_service.py         PLAN-01 в штатной CalcQueue платформы (ARC-003):
│   │                           мост → контур → паспорт → БД → аудит (UNIF-11)
│   ├── platform_client.py      клиент сервера платформы: bootstrap/RBAC-роли,
│   │                           аудит + /audit/verify, объекты обстановки
│   ├── platform_db.py          персистентность прогонов: plan_runs + таблицы К-03,
│   │                           контроль целостности sha256 + пересчёт (UNIF-12)
│   ├── audit_bridge.py         единый аудит: append-only хэш-цепочка, связка
│   │                           run_id ↔ taskId ↔ inputSha256, якорь журнала линии B (UNIF-13)
│   ├── master_chain_sync.py    сшивка ТРЁХ журналов: мастер-цепочка платформы +
│   │                           NDJSON контура + единый леджер → вердикт ANCHORED (UNIF-17)
│   ├── scenario_export.py      обстановка платформы (objects COM/LINK/ORDER/ORG) →
│   │                           контракт ENG6-PLAN; CRS: градусы + UTM через ГИС-ядро
│   │                           линии A (round-trip 1e-6); честные пропуски (UNIF-18)
│   ├── pg_export.py            миграционный комплект SQLite→PostgreSQL: детерминированный
│   │                           экспорт (INSERT ON CONFLICT + леджер с архивами ротации),
│   │                           sha256-манифест, verify (UNIF-22)
│   └── tests/                  66 тестов: маппинг 8 + бэкенды 10 + БД 5 + аудит/ротация 10 +
│                               экспорт 8 + PG-экспорт 4 + клиент-мост 4 + live-сервис 7 +
│                               очередь live 4 + платформа live 6
├── ui/workspace.html           единое рабочее место (UNIF-14): платформа во фрейме +
│                               модуль PLAN-01 через Platform API (same-origin /workspace),
│                               Canvas2D, экспорт К-03; NFR-02 скан PASS
├── scripts/
│   ├── demo_e2e.py             сквозной сценарий UNIF-05: сущности платформы → расчёт →
│   │                           таблицы → паспорт → XVER → протокол
│   ├── validate_deploy.py      сухая валидация compose/Dockerfile/prometheus без Docker (UNIF-23)
│   ├── start_stack.sh          локальный подъём стека (engine :8080 + platform :8470)
│   └── stop_stack.sh           остановка стека
├── rtm/
│   ├── seed_dopolnenie2.json   транскрипция 77 требований Дополнения №2 к ТЗ
│   ├── build_unified_rtm.py    единый RTM: 83 (Прил. А) + 77 (Доп. №2) + 18 (UNIF) = 178
│   ├── build_unified_manifest.py единый манифест поставки: sha256-пересчёт трёх разделов (UNIF-16)
│   └── artifacts/RTM_UNIFIED.{csv,json} + MANIFEST_UNIFIED.json
├── ci/unified-ci.yml           единый CI (готов; включение — через веб-интерфейс GitHub, см. WORKPLAN шаг 3 / OBS-09)
├── deploy/                     Dockerfile.platform + docker-compose.unified.yml
│                               (platform + engine + Prometheus + Grafana) + prometheus.unified.yml
├── protocols/                  протоколы, сгенерированные прогонами (XVER, UNIF-E2E) — доказательства
├── docs/00_UNIFIED_OVERVIEW.md целевая архитектура и потоки данных
│        01_OBSERVATIONS.md     реестр наблюдений OBS-01…11
│        02_REPO_ANALYSIS…md    разбор репозитория (проход №0)
│        03_IP_AUDIT_LETTER_DRAFT.md проект письма правообладателю (шаг 1)
└── WORKPLAN.md                 статус 10 шагов совмещения и фаз развития
```

## Быстрый старт

```bash
# 1. Стек целиком (без Docker; нужны node ≥ 20.11 и python ≥ 3.11)
./scripts/start_stack.sh          # engine :8080 + platform :8470 → unified/var/stack.env
./scripts/stop_stack.sh

# 2. Или Docker-стек (после обкатки на стенде)
docker compose -f deploy/docker-compose.unified.yml up -d --build
#    platform → http://localhost:8470 · engine → :8080 · grafana → :3000 · prometheus → :9090

# 3. Проверки единой программы (всё stdlib/zero-deps)
cd bridge && python3 -m unittest discover -s tests -p "test_*.py"   # 66/66 (live-тесты сами поднимают оба сервера)
python3 xverify.py                                                   # XVER 327 точек → protocols/
cd ../scripts && python3 demo_e2e.py                                 # E2E 7 шагов → protocols/
cd ../rtm && python3 build_unified_rtm.py                            # RTM 183 → rtm/artifacts/
python3 build_unified_manifest.py                                    # манифест поставки → rtm/artifacts/
cd ../scripts && python3 validate_deploy.py                          # сухая валидация deploy (18 проверок)

# 4. Экспорт обстановки платформы в сценарий (для рабочего места / контура)
cd ../bridge && python3 scenario_export.py --platform-url http://127.0.0.1:8470 \
  --login unified-eng --password … --out ../../unified/var/scenario.json

# 5. Единое рабочее место: http://127.0.0.1:8470/workspace?platform=http://127.0.0.1:8470
#    (платформа same-origin; PLAN-01 через /api/v1/calc → /plan/runs, прямого :8080 нет)
```

## Статус проверок (прогоны 26.10.2026, песочница 2 vCPU / 1 ГБ)

| Проверка | Результат |
|---|---|
| Линия A: 157 юнит-тестов | ✅ 157/157 (7 с) |
| Линия B: 125 тестов + conformance 16/16 + selfcheck 21/21 | ✅ (sha256 вендора совпал) |
| Линия B: `npm run smoke` после фикса UNIF-09 | ✅ planner + api целиком |
| Линия B: bench quick (10⁴ узлов, burst 40×2000) | ✅ PASS, 61 с |
| Мост: 66 тестов (маппинг 8, бэкенды 10, БД 5, аудит/ротация 10, экспорт 8, PG-экспорт 4, клиент-мост 4, live-сервис 7, очередь live 4, платформа live 6) | ✅ 66/66 |
| **XVER / ARC-002** (327 точек, RAW→ALIGNED) | ✅ **ALIGNED PASS** (325 CONSISTENT, 0 FAIL, 2 EXCLUDED; примитивы Δ=0.0; **композит calcLink до 7 ГГц**: prop Δ≤0.0002 дБ, rx/noise — в допуске; газ — XVER-GAS-SUBST из канона, OBS-11) |
| **E2E UNIF-05** (7 шагов) | ✅ **PASS** (план PARTIAL/C — честный отказ red-технике, детерминизм ok) |
| **PLAN-01 в очереди платформы** (UNIF-11, live) | ✅ паспорт с двумя бэкендами, БД+верификация, якорь аудита matched≥1 |
| **Сшивка трёх журналов** (UNIF-17, live) | ✅ **ANCHORED**, встроена в продуктивный цикл PLAN-01 (авто-якорь); RBAC 403-проверки (OBS-07) |
| **Экспорт обстановки платформы** (UNIF-18, live) | ✅ objects → сценарий → план PARTIAL (red-техника отклонена) |
| Единый RTM | ✅ 183 требования: 123 подтверждено, 47 стенд/данные |
| Миграция PostgreSQL (UNIF-22) | ✅ комплект: DDL + детерминированный экспорт + sha256-манифест (4 теста); загрузка — на стенде |
| Deploy-валидация (UNIF-23) | ✅ PASS 20/20 проверок без Docker |
| Правки линии A (4 шт.) | ✅ реестр `docs/04_LINE_A_CHANGES.md`; 145/145 линии A зелёные; **OBS-12: исправлен критический SyntaxError клиента** |
| Единый манифест поставки (UNIF-16) | ✅ COMPLETE: A 17/18 целы (1 — «без хэш-контроля» честно), B 13/13 + вендор, C 32/32 |
| UI PoC (UNIF-14) | ✅ NFR-02 скан PASS, JS-синтаксис ok, +загрузка сценария из файла; визуальный контроль — браузерный стенд |

## Политика честности (наследие обеих линий — обязательна для единой программы)

1. Расхождение выше допуска — **измеренная величина протокола**, а не повод подогнать тест (стадия RAW сохраняется вместе с ALIGNED).
2. Семантические несовместимости не маскируются: `hata(suburban)` вендора ≠ Python-поправка — исключение с обоснованием в протоколе и рекомендация для планирования.
3. Вендор ENG6 **не изменяется** (§9.3.1 Дополнения №2); все согласования — на стороне платформы (cm_db=3.0, деление на √1000 для fresnelR).
4. Статус требования в RTM без протокола/теста — «не подтверждено», даже если реализация существует.
5. Координаты не логируются; аудит каждого запуска (X-Requestor + sha256 входа).

## Юридическая оговорка

Ядро ENG6 v5.1.0 извлечено из изделия «Планировщик связи» E6/8.0; `eng6-service/package.json`
содержит `license: UNLICENSED`. **До решения правообладателя (IP-аудит, шаг 1 WORKPLAN) единая
программа поставляется только внутри контура заказчика и не публикуется.** Публикация ветки
в открытом репозитории — на усмотрение владельца после закрытия шага 1.
