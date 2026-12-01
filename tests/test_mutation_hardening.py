import json

import pytest

from factory_engine import (
    Direction,
    EntityType,
    EntityView,
    FactoryEngine,
    InserterState,
    LaneSide,
    PersistenceError,
    UndergroundMode,
)
from factory_engine.constants import (
    CHEST_ITEM_LIMIT,
    DROP_POS,
    MINER_OUTPUT_TOTAL_LIMIT,
    MINER_TIME_TICKS,
    SATISFACTION_ONE,
    SAVE_FORMAT_VERSION,
    get_inserter_swing_ticks,
)
from factory_engine.entities import Pole
from factory_engine.inserters import HeldItem, SwingingToDropState, step_inserter


def test_all_entity_views_exact_fields_and_splitter_rect_query():
    e = FactoryEngine(14, 10)
    assert e.place_entity("generator", 0, 0)
    assert e.place_entity("pole", 2, 1)
    assert e.place_entity("miner", 3, 0)
    assert e.place_entity("belt", 0, 3, "E", tier=2)
    assert e.place_entity(
        "underground_belt", 1, 3, "E", tier=3, underground_mode="entrance"
    )
    assert e.place_entity("splitter", 2, 3, "E", tier=2)
    assert e.configure_splitter(
        2,
        3,
        priority_input=LaneSide.RIGHT,
        priority_output=LaneSide.LEFT,
        filter_item="iron-ore",
    )
    assert e.place_entity("inserter", 4, 3, "E", tier=2)
    assert e.place_entity("chest", 5, 3)
    assert e.insert_into_chest(5, 3, "iron-ore", 2)
    assert e.place_entity("assembler", 0, 5)
    assert e.set_recipe(0, 5, "gear")

    assert e.get_entity_at(0, 0) == EntityView(
        entity_type=EntityType.GENERATOR,
        x=0,
        y=0,
        width=2,
        height=2,
        tier=1,
        direction=None,
        network_id=0,
        satisfaction=SATISFACTION_ONE,
    )
    assert e.get_entity_at(2, 1) == EntityView(
        entity_type=EntityType.POLE,
        x=2,
        y=1,
        width=1,
        height=1,
        tier=1,
        direction=None,
        network_id=0,
        satisfaction=SATISFACTION_ONE,
    )
    assert e.get_entity_at(3, 0) == EntityView(
        entity_type=EntityType.MINER,
        x=3,
        y=0,
        width=2,
        height=2,
        tier=1,
        direction=None,
        network_id=0,
        satisfaction=SATISFACTION_ONE,
        progress=0,
        output_buffer=(),
    )
    assert e.get_entity_at(0, 3) == EntityView(
        entity_type=EntityType.BELT,
        x=0,
        y=3,
        width=1,
        height=1,
        tier=2,
        direction=Direction.E,
    )
    assert e.get_entity_at(1, 3) == EntityView(
        entity_type=EntityType.UNDERGROUND_BELT,
        x=1,
        y=3,
        width=1,
        height=1,
        tier=3,
        direction=Direction.E,
        underground_mode=UndergroundMode.ENTRANCE,
    )
    assert e.get_entity_at(2, 3) == EntityView(
        entity_type=EntityType.SPLITTER,
        x=2,
        y=3,
        width=1,
        height=2,
        tier=2,
        direction=Direction.E,
        priority_input=LaneSide.RIGHT,
        priority_output=LaneSide.LEFT,
        filter_item="iron-ore",
    )
    assert e.get_entity_at(4, 3) == EntityView(
        entity_type=EntityType.INSERTER,
        x=4,
        y=3,
        width=1,
        height=1,
        tier=2,
        direction=Direction.E,
        network_id=0,
        satisfaction=SATISFACTION_ONE,
        progress=0,
        state=InserterState.IDLE,
        held_item=None,
    )
    assert e.get_entity_at(5, 3) == EntityView(
        entity_type=EntityType.CHEST,
        x=5,
        y=3,
        width=1,
        height=1,
        tier=1,
        inventory=(("iron-ore", 2),),
    )
    assert e.get_entity_at(0, 5) == EntityView(
        entity_type=EntityType.ASSEMBLER,
        x=0,
        y=5,
        width=3,
        height=3,
        tier=1,
        recipe_id="gear",
        progress=0,
        input_buffer=(),
        output_buffer=(),
    )

    # Rect filtering over individual splitter halves.
    assert e.drop_item_on_belt(2, 3, "iron-ore", LaneSide.LEFT)
    assert e.drop_item_on_belt(2, 4, "iron-plate", LaneSide.RIGHT)
    left_half = e.get_belt_items(rect=(2, 3, 1, 1))
    right_half = e.get_belt_items(rect=(2, 4, 1, 1))
    assert len(left_half) == 1 and left_half[0].item_type == "iron-ore"
    assert (left_half[0].tile_x, left_half[0].tile_y, left_half[0].lane) == (
        2,
        3,
        LaneSide.LEFT,
    )
    assert len(right_half) == 1 and right_half[0].item_type == "iron-plate"
    assert (right_half[0].tile_x, right_half[0].tile_y, right_half[0].lane) == (
        2,
        4,
        LaneSide.RIGHT,
    )
    assert e.get_belt_items(rect=(9, 8, 2, 2)) == ()


