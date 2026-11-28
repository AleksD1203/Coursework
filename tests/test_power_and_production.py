import pytest

from factory_engine import FactoryEngine, InserterState, LaneSide
from factory_engine.constants import (
    ASSEMBLER_INPUT_LIMIT_PER_ITEM,
    ASSEMBLER_OUTPUT_TOTAL_LIMIT,
    MINER_TIME_TICKS,
    SATISFACTION_ONE,
    get_inserter_swing_ticks,
    ticks_to_progress,
)
from factory_engine.engine import step_inserter
from factory_engine.entities import (
    HeldItem,
    IdleState,
    SwingingBackState,
    SwingingToDropState,
    WaitingDropState,
)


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


@pytest.mark.parametrize("tier", [1, 2])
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

    e.tick(1200)
    e.validate_state()

    chest = e.get_entity_at(14, 2)
    assert chest is not None
    assert chest.inventory_dict().get("gear", 0) >= 2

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
    summary = e.get_power_summary()
    assert summary["total_production_kw"] == 900
    assert summary["total_consumption_kw"] == 75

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

    assert e.set_recipe(3, 2, "gear")
    assert e.insert_into_chest(1, 2, "iron-plate", 35)

    e.tick(60)
    asm = e.get_entity_at(3, 2)
    assert asm is not None
    assert asm.progress > 0
    assert asm.output_dict() == {}

    assert e.set_recipe(3, 2, None)
    e.tick(20)
    asm = e.get_entity_at(3, 2)
    assert asm is not None
    assert asm.recipe_id is None
    assert asm.progress == 0

    assert e.set_recipe(3, 2, "gear")
    e.tick(1300)
    e.validate_state()

    asm = e.get_entity_at(3, 2)
    chest = e.get_entity_at(1, 2)
    assert asm is not None and chest is not None
    assert asm.output_dict() == {"gear": ASSEMBLER_OUTPUT_TOTAL_LIMIT}
    assert asm.input_dict() == {"iron-plate": ASSEMBLER_INPUT_LIMIT_PER_ITEM}
    assert chest.inventory_dict() == {"iron-plate": 5}