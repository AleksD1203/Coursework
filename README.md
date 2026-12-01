# Factory Simulation Engine

Детерміністичне headless-ядро симуляції виробничо-логістичних процесів (спрощений аналог Factorio) мовою Python без зовнішніх runtime-залежностей.

Детальна архітектура, алгоритми, API та стратегія тестування описані в **[DESIGN.md](DESIGN.md)**.

## Основні можливості

- **Конвеєрна логістика:** цілочисельні координати (`256` од./тайл, дистанція `64`), двофазний солвер руху з природним backpressure, бокове завантаження, 3 рівні швидкості (`tier 1..3`), підземні конвеєри (`underground_belt`) та спліттери (`splitter`) із пріоритетами й фільтрацією.
- **Виробництво та енергетика:** бури, складальні автомати, скрині, інсертери (`tier 1..3`) із типізованим FSM, графи опор (BFS) та пропорційне уповільнення при дефіциті потужності.
- **Сплячі сутності (`use_sleeping=True`):** подійний планувальник `ActiveScheduler` із перевіреною побітовою еквівалентністю проти лінійного режиму `use_sleeping=False`.
- **Persistence & Query API:** канонічний JSON (схема `v2`), атомарний запис із `fsync` + `os.replace`, шестиетапний валідуючий завантажувач (`PersistenceError`) та read-only `WorldSnapshot`.

## Встановлення (Python 3.11+)

```bash
python -m venv .venv
# Windows (PowerShell):
.venv\Scripts\Activate.ps1
# Linux / macOS:
source .venv/bin/activate

pip install -e ".[dev]"
```

## Запуск тестів та перевірок якості

```bash
# Усі юніт-, інтеграційні, property-based, диференційні та benchmark тести
pytest

# Швидкий прогін + обов'язковий branch coverage gate (>= 90% для ядра)
pytest --benchmark-disable --cov=factory_engine --cov-branch --cov-report=json:coverage.json
python scripts/check_core_coverage.py

# Лише бенчмарки продуктивності (ціль: < 16.6 мс/тік)
pytest tests/test_benchmarks.py -v

# Мутаційне тестування (Linux / WSL)
pip install mutmut
mutmut run
```

## Мінімальний приклад використання

```python
from factory_engine import FactoryEngine, LaneSide

engine = FactoryEngine(20, 10)
engine.add_resource_patch(1, 2, 2, 2, "iron-ore", 50)
engine.place_entity("generator", 0, 6)
engine.place_entity("pole", 2, 4)
engine.place_entity("miner", 1, 2)
engine.place_entity("inserter", 3, 2, "E", tier=2)
engine.place_entity("belt", 4, 2, "E", tier=2)
engine.place_entity("splitter", 5, 2, "E", tier=2)
engine.configure_splitter(5, 2, priority_output=LaneSide.LEFT, filter_item="iron-ore")

engine.tick(120)
snap = engine.snapshot()
print(f"Tick: {snap.tick}, entities: {len(snap.entities)}, items: {len(snap.belt_items)}")
```