def test_inserter_drop_into_splitter_filters_and_last_chest_slot():
    # 1. Inserter drops directly into Splitter (plain vs sleeping equivalence + wake-up).
    plain = FactoryEngine(10, 6, use_sleeping=False)
    sleeping = FactoryEngine(10, 6, use_sleeping=True)
    for eng in (plain, sleeping):
        assert eng.place_entity("generator", 0, 3)
        assert eng.place_entity("pole", 2, 2)
        assert eng.place_entity("chest", 1, 1)
        assert eng.place_entity("inserter", 2, 1, "E", tier=3)
        assert eng.place_entity("splitter", 3, 1, "E", tier=2)
        assert eng.place_entity("belt", 4, 1, "E", tier=2)
        eng.tick(3)
        assert eng.insert_into_chest(1, 1, "iron-ore", 1)

    swing = get_inserter_swing_ticks(3)
    plain.tick(swing)
    sleeping.tick(swing)
    assert sleeping.get_belt_items() == ()

    plain.tick(1)
    sleeping.tick(1)
    assert sleeping.to_json() == plain.to_json()
    items = sleeping.get_belt_items()
    assert len(items) == 1
    assert (items[0].tile_x, items[0].tile_y, items[0].lane, items[0].pos) == (
        3,
        1,
        LaneSide.RIGHT,
        DROP_POS,
    )

    plain.tick(25)
    sleeping.tick(25)
    assert sleeping.to_json() == plain.to_json()
    assert sleeping.get_belt_items()[0].tile_x == 4

    # 2. Inserters refuse wrong item from Belt, Splitter, and Miner when feeding a gear Assembler.
    ef = FactoryEngine(12, 8)
    ef.add_resource_patch(2, 4, 2, 2, "iron-ore", 5)
    assert ef.place_entity("generator", 0, 6)
    assert ef.place_entity("pole", 1, 5)
    assert ef.place_entity("pole", 1, 2)
    assert ef.place_entity("pole", 4, 3)
    assert ef.place_entity("belt", 0, 1, "E")
    assert ef.place_entity("inserter", 1, 1, "E", tier=3)
    assert ef.place_entity("assembler", 2, 0)
    assert ef.set_recipe(2, 0, "gear")
    assert ef.place_entity("inserter", 5, 1, "W", tier=3)
    assert ef.place_entity("splitter", 6, 1, "N")
    assert ef.place_entity("inserter", 2, 3, "N", tier=3)
    assert ef.place_entity("miner", 2, 4)

    assert ef.drop_item_on_belt(0, 1, "iron-ore", LaneSide.LEFT)
    assert ef.drop_item_on_belt(6, 1, "iron-ore", LaneSide.LEFT)
    ef.tick(100)
    for coord in ((1, 1), (5, 1), (2, 3)):
        ins = ef.get_entity_at(*coord)
        assert (
            ins is not None
            and ins.satisfaction == SATISFACTION_ONE
            and ins.state is InserterState.IDLE
        )
    asm = ef.get_entity_at(2, 0)
    assert asm is not None and asm.input_dict() == {}

    # 3. Inserter places the exact last (100th) item into a chest holding 99 items.
    ec = FactoryEngine(8, 6)
    assert ec.place_entity("generator", 0, 3)
    assert ec.place_entity("pole", 2, 2)
    assert ec.place_entity("chest", 1, 1)
    assert ec.place_entity("inserter", 2, 1, "E", tier=3)
    assert ec.place_entity("chest", 3, 1)
    assert ec.insert_into_chest(1, 1, "iron-ore", 1)
    assert ec.insert_into_chest(3, 1, "iron-ore", CHEST_ITEM_LIMIT - 1)
    ec.tick(20)
    dst = ec.get_entity_at(3, 1)
    assert dst is not None and dst.inventory_dict() == {"iron-ore": CHEST_ITEM_LIMIT}
    ec.validate_state()


