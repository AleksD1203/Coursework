import pytest

from factory_engine import Direction, FactoryEngine, InserterState, LaneSide
from factory_engine.belts import BeltSystem
from factory_engine.constants import (
    ASSEMBLER_INPUT_LIMIT_PER_ITEM,
    ASSEMBLER_OUTPUT_TOTAL_LIMIT,
    MINER_TIME_TICKS,
    RECIPES,
    SATISFACTION_ONE,
    get_inserter_swing_ticks,
    ticks_to_progress,
)
from factory_engine.entities import Belt, BeltItem
from factory_engine.inserters import (
    HeldItem,
    IdleState,
    SwingingBackState,
    SwingingToDropState,
    WaitingDropState,
    step_inserter,
)
from factory_engine.world import World


def test_step_inserter_fsm_table():
    item = HeldItem(uid=1, item_type="iron-ore")
    swing_ticks = 4
    full_progress = ticks_to_progress(swing_ticks)
    no_take = lambda: None
    do_take = lambda: item
    fail_drop = lambda _: False
    ok_drop = lambda _: True

    # Zero power freezes any state without invoking callbacks.
    for state in (
        IdleState(),
        SwingingToDropState(held=item, progress=500),
        WaitingDropState(held=item),
        SwingingBackState(progress=500),
    ):
        assert step_inserter(state, 0, swing_ticks, do_take, ok_drop) == state

    assert step_inserter(IdleState(), SATISFACTION_ONE, swing_ticks, no_take, ok_drop) == IdleState()
    assert (
        step_inserter(IdleState(), SATISFACTION_ONE, swing_ticks, do_take, ok_drop)
        == SwingingToDropState(held=item, progress=0)
    )

    assert (
        step_inserter(
            SwingingToDropState(held=item, progress=0),
            SATISFACTION_ONE // 2,
            swing_ticks,
            no_take,
            ok_drop,
        )
        == SwingingToDropState(held=item, progress=SATISFACTION_ONE // 2)
    )
    assert (
        step_inserter(
            SwingingToDropState(held=item, progress=full_progress - 500),
            500,
            swing_ticks,
            no_take,
            fail_drop,
        )
        == WaitingDropState(held=item)
    )
    assert (
        step_inserter(
            SwingingToDropState(held=item, progress=full_progress - 500),
            500,
            swing_ticks,
            no_take,
            ok_drop,
        )
        == SwingingBackState(progress=0)
    )

    assert (
        step_inserter(WaitingDropState(held=item), SATISFACTION_ONE, swing_ticks, no_take, fail_drop)
        == WaitingDropState(held=item)
    )
    assert (
        step_inserter(WaitingDropState(held=item), SATISFACTION_ONE, swing_ticks, no_take, ok_drop)
        == SwingingBackState(progress=0)
    )

    assert (
        step_inserter(SwingingBackState(progress=0), 500, swing_ticks, no_take, ok_drop)
        == SwingingBackState(progress=500)
    )
    assert (
        step_inserter(
            SwingingBackState(progress=full_progress - 500),
            500,
            swing_ticks,
            no_take,
            ok_drop,
        )
        == IdleState()
    )


def test_power_network_split_and_merge():
    e = FactoryEngine(20, 8)
    assert e.place_entity("generator", 0, 0)
    assert e.place_entity("pole", 2, 2)
    assert e.place_entity("miner", 3, 3)

    assert e.place_entity("pole", 12, 2)
    assert e.place_entity("miner", 13, 3)

    snap = e.snapshot()
    assert len(snap.power_networks) == 2
    assert len(snap.wire_edges) == 0

    m1 = e.get_entity_at(3, 3)
    m2 = e.get_entity_at(13, 3)
    assert m1 is not None and m2 is not None
    assert m1.satisfaction == SATISFACTION_ONE
    assert m2.satisfaction == 0

    assert e.place_entity("pole", 7, 2)
    snap = e.snapshot()
    assert len(snap.power_networks) == 1
    assert len(snap.wire_edges) == 2

    m2 = e.get_entity_at(13, 3)
    assert m2 is not None and m2.satisfaction == SATISFACTION_ONE

    assert e.remove_entity(7, 2)
    snap = e.snapshot()
    assert len(snap.power_networks) == 2

    m2 = e.get_entity_at(13, 3)
    assert m2 is not None and m2.satisfaction == 0
    e.validate_state()


def test_power_overload_halves_miner_speed():
    e = FactoryEngine(32, 10)
    assert e.place_entity("generator", 0, 0)
    assert e.place_entity("pole", 2, 2)

    # 20 miners (1800 kW) on 1 generator (900 kW) -> satisfaction = 500
    for px in (7, 12, 17, 22, 27):
        assert e.place_entity("pole", px, 2)
        assert e.place_entity("miner", px - 2, 0)
        assert e.place_entity("miner", px + 1, 0)
        assert e.place_entity("miner", px - 2, 3)
        assert e.place_entity("miner", px + 1, 3)

    e.add_resource_patch(5, 0, 2, 2, "iron-ore", 10)

    miner = e.get_entity_at(5, 0)
    assert miner is not None
    assert miner.satisfaction == SATISFACTION_ONE // 2

    e.tick(MINER_TIME_TICKS * 2 - 1)
    miner = e.get_entity_at(5, 0)
    assert miner is not None
    assert miner.output_dict() == {}

    e.tick(1)
    miner = e.get_entity_at(5, 0)
    assert miner is not None
    assert miner.output_dict() == {"iron-ore": 1}
    e.validate_state()


def test_assembler_exact_recipe_times_and_half_power():
    """Verify exact iron-plate (192 ticks) and gear (30 ticks full / 60 ticks at 50% power)."""
    # 1. Exact iron-plate craft time: 192 ticks at 100% power.
    e_plate = FactoryEngine(8, 8)
    assert e_plate.place_entity("generator", 0, 5)
    assert e_plate.place_entity("pole", 2, 4)
    assert e_plate.place_entity("assembler", 2, 1)
    assert e_plate.set_recipe(2, 1, "iron-plate")
    d = e_plate.to_dict()
    for ent in d["entities"]:
        if ent["type"] == "assembler":
            ent["input_buffer"] = {"iron-ore": 1}
    e_plate = FactoryEngine.from_dict(d)

    plate_ticks = RECIPES["iron-plate"].time_ticks
    assert plate_ticks == 192
    e_plate.tick(plate_ticks - 1)
    asm = e_plate.get_entity_at(2, 1)
    assert asm is not None and asm.output_dict() == {}
    e_plate.tick(1)
    asm = e_plate.get_entity_at(2, 1)
    assert asm is not None and asm.output_dict() == {"iron-plate": 1}
    assert asm.progress == 0

    # 2. Gear at 50% power (24 assemblers * 75 kW = 1800 kW on 900 kW generator -> sat = 500): 60 ticks.
    e_half = FactoryEngine(36, 12)
    assert e_half.place_entity("generator", 0, 0)
    for px in range(2, 35, 6):
        assert e_half.place_entity("pole", px, 2)
        assert e_half.place_entity("pole", px, 7)

    placed_asms = 0
    for ax in range(0, 36, 3):
        if placed_asms < 24 and ax >= 3:
            assert e_half.place_entity("assembler", ax, 3)
            placed_asms += 1
        if placed_asms < 24:
            assert e_half.place_entity("assembler", ax, 8)
            placed_asms += 1
    assert e_half.place_entity("assembler", 3, 0)
    placed_asms += 1
    assert placed_asms == 24
    assert e_half.set_recipe(3, 0, "gear")

    d_half = e_half.to_dict()
    for ent in d_half["entities"]:
        if ent["type"] == "assembler" and (ent["x"], ent["y"]) == (3, 0):
            ent["input_buffer"] = {"iron-plate": 2}
    e_half = FactoryEngine.from_dict(d_half)

    gear_asm = e_half.get_entity_at(3, 0)
    assert gear_asm is not None and gear_asm.satisfaction == SATISFACTION_ONE // 2

    gear_ticks = RECIPES["gear"].time_ticks
    e_half.tick(gear_ticks * 2 - 1)
    gear_asm = e_half.get_entity_at(3, 0)
    assert gear_asm is not None and gear_asm.output_dict() == {}
    e_half.tick(1)
    gear_asm = e_half.get_entity_at(3, 0)
    assert gear_asm is not None and gear_asm.output_dict() == {"gear": 1}
    e_half.validate_state()


def test_miner_depletes_patch_and_stops():
    e = FactoryEngine(10, 10)
    e.add_resource_patch(2, 2, 2, 2, "iron-ore", 1)
    assert e.place_entity("miner", 2, 2)

    e.tick(MINER_TIME_TICKS * 2)
    m = e.get_entity_at(2, 2)
    assert m is not None and m.output_dict() == {}

    assert e.place_entity("generator", 0, 5)
    assert e.place_entity("pole", 2, 4)

    e.tick(MINER_TIME_TICKS * 4)
    m = e.get_entity_at(2, 2)
    assert m is not None
    assert m.output_dict() == {"iron-ore": 4}
    assert e.get_deposits() == ()

    e.tick(MINER_TIME_TICKS * 2)
    m = e.get_entity_at(2, 2)
    assert m is not None
    assert m.output_dict() == {"iron-ore": 4}
    e.validate_state()


def test_inserter_fsm_wait_drop_and_power_loss():
    swing_ticks = get_inserter_swing_ticks(1)
    e = FactoryEngine(10, 8)
    assert e.place_entity("generator", 0, 5)
    assert e.place_entity("pole", 2, 4)
    assert e.place_entity("chest", 1, 2)
    assert e.place_entity("inserter", 2, 2, "E")
    assert e.place_entity("belt", 3, 2, "E")

    for _ in range(2):
        assert e.drop_item_on_belt(3, 2, "iron-plate", LaneSide.RIGHT)
        e.tick(10)
    e.tick(40)

    assert e.insert_into_chest(1, 2, "iron-ore", 1)

    e.tick(1)
    ins = e.get_entity_at(2, 2)
    assert ins is not None
    assert ins.state is InserterState.SWING_TO_DROP
    assert ins.held_item == "iron-ore"

    e.tick(5)
    ins = e.get_entity_at(2, 2)
    assert ins is not None
    saved_progress = ins.progress
    assert saved_progress == 5 * SATISFACTION_ONE

    assert e.remove_entity(2, 4)
    e.tick(20)
    ins = e.get_entity_at(2, 2)
    assert ins is not None
    assert ins.state is InserterState.SWING_TO_DROP
    assert ins.progress == saved_progress
    assert ins.held_item == "iron-ore"

    assert e.place_entity("pole", 2, 4)
    e.tick(swing_ticks - 5)
    ins = e.get_entity_at(2, 2)
    assert ins is not None
    assert ins.state is InserterState.WAIT_DROP
    assert ins.held_item == "iron-ore"

    assert e.place_entity("belt", 4, 2, "E")
    assert e.place_entity("belt", 5, 2, "E")
    e.tick(60)

    ins = e.get_entity_at(2, 2)
    assert ins is not None
    assert ins.state is InserterState.IDLE
    assert ins.held_item is None
    assert e.count_all_items() == {"iron-ore": 1, "iron-plate": 2}
    e.validate_state()


@pytest.mark.parametrize("tier", [1, 2, 3])
def test_inserter_tier_transfer_timing(tier: int):
    swing_ticks = get_inserter_swing_ticks(tier)
    e = FactoryEngine(8, 8)
    assert e.place_entity("generator", 0, 4)
    assert e.place_entity("pole", 2, 3)
    assert e.place_entity("chest", 1, 2)
    assert e.place_entity("inserter", 2, 2, "E", tier=tier)
    assert e.place_entity("chest", 3, 2)
    assert e.insert_into_chest(1, 2, "iron-ore", 1)

    e.tick(swing_ticks)
    dst = e.get_entity_at(3, 2)
    assert dst is not None and dst.inventory_dict() == {}

    e.tick(1)
    dst = e.get_entity_at(3, 2)
    ins = e.get_entity_at(2, 2)
    assert dst is not None and dst.inventory_dict() == {"iron-ore": 1}
    assert ins is not None and ins.state is InserterState.SWING_BACK
    e.validate_state()


def test_inserter_filters_items_for_assembler():
    e = FactoryEngine(12, 8)
    assert e.place_entity("generator", 0, 5)
    assert e.place_entity("pole", 2, 4)
    assert e.place_entity("pole", 4, 5)

    assert e.place_entity("chest", 1, 2)
    assert e.place_entity("inserter", 2, 2, "E")
    assert e.place_entity("assembler", 3, 2)

    assert not e.set_recipe(1, 2, "gear")
    assert e.set_recipe(3, 2, "gear")

    assert e.insert_into_chest(1, 2, "iron-ore", 5)
    assert e.insert_into_chest(1, 2, "iron-plate", 2)

    e.tick(150)
    e.validate_state()

    chest = e.get_entity_at(1, 2)
    asm = e.get_entity_at(3, 2)
    assert chest is not None and asm is not None
    assert chest.inventory_dict() == {"iron-ore": 5}
    assert asm.output_dict() == {"gear": 1}


def test_full_ore_to_gear_production_chain():
    e = FactoryEngine(20, 10)
    e.add_resource_patch(1, 2, 2, 2, "iron-ore", 20)

    assert e.place_entity("generator", 0, 6)
    assert e.place_entity("pole", 2, 4)
    assert e.place_entity("pole", 2, 0)
    assert e.place_entity("pole", 7, 0)
    assert e.place_entity("pole", 12, 0)

    assert e.place_entity("miner", 1, 2)
    assert e.place_entity("inserter", 3, 2, "E")
    assert e.place_entity("belt", 4, 2, "E")
    assert e.place_entity("inserter", 5, 2, "E")
    assert e.place_entity("assembler", 6, 2)
    assert e.set_recipe(6, 2, "iron-plate")
    assert e.place_entity("inserter", 9, 2, "E")
    assert e.place_entity("assembler", 10, 2)
    assert e.set_recipe(10, 2, "gear")
    assert e.place_entity("inserter", 13, 2, "E")
    assert e.place_entity("chest", 14, 2)

    # Hand-computed timeline (tier 1):
    # ore #1 at t=60 -> into plate asm at t=90 -> plates finish at t=282, 474, 666, 858, 1050, 1242.
    # gear #1 finishes t=519 -> chest t=534; gear #2 finishes t=903 -> chest t=918; gear #3 > t=1200.
    e.tick(1200)
    e.validate_state()

    chest = e.get_entity_at(14, 2)
    assert chest is not None
    assert chest.inventory_dict() == {"gear": 2}

    counts = e.count_all_items()
    remaining_ore = sum(d.amount for d in e.get_deposits())
    total_mass = (
        counts.get("iron-ore", 0)
        + counts.get("iron-plate", 0)
        + counts.get("gear", 0) * 2
        + remaining_ore
    )
    assert total_mass == 80


def test_stalled_factory_unchanged_after_1000_ticks():
    e = FactoryEngine(12, 10)
    e.add_resource_patch(1, 2, 1, 1, "iron-ore", 2)

    assert e.place_entity("generator", 0, 6)
    assert e.place_entity("pole", 2, 4)
    assert e.place_entity("pole", 6, 4)
    assert e.place_entity("miner", 1, 2)
    assert e.place_entity("inserter", 3, 2, "E")
    assert e.place_entity("belt", 4, 2, "E")
    assert e.place_entity("inserter", 5, 2, "E")
    assert e.place_entity("assembler", 6, 1)
    assert e.set_recipe(6, 1, "iron-plate")

    assert e.place_entity("belt", 0, 0, "E")
    assert e.drop_item_on_belt(0, 0, "iron-plate", LaneSide.RIGHT)
    e.tick(10)
    assert e.drop_item_on_belt(0, 0, "iron-plate", LaneSide.RIGHT)

    e.tick(600)
    e.validate_state()

    asm = e.get_entity_at(6, 1)
    assert asm is not None and asm.output_dict() == {"iron-plate": 2}
    assert e.get_deposits() == ()

    before_tick = e.get_tick()
    before_state = e.to_dict()
    before_state["tick"] = 0

    e.tick(1000)
    e.validate_state()

    assert e.get_tick() == before_tick + 1000
    after_state = e.to_dict()
    after_state["tick"] = 0
    assert after_state == before_state


def test_power_consumer_prefers_powered_network_on_overlap():
    e = FactoryEngine(12, 12)

    assert e.place_entity("pole", 0, 0)
    assert e.place_entity("pole", 6, 6)
    assert e.place_entity("generator", 7, 7)
    assert e.place_entity("assembler", 2, 2)

    asm = e.get_entity_at(2, 2)
    assert asm is not None
    assert asm.network_id == 1
    assert asm.satisfaction == SATISFACTION_ONE

    nets = {net.network_id: net for net in e.snapshot().power_networks}
    assert nets[0].satisfaction == 0
    assert nets[1].satisfaction == SATISFACTION_ONE
    assert e.get_power_summary() == {
        "network_count": 2,
        "wire_count": 0,
        "total_production_kw": 900,
        "total_consumption_kw": 75,
    }

    assert e.remove_entity(7, 7)
    asm = e.get_entity_at(2, 2)
    assert asm is not None
    assert asm.network_id == 0
    assert asm.satisfaction == 0
    e.validate_state()


def test_assembler_recipe_switch_and_buffer_limits():
    e = FactoryEngine(10, 8)
    assert e.place_entity("generator", 0, 5)
    assert e.place_entity("pole", 2, 4)
    assert e.place_entity("pole", 5, 5)
    assert e.place_entity("chest", 1, 2)
    assert e.place_entity("inserter", 2, 2, "E")
    assert e.place_entity("assembler", 3, 2)

    # Sabotage 14 regression: direct switch iron-plate -> gear mid-craft must reset progress to 0.
    assert e.set_recipe(3, 2, "iron-plate")
    assert e.insert_into_chest(1, 2, "iron-ore", 1)
    e.tick(120)
    asm = e.get_entity_at(3, 2)
    assert asm is not None and asm.progress > 0 and asm.output_dict() == {}

    assert e.set_recipe(3, 2, "gear")
    asm = e.get_entity_at(3, 2)
    assert asm is not None and asm.recipe_id == "gear" and asm.progress == 0

    assert e.insert_into_chest(1, 2, "iron-plate", 35)
    e.tick(60)
    asm = e.get_entity_at(3, 2)
    assert asm is not None and asm.progress > 0 and asm.output_dict() == {}

    assert e.set_recipe(3, 2, None)
    e.tick(20)
    asm = e.get_entity_at(3, 2)
    assert asm is not None and asm.recipe_id is None and asm.progress == 0

    assert e.set_recipe(3, 2, "gear")
    e.tick(1300)
    e.validate_state()

    asm = e.get_entity_at(3, 2)
    chest = e.get_entity_at(1, 2)
    assert asm is not None and chest is not None
    assert asm.output_dict() == {"gear": ASSEMBLER_OUTPUT_TOTAL_LIMIT}
    assert asm.input_dict() == {"iron-ore": 1, "iron-plate": ASSEMBLER_INPUT_LIMIT_PER_ITEM}
    assert chest.inventory_dict() == {"iron-plate": 5}


def test_power_edge_poles_three_networks_and_summary():
    """Cover Appendix D power edge mutants: all 4 borders, same-column poles, 3+ networks, 0-load gen."""
    e = FactoryEngine(22, 14)

    # Network 0: top-left border (two poles in column x=0) + generator, 0 consumers.
    assert e.place_entity("pole", 0, 0)
    assert e.place_entity("pole", 0, 4)
    assert e.place_entity("generator", 1, 0)

    # Network 1: bottom-left border (x=0, y=13) with 0 generators and 1 miner.
    assert e.place_entity("pole", 0, 13)
    assert e.place_entity("miner", 1, 12)

    # Unpowered miner placed before powered network in (x, y) order.
    assert e.place_entity("miner", 10, 0)

    # Network 2: right border (x=21, y=0 and x=21, y=13, too far apart -> actually 2 more networks!).
    assert e.place_entity("pole", 21, 0)
    assert e.place_entity("generator", 19, 0)
    assert e.place_entity("miner", 19, 2)
    assert e.place_entity("pole", 21, 13)

    snap = e.snapshot()
    assert len(snap.power_networks) == 4
    assert snap.power_networks[0].production_kw == 900
    assert snap.power_networks[0].consumption_kw == 0
    assert snap.power_networks[0].satisfaction == SATISFACTION_ONE

    unpowered_m = e.get_entity_at(10, 0)
    powered_m = e.get_entity_at(19, 2)
    assert unpowered_m is not None and unpowered_m.network_id is None and unpowered_m.satisfaction == 0
    assert powered_m is not None and powered_m.satisfaction == SATISFACTION_ONE

    assert e.get_power_summary() == {
        "network_count": 4,
        "wire_count": 1,
        "total_production_kw": 1800,
        "total_consumption_kw": 180,
    }
    e.validate_state()


def test_stalled_first_machine_and_count_all_items_across_all_holders():
    # Two miners: first unpowered (x=0,y=0), second powered on ore (x=8,y=0) -> second still mines.
    e = FactoryEngine(14, 8)
    e.add_resource_patch(0, 0, 2, 2, "iron-ore", 5)
    e.add_resource_patch(8, 0, 2, 2, "iron-ore", 5)
    assert e.place_entity("miner", 0, 0)
    assert e.place_entity("miner", 8, 0)
    assert e.place_entity("generator", 11, 0)
    assert e.place_entity("pole", 10, 2)

    # Two inserters: first unpowered (x=0,y=4), second powered (x=10,y=4).
    assert e.place_entity("chest", 0, 3)
    assert e.place_entity("inserter", 0, 4, "S", tier=3)
    assert e.place_entity("chest", 0, 5)
    assert e.insert_into_chest(0, 3, "iron-ore", 1)

    assert e.place_entity("chest", 10, 3)
    assert e.place_entity("inserter", 10, 4, "S", tier=3)
    assert e.place_entity("chest", 10, 5)
    assert e.insert_into_chest(10, 3, "iron-ore", 1)

    e.tick(MINER_TIME_TICKS)
    m1 = e.get_entity_at(0, 0)
    m2 = e.get_entity_at(8, 0)
    dst1 = e.get_entity_at(0, 5)
    dst2 = e.get_entity_at(10, 5)
    assert m1 is not None and m1.output_dict() == {}
    assert m2 is not None and m2.output_dict() == {"iron-ore": 1}
    assert dst1 is not None and dst1.inventory_dict() == {}
    assert dst2 is not None and dst2.inventory_dict() == {"iron-ore": 1}

    # Same item type simultaneously in every holder kind -> count_all_items sums all 8 (no overwrite).
    e_all = FactoryEngine.from_dict(
        {
            "version": 2,
            "width": 12,
            "height": 8,
            "tick": 0,
            "next_item_uid": 20,
            "deposits": [],
            "entities": [
                {
                    "type": "belt",
                    "x": 0,
                    "y": 0,
                    "direction": "E",
                    "tier": 1,
                    "lanes": {"left": [{"uid": 1, "item_type": "iron-ore", "pos": 128}], "right": []},
                },
                {
                    "type": "underground_belt",
                    "x": 2,
                    "y": 0,
                    "direction": "E",
                    "tier": 1,
                    "mode": "entrance",
                    "lanes": {"left": [{"uid": 2, "item_type": "iron-ore", "pos": 128}], "right": []},
                },
                {
                    "type": "splitter",
                    "x": 4,
                    "y": 0,
                    "direction": "E",
                    "tier": 1,
                    "priority_input": None,
                    "priority_output": None,
                    "filter_item": None,
                    "next_input_side": "left",
                    "next_output_side": "left",
                    "sides": {
                        "left": {"left": [{"uid": 3, "item_type": "iron-ore", "pos": 128}], "right": []},
                        "right": {"left": [], "right": []},
                    },
                },
                {
                    "type": "inserter",
                    "x": 6,
                    "y": 0,
                    "direction": "E",
                    "tier": 1,
                    "state": "WAIT_DROP",
                    "held_item": "iron-ore",
                    "held_uid": 4,
                    "progress": 0,
                },
                {"type": "miner", "x": 0, "y": 3, "progress": 0, "output_buffer": {"iron-ore": 1}},
                {
                    "type": "assembler",
                    "x": 3,
                    "y": 3,
                    "recipe_id": "iron-plate",
                    "progress": 0,
                    "input_buffer": {"iron-ore": 1},
                    "output_buffer": {"iron-ore": 1},
                },
                {"type": "chest", "x": 8, "y": 3, "inventory": {"iron-ore": 1}},
            ],
        }
    )
    assert e_all.count_all_items() == {"iron-ore": 8}
    e_all.validate_state()


def test_single_axis_oob_touching_rect_and_direct_belt_system():
    # Single-axis OOB placement for 3x3 assembler on each of the 4 borders independently.
    e = FactoryEngine(5, 5)
    assert not e.place_entity("assembler", -1, 1)  # left edge only
    assert not e.place_entity("assembler", 3, 1)   # right edge only
    assert not e.place_entity("assembler", 1, -1)  # top edge only
    assert not e.place_entity("assembler", 1, 3)   # bottom edge only
    assert e.place_entity("assembler", 1, 1)       # fits exactly at (1..3, 1..3)

    # Touching-but-non-overlapping rects on all 4 sides must return empty.
    assert e.get_entities(rect=(0, 1, 1, 3)) == ()
    assert e.get_entities(rect=(4, 1, 1, 3)) == ()
    assert e.get_entities(rect=(1, 0, 3, 1)) == ()
    assert e.get_entities(rect=(1, 4, 3, 1)) == ()

    # Direct BeltSystem unit test without FactoryEngine (Midterm Section 7 "Layering").
    w = World(3, 1)
    belt = Belt(0, 0, Direction.E, tier=1)
    belt.lanes[0].replace_items(
        [
            BeltItem(uid=1, item_type="iron-ore", pos=250),
            BeltItem(uid=2, item_type="iron-ore", pos=180),
            BeltItem(uid=3, item_type="iron-ore", pos=100),
        ]
    )
    assert w.add_entity(belt)
    bs = BeltSystem()
    bs.update_all(w)
    assert [it.pos for it in belt.lanes[0].items] == [255, 188, 108]
    bs.update_all(w)
    assert [it.pos for it in belt.lanes[0].items] == [255, 191, 116]
    bs.validate_all_belts(w)