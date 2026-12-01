import time
from typing import Any

import pytest

from factory_engine import FactoryEngine
from factory_engine.constants import SATISFACTION_ONE
from tests.layouts import build_dense_belt_loops, build_factory_grid

TICK_BUDGET_SEC = 0.0166


def _require_benchmarks_enabled(benchmark: Any) -> None:
    if getattr(benchmark, "disabled", False):
        pytest.skip("Budget benchmark skipped because --benchmark-disable is active")


def test_benchmark_active_factory_2600_entities(benchmark):
    _require_benchmarks_enabled(benchmark)
    e = build_factory_grid(cols=10, rows=10)
    assert len(e.get_entities()) == 2600

    e.tick(250)
    e.validate_state()

    sample_asm = e.get_entity_at(11, 2)
    assert sample_asm is not None
    assert sample_asm.satisfaction == SATISFACTION_ONE

    counts = e.count_all_items()
    assert counts.get("iron-ore", 0) > 0
    assert counts.get("iron-plate", 0) > 0
    assert counts.get("gear", 0) > 0

    benchmark.pedantic(e.tick, args=(1,), rounds=30, iterations=1, warmup_rounds=5)
    assert benchmark.stats["mean"] < TICK_BUDGET_SEC


def test_benchmark_sleeping_factory_10400_entities(benchmark):
    _require_benchmarks_enabled(benchmark)
    sleeping = build_factory_grid(cols=20, rows=20, active_cells=2, use_sleeping=True)
    assert len(sleeping.get_entities()) == 10400

    sleeping.tick(250)
    active_counts = sleeping._scheduler.active_counts()
    assert active_counts["miners"] <= 2
    assert active_counts["assemblers"] <= 4
    assert active_counts["belt_components"] <= 6

    sample_sleeping_miner = sleeping.get_entity_at(26, 2)
    assert sample_sleeping_miner is not None
    assert sample_sleeping_miner.satisfaction == SATISFACTION_ONE

    benchmark.pedantic(
        sleeping.tick, args=(1,), rounds=30, iterations=1, warmup_rounds=5
    )
    sleeping_mean = benchmark.stats["mean"]
    assert sleeping_mean < TICK_BUDGET_SEC

    plain = build_factory_grid(cols=20, rows=20, active_cells=2, use_sleeping=False)
    plain.tick(5)
    plain_rounds = 15
    t0 = time.perf_counter()
    plain.tick(plain_rounds)
    plain_mean = (time.perf_counter() - t0) / plain_rounds

    assert plain_mean >= sleeping_mean * 3.0


def test_benchmark_dense_belt_loops_2500_items(benchmark):
    _require_benchmarks_enabled(benchmark)
    e = build_dense_belt_loops(width=50, height=50)

    assert len(e.get_entities()) == 2500
    assert sum(e.count_all_items().values()) == 2500

    e.tick(10)
    e.validate_state()

    benchmark.pedantic(e.tick, args=(1,), rounds=30, iterations=1, warmup_rounds=5)
    assert benchmark.stats["mean"] < TICK_BUDGET_SEC


def test_benchmark_json_round_trip_520_entities(benchmark):
    e = build_factory_grid(cols=5, rows=4)
    assert len(e.get_entities()) == 520
    e.tick(150)

    def round_trip() -> FactoryEngine:
        return FactoryEngine.from_json(e.to_json())

    restored = benchmark.pedantic(round_trip, rounds=10, iterations=1, warmup_rounds=2)
    assert restored.to_json() == e.to_json()


def test_benchmark_snapshot_2600_entities(benchmark):
    _require_benchmarks_enabled(benchmark)
    e = build_factory_grid(cols=10, rows=10)
    e.tick(100)

    snap = benchmark.pedantic(e.snapshot, rounds=20, iterations=1, warmup_rounds=3)
    assert len(snap.entities) == 2600
    assert benchmark.stats["mean"] < TICK_BUDGET_SEC


def test_benchmark_topology_and_power_rebuild_2600_entities(benchmark):
    _require_benchmarks_enabled(benchmark)
    e = build_factory_grid(cols=10, rows=10)
    e.tick(10)

    def rebuild() -> None:
        e._world.topology_version += 1
        e._sync_systems()

    benchmark.pedantic(rebuild, rounds=20, iterations=1, warmup_rounds=3)
    assert benchmark.stats["mean"] < 0.05


class _CountingCells(list):
    def __init__(self, items: list[Any]) -> None:
        super().__init__(items)
        self.reads = 0

    def __getitem__(self, index: Any) -> Any:
        self.reads += 1
        return super().__getitem__(index)


class _ForbiddenScanDict(dict):
    def __iter__(self):
        raise AssertionError("O(1) lookup must not scan entities/by_type")

    def values(self):
        raise AssertionError("O(1) lookup must not scan entities/by_type")

    def items(self):
        raise AssertionError("O(1) lookup must not scan entities/by_type")


def test_get_entity_at_o1_constant_time():
    """Deterministically verify get_entity_at performs exactly 1 array lookup independent of N."""
    for entity_count, grid_side in ((10, 20), (4000, 120)):
        e = FactoryEngine(grid_side, grid_side)
        assert e.place_entity("assembler", 0, 0)
        placed = 1
        for y in range(4, grid_side):
            for x in range(grid_side):
                if placed >= entity_count:
                    break
                assert e.place_entity("chest", x, y)
                placed += 1
            if placed >= entity_count:
                break
        assert len(e.get_entities()) == entity_count

        # Warm up derived caches once so query reads directly from the spatial index.
        assert e.get_entity_at(0, 0) is not None

        counting_cells = _CountingCells(e._world.cells)
        e._world.cells = counting_cells
        e._world.entities = _ForbiddenScanDict(e._world.entities)
        e._world.by_type = _ForbiddenScanDict(e._world.by_type)

        # Primary cell hit, multi-tile secondary cell hit, empty cell, and out-of-bounds.
        v_hit = e.get_entity_at(0, 0)
        v_secondary = e.get_entity_at(2, 2)
        v_empty = e.get_entity_at(3, 0)
        v_oob = e.get_entity_at(-1, -1)

        assert v_hit is not None and v_secondary == v_hit
        assert v_empty is None
        assert v_oob is None
        assert counting_cells.reads == 3
        