def test_miner_full_output_sleeping_wakes_and_unique_miner_count():
    # Powered miner fills to 10/10, stops extracting deposit, sleeps; set_recipe wakes inserter
    # which takes 1 ore and wakes the miner back up to mine the 11th ore.
    e = FactoryEngine(10, 8, use_sleeping=True)
    e.add_resource_patch(1, 1, 1, 1, "iron-ore", 15)
    assert e.place_entity("generator", 0, 5)
    assert e.place_entity("pole", 2, 4)
    assert e.place_entity("pole", 3, 3)
    assert e.place_entity("miner", 1, 1)
    assert e.place_entity("inserter", 3, 1, "E", tier=3)
    assert e.place_entity("assembler", 4, 0)

    # Mid-cycle check: sleeping inserter watching working miner must stay asleep.
    e.tick(2)
    assert e._scheduler.active_counts()["inserters"] == 0

    e.tick(12 * MINER_TIME_TICKS)
    miner = e.get_entity_at(1, 1)
    assert miner is not None and miner.output_dict() == {
        "iron-ore": MINER_OUTPUT_TOTAL_LIMIT
    }
    assert e.get_deposits()[0].amount == 5
    assert e._scheduler.active_counts() == {
        "miners": 0,
        "assemblers": 0,
        "inserters": 0,
        "belt_components": 0,
    }

    # Setting recipe wakes watcher inserter (not miner directly); inserter pickup wakes miner.
    assert e.set_recipe(4, 0, "iron-plate")
    assert e._scheduler.active_counts()["inserters"] == 1
    assert e._scheduler.active_counts()["miners"] == 0

    e.tick(1)
    assert e._scheduler.active_counts()["miners"] == 1
    e.tick(MINER_TIME_TICKS + 5)
    assert e.get_deposits()[0].amount == 4
    e.validate_state()

    # Unpowered miner, assembler, and inserter all go to sleep.
    eu = FactoryEngine(10, 6, use_sleeping=True)
    eu.add_resource_patch(0, 0, 2, 2, "iron-ore", 5)
    assert eu.place_entity("miner", 0, 0)
    assert eu.place_entity("assembler", 3, 0)
    assert eu.set_recipe(3, 0, "gear")
    assert eu.place_entity("inserter", 7, 0, "E")
    eu.tick(2)
    assert eu._scheduler.active_counts() == {
        "miners": 0,
        "assemblers": 0,
        "inserters": 0,
        "belt_components": 0,
    }

    # Unique item type present ONLY in a miner buffer (never on belts).
    em = FactoryEngine.from_dict(
        {
            "version": SAVE_FORMAT_VERSION,
            "width": 4,
            "height": 4,
            "tick": 0,
            "next_item_uid": 1,
            "deposits": [],
            "entities": [
                {
                    "type": "miner",
                    "x": 0,
                    "y": 0,
                    "progress": 0,
                    "output_buffer": {"copper-ore": 2},
                }
            ],
        }
    )
    assert em.count_all_items() == {"copper-ore": 2}


def test_underground_vertical_adjacent_and_splitter_edge_cases():
    # 1. Vertical adjacent (span=0) underground belt pair facing S.
    e_ug = FactoryEngine(5, 6)
    assert e_ug.place_entity("underground_belt", 2, 1, "S", underground_mode="entrance")
    assert e_ug.place_entity("underground_belt", 2, 2, "S", underground_mode="exit")
    assert e_ug.place_entity("belt", 2, 3, "S")
    assert e_ug.drop_item_on_belt(2, 1, "iron-ore", LaneSide.LEFT)
    e_ug.tick(60)
    items = e_ug.get_belt_items()
    assert len(items) == 1 and (items[0].tile_x, items[0].tile_y) == (2, 3)

    # 2. Splitter output side-loading into occupied perpendicular belt (blocked vs exact 64 gap).
    def _side_load_splitter_case(belt_pos: int) -> FactoryEngine:
        return FactoryEngine.from_dict(
            {
                "version": SAVE_FORMAT_VERSION,
                "width": 6,
                "height": 6,
                "tick": 0,
                "next_item_uid": 10,
                "deposits": [],
                "entities": [
                    {
                        "type": "splitter",
                        "x": 1,
                        "y": 2,
                        "direction": "E",
                        "tier": 1,
                        "priority_input": None,
                        "priority_output": "left",
                        "filter_item": "iron-ore",
                        "next_input_side": "left",
                        "next_output_side": "left",
                        "sides": {
                            "left": {
                                "left": [{"uid": 1, "item_type": "iron-ore", "pos": 255}],
                                "right": [],
                            },
                            "right": {"left": [], "right": []},
                        },
                    },
                    {
                        "type": "belt",
                        "x": 2,
                        "y": 3,
                        "direction": "N",
                        "tier": 1,
                        "lanes": {"left": [], "right": []},
                    },
                    {
                        "type": "belt",
                        "x": 2,
                        "y": 2,
                        "direction": "N",
                        "tier": 1,
                        "lanes": {
                            "left": [{"uid": 2, "item_type": "iron-plate", "pos": belt_pos}],
                            "right": [],
                        },
                    },
                    {
                        "type": "belt",
                        "x": 2,
                        "y": 1,
                        "direction": "N",
                        "tier": 1,
                        "lanes": {"left": [], "right": []},
                    },
                ],
            }
        )

    e_blocked = _side_load_splitter_case(120)  # moves to 128 -> blocks DROP_POS=128
    e_blocked.tick(1)
    by_uid = {it.uid: it for it in e_blocked.get_belt_items()}
    assert by_uid[1].tile_x == 1 and by_uid[1].pos == 255

    e_exact = _side_load_splitter_case(184)  # moves to 192 -> 192 - 128 == 64 exact fit
    e_exact.tick(1)
    by_uid = {it.uid: it for it in e_exact.get_belt_items()}
    assert (by_uid[1].tile_x, by_uid[1].tile_y, by_uid[1].pos) == (2, 2, DROP_POS)
    e_exact.validate_state()

    # 3. Splitter output clamps out_pos to min(dst_positions) - 64 when desired_out_pos > max_pos.
    e_clamp = FactoryEngine.from_dict(
        {
            "version": SAVE_FORMAT_VERSION,
            "width": 5,
            "height": 4,
            "tick": 0,
            "next_item_uid": 10,
            "deposits": [],
            "entities": [
                {
                    "type": "splitter",
                    "x": 1,
                    "y": 1,
                    "direction": "E",
                    "tier": 2,
                    "priority_input": None,
                    "priority_output": None,
                    "filter_item": None,
                    "next_input_side": "left",
                    "next_output_side": "left",
                    "sides": {
                        "left": {
                            "left": [{"uid": 1, "item_type": "iron-ore", "pos": 255}],
                            "right": [],
                        },
                        "right": {"left": [], "right": []},
                    },
                },
                {
                    "type": "belt",
                    "x": 2,
                    "y": 1,
                    "direction": "E",
                    "tier": 1,
                    "lanes": {
                        "left": [{"uid": 2, "item_type": "iron-plate", "pos": 63}],
                        "right": [],
                    },
                },
            ],
        }
    )
    e_clamp.tick(1)
    by_uid = {it.uid: it for it in e_clamp.get_belt_items()}
    assert (by_uid[1].tile_x, by_uid[1].pos) == (2, 7)
    assert (by_uid[2].tile_x, by_uid[2].pos) == (2, 71)
    e_clamp.validate_state()

    # 4. Side-load exact 64 gap AND simultaneous splitter straight output + belt side-load.
    e_sl = FactoryEngine.from_dict(
        {
            "version": SAVE_FORMAT_VERSION,
            "width": 5,
            "height": 4,
            "tick": 0,
            "next_item_uid": 10,
            "deposits": [],
            "entities": [
                {
                    "type": "splitter",
                    "x": 0,
                    "y": 1,
                    "direction": "E",
                    "tier": 1,
                    "priority_input": None,
                    "priority_output": None,
                    "filter_item": None,
                    "next_input_side": "left",
                    "next_output_side": "left",
                    "sides": {
                        "left": {
                            "left": [{"uid": 1, "item_type": "iron-ore", "pos": 255}],
                            "right": [],
                        },
                        "right": {"left": [], "right": []},
                    },
                },
                {
                    "type": "belt",
                    "x": 1,
                    "y": 1,
                    "direction": "E",
                    "tier": 1,
                    "lanes": {
                        "left": [{"uid": 2, "item_type": "iron-plate", "pos": 184}],
                        "right": [],
                    },
                },
                {
                    "type": "belt",
                    "x": 2,
                    "y": 1,
                    "direction": "E",
                    "tier": 1,
                    "lanes": {"left": [], "right": []},
                },
                {
                    "type": "belt",
                    "x": 1,
                    "y": 0,
                    "direction": "S",
                    "tier": 1,
                    "lanes": {
                        "left": [{"uid": 3, "item_type": "gear", "pos": 255}],
                        "right": [],
                    },
                },
            ],
        }
    )
    e_sl.tick(1)
    by_uid = {it.uid: it for it in e_sl.get_belt_items()}
    assert (by_uid[1].tile_x, by_uid[1].pos) == (1, 7)
    assert (by_uid[3].tile_x, by_uid[3].pos) == (1, DROP_POS)
    assert (by_uid[2].tile_x, by_uid[2].pos) == (1, 192)
    e_sl.validate_state()

    # 5. Saturated 2->1 merge onto RIGHT splitter output (y=2) exercises right-side yield cap.
    e_mr = FactoryEngine(7, 5)
    for x in (0, 1):
        assert e_mr.place_entity("belt", x, 1, "E")
        assert e_mr.place_entity("belt", x, 2, "E")
    assert e_mr.place_entity("splitter", 2, 1, "E")
    for x in (3, 4):
        assert e_mr.place_entity("belt", x, 2, "E")
    for _ in range(120):
        e_mr.drop_item_on_belt(0, 1, "iron-ore", LaneSide.LEFT)
        e_mr.drop_item_on_belt(0, 2, "iron-plate", LaneSide.LEFT)
        e_mr.tick(1)
        e_mr.validate_state()


def test_power_scheduler_inserter_and_persistence_edge_mutants():
    # 1. step_inserter works at satisfaction == 1 (kills <= 1 mutant).
    held = HeldItem(uid=1, item_type="iron-ore")
    assert step_inserter(
        SwingingToDropState(held=held, progress=0),
        1,
        4,
        lambda: None,
        lambda _: True,
    ) == SwingingToDropState(held=held, progress=1)

    # 2. Unconnected generator before connected generator in (x, y) order + validate_networks guards.
    ep = FactoryEngine(12, 6)
    assert ep.place_entity("generator", 0, 0)  # unconnected
    assert ep.place_entity("generator", 6, 0)  # connected
    assert ep.place_entity("pole", 7, 2)
    assert ep.place_entity("miner", 8, 2)
    m = ep.get_entity_at(8, 2)
    assert m is not None and m.satisfaction == SATISFACTION_ONE

    ep._sync_systems()
    net = ep._power_system.networks[0]
    pole = net.poles[0]
    pole.network_id = None
    with pytest.raises(ValueError):
        ep._power_system.validate_networks(ep._world)
    pole.network_id = 0

    net.satisfaction = -1
    with pytest.raises(ValueError):
        ep._power_system.validate_networks(ep._world)
    net.satisfaction = SATISFACTION_ONE + 1
    with pytest.raises(ValueError):
        ep._power_system.validate_networks(ep._world)
    net.satisfaction = SATISFACTION_ONE

    ghost_pole = Pole(7, 2)
    ghost_pole.network_id = 0
    net.poles[0] = ghost_pole
    with pytest.raises(ValueError):
        ep._power_system.validate_networks(ep._world)
    net.poles[0] = pole

    # 3. Scheduler: on_belt_drop wakes watcher immediately; nearby patch does NOT wake distant miner;
    #    Phase-4 double wakeup of same inserter matches plain tick.
    es = FactoryEngine(10, 8, use_sleeping=True)
    assert es.place_entity("generator", 0, 5)
    assert es.place_entity("pole", 2, 4)
    assert es.place_entity("belt", 1, 2, "E")
    assert es.place_entity("inserter", 2, 2, "E", tier=3)
    assert es.place_entity("chest", 3, 2)
    assert es.place_entity("miner", 6, 5)
    es.tick(2)
    assert es._scheduler.active_counts()["inserters"] == 0
    assert es._scheduler.active_counts()["miners"] == 0

    assert es.drop_item_on_belt(1, 2, "iron-ore", LaneSide.LEFT)
    assert es._scheduler.active_counts()["inserters"] == 1

    # Patches 1 cell away on X and Y must not wake miner at (6, 5).
    es.add_resource_patch(4, 5, 1, 1, "iron-ore", 5)
    es.add_resource_patch(6, 3, 1, 1, "iron-ore", 5)
    assert es._scheduler.active_counts()["miners"] == 0

    # Double Phase-4 wakeup: two inserters drop into shared chest on same tick -> watcher runs ONCE.
    p2 = FactoryEngine(10, 6, use_sleeping=False)
    s2 = FactoryEngine(10, 6, use_sleeping=True)
    for eng in (p2, s2):
        assert eng.place_entity("generator", 0, 4)
        assert eng.place_entity("pole", 3, 3)
        assert eng.place_entity("chest", 0, 1)
        assert eng.place_entity("inserter", 1, 1, "E", tier=3)
        assert eng.place_entity("chest", 2, 1)
        assert eng.place_entity("chest", 2, 3)
        assert eng.place_entity("inserter", 2, 2, "N", tier=3)
        assert eng.place_entity("inserter", 3, 1, "E", tier=3)
        assert eng.place_entity("chest", 4, 1)
        eng.tick(3)
        assert eng.insert_into_chest(0, 1, "iron-ore", 1)
        assert eng.insert_into_chest(2, 3, "iron-plate", 1)

    for _ in range(30):
        p2.tick(1)
        s2.tick(1)
        assert s2.to_json() == p2.to_json()
        assert s2.snapshot() == p2.snapshot()

    # 4. Canonical JSON formatting (compact, sorted keys) and lone surrogate -> PersistenceError.
    raw = s2.to_json()
    assert ": " not in raw and ", " not in raw
    assert raw == json.dumps(s2.to_dict(), sort_keys=True, separators=(",", ":"))
    with pytest.raises(PersistenceError):
        FactoryEngine.from_json('"' + "\ud800" + '"')